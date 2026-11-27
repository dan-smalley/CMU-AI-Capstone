"""Task 2.8: the threads endpoint and the review triage view (spec §10.1-10.2)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from dataclasses import astuple
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from nicegui import core, ui
from nicegui.testing.general import nicegui_reset_globals, prepare_simulation
from nicegui.testing.user import User

from dogg.api.app import create_app
from dogg.ui.triage import TriagePage, flag_sentence
from tests.test_review_gate import DISMISS, INJECTED_ID, Rig, tid

# Polls 0.05 s apart, so this waits up to 20 s. A wait after a Submit or a recheck covers a
# real service call (git reads, doc parsing), which under a parallel run can take more than
# the 2.5 s that 50 polls allowed. It returns as soon as the condition holds.
SERVICE_WAIT = 400

LOCAL = "http://127.0.0.1"


@pytest.fixture
def rig(triaged_template: Path, tmp_path: Path) -> Rig:
    """A copy of the triaged template, at the merge gate; `user` closes it."""
    return Rig.from_template(triaged_template, tmp_path)


@pytest_asyncio.fixture
async def user(rig: Rig) -> AsyncIterator[User]:
    from dogg.ui.inbox import register_pages

    with nicegui_reset_globals():
        os.environ["NICEGUI_USER_SIMULATION"] = "true"
        try:
            register_pages(rig.services)
            prepare_simulation()
            ui.run(storage_secret="test")
            async with (
                core.app.router.lifespan_context(core.app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(core.app), base_url="http://test"
                ) as client,
            ):
                yield User(client)
        finally:
            os.environ.pop("NICEGUI_USER_SIMULATION", None)
    # A page read may still be running on a worker thread; it holds the lock while it reads.
    with rig.services._lock:
        rig.close()


# --- The endpoint ---


def test_the_threads_endpoint_lists_rows(rig: Rig) -> None:
    client = TestClient(create_app(rig.services), base_url=LOCAL)
    rows = client.get("/api/projects/sample/threads").json()
    assert len(rows) == 13
    row = next(r for r in rows if r["thread"]["id"] == tid(11))
    assert row["proposal"]["disposition"] == "dismiss"
    assert row["revision"] and row["addressing"] is None
    assert client.get("/api/projects/sample/threads?pr=8").json() == rows
    assert client.get("/api/projects/sample/threads?pr=stage-1").json() == rows
    assert client.get("/api/projects/sample/threads?pr=9").json() == []
    assert client.get("/api/projects/nope/threads").status_code == 404


def test_a_file_level_thread_shows_its_path_alone() -> None:
    from dogg.ui.triage import _where_in

    assert _where_in({"path": "test/ci.test.ts", "line": None}) == "test/ci.test.ts"
    assert _where_in({"path": "a.py", "line": 3}) == "a.py:3"
    assert _where_in({"path": None}) == "general"


def test_the_reviewer_line_names_the_model_when_known() -> None:
    from dogg.ui.triage import _reviewer_line

    thread = {"reviewer": "dogg-reviewer", "reviewed_by": "Codex, gpt-6.1-sol"}
    assert _reviewer_line(thread) == "dogg-reviewer (Codex, gpt-6.1-sol)"
    assert _reviewer_line({"reviewer": "octocat"}) == "octocat"


def test_submit_says_it_starts_the_fix_run_when_a_fix_is_accepted() -> None:
    from dogg.ui.triage import RowDraft, submit_label

    rows = {
        "t1": {"proposal": {"disposition": "fix"}, "rejected": False},
        "t2": {"proposal": {"disposition": "dismiss"}, "rejected": False},
    }
    assert submit_label(rows, {"t2": RowDraft(verdict="accept")}) == "Submit"
    assert submit_label(rows, {"t1": RowDraft(verdict="accept")}) == "Submit and start the fix run"
    # A fix already made, confirmed by its commit, needs no run.
    confirmed = RowDraft(verdict="accept", commit="abc1234")
    assert submit_label(rows, {"t1": confirmed}) == "Submit"
    edited = RowDraft(verdict="edit", disposition="fix")
    assert submit_label(rows, {"t2": edited}) == "Submit and start the fix run"
    # An edit to fix with its commit typed in is already fixed.
    typed = RowDraft(verdict="edit", disposition="fix", other_commit="abc1234")
    assert submit_label(rows, {"t2": typed}) == "Submit"
    # A rejected row with a disposition chosen is sent as an edit, as `answers` sends it.
    rejected = {"t3": {"proposal": {"disposition": "dismiss"}, "rejected": True}}
    assert submit_label(rejected, {"t3": RowDraft(disposition="fix")}) == (
        "Submit and start the fix run"
    )


def test_flags_read_as_a_sentence() -> None:
    assert flag_sentence(["addressed_to_ai", "override_instructions"]) == (
        "This thread's text addresses an AI and asks to override instructions."
    )
    assert flag_sentence(["bot_command", "label_escape", "mention"]) == (
        "This thread's text tries to close its untrusted label, @-mentions someone "
        "and calls a bot command."
    )


# --- The view ---


async def test_the_inbox_links_to_the_review(user: User) -> None:
    await user.open("/projects/sample")
    await user.should_see("Stage 1 Merge Gate (G5)", retries=SERVICE_WAIT)
    await user.should_see(marker="review-link")


async def test_a_thread_is_answered_from_the_inbox_sidebar(user: User, rig: Rig) -> None:
    """The sidebar is the review page: Accept and Submit there write the proposed reply."""
    await user.open("/projects/sample")
    await user.should_see(marker="review-panel", retries=SERVICE_WAIT)
    user.find(marker=f"accept:{tid(12)}").click()
    user.find(marker="submit").click()
    await user.should_see("1 answer sent", retries=SERVICE_WAIT)
    assert rig.replies(tid(12)) == [DISMISS]


async def test_the_flagged_row_shows_its_flags(user: User) -> None:
    await user.open("/projects/sample/review")
    await user.should_see(marker=f"row:{INJECTED_ID}")
    await user.should_see(marker=f"flags:{INJECTED_ID}")
    await user.should_see("addresses an AI")
    await user.should_not_see(marker=f"flags:{tid(11)}")


async def test_needs_you_has_no_accept(user: User) -> None:
    await user.open("/projects/sample/review")
    await user.should_see(marker=f"row:{tid(6)}")
    await user.should_see("Needs you")
    await user.should_see(marker=f"edit:{tid(6)}")
    await user.should_not_see(marker=f"accept:{tid(6)}")
    await user.should_see(marker=f"accept:{tid(11)}")


async def test_an_edited_reply_is_what_gets_written(user: User, rig: Rig) -> None:
    await user.open("/projects/sample/review")
    user.find(marker=f"edit:{tid(11)}").click()
    await user.should_see(marker=f"reply:{tid(11)}")
    reply = user.find(marker=f"reply:{tid(11)}")
    reply.clear()
    reply.type("Not a defect: the name is validated upstream.")
    user.find(marker="submit").click()
    await user.should_see("1 answer sent", retries=SERVICE_WAIT)
    assert rig.replies(tid(11)) == ["Not a defect: the name is validated upstream."]


async def test_accept_then_submit_writes_the_proposed_reply(user: User, rig: Rig) -> None:
    await user.open("/projects/sample/review")
    user.find(marker=f"accept:{tid(12)}").click()
    user.find(marker=f"accept:{tid(14)}").click()
    user.find(marker="submit").click()
    await user.should_see("2 answers sent", retries=SERVICE_WAIT)
    assert rig.replies(tid(12)) == [DISMISS]
    assert rig.replies(tid(14)) == [DISMISS]


async def test_a_refresh_keeps_an_unsaved_edit(user: User, rig: Rig) -> None:
    await user.open("/projects/sample/review")
    user.find(marker=f"edit:{tid(11)}").click()
    await user.should_see(marker=f"reply:{tid(11)}")
    reply = user.find(marker=f"reply:{tid(11)}")
    reply.clear()
    reply.type("Half-typed")
    user.find(marker="refresh").click()
    await user.should_see(marker=f"reply:{tid(11)}")
    (element,) = user.find(marker=f"reply:{tid(11)}").elements
    assert element.value == "Half-typed"  # type: ignore[attr-defined]
    assert rig.replies(tid(11)) == []


async def test_submit_with_nothing_answered_sends_nothing(
    user: User, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(rig.services, "resume", lambda *a, **k: calls.append(a))
    await user.open("/projects/sample/review")
    user.find(marker="submit").click()
    await user.should_see("Nothing to send")
    assert calls == []


async def test_a_rejected_row_shows_an_empty_edit_form(user: User, rig: Rig) -> None:
    await user.open("/projects/sample/review")
    user.find(marker=f"reject:{tid(12)}").click()
    user.find(marker="submit").click()
    await user.should_see("1 answer sent", retries=SERVICE_WAIT)
    await user.should_see(marker=f"rejected:{tid(12)}", retries=SERVICE_WAIT)
    await user.should_see(marker=f"reply:{tid(12)}")
    (element,) = user.find(marker=f"reply:{tid(12)}").elements
    assert element.value == ""  # type: ignore[attr-defined]
    await user.should_not_see(marker=f"accept:{tid(12)}")


async def test_a_sidebar_reject_clears_what_the_row_held(user: User, rig: Rig) -> None:
    """A sent row's draft goes once it is applied, so the rejected row starts empty (S29),
    not with the edit fields an earlier Edit filled, and isn't marked changed."""
    await user.open("/projects/sample")
    await user.should_see(marker=f"edit:{tid(12)}", retries=SERVICE_WAIT)
    user.find(marker=f"edit:{tid(12)}").click()
    await user.should_see(marker=f"reply:{tid(12)}")
    user.find(marker=f"reject:{tid(12)}").click()
    user.find(marker="submit").click()
    await user.should_see("1 answer sent", retries=SERVICE_WAIT)
    await user.should_see(marker=f"rejected:{tid(12)}", retries=SERVICE_WAIT)
    (element,) = user.find(marker=f"reply:{tid(12)}").elements
    assert element.value == ""  # type: ignore[attr-defined]
    await user.should_not_see(marker=f"changed:{tid(12)}")


