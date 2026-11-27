"""The reviewer stand-in: one run's diff in, review threads out (spec §4.2, §5.2, S21, S25).

The agent returns findings only: a path, a line, a severity and a body. Code builds each
`ReviewThread` around them (IDs, URLs, dates, the diff hunk), drops a finding whose path is not
in the diff, and keeps the path but drops the line when the line is outside every changed hunk.
The diff reaches the agent labelled (S17), and the flags its scan finds go on every thread of
the round.

A round's threads are one file under `<state>/runs/<project>/github/threads/`, named
`stage-<n>-a<attempt>-round-<k>.json`, which `LocalSource` reads as the stage PR's threads.
Before it, a sidecar `….runs` records the round's run IDs, so a resume reuses a finished round
instead of reviewing again, and a round name taken by other runs is an error rather than an
overwrite.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from dogg import config as config_module
from dogg import tracing
from dogg.agents.triage import MAX_HITS, Hit, _hit
from dogg.agents.untrusted import flag_inputs, label
from dogg.backends.base import (
    Answered,
    Backend,
    BackendError,
    McpServerSpec,
    Prompt,
    one_line,
)
from dogg.backends.runner import run
from dogg.executors.base import RunStore
from dogg.gitops import read_file_at
from dogg.ledger import Ledger
from dogg.mcp_servers.github.source import _create_exclusive
from dogg.mcp_servers.ledger.server import labelled_passage
from dogg.models import ExecutorRun, PrRef, RetrievedPassage, ReviewThread, ThreadComment
from dogg.store import ProjectRecord

ROLE = "reviewer"
REVIEWER_TOOLS = ("get_diff", "search_docs")  # read tools only (§5.2, §6.5)
STANDIN_LOGIN = "dogg-reviewer"
_QUERY_CHARS = 1000


class ReviewerFinding(BaseModel):
    path: str
    line: int | None = None
    severity: Literal["critical", "major", "minor", "nit"]
    body: str = Field(min_length=1)


class ReviewerAnswer(BaseModel):
    """What the agent returns: its findings, most severe first."""

    findings: list[ReviewerFinding]


class ReviewerInput(BaseModel):
    """What the agent is given. The diff, the plan and every hit are labelled (S17)."""

    project: str
    run_id: str
    task_ref: str
    plan: str
    diff: str
    hits: list[Hit]
    prompt_version: str


class RoundError(Exception):
    """A round's files disagree with the runs it is asked to review. The message is for the
    user."""


class ReviewFailed(Exception):
    """The reviewer could not review a run: every backend failed, or its answer never fit."""


Search = Callable[[str], list[RetrievedPassage]]


@dataclass
class ReviewerContext:
    record: ProjectRecord
    backends: Sequence[Backend]
    state: Path
    ledger: Ledger | None = None
    login: str = STANDIN_LOGIN
    max_steps: int = 8
    max_rounds: int = 2  # re-reviews of fix runs per stage (S21)
    search: Search | None = None  # default: the ledger's hybrid search
    prompt: Prompt = field(default_factory=lambda: Prompt.load(ROLE))

    @property
    def project(self) -> str:
        return self.record.project.id

    def hits(self, query: str) -> list[RetrievedPassage]:
        query = query[:_QUERY_CHARS]
        if self.search is not None:
            found = self.search(query)
        else:
            assert self.ledger is not None
            found = self.ledger.search_docs(self.project, query, k=MAX_HITS)
        return found[:MAX_HITS]


def reviewer_servers(state: Path) -> list[McpServerSpec]:
    """executor-mcp and ledger-mcp, each with only the reviewer's read tool (§6.5)."""
    dogg = [sys.executable, "-m", "dogg.cli", "mcp"]
    state_arg = ["--state", str(state.expanduser().resolve())]
    executor = [*dogg, "executor", "--tools", "get_diff", *state_arg]
    ledger = [*dogg, "ledger", "--tools", "search_docs", *state_arg]
    return [
        McpServerSpec("executor", executor, ("get_diff",)),
        McpServerSpec("ledger", ledger, ("search_docs",)),
    ]


ReviewerFactory = Callable[[ProjectRecord, Ledger], ReviewerContext]


