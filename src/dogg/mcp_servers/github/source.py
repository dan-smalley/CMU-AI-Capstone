"""github-mcp's functions on local sources (spec §6.2, S15).

Threads come from `fixtures/threads/<project>/<branch>.json` (`recorded`) or from
`<state>/runs/<project>/github/threads/` (`standin`, written by stage 3's reviewer). A "PR" is
the stage branch, read with git. Replies and issues are written under
`<state>/runs/<project>/github/` and never posted.

Every write takes an idempotency key `<kind>:<subject>:<content hash>` (§4.4) and is a no-op
when a file with that key is already there, so a retry after a crash writes nothing twice.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from dogg.conventions.replies import check_reply
from dogg.gitops import GitError, git, resolve_ref, rev_parse
from dogg.models import (
    CommitInfo,
    CommitsSinceReview,
    IssueDraft,
    IssueSummary,
    PrRef,
    PrState,
    ReviewThread,
)
from dogg.store import ProjectRecord

# src/dogg/mcp_servers/github/source.py -> the repo's fixtures/ in a development install.
DEFAULT_FIXTURES = Path(__file__).resolve().parents[4] / "fixtures"
TOUCH_WINDOW = 10  # lines either side of a thread's line (§6.2)
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
_ISSUE_REF = re.compile(r"(?<![\w&])#(\d+)\b")


def _key(kind: str, subject: str, content: str) -> str:
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    return f"{kind}:{subject}:{digest}"


_HEADER = "<!-- dogg: "


def _with_header(header: dict[str, Any], body: str) -> str:
    """One JSON line as an HTML comment, then the body: a title with a newline or `---` in it
    cannot break the header."""
    return f"{_HEADER}{json.dumps(header, ensure_ascii=False)} -->\n{body}"


def _read_header(text: str) -> tuple[dict[str, Any], str]:
    first, _, body = text.partition("\n")
    if not (first.startswith(_HEADER) and first.endswith(" -->")):
        return {}, text
    header: dict[str, Any] = json.loads(first[len(_HEADER) : -len(" -->")])
    return header, body


def _create_exclusive(path: Path, text: str) -> bool:
    """Publish a complete new file; False if one is already there (another writer got the
    name). The text is written to a temporary file first and linked into place, so a crash
    never leaves a half-written file at the final path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)  # fails if the name exists; never replaces it
        except FileExistsError:
            return False
        return True
    finally:
        os.unlink(tmp)


_SAFE_NAME = re.compile(r"^[A-Za-z0-9._/-]+$")


def _safe_relative(name: str) -> str:
    """A branch or thread ID used in a path: no absolute paths, no `..`."""
    parts = name.split("/")
    if not _SAFE_NAME.match(name) or name.startswith("/") or ".." in parts or "" in parts:
        raise ValueError(f"{name!r} cannot be used in a file path")
    return name


def _ranges_touch(diff: str, line: int) -> bool:
    low, high = line - TOUCH_WINDOW, line + TOUCH_WINDOW
    for match in _HUNK.finditer(diff):
        for start, count in ((match[1], match[2]), (match[3], match[4])):
            first = int(start)
            last = first + max(int(count if count is not None else 1), 1) - 1
            if first <= high and last >= low:
                return True
    return False


