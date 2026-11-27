"""Task 12: the decision inbox, driven through NiceGUI's simulated user."""

from __future__ import annotations

import asyncio
import os
import re
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from nicegui import core, ui
from nicegui.testing.general import nicegui_reset_globals, prepare_simulation
from nicegui.testing.user import User

from dogg.api.service import Services
from dogg.executors.boundary import CHECK_PURPOSES
from dogg.gitops import git
from dogg.models import DecisionAnswer, GateAnswer
from dogg.ui.inbox import InboxPage, gate_rank
from tests.support import PLANNING, clone_sample

# Polls 0.05 s apart, so this waits up to 20 s. A wait after a Submit or a recheck covers a
# real service call (git reads, doc parsing), which under a parallel run can take more than
# the 2.5 s that 50 polls allowed. It returns as soon as the condition holds.
SERVICE_WAIT = 400

PLAN = "trailpost-implementation-plan.md"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return clone_sample(tmp_path / "sample")


@pytest.fixture
def services(tmp_path: Path, repo: Path) -> Services:
    services = Services(tmp_path / "state")
    services.add_project(repo, step=6)  # waits before the spec: A1, P1, S13 and the plan
    return services


@pytest_asyncio.fixture
async def user(services: Services) -> AsyncIterator[User]:
    from dogg.ui.inbox import register_pages

    with nicegui_reset_globals():
        os.environ["NICEGUI_USER_SIMULATION"] = "true"
        try:
            register_pages(services)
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


def _subjects(repo: Path) -> list[str]:
    return git(repo, "log", "--format=%s", PLANNING).stdout.splitlines()


async def test_open_decisions_are_grouped_by_gate(user: User) -> None:
    await user.open("/projects/sample")
    await user.should_see("Spec Gate (G2)")
    await user.should_see(marker="card:A1")
    # Every decision is named after its doc, with its shorthand ID.
    await user.should_see("Design 1 (A1)")
    await user.should_see("Spec 13 (S13)")
    await user.should_see("Not tied to a gate")
    await user.should_see("Approve trailpost-implementation-plan.md")


async def test_the_waiting_gate_holds_its_decisions_and_sign_off(user: User) -> None:
    """The gate the project waits at is one box: its purpose, then every decision and approval
    it waits on, then the recheck. Decisions due at later gates sit outside it."""
    await user.open("/projects/sample")
    await user.should_see(marker="gate-title", retries=SERVICE_WAIT)
    await user.should_see("What this gate is for.")
    (box,) = user.find(marker="gate").elements
    inside = {m for el in box.descendants() for m in getattr(el, "_markers", [])}
    assert {"card:A1", f"approve:{PLAN}", "recheck"} <= inside
    (status,) = user.find(marker="gate-status").elements
    assert isinstance(status, ui.label)
    assert status.text.startswith("Closed · waiting on ")
    assert "1 sign-off" in status.text


async def test_shorthand_panel_starts_collapsed(user: User) -> None:
    """The gate leads the page: the shorthand box is a collapsed section above it."""
    await user.open("/projects/sample")
    await user.should_see("Spec Gate (G2)")
    panel = user.find(marker="shorthand-panel").elements.pop()
    assert isinstance(panel, ui.expansion)
    assert panel.value is False


async def test_answer_by_shorthand_records_and_clears(user: User, repo: Path) -> None:
    await user.open("/projects/sample")
    user.find(marker="shorthand").type("A1: b")
    user.find(marker="parse").click()
    await user.should_see("A1 → (b) A managed platform", retries=SERVICE_WAIT)
    user.find(marker="confirm").click()
    await user.should_see("Record A1: A managed platform", retries=SERVICE_WAIT)
    await user.should_not_see(marker="card:A1", retries=SERVICE_WAIT)
    assert _subjects(repo).count("Record A1: A managed platform") == 1


async def test_answer_by_card(user: User, repo: Path) -> None:
    await user.open("/projects/sample")
    user.find(marker="option:P1:a").click()
    user.find(marker="note:P1").type("invites first")
    user.find(marker="record:P1").click()
    await user.should_see("Record P1: Invite only", retries=SERVICE_WAIT)
    await user.should_not_see(marker="card:P1", retries=SERVICE_WAIT)
    assert "invites first" in git(repo, "log", "-1", "--format=%b", PLANNING).stdout


