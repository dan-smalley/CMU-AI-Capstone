"""The triage agent: one review thread in, one proposal out (spec §3.4, §5.1-5.2).

The agent proposes fix, defer or dismiss. Code does the rest: it labels and scans what the agent
reads (S17), builds `needs_you` when the step limit is reached, and removes any claim the repo
does not support before the proposal reaches the user.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from dogg import config as config_module
from dogg.agents.untrusted import flag_inputs, flag_tool_results, labelled_blocks
from dogg.backends.base import (
    Backend,
    BackendError,
    McpServerSpec,
    Prompt,
    SchemaError,
    StepLimitReached,
    ToolCall,
    one_line,
)
from dogg.backends.runner import dumps_raw, run
from dogg.conventions.replies import CONVENTIONS
from dogg.gitops import GitError
from dogg.ledger import Ledger
from dogg.mcp_servers.github.server import labelled_thread
from dogg.mcp_servers.github.source import DEFAULT_FIXTURES, LocalSource
from dogg.mcp_servers.ledger.server import labelled_passage
from dogg.models import (
    IssueDraft,
    PrState,
    RetrievedPassage,
    ReviewThread,
    TriageProposal,
)
from dogg.store import ProjectRecord

ROLE = "triage"
GITHUB_TOOLS = ("list_review_threads", "get_pr_state", "list_issues", "list_commits_since_review")
LEDGER_TOOLS = ("search_docs", "list_decisions")
TRIAGE_TOOLS = GITHUB_TOOLS + LEDGER_TOOLS  # read tools only (§5.1, §6.5)
MAX_HITS = 8
_QUERY_CHARS = 1000


class Hit(BaseModel):
    """A retrieval hit as the agent sees it, best first. The commit and score are left out:
    neither helps the agent, and both move with unrelated commits, which would change the
    input and so its replay key."""

    doc: str
    branch: str
    heading: str | None = None
    text: str


class TriageInput(BaseModel):
    """What the agent is given. Every text from a reviewer, an issue or a doc is labelled."""

    project: str
    thread: ReviewThread
    pr_state: PrState
    hits: list[Hit]
    conventions: str
    prompt_version: str


class AgentProposal(BaseModel):
    """What the agent returns. It cannot say `needs_you`; code adds the thread ID, the input
    flags and any `needs_you` (§5.1)."""

    disposition: Literal["fix", "defer", "dismiss"]
    reason: str
    duplicate_of: int | None = None
    issue_draft: IssueDraft | None = None
    candidate_commits: list[str] = Field(default_factory=list)
    reply_draft: str
    cites: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _new_deferral_has_draft(self) -> AgentProposal:
        if self.disposition == "defer" and self.duplicate_of is None and self.issue_draft is None:
            raise ValueError("a new deferral (defer with no duplicate_of) needs an issue_draft")
        return self


class TriageOutcome(BaseModel):
    """A proposal, or the error to show on the row, with the raw output for a schema error."""

    proposal: TriageProposal | None = None
    error: str | None = None
    raw: str | None = None
    flags: list[str] = Field(default_factory=list)  # S17, kept even when there's no proposal


Search = Callable[[str], list[RetrievedPassage]]


@dataclass
class TriageContext:
    project: str
    backends: Sequence[Backend]
    source: LocalSource
    ledger: Ledger
    max_steps: int = 12
    search: Search | None = None  # default: the ledger's hybrid search
    prompt: Prompt = field(default_factory=lambda: Prompt.load(ROLE))

    def hits(self, thread: ReviewThread) -> list[RetrievedPassage]:
        first = thread.comments[0].body if thread.comments else ""
        query = f"{thread.path or ''}\n{first}"[:_QUERY_CHARS]
        if self.search is not None:
            found = self.search(query)
        else:
            found = self.ledger.search_docs(self.project, query, k=MAX_HITS)
        return found[:MAX_HITS]

    def reviewers(self, thread: ReviewThread) -> list[str]:
        return list(self.source.project.sources.reviewers.get(thread.pr.base, []))


def triage_servers(project: str, state: Path, fixtures: Path | None = None) -> list[McpServerSpec]:
    """The role's MCP servers, each started with only the role's read tools (§6.5)."""
    dogg = [sys.executable, "-m", "dogg.cli", "mcp"]
    state_arg = ["--state", str(state.expanduser().resolve())]
    github = [*dogg, "github", "--project", project, "--tools", ",".join(GITHUB_TOOLS), *state_arg]
    if fixtures is not None:
        github += ["--fixtures", str(fixtures.expanduser().resolve())]
    ledger = [*dogg, "ledger", "--tools", ",".join(LEDGER_TOOLS), *state_arg]
    return [
        McpServerSpec("github", github, GITHUB_TOOLS),
        McpServerSpec("ledger", ledger, LEDGER_TOOLS),
    ]


def context_factory(
    cfg: config_module.Config, state: Path, fixtures: Path = DEFAULT_FIXTURES
) -> Callable[[ProjectRecord, Ledger], TriageContext]:
    """Builds a project's triage context from `[roles] triage` and `[triage]` (§9, §11)."""
    from dogg.backends.build import build_backend

    def build(record: ProjectRecord, ledger: Ledger) -> TriageContext:
        project = record.project.id
        servers = triage_servers(project, state, fixtures)
        names = cfg.roles.get(ROLE, [])
        return TriageContext(
            project=project,
            backends=[build_backend(name, cfg, servers) for name in names],
            source=LocalSource(record, state, fixtures=fixtures),
            ledger=ledger,
            max_steps=cfg.triage.max_steps,
        )

    return build


