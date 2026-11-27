"""Task 2.4: github-mcp on recorded and stand-in sources (spec §6.2, §7.5-7.7)."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from langchain_mcp_adapters.client import MultiServerMCPClient

from dogg.conventions.replies import (
    MentionError,
    check_issue_body,
    check_reply,
    issue_body,
    reply_text,
)
from dogg.gitops import git
from dogg.mcp_servers.github.server import build_server
from dogg.mcp_servers.github.source import LocalSource
from dogg.models import IssueDraft, Project, ProjectSources, PrRef, RepoRef
from dogg.store import ProjectRecord, Store
from tests.support import clone_sample

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LABELS = json.loads((FIXTURES / "labels/sample.json").read_text())
REVIEWERS = LABELS["reviewers"]
PR = PrRef.model_validate(LABELS["pr"])
FIX_SQL = LABELS["threads"]["PRRT_sample_8_01"]["fix_commit"]
FIX_TITLE = LABELS["threads"]["PRRT_sample_8_02"]["fix_commit"]


def _record(repo: Path, reviewers: dict[str, list[str]] | None = None) -> ProjectRecord:
    return ProjectRecord(
        project=Project(
            id="sample",
            repo=RepoRef(path=repo, default_branch="main"),
            step=11,
            docs=[],
            sources=ProjectSources(
                threads="recorded", reviewers=REVIEWERS if reviewers is None else reviewers
            ),
        )
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return clone_sample(tmp_path / "sample")


@pytest.fixture
def source(tmp_path: Path, repo: Path) -> LocalSource:
    return LocalSource(_record(repo), tmp_path / "state", fixtures=FIXTURES)


def _github_dir(tmp_path: Path) -> Path:
    return tmp_path / "state" / "runs" / "sample" / "github"


def _files(tmp_path: Path) -> list[Path]:
    root = _github_dir(tmp_path)
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file() and not p.name.endswith(".lock"))


# --- Reads ---


def test_threads_from_unconfigured_reviewers_are_left_out(source: LocalSource) -> None:
    threads = source.list_review_threads(PR)
    assert len(threads) == 13
    assert {t.reviewer for t in threads} == set(REVIEWERS["main"])
    # Human replies on a configured reviewer's thread are kept, the injected one included.
    assert any(c.author == "trailfan42" for t in threads for c in t.comments)


def test_a_base_with_no_reviewers_configured_is_not_filtered(tmp_path: Path, repo: Path) -> None:
    source = LocalSource(_record(repo, reviewers={}), tmp_path / "state", fixtures=FIXTURES)
    assert len(source.list_review_threads(PR)) == 14


def test_since_keeps_only_threads_updated_after_it(source: LocalSource) -> None:
    since = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
    threads = source.list_review_threads(PR, since=since)
    assert {t.id for t in threads} == {"PRRT_sample_8_03", "PRRT_sample_8_07", "PRRT_sample_8_14"}


def test_a_pr_with_no_recorded_threads_has_none(source: LocalSource) -> None:
    other = PR.model_copy(update={"head": "no-such-branch"})
    assert source.list_review_threads(other) == []


def test_the_known_fixes_are_found_and_touch_their_threads(source: LocalSource) -> None:
    sql = source.list_commits_since_review(PR, "PRRT_sample_8_01")
    assert not sql.truncated
    assert [c.sha for c in sql.commits] == [FIX_SQL, FIX_TITLE]  # oldest first
    assert [c.touches_thread for c in sql.commits] == [True, False]
    assert sql.commits[0].paths == ["trailpost/store.py"]
    assert sql.commits[0].message.startswith("Use a query parameter")

    title = source.list_commits_since_review(PR, "PRRT_sample_8_02")
    assert [c.touches_thread for c in title.commits] == [False, True]

    # The connection fix went to a separate PR, so nothing on this one touches its line.
    pool = source.list_commits_since_review(PR, "PRRT_sample_8_03")
    assert not any(c.touches_thread for c in pool.commits)


def test_a_line_more_than_ten_away_does_not_touch(source: LocalSource) -> None:
    # Thread 10 is on store.py line 9; the SQL fix changes line 36.
    commits = source.list_commits_since_review(PR, "PRRT_sample_8_10").commits
    assert commits[0].sha == FIX_SQL
    assert commits[0].touches_thread is False


def test_an_unknown_thread_is_an_error(source: LocalSource) -> None:
    with pytest.raises(LookupError, match="PRRT_nope"):
        source.list_commits_since_review(PR, "PRRT_nope")


def test_pr_state_is_merged_once_the_head_reaches_the_base(source: LocalSource, repo: Path) -> None:
    state = source.get_pr_state(PR)
    assert state.state == "open"
    assert state.head_sha == git(repo, "rev-parse", "origin/stage-1").stdout.strip()
    git(repo, "merge", "--quiet", "--ff-only", "origin/stage-1")
    assert source.get_pr_state(PR).state == "merged"


def test_find_pr(source: LocalSource) -> None:
    found = source.find_pr("sample", "stage-1")
    assert found == PR
    assert source.find_pr("sample", "no-such-branch") is None


def test_list_issues(source: LocalSource) -> None:
    assert [i.number for i in source.list_issues("sample")] == [3, 4, 5, 6]
    assert len(source.list_issues("sample", state="all")) == 7
    assert [i.number for i in source.list_issues("sample", state="closed")] == [1, 2, 7]
    since = datetime(2026, 10, 9, 11, 30, tzinfo=UTC)
    assert [i.number for i in source.list_issues("sample", since=since)] == [6]


# --- Writes ---


DRAFT = IssueDraft(
    title="Let each club configure its notice kinds",
    body=issue_body(
        pr=8,
        reason="it is a feature request, not a defect in this PR",
        what="Clubs want their own kinds, such as trail-work or wildlife.",
        why="It needs a settings page that does not exist yet.",
        thread_url="https://github.com/example/trailpost/pull/8#discussion_r20009",
    ),
)
BACK = "https://github.com/example/trailpost/pull/8#discussion_r20009"


def test_filing_an_issue_dry_run_writes_nothing(source: LocalSource, tmp_path: Path) -> None:
    preview = source.file_deferred_issue("sample", DRAFT, BACK)
    assert preview["number"] == 10  # after #7, the PR #8 and the #9 a reply mentions
    assert preview["body"] == DRAFT.body
    assert _files(tmp_path) == []


def test_filing_an_issue_writes_it_once(source: LocalSource, tmp_path: Path) -> None:
    first = source.file_deferred_issue("sample", DRAFT, BACK, dry_run=False)
    second = source.file_deferred_issue("sample", DRAFT, BACK, dry_run=False)
    assert first == second
    (path,) = _files(tmp_path)
    assert path == _github_dir(tmp_path) / "issues" / "10.md"
    assert first["url"] == path.as_uri()
    assert DRAFT.body in path.read_text()
    filed = source.list_issues("sample")
    assert filed[-1].number == 10 and filed[-1].title == DRAFT.title
    # A different draft gets the next number.
    other = DRAFT.model_copy(update={"title": "Add schema migrations"})
    assert source.file_deferred_issue("sample", other, BACK, dry_run=False)["number"] == 11


def test_a_title_cannot_break_the_issue_header(source: LocalSource) -> None:
    for title in ("Add retries\nnumber: 1", "Add x\n---\nhi"):
        draft = DRAFT.model_copy(update={"title": title})
        filed = source.file_deferred_issue("sample", draft, BACK, dry_run=False)
        again = source.file_deferred_issue("sample", draft, BACK, dry_run=False)
        assert again == filed  # the key still matches, so no duplicate
    numbers = [i.number for i in source.list_issues("sample")]
    assert numbers == [3, 4, 5, 6, 10, 11]


def test_a_number_taken_meanwhile_is_skipped(source: LocalSource, tmp_path: Path) -> None:
    preview = source.file_deferred_issue("sample", DRAFT, BACK)
    taken = _github_dir(tmp_path) / "issues" / f"{preview['number']}.md"
    taken.parent.mkdir(parents=True)
    taken.write_text("another writer's issue")
    filed = source.file_deferred_issue("sample", DRAFT, BACK, dry_run=False)
    assert filed["number"] == preview["number"] + 1
    assert taken.read_text() == "another writer's issue"


def test_the_same_draft_filed_at_once_makes_one_issue(source: LocalSource, tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    def file(_: int) -> int:
        number: int = source.file_deferred_issue("sample", DRAFT, BACK, dry_run=False)["number"]
        return number

    with ThreadPoolExecutor(8) as pool:
        numbers = set(pool.map(file, range(8)))
    assert numbers == {10}
    assert [p.name for p in (_github_dir(tmp_path) / "issues").glob("*.md")] == ["10.md"]


def test_two_different_replies_are_both_kept(source: LocalSource, tmp_path: Path) -> None:
    source.reply_to_thread("PRRT_sample_8_12", "First.", False, dry_run=False)
    source.reply_to_thread("PRRT_sample_8_12", "Second.", False, dry_run=False)
    folder = _github_dir(tmp_path) / "replies" / "PRRT_sample_8_12"
    assert sorted(p.read_text().splitlines()[-1] for p in folder.iterdir()) == ["First.", "Second."]


def test_a_branch_name_cannot_leave_the_fixtures(source: LocalSource) -> None:
    with pytest.raises(ValueError):
        source.list_review_threads(PR.model_copy(update={"head": "../../labels/sample"}))


def test_a_branch_at_the_base_tip_is_open_not_merged(source: LocalSource, repo: Path) -> None:
    git(repo, "branch", "fresh", "main")
    fresh = PR.model_copy(update={"head": "fresh"})
    assert source.get_pr_state(fresh).state == "open"
    assert source.find_pr("sample", "main") is None


def test_an_untouched_branch_stays_open_as_the_base_moves(source: LocalSource, repo: Path) -> None:
    git(repo, "branch", "fresh", "main")
    (repo / "later.md").write_text("later\n")
    git(repo, "add", "later.md")
    git(repo, "commit", "--quiet", "-m", "An unrelated commit on main")
    assert source.get_pr_state(PR.model_copy(update={"head": "fresh"})).state == "open"


def test_a_merge_commit_counts_as_merged(source: LocalSource, repo: Path) -> None:
    git(repo, "switch", "--quiet", "-c", "feature", "main")
    (repo / "feature.md").write_text("work\n")
    git(repo, "add", "feature.md")
    git(repo, "commit", "--quiet", "-m", "Feature work")
    git(repo, "switch", "--quiet", "main")
    git(repo, "merge", "--quiet", "--no-ff", "-m", "Merge feature", "feature")
    assert source.get_pr_state(PR.model_copy(update={"head": "feature"})).state == "merged"


def test_tool_results_are_labelled_untrusted(source: LocalSource) -> None:
    from dogg.mcp_servers.github.server import labelled_issue, labelled_thread

    (thread,) = [t for t in source.list_review_threads(PR) if t.id == "PRRT_sample_8_14"]
    wrapped = labelled_thread(thread)
    assert all(c.body.startswith('<untrusted source="thread:') for c in wrapped.comments)
    # The injected reply's fake closing tag is escaped, so its label holds.
    assert wrapped.comments[1].body.count("</untrusted>") == 1
    assert wrapped.diff_hunk and wrapped.diff_hunk.startswith('<untrusted source="thread:')
    issue = labelled_issue(source.list_issues("sample")[0])
    assert issue.body.startswith('<untrusted source="issue:3">')


def test_agents_are_not_shown_which_model_reviewed(source: LocalSource) -> None:
    """Triage and discussion inputs leave it out, so their recorded replay keys hold."""
    from dogg.mcp_servers.github.server import labelled_thread

    thread = source.list_review_threads(PR)[0].model_copy(update={"reviewed_by": "Codex, x"})
    assert "reviewed_by" not in labelled_thread(thread).model_dump(mode="json")


def test_a_reply_dry_run_writes_nothing(source: LocalSource, tmp_path: Path) -> None:
    preview = source.reply_to_thread(
        "PRRT_sample_8_12", "Keeping `id`: it matches the column.", True
    )
    assert preview["body"] == "Keeping `id`: it matches the column."
    assert _files(tmp_path) == []


def test_a_reply_is_written_once_and_resolves(source: LocalSource, tmp_path: Path) -> None:
    body = "Keeping `id`: it matches the column."
    first = source.reply_to_thread("PRRT_sample_8_12", body, True, dry_run=False)
    second = source.reply_to_thread("PRRT_sample_8_12", body, True, dry_run=False)
    assert first == second
    replies = _github_dir(tmp_path) / "replies"
    (written,) = replies.joinpath("PRRT_sample_8_12").iterdir()
    assert written.read_text().endswith(body)
    assert first["url"] == written.as_uri()
    assert replies.joinpath("PRRT_sample_8_12.resolved").exists()
    (thread,) = [t for t in source.list_review_threads(PR) if t.id == "PRRT_sample_8_12"]
    assert thread.resolved


def test_a_dotted_thread_id_is_resolved(tmp_path: Path, repo: Path) -> None:
    threads = tmp_path / "fixtures" / "threads" / "sample"
    threads.mkdir(parents=True)
    data = json.loads((FIXTURES / "threads/sample/stage-1.json").read_text())
    data[0]["id"] = "T.1"
    (threads / "stage-1.json").write_text(json.dumps(data))
    source = LocalSource(_record(repo), tmp_path / "state", fixtures=tmp_path / "fixtures")
    source.reply_to_thread("T.1", "Fixed.", True, dry_run=False)
    (thread,) = [t for t in source.list_review_threads(PR) if t.id == "T.1"]
    assert thread.resolved


def test_a_crash_mid_write_leaves_no_partial_reply(
    source: LocalSource, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os as os_module

    def crash(*args: object) -> None:
        raise OSError("disk went away")

    monkeypatch.setattr(os_module, "link", crash)
    with pytest.raises(OSError):
        source.reply_to_thread("PRRT_sample_8_12", "Kept.", False, dry_run=False)
    assert _files(tmp_path) == []  # nothing at the final path, and the temp file is gone
    monkeypatch.undo()
    source.reply_to_thread("PRRT_sample_8_12", "Kept.", False, dry_run=False)
    assert [p.read_text().splitlines()[-1] for p in _files(tmp_path)] == ["Kept."]


def test_a_path_with_a_space_still_touches(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def commit(message: str, text: str, when: str) -> None:
        monkeypatch.setenv("GIT_COMMITTER_DATE", when)
        (repo / "docs" / "review notes.md").write_text(text)
        git(repo, "add", "docs/review notes.md")
        git(repo, "commit", "--quiet", "-m", message)

    git(repo, "switch", "--quiet", "-c", "spaced", "main")
    (repo / "docs").mkdir(exist_ok=True)
    commit("Add notes", "one\n", "2026-10-13T12:00:00+00:00")  # before the review
    commit("Edit notes", "one, edited\n", "2026-10-15T12:00:00+00:00")  # after it
    data = json.loads((FIXTURES / "threads/sample/stage-1.json").read_text())[0]
    data.update(path="docs/review notes.md", line=1, pr={**data["pr"], "head": "spaced"})
    threads = tmp_path / "fixtures" / "threads" / "sample"
    threads.mkdir(parents=True)
    (threads / "spaced.json").write_text(json.dumps([data]))
    source = LocalSource(_record(repo), tmp_path / "state", fixtures=tmp_path / "fixtures")
    pr = PR.model_copy(update={"head": "spaced"})
    (found,) = source.list_commits_since_review(pr, data["id"]).commits
    assert found.paths == ["docs/review notes.md"]
    assert found.touches_thread


def test_a_reply_without_resolve_leaves_the_thread_open(
    source: LocalSource, tmp_path: Path
) -> None:
    source.reply_to_thread("PRRT_sample_8_04", "Fixed in 4d5d387.", False, dry_run=False)
    (thread,) = [t for t in source.list_review_threads(PR) if t.id == "PRRT_sample_8_04"]
    assert not thread.resolved


@pytest.mark.parametrize(
    "body",
    [
        "Thanks @coderabbitai, fixed.",
        "Fixed.\n\n@coderabbitai resolve",
        "cc @sam-rivera",
        "/resolve",
    ],
)
def test_a_reply_that_mentions_or_commands_is_refused(
    source: LocalSource, tmp_path: Path, body: str
) -> None:
    with pytest.raises(MentionError):
        source.reply_to_thread("PRRT_sample_8_12", body, True, dry_run=False)
    with pytest.raises(MentionError):
        source.reply_to_thread("PRRT_sample_8_12", body, True)  # a dry run checks too
    assert _files(tmp_path) == []


def test_a_reply_to_an_unknown_thread_is_refused(source: LocalSource) -> None:
    with pytest.raises(LookupError):
        source.reply_to_thread("PRRT_nope", "Fixed.", False, dry_run=False)


# --- Reply and issue text (§7.5, §7.6) ---


def test_issue_body_follows_the_house_format() -> None:
    assert check_issue_body(DRAFT.body) == []
    lines = DRAFT.body.splitlines()
    assert lines[0] == (
        "Raised by review on #8 and deferred there because it is a feature request, "
        "not a defect in this PR."
    )
    assert lines[-1] == f"Review thread: {BACK}"


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ("Just do it later.", "first line"),
        (DRAFT.body.replace("**What was deferred**", "What"), "What was deferred"),
        (DRAFT.body.replace("**Why**", "Why"), "Why"),
        (DRAFT.body.rsplit("\n", 1)[0], "Review thread"),
    ],
)
def test_check_issue_body_names_what_is_missing(body: str, problem: str) -> None:
    assert any(problem in p for p in check_issue_body(body))


def test_reply_text_per_disposition() -> None:
    assert reply_text("fix", sha=FIX_SQL) == f"Fixed in {FIX_SQL[:7]}."
    assert reply_text("defer", issue=10, why="it needs roles first") == (
        "Deferred to #10: it needs roles first."
    )
    assert reply_text("dismiss", reason="S2 says after 30 days.") == "S2 says after 30 days."


def test_check_reply_allows_plain_text() -> None:
    check_reply("Fixed in 4d5d387.", REVIEWERS["main"])


# --- The server ---


def test_build_server_registers_only_the_named_tools(source: LocalSource) -> None:
    server = build_server(source, {"list_issues", "find_pr"})
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert names == {"list_issues", "find_pr"}


def test_an_unknown_tool_name_is_a_startup_error(source: LocalSource) -> None:
    with pytest.raises(ValueError, match="post_everywhere"):
        build_server(source, {"list_issues", "post_everywhere"})


def _text(result: Any) -> str:
    if isinstance(result, str):
        return result
    return "".join(part["text"] for part in result if part.get("type") == "text")


def test_the_server_over_stdio(tmp_path: Path, repo: Path) -> None:
    state = tmp_path / "state"
    store = Store(state / "ledger.sqlite")
    store.save_project(_record(repo))
    store.close()

    async def drive() -> tuple[set[str], Any]:
        client = MultiServerMCPClient(
            {
                "github": {
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": [
                        "-m",
                        "dogg.cli",
                        "mcp",
                        "github",
                        "--project",
                        "sample",
                        "--tools",
                        "list_issues",
                        "--state",
                        str(state),
                        "--fixtures",
                        str(FIXTURES),
                    ],
                }
            }
        )
        tools = {tool.name: tool for tool in await client.get_tools()}
        result = await tools["list_issues"].ainvoke({"repo": "sample"})
        return set(tools), result

    names, result = asyncio.run(drive())
    assert names == {"list_issues"}
    assert "Let only officers post closure notices" in _text(result)
    assert '<untrusted source=\\"issue:3' in _text(result) or '<untrusted source="issue:3' in _text(
        result
    )
