"""Step 9: building a stage (spec §4.5, §8.1, §8.3, S8, S30, S31).

The graph's `build` node offers one `start_task` action for the stage. Once it is approved, each
wave of the stage plan runs in parallel (`Send`), every run branching from the stage's private
build tip, and the join merges the wave's runs onto that tip in task order. The stage branch moves
only when the user approves `push`, after every boundary finding is acknowledged, and only if it is
still where it was when the build started (a compare-and-swap).

Run IDs are fixed by project, stage, attempt and task, so a resume after a crash finds a run it
already started instead of starting it again: a run still saved as `running` was interrupted.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dogg.config import Config
from dogg.conventions.plans import PlanError, PlanTask, parse_stage_plan, waves
from dogg.executors.base import ExecContext, RunStore, start_run
from dogg.executors.render import render_fix_prompt, render_task_prompt
from dogg.gitops import (
    GitError,
    checked_out_at,
    detached_worktree,
    git,
    remove_worktree,
    resolve_ref,
    rev_parse,
)
from dogg.ledger import Ledger
from dogg.models import (
    Action,
    BoundaryFinding,
    DocAnchor,
    ExecutorRun,
    ReviewThread,
    TaskSpec,
    action_key,
)
from dogg.models.runs import ExecutorKind
from dogg.store import ProjectRecord


@dataclass(frozen=True)
class BuildSetup:
    """How a project's stages are built: the executor and what a run needs (spec §11)."""

    executor: ExecutorKind
    ctx: ExecContext
    build_mode: str = "tasks"  # S8


BuildFactory = Callable[[ProjectRecord, Ledger], BuildSetup]


@dataclass(frozen=True)
class StagePlan:
    path: str
    branch: str
    commit: str | None
    text: str
    waves: list[list[PlanTask]]


class BuildError(Exception):
    pass


def build_factory(cfg: Config, state: Path, fixtures: Path | None = None) -> BuildFactory:
    """`[executors]`, `[sandbox]` and each project's `build_mode` as a `BuildFactory` (§11)."""
    from dogg.mcp_servers.github.source import DEFAULT_FIXTURES

    def setup(record: ProjectRecord, ledger: Ledger) -> BuildSetup:
        binary = cfg.executors.claude.binary if cfg.executors.claude else "claude"
        ctx = ExecContext(
            repo=Path(record.project.repo.path),
            state=state,
            fixtures=fixtures or DEFAULT_FIXTURES,
            allowlist=list(cfg.sandbox.network_allowlist),
            claude_binary=binary,
        )
        return BuildSetup(
            executor=cfg.executors.default, ctx=ctx, build_mode=record.project.sources.build_mode
        )

    return setup


def stage_branch(stage: str) -> str:
    return f"stage-{stage}"


def read_plan(ledger: Ledger, project: str, stage: str, mode: str) -> StagePlan | None:
    """The stage's plan as waves, or None when the stage has no plan. A bad plan raises
    `BuildError` naming the problem, so the gate can show it."""
    found = ledger.stage_plan(project, stage)
    if found is None:
        return None
    doc, text = found
    return plan_from_text(doc.path, doc.branch, doc.commit, text, mode, stage)


def plan_from_text(
    path: str, branch: str, commit: str | None, text: str, mode: str, stage: str
) -> StagePlan:
    """A plan's waves from its text: the doc read now, or the copy the build was approved on."""
    if mode == "stage":
        title = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.strip()), stage)
        groups = [[PlanTask(ref="stage", title=title, depends_on=None, body=text)]]
    else:
        tasks = parse_stage_plan(text)
        if not tasks:
            raise BuildError(f"{path} has no `### Task <n> — <title>` headings to build")
        try:
            groups = waves(tasks)
        except PlanError as exc:
            raise BuildError(f"{path}: {exc}") from exc
    return StagePlan(path, branch, commit, text, groups)


def saved_plan(plan: StagePlan) -> dict[str, Any]:
    """The plan as approved, kept in state so every wave runs exactly that text."""
    return {"path": plan.path, "branch": plan.branch, "commit": plan.commit, "text": plan.text}