class LocalSource:
    def __init__(
        self, project: ProjectRecord, state: Path, fixtures: Path = DEFAULT_FIXTURES
    ) -> None:
        self.record = project
        self.project = project.project
        self.repo = Path(project.project.repo.path)
        self.fixtures = fixtures
        self.dir = state / "runs" / self.project.id / "github"

    # --- Threads ---

    def _thread_files(self, pr: PrRef) -> list[Path]:
        if self.project.sources.threads == "recorded":
            path = self.fixtures / "threads" / self.project.id / f"{_safe_relative(pr.head)}.json"
            return [path] if path.is_file() else []
        return sorted((self.dir / "threads").glob("*.json"))

    def _all_threads(self, pr: PrRef) -> list[ReviewThread]:
        threads: list[ReviewThread] = []
        for path in self._thread_files(pr):
            data = json.loads(path.read_text(encoding="utf-8"))
            for item in data if isinstance(data, list) else [data]:
                thread = ReviewThread.model_validate(item)
                if thread.pr.head == pr.head and thread.pr.base == pr.base:
                    threads.append(thread)
        resolved = self.dir / "replies"
        return [
            t.model_copy(update={"resolved": True})
            if (resolved / f"{t.id}.resolved").exists()
            else t
            for t in threads
        ]

    def list_review_threads(self, pr: PrRef, since: datetime | None = None) -> list[ReviewThread]:
        """The PR's threads from the reviewers configured for its base (§7.7), with every
        comment on them, resolved ones included (S12). A base with no reviewers configured
        is not filtered."""
        reviewers = self.project.sources.reviewers.get(pr.base)
        return [
            t
            for t in self._all_threads(pr)
            if (reviewers is None or t.reviewer in reviewers)
            and (since is None or t.updated_at > since)
        ]

    def _thread(self, thread_id: str, pr: PrRef | None = None) -> ReviewThread:
        prs = [pr] if pr else self._known_prs()
        for candidate in prs:
            for thread in self._all_threads(candidate):
                if thread.id == thread_id:
                    return thread
        raise LookupError(f"No review thread {thread_id!r} in project {self.project.id!r}")

    def _known_prs(self) -> list[PrRef]:
        prs: dict[str, PrRef] = {}
        if self.project.sources.threads == "recorded":
            paths = sorted((self.fixtures / "threads" / self.project.id).glob("**/*.json"))
        else:
            paths = sorted((self.dir / "threads").glob("*.json"))
        for path in paths:
            data = json.loads(path.read_text(encoding="utf-8"))
            for item in data if isinstance(data, list) else [data]:
                pr = PrRef.model_validate(item["pr"])
                prs[pr.model_dump_json()] = pr
        return list(prs.values())

    # --- PRs ---

    def get_pr_state(self, pr: PrRef) -> PrState:
        head = resolve_ref(self.repo, pr.head)
        base = resolve_ref(self.repo, pr.base)
        head_sha = rev_parse(self.repo, head)
        merged = git(self.repo, "merge-base", "--is-ancestor", head, base, check=False)
        # Ancestry alone doesn't prove a merge: a branch with no work of its own is an ancestor
        # of its base too, and stays one as the base moves on. A merge commit puts the head off
        # the base's first-parent line, so that counts as merged. A head on that line is either
        # untouched or fast-forwarded, which git can't tell apart, so only a PR with recorded
        # threads counts as merged there.
        is_ancestor = merged.returncode == 0
        first_parent = git(self.repo, "rev-list", "--first-parent", base).stdout.split()
        on_base_line = head_sha in first_parent
        is_merged = is_ancestor and (not on_base_line or pr in self._known_prs())
        return PrState(
            state="merged" if is_merged else "open",
            base=pr.base,
            head=pr.head,
            head_sha=head_sha,
        )

    def find_pr(self, repo: str, head_branch: str) -> PrRef | None:
        if head_branch == self.project.repo.default_branch:
            return None  # the base branch is never a PR's head
        try:
            resolve_ref(self.repo, head_branch)
        except GitError:
            return None
        for pr in self._known_prs():
            if pr.head == head_branch:
                return pr
        return PrRef(repo=repo, base=self.project.repo.default_branch, head=head_branch)

    def list_commits_since_review(self, pr: PrRef, thread_id: str) -> CommitsSinceReview:
        """Commits on the PR head after the thread's first comment, oldest first."""
        thread = self._thread(thread_id, pr)
        reviewed_at = min(c.created_at for c in thread.comments)
        head = resolve_ref(self.repo, pr.head)
        base = resolve_ref(self.repo, pr.base)
        log = git(
            self.repo, "log", "--reverse", "--format=%H%x00%ct%x00%B%x1e", f"{base}..{head}"
        ).stdout
        commits = []
        for entry in filter(None, (e.strip("\n") for e in log.split("\x1e"))):
            sha, stamp, message = entry.split("\x00", 2)
            committed_at = datetime.fromtimestamp(int(stamp), tz=UTC)
            if committed_at <= reviewed_at:
                continue
            names = git(self.repo, "show", "--format=", "--name-only", "-z", sha).stdout
            paths = [name for name in names.split("\0") if name]
            touches = False
            if thread.path and thread.line and thread.path in paths:
                diff = git(self.repo, "show", "--format=", "-U0", sha, "--", thread.path).stdout
                touches = _ranges_touch(diff, thread.line)
            commits.append(
                CommitInfo(
                    sha=sha,
                    message=message.strip(),
                    committed_at=committed_at,
                    paths=paths,
                    touches_thread=touches,
                )
            )
        return CommitsSinceReview(commits=commits, truncated=False)

    # --- Issues ---

    def _fixture_issues(self) -> list[dict[str, Any]]:
        path = self.fixtures / "issues" / f"{self.project.id}.json"
        data: list[dict[str, Any]] = (
            json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        )
        return data

    def _filed(self) -> list[tuple[dict[str, Any], str, Path]]:
        found = []
        paths = [p for p in (self.dir / "issues").glob("*.md") if p.stem.isdigit()]
        for path in sorted(paths, key=lambda p: int(p.stem)):
            fields, body = _read_header(path.read_text(encoding="utf-8"))
            if fields:
                found.append((fields, body, path))
        return found

    def list_issues(
        self,
        repo: str,
        state: Literal["open", "closed", "all"] = "open",
        since: datetime | None = None,
    ) -> list[IssueSummary]:
        """The fixture's issues plus the ones filed locally, by number."""
        issues: list[tuple[IssueSummary, datetime]] = []
        for item in self._fixture_issues():
            created = datetime.fromisoformat(item["created_at"])
            issues.append((IssueSummary.model_validate(item), created))
        for fields, body, path in self._filed():
            summary = IssueSummary(
                number=int(fields["number"]), title=fields["title"], body=body, url=path.as_uri()
            )
            issues.append((summary, datetime.fromisoformat(fields["created_at"])))
        return [
            issue
            for issue, created in sorted(issues, key=lambda pair: pair[0].number)
            if (state == "all" or issue.state == state) and (since is None or created > since)
        ]

    def _next_number(self) -> int:
        """After every number this project's GitHub would already have used: its issues, its
        PRs and any `#n` the recorded threads mention."""
        used = {int(i["number"]) for i in self._fixture_issues()}
        used |= {int(f["number"]) for f, _, _ in self._filed()}
        for pr in self._known_prs():
            if pr.number:
                used.add(pr.number)
            for thread in self._all_threads(pr):
                for comment in thread.comments:
                    used |= {int(n) for n in _ISSUE_REF.findall(comment.body)}
        return max(used, default=0) + 1

    def file_deferred_issue(
        self, repo: str, draft: IssueDraft, back_link: str, dry_run: bool = True
    ) -> dict[str, Any]:
        """Write `github/issues/<n>.md`. A dry run returns what would be written."""
        key = _key("issue", back_link, f"{draft.title}\n{draft.body}")
        if dry_run:
            return self._find_or_file(key, draft, back_link, write=False)
        # The key lookup and the write happen under one lock, so two writers filing the same
        # draft at once end with one issue, not two with the same key. The lock is released
        # if the process dies.
        lock = self.dir / ".issues.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        with lock.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                return self._find_or_file(key, draft, back_link, write=True)
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def _find_or_file(
        self, key: str, draft: IssueDraft, back_link: str, *, write: bool
    ) -> dict[str, Any]:
        for fields, body, path in self._filed():
            if fields.get("key") == key:
                return {"number": int(fields["number"]), "url": path.as_uri(), "body": body}
        number = self._next_number()
        if not write:
            path = self.dir / "issues" / f"{number}.md"
            return {"number": number, "url": path.as_uri(), "body": draft.body}
        header = {
            "title": draft.title,
            "key": key,
            "back_link": back_link,
            "created_at": datetime.now(UTC).isoformat(),
        }
        # Exclusive create still guards the number against a writer that skips the lock.
        while True:
            path = self.dir / "issues" / f"{number}.md"
            if _create_exclusive(path, _with_header({**header, "number": number}, draft.body)):
                return {"number": number, "url": path.as_uri(), "body": draft.body}
            number += 1

    # --- Replies ---

    def reply_to_thread(
        self,
        thread_id: str,
        body: str,
        resolve: bool,
        dry_run: bool = True,
        after: str | None = None,
    ) -> dict[str, Any]:
        """Append the reply to `github/replies/<thread>.md` and, with `resolve`, mark the thread
        resolved. Refuses a body that mentions anyone or calls a bot command, dry run or not."""
        thread = self._thread(thread_id)
        check_reply(body, self.project.sources.reviewers.get(thread.pr.base, []))
        # `after` names the comment the reply answers: the same text after a follow-up is a new
        # reply, and the same reply retried is the same file.
        key = _key("reply", thread_id, body if after is None else f"{after}\n{body}")
        folder = self.dir / "replies" / _safe_relative(thread_id)
        path = folder / f"{key.rsplit(':', 1)[-1]}.md"
        result = {"url": path.as_uri(), "body": body}
        if dry_run:
            return result
        # One file per reply, named by its content hash: two writers never lose one another's
        # reply, and the same reply twice is the same file.
        _create_exclusive(path, _with_header({"key": key, "thread_id": thread_id}, body))
        if resolve:
            _create_exclusive(folder.parent / f"{folder.name}.resolved", key + "\n")
        return result