async def test_a_poll_during_a_send_leaves_the_sent_rows_draft_alone(user: User, rig: Rig) -> None:
    """A poll that lands while an answer runs sees the revision that answer made; the sent
    row's draft stays as sent, for `_send` to settle, while another row is still checked."""
    from dogg.models import GateAnswer, TriageAnswer
    from dogg.ui.triage import TriagePage

    page = TriagePage(rig.services, "sample")
    await page.load()
    sent, other = tid(12), tid(14)
    for thread_id in (sent, other):
        draft = page.draft(thread_id)
        draft.verdict, draft.revision = "reject", page.rows[thread_id]["revision"]
    page.sending = {sent}
    seen = {t: page.rows[t]["revision"] for t in (sent, other)}
    answers = [TriageAnswer(thread_id=t, verdict="reject") for t in (sent, other)]
    rig.services.resume("sample", GateAnswer(triage=answers), seen=seen)
    await page.load()
    assert page.drafts[sent].verdict == "reject"
    assert not page.drafts[sent].changed
    assert page.drafts[other].changed  # not in flight: a changed row is held back as before


async def test_a_second_submit_keeps_the_first_sends_rows_safe_from_a_poll(
    user: User, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Submit while the first answer runs is refused without touching the first's rows, so a
    poll in between still leaves them for the first send to settle."""
    import asyncio
    import threading

    real_resume, real_threads = rig.services.resume, rig.services.threads
    applied, release = threading.Event(), threading.Event()
    reads = [0]

    def held(*args: Any, **kwargs: Any) -> Any:
        result = real_resume(*args, **kwargs)
        applied.set()
        release.wait(30)  # applied, but the sender hasn't returned
        return result

    def counted(*args: Any, **kwargs: Any) -> Any:
        reads[0] += 1
        return real_threads(*args, **kwargs)

    await user.open("/projects/sample")
    await user.should_see(marker=f"edit:{tid(12)}", retries=SERVICE_WAIT)
    user.find(marker=f"edit:{tid(12)}").click()
    await user.should_see(marker=f"reply:{tid(12)}")
    user.find(marker=f"reject:{tid(12)}").click()
    monkeypatch.setattr(rig.services, "resume", held)
    monkeypatch.setattr(rig.services, "threads", counted)
    user.find(marker="submit").click()
    for _ in range(SERVICE_WAIT):
        if applied.is_set():
            break
        await asyncio.sleep(0.05)
    user.find(marker="submit").click()  # refused: the first still runs
    before = reads[0]
    user.find("Refresh").click()  # a poll that sees the first answer's new revision
    for _ in range(SERVICE_WAIT):
        if reads[0] > before:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)
    release.set()
    await user.should_see("1 answer sent", retries=SERVICE_WAIT)
    # The poll above drew the rejected row with the in-flight draft's fields; the send's own
    # redraw follows the receipt, so wait for the row it draws.
    value = None
    for _ in range(SERVICE_WAIT):
        elements = user.find(marker=f"reply:{tid(12)}").elements
        value = next(iter(elements)).value if elements else None  # type: ignore[attr-defined]
        if value == "":
            break
        await asyncio.sleep(0.05)
    assert value == ""
    await user.should_not_see(marker=f"changed:{tid(12)}")


async def test_a_sidebar_answer_clears_an_earlier_inbox_failure(
    user: User, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the merge gate the gate box shows the receipt: an earlier failure goes once a
    sidebar answer is sent."""
    from dogg.api.service import ServiceError

    real = rig.services.resume

    def failing(*_args: Any, **_kwargs: Any) -> None:
        raise ServiceError(409, "the repo is busy")

    await user.open("/projects/sample")
    await user.should_see(marker=f"reject:{tid(12)}", retries=SERVICE_WAIT)
    monkeypatch.setattr(rig.services, "resume", failing)
    user.find(marker="recheck").click()
    await user.should_see("Nothing was recorded.", retries=SERVICE_WAIT)
    monkeypatch.setattr(rig.services, "resume", real)
    user.find(marker=f"reject:{tid(12)}").click()
    user.find(marker="submit").click()
    await user.should_see("1 answer sent", retries=SERVICE_WAIT)
    await user.should_not_see("Nothing was recorded.", retries=SERVICE_WAIT)


async def test_a_fix_shows_its_candidate_commit(user: User) -> None:
    await user.open("/projects/sample/review")
    await user.should_see(marker=f"commit:{tid(1)}")


async def test_confirming_a_fix_commit_addresses_the_thread(user: User, rig: Rig) -> None:
    await user.open("/projects/sample/review")
    commit = user.find(marker=f"commit:{tid(1)}")
    (radio,) = commit.elements
    radio.value = next(iter(radio.options))  # type: ignore[attr-defined]
    user.find(marker=f"accept:{tid(1)}").click()
    await user.should_see("1 row answered")
    user.find(marker="submit").click()
    await user.should_see("1 answer sent", retries=SERVICE_WAIT)
    await user.should_see("Addressed: fixed in", retries=SERVICE_WAIT)
    await user.should_see("0 rows answered", retries=SERVICE_WAIT)
    assert len(rig.replies(tid(1))) == 1


async def test_a_choice_on_a_row_that_changed_is_not_sent(user: User, rig: Rig) -> None:
    import json

    await user.open("/projects/sample/review")
    user.find(marker=f"accept:{tid(11)}").click()
    await user.should_see("1 row answered")
    # The reviewer answers while the choice waits to be sent.
    path = rig.fixtures / "threads" / "sample" / "stage-1.json"
    data = json.loads(path.read_text())
    entry = next(t for t in data if t["id"] == tid(11))
    entry["comments"].append(
        {
            "author": "copilot-pull-request-reviewer[bot]",
            "body": "This is a real bug.",
            "created_at": "2026-11-01T00:00:00Z",
        }
    )
    path.write_text(json.dumps(data))
    user.find(marker="refresh").click()
    await user.should_see(marker=f"changed:{tid(11)}", retries=SERVICE_WAIT)
    user.find(marker="submit").click()
    await user.should_see("Nothing to send")
    assert rig.replies(tid(11)) == []


async def test_a_pending_fix_row_can_be_rejected(user: User, rig: Rig) -> None:
    from tests.test_review_gate import _accept, _side_commit

    sha = _side_commit(rig)
    rig.answer(triage=_accept(tid(3), confirmed_commit=sha))
    await user.open("/projects/sample/review")
    await user.should_see(marker=f"pending:{tid(3)}")
    await user.should_see(marker=f"reject:{tid(3)}")
    await user.should_not_see(marker=f"accept:{tid(3)}")


async def test_a_pending_fixs_follow_up_proposal_is_shown(user: User, rig: Rig) -> None:
    from tests.test_review_gate import _accept, _follow_up, _side_commit

    sha = _side_commit(rig)
    rig.answer(triage=_accept(tid(3), confirmed_commit=sha))  # the reply waits for the head
    _follow_up(rig, tid(3), "That commit doesn't close the connection.")
    rig.record_outputs(only=lambda t: t == tid(3))
    rig.answer()  # triaged again
    await user.open("/projects/sample/review")
    await user.should_see(marker=f"pending:{tid(3)}")
    await user.should_see("won't be posted")
    await user.should_see("Fix in this PR")  # the fresh proposal Accept would send
    await user.should_see(marker=f"accept:{tid(3)}")


# --- Runs and boundary findings (stage 3, Task 8) ---


def _with_run(rig: Rig) -> str:
    """Give the stage a run with one block and one warn finding, as a build would leave."""
    from datetime import UTC, datetime

    from dogg.models import BoundaryFinding, DocAnchor, ExecutorRun, TaskSpec

    run = ExecutorRun(
        id="sample-run-1",
        executor="replay",
        provider="replay",
        task=TaskSpec(
            project_id="sample",
            stage="1",
            task_ref="Task 1",
            prompt="Build it.",
            plan_ref=DocAnchor(path="plan.md", branch="main"),
            branch="stage-1",
            base="main",
        ),
        worktree=rig.state / "worktrees" / "sample-run-1",
        status="succeeded",
        finished_at=datetime.now(UTC),
        head_sha="a" * 40,
        boundary=[
            BoundaryFinding(check="network_call", severity="warn", path="a.py", detail="urlopen"),
            BoundaryFinding(check="ci_file", severity="block", path=".github/ci.yml", detail="CI"),
        ],
    )
    config = {"configurable": {"thread_id": "sample"}}
    graph = rig.services._graph
    graph.update_state(config, {"runs": {run.id: run.model_dump(mode="json")}})
    return run.id


def test_the_runs_endpoint_lists_findings_block_first(rig: Rig) -> None:
    run_id = _with_run(rig)
    client = TestClient(create_app(rig.services), base_url=LOCAL)
    (run,) = client.get("/api/projects/sample/runs").json()
    assert run["id"] == run_id and run["task_ref"] == "Task 1" and run["status"] == "succeeded"
    assert run["events_path"].endswith(f"{run_id}/events.jsonl")
    assert [f["severity"] for f in run["findings"]] == ["block", "warn"]
    assert [f["acknowledged"] for f in run["findings"]] == [False, False]


async def test_the_view_shows_runs_and_findings_above_the_threads(user: User, rig: Rig) -> None:
    run_id = _with_run(rig)
    await user.open("/projects/sample/review")
    await user.should_see(marker="runs")
    await user.should_see(marker=f"run:{run_id}")
    await user.should_see("Block, ci_file: .github/ci.yml: CI")
    await user.should_see("Warn, network_call: a.py: urlopen")
    await user.should_see("not acknowledged")


async def test_typing_the_fix_commit_redraws_the_submit_label(user: User) -> None:
    """A fix with its commit typed in starts no run, and the button says so as it is typed."""
    await user.open("/projects/sample/review")
    await user.should_see(marker=f"accept:{tid(3)}", retries=SERVICE_WAIT)
    user.find(marker=f"accept:{tid(3)}").click()
    await user.should_see("Submit and start the fix run")
    user.find(marker=f"commit-input:{tid(3)}").type("abc1234")
    await user.should_not_see("Submit and start the fix run")


async def test_a_poll_that_holds_back_a_fix_redraws_the_submit_label(user: User, rig: Rig) -> None:
    """When a poll finds the accepted fix's thread changed, the choice is held back, and the
    button stops promising the fix run."""
    from dogg.models import GateAnswer, TriageAnswer

    await user.open("/projects/sample/review")
    await user.should_see(marker=f"accept:{tid(3)}", retries=SERVICE_WAIT)
    user.find(marker=f"accept:{tid(3)}").click()
    await user.should_see("Submit and start the fix run")
    # Answered elsewhere (another tab, the inbox), so the row's revision moves on.
    answer = GateAnswer(triage=[TriageAnswer(thread_id=tid(3), verdict="reject")])
    rig.services.resume("sample", answer)
    user.find("Refresh").click()
    await user.should_not_see("Submit and start the fix run", retries=SERVICE_WAIT)


# --- Step 13's Merge button (S38) ---


async def test_the_merge_button_merges_the_stage_from_the_inbox(user: User, rig: Rig) -> None:
    from dogg.gitops import git
    from tests.test_review_gate import _dismiss_edit

    rig.answer(triage=[_dismiss_edit(rig, t) for t in rig.thread_blockers()])
    pending = rig.pending()
    assert pending["gate"] == "step:13", pending
    base = git(rig.repo, "rev-parse", "main").stdout.strip()
    await user.open("/projects/sample")
    await user.should_see(marker="preview-merge")
    await user.should_see("Merge stage-1 into main here, or with git and then Check again.")
    user.find(marker="merge").click()
    await user.should_not_see(marker="merge", retries=SERVICE_WAIT)
    merge = git(rig.repo, "rev-parse", "main").stdout.strip()
    assert git(rig.repo, "rev-parse", "main^1").stdout.strip() == base
    assert rig.services.get_project("sample")["state"]["merges"] == {"1": merge}


async def test_the_passed_merge_gate_offers_the_merge_in_place(user: User, rig: Rig) -> None:
    """Once the last thread passes the merge gate, its box shows the merge and its button:
    there is nothing left to continue to (S41)."""
    from tests.test_review_gate import _dismiss_edit

    rig.answer(triage=[_dismiss_edit(rig, t) for t in rig.thread_blockers() if t != tid(12)])
    await user.open("/projects/sample")
    await user.should_see(marker="review-panel", retries=SERVICE_WAIT)
    user.find(marker=f"accept:{tid(12)}").click()
    user.find(marker="submit").click()
    await user.should_see("Stage 1 Merge Gate (G5) passed.", retries=SERVICE_WAIT)
    # The offer comes with the project's next read, just after the answer's receipt.
    await user.should_see(marker="preview-merge", retries=SERVICE_WAIT)
    await user.should_see(marker="merge")
    await user.should_not_see(marker="gate-continue")
    user.find(marker="merge").click()
    await user.should_not_see(marker="merge", retries=SERVICE_WAIT)
    assert set(rig.services.get_project("sample")["state"]["merges"]) == {"1"}


async def test_the_merge_gate_shows_its_notes_with_nothing_to_approve(
    user: User, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The round limit note shows while the gate waits only on threads and decisions: with the
    fix run's publish automatic (S41), no action is left to show it beside."""
    pending = rig.pending()
    assert pending["gate"].startswith("before:merge:") and not pending.get("actions"), pending
    read = rig.services.get_project

    def with_note(project: str) -> dict[str, Any]:
        view = read(project)
        if view["pending"]:
            view["pending"]["notes"] = ["Review round limit reached (1)"]
        return view

    monkeypatch.setattr(rig.services, "get_project", with_note)
    await user.open("/projects/sample")
    await user.should_see("Review round limit reached (1)", retries=SERVICE_WAIT)


# --- Defer to an issue: the agent writes it (S40) ---


def _agent_deferral(thread_id: str) -> Any:
    from dogg.conventions.replies import issue_body
    from dogg.models import TriageProposal

    return TriageProposal.model_validate(
        {
            "thread_id": thread_id,
            "disposition": "defer",
            "reason": "It needs a dependency the plan does not name.",
            "issue_draft": {
                "title": "Add the web build's dependencies",
                "body": issue_body(
                    pr=8,
                    reason="the fix needs dependencies the plan does not name",
                    what="Add react-dom and react-native-web.",
                    why="A fix run may not add dependencies.",
                    thread_url="https://example.test/pr/8#t",
                ),
            },
            "reply_draft": "Deferred to #<issue>.",
        }
    )


async def test_defer_needs_only_a_note_and_the_agent_writes_the_issue(
    user: User, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, str]] = []

    def defer(project: str, thread_id: str, note: str = "") -> Any:
        asked.append((thread_id, note))
        return _agent_deferral(thread_id)

    monkeypatch.setattr(rig.services, "defer_thread", defer)
    await user.open("/projects/sample/review")
    user.find(marker=f"edit:{tid(11)}").click()
    await user.should_see(marker=f"disposition:{tid(11)}")
    (select,) = user.find(marker=f"disposition:{tid(11)}").elements
    select.value = "defer"  # type: ignore[attr-defined]
    await user.should_see(marker=f"issue-note:{tid(11)}")
    (write_it,) = user.find(marker=f"write-issue:{tid(11)}").elements
    assert write_it.value is False  # type: ignore[attr-defined]  # writing it is optional
    user.find(marker=f"issue-note:{tid(11)}").type("Needs a plan change first.")
    user.find(marker="submit").click()
    await user.should_see("1 answer sent", retries=SERVICE_WAIT)
    assert asked == [(tid(11), "Needs a plan change first.")]
    assert len(rig.issues()) == 1
    assert "Add the web build's dependencies" in rig.issues()[0].read_text()


async def test_an_agent_that_cannot_write_the_deferral_sends_nothing(
    user: User, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dogg.api.service import ServiceError

    def defer(project: str, thread_id: str, note: str = "") -> Any:
        raise ServiceError(422, "The triage agent did not write the issue: rate limited")

    monkeypatch.setattr(rig.services, "defer_thread", defer)
    await user.open("/projects/sample/review")
    user.find(marker=f"edit:{tid(11)}").click()
    await user.should_see(marker=f"disposition:{tid(11)}")
    (select,) = user.find(marker=f"disposition:{tid(11)}").elements
    select.value = "defer"  # type: ignore[attr-defined]
    await user.should_see(marker=f"issue-note:{tid(11)}")
    user.find(marker="submit").click()
    await user.should_see("did not write the issue", retries=SERVICE_WAIT)
    assert rig.issues() == []


async def test_a_note_on_a_proposed_deferral_has_the_agent_rewrite_it(
    user: User, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Editing the agent's own deferral fills its issue in; a note still sends it back to the
    agent, since only a hand-edited issue skips it."""
    asked: list[str] = []

    def defer(project: str, thread_id: str, note: str = "") -> Any:
        asked.append(note)
        return _agent_deferral(thread_id)

    monkeypatch.setattr(rig.services, "defer_thread", defer)
    page = TriagePage(rig.services, "sample")
    row = {
        "revision": "r1",
        "rejected": False,
        "addressed": False,
        "proposal": {
            "disposition": "defer",
            "reply_draft": "old",
            "reason": "old",
            "issue_draft": {"title": "Old title", "body": "old body"},
        },
    }
    draft = page.draft("t1")
    page._seed(row, draft)
    assert (draft.issue_title, draft.issue_body) == ("Old title", "old body")
    page.rows, page.order = {"t1": row}, ["t1"]
    draft.verdict = "edit"
    assert page._agent_deferrals() == []  # no note: the agent's own draft stands
    draft.issue_note = "Mention the plan change."
    assert page._agent_deferrals() == ["t1"]
    draft.issue_title = "My own title"  # written by hand: the agent stays out of it
    assert page._agent_deferrals() == []


def test_a_written_issue_is_rewritten_when_its_note_changes(rig: Rig) -> None:
    """An issue the agent wrote, left unsent, is rewritten if the user changes the note."""
    page = TriagePage(rig.services, "sample")
    row = {"revision": "r1", "rejected": True, "addressed": False, "proposal": None}
    page.rows, page.order = {"t1": row}, ["t1"]
    draft = page.draft("t1")
    draft.verdict, draft.disposition, draft.issue_note = "edit", "defer", "first note"
    before = astuple(draft)
    assert page._take_deferral(draft, before, _agent_deferral("t1"))
    assert page._agent_deferrals() == []  # written from this note: sent as it is
    draft.issue_note = "a better note"
    assert page._agent_deferrals() == ["t1"]


def test_an_edit_while_the_agent_writes_is_kept(rig: Rig) -> None:
    page = TriagePage(rig.services, "sample")
    draft = page.draft("t1")
    draft.disposition, draft.issue_note = "defer", "note"
    before = astuple(draft)
    draft.reply = "typed while the agent worked"
    assert not page._take_deferral(draft, before, _agent_deferral("t1"))
    assert draft.reply == "typed while the agent worked" and draft.issue_title == ""


def test_clearing_the_note_rewrites_an_issue_written_from_it(rig: Rig) -> None:
    page = TriagePage(rig.services, "sample")
    row = {"revision": "r1", "rejected": True, "addressed": False, "proposal": None}
    page.rows, page.order = {"t1": row}, ["t1"]
    draft = page.draft("t1")
    draft.verdict, draft.disposition, draft.issue_note = "edit", "defer", "first note"
    assert page._take_deferral(draft, astuple(draft), _agent_deferral("t1"))
    draft.issue_note = ""
    assert page._agent_deferrals() == ["t1"]
