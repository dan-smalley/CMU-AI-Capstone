"""The conductor graph (spec §4.2): gates, answers, routing and ingest.

Steps with no node yet stop at a manual "Mark step <n> done" action (S27). LangGraph re-runs a
node from the top on resume (spec §4.3), so `gate` does its reads in one node and `wait_at_gate`
interrupts in the next: a resume always reaches its interrupt, however the repo has changed since.
Every write lives in `apply_answers`, approvals included: an approval is an `Approve <path>` commit
(S26).

Each node runs in a `node` span; each interrupt and each resume is a span of its own (spec §13).
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, TypedDict

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt

from dogg.agents.reviewer import ReviewerFactory, ReviewFailed, RoundError, review_run
from dogg.conventions.writer import WriterError
from dogg.executors.base import executor_for
from dogg.gitops import GitError, resolve_ref, rev_parse
from dogg.graph import build as building
from dogg.graph.build import BuildError, BuildFactory, BuildSetup
from dogg.graph.review import Review, TriageFactory
from dogg.graph.state import ProjectState
from dogg.ledger import Ledger, LedgerError, gate_title
from dogg.models import (
    Action,
    ActionAnswer,
    Blocker,
    Decision,
    DecisionAnswer,
    DocAnchor,
    GateAnswer,
    GatePayload,
    PrRef,
    ReviewThread,
    action_key,
)
from dogg.tracing import span

MARK_DONE_PREFIX = "mark_step_done:"
_WRITE_ERRORS = (WriterError, GitError, LedgerError)


def open_checkpointer(state: Path) -> SqliteSaver:
    """The checkpointer at `<state>/checkpoints.sqlite`, in WAL mode (spec §12)."""
    state.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(state / "checkpoints.sqlite", check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    serde = JsonPlusSerializer(
        allowed_msgpack_modules=[
            ("dogg.models.gates", "GateStatus"),
            ("dogg.models.gates", "Blocker"),
            ("dogg.models.actions", "Action"),
            ("dogg.models.common", "PrRef"),
            ("dogg.models.review", "TriageProposal"),
            ("dogg.models.review", "IssueDraft"),
            ("dogg.models.review", "Addressing"),
        ]
    )
    saver = SqliteSaver(conn, serde=serde)
    saver.setup()
    return saver


def merge_gate_key(stage: str | None) -> str:
    """A local source has one PR per stage, so a stage's merge gate is keyed by the stage."""
    return f"before:merge:stage-{stage or '1'}"


def _after_step(state: ProjectState, stages: list[str] | None = None) -> dict[str, Any]:
    """Where a project goes once its step is done (spec §2.2)."""
    step = state["step"]
    known = stages if stages is not None else state["stages"]
    fixed = {4: "before:design", 6: "before:spec", 7: "before:roadmap"}
    if step in fixed:
        return {"at_gate": fixed[step]}
    if step == 8:
        return {"at_gate": f"before:stage:{known[0] if known else '1'}"}
    if step == 12:
        return {"at_gate": merge_gate_key(state["roadmap_stage"])}
    if step == 13:
        stage = state["roadmap_stage"]
        if stage in known:
            later = known[known.index(stage) + 1 :]
        else:
            # The roadmap dropped this stage while it ran: go on with what came after it,
            # else with any stage the edit added, rather than finishing early.
            old = state["stages"]
            after = old[old.index(stage) + 1 :] if stage in old else []
            later = [s for s in known if s in after] or [s for s in known if s not in old]
        return {"at_gate": f"before:stage:{later[0]}"} if later else {"finished": True}
    return {"step": step + 1}


def _after_gate(key: str) -> dict[str, Any]:
    update: dict[str, Any] = {"at_gate": None}
    if key == "before:design":
        update["step"] = 5
    elif key == "before:spec":
        update["step"] = 7
    elif key == "before:roadmap":
        update["step"] = 8
    elif key.startswith("before:stage:"):
        update["step"] = 9
        update["roadmap_stage"] = key.removeprefix("before:stage:")
        update.update(
            review_runs=[],
            review_rounds=0,
            rereview=False,
            review_note=None,
            fix=None,
            fix_attempt=0,
        )
    else:
        update["step"] = 13
    return update


class RunJob(TypedDict):
    """What `run_wave` sends to each `run_task` (spec §4.5)."""

    project: str
    run_id: str
    title: str
    plan_text: str
    spec: dict[str, Any]


def _fresh_build(attempt: int) -> dict[str, Any]:
    """Build fields for a stage not built yet in this attempt (spec §4.5)."""
    return {
        "build_attempt": attempt,
        "build_started": False,
        "wave": 0,
        "build_failed": None,
        "stage_start": None,
        "build_tip": None,
        "build_plan": None,
    }


def _record_key(answer: DecisionAnswer) -> str:
    content = f"{answer.option}|{answer.write_in}|{answer.note}"
    return f"record:{answer.decision_id}:{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def _same_answer(decision: Decision, answer: DecisionAnswer) -> bool:
    given = decision.answer
    if given is None:
        return False
    written = " ".join(answer.write_in.split()) if answer.write_in is not None else None
    return (given.option, given.write_in) == (answer.option, written)


class _Node(Protocol):
    # Named like LangGraph's own node protocol, so `add_node` accepts a wrapped node.
    def __call__(self, state: ProjectState) -> Command[str]: ...


def _traced(name: str, node: _Node) -> _Node:
    """Run a node in a `node` span. An interrupt is how a node pauses, not an error."""

    def run(state: ProjectState) -> Command[str]:
        paused: GraphInterrupt | None = None
        where = {"step": state["step"], "at_gate": state["at_gate"]}
        with span("node", name, state["project_id"], input=where) as current:
            try:
                result = node(state)
            except GraphInterrupt as exc:
                paused = exc
                current.output = {"interrupted": True}
            else:
                update = result.update if isinstance(result.update, dict) else {}
                current.output = {"goto": result.goto, "updated": sorted(update)}
        if paused is not None:
            raise paused
        return result

    return run


