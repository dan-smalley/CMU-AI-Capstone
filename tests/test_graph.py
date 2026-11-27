"""Task 9: the conductor graph, on the sample project."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from langgraph.types import Command

from dogg import tracing
from dogg.gitops import git
from dogg.graph.conductor import build_graph, open_checkpointer
from dogg.graph.state import initial_state
from dogg.ledger import Ledger
from dogg.models import DecisionAnswer, GateAnswer
from dogg.store import Store
from tests.support import PLANNING, clone_sample, register_sample

TODAY = date(2026, 11, 2)
CONFIG = {"configurable": {"thread_id": "sample"}}
PLAN = "trailpost-implementation-plan.md"


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.state = tmp_path / "state"
        self.store = Store(self.state / "ledger.sqlite")
        self.repo = clone_sample(tmp_path / "sample")
        register_sample(self.store, self.repo)
        self.ledger = Ledger(self.state, self.store, today=lambda: TODAY)
        self.graph = build_graph(self.ledger, open_checkpointer(self.state))

    def start(self, step: int, stages: list[str] | None = None) -> dict[str, Any]:
        return self.pending(self.graph.invoke(initial_state("sample", step, stages), CONFIG))

    def pending(self, result: dict[str, Any]) -> dict[str, Any]:
        interrupts = result.get("__interrupt__") or []
        assert interrupts, f"expected an interrupt, got {result}"
        value: dict[str, Any] = interrupts[0].value
        return value

    def answer(self, **fields: Any) -> dict[str, Any]:
        resume = GateAnswer(**fields).model_dump(mode="json")
        return self.graph.invoke(Command(resume=resume), CONFIG)  # type: ignore[no-any-return]

    def values(self) -> dict[str, Any]:
        return self.graph.get_state(CONFIG).values  # type: ignore[no-any-return]

    def planning_subjects(self) -> list[str]:
        return git(self.repo, "log", "--format=%s", PLANNING).stdout.splitlines()


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def _refs(payload: dict[str, Any]) -> set[str]:
    return {blocker["ref"] for blocker in payload["blockers"]}


@pytest.mark.slow
def test_walks_from_step_5_to_step_9_by_answers_alone(rig: Rig) -> None:
    # Steps 5 and 6 have their docs, so the project goes straight to G2.
    payload = rig.start(5)
    assert payload["gate"] == "before:spec"
    assert _refs(payload) == {"A1", "P1", "S13", PLAN}

    # A partial answer: the gate re-checks and asks for the rest.
    payload = rig.pending(rig.answer(decisions=[{"decision_id": "A1", "option": "b"}]))
    assert payload["gate"] == "before:spec"
    assert _refs(payload) == {"P1", "S13", PLAN}

    payload = rig.pending(
        rig.answer(
            decisions=[
                {"decision_id": "P1", "option": "a"},
                {"decision_id": "S13", "write_in": "One reader"},
            ],
            approvals=[{"doc": PLAN, "verdict": "approve"}],
        )
    )
    assert payload["gate"] == "before:roadmap"
    assert rig.values()["step"] == 7
    assert _refs(payload) == {"S1", "S14", "spec/README.md"}

    payload = rig.pending(
        rig.answer(
            decisions=[
                {"decision_id": "S1", "option": "a"},
                {"decision_id": "S14", "write_in": "Per stage"},
            ],
            approvals=[{"doc": "spec/README.md", "verdict": "approve"}],
        )
    )
    assert payload["gate"] == "before:stage:0"
    assert rig.values()["step"] == 8
    assert _refs(payload) == {"docs/superpowers/plans/stage-0.md"}

    payload = rig.pending(
        rig.answer(approvals=[{"doc": "docs/superpowers/plans/stage-0.md", "verdict": "approve"}])
    )
    values = rig.values()
    assert values["step"] == 9
    assert values["roadmap_stage"] == "0"
    assert payload["gate"] == "step:9"
    assert payload["actions"][0]["kind"] == "mark_step_done"

    subjects = rig.planning_subjects()
    for subject in (
        "Record A1: A managed platform",
        "Record P1: Invite only",
        "Record S13: One reader",
        f"Approve {PLAN}",
        "Approve spec/README.md",
    ):
        assert subjects.count(subject) == 1


def test_a_crash_between_a_commit_and_its_checkpoint_runs_it_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.start(6)
    real = rig.ledger.record_decisions

    def crash_after_the_commit(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)
        monkeypatch.setattr(rig.ledger, "record_decisions", real)
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(rig.ledger, "record_decisions", crash_after_the_commit)
    with pytest.raises(RuntimeError, match="simulated crash"):
        rig.answer(decisions=[{"decision_id": "A1", "option": "b"}])
    assert rig.planning_subjects().count("Record A1: A managed platform") == 1

    state = rig.graph.get_state(CONFIG)
    assert state.next == ("apply_answers",)
    payload = rig.pending(rig.graph.invoke(None, CONFIG))
    assert rig.planning_subjects().count("Record A1: A managed platform") == 1
    assert "A1" not in _refs(payload)
    assert any(key.startswith("record:A1:") for key in rig.values()["done_actions"])


def test_the_gate_writes_nothing_before_it_interrupts(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a write before the interrupt")

    for name in ("record_decisions", "record_decision", "set_doc_lifecycle", "add_decision"):
        monkeypatch.setattr(rig.ledger, name, refuse)
    before = git(rig.repo, "for-each-ref").stdout
    payload = rig.start(6)
    assert payload["gate"] == "before:spec"
    # Re-running the node from the top on resume, with nothing to apply, writes nothing either.
    payload = rig.pending(rig.answer())
    assert payload["gate"] == "before:spec"
    assert git(rig.repo, "for-each-ref").stdout == before


def test_an_answer_reopened_in_the_doc_can_be_recorded_again(rig: Rig) -> None:
    rig.start(6)
    rig.answer(decisions=[{"decision_id": "A1", "option": "b"}])
    edit = rig.repo.parent / "edit"
    git(rig.repo, "worktree", "add", "--quiet", str(edit), PLANNING)
    git(edit, "revert", "--no-edit", "HEAD")
    git(rig.repo, "worktree", "remove", "--force", str(edit))
    assert "A1" in _refs(rig.pending(rig.answer()))

    payload = rig.pending(rig.answer(decisions=[{"decision_id": "A1", "option": "b"}]))
    assert "A1" not in _refs(payload)
    assert rig.values()["errors"] == []
    assert rig.planning_subjects().count("Record A1: A managed platform") == 2


def test_an_answer_is_applied_when_the_gate_cleared_while_it_waited(rig: Rig) -> None:
    rig.start(6)
    answers = [
        DecisionAnswer(decision_id="A1", option="b"),
        DecisionAnswer(decision_id="P1", option="a"),
        DecisionAnswer(decision_id="S13", write_in="One reader"),
    ]
    rig.ledger.record_decisions("sample", answers, dry_run=False)
    rig.ledger.set_doc_lifecycle("sample", PLAN, "agreed", dry_run=False)

    payload = rig.pending(rig.answer(move_to_step=2))
    assert payload["gate"] == "step:2"
    assert rig.values()["step"] == 2


def test_a_manual_step_routes_by_the_roadmap_as_it_is_now(rig: Rig) -> None:
    # Started with a stale stage list: the roadmap has more stages than it says.
    payload = rig.start(13, ["0"])
    payload = rig.pending(
        rig.answer(actions=[{"action_id": payload["actions"][0]["id"], "approved": True}])
    )
    assert payload["gate"] == "before:stage:1"
    assert len(rig.values()["stages"]) > 1


def test_manual_step_moves_on_only_when_approved(rig: Rig) -> None:
    payload = rig.start(1)
    assert payload["gate"] == "step:1"
    action = payload["actions"][0]["id"]
    payload = rig.pending(rig.answer(actions=[{"action_id": action, "approved": False}]))
    assert rig.values()["step"] == 1
    assert payload["gate"] == "step:1"
    payload = rig.pending(rig.answer(actions=[{"action_id": action, "approved": True}]))
    assert rig.values()["step"] == 2
    assert payload["gate"] == "step:2"


def test_a_forged_action_id_does_nothing(rig: Rig) -> None:
    rig.start(1)
    payload = rig.pending(
        rig.answer(actions=[{"action_id": "mark_step_done:x:y", "approved": True}])
    )
    assert rig.values()["step"] == 1
    assert "not an action waiting" in payload["errors"][0]
    assert "mark_step_done:x:y" not in rig.values()["done_actions"]


def test_missing_doc_falls_back_to_a_manual_step(rig: Rig) -> None:
    git(rig.repo, "branch", "--quiet", "-D", PLANNING)
    git(rig.repo, "branch", "--quiet", "-dr", f"origin/{PLANNING}")
    # With the planning branch gone, the design reference no longer exists anywhere live.
    payload = rig.start(5)
    assert payload["gate"] == "step:5"


def test_move_to_step_goes_back_and_never_forward(rig: Rig) -> None:
    rig.start(6)
    payload = rig.pending(rig.answer(move_to_step=8))
    assert "moves back only" in payload["errors"][0]
    assert rig.values()["at_gate"] == "before:spec"

    payload = rig.pending(rig.answer(move_to_step=2))
    assert rig.values()["step"] == 2
    assert rig.values()["at_gate"] is None
    assert payload["gate"] == "step:2"


def test_a_step_visited_again_gets_a_fresh_mark_done_that_runs_once(rig: Rig) -> None:
    first = rig.start(2)["actions"][0]["id"]
    payload = rig.pending(rig.answer(actions=[{"action_id": first, "approved": True}]))
    assert rig.values()["step"] == 3

    payload = rig.pending(rig.answer(move_to_step=2))
    again = payload["actions"][0]["id"]
    assert again not in rig.values()["done_actions"]
    payload = rig.pending(rig.answer(actions=[{"action_id": again, "approved": True}]))
    assert rig.values()["step"] == 3

    # Approving it a second time is refused: it already ran.
    payload = rig.pending(rig.answer(actions=[{"action_id": again, "approved": True}]))
    assert rig.values()["step"] == 3
    assert "not an action waiting" in payload["errors"][0]


def test_nodes_interrupts_and_resumes_are_spans(rig: Rig, tmp_path: Path) -> None:
    traces = tmp_path / "traces"
    tracing.configure(tracing.JsonlWriter(traces))
    rig.start(6)
    rig.answer(decisions=[{"decision_id": "A1", "option": "b"}])
    tracing.configure(None)

    records = [
        json.loads(line)
        for path in sorted(traces.glob("*.jsonl"))
        for line in path.read_text().splitlines()
    ]
    names = {(r["kind"], r["name"]) for r in records}
    assert {("node", "route"), ("node", "gate"), ("node", "wait_at_gate")} <= names
    assert {("node", "apply_answers"), ("interrupt", "before:spec")} <= names
    assert ("resume", "before:spec") in names
    # Pausing at an interrupt is not an error.
    assert not [r for r in records if r["error"]]
    assert all(r["project"] == "sample" for r in records)


def test_merge_gate_routes_to_the_next_stage_then_ends(rig: Rig) -> None:
    def mark_done(payload: dict[str, Any]) -> dict[str, Any]:
        return rig.answer(actions=[{"action_id": payload["actions"][0]["id"], "approved": True}])

    payload = rig.start(12, ["0", "1"])
    result = mark_done(payload)
    payload = rig.pending(result)
    assert payload["gate"] == "before:merge:stage-0"
    assert _refs(payload) == {"S5", "S11"}

    # S5 is a conflict in the doc, which only the doc can settle.
    payload = rig.pending(rig.answer(decisions=[{"decision_id": "S5", "option": "a"}]))
    assert payload["errors"]
    assert "S5" in _refs(payload)


def test_checkpoints_use_wal(rig: Rig) -> None:
    conn = sqlite3.connect(rig.state / "checkpoints.sqlite")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_a_stage_dropped_from_the_roadmap_does_not_finish_the_project() -> None:
    from dogg.graph.conductor import _after_step

    state = initial_state("sample", 13, ["0", "1", "2"])
    state["roadmap_stage"] = "0"
    assert _after_step(state, ["1", "2"]) == {"at_gate": "before:stage:1"}
    state["roadmap_stage"] = "1"
    assert _after_step(state, ["0", "2"]) == {"at_gate": "before:stage:2"}
    assert _after_step(state, ["0", "3"]) == {"at_gate": "before:stage:3"}
    state["roadmap_stage"] = "2"
    assert _after_step(state, ["0", "1"]) == {"finished": True}


def test_a_failed_write_is_reported_even_when_the_gate_passes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dogg.conventions.writer import WriterError

    rig.start(6)
    real = rig.ledger.set_doc_lifecycle

    def refuse_the_spec(project: str, doc: str, *args: Any, **kwargs: Any) -> Any:
        if doc == "spec/README.md":
            raise WriterError("spec/README.md could not be approved.")
        return real(project, doc, *args, **kwargs)

    monkeypatch.setattr(rig.ledger, "set_doc_lifecycle", refuse_the_spec)
    payload = rig.pending(
        rig.answer(
            decisions=[
                {"decision_id": "A1", "option": "b"},
                {"decision_id": "P1", "option": "a"},
                {"decision_id": "S13", "write_in": "One reader"},
            ],
            approvals=[
                {"doc": PLAN, "verdict": "approve"},
                {"doc": "spec/README.md", "verdict": "approve"},
            ],
        )
    )
    assert payload["gate"] == "before:roadmap"  # the spec gate passed
    assert rig.values()["errors"] == ["spec/README.md could not be approved."]
    assert payload["errors"] == ["spec/README.md could not be approved."]


def test_a_dropped_stage_keeps_its_order_through_the_merge_step(rig: Rig) -> None:
    # The sample's roadmap has no stage "9": it was dropped while the project ran it.
    payload = rig.start(12, ["9", "10"])
    rig.answer(actions=[{"action_id": payload["actions"][0]["id"], "approved": True}])
    values = rig.values()
    assert values["at_gate"] == "before:merge:stage-9"
    assert values["stages"] == ["9", "10"]  # step 13 still needs to know "10" came next


def test_an_approval_waits_for_the_answers_sent_with_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Approving accepts answers sent with it (S36): if they fail, the doc is not approved."""
    from dogg.conventions.writer import WriterError

    rig.start(5)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise WriterError("A1 could not be recorded.")

    monkeypatch.setattr(rig.ledger, "record_decisions", refuse)
    payload = rig.pending(
        rig.answer(
            decisions=[{"decision_id": "A1", "option": "b"}],
            approvals=[{"doc": PLAN, "verdict": "approve"}],
        )
    )
    assert payload["gate"] == "before:spec"
    assert PLAN in _refs(payload)
    assert rig.values()["errors"] == [
        "A1 could not be recorded.",
        f"{PLAN} was not approved: the answers sent with it were not recorded.",
    ]
    assert f"Approve {PLAN}" not in rig.planning_subjects()
