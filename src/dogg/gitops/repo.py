"""Git operations: reads at a ref, dogg-managed worktrees, commits and the push guard (spec §6.5).

The user's own checkout is never written to. Every write happens in a worktree under
`<state>/worktrees/<project>/`.
"""

from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import os
import re
import subprocess
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

# Refused by name whatever the repo's default branch is (spec §6.5).
ALWAYS_PROTECTED = ("main", "test")


class GitError(Exception):
    """A git command failed. The message is for the user."""


class BranchCheckedOutError(GitError):
    """The branch is checked out elsewhere, so committing to it would touch that checkout."""


class PushRefusedError(GitError):
    """The push guard refused a branch."""


class NotTextError(GitError):
    """A file is not valid UTF-8, so writing it back would damage it."""


# Set by git for its hooks, or exported in a shell. Any of them can override `-C`.
GIT_LOCATION_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)


def _git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in GIT_LOCATION_VARS}


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
# Git on an executor's output runs nothing the executor wrote (spec §8.1):
# - no hook of any kind: `--no-verify` skips only pre-commit and commit-msg, and a relative
#   core.hooksPath can point into the worktree. `-c` on the command line wins over any inherited
#   GIT_CONFIG_COUNT or GIT_CONFIG_PARAMETERS setting and keeps the rest;
# - no attributes from the worktree, so its own .gitattributes can't send a file through a
#   configured clean/smudge/process filter, diff textconv or merge driver. Attributes in the
#   user's own files ($GIT_DIR/info/attributes, core.attributesFile) still apply;
# - no fsmonitor command: core.fsmonitor may name a program in the worktree.
NO_HOOKS = (
    f"--attr-source={EMPTY_TREE}",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
)