def _build_input(
    ctx: TriageContext, thread: ReviewThread, hits: list[RetrievedPassage]
) -> TriageInput:
    return TriageInput(
        project=ctx.project,
        thread=labelled_thread(thread),
        pr_state=ctx.source.get_pr_state(thread.pr),
        # Scores are rounded so the replay key does not move with float noise.
        hits=[_hit(labelled_passage(h)) for h in hits],
        conventions=CONVENTIONS,
        prompt_version=ctx.prompt.version,
    )


def _hit(passage: RetrievedPassage) -> Hit:
    anchor = passage.anchor
    return Hit(doc=passage.doc, branch=anchor.branch, heading=anchor.heading, text=passage.text)


def triage_input(ctx: TriageContext, thread: ReviewThread) -> TriageInput:
    """The agent's input for `thread`, labelled (S17)."""
    return _build_input(ctx, thread, ctx.hits(thread))


def _input_texts(thread: ReviewThread, hits: list[RetrievedPassage]) -> dict[str, str]:
    texts = {f"comment:{i}": c.body for i, c in enumerate(thread.comments)}
    if thread.diff_hunk:
        texts["diff_hunk"] = thread.diff_hunk
    for i, hit in enumerate(hits):
        texts[f"hit:{i}"] = hit.text
        if hit.anchor.heading:
            texts[f"hit:{i}:heading"] = hit.anchor.heading
    return texts


def triage_summary(thread: ReviewThread) -> str:
    """What the activity pane says this triage call is doing."""
    where = f"{thread.path}:{thread.line}" if thread.line else thread.path
    return one_line(f"Triage thread {thread.id} on {where or thread.pr.head}")


def triage_thread(ctx: TriageContext, thread: ReviewThread) -> TriageOutcome:
    """Triage one thread. Never raises for an agent or repo failure: the outcome carries the
    error, and the input flags whatever happened."""
    reviewers = ctx.reviewers(thread)
    texts = {f"comment:{i}": c.body for i, c in enumerate(thread.comments)}
    if thread.diff_hunk:
        texts["diff_hunk"] = thread.diff_hunk
    try:
        hits = ctx.hits(thread)
        data = _build_input(ctx, thread, hits)
    except (GitError, LookupError, ValueError, OSError) as error:
        early = flag_inputs(ctx.project, thread.id, texts, reviewers)
        return TriageOutcome(
            error=f"triage could not read the thread's context: {error}", flags=early
        )
    flags = set(flag_inputs(ctx.project, thread.id, _input_texts(thread, hits), reviewers))
    calls: list[ToolCall] = []

    def read_flags(more: Sequence[ToolCall] = ()) -> list[str]:
        results = [c.result for c in [*calls, *more]]
        return sorted(flags | set(flag_tool_results(ctx.project, thread.id, results, reviewers)))

    try:
        answer = run(
            ctx.backends,
            ROLE,
            ctx.prompt,
            data,
            AgentProposal,
            TRIAGE_TOOLS,
            ctx.max_steps,
            calls,
            summary=triage_summary(thread),
        )
    except StepLimitReached as limit:
        found = read_flags(limit.calls)
        proposal = _step_limit_proposal(thread, limit, set(found))
        return TriageOutcome(proposal=proposal, flags=found)
    except SchemaError as error:
        return TriageOutcome(error=str(error), raw=dumps_raw(error.raw), flags=read_flags())
    except BackendError as error:  # rate limits on every backend, tool errors, a replay miss
        return TriageOutcome(error=str(error), flags=read_flags())
    found = read_flags()
    try:
        proposal = _checked(ctx, thread, answer)
    except (GitError, LookupError, ValueError, OSError) as error:
        return TriageOutcome(error=f"triage could not check the proposal: {error}", flags=found)
    return TriageOutcome(proposal=proposal.model_copy(update={"input_flags": found}), flags=found)


