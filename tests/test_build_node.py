"""Stage 3, Task 5: the build node (spec §4.5, §8.1, §8.3, S30, S31)."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from langgraph.types import Command

from dogg.executors.base import ExecContext, RunStore
from dogg.gitops import git, rev_parse
from dogg.graph import build as building
from dogg.graph.build import BuildSetup
from dogg.graph.conductor import build_graph, open_checkpointer
from dogg.graph.state import initial_state
from dogg.ledger import Ledger
from dogg.models import ActionAnswer, ExecutorRun, GateAnswer
from dogg.store import ProjectRecord, Store
from tests.support import clone_sample, register_sample

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
CONFIG = {"configurable": {"thread_id": "sample"}}
STAGES = ["0", "1", "2", "3"]


class Rig:
    def __init__(self, tmp_path: Path, fixtures: Path = FIXTURES) -> None:
        self.state = tmp_path / "state"
        self.store = Store(self.state / "ledger.sqlite")
        self.repo = clone_sample(tmp_path / "sample")
        register_sample(self.store, self.repo)
        self.ledger = Ledger(self.state, self.store, today=lambda: date(2026, 11, 2))
        self.fixtures = fixtures
        self.checkpointer = open_checkpointer(self.state)
        self.graph = build_graph(self.ledger, self.checkpointer, build=self.setup)

    def setup(self, record: ProjectRecord, ledger: Ledger) -> BuildSetup:
        ctx = ExecContext(repo=self.repo, state=self.state, fixtures=self.fixtures)
        return BuildSetup(executor="replay", ctx=ctx)

    def start(self) -> dict[str, Any]:
        state = initial_state("sample", 9, STAGES)
        state["roadmap_stage"] = "2"
        return self.pending(self.graph.invoke(state, CONFIG))

    def pending(self, result: dict[str, Any]) -> dict[str, Any]:
        interrupts = result.get("__interrupt__") or []
        assert interrupts, f"expected an interrupt, got {result}"
        value: dict[str, Any] = interrupts[0].value
        return value

    def approve(self, *ids: str) -> dict[str, Any]:
        answer = GateAnswer(actions=[ActionAnswer(action_id=i, approved=True) for i in ids])
        return self.pending(
            self.graph.invoke(Command(resume=answer.model_dump(mode="json")), CONFIG)
        )

    def values(self) -> dict[str, Any]:
        return self.graph.get_state(CONFIG).values  # type: ignore[no-any-return]

    def branch(self, name: str) -> str | None:
        found = git(
            self.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False
        )
        return found.stdout.strip() or None

    def runs(self) -> dict[str, ExecutorRun]:
        return {k: ExecutorRun.model_validate(v) for k, v in self.values()["runs"].items()}


def _kinds(payload: dict[str, Any]) -> list[str]:
    return [a["kind"] for a in payload["actions"]]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def _built(rig: Rig) -> dict[str, Any]:
    """Start and approve the build; returns the gate after the last wave."""
    offer = rig.start()
    (start,) = offer["actions"]
    return rig.approve(start["id"])


def test_build_offers_one_start_action_with_a_preview(rig: Rig) -> None:
    payload = rig.start()
    assert payload["gate"] == "step:9"
    (action,) = payload["actions"]
    assert action["kind"] == "start_task"
    assert "Wave 1: Task 1: Build the digest; Task 2: Weekly schedule" in action["preview"]
    assert "Wave 2: Task 3: Send the digest" in action["preview"]
    assert "replay" in action["preview"]
    assert rig.branch("stage-2") is None  # nothing is written before the approval


def test_two_waves_run_and_merge(rig: Rig) -> None:
    payload = _built(rig)
    start = rig.values()["stage_start"]
    assert rig.branch("stage-2") == start  # created at the approval, and not moved yet
    # Only the findings wait for the user; the push follows the last one (S41).
    assert _kinds(payload) == ["ack_boundary"]
    runs = rig.runs()
    assert sorted(r.task.task_ref for r in runs.values()) == ["Task 1", "Task 2", "Task 3"]
    assert all(r.status == "succeeded" for r in runs.values())
    built = rig.values()["build_tip"]
    rig.approve(*[a["id"] for a in payload["actions"]])
    tip = rig.branch("stage-2")
    assert tip != start and tip == built
    files = git(rig.repo, "ls-tree", "-r", "--name-only", tip or "").stdout.split()
    for path in ("trailpost/digest.py", "trailpost/schedule.py", "trailpost/send.py"):
        assert path in files
    assert rig.values()["step"] == 10


def test_a_build_with_no_findings_publishes_without_asking(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(building, "finding_actions", lambda *args, **kwargs: [])
    offer = rig.start()
    answer = GateAnswer(actions=[ActionAnswer(action_id=offer["actions"][0]["id"], approved=True)])
    rig.graph.invoke(Command(resume=answer.model_dump(mode="json")), CONFIG)
    # Published, unasked (S41): the stage branch holds the build.
    files = git(rig.repo, "ls-tree", "-r", "--name-only", "stage-2").stdout.split()
    assert "trailpost/send.py" in files
    assert rig.values()["step"] == 10


def test_later_wave_builds_on_earlier_waves(rig: Rig) -> None:
    _built(rig)
    runs = {r.task.task_ref: r for r in rig.runs().values()}
    base = runs["Task 3"].task.base
    assert base != rig.values()["stage_start"]
    files = git(rig.repo, "ls-tree", "-r", "--name-only", base).stdout.split()
    assert "trailpost/digest.py" in files and "trailpost/schedule.py" in files
    for ref in ("Task 1", "Task 2"):
        sha = runs[ref].head_sha or ""
        assert git(rig.repo, "merge-base", "--is-ancestor", sha, base, check=False).returncode == 0


def test_failed_run_stops_the_stage(tmp_path: Path) -> None:
    fixtures = tmp_path / "fixtures"
    shutil.copytree(FIXTURES / "runs", fixtures / "runs")
    shutil.rmtree(fixtures / "runs" / "sample-stage-2-task-2")
    rig = Rig(tmp_path, fixtures)
    payload = _built(rig)
    kinds = [b["kind"] for b in payload["blockers"]]
    assert kinds[0] == "failed_run"
    assert "Task 2 failed" in payload["blockers"][0]["summary"]
    assert "events.jsonl" in payload["blockers"][0]["summary"]
    assert _kinds(payload) == ["start_task"]  # a retry, as a new attempt
    assert "Task 3" not in [r.task.task_ref for r in rig.runs().values()]
    assert rig.branch("stage-2") == rig.values()["stage_start"]


def test_block_findings_need_one_ack_each(tmp_path: Path) -> None:
    fixtures = tmp_path / "fixtures"
    shutil.copytree(FIXTURES / "runs", fixtures / "runs")
    patch = fixtures / "runs" / "sample-stage-2-task-1" / "diff.patch"
    patch.write_text(
        patch.read_text() + "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
        "new file mode 100644\n--- /dev/null\n+++ b/.github/workflows/ci.yml\n"
        "@@ -0,0 +1 @@\n+on: push\n"
    )
    rig = Rig(tmp_path, fixtures)
    payload = _built(rig)
    acks = [a for a in payload["actions"] if a["kind"] == "ack_boundary"]
    assert _kinds(payload) == ["ack_boundary"] * len(acks)  # no push to approve (S41)
    block = next(a for a in acks if a["preview"].startswith("Block, ci_file"))
    start = rig.branch("stage-2")
    rest = [a["id"] for a in acks if a["id"] != block["id"]]
    again = rig.approve(*rest)
    assert [a["id"] for a in again["actions"]] == [block["id"]]
    assert rig.branch("stage-2") == start  # one finding still waits
    rig.approve(block["id"])  # the last acknowledgement publishes
    assert rig.branch("stage-2") != start
    assert rig.values()["step"] == 10


def test_moved_stage_branch_refuses_push(rig: Rig) -> None:
    payload = _built(rig)
    # Someone commits to stage-2 by hand while the build waits for its push.
    worktree = rig.repo.parent / "hand"
    git(rig.repo, "worktree", "add", "--quiet", str(worktree), "stage-2")
    (worktree / "by-hand.txt").write_text("mine\n")
    git(worktree, "add", "by-hand.txt")
    git(worktree, "commit", "--quiet", "-m", "By hand")
    git(rig.repo, "worktree", "remove", str(worktree))
    moved = rig.branch("stage-2")
    again = rig.approve(*[a["id"] for a in payload["actions"]])
    assert any("moved since the build started" in e for e in again["errors"])
    assert rig.branch("stage-2") == moved
    assert rig.values()["step"] == 9
    # The refused push is not tried again on its own: it waits as a button, with the error.
    assert _kinds(again) == ["push"]


def test_a_checked_out_stage_branch_refuses_push(rig: Rig) -> None:
    payload = _built(rig)
    start = rig.branch("stage-2")
    worktree = rig.repo.parent / "looking"
    git(rig.repo, "worktree", "add", "--quiet", str(worktree), "stage-2")
    again = rig.approve(*[a["id"] for a in payload["actions"]])
    assert any("stage-2 is checked out at" in e for e in again["errors"])
    assert rig.branch("stage-2") == start
    assert _kinds(again) == ["push"]
    git(rig.repo, "worktree", "remove", str(worktree))
    rig.approve(*[a["id"] for a in again["actions"]])
    assert rig.branch("stage-2") != start
    assert rig.values()["step"] == 10


def test_an_edited_plan_makes_the_start_approval_stale(rig: Rig) -> None:
    offer = rig.start()
    stale = offer["actions"][0]["id"]
    # The plan changes after its preview was shown.
    worktree = rig.repo.parent / "planning"
    git(rig.repo, "worktree", "add", "--quiet", str(worktree), "docs/planning-2026-10")
    plan = worktree / "docs/superpowers/plans/stage-2.md"
    plan.write_text(plan.read_text() + "\nAlso email the club officers.\n")
    git(worktree, "commit", "--quiet", "-am", "Edit the stage 2 plan")
    git(rig.repo, "worktree", "remove", str(worktree))
    again = rig.approve(stale)
    # The node re-reads the plan on resume, so the stale preview's ID is no longer waiting.
    assert any(f"{stale} is not an action waiting" in e for e in again["errors"])
    assert rig.branch("stage-2") is None and not rig.values()["build_started"]
    fresh = again["actions"][0]
    assert fresh["kind"] == "start_task" and fresh["id"] != stale
    rig.approve(fresh["id"])
    assert "Also email the club officers." in rig.values()["build_plan"]["text"]


def _edit_plan(rig: Rig, text: str) -> None:
    worktree = rig.repo.parent / "planning"
    git(rig.repo, "worktree", "add", "--quiet", str(worktree), "docs/planning-2026-10")
    (worktree / "docs/superpowers/plans/stage-2.md").write_text(text)
    git(worktree, "commit", "--quiet", "-am", "Edit the stage 2 plan")
    git(rig.repo, "worktree", "remove", str(worktree))


def test_a_bad_plan_blocks_until_fixed_and_checked_again(rig: Rig) -> None:
    plan_path = "docs/superpowers/plans/stage-2.md"
    original = git(rig.repo, "show", f"docs/planning-2026-10:{plan_path}").stdout
    _edit_plan(rig, "### Task 1 — A\n\n**Depends on:** Task 9\n")
    payload = rig.start()
    (blocker,) = payload["blockers"]
    assert blocker["kind"] == "failed_run" and "Task 9" in blocker["summary"]
    assert payload["actions"] == []
    _edit_plan(rig, original)
    again = rig.pending(
        rig.graph.invoke(Command(resume=GateAnswer().model_dump(mode="json")), CONFIG)
    )
    assert _kinds(again) == ["start_task"]


def test_resume_marks_an_orphaned_run_failed(rig: Rig) -> None:
    store = RunStore(rig.state)
    rid = building.run_id("sample", "2", 1, "Task 2")
    offer = rig.start()
    # A crash left Task 2's run saved as running, with no process.
    from dogg.models import DocAnchor, TaskSpec

    spec = TaskSpec(
        project_id="sample",
        stage="2",
        task_ref="Task 2",
        prompt="",
        plan_ref=DocAnchor(path="p", branch="b"),
        branch="stage-2",
        base="x",
    )
    store.save(
        ExecutorRun(
            id=rid, executor="replay", provider="replay", task=spec, worktree=Path("w"),
            status="running",
        )
    )  # fmt: skip
    payload = rig.approve(offer["actions"][0]["id"])
    assert store.load(rid).status == "failed"
    assert store.load(rid).error == "interrupted"
    assert payload["blockers"][0]["kind"] == "failed_run"
    assert "interrupted" in payload["blockers"][0]["summary"]


def test_start_and_push_run_once(rig: Rig) -> None:
    offer = rig.start()
    start_id = offer["actions"][0]["id"]
    payload = rig.approve(start_id)
    again = rig.approve(start_id)  # approving twice: the second is not a waiting action
    assert any(start_id in e for e in again["errors"])
    events = RunStore(rig.state).events(building.run_id("sample", "2", 1, "Task 1"))
    assert len([e for e in events if e["kind"] == "final"]) == 1  # Task 1 ran once
    tip, start = rig.values()["build_tip"], rig.values()["stage_start"]
    # A crash after the push, before its checkpoint: publishing again is a no-op.
    building.publish_build(rig.repo, "2", tip, start)
    building.publish_build(rig.repo, "2", tip, start)
    assert rig.branch("stage-2") == tip
    rig.approve(*[a["id"] for a in payload["actions"]])
    assert rig.branch("stage-2") == tip
    assert rig.values()["step"] == 10


def test_without_a_plan_step_9_is_marked_by_hand(rig: Rig) -> None:
    state = initial_state("sample", 9, STAGES)
    state["roadmap_stage"] = "3"  # the sample has no stage 3 plan
    payload = rig.pending(rig.graph.invoke(state, CONFIG))
    assert _kinds(payload) == ["mark_step_done"]


def test_runs_saved_in_state_are_json(rig: Rig) -> None:
    _built(rig)
    for run in rig.values()["runs"].values():
        json.dumps(run)
    assert rev_parse(rig.repo, "stage-2")


def test_run_ids_keep_look_alike_projects_apart() -> None:
    assert building.run_id("foo-bar", "2", 1, "Task 1") != building.run_id(
        "foo--bar", "2", 1, "Task 1"
    )
    assert building.run_id("foo-bar", "2", 1, "Task 1").startswith("foo-bar-")
