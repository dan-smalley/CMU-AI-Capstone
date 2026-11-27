"""Starting an executor run, and where its record lives (spec §3.6, §8.1, S31).

`start_run` makes a worktree on a new branch `dogg/run/<run_id>` from `task.base`, runs the
executor in it, and then, as S31 (a) says, commits what changed itself: the executor edits files
only, because its sandbox cannot write the main repo's `.git/`. Then it writes the diff against
`task.base`, runs the boundary checks and saves the run under `<state>/runs/<run_id>/`.

A build run that changed nothing failed. A fix run that changed nothing succeeded with no commit:
its report says which threads it could not fix, and those go back to triage (§7.8).
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from dogg.backends.base import one_line
from dogg.executors.boundary import check_diff
from dogg.gitops import GitError, ensure_worktree, git, remove_worktree, rev_parse
from dogg.models import ExecutorRun, TaskSpec
from dogg.models.runs import ExecutorKind
from dogg.tracing import span
from dogg.tracing.tools import ToolSpans

FIX_SUBJECT = "Fix review threads"
CANCELLED_MARK = "cancelled"  # written by executor-mcp's cancel; the run stays cancelled
EVENT_KINDS = ("message", "tool_call", "tool_result", "blocked", "error", "final")
DEFAULT_TIMEOUT = 30 * 60  # seconds a run may take before it is stopped


@dataclass
class ExecContext:
    """What a run needs from config and the project."""

    repo: Path
    state: Path
    fixtures: Path  # replay runs read <fixtures>/runs/<name>/
    allowlist: list[str] = field(default_factory=list)  # [sandbox] network_allowlist
    claude_binary: str = "claude"
    plan_text: str | None = None  # the stage plan, for the dependency check
    timeout: float = DEFAULT_TIMEOUT


class RunResult(BaseModel):
    status: Literal["succeeded", "failed"]
    summary: str = ""
    report: dict[str, Any] | None = None  # a fix run's {fixed, notes}
    error: str | None = None


class Executor(Protocol):
    def preview(self, task: TaskSpec, run_id: str, worktree: Path) -> str:
        """The dry run: the command line and the generated settings (spec §6.3)."""
        ...

    def run(
        self, task: TaskSpec, run_id: str, worktree: Path, store: RunStore, prompt: str
    ) -> RunResult: ...


class RunStore:
    """`<state>/runs/<run_id>/`: run.json, events.jsonl, diff.patch, boundary.json, configs."""

    def __init__(self, state: Path) -> None:
        self.root = state / "runs"
        self._tool_spans: dict[str, ToolSpans] = {}

    def dir(self, run_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
            raise ValueError(f"not a run ID: {run_id!r}")
        path = self.root / run_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    @contextmanager
    def lock(self, run_id: str) -> Iterator[None]:
        """One writer at a time on a run's record: its finish and a cancel (executor-mcp, another
        process) both read the cancel mark and save, and must not interleave."""
        with (self.dir(run_id) / "lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def cancelled(self, run_id: str) -> bool:
        return (self.dir(run_id) / CANCELLED_MARK).exists()

    def save(self, run: ExecutorRun) -> None:
        target = self.dir(run.id) / "run.json"
        tmp = target.with_name(f"run.{uuid.uuid4().hex}.tmp")  # each save its own temp file
        tmp.write_text(run.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(target)

    def load(self, run_id: str) -> ExecutorRun:
        return ExecutorRun.model_validate_json((self.dir(run_id) / "run.json").read_text("utf-8"))

    def trace_tools(self, run_id: str, spans: ToolSpans | None) -> None:
        """Mirror the run's `tool_call` and `tool_result` events as tool spans (None stops)."""
        if spans is None:
            self._tool_spans.pop(run_id, None)
        else:
            self._tool_spans[run_id] = spans

    def append_event(self, run_id: str, kind: str, data: dict[str, Any]) -> None:
        if kind not in EVENT_KINDS:
            raise ValueError(f"not an event kind: {kind!r}")
        spans = self._tool_spans.get(run_id)
        if spans is not None and kind == "tool_call":
            server = data.get("server")
            spans.start(
                str(data.get("id")),
                str(data.get("name")),
                str(server) if server else None,
                data.get("input") or {},
            )
        elif spans is not None and kind == "tool_result":
            spans.end(str(data.get("id")), data.get("result"), data.get("error"))
        line = {"run_id": run_id, "ts": datetime.now(UTC).isoformat(), "kind": kind, "data": data}
        with (self.dir(run_id) / "events.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(line) + "\n")

    def events(self, run_id: str) -> list[dict[str, Any]]:
        path = self.dir(run_id) / "events.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]


def fix_trailers(report: dict[str, Any], given: dict[str, str]) -> tuple[list[str], list[str]]:
    """One `Addresses-Review: <url>` per thread the report says it fixed, among the threads the
    run was given (thread ID -> URL). Returns the trailers and the IDs that were not given."""
    fixed = report.get("fixed")
    if not isinstance(fixed, list):
        return [], []
    trailers, unknown = [], []
    for thread_id in fixed:
        if isinstance(thread_id, str) and thread_id in given:
            trailers.append(f"Addresses-Review: {given[thread_id]}")
        else:
            unknown.append(str(thread_id))
    return trailers, unknown


def executor_for(name: ExecutorKind, ctx: ExecContext) -> Executor:
    if name == "replay":
        from dogg.executors.replay import ReplayExecutor

        return ReplayExecutor(ctx)
    from dogg.executors.claude import ClaudeExecutor

    return ClaudeExecutor(ctx)


def new_run_id() -> str:
    return f"{datetime.now(UTC):%Y%m%d%H%M%S}-{uuid.uuid4().hex[:8]}"


def _changed(worktree: Path) -> list[str]:
    status = git(
        worktree, "status", "--porcelain", "-z", "--untracked-files=all", hooks=False
    ).stdout
    return [entry[3:] for entry in status.split("\0") if len(entry) > 3]


def start_run(
    task: TaskSpec,
    executor: ExecutorKind,
    ctx: ExecContext,
    *,
    title: str | None = None,
    prompt: str | None = None,
    fix_threads: dict[str, str] | None = None,
    run_id: str | None = None,
) -> ExecutorRun:
    """Run one task to the end (synchronous) and return its saved record.

    `fix_threads` (thread ID -> URL) makes this a fix run: its commit is `Fix review threads`
    with one trailer per thread its report names (S31). `title` names a build commit
    `<task ref>: <title>`.
    """
    store = RunStore(ctx.state)
    run_id = run_id or new_run_id()
    path = ctx.state / "worktrees" / task.project_id / run_id
    run = ExecutorRun(
        id=run_id,
        executor=executor,
        provider="login" if executor == "claude" else "replay",
        task=task,
        worktree=path,
        status="queued",
    )
    store.save(run)
    try:
        worktree = ensure_worktree(
            ctx.repo,
            ctx.state,
            task.project_id,
            run_id,
            f"dogg/run/{run_id}",
            start_point=task.base,
            hooks=False,
        )
    except GitError as exc:
        return _finish(store, run, "failed", error=f"could not make the worktree: {exc}")
    run = run.model_copy(
        update={"worktree": worktree, "status": "running", "started_at": datetime.now(UTC)}
    )
    with store.lock(run_id):
        if store.cancelled(run_id):  # cancelled while queued: never launch
            return _finish(store, run, "cancelled", worktree=worktree, ctx=ctx, locked=True)
        store.save(run)
    runner = executor_for(executor, ctx)
    # A replay with no fixture, when recording is asked for, runs claude live (S37).
    replayed = executor == "replay" and not getattr(runner, "records", lambda _task: False)(task)
    spans = ToolSpans(replay=replayed)
    store.trace_tools(run_id, spans)
    with span(
        "llm",
        f"executor:{executor}",
        task.project_id,
        input={"run": run_id, "task": task.task_ref},
        summary=one_line(f"Build {task.task_ref}" + (f": {title}" if title else "")),
        replay=replayed,
        attrs={"role": "executor", "backend": executor},
    ) as traced:
        try:
            result = runner.run(task, run_id, worktree, store, prompt or task.prompt)
        except Exception as exc:
            with contextlib.suppress(OSError):  # best effort: the state dir may be what failed
                store.append_event(run_id, "error", {"error": str(exc)})
            result = RunResult(status="failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            spans.close_all("the run ended before the tool returned")
            store.trace_tools(run_id, None)
        traced.output = {"status": result.status}
        if result.error:
            traced.error = result.error
    run = run.model_copy(update={"summary": result.summary, "report": result.report})
    if result.status == "failed":
        return _finish(store, run, "failed", error=result.error, worktree=worktree, ctx=ctx)

    try:
        return _commit_run(store, run, task, ctx, worktree, result, title, fix_threads)
    except (GitError, OSError) as exc:
        # A commit that failed (signing, a full disk) still ends the run, and frees its worktree.
        # Logging it is best effort: the state dir may be what failed.
        with contextlib.suppress(OSError):
            store.append_event(run_id, "error", {"error": str(exc)})
        made = _commit_made(worktree, task.base)
        run = run.model_copy(update={"head_sha": made}) if made else run
        return _finish(store, run, "failed", error=f"could not record the run: {exc}",
                       worktree=worktree, ctx=ctx)  # fmt: skip


def _commit_made(worktree: Path, base: str) -> str | None:
    """The run's commit, if one was made before a failure; None when git can't even say."""
    try:
        head = git(worktree, "rev-parse", "--verify", "--quiet", "HEAD", check=False).stdout
        start = git(worktree, "rev-parse", "--verify", "--quiet", base, check=False).stdout
    except OSError:
        return None
    return head.strip() if head.strip() and head.strip() != start.strip() else None


def _commit_run(
    store: RunStore,
    run: ExecutorRun,
    task: TaskSpec,
    ctx: ExecContext,
    worktree: Path,
    result: RunResult,
    title: str | None,
    fix_threads: dict[str, str] | None,
) -> ExecutorRun:
    """Commit the run's changes (S31), write its diff and boundary findings, and finish it."""
    run_id = run.id
    changed = _changed(worktree)
    if not changed:
        if fix_threads is not None:
            return _finish(store, run, "succeeded", worktree=worktree, ctx=ctx)
        return _finish(store, run, "failed", error="no changes", worktree=worktree, ctx=ctx)
    if fix_threads is not None:
        trailers, unknown = fix_trailers(result.report or {}, fix_threads)
        if unknown:
            store.append_event(run_id, "error", {"unknown_threads": unknown})
        message = FIX_SUBJECT + ("\n\n" + "\n".join(trailers) if trailers else "")
    else:
        message = f"{task.task_ref}: {title or task.task_ref}"
    # No hook runs on the executor's output: it could have written one itself (spec §8.1).
    git(worktree, "add", "--all", hooks=False)
    git(worktree, "commit", "--quiet", "--no-verify", "-m", message, hooks=False)
    head = rev_parse(worktree, "HEAD")
    diff = git(
        worktree,
        "diff",
        "--binary",
        "--no-ext-diff",
        "--no-textconv",
        f"{task.base}..{head}",
        hooks=False,
    ).stdout
    (store.dir(run_id) / "diff.patch").write_text(diff, encoding="utf-8")
    findings = check_diff(diff, task=task, plan_text=ctx.plan_text)
    (store.dir(run_id) / "boundary.json").write_text(
        json.dumps([f.model_dump(mode="json") for f in findings], indent=2), encoding="utf-8"
    )
    run = run.model_copy(update={"head_sha": head, "boundary": findings})
    return _finish(store, run, "succeeded", worktree=worktree, ctx=ctx)


def _finish(
    store: RunStore,
    run: ExecutorRun,
    status: Literal["succeeded", "failed", "cancelled"],
    *,
    error: str | None = None,
    worktree: Path | None = None,
    ctx: ExecContext | None = None,
    locked: bool = False,
) -> ExecutorRun:
    try:
        with contextlib.nullcontext() if locked else store.lock(run.id):
            if store.cancelled(run.id):
                status, error = "cancelled", "cancelled by the user"
            run = run.model_copy(
                update={"status": status, "error": error, "finished_at": datetime.now(UTC)}
            )
            store.save(run)
    except OSError:
        # The state dir itself failed: the caller still gets the terminal record (the graph
        # keeps it in its own state), and the worktree still goes.
        run = run.model_copy(
            update={"status": status, "error": error, "finished_at": datetime.now(UTC)}
        )
    finally:
        if worktree is not None and ctx is not None:
            # The commit lives on dogg/run/<id>; the checkout is no longer needed. A failed
            # removal must not hide the run's terminal record.
            with contextlib.suppress(OSError, GitError):
                remove_worktree(ctx.repo, worktree, hooks=False)
    return run