def approved_plan(saved: dict[str, Any], mode: str, stage: str) -> StagePlan:
    return plan_from_text(
        saved["path"], saved["branch"], saved.get("commit"), saved["text"], mode, stage
    )


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _project_key(project: str) -> str:
    """The project's slug plus a hash of its exact ID, so `foo-bar` and `foo--bar` differ."""
    return f"{_slug(project)}-{hashlib.sha256(project.encode('utf-8')).hexdigest()[:8]}"


def run_id(project: str, stage: str, attempt: int, task_ref: str) -> str:
    return f"{_project_key(project)}-s{_slug(stage)}-a{attempt}-{_slug(task_ref)}"


def task_spec(project: str, stage: str, plan: StagePlan, task: PlanTask, base: str) -> TaskSpec:
    return TaskSpec(
        project_id=project,
        stage=stage,
        task_ref=task.ref,
        prompt=render_task_prompt(stage=stage, task_body=task.body, plan_text=plan.text),
        plan_ref=DocAnchor(path=plan.path, branch=plan.branch, commit=plan.commit),
        branch=stage_branch(stage),
        base=base,
    )


def fix_spec(
    project: str, stage: str, plan_ref: DocAnchor, threads: list[ReviewThread], base: str, n: int
) -> TaskSpec:
    """The fix run's task (spec §7.8, S22): every approved thread, on the stage branch."""
    rows = [
        {
            "id": t.id,
            "path": t.path,
            "line": t.line,
            "finding": t.comments[0].body if t.comments else "",
        }
        for t in threads
    ]
    return TaskSpec(
        project_id=project,
        stage=stage,
        task_ref=f"fix-{n}",
        prompt=render_fix_prompt(rows),
        plan_ref=plan_ref,
        branch=stage_branch(stage),
        base=base,
    )


def fix_action(
    project: str, stage: str, gate: str, attempt: int, threads: list[ReviewThread], preview: str
) -> Action:
    """One fix run for the approved threads. Its key covers them and the fix attempt, so a
    duplicate answer runs it once and threads approved again after it get a new one."""
    ids = ",".join(sorted(t.id for t in threads))
    return Action(
        id=action_key("start_task", stage_branch(stage), f"fix:{project}:{attempt}:{ids}"),
        kind="start_task",
        gate=gate,
        subject=stage_branch(stage),
        preview=preview,
        created_at=datetime.now(UTC),
    )


def start_action(project: str, stage: str, attempt: int, plan: StagePlan, preview: str) -> Action:
    refs = ",".join(t.ref for wave in plan.waves for t in wave)
    # The plan's text is in the key, so approving a preview approves exactly that plan.
    digest = hashlib.sha256(plan.text.encode("utf-8")).hexdigest()
    return Action(
        id=action_key("start_task", stage_branch(stage), f"{project}:{attempt}:{refs}:{digest}"),
        kind="start_task",
        gate="step:9",
        subject=stage_branch(stage),
        preview=preview,
        created_at=datetime.now(UTC),
    )


def describe_waves(plan: StagePlan) -> str:
    lines = []
    for number, wave in enumerate(plan.waves, start=1):
        names = "; ".join(f"{t.ref}: {t.title}" for t in wave)
        lines.append(f"Wave {number}: {names}")
    return "\n".join(lines)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_or_recover(
    setup: BuildSetup,
    spec: TaskSpec,
    rid: str,
    title: str,
    plan_text: str,
    fix_threads: dict[str, str] | None = None,
) -> ExecutorRun:
    """Start the run, unless a run with this ID exists already. One saved as queued or running
    was interrupted by a crash: whatever is left of it is stopped and it reads `failed`
    ("interrupted"), and it is never started again (Review Focus 3)."""
    store = RunStore(setup.ctx.state)
    if (store.root / rid / "run.json").exists():
        run = store.load(rid)
        if run.status not in ("queued", "running"):
            return run
        pid_file = store.dir(rid) / "pid"
        with contextlib.suppress(ValueError, OSError):
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            if _alive(pid):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(pid, signal.SIGKILL)
        pid_file.unlink(missing_ok=True)
        run = run.model_copy(
            update={"status": "failed", "error": "interrupted", "finished_at": datetime.now(UTC)}
        )
        store.save(run)
        return run
    ctx = replace(setup.ctx, plan_text=plan_text)
    return start_run(spec, setup.executor, ctx, title=title, run_id=rid, fix_threads=fix_threads)