def _wait(project: str, gate: str, payload: Any) -> Any:
    """`interrupt()` with a span for the pause and another for the answer that resumes it."""
    try:
        answer = interrupt(payload)
    except GraphInterrupt:
        with span("interrupt", gate, project, input=payload):
            pass
        raise
    with span("resume", gate, project, input=answer):
        pass
    return answer


def build_graph(
    ledger: Ledger,
    checkpointer: SqliteSaver,
    triage: TriageFactory | None = None,
    build: BuildFactory | None = None,
    reviewer: ReviewerFactory | None = None,
) -> Any:
    """The conductor. Without `triage`, steps 11 and 12 are marked done by hand and the merge
    gate has no review blockers. Without `build`, step 9 is marked done by hand. Without
    `reviewer`, so is step 10."""

    # A wave's runs start in parallel threads (`Send`), and the store shares one sqlite
    # connection: read the project record one thread at a time.
    record_lock = threading.Lock()

    def build_for(project: str) -> BuildSetup:
        assert build is not None
        with record_lock:
            record = ledger.record(project)
        return build(record, ledger)

    def review_for(project: str) -> Review | None:
        if triage is None:
            return None
        record = ledger.record(project)
        return Review(triage(record, ledger), ledger.store, record)

    def route(state: ProjectState) -> Command[str]:
        if state["finished"]:
            return Command(goto=END)
        if state["at_gate"] is not None:
            return Command(goto="gate")
        step = state["step"]
        if build is not None and step == 9:
            return Command(goto="build")
        if reviewer is not None and step == 10:
            return Command(goto="self_review")
        if triage is not None and step == 13:
            return Command(goto="await_merge")
        if triage is not None and step in (11, 12):
            # Step 12 needs the PR; a project moved straight to it finds the PR first.
            return Command(goto="triage" if step == 12 and state.get("pr") else "await_pr")
        return Command(goto="ingest" if 5 <= step <= 8 else "manual_step")

    def await_pr(state: ProjectState) -> Command[str]:
        """Step 11: find the stage's PR. With none yet, wait; Refresh checks again (§4.6)."""
        review = review_for(state["project_id"])
        assert review is not None
        stage = state["roadmap_stage"]
        pr = review.find_pr(stage)
        if pr is not None:
            update: dict[str, Any] = {"pr": pr}
            if state["step"] == 11:
                update.update(_after_step(state))
            return Command(goto="route", update=update)
        branch = f"stage-{stage or '1'}"
        payload = GatePayload(
            gate=f"step:{state['step']}",
            title=f"Step {state['step']}",
            blockers=[
                Blocker(
                    kind="waiting_external",
                    ref="pr_opened",
                    summary=f"Waiting for a PR from {branch}. Refresh once it is open.",
                )
            ],
            errors=state["errors"],
        )
        return Command(
            goto="wait_at_gate", update={"gate_payload": payload.model_dump(mode="json")}
        )

    def triage_node(state: ProjectState) -> Command[str]:
        """Step 12: triage the PR's threads, then wait at its merge gate."""
        review = review_for(state["project_id"])
        assert review is not None
        update = {**review.triage(state), **_after_step(state), "retriage": False}
        return Command(goto="route", update=update)

    def self_review(state: ProjectState) -> Command[str]:
        """Step 10: the stand-in reviews the pushed build's runs as round 0 (spec §4.2, S21),
        when the project's threads come from it. Its threads are triaged at step 12."""
        from dogg.models import ExecutorRun

        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        rereview = bool(state.get("rereview"))
        # Round 0 is the build's; each re-review of a pushed fix run is the next (S21).
        round_ = (state.get("review_rounds") or 0) + 1 if rereview else 0
        done_update = (
            {"review_rounds": round_, "rereview": False} if rereview else _after_step(state)
        )
        with record_lock:
            record = ledger.record(project)
        if record.project.sources.threads != "standin":
            return Command(goto="route", update={"rereview": False} if rereview else done_update)
        assert reviewer is not None
        ctx = reviewer(record, ledger)
        problem = None
        reviewers = record.project.sources.reviewers.get(record.project.repo.default_branch)
        if reviewers is not None and ctx.login not in reviewers:
            problem = (
                f"The stand-in reviews as {ctx.login}, but the project's reviewers for "
                f"{record.project.repo.default_branch} leave it out, so its threads would be "
                "skipped. Add it to the project's reviewers, then Check again."
            )
        else:
            ids = state.get("review_runs") or []
            runs = [ExecutorRun.model_validate(state["runs"][i]) for i in ids if i in state["runs"]]
            try:
                threads = review_run(ctx, runs, round_, state.get("review_attempt") or 1)
            except (ReviewFailed, RoundError, GitError, OSError) as exc:
                problem = str(exc)
            else:
                with span("node", "self_review:threads", project) as current:
                    current.output = {"round": round_, "runs": ids, "threads": len(threads)}
                return Command(goto="route", update=done_update)
        name = state["at_gate"] or "step:10"
        payload = GatePayload(
            gate=name,
            title=gate_title(name) if state["at_gate"] else "Step 10",
            blockers=[Blocker(kind="failed_run", ref=f"review:{stage}:{round_}", summary=problem)],
            errors=state["errors"],
        )
        return _wait_then_apply(state, name, payload, [])

    def await_merge(state: ProjectState) -> Command[str]:
        """Step 13: the user merges the stage branch with git; once it is on the base, record
        the merge and go on to the next stage's gate, or finish (spec §4.2)."""
        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        review = review_for(project)
        assert review is not None
        pr = state.get("pr") or review.find_pr(stage)
        branch = building.stage_branch(stage)
        base = review.record.project.repo.default_branch
        merged: str | None = None
        try:
            if pr is not None:
                repo = review.repo
                head = rev_parse(repo, resolve_ref(repo, pr.head))
                found = review.ctx.source.get_pr_state(pr).state == "merged"
                if not found:
                    # A fast-forward leaves the head on the base's first-parent line, which
                    # the source counts as merged only for a PR with threads. A stage branch
                    # holding this stage's own run commits has work of its own, so it counts.
                    found = any(
                        review.on_head(sha, pr) for sha in _stage_run_heads(state, stage)
                    ) and review._on(head, resolve_ref(repo, pr.base))
                if found:
                    merged = building.merge_commit(repo, head, resolve_ref(repo, pr.base))
        except GitError:
            merged = None
        if merged is not None:
            with span("node", "await_merge:merged", project) as current:
                current.output = {"stage": stage, "merge": merged}
            # The roadmap may have gained a stage while this one ran: read it now, as the
            # manual step 13 does, so the next stage's gate is not skipped.
            stages = [found.id for found in ledger.discovery(project).stages]
            update = {"merges": {**(state.get("merges") or {}), stage: merged}, "stages": stages}
            return Command(goto="route", update={**update, **_after_step(state, stages)})
        offer = _merge_offer(review, stage, base)
        offers = [offer] if offer else []
        how = "here, or with git and then Check again" if offer else "with git, then Check again"
        payload = GatePayload(
            gate="step:13",
            title="Step 13",
            blockers=[
                Blocker(
                    kind="waiting_external",
                    ref="merged",
                    summary=f"Merge {branch} into {base} {how}.",
                )
            ],
            actions=offers,
            errors=state["errors"],
        )
        return _wait_then_apply(state, "step:13", payload, offers)

    def _merge_tips(review: Review, stage: str, base: str) -> tuple[str, str] | None:
        """The stage branch's tip and the local base's, or None without a local base: then
        the user merges it with git."""
        repo = review.repo
        try:
            head = rev_parse(repo, resolve_ref(repo, building.stage_branch(stage)))
            return head, rev_parse(repo, f"refs/heads/{base}")
        except GitError:
            return None

    def _merge_offer(review: Review, stage: str, base: str) -> Action | None:
        """The Merge button's action (S38): the stage branch into the base, at their tips.
        None when there is nothing on the branch to merge."""
        tips = _merge_tips(review, stage, base)
        if tips is None or review._on(*tips):
            return None
        return building.merge_action(stage, base, *tips)

    def apply_merge(state: ProjectState, action: Action) -> str | None:
        """Run an approved merge (S38). Returns why it was refused, or None when it ran."""
        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        review = review_for(project)
        if review is None:
            return "This project has no review source, so dogg.foo can't merge its stage."
        base = review.record.project.repo.default_branch
        tips = _merge_tips(review, stage, base)
        if tips is None or building.merge_action(stage, base, *tips).id != action.id:
            return (
                f"{building.stage_branch(stage)} or {base} moved since the merge was offered; "
                "nothing was merged. Check the new preview and merge again."
            )
        try:
            building.merge_stage(review.repo, stage, base, *tips)
        except (BuildError, GitError) as exc:
            return str(exc)
        return None

    def _stage_run_heads(state: ProjectState, stage: str) -> list[str]:
        from dogg.models import ExecutorRun

        runs = [ExecutorRun.model_validate(r) for r in (state.get("runs") or {}).values()]
        return [r.head_sha for r in runs if r.task.stage == stage and r.head_sha]

    def _plan_ref(state: ProjectState) -> DocAnchor:
        """The stage plan a fix run is told about: the one its build ran from."""
        from dogg.models import ExecutorRun

        stage = state["roadmap_stage"] or "1"
        ids = [*(state.get("review_runs") or []), *state["runs"]]
        for rid in ids:
            if rid in state["runs"]:
                run = ExecutorRun.model_validate(state["runs"][rid])
                if run.task.stage == stage and not run.task.task_ref.startswith("fix-"):
                    return run.task.plan_ref
        base = ledger.record(state["project_id"]).project.repo.default_branch
        return DocAnchor(path="(no stage plan)", branch=base)

    def _fix_threads(review: Review, pr: PrRef, ids: Any) -> list[ReviewThread]:
        wanted = set(ids)
        return [t for t in review.threads(pr) if t.id in wanted]

    def _fix_run_id(state: ProjectState, n: int) -> str:
        stage = state["roadmap_stage"] or "1"
        attempt = state.get("build_attempt") or 1
        return building.run_id(state["project_id"], stage, attempt, f"fix-{n}")

    def fix_actions(state: ProjectState, review: Review, pr: PrRef, key: str) -> list[Action]:
        """At the merge gate: one fix run for the approved fixes, or, once it has run, its
        acknowledgements and push (spec §7.8, S22). Nothing without an executor."""
        if build is None:
            return []
        from dogg.models import ExecutorRun

        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        fix = state.get("fix")
        if fix:
            run = ExecutorRun.model_validate(state["runs"][fix["run_id"]])
            assert run.head_sha is not None
            done = state["done_actions"]
            acks = building.finding_actions(stage, fix["n"], [run], gate=key)
            push = building.push_action(
                stage, run.head_sha, fix["start"], gate=key, what="the fix run"
            )
            # The push follows the last acknowledgement (S41).
            return [a for a in acks if a.id not in done] or [push]
        threads = _fix_threads(review, pr, state.get("approved") or {})
        if not threads:
            return []
        setup = build_for(project)
        n = (state.get("fix_attempt") or 0) + 1
        spec = building.fix_spec(project, stage, _plan_ref(state), threads, "<stage tip>", n)
        command = executor_for(setup.executor, setup.ctx).preview(
            spec, _fix_run_id(state, n), Path("<worktree>")
        )
        plural = "" if len(threads) == 1 else "s"
        lines = [f"Fix run for {len(threads)} thread{plural} on {spec.branch} ({spec.task_ref}):"]
        for t in threads:
            where = f"{t.path}:{t.line}" if t.line else (t.path or "(no file)")
            finding = " ".join((t.comments[0].body if t.comments else "").split())[:100]
            lines.append(f"- {t.id}, {where}: {finding}")
        preview = "\n".join([*lines, "", "The run:", command])
        attempt = state.get("fix_attempt") or 0
        return [building.fix_action(project, stage, key, attempt, threads, preview)]

    def fix_run(state: ProjectState) -> Command[str]:
        """Run the approved fix run (spec §7.8). Its ID is fixed, so a resume finds it. A run
        that fails or changes nothing sends its threads back to triage."""
        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        fix = state["fix"]
        assert fix is not None
        setup = build_for(project)
        review = review_for(project)
        pr = state["pr"]
        assert review is not None and pr is not None
        threads = _fix_threads(review, pr, fix["threads"])
        spec = building.fix_spec(project, stage, _plan_ref(state), threads, fix["start"], fix["n"])
        plan = building.read_plan(ledger, project, stage, setup.build_mode)
        with span("node", "fix_run:run", project, input={"run": fix["run_id"]}) as current:
            run = building.run_or_recover(
                setup,
                spec,
                fix["run_id"],
                "Fix review threads",
                plan.text if plan else "",
                fix_threads=fix["threads"],
            )
            current.output = {"status": run.status, "head": run.head_sha, "error": run.error}
        update: dict[str, Any] = {"runs": {run.id: run.model_dump(mode="json")}}
        if run.status == "succeeded" and run.head_sha:
            update["fix"] = {**fix, "done": True}
            return Command(goto="route", update=update)
        if run.status == "succeeded":
            notes = str((run.report or {}).get("notes") or "no notes")
            why = f"{spec.task_ref} changed nothing, so its threads go back to triage: {notes}"
        else:
            why = building.failure_text(run, setup.ctx.state) + "; its threads go back to triage"
        approved = {k: v for k, v in state["approved"].items() if k not in fix["threads"]}
        update.update(
            approved=approved, fix=None, fix_attempt=fix["n"], errors=[*state["errors"], why]
        )
        return Command(goto="route", update=update)

    def apply_fix_action(
        state: ProjectState,
        action: Action,
        done: set[str],
        update: dict[str, Any],
        errors: list[str],
    ) -> str | None:
        """Run an approved fix-run action at the merge gate. Returns why it was refused."""
        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        key = state["at_gate"]
        review, pr = review_for(project), state.get("pr")
        if build is None or review is None or pr is None or key is None:
            return "This project has no executor or no PR for a fix run."
        setup = build_for(project)
        fix = state.get("fix")
        attempt = state.get("fix_attempt") or 0
        try:
            if action.kind == "start_task":
                if fix:
                    return "A fix run has started already."
                approved = update.get("approved", state.get("approved") or {})
                threads = _fix_threads(review, pr, approved)
                offered = building.fix_action(project, stage, key, attempt, threads, "").id
                if not threads or offered != action.id:
                    return (
                        "The approved fixes changed since this fix run was offered; check the "
                        "new offer and approve again."
                    )
                branch = building.stage_branch(stage)
                update["fix"] = {
                    # When the threads were read for this run: a comment newer than this is a
                    # follow-up the run never saw, so its trailer can't answer it (§7.6).
                    "read_at": datetime.now(UTC).isoformat(),
                    "run_id": _fix_run_id(state, attempt + 1),
                    "n": attempt + 1,
                    "threads": {t.id: t.comments[0].url or t.id for t in threads if t.comments},
                    "start": rev_parse(setup.ctx.repo, resolve_ref(setup.ctx.repo, branch)),
                }
                return None
            if action.kind == "ack_boundary":
                return None
            if not fix or not fix.get("done"):
                return "There is no finished fix run to push."
            from dogg.models import ExecutorRun

            run = ExecutorRun.model_validate(state["runs"][fix["run_id"]])
            acks = building.finding_actions(stage, fix["n"], [run], gate=key)
            missing = [a for a in acks if a.id not in done]
            if missing:
                return f"Acknowledge the {len(missing)} boundary finding(s) before the push."
            assert run.head_sha is not None
            building.publish_build(setup.ctx.repo, stage, run.head_sha, fix["start"])
            # A new Review: the PR head just moved.
            fresh = review_for(project)
            assert fresh is not None
            # Only this run's commits, and only the threads it was given (§7.8).
            read_at = fix.get("read_at")
            _, reply_errors = fresh.link_trailers(
                pr,
                done,
                since=fix["start"],
                only=fix["threads"],
                read_at=datetime.fromisoformat(read_at) if read_at else None,
            )
            errors.extend(reply_errors)
            approved = dict(update.get("approved", state.get("approved") or {}))
            for thread_id in fix["threads"]:
                approved.pop(thread_id, None)  # linked now, or back to triage (§7.8)
            update.update(approved=approved, fix=None, fix_attempt=fix["n"])
            if reviewer is not None:
                limit = reviewer(ledger.record(project), ledger).max_rounds
                rounds = state.get("review_rounds") or 0
                if rounds < limit:
                    update.update(rereview=True, review_runs=[run.id])
                else:
                    update["review_note"] = f"Review round limit reached ({limit})"
            return None
        except (BuildError, GitError) as exc:
            return str(exc)

    def _plan_for(state: ProjectState, setup: BuildSetup) -> building.StagePlan | None:
        """The approved copy once the build has started, else the plan as it reads now."""
        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        saved = state.get("build_plan")
        if state.get("build_started") and not state.get("build_failed") and saved:
            return building.approved_plan(saved, setup.build_mode, stage)
        return building.read_plan(ledger, project, stage, setup.build_mode)

    def build_node(state: ProjectState) -> Command[str]:
        """Step 9 (spec §4.5): offer the build, run its waves, then ask for acknowledgements
        and the push. Reads only; every write is in `apply_answers` or a run."""
        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        setup = build_for(project)
        attempt = state.get("build_attempt") or 1
        done = state["done_actions"]
        name = "step:9"
        try:
            plan = _plan_for(state, setup)
        except BuildError as exc:
            payload = GatePayload(
                gate=name,
                title="Step 9",
                blockers=[Blocker(kind="failed_run", ref=f"plan:{stage}", summary=str(exc))],
                errors=state["errors"],
            )
            return _wait_then_apply(state, name, payload, [])
        if plan is None:
            return Command(goto="manual_step")
        started = bool(state.get("build_started"))
        failed = state.get("build_failed")
        if not started or failed:
            # A retry is a new attempt, so its runs get new IDs and run again.
            next_attempt = attempt + 1 if failed else attempt
            first = plan.waves[0][0]
            spec = building.task_spec(project, stage, plan, first, "<build tip>")
            executor_preview = executor_for(setup.executor, setup.ctx).preview(
                spec, building.run_id(project, stage, next_attempt, first.ref), Path("<worktree>")
            )
            title = "Retry the build" if failed else "Build"
            preview = (
                f"{title} stage {stage} with {setup.executor}, from {plan.path}:\n"
                f"{building.describe_waves(plan)}\n\nEach run:\n{executor_preview}"
            )
            action = building.start_action(project, stage, next_attempt, plan, preview)
            blockers = [
                Blocker(kind="pending_action", ref=action.id, summary=f"{title} stage {stage}")
            ]
            if failed:
                blockers.insert(0, Blocker(kind="failed_run", ref=f"build:{stage}", summary=failed))
            payload = GatePayload(
                gate=name,
                title="Step 9",
                blockers=blockers,
                actions=[action],
                errors=state["errors"],
            )
            return _wait_then_apply(state, name, payload, [action])
        if state.get("wave", 0) < len(plan.waves):
            return Command(goto="run_wave")
        runs = building.runs_for(state["runs"], project, stage, attempt)
        assert state.get("build_tip") and state.get("stage_start")
        acks = [a for a in building.finding_actions(stage, attempt, runs) if a.id not in done]
        push = building.push_action(stage, state["build_tip"] or "", state["stage_start"] or "")
        # The push follows the last acknowledgement, or the build itself without findings (S41).
        actions = acks or [push]
        auto = _runs_itself(state, actions)
        if auto is not None:
            return _run_itself(state, auto)
        notes = [
            f"{run.task.task_ref}: {run.status}, {run.head_sha[:7] if run.head_sha else '-'}"
            for run in runs
        ]
        payload = GatePayload(
            gate=name,
            title="Step 9",
            blockers=[
                Blocker(kind="pending_action", ref=a.id, summary=a.preview.splitlines()[0])
                for a in actions
            ],
            actions=actions,
            errors=state["errors"],
            notes=notes,
        )
        return _wait_then_apply(state, name, payload, actions)

    def _runs_itself(state: ProjectState, actions: list[Action]) -> Action | None:
        """The action dogg runs without asking (S41): a fix run the gate's answer approved, or
        a push once nothing waits for an acknowledgement. One that was refused waits instead."""
        if len(actions) != 1:
            return None
        (action,) = actions
        refused = state.get("auto_refused") or []
        if action.id in refused:
            return None
        if action.kind == "push" or (action.kind == "start_task" and action.gate != "step:9"):
            return action
        return None

    def _run_itself(state: ProjectState, action: Action) -> Command[str]:
        """Apply `action` as if approved, through `apply_answers` like any answer."""
        answer = GateAnswer(actions=[ActionAnswer(action_id=action.id, approved=True)])
        return Command(
            goto="apply_answers",
            update={
                "answer": answer.model_dump(mode="json"),
                "auto_apply": True,
                "pending_actions": {**state["pending_actions"], action.id: action},
            },
        )

    def _wait_then_apply(
        state: ProjectState, name: str, payload: GatePayload, actions: list[Action]
    ) -> Command[str]:
        answer = _wait(state["project_id"], name, payload.model_dump(mode="json"))
        pending = {**state["pending_actions"], **{a.id: a for a in actions}}
        return Command(goto="apply_answers", update={"answer": answer, "pending_actions": pending})

    def run_wave(state: ProjectState) -> Command[str]:
        """Send one run per task in the current wave, each from the build tip (S30)."""
        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        setup = build_for(project)
        plan = _plan_for(state, setup)
        assert plan is not None and state.get("build_tip")
        attempt = state.get("build_attempt") or 1
        sends = [
            Send(
                "run_task",
                {
                    "project": project,
                    "run_id": building.run_id(project, stage, attempt, task.ref),
                    "title": task.title,
                    "plan_text": plan.text,
                    "spec": building.task_spec(
                        project, stage, plan, task, state["build_tip"] or ""
                    ).model_dump(mode="json"),
                },
            )
            for task in plan.waves[state.get("wave", 0)]
        ]
        return Command(goto=sends)

    def run_task(state: RunJob) -> dict[str, Any]:
        """One executor run. Its ID is fixed, so a resume finds it instead of starting it twice."""
        from dogg.models import TaskSpec

        setup = build_for(state["project"])
        spec = TaskSpec.model_validate(state["spec"])
        with span("node", "run_task", state["project"], input={"run": state["run_id"]}) as current:
            run = building.run_or_recover(
                setup, spec, state["run_id"], state["title"], state["plan_text"]
            )
            current.output = {"status": run.status, "head": run.head_sha, "error": run.error}
        return {"runs": {run.id: run.model_dump(mode="json")}}

    def join(state: ProjectState) -> Command[str]:
        """After a wave: stop on a failed run, else merge the wave onto the build tip (S30)."""
        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        setup = build_for(project)
        plan = _plan_for(state, setup)
        assert plan is not None
        attempt = state.get("build_attempt") or 1
        wave = plan.waves[state.get("wave", 0)]
        ids = [building.run_id(project, stage, attempt, task.ref) for task in wave]
        from dogg.models import ExecutorRun

        runs = [
            ExecutorRun.model_validate(state["runs"][rid]) for rid in ids if rid in state["runs"]
        ]
        failed = [run for run in runs if run.status != "succeeded" or run.head_sha is None]
        if failed or len(runs) != len(ids):
            why = (
                building.failure_text(failed[0], setup.ctx.state)
                if failed
                else "a run of this wave is missing"
            )
            return Command(goto="route", update={"build_failed": why})
        tip, error = building.merge_wave(
            setup.ctx.repo, setup.ctx.state, project, stage, state["build_tip"] or "", runs
        )
        if error is not None:
            return Command(goto="route", update={"build_failed": error})
        return Command(goto="route", update={"build_tip": tip, "wave": state.get("wave", 0) + 1})

    def ingest(state: ProjectState) -> Command[str]:
        """The code half of ingest: discovery and parsing. Extraction arrives in stage 4."""
        discovery = ledger.discovery(state["project_id"])
        stages = [stage.id for stage in discovery.stages]
        step = state["step"]
        present = any(
            doc.step == step and doc.lifecycle != "retired" for doc in discovery.docs
        ) or (step == 8 and bool(stages))
        if not present:
            return Command(goto="manual_step", update={"stages": stages})
        return Command(goto="route", update={"stages": stages, **_after_step(state, stages)})

    def manual_step(state: ProjectState) -> Command[str]:
        """A step with no node yet: the user marks it done (S27)."""
        step = state["step"]
        name = f"step:{step}"
        action_id = action_key(
            "mark_step_done", name, f"{state['project_id']}:{state['roadmap_stage']}"
        )
        action = Action(
            id=action_id,
            kind="mark_step_done",
            gate=name,
            subject=name,
            preview=f"Mark step {step} done",
            created_at=datetime.now(UTC),
        )
        payload = GatePayload(
            gate=name,
            title=f"Step {step}",
            blockers=[Blocker(kind="pending_action", ref=action_id, summary=action.preview)],
            actions=[action],
            errors=state["errors"],
        )
        answer = _wait(state["project_id"], name, payload.model_dump(mode="json"))
        pending = {**state["pending_actions"], action_id: action}
        return Command(goto="apply_answers", update={"answer": answer, "pending_actions": pending})

    def gate(state: ProjectState) -> Command[str]:
        project, key = state["project_id"], state["at_gate"]
        assert key is not None
        status = ledger.get_gate_status(project, key)
        proposals = []
        review = review_for(project) if key.startswith("before:merge:") else None
        pr = state.get("pr")
        if review is not None and pr is None:
            # A merge gate saved before triage was set up has no PR yet: find it before the
            # review half is read, so unaddressed threads can't be skipped.
            return Command(goto="await_pr")
        actions: list[Action] = []
        if review is not None and pr is not None:
            fix = state.get("fix")
            if fix and not fix.get("done"):
                return Command(goto="fix_run")
            if state.get("rereview") and reviewer is not None:
                return Command(goto="self_review")
            # A fix whose commit reached the head gets its reply now. Writes live in
            # apply_answers, so go there with no answer; a reply that failed waits for one.
            if review.postable(pr, skip=state.get("reply_failures") or set()):
                return Command(
                    goto="apply_answers",
                    update={"answer": GateAnswer().model_dump(mode="json"), "auto_apply": True},
                )
            # A thread that arrived since step 12, or one whose triage failed when an answer
            # has come in since, goes back through triage before the gate is read.
            if state.get("retriage") or review.needs_triage(state):
                return Command(goto="triage", update={"retriage": False})
            rows = review.rows(state)
            threads = review.blockers(rows)
            actions = fix_actions(state, review, pr, key)
            auto = _runs_itself(state, actions)
            if auto is not None:
                return _run_itself(state, auto)
            threads += [
                Blocker(kind="pending_action", ref=a.id, summary=a.preview.splitlines()[0])
                for a in actions
            ]
            proposals = [
                row.proposal for row in rows if row.proposal is not None and not row.approved
            ]
            status = status.model_copy(
                update={
                    "blockers": [*status.blockers, *threads],
                    "passed": status.passed and not threads,
                    "kinds": status.kinds | {"review"},
                }
            )
        if status.passed:
            return Command(
                goto="route",
                update={
                    "gates": {**state["gates"], key: status},
                    **_after_gate(key),
                },
            )
        open_refs = {b.ref for b in status.blockers if b.kind == "open_decision"}
        decisions = [d for d in ledger.list_decisions(project) if d.id in open_refs]
        payload = GatePayload(
            gate=key,
            title=gate_title(key),
            blockers=status.blockers,
            decisions=decisions,
            proposals=proposals,
            actions=actions,
            errors=state["errors"],
            notes=[state["review_note"]] if state.get("review_note") else [],
        )
        return Command(
            goto="wait_at_gate",
            update={
                "gates": {**state["gates"], key: status},
                "gate_payload": payload.model_dump(mode="json"),
                "pending_actions": {**state["pending_actions"], **{a.id: a for a in actions}},
            },
        )

    def wait_at_gate(state: ProjectState) -> Command[str]:
        payload = state["gate_payload"] or {}
        name = state["at_gate"] or str(payload.get("gate", ""))
        answer = _wait(state["project_id"], name, payload)
        return Command(goto="apply_answers", update={"answer": answer, "gate_payload": None})

    def apply_build_action(
        state: ProjectState, action: Action, done: set[str], update: dict[str, Any]
    ) -> str | None:
        """Run an approved build action. Returns why it was refused, or None when it ran."""
        project, stage = state["project_id"], state["roadmap_stage"] or "1"
        setup = build_for(project)
        attempt = state.get("build_attempt") or 1
        try:
            if action.kind == "start_task":
                if state.get("build_started") and not state.get("build_failed"):
                    return f"The build of stage {stage} has started already."
                next_attempt = attempt + 1 if state.get("build_failed") else attempt
                plan = building.read_plan(ledger, project, stage, setup.build_mode)
                offered = (
                    building.start_action(project, stage, next_attempt, plan, "").id
                    if plan is not None
                    else None
                )
                if offered != action.id:
                    # The approval was for the preview's plan text; it changed since.
                    return (
                        f"The plan for stage {stage} changed since this build was offered; "
                        "check the new preview and approve again."
                    )
                assert plan is not None
                repo = setup.ctx.repo
                base = ledger.record(project).project.repo.default_branch
                start = building.ensure_stage_branch(repo, stage, base)
                update.update(_fresh_build(next_attempt))
                update.update(
                    {
                        "build_started": True,
                        "stage_start": start,
                        "build_tip": start,
                        "build_plan": building.saved_plan(plan),
                    }
                )
                return None
            if action.kind == "ack_boundary":
                return None
            # push: every finding of this build acknowledged first (spec §8.3)
            runs = building.runs_for(state["runs"], project, stage, attempt)
            missing = [
                a for a in building.finding_actions(stage, attempt, runs) if a.id not in done
            ]
            if missing:
                return f"Acknowledge the {len(missing)} boundary finding(s) before the push."
            tip, expected = state.get("build_tip"), state.get("stage_start")
            if not tip or not expected:
                return "There is no finished build to push."
            building.publish_build(setup.ctx.repo, stage, tip, expected)
            update.update(_after_step(state))
            update.update(_fresh_build(attempt + 1))
            update.update(
                {"review_runs": [r.id for r in runs], "review_rounds": 0, "review_attempt": attempt}
            )
            return None
        except (BuildError, GitError) as exc:
            return str(exc)

    def apply_answers(state: ProjectState) -> Command[str]:
        """The only node that writes. Safe to re-run after a crash: what is done reads as done."""
        project = state["project_id"]
        answer = GateAnswer.model_validate(state["answer"])
        done = set(state["done_actions"])
        # A step dogg takes on its own keeps the errors of the answer before it, so a failed row
        # sent with an accepted fix still shows its error; a new answer starts clean (S41).
        errors: list[str] = list(state["errors"]) if state.get("auto_apply") else []
        update: dict[str, Any] = {}

        todo: list[DecisionAnswer] = []
        decisions = {d.id: d for d in ledger.list_decisions(project)} if answer.decisions else {}
        for item in answer.decisions:
            # The repo says what is recorded, not `done`: a decision can be reopened in the doc.
            decision = decisions.get(item.decision_id)
            if decision is None:
                errors.append(f"{item.decision_id} is not a decision in this project.")
                continue
            if _same_answer(decision, item):
                done.add(_record_key(item))  # a crash came after the commit, before the checkpoint
                continue
            todo.append(item)
        if todo:
            try:
                ledger.record_decisions(project, todo, dry_run=False)
                done.update(_record_key(item) for item in todo)
            except _WRITE_ERRORS as exc:
                errors.append(str(exc))

        # Answers go in before the approvals sent with them, so the approved doc already holds
        # them (S36: approving accepts the agent's answers). If any failed, the doc is not
        # approved: the approval was given to the doc with those answers in it.
        unrecorded = bool(errors)
        lifecycles = {doc.path: doc.lifecycle for doc in ledger.list_docs(project)}
        for approval in answer.approvals:
            if unrecorded and approval.verdict == "approve":
                errors.append(
                    f"{approval.doc} was not approved: the answers sent with it were not recorded."
                )
            elif lifecycles.get(approval.doc) in {None, "retired", "superseded"}:
                errors.append(f"{approval.doc} is not a live doc in this project.")
            elif approval.verdict == "approve" and lifecycles[approval.doc] != "agreed":
                try:
                    ledger.set_doc_lifecycle(project, approval.doc, "agreed", dry_run=False)
                except _WRITE_ERRORS as exc:
                    errors.append(str(exc))

        key = state["at_gate"] or ""
        review = review_for(project) if key.startswith("before:merge:") else None
        pr = state.get("pr")
        failures: set[str] = set() if not state.get("auto_apply") else set(state["reply_failures"])
        if answer.triage and (review is None or pr is None):
            errors.append("This project is not at a review gate; the triage answers were not used.")
        elif review is not None and pr is not None:
            if answer.triage:
                triaged, problems = review.answer(state, answer.triage, done, answer.seen)
                update.update(triaged)
                errors += problems
            # Approved fixes whose commit is now on the head get their reply (§7.6).
            problems, failed = review.post_fix_replies(pr, done)
            errors += problems
            failures |= failed
            if (
                not state.get("auto_apply")
                and answer.model_copy(update={"seen": {}}) == GateAnswer()
            ):
                # "Check the gate again" gives threads whose triage failed another try. An answer
                # with content doesn't: retrying agents there would hold up every Submit.
                update["retriage"] = bool(state.get("thread_errors"))

        pending = dict(state["pending_actions"])
        refused = list(state.get("auto_refused") or [])
        for reply in answer.actions:
            action = pending.get(reply.action_id)
            current = state["at_gate"] is None and action is not None
            at_merge_gate = (
                action is not None
                and state["at_gate"] is not None
                and action.gate == state["at_gate"]
                and action.kind in ("start_task", "ack_boundary", "push")
            )
            if at_merge_gate and action is not None:
                if not reply.approved:
                    continue
                problem = apply_fix_action(state, action, done, update, errors)
                if problem:
                    errors.append(problem)
                    if state.get("auto_apply"):
                        refused.append(reply.action_id)
                else:
                    done.add(reply.action_id)  # with its effect, in one checkpoint (§4.4)
                    del pending[reply.action_id]
            elif not current or action is None or action.gate != f"step:{state['step']}":
                # Only the action for the step the project is at; a stale one would skip a gate.
                if reply.action_id.startswith("merge:") and state["step"] == 13:
                    # Offered at tips that have moved since: the step offers the merge anew.
                    errors.append(
                        "The stage branch or the base moved since the merge was offered; "
                        "nothing was merged. Check the new preview and merge again."
                    )
                else:
                    errors.append(f"{reply.action_id} is not an action waiting for approval.")
            elif reply.approved and action.kind == "merge":
                problem = apply_merge(state, action)
                if problem:
                    errors.append(problem)
                else:
                    # Recorded by `await_merge`, which finds the merge on the base next.
                    done.add(reply.action_id)
                    del pending[reply.action_id]
            elif reply.approved and action.kind in ("start_task", "ack_boundary", "push"):
                problem = apply_build_action(state, action, done, update)
                if problem:
                    errors.append(problem)
                    if state.get("auto_apply"):
                        refused.append(reply.action_id)
                else:
                    # In one checkpoint with its effect, so it can't run twice (spec §4.4).
                    done.add(reply.action_id)
                    del pending[reply.action_id]
            elif reply.approved:
                # In one checkpoint with its effect, so it can't run twice (spec §4.4).
                done.add(reply.action_id)
                del pending[reply.action_id]
                # The user may have written the roadmap while the step waited.
                stages = [stage.id for stage in ledger.discovery(project).stages]
                update.update(_after_step(state, stages))
                stage = state["roadmap_stage"]
                # If the roadmap dropped the active stage, keep the old order until the stage
                # after it is chosen: step 13 needs it to know what came next.
                if stage is None or stage in stages or state["step"] == 13:
                    update["stages"] = stages

        if answer.move_to_step is not None:
            if answer.move_to_step >= state["step"]:
                errors.append(f"A project moves back only; it is at step {state['step']}.")
            else:
                done = {key for key in done if not key.startswith(MARK_DONE_PREFIX)}
                pending = {}
                update = {"step": answer.move_to_step, "at_gate": None, "finished": False}
                if answer.move_to_step <= 9:
                    # A new build attempt: new run IDs, and the stage branch is read again.
                    update.update(_fresh_build(state.get("build_attempt", 1) + 1))
                    # A fix run made on the old stage tip no longer applies to the rebuild.
                    update.update(fix=None, rereview=False)
                if answer.move_to_step < 9:
                    update["roadmap_stage"] = None

        return Command(
            goto="route",
            update={
                **update,
                "answer": None,
                "done_actions": done,
                "pending_actions": pending,
                "errors": errors,
                "reply_failures": failures,
                "auto_apply": False,
                "auto_refused": refused,
            },
        )

    graph: StateGraph[Any] = StateGraph(ProjectState)
    nodes: list[tuple[str, _Node, tuple[str, ...]]] = [
        (
            "route",
            route,
            (
                "gate",
                "ingest",
                "manual_step",
                "await_pr",
                "triage",
                "build",
                "self_review",
                "await_merge",
                END,
            ),
        ),
        ("self_review", self_review, ("route", "apply_answers")),
        ("build", build_node, ("apply_answers", "manual_step", "run_wave")),
        ("join", join, ("route",)),
        ("await_pr", await_pr, ("route", "wait_at_gate")),
        ("triage", triage_node, ("route",)),
        ("ingest", ingest, ("route", "manual_step")),
        ("manual_step", manual_step, ("apply_answers",)),
        (
            "gate",
            gate,
            (
                "route",
                "wait_at_gate",
                "apply_answers",
                "triage",
                "await_pr",
                "fix_run",
                "self_review",
            ),
        ),
        ("fix_run", fix_run, ("route",)),
        ("await_merge", await_merge, ("route", "apply_answers")),
        ("wait_at_gate", wait_at_gate, ("apply_answers",)),
        ("apply_answers", apply_answers, ("route",)),
    ]
    for name, node, destinations in nodes:
        graph.add_node(name, _traced(name, node), destinations=destinations)
    graph.add_node("run_wave", _traced("run_wave", run_wave), destinations=("run_task",))
    graph.add_node("run_task", run_task, input_schema=RunJob)
    graph.add_edge("run_task", "join")
    graph.add_edge(START, "route")
    return graph.compile(checkpointer=checkpointer)
