"""The sample bundle, gitops and the push guard (spec §6.5)."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from typing import Any

import pytest

from dogg.gitops import (
    BranchCheckedOutError,
    NotTextError,
    PushRefusedError,
    commit_all,
    ensure_worktree,
    git,
    guard_push,
    is_protected,
    list_branches,
    list_files_at,
    read_file_at,
    worktree_lock,
    worktree_path,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE = REPO_ROOT / "fixtures" / "repos" / "sample.bundle"
PLANNING = "docs/planning-2026-10"


def _load_builder() -> Any:
    spec = importlib.util.spec_from_file_location(
        "build_sample", REPO_ROOT / "fixtures/build_sample.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    path = tmp_path / "sample"
    subprocess.run(["git", "clone", "--quiet", str(BUNDLE), str(path)], check=True)
    git(path, "config", "user.name", "Test User")
    git(path, "config", "user.email", "test@example.com")
    return path


# --- The sample bundle ---


def test_bundle_rebuilds_byte_for_byte(tmp_path: Path) -> None:
    builder = _load_builder()
    first = builder.build(tmp_path / "one.bundle").read_bytes()
    second = builder.build(tmp_path / "two.bundle").read_bytes()
    assert first == second


def test_committed_bundle_matches_the_script(tmp_path: Path, sample: Path) -> None:
    rebuilt = _load_builder().build(tmp_path / "rebuilt.bundle")
    other = tmp_path / "rebuilt"
    subprocess.run(["git", "clone", "--quiet", str(rebuilt), str(other)], check=True)
    for ref in ("origin/main", f"origin/{PLANNING}", "origin/stage-1"):
        assert git(sample, "rev-parse", ref).stdout == git(other, "rev-parse", ref).stdout


def test_bundle_clones_with_both_branches(sample: Path) -> None:
    assert {"main", PLANNING} <= set(list_branches(sample))


def test_checkout_clones_once_and_never_replaces(tmp_path: Path) -> None:
    builder = _load_builder()
    path = builder.checkout(BUNDLE, tmp_path / "sample")
    assert {"main", PLANNING, "stage-1"} <= set(
        git(path, "branch", "--format=%(refname:short)").stdout.split()
    )
    (path / "mine.md").write_text("work in progress\n")
    with pytest.raises(SystemExit, match="already exists"):
        builder.checkout(BUNDLE, path)
    assert (path / "mine.md").exists()


def test_a_relative_bundle_path_is_written_where_the_caller_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builder = _load_builder()
    monkeypatch.chdir(tmp_path)
    written = builder.build(Path("out/sample.bundle"))
    assert written == tmp_path / "out" / "sample.bundle"
    assert written.is_file()
    clone = builder.checkout(Path("out/sample.bundle"), Path("clones/sample"))
    assert clone == tmp_path / "clones" / "sample"
    assert (clone / "README.md").is_file()


# --- Worktrees and commits ---


def test_commit_through_worktree_leaves_checkout_alone(sample: Path, tmp_path: Path) -> None:
    before = (sample / "README.md").read_text()
    head = git(sample, "rev-parse", "HEAD").stdout
    worktree = ensure_worktree(sample, tmp_path / "state", "p", "w", PLANNING)
    assert worktree.is_relative_to(tmp_path / "state" / "worktrees" / "p")
    (worktree / "new.md").write_text("hello\n")
    sha = commit_all(worktree, ["new.md"], "Add new")
    assert (sample / "README.md").read_text() == before
    assert not (sample / "new.md").exists()
    assert git(sample, "status", "--porcelain").stdout == ""
    assert git(sample, "rev-parse", "HEAD").stdout == head
    assert read_file_at(sample, sha, "new.md") == "hello\n"


def test_worktree_is_reused_and_cleaned(sample: Path, tmp_path: Path) -> None:
    first = ensure_worktree(sample, tmp_path / "s", "p", "w", PLANNING)
    (first / "junk.md").write_text("left behind\n")
    second = ensure_worktree(sample, tmp_path / "s", "p", "w", PLANNING)
    assert first == second
    assert not (second / "junk.md").exists()


def test_branch_checked_out_elsewhere_is_refused(sample: Path, tmp_path: Path) -> None:
    git(sample, "switch", "--quiet", PLANNING)
    with pytest.raises(BranchCheckedOutError):
        ensure_worktree(sample, tmp_path / "s", "p", "w", PLANNING)


def test_similar_branch_names_get_their_own_worktrees(sample: Path, tmp_path: Path) -> None:
    made = []
    for branch in ("docs/design-v2", "docs/design/v2"):
        git(sample, "branch", branch)
        made.append(ensure_worktree(sample, tmp_path, "p", f"ledger-{branch}", branch))
    assert made[0] != made[1]
    assert worktree_path(tmp_path, "p", "ledger-main").name == "ledger-main"


# --- Reads ---


def test_git_ignores_location_variables(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    subprocess.run(["git", "init", "--quiet", str(other)], check=True)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert PLANNING in list_branches(sample)
    assert read_file_at(sample, "origin/main", "README.md") is not None


def test_invalid_utf8_is_replaced_on_read_and_refused_when_strict(
    sample: Path, tmp_path: Path
) -> None:
    worktree = ensure_worktree(sample, tmp_path / "s", "p", "w", PLANNING)
    (worktree / "latin.md").write_bytes(b"# Caf\xe9\n")
    sha = commit_all(worktree, ["latin.md"], "Add a Latin-1 doc")
    assert read_file_at(sample, sha, "latin.md") == "# Caf�\n"
    with pytest.raises(NotTextError):
        read_file_at(sample, sha, "latin.md", strict=True)


# --- The push guard ---


@pytest.mark.parametrize(
    "branch",
    [
        "main",
        "test",
        "develop",
        "refs/heads/main",
        "origin/test",
        "MAIN",
        "refs/remotes/origin/main",
        "refs/remotes/upstream/Main",
        "upstream/main",
        "heads/main",
        "origin/origin/main",
        "HEAD:main",
        "+main",
        "+docs/planning-2026-10",
        " main",
        "main\n",
        "docs/x:main",
        "",
        "--all",
        "--mirror",
        "-f",
        "HEAD",
        "@",
        "origin/HEAD",
        "refs/remotes/origin/HEAD",
    ],
)
def test_push_guard_refuses_protected_names(branch: str) -> None:
    with pytest.raises(PushRefusedError):
        guard_push(branch, "develop")


@pytest.mark.parametrize(
    "branch", ["docs/planning-2026-10", "planning/stage-1", "release", "maintenance", "feat/test-x"]
)
def test_push_guard_allows_a_feature_branch(branch: str) -> None:
    guard_push(branch, "main")
    assert not is_protected(branch, "main")


def test_list_files_keeps_spaces_in_paths(sample: Path, tmp_path: Path) -> None:
    worktree = ensure_worktree(sample, tmp_path / "s", "p", "w", PLANNING)
    (worktree / " leading.md").write_text("x\n")
    sha = commit_all(worktree, [" leading.md"], "Add a path with a leading space")
    assert " leading.md" in list_files_at(sample, sha)


def test_a_relative_state_dir_gives_an_absolute_worktree(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    path = worktree_path(Path("state"), "p", "w")
    assert path.is_absolute()
    worktree = ensure_worktree(sample, Path("state"), "p", "w", PLANNING)
    assert worktree == path
    assert (path / "README.md").is_file()


def test_the_worktree_lock_is_exclusive(tmp_path: Path) -> None:
    import threading
    import time

    order: list[str] = []

    def second() -> None:
        with worktree_lock(tmp_path, "p", "w"):
            order.append("second")

    with worktree_lock(tmp_path, "p", "w"):
        thread = threading.Thread(target=second)
        thread.start()
        time.sleep(0.2)
        order.append("first done")
    thread.join(timeout=5)
    assert order == ["first done", "second"]