async def test_a_write_in_wins_over_the_chosen_option(user: User, repo: Path) -> None:
    await user.open("/projects/sample")
    user.find(marker="option:A1:a").click()
    user.find(marker="write-in:A1").type("A hosted queue")
    user.find(marker="record:A1").click()
    await user.should_see("Record A1: A hosted queue", retries=SERVICE_WAIT)


async def test_a_prose_decision_is_answered_by_write_in(user: User) -> None:
    await user.open("/projects/sample")
    user.find(marker="write-in:S13").type("One reader")
    user.find(marker="record:S13").click()
    await user.should_see("Record S13: One reader", retries=SERVICE_WAIT)


async def test_unknown_id_shows_error_and_resumes_nothing(user: User, repo: Path) -> None:
    before = git(repo, "for-each-ref").stdout
    await user.open("/projects/sample")
    user.find(marker="shorthand").type("ZZ9: a")
    user.find(marker="parse").click()
    await user.should_see("ZZ9", retries=20)
    user.find(marker="confirm").click()  # disabled: there is nothing valid to confirm
    await user.should_not_see("commit(s) made")
    assert git(repo, "for-each-ref").stdout == before


async def test_refresh_keeps_typed_text(user: User, services: Services) -> None:
    await user.open("/projects/sample")
    user.find(marker="shorthand").type("A1: b, P1")
    user.find(marker="write-in:S13").type("Half a thou")
    # Something changes underneath: A1 is recorded elsewhere, so the page redraws its layout.
    services.ledger.record_decision(
        "sample", DecisionAnswer(decision_id="A1", option="b"), dry_run=False
    )
    user.find("Refresh").click()
    await user.should_not_see(marker="card:A1", retries=SERVICE_WAIT)
    shorthand = user.find(marker="shorthand").elements.pop()
    write_in = user.find(marker="write-in:S13").elements.pop()
    assert isinstance(shorthand, ui.textarea)
    assert isinstance(write_in, ui.input)
    assert shorthand.value == "A1: b, P1"
    assert write_in.value == "Half a thou"


async def _answer_the_gate(user: User) -> None:
    user.find(marker="shorthand").type("A1: b, P1: a, S13: a")
    user.find(marker="parse").click()
    await user.should_see("S13 → (a) One reader", retries=SERVICE_WAIT)
    user.find(marker="confirm").click()
    await user.should_see(marker="answered:S13", retries=SERVICE_WAIT)


async def test_sign_off_waits_for_the_decisions(user: User) -> None:
    """Approving signs off on the doc as answered, so it comes last."""
    await user.open("/projects/sample")
    await user.should_see(marker=f"signoff-wait:{PLAN}", retries=SERVICE_WAIT)
    await user.should_see(f"Approve {PLAN} as answered")
    (approve,) = user.find(marker=f"approve:{PLAN}").elements
    assert isinstance(approve, ui.button)
    assert not approve.enabled
    await _answer_the_gate(user)
    await user.should_not_see(marker=f"signoff-wait:{PLAN}", retries=SERVICE_WAIT)
    (approve,) = user.find(marker=f"approve:{PLAN}").elements
    assert isinstance(approve, ui.button)
    assert approve.enabled


async def test_approve_records_the_approval(user: User, repo: Path) -> None:
    await user.open("/projects/sample")
    await _answer_the_gate(user)
    user.find(marker=f"approve:{PLAN}").click()
    # The gate box keeps the sign-off, marked approved, and says what was recorded.
    await user.should_see(marker=f"approved:{PLAN}", retries=SERVICE_WAIT)
    await user.should_see(f"Recorded: Approve {PLAN}")
    assert f"Approve {PLAN}" in _subjects(repo)


async def test_an_answered_decision_folds_in_the_gate(user: User) -> None:
    """Answering, even with a write-in, folds the decision to its answer in the gate box; the
    arrow opens it again to look at."""
    await user.open("/projects/sample")
    user.find(marker="write-in:A1").type("A shared host")
    user.find(marker="record:A1").click()
    await user.should_see(marker="answered:A1", retries=SERVICE_WAIT)
    await user.should_see("✓ Written in: A shared host")
    await user.should_not_see(marker="card:A1")
    user.find(marker="reopen:A1").click()
    await user.should_see("In trailpost-design-reference.md")