def git(
    repo: Path, *args: str, check: bool = True, hooks: bool = True, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run git in `repo`. `hooks=False` for anything touching an executor's output."""
    result = subprocess.run(
        ["git", "-C", str(repo), *(() if hooks else NO_HOOKS), *args],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_git_env(),
    )
    if check and result.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result


def _out(repo: Path, *args: str) -> str:
    return git(repo, *args).stdout.strip()


def current_branch(repo: Path) -> str | None:
    """The checked-out branch, or None on a detached HEAD."""
    return _out(repo, "branch", "--show-current") or None


def default_branch(repo: Path) -> str:
    """origin's HEAD, else `main` or `master` if present, else the current branch."""
    result = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip().removeprefix("origin/")
    names = list_branches(repo)
    for name in ("main", "master"):
        if name in names:
            return name
    current = current_branch(repo)
    if current is None:
        raise GitError(f"cannot tell the default branch of {repo}")
    return current


def list_branches(repo: Path, patterns: Iterable[str] = ("*",)) -> list[str]:
    """Local and origin branch names matching the patterns, sorted, without the `origin/`."""
    output = _out(repo, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes/origin")
    names: set[str] = set()
    for ref in output.splitlines():
        name = ref.removeprefix("refs/heads/").removeprefix("refs/remotes/origin/")
        if name != "HEAD":
            names.add(name)
    wanted = list(patterns)
    return sorted(n for n in names if any(fnmatch.fnmatchcase(n, p) for p in wanted))


def resolve_ref(repo: Path, branch: str) -> str:
    """The ref to read a branch from: the local branch if there is one, else origin's."""
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
        if git(repo, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0:
            return ref
    raise GitError(f"no branch named {branch!r} in {repo}")


def rev_parse(repo: Path, ref: str) -> str:
    return _out(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")


def read_file_at(repo: Path, ref: str, path: str, *, strict: bool = False) -> str | None:
    """A file's text at a ref without checking it out, or None if it is not there.

    Line endings are kept as they are. Reads replace bytes that are not UTF-8, so one odd file can't
    stop discovery. Anything that will write the text back passes `strict`, which raises instead.
    """
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{ref}:{path}"],
        capture_output=True,
        env=_git_env(),
    )
    if result.returncode != 0:
        return None
    try:
        return result.stdout.decode("utf-8", errors="strict" if strict else "replace")
    except UnicodeDecodeError as exc:
        raise NotTextError(f"{path} at {ref} is not valid UTF-8") from exc


def is_symlink_at(repo: Path, ref: str, path: str) -> bool:
    """True when the tree at `ref` holds `path` as a symlink rather than a file."""
    return git(repo, "ls-tree", ref, "--", path).stdout.startswith("120000 ")


def list_files_at(repo: Path, ref: str) -> list[str]:
    # Not `_out`: its strip would trim a path that starts or ends with a space.
    return git(repo, "ls-tree", "-r", "--name-only", "-z", ref).stdout.split("\0")[:-1]


def identity_name(repo: Path) -> str:
    """The user's git author name."""
    result = git(repo, "config", "user.name", check=False)
    return result.stdout.strip() or "unknown"


# --- Worktrees ------------------------------------------------------------------------------


def worktree_path(state: Path, project: str, name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", name)
    if safe != name.casefold():
        # `docs/a-b` and `docs/a/b` would share a path, and case may not count on this filesystem.
        safe = f"{safe}-{hashlib.sha256(name.encode()).hexdigest()[:8]}"
    # Absolute, because `git -C <repo>` would place a relative path under the repo instead.
    return state.resolve() / "worktrees" / project / safe


@contextmanager
def worktree_lock(state: Path, project: str, name: str) -> Iterator[None]:
    """Hold a managed worktree for one whole write: create, edit, commit and remove.

    `ensure_worktree` resets a worktree it finds, so a second writer, in this process or another,
    must wait rather than wipe the first one's edit. The lock is a file beside the worktree.
    """
    path = worktree_path(state, project, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.parent / f"{path.name}.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def checked_out_at(repo: Path, branch: str) -> Path | None:
    """Where `branch` is checked out (the main checkout or a worktree), or None."""
    git(repo, "worktree", "prune")
    return _checked_out_at(repo, branch)


def _checked_out_at(repo: Path, branch: str) -> Path | None:
    current: Path | None = None
    for line in _out(repo, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            current = Path(line.removeprefix("worktree "))
        elif line == f"branch refs/heads/{branch}":
            return current
    return None


def check_branch_free(repo: Path, state: Path, project: str, name: str, branch: str) -> None:
    """Raise `BranchCheckedOutError` if `branch` is checked out anywhere but this worktree."""
    path = worktree_path(state, project, name)
    git(repo, "worktree", "prune")
    holder = _checked_out_at(repo, branch)
    if holder is not None and holder.resolve() != path.resolve():
        raise BranchCheckedOutError(
            f"{branch} is checked out at {holder}. dogg.foo does not commit to a branch that is "
            "checked out elsewhere; switch that checkout to another branch and try again."
        )


def ensure_worktree(
    repo: Path,
    state: Path,
    project: str,
    name: str,
    branch: str,
    *,
    start_point: str | None = None,
    hooks: bool = True,
) -> Path:
    """Create or reuse a clean dogg-managed worktree on `branch`.

    A missing branch is created from origin's copy, else from `start_point`. A branch checked out
    anywhere else raises `BranchCheckedOutError`: committing to it would leave that checkout out of
    step with its branch.
    """
    path = worktree_path(state, project, name)
    check_branch_free(repo, state, project, name, branch)
    if _checked_out_at(repo, branch) is not None:
        # Left by an earlier run. It is ours, so anything uncommitted in it can go.
        git(path, "reset", "--quiet", "--hard", hooks=hooks)
        git(path, "clean", "--quiet", "-fd", hooks=hooks)
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    if (
        git(
            repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False
        ).returncode
        == 0
    ):
        git(repo, "worktree", "add", "--quiet", str(path), branch, hooks=hooks)
    elif (
        git(
            repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}", check=False
        ).returncode
        == 0
    ):
        git(
            repo,
            "worktree",
            "add",
            "--quiet",
            "-b",
            branch,
            str(path),
            f"origin/{branch}",
            hooks=hooks,
        )
    elif start_point is not None:
        git(repo, "worktree", "add", "--quiet", "-b", branch, str(path), start_point, hooks=hooks)
    else:
        raise GitError(f"no branch named {branch!r} and no start point to create it from")
    return path


def detached_worktree(
    repo: Path, state: Path, project: str, name: str, at: str, *, hooks: bool = True
) -> Path:
    """A fresh dogg-managed worktree on a detached HEAD at commit `at`.

    Commits made in it move no branch. The caller publishes one with `publish`, which moves the
    branch only if it is still where the caller read it.
    """
    path = worktree_path(state, project, name)
    git(repo, "worktree", "prune")
    if path.exists():
        # Left by an earlier run. It is ours, so anything in it can go.
        remove_worktree(repo, path, hooks=hooks)
    path.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "--quiet", "--detach", str(path), at, hooks=hooks)
    return path


ZERO_OID = "0" * 40


def publish(repo: Path, branch: str, commit: str, expected: str | None) -> None:
    """Point `branch` at `commit`, only if it is still at `expected` (None: it must not exist).

    One compare-and-swap, so a commit someone else made meanwhile is never overwritten.
    """
    git(repo, "update-ref", f"refs/heads/{branch}", commit, expected or ZERO_OID)


def remove_worktree(repo: Path, path: Path, *, hooks: bool = True) -> None:
    """Best effort: it runs after a commit, which must not read as failed because cleanup did.

    A worktree still holding its branch is reported by `check_branch_free` on the next write.
    """
    git(repo, "worktree", "remove", "--force", str(path), check=False, hooks=hooks)
    git(repo, "worktree", "prune", check=False, hooks=hooks)


def commit_all(
    worktree: Path, paths: Iterable[str], message: str, *, allow_empty: bool = False
) -> str:
    """Commit the given paths with the user's git identity. Returns the new commit's sha."""
    git(worktree, "add", "--", *paths)
    extra = ("--allow-empty",) if allow_empty else ()
    git(worktree, "commit", "--quiet", *extra, "-m", message)
    return rev_parse(worktree, "HEAD")


# --- Push guard -----------------------------------------------------------------------------


# Not part of a plain branch name: a refspec (`HEAD:main`, `+main`), an option (`--all`,
# `--mirror`) or a name git would refuse.
_NOT_A_BRANCH = re.compile(r"[\s:~^?*\[\\]|^[+-]|\.\.|@\{|^$")


def is_protected(branch: str, default: str) -> bool:
    """True for the default branch, `main` or `test`, by name and ignoring case.

    The check is by name only: dogg.foo does not ask GitHub which branches it protects. Any
    `refs/...` or `<remote>/` prefix is looked through, so `refs/remotes/upstream/main` and
    `upstream/main` count as `main`, and so does `release/main`: refusing a branch that only ends in
    a protected name is the safe mistake. Anything that is not a plain branch name, such as a
    refspec, a push option like `--all`, `HEAD` or a name with whitespace, counts as protected
    too.
    """
    if _NOT_A_BRANCH.search(branch):
        return True
    parts = branch.casefold().split("/")
    if branch == "@" or "head" in parts:
        # `HEAD` and `@` name whatever is checked out, which may be a protected branch.
        return True
    protected = {default.casefold(), *ALWAYS_PROTECTED}
    return any("/".join(parts[i:]) in protected for i in range(len(parts)))


def guard_push(branch: str, default: str) -> None:
    """Raise `PushRefusedError` if dogg.foo may not push this branch (spec §6.5)."""
    if is_protected(branch, default):
        raise PushRefusedError(f"dogg.foo never pushes to {branch}: it is a protected branch")
