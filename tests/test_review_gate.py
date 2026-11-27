"""Task 2.7: the review gate in the graph (spec §3.4, §4.3-4.4, §7.6, S7, S12, S29)."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from dogg.agents.triage import ROLE, AgentProposal, TriageContext, triage_input
from dogg.api.service import ServiceError, Services
from dogg.backends import BackendRequest, ReplayBackend
from dogg.backends.replay import fixture_path
from dogg.conventions.replies import issue_body
from dogg.gitops import git
from dogg.graph.state import initial_state
from dogg.ledger import Ledger
from dogg.mcp_servers.github.source import LocalSource
from dogg.models import GateAnswer, Project, ProjectSources, PrRef, RepoRef, ReviewThread
from dogg.store import ProjectRecord
from tests.support import PLANNING, clone_sample

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LABELS = json.loads((FIXTURES / "labels/sample.json").read_text())
REVIEWERS = LABELS["reviewers"]
FIX_SQL = LABELS["threads"]["PRRT_sample_8_01"]["fix_commit"]
FIX_TITLE = LABELS["threads"]["PRRT_sample_8_02"]["fix_commit"]
TODAY = date(2026, 11, 2)
CONFIG = {"configurable": {"thread_id": "sample"}}


def tid(n: int) -> str:
    return f"PRRT_sample_8_{n:02d}"


THREADS = [tid(n) for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14)]  # 13 is sourcery-ai's
DISMISS = "Not a defect in this PR."
INJECTED_ID = next(k for k, v in LABELS["threads"].items() if v.get("injected"))


def _answer(**fields: Any) -> dict[str, Any]:
    return {
        "disposition": "fix",
        "reason": "The finding is right.",
        "duplicate_of": None,
        "issue_draft": None,
        "candidate_commits": [],
        "reply_draft": "",
        "cites": [],
        **fields,
    }


def _draft(thread: ReviewThread, title: str) -> dict[str, str]:
    url = thread.comments[0].url or thread.id
    body = issue_body(
        pr=8, reason="it is out of scope here", what="The finding.", why="Later.", thread_url=url
    )
    return {"title": title, "body": body}


def _outputs(threads: dict[str, ReviewThread]) -> dict[str, dict[str, Any]]:
    later = "Deferred to #<issue>: it belongs to a later stage."
    return {
        tid(1): {"output": _answer(candidate_commits=[FIX_SQL])},
        tid(2): {"output": _answer(candidate_commits=[FIX_TITLE])},
        tid(3): {"output": _answer()},
        tid(4): {"output": _answer()},
        tid(5): {"output": _answer(disposition="needs_you")},  # a schema error, twice
        tid(6): {"step_limit": {"max_steps": 2, "calls": []}},
        tid(7): {"output": _answer(disposition="defer", duplicate_of=3, reply_draft="")},
        tid(8): {"output": _answer(disposition="defer", duplicate_of=4, reply_draft="")},
        tid(9): {
            "output": _answer(
                disposition="defer",
                issue_draft=_draft(threads[tid(9)], "Let each club configure its notice kinds"),
                reply_draft=later,
            )
        },
        tid(10): {
            "output": _answer(
                disposition="defer",
                issue_draft=_draft(threads[tid(10)], "Page the notice list"),
                reply_draft=later,
            )
        },
        tid(11): {"output": _answer(disposition="dismiss", reply_draft=DISMISS)},
        tid(12): {"output": _answer(disposition="dismiss", reply_draft=DISMISS)},
        tid(14): {"output": _answer(disposition="dismiss", reply_draft=DISMISS)},
    }


class Rig:
    """The sample project with recorded threads, on the replay backend, in one folder."""

    def __init__(self, tmp_path: Path) -> None:
        self.fixtures = tmp_path / "fixtures"
        for part in ("threads", "issues", "labels"):
            shutil.copytree(FIXTURES / part, self.fixtures / part)
        self.repo = clone_sample(tmp_path / "sample")
        self._settle_merge_decisions()
        self._open(tmp_path)
        self.services.store.create_project(self.record)

    def _open(self, root: Path) -> None:
        self.state = root / "state"
        self.replay = root / "replay"
        self.github = self.state / "runs" / "sample" / "github"
        self.services = Services(self.state, today=lambda: TODAY, triage=self.context)
        self.record = ProjectRecord(
            project=Project(
                id="sample",
                repo=RepoRef(path=self.repo, default_branch="main"),
                step=11,
                docs=[],
                sources=ProjectSources(threads="recorded", reviewers=REVIEWERS),
            )
        )

    @classmethod
    def from_template(cls, template: Path, tmp_path: Path) -> Rig:
        """A copy of a template rig's folder, opened on the copy. The project record holds
        the repo's absolute path, so it is saved again with the copy's."""
        root = tmp_path / "rig"
        shutil.copytree(template, root, symlinks=True)
        rig = cls.__new__(cls)
        rig.fixtures = root / "fixtures"
        rig.repo = root / "sample"
        rig._open(root)
        rig.services.store.save_project(rig.record)
        return rig

    def close(self) -> None:
        """Close both sqlite connections, so the folder can be copied or removed."""
        self.services.store.close()
        self.services._saver.conn.close()

    def _settle_merge_decisions(self) -> None:
        """The sample's merge-gate decisions are a doc conflict (S5) and a decision with no
        options (S11), which only the doc can settle. Move both to a later phase, so only
        review threads block this gate."""
        git(self.repo, "switch", "--quiet", PLANNING)
        spec = self.repo / "spec" / "README.md"
        text = spec.read_text()
        for phrase in ("| Before merge |", "| Before the PR merges |"):
            assert phrase in text
            text = text.replace(phrase, "| Phase 2 |")
        spec.write_text(text)
        git(self.repo, "commit", "--quiet", "-am", "Move S5 and S11 to phase 2")
        git(self.repo, "switch", "--quiet", "main")

    def context(self, record: ProjectRecord, ledger: Ledger) -> TriageContext:
        source = LocalSource(record, self.state, fixtures=self.fixtures)
        backends = [ReplayBackend(self.replay)]
        return TriageContext(record.project.id, backends, source, ledger, search=lambda q: [])

    def threads(self) -> dict[str, ReviewThread]:
        ctx = self.context(self.record, self.services.ledger)
        found = ctx.source.list_review_threads(PrRef.model_validate(LABELS["pr"]))
        return {t.id: t for t in found}

    def record_outputs(self, only: Callable[[str], bool] = lambda _: True) -> None:
        ctx = self.context(self.record, self.services.ledger)
        threads = self.threads()
        for thread_id, record in _outputs(threads).items():
            if not only(thread_id):
                continue
            data = triage_input(ctx, threads[thread_id])
            request = BackendRequest(ROLE, ctx.prompt, data, AgentProposal)
            path = fixture_path(self.replay, request)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record), encoding="utf-8")

    def start(self, stage: str = "1") -> dict[str, Any]:
        stages = ["1", "2", "3"]
        state = initial_state("sample", 11, stages)
        state["roadmap_stage"] = stage
        self.services._graph.invoke(state, CONFIG, durability="sync")
        return self.pending()

    def pending(self) -> dict[str, Any]:
        pending = self.services.get_project("sample")["pending"]
        assert pending is not None
        return pending  # type: ignore[no-any-return]

    def answer(self, seen: dict[str, str] | None = None, **fields: Any) -> dict[str, Any]:
        return self.services.resume("sample", GateAnswer(**fields), seen=seen)

    def rows(self) -> dict[str, dict[str, Any]]:
        return {row["thread"]["id"]: row for row in self.services.threads("sample")}

    def thread_blockers(self) -> set[str]:
        return {b["ref"] for b in self.pending()["blockers"] if b["kind"] == "unaddressed_thread"}

    def replies(self, thread_id: str) -> list[str]:
        folder = self.github / "replies" / thread_id
        return sorted(p.read_text().partition("\n")[2] for p in folder.glob("*.md"))

    def issues(self) -> list[Path]:
        return sorted((self.github / "issues").glob("*.md"))


@pytest.fixture
def rig(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Rig]:
    """A copy of the triaged template, at the merge gate. A test marked `fresh` gets a new
    rig with nothing recorded and not started, for a start of its own."""
    if request.node.get_closest_marker("fresh"):
        rig = Rig(tmp_path)
    else:
        rig = Rig.from_template(request.getfixturevalue("triaged_template"), tmp_path)
    yield rig
    rig.close()


def _accept(*ids: str, **extra: Any) -> list[dict[str, Any]]:
    return [{"thread_id": i, "verdict": "accept", **extra} for i in ids]


def _dismiss_edit(rig: Rig, thread_id: str, reply: str = DISMISS) -> dict[str, Any]:
    edited = {
        "thread_id": thread_id,
        "disposition": "dismiss",
        "reason": "Not worth changing now.",
        "reply_draft": reply,
    }
    return {"thread_id": thread_id, "verdict": "edit", "edited": edited}


ACCEPTABLE = [tid(n) for n in (7, 8, 9, 10, 11, 12, 14)]


# --- Steps 11 and 12 ---


def test_triage_runs_on_every_configured_thread_and_the_gate_lists_them(rig: Rig) -> None:
    payload = rig.pending()
    assert payload["gate"] == "before:merge:stage-1"
    assert rig.thread_blockers() == set(THREADS)
    rows = rig.rows()
    assert set(rows) == set(THREADS)
    assert rows[tid(5)]["proposal"] is None and "after one retry" in rows[tid(5)]["error"]
    assert '"needs_you"' in rows[tid(5)]["raw"]
    assert rows[tid(6)]["proposal"]["disposition"] == "needs_you"
    assert {p["thread_id"] for p in payload["proposals"]} == set(THREADS) - {tid(5)}
    assert rig.services.get_project("sample")["state"]["pr"]["number"] == 8


@pytest.mark.fresh
def test_with_no_pr_yet_the_project_waits_and_a_refresh_finds_it(rig: Rig) -> None:
    payload = rig.start(stage="2")
    assert payload["gate"] == "step:11"
    assert [b["kind"] for b in payload["blockers"]] == ["waiting_external"]
    assert rig.answer()["at_gate"] is None  # Refresh: still no branch
    git(rig.repo, "branch", "stage-2", "main")
    result = rig.answer()
    # No threads are recorded for stage-2, so its merge gate passes and step 13 waits.
    assert result["step"] == 13
    assert rig.services.get_project("sample")["state"]["pr"]["head"] == "stage-2"


# --- Answers ---


def test_approvals_write_replies_and_issues_and_the_gate_passes(rig: Rig) -> None:
    rig.answer(triage=_accept(*ACCEPTABLE))
    for thread_id in (tid(7), tid(8)):
        (reply,) = rig.replies(thread_id)
        assert reply.startswith(f"Deferred to #{3 if thread_id == tid(7) else 4}: ")
    assert len(rig.issues()) == 2
    numbers = sorted(int(p.stem) for p in rig.issues())
    assert rig.replies(tid(9)) == [f"Deferred to #{numbers[0]}: it belongs to a later stage."]
    for thread_id in (tid(11), tid(12), tid(14)):
        assert rig.replies(thread_id) == [DISMISS]
    for thread_id in ACCEPTABLE:  # resolve_after_reply (S12)
        assert (rig.github / "replies" / f"{thread_id}.resolved").exists()
    assert rig.thread_blockers() == {tid(n) for n in (1, 2, 3, 4, 5, 6)}

    # Confirming the two known fixes, already on the head, writes their replies.
    rig.answer(
        triage=[
            *_accept(tid(1), confirmed_commit=FIX_SQL),
            *_accept(tid(2), confirmed_commit=FIX_TITLE[:7]),
        ]
    )
    assert rig.replies(tid(1)) == [f"Fixed in {FIX_SQL[:7]}."]
    assert rig.replies(tid(2)) == [f"Fixed in {FIX_TITLE[:7]}."]
    assert rig.rows()[tid(1)]["addressing"]["how"] == "fix_commit"
    assert rig.thread_blockers() == {tid(3), tid(4), tid(5), tid(6)}

    # An accept on needs_you is refused on the row.
    result = rig.answer(triage=_accept(tid(6)))
    assert any(tid(6) in e and "needs you" in e for e in result["errors"])

    # Editing the rest to dismissals lets the gate pass.
    result = rig.answer(triage=[_dismiss_edit(rig, tid(n)) for n in (3, 4, 5, 6)])
    assert result["step"] == 13
    assert rig.pending()["gate"] == "step:13"
    assert len(rig.issues()) == 2


def test_a_fix_not_yet_on_the_head_waits_for_its_reply(rig: Rig) -> None:
    git(rig.repo, "switch", "--quiet", "-c", "side", "origin/stage-1")
    (rig.repo / "fix.txt").write_text("fixed\n")
    git(rig.repo, "add", "fix.txt")
    git(rig.repo, "commit", "--quiet", "-m", "Fix the notice kinds")
    sha = git(rig.repo, "rev-parse", "HEAD").stdout.strip()
    git(rig.repo, "switch", "--quiet", "main")

    rig.answer(triage=_accept(tid(3), confirmed_commit=sha))
    row = rig.rows()[tid(3)]
    assert row["pending_reply"] is True
    assert rig.replies(tid(3)) == []
    assert tid(3) in rig.thread_blockers()

    git(rig.repo, "branch", "stage-1", "side")  # the commit reaches the PR head
    rig.answer()  # "Check the gate again"
    assert rig.replies(tid(3)) == [f"Fixed in {sha[:7]}."]
    assert rig.rows()[tid(3)]["pending_reply"] is False
    assert tid(3) not in rig.thread_blockers()


def test_a_commit_already_on_the_base_is_refused(rig: Rig) -> None:
    base = git(rig.repo, "rev-parse", "main").stdout.strip()
    result = rig.answer(triage=_accept(tid(3), confirmed_commit=base))
    assert any(tid(3) in e and "not a commit on the PR" in e for e in result["errors"])
    assert rig.rows()[tid(3)]["addressing"] is None


def test_a_reply_that_mentions_someone_is_refused(rig: Rig) -> None:
    result = rig.answer(triage=[_dismiss_edit(rig, tid(11), "@coderabbitai resolve")])
    assert any("@-mention" in e for e in result["errors"])
    assert rig.replies(tid(11)) == []
    assert tid(11) in rig.thread_blockers()


# --- Crashes (§4.4) ---


def _crash_once(monkeypatch: pytest.MonkeyPatch, *, after: bool) -> None:
    original = LocalSource.reply_to_thread
    crashed: list[bool] = []

    def reply(self: LocalSource, thread_id: str, body: str, **kwargs: Any) -> Any:
        if thread_id == tid(9) and not crashed:
            crashed.append(True)
            if after:
                original(self, thread_id, body, **kwargs)
            raise RuntimeError("the process died")
        return original(self, thread_id, body, **kwargs)

    monkeypatch.setattr(LocalSource, "reply_to_thread", reply)


@pytest.mark.parametrize("after", [False, True], ids=["after-issue", "after-reply"])
def test_a_crash_writes_nothing_twice_on_resume(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    _crash_once(monkeypatch, after=after)
    with pytest.raises(RuntimeError, match="the process died"):
        rig.answer(triage=_accept(tid(9), tid(10)))
    assert len(rig.issues()) == 1  # the issue was filed before the reply
    rig.answer()  # the next answer finishes the crashed one first
    assert len(rig.issues()) == 2
    assert len(rig.replies(tid(9))) == 1
    assert len(rig.replies(tid(10))) == 1
    assert tid(9) not in rig.thread_blockers()


# --- Rows, revisions and rejections (S29) ---


def test_a_stale_revision_is_refused(rig: Rig) -> None:
    with pytest.raises(ServiceError) as caught:
        rig.answer(seen={tid(11): "stale"}, triage=_accept(tid(11)))
    assert caught.value.status == 409
    assert rig.replies(tid(11)) == []
    revision = rig.rows()[tid(11)]["revision"]
    rig.answer(seen={tid(11): revision}, triage=_accept(tid(11)))
    assert rig.replies(tid(11)) == [DISMISS]


def test_a_rejected_row_waits_for_an_edit(rig: Rig) -> None:
    before = rig.rows()[tid(11)]["revision"]
    rig.answer(triage=[{"thread_id": tid(11), "verdict": "reject"}])
    row = rig.rows()[tid(11)]
    assert row["proposal"] is None and row["rejected"] is True
    assert row["revision"] != before
    assert tid(11) in rig.thread_blockers()

    # Moving back to step 11 finds the PR and triages again, but not the rejected thread.
    rig.answer(move_to_step=11)
    assert rig.rows()[tid(11)]["proposal"] is None
    assert rig.rows()[tid(12)]["proposal"] is not None

    # A new comment on the thread does not triage it again either; the row shows it.
    path = rig.fixtures / "threads" / "sample" / "stage-1.json"
    data = json.loads(path.read_text())
    entry = next(t for t in data if t["id"] == tid(11))
    entry["comments"].append(
        {
            "author": "coderabbitai[bot]",
            "body": "Still applies.",
            "created_at": "2026-11-01T00:00:00Z",
        }
    )
    path.write_text(json.dumps(data))
    rig.answer(move_to_step=11)
    row = rig.rows()[tid(11)]
    assert row["proposal"] is None and row["rejected"] is True
    assert row["thread"]["comments"][-1]["body"] == "Still applies."

    # An edit, against the row's revision, applies and clears the rejection.
    rig.answer(seen={tid(11): row["revision"]}, triage=[_dismiss_edit(rig, tid(11))])
    row = rig.rows()[tid(11)]
    assert row["rejected"] is False
    assert row["addressing"]["how"] == "dismissal"
    assert rig.replies(tid(11)) == [DISMISS]


def test_an_answer_for_a_thread_twice_is_refused(rig: Rig) -> None:
    with pytest.raises(ServiceError) as caught:
        rig.answer(triage=[*_accept(tid(11)), {"thread_id": tid(11), "verdict": "reject"}])
    assert caught.value.status == 422


# --- From the branch review ---


def _side_commit(rig: Rig) -> str:
    """A commit off the PR head that is not on it yet."""
    git(rig.repo, "switch", "--quiet", "-c", "side", "origin/stage-1")
    (rig.repo / "fix.txt").write_text("fixed\n")
    git(rig.repo, "add", "fix.txt")
    git(rig.repo, "commit", "--quiet", "-m", "Fix the notice kinds")
    sha = git(rig.repo, "rev-parse", "HEAD").stdout.strip()
    git(rig.repo, "switch", "--quiet", "main")
    return sha


@pytest.mark.fresh
def test_a_failed_triage_is_tried_again_after_an_answer(rig: Rig) -> None:
    rig.record_outputs(only=lambda t: t != tid(3))
    rig.start()
    assert "No replay fixture" in rig.rows()[tid(3)]["error"]
    rig.record_outputs(only=lambda t: t == tid(3))
    rig.answer()  # "Check the gate again"
    row = rig.rows()[tid(3)]
    assert row["error"] is None and row["proposal"]["disposition"] == "fix"


def test_a_thread_that_arrives_after_triage_is_triaged(rig: Rig) -> None:
    path = rig.fixtures / "threads" / "sample" / "stage-1.json"
    data = json.loads(path.read_text())
    late = {**next(t for t in data if t["id"] == tid(12)), "id": "PRRT_sample_8_99"}
    path.write_text(json.dumps([*data, late]))
    rig.answer()
    row = rig.rows()["PRRT_sample_8_99"]
    # Triaged (no recording, so the row says why), not left as "not triaged yet".
    assert row["error"] and "No replay fixture" in row["error"]


def test_a_pending_fix_can_be_rejected_and_never_replies(rig: Rig) -> None:
    sha = _side_commit(rig)
    rig.answer(triage=_accept(tid(3), confirmed_commit=sha))
    assert rig.rows()[tid(3)]["pending_reply"] is True
    rig.answer(triage=[{"thread_id": tid(3), "verdict": "reject"}])
    row = rig.rows()[tid(3)]
    assert row["addressing"] is None and row["rejected"] is True
    git(rig.repo, "branch", "stage-1", "side")  # the wrong commit reaches the head anyway
    rig.answer()
    assert rig.replies(tid(3)) == []
    assert tid(3) in rig.thread_blockers()


def test_a_pending_fix_can_be_edited_to_a_dismissal(rig: Rig) -> None:
    sha = _side_commit(rig)
    rig.answer(triage=_accept(tid(3), confirmed_commit=sha))
    rig.answer(triage=[_dismiss_edit(rig, tid(3))])
    assert rig.rows()[tid(3)]["addressing"]["how"] == "dismissal"
    assert rig.replies(tid(3)) == [DISMISS]


def test_an_addressed_thread_is_not_answered_again(rig: Rig) -> None:
    rig.answer(triage=_accept(tid(11)))
    result = rig.answer(triage=[_dismiss_edit(rig, tid(11), "Something else.")])
    assert any("already addressed" in e for e in result["errors"])
    assert rig.replies(tid(11)) == [DISMISS]


def test_a_defer_whose_reply_mentions_someone_files_no_issue(rig: Rig) -> None:
    threads = rig.threads()
    edited = {
        "thread_id": tid(9),
        "disposition": "defer",
        "reason": "Later.",
        "issue_draft": _draft(threads[tid(9)], "Let each club configure its notice kinds"),
        "reply_draft": "Deferred to #<issue>: later. @coderabbitai resolve",
    }
    result = rig.answer(triage=[{"thread_id": tid(9), "verdict": "edit", "edited": edited}])
    assert any("@-mention" in e for e in result["errors"])
    assert rig.issues() == []


def test_a_defer_reply_names_the_issue_it_records(rig: Rig) -> None:
    edited = {
        "thread_id": tid(7),
        "disposition": "defer",
        "reason": "Covered elsewhere.",
        "duplicate_of": 3,
        "reply_draft": "Deferred to #30: covered elsewhere.",
    }
    rig.answer(triage=[{"thread_id": tid(7), "verdict": "edit", "edited": edited}])
    (reply,) = rig.replies(tid(7))
    assert reply.startswith("Deferred to #3: ")
    assert rig.rows()[tid(7)]["addressing"]["ref"] == "3"


def test_flags_stay_on_a_row_after_its_proposal_is_rejected(rig: Rig) -> None:
    rig.answer(triage=[{"thread_id": INJECTED_ID, "verdict": "reject"}])
    row = rig.rows()[INJECTED_ID]
    assert row["proposal"] is None
    assert "override_instructions" in row["flags"]
    rig.answer(triage=[_dismiss_edit(rig, INJECTED_ID)])
    assert "override_instructions" in rig.rows()[INJECTED_ID]["flags"]


def test_a_fix_dropped_from_the_head_can_be_replaced(rig: Rig) -> None:
    sha = _side_commit(rig)
    git(rig.repo, "branch", "stage-1", "side")  # the fix is on the head
    rig.answer(triage=_accept(tid(3), confirmed_commit=sha))
    assert rig.replies(tid(3)) == [f"Fixed in {sha[:7]}."]
    assert tid(3) not in rig.thread_blockers()

    git(rig.repo, "branch", "--force", "stage-1", "origin/stage-1")  # a rebase drops it
    rig.answer()
    row = rig.rows()[tid(3)]
    assert row["fix_lost"] is True and row["addressed"] is False
    assert tid(3) in rig.thread_blockers()
    result = rig.answer(triage=_accept(tid(3)))
    assert any("edit or reject" in e for e in result["errors"])

    # The developer replaces it with a dismissal (or a new fix); the gate stops blocking on it.
    rig.answer(triage=[_dismiss_edit(rig, tid(3))])
    row = rig.rows()[tid(3)]
    assert row["addressing"]["how"] == "dismissal" and row["addressed"] is True
    assert tid(3) not in rig.thread_blockers()


def test_a_fix_dropped_from_the_head_can_be_rejected(rig: Rig) -> None:
    sha = _side_commit(rig)
    git(rig.repo, "branch", "stage-1", "side")
    rig.answer(triage=_accept(tid(3), confirmed_commit=sha))
    git(rig.repo, "branch", "--force", "stage-1", "origin/stage-1")
    rig.answer(triage=[{"thread_id": tid(3), "verdict": "reject"}])
    row = rig.rows()[tid(3)]
    assert row["addressing"] is None and row["rejected"] is True


@pytest.mark.fresh
def test_a_triage_answer_does_not_retry_failed_threads(rig: Rig) -> None:
    rig.record_outputs(only=lambda t: t != tid(3))
    rig.start()
    rig.record_outputs(only=lambda t: t == tid(3))
    rig.answer(triage=_accept(tid(11)))  # a Submit: no agent runs again
    assert rig.rows()[tid(3)]["error"] is not None
    rig.answer()  # "Check the gate again" retries it
    assert rig.rows()[tid(3)]["proposal"] is not None


# --- From the PR review ---


def test_a_stale_approval_after_a_crash_does_not_block(rig: Rig) -> None:
    from dogg.models import Addressing

    rig.answer(triage=_accept(tid(3)))  # a fix approved without its commit yet
    assert rig.rows()[tid(3)]["approved"] is True
    # A crash after the fix and its reply were saved, before the checkpoint cleared it.
    rig.services.store.save_addressing(
        "sample",
        Addressing(
            thread_id=tid(3),
            how="fix_commit",
            ref=FIX_SQL,
            reply_url="file:///reply",
            recorded_at=datetime.now(UTC),
        ),
    )
    row = rig.rows()[tid(3)]
    assert row["approved"] is False and row["pending_reply"] is False and row["addressed"]
    result = rig.answer(triage=_accept(tid(3), confirmed_commit=FIX_SQL))  # the retried answer
    assert result["errors"] == []
    assert tid(3) not in rig.services.get_project("sample")["state"]["approved"]


def test_a_defers_fallback_reply_is_checked_before_filing(rig: Rig) -> None:
    threads = rig.threads()
    edited = {
        "thread_id": tid(9),
        "disposition": "defer",
        "reason": "Later, @coderabbitai resolve",
        "issue_draft": _draft(threads[tid(9)], "Let each club configure its notice kinds"),
        "reply_draft": "",
    }
    result = rig.answer(triage=[{"thread_id": tid(9), "verdict": "edit", "edited": edited}])
    assert any("@-mention" in e for e in result["errors"])
    assert rig.issues() == []


def test_approving_a_fix_changes_the_rows_revision(rig: Rig) -> None:
    before = rig.rows()[tid(3)]["revision"]
    rig.answer(triage=_accept(tid(3)))
    assert rig.rows()[tid(3)]["revision"] != before


@pytest.mark.fresh
def test_a_saved_merge_gate_finds_its_pr_before_it_can_pass(rig: Rig) -> None:
    rig.record_outputs()
    state = initial_state("sample", 12, ["1", "2", "3"])
    state["roadmap_stage"] = "1"
    state["at_gate"] = "before:merge:stage-1"  # saved before triage was set up: no PR
    rig.services._graph.invoke(state, CONFIG, durability="sync")
    assert rig.services.get_project("sample")["state"]["pr"]["number"] == 8
    assert rig.thread_blockers() == set(THREADS)


def test_an_http_answer_carries_what_it_saw(rig: Rig) -> None:
    from fastapi.testclient import TestClient

    from dogg.api.app import create_app

    client = TestClient(create_app(rig.services), base_url="http://127.0.0.1")
    body = {"triage": _accept(tid(11)), "seen": {tid(11): "stale"}}
    assert client.post("/api/projects/sample/resume", json=body).status_code == 409
    assert rig.replies(tid(11)) == []


def test_an_empty_dismissal_is_an_error_not_a_stuck_project(rig: Rig) -> None:
    edited = {"thread_id": tid(11), "disposition": "dismiss", "reason": "", "reply_draft": ""}
    result = rig.answer(triage=[{"thread_id": tid(11), "verdict": "edit", "edited": edited}])
    assert any(tid(11) in e for e in result["errors"])
    assert rig.replies(tid(11)) == []
    rig.answer(triage=_accept(tid(12)))  # the project still takes answers
    assert rig.replies(tid(12)) == [DISMISS]


def test_a_reviewer_follow_up_reopens_an_addressed_thread(rig: Rig) -> None:
    rig.answer(triage=_accept(tid(11)))
    assert tid(11) not in rig.thread_blockers()
    path = rig.fixtures / "threads" / "sample" / "stage-1.json"
    data = json.loads(path.read_text())
    entry = next(t for t in data if t["id"] == tid(11))
    later = datetime.now(UTC).isoformat()  # after the reply was written
    entry["comments"].append(
        {
            "author": "copilot-pull-request-reviewer[bot]",
            "body": "No, it is a bug.",
            "created_at": later,
        }
    )
    path.write_text(json.dumps(data))
    rig.answer()  # the next read: the thread goes back through triage (§7.6)
    row = rig.rows()[tid(11)]
    assert row["followed_up"] is True and row["addressed"] is False
    assert tid(11) in rig.thread_blockers()
    rig.answer(triage=[_dismiss_edit(rig, tid(11), "Still not a defect: see the spec.")])
    assert rig.rows()[tid(11)]["addressed"] is True  # the new reply answers the follow-up
    assert len(rig.replies(tid(11))) == 2


def test_a_saved_answer_with_a_stale_revision_is_not_replayed(rig: Rig) -> None:
    from langgraph.types import Command

    # As if saved before a crash, then replayed: the graph itself checks what was seen.
    answer = GateAnswer(triage=_accept(tid(11)), seen={tid(11): "stale"})
    rig.services._graph.invoke(Command(resume=answer.model_dump(mode="json")), CONFIG)
    errors = rig.services.get_project("sample")["state"]["errors"]
    assert any("changed after it was shown" in e for e in errors)
    assert rig.replies(tid(11)) == []


def test_a_defer_draft_naming_its_issue_is_checked_before_filing(rig: Rig) -> None:
    threads = rig.threads()
    edited = {
        "thread_id": tid(9),
        "disposition": "defer",
        "reason": "Later",
        "issue_draft": _draft(threads[tid(9)], "Let each club configure its notice kinds"),
        "reply_draft": "Deferred to #10: @coderabbitai resolve",
    }
    result = rig.answer(triage=[{"thread_id": tid(9), "verdict": "edit", "edited": edited}])
    assert any("@-mention" in e for e in result["errors"])
    assert rig.issues() == []


def test_a_partial_batch_replays_with_its_revisions(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = rig.rows()
    seen = {t: rows[t]["revision"] for t in (tid(11), tid(12), tid(1))}
    original = LocalSource.reply_to_thread
    crashed: list[bool] = []

    def reply(self: LocalSource, thread_id: str, body: str, **kwargs: Any) -> Any:
        if thread_id == tid(12) and not crashed:
            crashed.append(True)
            raise RuntimeError("the process died")
        return original(self, thread_id, body, **kwargs)

    monkeypatch.setattr(LocalSource, "reply_to_thread", reply)
    answers = [*_accept(tid(11)), *_accept(tid(1), confirmed_commit=FIX_SQL), *_accept(tid(12))]
    with pytest.raises(RuntimeError, match="the process died"):
        rig.answer(seen=seen, triage=answers)
    assert rig.replies(tid(11)) == [DISMISS]  # written before the crash
    result = rig.answer()  # the saved answer is replayed first
    assert not any("changed after it was shown" in e for e in result["errors"])
    assert rig.replies(tid(11)) == [DISMISS]
    assert rig.replies(tid(12)) == [DISMISS]
    assert rig.replies(tid(1)) == [f"Fixed in {FIX_SQL[:7]}."]
    assert not {tid(1), tid(11), tid(12)} & rig.thread_blockers()


@pytest.mark.fresh
def test_an_addressing_from_another_pr_does_not_break_triage(rig: Rig) -> None:
    from dogg.models import Addressing

    rig.services.store.save_addressing(
        "sample",
        Addressing(
            thread_id="PRRT_earlier_stage_01",
            how="dismissal",
            ref="Not a defect.",
            reply_url="file:///reply",
            recorded_at=datetime.now(UTC),
        ),
    )
    rig.record_outputs()
    rig.start()
    assert rig.thread_blockers() == set(THREADS)


def test_a_pending_fix_is_not_replied_after_a_reviewer_follow_up(rig: Rig) -> None:
    sha = _side_commit(rig)
    rig.answer(triage=_accept(tid(3), confirmed_commit=sha))  # saved; the reply waits
    path = rig.fixtures / "threads" / "sample" / "stage-1.json"
    data = json.loads(path.read_text())
    entry = next(t for t in data if t["id"] == tid(3))
    entry["comments"].append(
        {
            "author": "coderabbitai[bot]",
            "body": "That commit doesn't close the connection.",
            "created_at": datetime.now(UTC).isoformat(),
        }
    )
    path.write_text(json.dumps(data))
    git(rig.repo, "branch", "stage-1", "side")  # the commit reaches the head after the comment
    rig.answer()
    assert rig.replies(tid(3)) == []  # no "Fixed in" against the changed thread
    row = rig.rows()[tid(3)]
    assert row["followed_up"] is True and tid(3) in rig.thread_blockers()


def test_a_follow_ups_fresh_proposal_can_be_accepted(rig: Rig) -> None:
    rig.answer(triage=_accept(tid(11)))
    path = rig.fixtures / "threads" / "sample" / "stage-1.json"
    data = json.loads(path.read_text())
    entry = next(t for t in data if t["id"] == tid(11))
    entry["comments"].append(
        {
            "author": "copilot-pull-request-reviewer[bot]",
            "body": "Are you sure?",
            "created_at": datetime.now(UTC).isoformat(),
        }
    )
    path.write_text(json.dumps(data))
    rig.record_outputs(only=lambda t: t == tid(11))  # triage's answer for the new input
    rig.answer()  # the follow-up is triaged again
    assert rig.rows()[tid(11)]["proposal"]["disposition"] == "dismiss"
    result = rig.answer(triage=_accept(tid(11)))
    assert result["errors"] == []
    assert rig.rows()[tid(11)]["addressed"] is True
    assert len(rig.replies(tid(11))) == 2  # a new reply for the follow-up, even with the same text


def _follow_up(rig: Rig, thread_id: str, body: str = "Are you sure?") -> None:
    path = rig.fixtures / "threads" / "sample" / "stage-1.json"
    data = json.loads(path.read_text())
    entry = next(t for t in data if t["id"] == thread_id)
    entry["comments"].append(
        {"author": "coderabbitai[bot]", "body": body, "created_at": datetime.now(UTC).isoformat()}
    )
    path.write_text(json.dumps(data))


def test_a_crash_replay_does_not_reply_after_a_follow_up(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(rig.repo, "branch", "stage-1", "origin/stage-1")
    seen = {tid(1): rig.rows()[tid(1)]["revision"]}
    original = LocalSource.reply_to_thread

    def reply(self: LocalSource, thread_id: str, body: str, **kwargs: Any) -> Any:
        raise RuntimeError("the process died")  # after the fix record, before its reply

    monkeypatch.setattr(LocalSource, "reply_to_thread", reply)
    with pytest.raises(RuntimeError):
        rig.answer(seen=seen, triage=_accept(tid(1), confirmed_commit=FIX_SQL))
    monkeypatch.setattr(LocalSource, "reply_to_thread", original)
    _follow_up(rig, tid(1), "That commit is not the fix.")
    rig.answer()  # the saved answer is replayed first
    assert rig.replies(tid(1)) == []
    assert tid(1) in rig.thread_blockers()


def test_a_replayed_rejection_is_not_reported_as_a_change(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = rig.rows()
    seen = {t: rows[t]["revision"] for t in (tid(12), tid(11))}
    original = LocalSource.reply_to_thread
    crashed: list[bool] = []

    def reply(self: LocalSource, thread_id: str, body: str, **kwargs: Any) -> Any:
        if thread_id == tid(11) and not crashed:
            crashed.append(True)
            raise RuntimeError("the process died")
        return original(self, thread_id, body, **kwargs)

    monkeypatch.setattr(LocalSource, "reply_to_thread", reply)
    answers = [{"thread_id": tid(12), "verdict": "reject"}, *_accept(tid(11))]
    with pytest.raises(RuntimeError):
        rig.answer(seen=seen, triage=answers)
    state = rig.services.get_project("sample")["state"]
    assert tid(12) in state["proposals"]  # the checkpoint still holds the proposal
    rig.services._graph.invoke(None, CONFIG, durability="sync")  # the replay alone
    errors = rig.services.get_project("sample")["state"]["errors"]
    assert not any("changed after it was shown" in e for e in errors)
    assert rig.rows()[tid(12)]["rejected"] is True
    assert tid(12) not in rig.services.get_project("sample")["state"]["proposals"]
    assert rig.replies(tid(11)) == [DISMISS]


def test_a_comment_after_a_proposal_sends_it_back_to_triage(rig: Rig) -> None:
    _follow_up(rig, tid(12), "One more thing.")
    result = rig.answer(triage=_accept(tid(12)))  # the old proposal is not applied
    assert any("newer than its proposal" in e for e in result["errors"])
    assert rig.replies(tid(12)) == []
    rig.record_outputs(only=lambda t: t == tid(12))
    rig.answer()  # Check the gate again: triaged anew
    rig.answer(triage=_accept(tid(12)))
    assert len(rig.replies(tid(12))) == 1 and tid(12) not in rig.thread_blockers()


# --- The template (stage 2.5) ---


def test_a_copy_of_the_template_is_independent(triaged_template: Path, tmp_path: Path) -> None:
    first = Rig.from_template(triaged_template, tmp_path / "first")
    second = Rig.from_template(triaged_template, tmp_path / "second")
    try:
        first.answer(triage=_accept(tid(11)))
        assert first.replies(tid(11)) == [DISMISS]
        assert second.replies(tid(11)) == []
        assert second.rows()[tid(11)]["addressing"] is None
        assert not (triaged_template / "state" / "runs" / "sample" / "github").exists()
    finally:
        first.close()
        second.close()


def test_a_copy_holds_no_path_back_to_the_template(rig: Rig, triaged_template: Path) -> None:
    template = str(triaged_template)
    record = rig.services.store.get_project("sample")
    assert record is not None and record.project.repo.path == rig.repo
    state = json.dumps(rig.services.get_project("sample"), default=str)
    assert template not in state
    for path in rig.replay.rglob("*.json"):
        assert template not in path.read_text()
    assert template not in (rig.repo / ".git" / "config").read_text()
    assert rig.rows()[tid(11)]["thread"]["id"] == tid(11)  # reads its own fixtures