async def test_passing_the_gate_holds_it_open_until_continue(user: User) -> None:
    """The last answer opens the gate; it stays on the page, open, until Continue."""
    await user.open("/projects/sample")
    await user.should_see(marker="gate-title", retries=SERVICE_WAIT)
    await _answer_the_gate(user)
    user.find(marker=f"approve:{PLAN}").click()
    await user.should_see(marker="gate-continue", retries=SERVICE_WAIT)
    (status,) = user.find(marker="gate-status").elements
    assert isinstance(status, ui.label)
    assert status.text == "Open · passed"
    user.find(marker="gate-continue").click()
    await user.should_see("Roadmap Gate (G3)", retries=SERVICE_WAIT)
    # The passed gate stays on the page as a green line with its answers.
    await user.should_see(marker="passed:before:spec")
    await user.should_see("A1 b · P1 a · S13 a")


async def test_mark_step_done(tmp_path: Path, user: User, services: Services) -> None:
    # A second project, waiting at a step with no automation.
    services.add_project(clone_sample(tmp_path / "other"), step=2, project_id="other")
    await user.open("/projects/other")
    await user.should_see("Step 2 has no automation yet.")
    user.find(marker="mark-done").click()
    await user.should_see("Step 3 has no automation yet.", retries=SERVICE_WAIT)


async def test_the_gate_picker_maps_unplaced_decide_by_text(user: User) -> None:
    await user.open("/projects/sample")
    picker = user.find(marker="gate-picker:S9").elements.pop()
    assert isinstance(picker, ui.select)
    picker.value = "before:design"
    user.find(marker="save-gate:S9").click()
    await user.should_not_see(marker="gate-picker:S9", retries=SERVICE_WAIT)
    await user.should_see("Before the design reference")


async def test_an_unknown_project_says_so(user: User) -> None:
    await user.open("/projects/nope")
    await user.should_see("No project named 'nope'.")


def test_the_waiting_gate_comes_first_and_ungated_last() -> None:
    stages = ["0", "1"]
    gates = [None, "before:merge:*", "before:stage:1", "before:design", "before:spec"]
    ordered = sorted(gates, key=lambda g: gate_rank(g, stages, "before:spec"))
    assert ordered == ["before:spec", "before:design", "before:stage:1", "before:merge:*", None]


def test_the_page_calls_services_only() -> None:
    source = Path(InboxPage.__module__.replace(".", "/") + ".py")
    text = (Path(__file__).resolve().parents[1] / "src" / source).read_text()
    assert "dogg.graph" not in text
    # gitops only for the error type it catches; git itself is reached through Services.
    assert re.findall(r"from dogg\.gitops import (.+)", text) == ["GitError"]


async def test_check_the_gate_again_after_approving_elsewhere(
    user: User, services: Services
) -> None:
    await user.open("/projects/sample")
    services.ledger.set_doc_lifecycle("sample", PLAN, "agreed", dry_run=False)
    user.find(marker="recheck").click()
    await user.should_not_see(marker=f"approve:{PLAN}", retries=SERVICE_WAIT)
    await user.should_see("Spec Gate (G2)")


# --- Agent-answered decisions (S36) ---

DESIGN = "trailpost-design-reference.md"


@pytest.fixture
def agent_project(tmp_path: Path, services: Services) -> str:
    """The sample with A1 and P1 answered by a doc agent, on the planning branch."""
    repo = clone_sample(tmp_path / "agent")
    start = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    git(repo, "checkout", "--quiet", PLANNING)
    for doc, after, line in [
        (
            DESIGN,
            "### A1 — Hosting\n",
            "**Agent-answered: (b) A managed platform.** The idea says no one runs servers.",
        ),
        (
            PLAN,
            "**P1.** How do clubs sign up?\n",
            "**Agent-answered: (a) Invite only.** Clubs asked for no spam in feedback.",
        ),
    ]:
        path = repo / doc
        text = path.read_text()
        assert after in text
        path.write_text(text.replace(after, f"{after}\n{line}\n", 1))
    git(repo, "commit", "--quiet", "-am", "Agent answers")
    git(repo, "checkout", "--quiet", start)
    services.add_project(repo, step=6, project_id="agent")
    return "agent"