def failure_text(run: ExecutorRun, state: Path) -> str:
    events = state / "runs" / run.id / "events.jsonl"
    return f"{run.task.task_ref} failed: {run.error or 'no reason given'} (log: {events})"


def merge_wave(
    repo: Path, state: Path, project: str, stage: str, tip: str, runs: list[ExecutorRun]
) -> tuple[str, str | None]:
    """Merge the wave's run commits onto `tip` in task order, on a detached worktree; no branch
    moves. Returns the new tip, or the old one and why the merge failed (S30)."""
    worktree = detached_worktree(repo, state, project, f"build-{_slug(stage)}", tip, hooks=False)
    try:
        for run in runs:
            assert run.head_sha is not None
            merged = git(
                worktree,
                "merge",
                "--quiet",
                "--no-edit",
                "-m",
                f"Merge {run.task.task_ref} into the stage {stage} build",
                run.head_sha,
                check=False,
                hooks=False,
            )
            if merged.returncode != 0:
                git(worktree, "merge", "--abort", check=False, hooks=False)
                detail = (merged.stdout + merged.stderr).strip().splitlines()
                why = detail[-1] if detail else "merge failed"
                return tip, f"{run.task.task_ref} did not merge onto the build: {why}"
        return rev_parse(worktree, "HEAD"), None
    finally:
        remove_worktree(repo, worktree, hooks=False)


def finding_actions(
    stage: str, attempt: int, runs: list[ExecutorRun], gate: str = "step:9"
) -> list[Action]:
    """One `ack_boundary` per `block` finding, one for all `warn` findings (spec §8.3), offered
    at `gate`: step 9 for a build, the merge gate for a fix run."""
    now = datetime.now(UTC)
    actions: list[Action] = []
    warns: list[tuple[ExecutorRun, BoundaryFinding]] = []
    for run in runs:
        for index, finding in enumerate(run.boundary):
            if finding.severity == "warn":
                warns.append((run, finding))
                continue
            actions.append(
                Action(
                    id=action_key("ack_boundary", f"{run.id}:{index}", finding.model_dump_json()),
                    kind="ack_boundary",
                    gate=gate,
                    subject=run.id,
                    preview=f"Block, {finding.check}: {_where(finding)}: {finding.detail}",
                    created_at=now,
                )
            )
    if warns:
        content = json.dumps([[r.id, f.model_dump(mode="json")] for r, f in warns])
        preview = "\n".join(f"Warn, {f.check}: {_where(f)}: {f.detail}" for _, f in warns)
        actions.append(
            Action(
                id=action_key("ack_boundary", f"{stage_branch(stage)}:a{attempt}:warn", content),
                kind="ack_boundary",
                gate=gate,
                subject=stage_branch(stage),
                preview=preview,
                created_at=now,
            )
        )
    return actions


def merge_commit(repo: Path, head: str, base: str) -> str | None:
    """The first commit on `base`'s first-parent line that contains `head`: the merge, or the
    head itself after a fast-forward. None while `head` is not on `base`."""
    if git(repo, "merge-base", "--is-ancestor", head, base, check=False).returncode != 0:
        return None
    head = rev_parse(repo, head)
    first_parent = git(repo, "rev-list", "--first-parent", base).stdout.split()
    if head in first_parent:
        return head  # a fast-forward: the head itself is on the base's line
    line = git(repo, "rev-list", "--first-parent", "--reverse", f"{head}..{base}").stdout.split()
    for sha in line:
        if git(repo, "merge-base", "--is-ancestor", head, sha, check=False).returncode == 0:
            return sha
    return rev_parse(repo, head)