def reviewer_factory(cfg: config_module.Config, state: Path) -> ReviewerFactory:
    """Builds a project's reviewer context from `[roles] reviewer` and `[review]` (§9, §11)."""
    from dogg.backends.build import build_backend

    def build(record: ProjectRecord, ledger: Ledger) -> ReviewerContext:
        servers = reviewer_servers(state)
        return ReviewerContext(
            record=record,
            backends=[build_backend(n, cfg, servers) for n in cfg.roles.get(ROLE, [])],
            state=state,
            ledger=ledger,
            login=cfg.review.standin_login,
            max_steps=cfg.review.max_steps,
            max_rounds=cfg.review.max_rounds,
        )

    return build


# --- The diff ---

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


@dataclass
class _Hunk:
    start: int  # first line on the new side
    count: int
    text: str

    def holds(self, line: int) -> bool:
        return self.start <= line < self.start + max(self.count, 1)


def _path(line: str, prefix: str) -> str | None:
    name = line[len(prefix) :].rstrip("\n")
    if name.startswith('"') and name.endswith('"'):  # git quotes unusual names, C-style
        name = name[1:-1].encode().decode("unicode_escape").encode("latin-1").decode("utf-8")
    if name == "/dev/null":
        return None
    return name[2:] if name[:2] in ("a/", "b/") else name


def diff_files(diff: str) -> dict[str, list[_Hunk]]:
    """Each file the diff changes (its new path, or its old one when deleted) and its hunks."""
    files: dict[str, list[_Hunk]] = {}
    current: list[_Hunk] | None = None
    old: str | None = None
    hunk: list[str] = []

    def close() -> None:
        if current is not None and hunk:
            match = _HUNK.match(hunk[0])
            assert match is not None
            count = int(match[2]) if match[2] is not None else 1
            current.append(_Hunk(int(match[1]), count, "\n".join(hunk)))
        hunk.clear()

    for line in diff.splitlines():
        if line.startswith("diff --git "):
            close()
            current, old = None, None
        elif line.startswith("--- ") and not hunk:
            old = _path(line, "--- ")
        elif line.startswith("+++ ") and not hunk:
            name = _path(line, "+++ ") or old
            current = files.setdefault(name, []) if name else None
        elif line.startswith("@@"):
            close()
            hunk.append(line)
        elif hunk:
            hunk.append(line)
    close()
    return files


# --- A round ---


def round_files(
    state: Path, project: str, stage: str, round: int, attempt: int = 1
) -> tuple[Path, Path]:
    """The round's thread file and its `.runs` sidecar. The build attempt is in the name, so a
    rebuilt stage (a move back to step 9) reviews afresh instead of colliding with the last."""
    folder = state / "runs" / project / "github" / "threads"
    name = f"stage-{stage}-a{attempt}-round-{round}"
    return folder / f"{name}.json", folder / f"{name}.runs"


def _plan_text(ctx: ReviewerContext, run_: ExecutorRun) -> str:
    anchor = run_.task.plan_ref
    text = read_file_at(ctx.record.project.repo.path, anchor.commit or anchor.branch, anchor.path)
    return label(f"{anchor.branch}:{anchor.path}", text or "")


