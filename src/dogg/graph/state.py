"""The conductor graph's state (spec §4.1)."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from dogg.models import Action, Addressing, GateStatus, PrRef, TriageProposal


def merge_runs(
    old: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Runs of one wave finish in parallel (spec §4.5): each adds its own entry."""
    return {**(old or {}), **(new or {})}


class ProjectState(TypedDict):
    project_id: str
    step: int
    roadmap_stage: str | None
    gates: dict[str, GateStatus]  # last check, for the UI
    proposals: dict[str, TriageProposal]  # thread_id -> pending proposal
    approved: dict[str, TriageProposal]  # approved fixes waiting for a confirmed commit
    thread_errors: dict[str, dict[str, str | None]]  # thread_id -> {error, raw} from triage
    thread_flags: dict[str, list[str]]  # thread_id -> input flags from its last triage (S17)
    triaged_at: dict[str, str]  # thread_id -> when its last triage read it (ISO time)
    retriage: bool  # "Check the gate again" while threads had failed triage: try them again
    pr: PrRef | None  # the stage's PR, found at step 11
    reply_failures: set[str]  # fix replies that failed since the last answer: not retried alone
    auto_apply: bool  # no answer from the user: fix replies to write, or an action dogg runs
    # Actions dogg ran on its own that were refused (a moved branch): offered as buttons instead,
    # so they are not tried again in a loop (S41).
    auto_refused: list[str]
    addressing: dict[str, Addressing]
    runs: Annotated[dict[str, dict[str, Any]], merge_runs]  # run ID -> ExecutorRun as JSON
    build_attempt: int  # starts at 1; a retry or a move back to step 9 or earlier adds one
    build_started: bool  # the stage's start_task was approved
    wave: int  # the next wave to run, from 0
    build_failed: str | None  # why the build stopped: a failed run or a merge conflict
    stage_start: str | None  # the stage branch's tip when the build started
    build_tip: str | None  # the private tip the waves merge onto (S30)
    build_plan: dict[str, Any] | None  # the plan text the Start approval was given on
    review_runs: list[str]  # the runs the next stand-in review covers: the pushed build's
    review_attempt: int  # the build attempt the stage's review rounds belong to
    review_rounds: int  # stand-in re-reviews of fix runs this stage (S21); the build's is round 0
    rereview: bool  # a pushed fix run waits for the stand-in's re-review
    review_note: str | None  # "Review round limit reached (n)", shown at the merge gate
    fix: dict[str, Any] | None  # the approved fix run: run_id, n, threads (ID -> URL), start, done
    merges: dict[str, str]  # stage -> the commit on the base that merged it (step 13)
    fix_attempt: int  # fix runs ended this stage (pushed, failed or empty); in the fix key (S22)
    pending_actions: dict[str, Action]  # outward actions awaiting approval (spec §6.5)
    done_actions: set[str]  # idempotency keys already executed
    stages: list[str]  # roadmap stage IDs, from the last ingest
    at_gate: str | None  # the gate the project waits at; its step stays the one before the gate
    gate_payload: dict[str, Any] | None  # what wait_at_gate shows; gate read it from the ledger
    answer: dict[str, Any] | None  # the GateAnswer on its way to apply_answers
    errors: list[str]  # why the last answer was not fully applied
    finished: bool


def initial_state(project_id: str, step: int, stages: list[str] | None = None) -> ProjectState:
    stages = stages or []
    return ProjectState(
        project_id=project_id,
        step=step,
        # A project entering in the delivery steps is in its first stage until it says otherwise.
        roadmap_stage=(stages[0] if stages else "1") if step >= 9 else None,
        gates={},
        proposals={},
        approved={},
        thread_errors={},
        thread_flags={},
        triaged_at={},
        retriage=False,
        pr=None,
        reply_failures=set(),
        auto_apply=False,
        auto_refused=[],
        addressing={},
        runs={},
        build_attempt=1,
        build_started=False,
        wave=0,
        build_failed=None,
        stage_start=None,
        build_tip=None,
        build_plan=None,
        review_runs=[],
        review_attempt=1,
        review_rounds=0,
        rereview=False,
        review_note=None,
        fix=None,
        fix_attempt=0,
        merges={},
        pending_actions={},
        done_actions=set(),
        stages=stages,
        at_gate=None,
        gate_payload=None,
        answer=None,
        errors=[],
        finished=False,
    )