# --- Checks in code (Review Focus 6) ---


def _checked(ctx: TriageContext, thread: ReviewThread, answer: AgentProposal) -> TriageProposal:
    """The proposal with every claim the repo does not support removed, each said in `reason`."""
    fields: dict[str, Any] = answer.model_dump()
    notes: list[str] = []

    duplicate = answer.duplicate_of
    if duplicate is not None:
        open_issues = {i.number for i in ctx.source.list_issues(thread.pr.repo, state="open")}
        if duplicate not in open_issues:
            fields["duplicate_of"] = None
            notes.append(f"Code removed duplicate_of #{duplicate}: it is not an open issue.")

    on_pr = [c.sha for c in ctx.source.list_commits_since_review(thread.pr, thread.id).commits]
    commits, dropped = [], []
    for sha in answer.candidate_commits:
        wanted = sha.strip().lower()
        matches = [full for full in on_pr if len(wanted) >= 7 and full.startswith(wanted)]
        if len(matches) != 1:
            dropped.append(sha)
        elif matches[0] not in commits:
            commits.append(matches[0])
    fields["candidate_commits"] = commits
    if dropped:
        notes.append(
            f"Code removed candidate commit(s) {', '.join(dropped)}: "
            "not a commit on the PR since the review."
        )

    known = {d.id for d in ctx.ledger.list_decisions(ctx.project)}
    cites = [c for c in dict.fromkeys(answer.cites) if c in known]
    unknown = [c for c in answer.cites if c not in known]
    fields["cites"] = cites
    if unknown:
        notes.append(f"Code removed cite(s) {', '.join(unknown)}: no such decision.")

    reason = " ".join([answer.reason.strip(), *notes])
    no_issue = fields["duplicate_of"] is None and fields["issue_draft"] is None
    if fields["disposition"] == "defer" and no_issue:
        # No issue to point at and none drafted: the user decides (no plain accept, §5.1).
        fields.update(disposition="needs_you", reply_draft="")
        reason += (
            " A defer needs an open issue or an issue draft, and this one has neither: "
            "draft the issue or choose another disposition."
        )
    return TriageProposal.model_validate(
        {**fields, "thread_id": thread.id, "reason": reason, "discussion_id": None}
    )


# --- The step limit (§5.1) ---


def _summary(result: object) -> str:
    """One line on what a tool returned."""
    if result is None:
        return "nothing"
    if isinstance(result, dict) and set(result) == {"error"}:
        return f"error: {str(result['error'])[:100]}"
    if isinstance(result, list):
        return f"{len(result)} item{'' if len(result) == 1 else 's'}"
    if isinstance(result, dict):
        return "fields " + ", ".join(sorted(map(str, result)))[:100]
    blocks = labelled_blocks(result)
    if blocks:
        return f"{len(blocks)} labelled text{'' if len(blocks) == 1 else 's'}"
    lines = str(result).strip().splitlines()
    return (lines[0][:100] if lines else "") or "empty text"


def _step_limit_proposal(
    thread: ReviewThread, limit: StepLimitReached, flags: set[str]
) -> TriageProposal:
    lines = [
        f"Triage reached its step limit of {limit.max_steps} tool calls before proposing "
        "anything, so this thread needs you. What it called:"
    ]
    for call in limit.calls:
        arguments = json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)
        if len(arguments) > 80:
            arguments = arguments[:77] + "..."
        lines.append(f"- {call.name} {arguments}: {_summary(call.result)}")
    if not limit.calls:
        lines.append("- no tool call finished")
    lines.append("Choose fix, defer or dismiss yourself.")
    return TriageProposal(
        thread_id=thread.id,
        disposition="needs_you",
        reason="\n".join(lines),
        reply_draft="",
        input_flags=sorted(flags),
    )
