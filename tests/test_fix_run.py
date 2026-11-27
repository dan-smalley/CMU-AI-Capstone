"""Stage 3, Task 7: the fix run and re-review (spec §4.7, §7.8, S21, S22, S31)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from dogg.executors.base import RunStore
from dogg.gitops import git
from dogg.models import ActionAnswer, GateAnswer, TriageAnswer
from tests.test_build_node import CONFIG, FIXTURES
from tests.test_reviewer_agent import ReviewRig

FIX = {"disposition": "fix", "reason": "A real problem in this stage.", "reply_draft": ""}


def _network_patch(n: int) -> str:
    """A fix with a `network_call` finding, so it waits for its acknowledgement."""
    return (
        f"diff --git a/trailpost/fix_{n}.py b/trailpost/fix_{n}.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/trailpost/fix_{n}.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+import requests\n"
        '+requests.get("https://example.com")\n'
    )


def _patch(n: int) -> str:
    return (
        f"diff --git a/trailpost/fix_{n}.py b/trailpost/fix_{n}.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/trailpost/fix_{n}.py\n"
        "@@ -0,0 +1 @@\n"
        f"+FIXED = {n}\n"
    )


class FixRig(ReviewRig):
    def __init__(self, tmp_path: Path, max_rounds: int = 2) -> None:
        fixtures = tmp_path / "fixtures"
        shutil.copytree(FIXTURES / "runs", fixtures / "runs")
        super().__init__(tmp_path, fixtures=fixtures, max_rounds=max_rounds)
        self.proposal = dict(FIX)

    def record_fix(
        self, n: int, fixed: list[str], changes: bool = True, patch: str | None = None
    ) -> None:
        folder = self.fixtures / "runs" / f"sample-stage-2-fix-{n}"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        (folder / "diff.patch").write_text(patch or (_patch(n) if changes else ""))
        (folder / "report.json").write_text(json.dumps({"fixed": fixed, "notes": "done"}))

    def answer(self, answer: GateAnswer) -> dict[str, Any]:
        from langgraph.types import Command

        resumed = self.graph.invoke(Command(resume=answer.model_dump(mode="json")), CONFIG)
        return self.pending(resumed)

    def accept(self, *ids: str, commit: str | None = None) -> dict[str, Any]:
        triage = [TriageAnswer(thread_id=i, verdict="accept", confirmed_commit=commit) for i in ids]
        return self.answer(GateAnswer(triage=triage))

    def approve(self, *ids: str) -> dict[str, Any]:
        return self.answer(
            GateAnswer(actions=[ActionAnswer(action_id=i, approved=True) for i in ids])
        )

    def proposed(self) -> list[str]:
        return sorted(self.values()["proposals"])

    def url(self, thread_id: str) -> str:
        return f"dogg://sample/stage-2/threads/{thread_id}"

    def fix_runs(self) -> list[str]:
        return sorted(p.name for p in RunStore(self.state).root.glob("*-fix-*"))

    def replies(self, thread_id: str) -> list[str]:
        folder = self.state / "runs" / "sample" / "github" / "replies" / thread_id
        return sorted(p.read_text().partition("\n")[2].strip() for p in folder.glob("*.md"))


def _kinds(payload: dict[str, Any]) -> list[str]:
    return [a["kind"] for a in payload["actions"]]


@pytest.fixture
def rig(tmp_path: Path) -> FixRig:
    rig = FixRig(tmp_path)
    rig.push()
    return rig


def test_accepting_fixes_starts_one_fix_run_and_publishes_it(rig: FixRig) -> None:
    """The Submit that accepts the fixes starts their run; with no findings it is published
    and re-reviewed with no other click (S41)."""
    first, second = rig.proposed()[:2]
    rig.record_fix(1, [first, second])
    calls = len(rig.reviewer_backend.calls)
    payload = rig.accept(first, second)
    (run,) = rig.fix_runs()
    assert run.endswith("fix-1")
    assert "start_task" not in _kinds(payload) and "push" not in _kinds(payload)
    head = git(rig.repo, "log", "-1", "--format=%B", "stage-2").stdout
    assert f"Addresses-Review: {rig.url(first)}" in head
    assert len(rig.reviewer_backend.calls) > calls  # re-reviewed
    rig.answer(GateAnswer())  # nothing new: no second run
    assert rig.fix_runs() == [run]


def test_a_failed_row_keeps_its_error_when_a_fix_starts_with_it(rig: FixRig) -> None:
    """The fix run that starts on its own must not clear the errors of the answer that
    started it, or the page would take the failed row as sent."""
    first, second = rig.proposed()[:2]
    rig.record_fix(1, [first])
    payload = rig.answer(
        GateAnswer(
            triage=[
                TriageAnswer(thread_id=first, verdict="accept"),
                TriageAnswer(thread_id=second, verdict="accept", confirmed_commit="f" * 40),
            ]
        )
    )
    assert rig.fix_runs()  # the good row's fix ran
    assert any(second in e or "f" * 7 in e for e in payload["errors"]), payload["errors"]


def test_a_fix_run_with_findings_publishes_on_the_last_acknowledgement(rig: FixRig) -> None:
    thread = rig.proposed()[0]
    rig.record_fix(1, [thread], patch=_network_patch(1))
    before = git(rig.repo, "rev-parse", "stage-2").stdout.strip()
    waiting = rig.accept(thread)
    assert _kinds(waiting) == ["ack_boundary"]
    assert git(rig.repo, "rev-parse", "stage-2").stdout.strip() == before
    rig.approve(*[a["id"] for a in waiting["actions"]])
    assert git(rig.repo, "rev-parse", "stage-2").stdout.strip() != before
    assert rig.replies(thread)[0].startswith("Fixed in ")


def test_a_refused_fix_push_waits_as_a_button(rig: FixRig) -> None:
    thread = rig.proposed()[0]
    rig.record_fix(1, [thread], patch=_network_patch(1))
    waiting = rig.accept(thread)
    # Someone commits to stage-2 by hand while the acknowledgement waits.
    worktree = rig.repo.parent / "hand"
    git(rig.repo, "worktree", "add", "--quiet", str(worktree), "stage-2")
    (worktree / "by-hand.txt").write_text("mine\n")
    git(worktree, "add", "by-hand.txt")
    git(worktree, "commit", "--quiet", "-m", "By hand")
    git(rig.repo, "worktree", "remove", str(worktree))
    refused = rig.approve(*[a["id"] for a in waiting["actions"]])
    assert refused["errors"]
    assert _kinds(refused) == ["push"]  # not tried again in a loop


@pytest.mark.parametrize("changes", [True, False])
def test_failed_or_empty_fix_run_can_be_started_again(rig: FixRig, changes: bool) -> None:
    thread = rig.proposed()[0]
    if changes:
        shutil.rmtree(rig.fixtures / "runs" / "sample-stage-2-fix-1", ignore_errors=True)
    else:
        rig.record_fix(1, [], changes=False)
    payload = rig.accept(thread)  # missing fixture: the run fails
    assert rig.values()["approved"] == {}
    assert thread in rig.values()["proposals"]  # back through triage
    assert payload["errors"] and "fix-1" in " ".join(payload["errors"])
    assert rig.values()["fix_attempt"] == 1
    rig.record_fix(2, [thread])
    assert rig.accept(thread)["gate"] == "before:merge:stage-2"
    assert rig.fix_runs()[-1].endswith("fix-2")
    assert rig.replies(thread)[0].startswith("Fixed in ")


def test_unfixed_threads_get_another_fix_run(rig: FixRig) -> None:
    first, second = rig.proposed()[:2]
    rig.record_fix(1, [])  # changes, but names neither thread
    rig.accept(first, second)
    values = rig.values()
    assert values["approved"] == {}
    assert {first, second} <= set(values["proposals"])
    rig.record_fix(2, [first, second])
    rig.accept(first, second)
    assert rig.fix_runs()[-1].endswith("fix-2")


def test_trailers_address_named_threads(rig: FixRig) -> None:
    first, second = rig.proposed()[:2]
    rig.record_fix(1, [first])
    rig.accept(first, second)
    head = git(rig.repo, "log", "-1", "--format=%B", "stage-2").stdout
    assert f"Addresses-Review: {rig.url(first)}" in head
    assert rig.url(second) not in head
    sha = git(rig.repo, "rev-parse", "stage-2").stdout.strip()
    assert rig.replies(first) == [f"Fixed in {sha[:7]}."]
    assert rig.replies(second) == []
    values = rig.values()
    assert first not in values["proposals"] and first not in values["approved"]
    assert second in values["proposals"]  # back in triage


def test_report_naming_an_unknown_thread_adds_no_trailer(rig: FixRig) -> None:
    first = rig.proposed()[0]
    rig.record_fix(1, ["sample-made-up-thread", "https://example.com/x"])
    rig.accept(first)
    head = git(rig.repo, "log", "-1", "--format=%B", "stage-2").stdout
    assert "Addresses-Review" not in head
    assert first in rig.values()["proposals"]


def test_rereview_runs_until_max_rounds(tmp_path: Path) -> None:
    rig = FixRig(tmp_path, max_rounds=2)
    rig.push()
    for n in (1, 2, 3):
        threads = rig.proposed()
        rig.record_fix(n, threads)
        rig.reviewer_backend.findings = [
            {"path": f"trailpost/fix_{n}.py", "line": 1, "severity": "minor", "body": "Again."}
        ]
        calls = len(rig.reviewer_backend.calls)
        payload = rig.accept(*threads)
        reviewed = len(rig.reviewer_backend.calls) - calls
        assert reviewed == (1 if n <= 2 else 0), n
    assert rig.values()["review_rounds"] == 2
    assert "Review round limit reached (2)" in payload["notes"]
    folder = rig.state / "runs" / "sample" / "github" / "threads"
    assert sorted(p.name for p in folder.glob("*.json")) == [
        "stage-2-a1-round-0.json",
        "stage-2-a1-round-1.json",
        "stage-2-a1-round-2.json",
    ]


def test_confirmed_commit_path_still_works(rig: FixRig) -> None:
    thread = rig.proposed()[0]
    tip = git(rig.repo, "rev-parse", "stage-2").stdout.strip()
    rig.accept(thread, commit=tip)
    assert rig.replies(thread) == [f"Fixed in {tip[:7]}."]
    assert rig.fix_runs() == []


def test_an_older_fix_trailer_does_not_answer_a_new_approval(rig: FixRig) -> None:
    first, second = rig.proposed()[:2]
    rig.record_fix(1, [first])
    rig.accept(first)
    assert rig.store.get_addressing("sample", first) is not None
    # The user replaces the first fix (a follow-up): its addressing goes. A second fix run for
    # another thread must not re-link the first from fix-1's trailer.
    rig.store.delete_addressing("sample", first)
    rig.record_fix(2, [second])
    rig.accept(second)
    assert rig.store.get_addressing("sample", first) is None
    assert rig.store.get_addressing("sample", second) is not None


def test_a_comment_after_the_fix_run_read_its_threads_stays_a_follow_up(rig: FixRig) -> None:
    from datetime import UTC, datetime

    thread = rig.proposed()[0]
    rig.record_fix(1, [thread], patch=_network_patch(1))
    waiting = rig.accept(thread)  # the run reads its threads here, then waits for its ack
    # The reviewer comments before the push: the run never saw it.
    (path,) = (rig.state / "runs" / "sample" / "github" / "threads").glob("*.json")
    data = json.loads(path.read_text())
    for item in data:
        if item["id"] == thread:
            item["comments"].append(
                {"author": "dogg-reviewer", "body": "Also cover 307.",
                 "created_at": datetime.now(UTC).isoformat()}
            )  # fmt: skip
    path.write_text(json.dumps(data))
    rig.approve(*[a["id"] for a in waiting["actions"]])
    assert rig.replies(thread) == []  # no "Fixed in": the follow-up goes to triage
    assert thread in rig.values()["proposals"]


def test_moving_back_to_build_drops_a_finished_fix(rig: FixRig) -> None:
    thread = rig.proposed()[0]
    rig.record_fix(1, [thread], patch=_network_patch(1))
    rig.accept(thread)  # done, waiting for its acknowledgement
    assert rig.values()["fix"]["done"]
    rig.answer(GateAnswer(move_to_step=9))
    assert rig.values()["fix"] is None
