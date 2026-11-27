"""Stage 3's exit (spec §16), end to end on replay: the build, the stand-in's review, triage, a
fix run whose trailer addresses its thread, the re-review up to `max_rounds`, and the merge.

The executor runs replay `fixtures/runs/sample-stage-2-*`, and the agents replay the outputs in
`fixtures/replay/stage3-exit.json`, all recorded from the live run of 2026-11-22 (claude builds,
codex reviews, claude triages). The agents are keyed by task and finding, not by input hash:
triage's input holds the PR head sha, which a replayed build's new commits change.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from dogg.backends.base import Backend, BackendRequest, BackendResponse
from dogg.gitops import git
from tests.support import PLANNING
from tests.test_build_node import FIXTURES
from tests.test_fix_run import FixRig, _kinds

pytestmark = pytest.mark.slow

RECORDED = json.loads((FIXTURES / "replay" / "stage3-exit.json").read_text())
THREAD = "sample-af2bdbe1-s2-a1-task-3-1"


class Recorded(Backend):
    """Answers each call with the live run's output for the same task (and finding)."""

    family = "recorded"

    def __init__(self, role: str) -> None:
        self.name = f"recorded-{role}"
        self.role = role
        self.calls: list[str] = []

    def call(self, request: BackendRequest) -> BackendResponse:
        data: Any = request.input
        if self.role == "reviewer":
            key = data.task_ref
        else:
            match = re.search(r"-(task|fix)-(\d+)-(\d+)$", data.thread.id)
            assert match, data.thread.id
            ref = f"Task {match[2]}" if match[1] == "task" else f"fix-{match[2]}"
            key = f"{ref}#{match[3]}"
        self.calls.append(key)
        return BackendResponse(output=RECORDED[self.role][key])


class ExitRig(FixRig):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path, max_rounds=1)
        self.fixtures = FIXTURES  # the recorded runs, fix run included
        self.recorded = Recorded("reviewer")
        self.reviewer_backend = self.recorded  # type: ignore[assignment]
        self.triage_backend = Recorded("triage")  # type: ignore[assignment]

    def settle_merge_decisions(self) -> None:
        """The sample's merge-gate decisions only its doc can settle: move them to phase 2."""
        git(self.repo, "switch", "--quiet", PLANNING)
        spec = self.repo / "spec" / "README.md"
        text = spec.read_text()
        for phrase in ("| Before merge |", "| Before the PR merges |"):
            text = text.replace(phrase, "| Phase 2 |")
        spec.write_text(text)
        git(self.repo, "commit", "--quiet", "-am", "Move S5 and S11 to phase 2")
        git(self.repo, "switch", "--quiet", "main")


def test_stage_3_exit(tmp_path: Path) -> None:
    rig = ExitRig(tmp_path)

    # The build: three runs in two waves, pushed; the stand-in reviews each run (round 0).
    gate = rig.push()
    assert gate["gate"] == "before:merge:stage-2"
    assert sorted(rig.recorded.calls) == ["Task 1", "Task 2", "Task 3"]

    # Its one thread is triaged: a fix.
    assert rig.proposed() == [THREAD]
    assert rig.values()["proposals"][THREAD].disposition == "fix"

    # Accepting it starts one fix run (S41); acknowledging its finding publishes it, and its
    # trailer addresses the thread.
    waiting = rig.accept(THREAD)
    assert _kinds(waiting) == ["ack_boundary"]
    rig.approve(*[a["id"] for a in waiting["actions"]])
    head = git(rig.repo, "log", "-1", "--format=%B", "stage-2").stdout
    assert f"Addresses-Review: {rig.url(THREAD)}" in head
    sha = git(rig.repo, "rev-parse", "stage-2").stdout.strip()
    assert rig.replies(THREAD) == [f"Fixed in {sha[:7]}."]

    # The re-review ran once, which is max_rounds here, and found nothing.
    assert rig.recorded.calls[-1] == "fix-1"
    values = rig.values()
    assert values["review_rounds"] == 1 and values["rereview"] is False
    assert values["approved"] == {} and values["proposals"] == {}

    # The merge: the gate passes, step 13 waits for git, and the merge is recorded.
    rig.settle_merge_decisions()
    waiting = rig.answer_empty()
    assert waiting["gate"] == "step:13"
    git(rig.repo, "merge", "--quiet", "--no-ff", "-m", "Merge stage-2", "stage-2")
    merge = git(rig.repo, "rev-parse", "main").stdout.strip()
    after = rig.answer_empty()
    assert rig.values()["merges"] == {"2": merge}
    assert after["gate"] == "before:stage:3"