def run_rows(
    state_runs: dict[str, Any], stage: str, done: set[str], repo: Path, state: Path
) -> list[dict[str, Any]]:
    """The stage's runs for the review view (§10.2), in start order, each with its boundary
    findings, `block` first. A `block` finding is acknowledged by its own action; a `warn`
    finding is acknowledged with the rest of its run's warns, which a push requires, so it
    reads acknowledged once the run's commit is on the stage branch."""
    branch = stage_branch(stage)
    try:
        tip: str | None = rev_parse(repo, resolve_ref(repo, branch))
    except GitError:
        tip = None
    rows = []
    for data in state_runs.values():
        run = ExecutorRun.model_validate(data)
        if run.task.stage != stage:
            continue
        pushed = bool(
            tip
            and run.head_sha
            and git(repo, "merge-base", "--is-ancestor", run.head_sha, tip, check=False).returncode
            == 0
        )
        findings = []
        for index, finding in enumerate(run.boundary):
            key = action_key("ack_boundary", f"{run.id}:{index}", finding.model_dump_json())
            acked = pushed or (finding.severity == "block" and key in done)
            label = "Block" if finding.severity == "block" else "Warn"
            findings.append(
                {
                    **finding.model_dump(mode="json"),
                    "text": f"{label}, {finding.check}: {_where(finding)}: {finding.detail}",
                    "acknowledged": acked,
                }
            )
        findings.sort(key=lambda f: f["severity"] != "block")
        rows.append(
            {
                "id": run.id,
                "task_ref": run.task.task_ref,
                "status": run.status,
                "head_sha": run.head_sha,
                "error": run.error,
                "events_path": str(state / "runs" / run.id / "events.jsonl"),
                "findings": findings,
            }
        )
    return rows


def _where(finding: BoundaryFinding) -> str:
    return f"{finding.path}:{finding.line}" if finding.line else finding.path


def push_action(
    stage: str, tip: str, expected: str, gate: str = "step:9", what: str = "the build"
) -> Action:
    return Action(
        id=action_key("push", stage_branch(stage), f"{expected}->{tip}"),
        kind="push",
        gate=gate,
        subject=stage_branch(stage),
        preview=f"Move {stage_branch(stage)} from {expected[:7]} to {what} {tip[:7]}",
        created_at=datetime.now(UTC),
    )


def merge_action(stage: str, base: str, head: str, base_sha: str) -> Action:
    """Step 13's merge, offered for the user to run (S38). Its key covers both tips, so a
    branch that moves gets a new action and an old approval can't merge what it didn't show."""
    branch = stage_branch(stage)
    return Action(
        id=action_key("merge", branch, f"{base}:{base_sha}<-{head}"),
        kind="merge",
        gate="step:13",
        subject=branch,
        preview=f"git merge --no-ff {branch} into {base} ({head[:7]} into {base_sha[:7]})",
        created_at=datetime.now(UTC),
    )