async def test_an_agent_answered_decision_shows_folded(user: User, agent_project: str) -> None:
    await user.open(f"/projects/{agent_project}")
    await user.should_see(marker="agent:A1", retries=SERVICE_WAIT)
    await user.should_see("Agent-answered: (b) A managed platform")
    await user.should_see("The idea says no one runs servers.")
    await user.should_not_see(marker="card:A1")
    (status,) = user.find(marker="gate-status").elements
    assert isinstance(status, ui.label)
    assert status.text == "Closed · waiting on 1 decision, 1 sign-off · 2 agent-answered"
    (count,) = user.find(marker="gate-decisions").elements
    assert isinstance(count, ui.label)
    assert count.text == "Decisions · 0 of 3 settled"
    # S13 is still the user's to answer, so Approve waits for it.
    (approve,) = user.find(marker=f"approve:{PLAN}").elements
    assert isinstance(approve, ui.button)
    assert not approve.enabled
    # The arrow opens the normal card with the agent's option chosen.
    user.find(marker="reopen:A1").click()
    await user.should_see(marker="card:A1", retries=SERVICE_WAIT)
    (chosen,) = user.find(marker="option:A1:b").elements
    assert "dg-chosen" in chosen.classes


async def test_a_reloaded_page_shows_the_gates_last_errors(
    user: User, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An answer that failed leaves its errors on the gate's payload; a page opened later, with
    no answer of its own to report, shows them."""
    real = services.snapshot

    def snapshot(project: str) -> dict[str, Any]:
        result = real(project)
        result["pending"] = {**result["pending"], "errors": ["Could not write A1: disk full"]}
        return result

    monkeypatch.setattr(services, "snapshot", snapshot)
    await user.open("/projects/sample")
    await user.should_see(marker="gate-feedback", retries=SERVICE_WAIT)
    await user.should_see("Could not write A1: disk full")


async def test_a_refused_answer_shows_in_the_gate(
    user: User, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the service refuses an answer, the gate box says nothing was recorded, and why."""
    from dogg.api.service import ServiceError

    def refuse(*_: Any, **__: Any) -> None:
        raise ServiceError(422, "A1's options changed since the page was drawn.")

    monkeypatch.setattr(services, "resume", refuse)
    await user.open("/projects/sample")
    await user.should_see(marker="card:A1", retries=SERVICE_WAIT)
    user.find(marker="write-in:A1").type("A shared host")
    user.find(marker="record:A1").click()
    await user.should_see("Nothing was recorded.", retries=SERVICE_WAIT)
    await user.should_see("A1's options changed since the page was drawn.")


async def test_a_pending_action_at_a_decision_gate_has_its_button(
    user: User, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fix run waits at the merge gate, a decision gate: the gate box shows its preview and a
    button that approves it, as the build step does for its own."""
    real = services.snapshot
    action = {
        "id": "start_task:stage-2:abc",
        "kind": "start_task",
        "gate": "before:spec",
        "subject": "stage-2",
        "preview": "Fix run for 1 thread on stage-2 (fix-1)",
        "created_at": "2026-11-23T00:00:00Z",
    }

    def snapshot(project: str) -> dict[str, Any]:
        result = real(project)
        pending = result["pending"]
        blocker = {"kind": "pending_action", "ref": action["id"], "summary": "Fix run"}
        result["pending"] = {
            **pending,
            "actions": [action],
            "blockers": [*pending["blockers"], blocker],
        }
        return result

    sent: list[GateAnswer] = []
    monkeypatch.setattr(services, "snapshot", snapshot)
    monkeypatch.setattr(services, "resume", lambda _project, answer, **_: sent.append(answer))
    await user.open("/projects/sample")
    await user.should_see(marker="gate-actions", retries=SERVICE_WAIT)
    await user.should_see("Fix run for 1 thread on stage-2 (fix-1)")
    await user.should_see("1 action")
    user.find(marker="build-start_task").click()
    for _ in range(SERVICE_WAIT):
        if sent:
            break
        await asyncio.sleep(0.05)
    assert [a.action_id for a in sent[0].actions] == [action["id"]]
    assert sent[0].actions[0].approved


def test_continue_names_the_step_or_gate_it_goes_to() -> None:
    from dogg.ui.inbox import next_label

    assert next_label("step:13") == "Continue to Merge (Step 13)"
    assert next_label("step:9") == "Continue to Build (Step 9)"
    assert next_label("before:spec") == "Continue to Spec Gate (G2)"


def test_each_check_purpose_is_one_sentence() -> None:
    for check, purpose in CHECK_PURPOSES.items():
        assert purpose.endswith(".") and ". " not in purpose, check


async def test_boundary_findings_say_what_the_checks_are_for(
    user: User, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A boundary finding on the gate says what boundary checks are and what acknowledging does,
    and under each finding why its check exists."""
    real = services.snapshot
    actions = [
        {
            "id": "ack_boundary:run-1:0:abc",
            "kind": "ack_boundary",
            "gate": "step:9",
            "subject": "run-1",
            "preview": "Block, dependency: app/package.json: adds left-pad, not in the plan",
            "created_at": "2026-11-23T00:00:00Z",
        },
        {
            "id": "ack_boundary:stage-2:a1:warn:def",
            "kind": "ack_boundary",
            "gate": "step:9",
            "subject": "stage-2",
            "preview": (
                "Warn, network_call: app/sync.py:4: fetch(\n"
                "Warn, shell_call: app/run.py:9: subprocess"
            ),
            "created_at": "2026-11-23T00:00:00Z",
        },
    ]

    def snapshot(project: str) -> dict[str, Any]:
        result = real(project)
        pending = result["pending"]
        blockers = [
            {"kind": "pending_action", "ref": a["id"], "summary": "Boundary finding"}
            for a in actions
        ]
        result["pending"] = {
            **pending,
            "actions": actions,
            "blockers": [*pending["blockers"], *blockers],
        }
        return result

    monkeypatch.setattr(services, "snapshot", snapshot)
    await user.open("/projects/sample")
    await user.should_see(marker="boundary-about", retries=SERVICE_WAIT)
    assert len(user.find(marker="boundary-about").elements) == 1
    about = user.find(marker="boundary-about").elements.pop()
    assert isinstance(about, ui.label)
    assert about.text.count(". ") == 0 and about.text.endswith(".")  # one sentence
    await user.should_see(marker="boundary-why-dependency")
    await user.should_see(marker="boundary-why-network_call")
    await user.should_see(marker="boundary-why-shell_call")
    await user.should_see(CHECK_PURPOSES["dependency"])


async def test_an_action_says_it_is_running_and_takes_no_second_click(
    user: User, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publishing runs the review, minutes of agent work: the page says so while it runs, and a
    second click doesn't resume again."""
    real = services.snapshot
    action = {
        "id": "push:stage-2:abc",
        "kind": "push",
        "gate": "before:spec",
        "subject": "stage-2",
        "preview": "Move stage-2 from aaa to the build bbb",
        "created_at": "2026-11-23T00:00:00Z",
    }

    def snapshot(project: str) -> dict[str, Any]:
        result = real(project)
        pending = result["pending"]
        blocker = {"kind": "pending_action", "ref": action["id"], "summary": "Publish"}
        result["pending"] = {
            **pending,
            "actions": [action],
            "blockers": [*pending["blockers"], blocker],
        }
        return result

    release = threading.Event()
    sent: list[GateAnswer] = []

    def resume(_project: str, answer: GateAnswer, **_: Any) -> None:
        sent.append(answer)
        release.wait(timeout=10)

    monkeypatch.setattr(services, "snapshot", snapshot)
    monkeypatch.setattr(services, "resume", resume)
    await user.open("/projects/sample")
    await user.should_see(marker="gate-actions", retries=SERVICE_WAIT)
    user.find(marker="build-push").click()
    await user.should_see(
        "Publishing to the stage branch, then the review runs", retries=SERVICE_WAIT
    )
    user.find(marker="build-push").click()
    await user.should_see("Still working on the last answer.")
    assert len(sent) == 1
    release.set()
    # Once it ends the page takes the next click (the notice closes in the browser).
    for _ in range(SERVICE_WAIT):
        user.find(marker="build-push").click()
        if len(sent) == 2:
            break
        await asyncio.sleep(0.05)
    assert len(sent) == 2


async def test_accepting_an_agent_answer_sends_its_discussion_summary(
    services: Services, agent_project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A summary edited in an agent-answered decision's discussion goes with its accepted answer
    to the Record commit (S10), as it does when the user records the answer themselves."""

    page = InboxPage(services, agent_project)
    page._apply(services.snapshot(agent_project))
    sent: list[GateAnswer] = []

    async def submit(answer: GateAnswer, **_: Any) -> bool:
        sent.append(answer)
        return True

    monkeypatch.setattr(page, "submit", submit)
    monkeypatch.setattr(
        page.talks, "summary", lambda kind, item: "Edited summary" if item == "A1" else None
    )
    await page.approve(PLAN, "approve", ["A1", "P1"])
    (answer,) = sent
    summaries = {item.decision_id: item.summary for item in answer.decisions}
    assert summaries == {"A1": "Edited summary", "P1": None}


async def test_a_folded_agent_answer_redraws_when_its_label_changes(
    user: User, agent_project: str, tmp_path: Path
) -> None:
    """A doc edit that renames the agent's option shows on the page before Approve can accept it."""
    repo = tmp_path / "agent"
    await user.open(f"/projects/{agent_project}")
    await user.should_see("Agent-answered: (b) A managed platform", retries=SERVICE_WAIT)
    start = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    git(repo, "checkout", "--quiet", PLANNING)
    path = repo / DESIGN
    path.write_text(path.read_text().replace("A managed platform", "A hosted platform"))
    git(repo, "commit", "--quiet", "-am", "Rename A1's option b")
    git(repo, "checkout", "--quiet", start)
    await user.should_see("Agent-answered: (b) A hosted platform", retries=SERVICE_WAIT)


async def test_approving_the_doc_accepts_the_agent_answers(
    user: User, agent_project: str, tmp_path: Path
) -> None:
    repo = tmp_path / "agent"
    await user.open(f"/projects/{agent_project}")
    await user.should_see(marker="agent:P1", retries=SERVICE_WAIT)
    user.find(marker="shorthand").type("S13: a")
    user.find(marker="parse").click()
    await user.should_see("S13 → (a) One reader", retries=SERVICE_WAIT)
    user.find(marker="confirm").click()
    await user.should_see(marker="answered:S13", retries=SERVICE_WAIT)
    await user.should_see(marker=f"signoff-accepts:{PLAN}", retries=SERVICE_WAIT)
    (approve,) = user.find(marker=f"approve:{PLAN}").elements
    assert isinstance(approve, ui.button)
    assert approve.enabled
    user.find(marker=f"approve:{PLAN}").click()
    await user.should_see(marker="gate-continue", retries=SERVICE_WAIT)
    # One resume: each accepted answer is recorded, then the doc is approved, and the approval
    # stands (the Record commits came first), so the gate passes.
    subjects = _subjects(repo)
    newest = subjects[:3]
    assert newest == [f"Approve {PLAN}", "Record P1: Invite only", "Record A1: A managed platform"]
    body = git(repo, "log", "-1", "--format=%b", f"{PLANNING}~1").stdout
    assert "Accepted the agent's answer: Clubs asked for no spam in feedback." in body
    (status,) = user.find(marker="gate-status").elements
    assert isinstance(status, ui.label)
    assert status.text == "Open · passed"
    await user.should_see(marker="answered:A1")
    await user.should_see(marker="answered:P1")


async def test_review_threads_show_under_the_tools_with_their_controls(
    user: User, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stage PR's threads sit in the sidebar with the review page's controls: the finding,
    what triage proposes, Accept, Edit and Reject, and Submit."""
    row = {
        "thread": {
            "id": "t1",
            "path": "app/package.json",
            "line": 13,
            "reviewer": "dogg-reviewer",
            "comments": [
                {"author": "dogg-reviewer", "body": "**major** The web command lacks react-dom."}
            ],
        },
        "proposal": {
            "disposition": "fix",
            "reason": "Correct.",
            "reply_draft": "Fixed.",
            "candidate_commits": [],
        },
        "revision": "r1",
        "approved": False,
        "addressed": False,
        "rejected": False,
        "pending_reply": False,
    }
    monkeypatch.setattr(services, "threads", lambda _project: [row])
    await user.open("/projects/sample")
    await user.should_see(marker="review-panel", retries=SERVICE_WAIT)
    await user.should_see("Review threads (1 of 1 open)")
    await user.should_see("app/package.json:13")
    await user.should_see("The web command lacks react-dom.")
    await user.should_see("Fix in this PR")
    for marker in ("accept:t1", "edit:t1", "reject:t1", "submit", "review-page-link"):
        await user.should_see(marker=marker)
    user.find(marker="edit:t1").click()
    await user.should_see(marker="reply:t1")


async def test_no_review_panel_without_threads(user: User) -> None:
    await user.open("/projects/sample")
    await user.should_see(marker="tools", retries=SERVICE_WAIT)
    await user.should_not_see(marker="review-panel")