def _review_one(
    ctx: ReviewerContext, run_: ExecutorRun, pr: PrRef, at: datetime
) -> list[ReviewThread]:
    diff = (RunStore(ctx.state).dir(run_.id) / "diff.patch").read_text(encoding="utf-8")
    files = diff_files(diff)
    flags = flag_inputs(ctx.project, run_.id, {"diff": diff}, [ctx.login], code={"diff"})
    if not files:
        return []  # nothing changed, nothing to review
    query = f"{run_.task.task_ref}\n" + "\n".join(files)
    hits = [_hit(labelled_passage(h)) for h in ctx.hits(query)]
    data = ReviewerInput(
        project=ctx.project,
        run_id=run_.id,
        task_ref=run_.task.task_ref,
        plan=_plan_text(ctx, run_),
        diff=label(f"run:{run_.id}", diff),
        hits=hits,
        prompt_version=ctx.prompt.version,
    )
    answered: list[Answered] = []
    try:
        answer = run(
            ctx.backends,
            ROLE,
            ctx.prompt,
            data,
            ReviewerAnswer,
            REVIEWER_TOOLS,
            ctx.max_steps,
            summary=one_line(f"Review {run_.task.task_ref}"),
            answered=answered,
        )
    except BackendError as error:  # schema errors, step limits, rate limits, a replay miss
        what = f"{run_.task.task_ref} ({run_.id})"
        raise ReviewFailed(f"The reviewer could not review {what}: {error}") from error
    reviewed_by = answered[-1].label() if answered else None
    threads, dropped = [], []
    for index, finding in enumerate(answer.findings, start=1):
        # The exact path first: a file may really be called `b/...`.
        path = finding.path if finding.path in files else finding.path.removeprefix("b/")
        hunks = files.get(path)
        if hunks is None:
            dropped.append(finding.model_dump())
            continue
        line = finding.line
        holding = [h for h in hunks if line is not None and h.holds(line)]
        if not holding:
            line = None
        thread_id = f"{run_.id}-{index}"
        url = f"dogg://{ctx.project}/{pr.head}/threads/{thread_id}"
        threads.append(
            ReviewThread(
                id=thread_id,
                source="standin",
                pr=pr,
                path=path,
                line=line,
                reviewer=ctx.login,
                comments=[
                    ThreadComment(
                        author=ctx.login,
                        body=f"**{finding.severity}**\n\n{finding.body.strip()}",
                        created_at=at,
                        url=url,
                    )
                ],
                diff_hunk=(holding or hunks)[0].text if hunks else None,
                updated_at=at,
                input_flags=flags,
                reviewed_by=reviewed_by,
            )
        )
    if dropped:
        with tracing.span(
            "guardrail", "reviewer-dropped", project=ctx.project, input={"run": run_.id}
        ) as s:
            s.output = {"dropped": dropped, "reason": "path not in the run's diff"}
    return threads


def review_run(
    ctx: ReviewerContext, runs: list[ExecutorRun], round: int, attempt: int = 1
) -> list[ReviewThread]:
    """Review each run's diff for round `round` of its stage, and save the round's threads.

    Idempotent: a round already saved for these runs is read back without calling the
    reviewer. Raises `RoundError` when the round's name is taken by other runs, and
    `ReviewFailed` when the reviewer cannot review a run (nothing is saved then)."""
    if not runs:
        return []
    stage = runs[0].task.stage
    base = ctx.record.project.repo.default_branch
    pr = PrRef(repo=ctx.project, base=base, head=runs[0].task.branch)
    ids = sorted(r.id for r in runs)
    threads_file, runs_file = round_files(ctx.state, ctx.project, stage, round, attempt)
    name = threads_file.stem
    if runs_file.exists():
        recorded = json.loads(runs_file.read_text(encoding="utf-8"))
        if recorded != ids:
            raise RoundError(
                f"Review round {name} was already made for runs {', '.join(recorded)}, not "
                f"{', '.join(ids)}. Move {runs_file.parent} aside to review again."
            )
        if threads_file.exists():
            data = json.loads(threads_file.read_text(encoding="utf-8"))
            return [ReviewThread.model_validate(item) for item in data]
    elif threads_file.exists():
        raise RoundError(
            f"Review round {name} has threads but no record of the runs it reviewed "
            f"({runs_file.name} is missing). Move {threads_file} aside to review again."
        )
    elif not _create_exclusive(runs_file, json.dumps(ids)):
        # Another writer reserved this round first: go on only if it was for the same runs.
        recorded = json.loads(runs_file.read_text(encoding="utf-8"))
        if recorded != ids:
            raise RoundError(
                f"Review round {name} was just made for runs {', '.join(recorded)}, not "
                f"{', '.join(ids)}."
            )
    at = datetime.now(UTC)
    threads: list[ReviewThread] = []
    for item in sorted(runs, key=lambda r: r.id):
        threads += _review_one(ctx, item, pr, at)
    text = json.dumps([t.model_dump(mode="json") for t in threads], indent=2)
    if not _create_exclusive(threads_file, text + "\n"):
        # Another writer finished this round first: its threads are the round's.
        data = json.loads(threads_file.read_text(encoding="utf-8"))
        return [ReviewThread.model_validate(item) for item in data]
    return threads


__all__ = [
    "REVIEWER_TOOLS",
    "ROLE",
    "STANDIN_LOGIN",
    "ReviewFailed",
    "ReviewerAnswer",
    "ReviewerContext",
    "ReviewerFactory",
    "ReviewerFinding",
    "ReviewerInput",
    "RoundError",
    "diff_files",
    "review_run",
    "reviewer_factory",
    "round_files",
]