def merge_stage(repo: Path, stage: str, base: str, head: str, base_sha: str) -> str:
    """Merge the stage branch into `base`, as the user would with `git merge --no-ff` (S38).

    It merges `head`, the stage tip the preview showed, never the branch's later tip: a
    branch that moved before the click is refused, and a stage commit made during the merge is
    left out, to be merged next time. It runs in the checkout that holds `base` when that
    checkout is clean. With no checkout on `base`, it runs without a worktree, and one ref
    transaction moves `base` only if both tips are still where the preview showed them.
    Nothing is pushed, a conflict leaves nothing behind, and no hook or attribute from the
    merged branch runs (§8.1). Returns the merge commit."""
    branch = stage_branch(stage)
    try:
        head_ref = resolve_ref(repo, branch)
        now_head = rev_parse(repo, head_ref)
        now_base = rev_parse(repo, f"refs/heads/{base}")
    except GitError as exc:
        raise BuildError(f"Nothing was merged: {exc}") from exc
    if (now_head, now_base) != (head, base_sha):
        raise BuildError(
            f"{branch} or {base} moved since the merge was offered; nothing was merged. "
            "Check the new preview and merge again."
        )
    message = f"Merge branch '{branch}' into {base}"
    holder = checked_out_at(repo, base)
    if holder is not None:
        if (
            git(
                holder, "rev-parse", "--quiet", "--verify", "MERGE_HEAD", check=False, hooks=False
            ).returncode
            == 0
        ):
            # The user's own merge, unfinished: aborting ours must not abort theirs.
            raise BuildError(
                f"{holder} is in the middle of a merge; finish or abort it, then merge again. "
                "Nothing was merged."
            )
        dirty = git(holder, "status", "--porcelain", "--untracked-files=no", hooks=False).stdout
        if dirty.strip():
            raise BuildError(
                f"{base} is checked out at {holder} with uncommitted changes; commit or stash "
                "them, then merge again. Nothing was merged."
            )
        # The merge's result, worked out before the checkout is touched: a conflict is refused
        # here, so a failed merge never runs in the user's checkout.
        tree = git(repo, "merge-tree", "--write-tree", base_sha, head, check=False, hooks=False)
        if tree.returncode != 0:
            raise BuildError(_merge_failure(branch, base, tree.stdout + tree.stderr))
        # An ignored file in the way of what the merge adds was never committed, and git's
        # merge would overwrite or delete it (`--no-overwrite-ignore` doesn't stop ort).
        blocking = _ignored_in_the_way(repo, holder, base_sha, tree.stdout.split()[0])
        if blocking:
            raise BuildError(
                f"{branch} adds a path where {blocking} is an ignored file in {holder}; move it "
                "aside, then merge again. Nothing was merged."
            )
        # `--commit --no-squash` over any `branch.<base>.mergeOptions` that would stop short.
        merged = git(
            holder,
            "merge",
            "--no-ff",
            "--commit",
            "--no-squash",
            "--no-edit",
            "-m",
            message,
            head,
            check=False,
            hooks=False,
        )
        if merged.returncode != 0:
            git(holder, "merge", "--abort", check=False, hooks=False)
            raise BuildError(_merge_failure(branch, base, merged.stdout + merged.stderr))
        commit = rev_parse(holder, "HEAD")
        parents = git(holder, "rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
        if parents != [base_sha, head]:
            # Not the merge asked for. Undo only what this merge did: a merge it left
            # uncommitted, or its own merge commit, back to that commit's first parent. A
            # commit the user made to the base meanwhile stays.
            git(holder, "merge", "--abort", check=False, hooks=False)
            if len(parents) == 2 and parents[1] == head:
                git(holder, "reset", "--quiet", "--keep", parents[0], check=False, hooks=False)
            raise BuildError(
                f"{base} moved while merging, or git did not commit the merge; nothing was merged"
            )
        return commit
    tree = git(repo, "merge-tree", "--write-tree", base_sha, head, check=False, hooks=False)
    if tree.returncode != 0:
        raise BuildError(_merge_failure(branch, base, tree.stdout + tree.stderr))
    commit = git(
        repo,
        "commit-tree",
        tree.stdout.split()[0],
        "-p",
        base_sha,
        "-p",
        head,
        "-m",
        message,
        hooks=False,
    ).stdout.strip()
    if checked_out_at(repo, base) is not None:
        # Checked out meanwhile: moving it now would leave that checkout's files behind.
        raise BuildError(f"{base} was checked out while merging; merge again. Nothing was merged.")
    # One transaction: the base moves only if neither branch moved since the merge was offered.
    moved = git(
        repo,
        "update-ref",
        "--stdin",
        stdin=(
            "start\n"
            f"verify {head_ref} {head}\n"
            f"update refs/heads/{base} {commit} {base_sha}\n"
            "commit\n"
        ),
        check=False,
        hooks=False,
    )
    if moved.returncode != 0:
        raise BuildError(f"{branch} or {base} moved while merging; nothing was merged")
    return commit


def _ignored_in_the_way(repo: Path, checkout: Path, base_sha: str, result: str) -> str | None:
    """An ignored file in `checkout` that the merge would replace: one at a path the merge's
    `result` tree adds over the base (renames and directory renames land where git puts
    them), at a directory it adds a path under, or inside a path it adds as a file."""
    diff = git(
        repo,
        "diff",
        "--name-only",
        "-z",
        "--no-renames",
        "--diff-filter=A",
        base_sha,
        result,
        hooks=False,
    ).stdout
    added = {path for path in diff.split("\0") if path}
    if not added:
        return None
    parents = {str(parent) for path in added for parent in Path(path).parents} - {"."}
    listed = git(
        checkout,
        "ls-files",
        "-z",
        "--others",
        "--ignored",
        "--exclude-standard",
        "--",
        *(f":(literal){path}" for path in sorted(added | parents)),
        hooks=False,
    ).stdout
    for path in sorted(p for p in listed.split("\0") if p):
        under_added = any(path.startswith(f"{a}/") for a in added)
        if path in added or path in parents or under_added:
            return path
    return None


def _merge_failure(branch: str, base: str, output: str) -> str:
    conflicts = [line for line in output.splitlines() if line.startswith("CONFLICT")]
    detail = conflicts[0] if conflicts else (output.strip().splitlines() or ["merge failed"])[-1]
    return (
        f"{branch} does not merge cleanly into {base} ({detail}); nothing was merged. "
        "Merge it with git, resolve the conflicts, then Check again."
    )


def ensure_stage_branch(repo: Path, stage: str, base_branch: str) -> str:
    """The stage branch's tip, creating the branch from `base_branch` if it does not exist."""
    branch = stage_branch(stage)
    found = git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    if found.returncode == 0:
        return found.stdout.strip()
    start = rev_parse(repo, resolve_ref(repo, base_branch))
    git(repo, "update-ref", f"refs/heads/{branch}", start, "0" * 40, hooks=False)
    return start


def publish_build(repo: Path, stage: str, tip: str, expected: str) -> None:
    """Move the stage branch to the build tip, only if it is still at `expected`."""
    branch = stage_branch(stage)
    current = git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    if current.stdout.strip() == tip:
        return  # already published: a resume after the push, before its checkpoint
    holder = checked_out_at(repo, branch)
    if holder is not None:
        # Moving a checked-out branch leaves that checkout's files and index behind, and its
        # next commit could undo the build.
        raise BuildError(
            f"{branch} is checked out at {holder}; switch that checkout to another branch, "
            "then publish again"
        )
    if current.stdout.strip() != expected:
        raise BuildError(
            f"{branch} moved since the build started ({expected[:7]} -> "
            f"{current.stdout.strip()[:7] or 'deleted'}); nothing was published"
        )
    result = git(
        repo, "update-ref", f"refs/heads/{branch}", tip, expected, check=False, hooks=False
    )
    if result.returncode != 0:
        raise BuildError(f"{branch} moved while publishing; nothing was published")


def runs_for(
    state_runs: dict[str, Any], project: str, stage: str, attempt: int
) -> list[ExecutorRun]:
    """The runs of one build attempt, in the order they were started."""
    prefix = f"{_project_key(project)}-s{_slug(stage)}-a{attempt}-"
    runs = [ExecutorRun.model_validate(r) for r in state_runs.values()]
    return [r for r in runs if r.id.startswith(prefix)]


__all__ = [
    "BuildError",
    "BuildFactory",
    "BuildSetup",
    "StagePlan",
    "describe_waves",
    "ensure_stage_branch",
    "failure_text",
    "finding_actions",
    "fix_action",
    "fix_spec",
    "merge_commit",
    "merge_wave",
    "publish_build",
    "push_action",
    "read_plan",
    "run_id",
    "run_or_recover",
    "run_rows",
    "runs_for",
    "stage_branch",
    "start_action",
    "task_spec",
]
