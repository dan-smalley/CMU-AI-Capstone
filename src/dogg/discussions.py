"""Discussion turns: the user pushes back on a decision or a triage proposal, and the item's own
agent replies (spec §3.7, §5.1-5.2, §10, S10, S17).

A turn calls the decision or triage agent with the item, its pending proposal, the history and
the new message. The agent replies in free text, keeps a one-paragraph summary up to date, and
may return a revised proposal, which code checks exactly as it checks a first one (§5.2). A
revision replaces the pending proposal and is marked `revised`; it never answers anything. A
turn that reaches the step limit changes nothing and says so (§5.1).

Each turn sends the whole history rather than resuming a CLI session (§9.1 allows
`--resume`): the input then holds everything the agent saw, so replay keys stay deterministic
and a lost session cannot change what a turn means. The user's messages and the agent's
earlier replies are untrusted on the way back in (S17): they are labelled and scanned.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, create_model, model_validator

from dogg.agents import decision as decision_agent
from dogg.agents import triage as triage_agent
from dogg.agents.untrusted import flag_inputs, flag_tool_results, label
from dogg.backends.base import (
    Backend,
    BackendError,
    BackendRequest,
    Prompt,
    SchemaError,
    StepLimitReached,
    ToolCall,
    one_line,
)
from dogg.backends.runner import dumps_raw, run
from dogg.conventions.replies import CONVENTIONS
from dogg.gitops import GitError
from dogg.mcp_servers.github.server import labelled_thread
from dogg.models import Decision, DiscussionMessage, ReviewThread, TriageProposal

DECISION_PROMPT = "decision-discuss"
TRIAGE_PROMPT = "triage-discuss"
MAX_MESSAGE = 4000


class HistoryItem(BaseModel):
    role: Literal["user", "agent"]
    text: str  # labelled


class DecisionView(BaseModel):
    """The decision as the card shows it. Every text in it is labelled."""

    id: str
    status: str
    question: str
    criteria: list[str]
    options: list[dict[str, Any]]
    recommendation: str | None
    reason: str | None


class DecisionTurnInput(BaseModel):
    project: str
    decision: DecisionView
    may_revise: bool  # a draft only: a parsed decision's options live in its doc
    history: list[HistoryItem]
    message: str
    prompt_version: str


class ThreadTurnInput(BaseModel):
    project: str
    thread: ReviewThread
    proposal: dict[str, Any] | None  # its texts labelled
    may_revise: bool
    history: list[HistoryItem]
    message: str
    conventions: str
    prompt_version: str


class TurnOutcome(BaseModel):
    """What one turn left. `reply` is empty only with an `error`, which saves nothing."""

    reply: str = ""
    summary: str | None = None
    decision: Decision | None = None  # the revised draft
    proposal: TriageProposal | None = None  # the revised triage proposal
    step_limit: bool = False
    error: str | None = None
    raw: str | None = None
    flags: list[str] = Field(default_factory=list)

    @property
    def revised(self) -> bool:
        return self.decision is not None or self.proposal is not None


def proposal_hash(proposal: TriageProposal | None, triaged_at: str | None = None) -> str:
    """What a thread revision replaced: the proposal and the triage run that made it, so a
    re-triage after a new comment supersedes the revision even when it proposes the same."""
    text = "none" if proposal is None else proposal.model_dump_json()
    text += f"|{triaged_at or ''}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# --- The output ---


class _TurnBase(BaseModel):
    revised: Any = None

    @model_validator(mode="after")
    def _recommends_an_option(self) -> _TurnBase:
        rec = getattr(self.revised, "recommendation", None)
        if isinstance(rec, int) and rec > len(self.revised.options):
            raise ValueError("the revised recommendation is not one of the revised options")
        return self


def turn_model(revision: type[BaseModel] | None) -> type[BaseModel]:
    """`{reply, summary, revised}`. Without a revision type, `revised` can only be null."""
    revised: Any = (revision | None, None) if revision is not None else (None, None)
    model: type[BaseModel] = create_model(
        "DiscussionTurn",
        __base__=_TurnBase,
        reply=(str, Field(min_length=1, description="Your answer to the user's message")),
        summary=(
            str,
            Field(
                min_length=1,
                description="One paragraph on the discussion so far and where it landed",
            ),
        ),
        revised=revised,
    )
    return model


# --- Labelling (S17) ---


def _history(history: Sequence[DiscussionMessage]) -> tuple[list[HistoryItem], dict[str, str]]:
    items, texts = [], {}
    for index, message in enumerate(history):
        name = f"discussion:{message.role}:{index}"
        items.append(HistoryItem(role=message.role, text=label(name, message.text)))
        texts[name] = message.text
    return items, texts


def _scan(
    project: str,
    item: str,
    texts: dict[str, str],
    calls: Sequence[ToolCall],
    reviewers: Sequence[str] = (),
) -> list[str]:
    found = set(flag_inputs(project, item, texts, reviewers))
    found |= set(flag_tool_results(project, item, [c.result for c in calls], reviewers))
    return sorted(found)


def _criteria(decision: Decision) -> list[str]:
    """A draft's criteria, from its scores; a parsed decision has none."""
    return list(decision.options[0].scores) if decision.options else []


def _decision_view(decision: Decision) -> tuple[DecisionView, dict[str, str]]:
    texts: dict[str, str] = {"question": decision.question}
    options = []
    for option in decision.options:
        texts[f"option:{option.key}:label"] = option.label
        if option.ramifications:
            texts[f"option:{option.key}:ramifications"] = option.ramifications
        options.append(
            {
                "key": option.key,
                "label": label(f"decision:option:{option.key}:label", option.label),
                "ramifications": label(
                    f"decision:option:{option.key}:ramifications", option.ramifications or ""
                ),
                "scores": {
                    label(f"decision:criterion:{i}", c): v
                    for i, (c, v) in enumerate(option.scores.items())
                },
                "conflicts_with": option.conflicts_with,
            }
        )
    if decision.reason:
        texts["reason"] = decision.reason
    texts |= {f"criterion:{i}": c for i, c in enumerate(_criteria(decision))}
    view = DecisionView(
        id=decision.id,
        status=decision.status,
        question=label("decision:question", decision.question),
        criteria=[label(f"decision:criterion:{i}", c) for i, c in enumerate(_criteria(decision))],
        options=options,
        recommendation=decision.recommendation,
        reason=label("decision:reason", decision.reason) if decision.reason else None,
    )
    return view, {f"decision:{k}": v for k, v in texts.items()}


def may_revise_decision(decision: Decision) -> bool:
    return (
        decision.status == "proposed" and decision.origin == "drafted" and bool(_criteria(decision))
    )


# --- Turns ---


def _limit_reply(agent: str, limit: StepLimitReached) -> str:
    return (
        f"The {agent} agent reached its step limit of {limit.max_steps} tool calls before "
        "answering, so nothing changed. Ask again, more narrowly."
    )


@dataclass(frozen=True)
class TurnRequest:
    """One turn's agent call: its input, output shape and prompt, and the texts to scan."""

    request: BackendRequest
    texts: dict[str, str]
    draft: decision_agent.DraftRequest | None = None


def decision_turn(
    ctx: decision_agent.DecisionContext,
    decision: Decision,
    history: Sequence[DiscussionMessage],
    message: str,
) -> TurnRequest:
    """The agent call for a turn on `decision`, labelled (S17)."""
    view, texts = _decision_view(decision)
    past, past_texts = _history(history)
    texts |= past_texts | {"discussion:message": message}
    revisable = may_revise_decision(decision)
    request = decision_agent.DraftRequest(
        question=decision.question,
        criteria=_criteria(decision) or ["-"],
        doc=decision.source.path,
        gate=decision.gate,
    )
    prompt = Prompt.load(DECISION_PROMPT)
    data = DecisionTurnInput(
        project=ctx.project,
        decision=view,
        may_revise=revisable,
        history=past,
        message=label("discussion:message", message),
        prompt_version=prompt.version,
    )
    output = turn_model(decision_agent.body_model(request) if revisable else None)
    call = BackendRequest(
        decision_agent.ROLE,
        prompt,
        data,
        output,
        ctx.tools,
        ctx.max_steps,
        summary=one_line(f"Discuss {decision.id}"),
    )
    return TurnRequest(call, texts, request)


def _run(backends: Sequence[Backend], turn: TurnRequest, calls: list[ToolCall]) -> Any:
    r = turn.request
    return run(
        backends, r.role, r.prompt, r.input, r.output, r.tools, r.max_steps, calls, r.summary
    )


def discuss_decision(
    ctx: decision_agent.DecisionContext,
    decision: Decision,
    history: Sequence[DiscussionMessage],
    message: str,
    *,
    discussion_id: str,
) -> TurnOutcome:
    """One turn on a decision card. Never raises for an agent failure."""
    turn = decision_turn(ctx, decision, history, message)
    texts, request = turn.texts, turn.draft
    assert request is not None
    calls: list[ToolCall] = []
    try:
        answer: Any = _run(ctx.backends, turn, calls)
    except StepLimitReached as limit:
        flags = _scan(ctx.project, decision.id, texts, [*calls, *limit.calls])
        return TurnOutcome(reply=_limit_reply("decision", limit), step_limit=True, flags=flags)
    except SchemaError as error:
        flags = _scan(ctx.project, decision.id, texts, calls)
        return TurnOutcome(error=str(error), raw=dumps_raw(error.raw), flags=flags)
    except BackendError as error:
        return TurnOutcome(error=str(error), flags=_scan(ctx.project, decision.id, texts, calls))
    flags = _scan(ctx.project, decision.id, texts, calls)
    outcome = TurnOutcome(reply=answer.reply.strip(), summary=answer.summary.strip(), flags=flags)
    if answer.revised is None:
        return outcome
    try:
        target = decision_agent._target(ctx, decision.source.path)
        checked = decision_agent._checked(ctx, request, target, answer.revised)
    except (LookupError, ValueError, OSError) as error:
        return TurnOutcome(error=f"could not check the revised draft: {error}", flags=flags)
    outcome.decision = checked.model_copy(
        update={
            "id": decision.id,  # code keeps the draft's ID; the agent never picks one
            "gate": decision.gate,
            "decide_by_raw": decision.decide_by_raw,
            "discussion_id": discussion_id,
            "revised": True,
            "input_flags": sorted(set(decision.input_flags) | set(flags)),
        }
    )
    return outcome


def _proposal_view(proposal: TriageProposal) -> tuple[dict[str, Any], dict[str, str]]:
    data = proposal.model_dump(mode="json")
    texts = {"proposal:reason": proposal.reason}
    data["reason"] = label("proposal:reason", proposal.reason)
    if proposal.reply_draft:
        texts["proposal:reply_draft"] = proposal.reply_draft
        data["reply_draft"] = label("proposal:reply_draft", proposal.reply_draft)
    if proposal.issue_draft is not None:
        texts["proposal:issue"] = f"{proposal.issue_draft.title}\n{proposal.issue_draft.body}"
        data["issue_draft"] = {
            "title": label("proposal:issue:title", proposal.issue_draft.title),
            "body": label("proposal:issue:body", proposal.issue_draft.body),
        }
    return data, texts


def thread_turn(
    ctx: triage_agent.TriageContext,
    thread: ReviewThread,
    proposal: TriageProposal | None,
    history: Sequence[DiscussionMessage],
    message: str,
    *,
    revise: bool | None = None,
) -> TurnRequest:
    """The agent call for a turn on a triage row, labelled (S17). The agent may revise a row
    with a proposal; `revise=True` lets it write one for a row without (a deferral, S40)."""
    may_revise = proposal is not None if revise is None else revise
    texts = {f"comment:{i}": c.body for i, c in enumerate(thread.comments)}
    if thread.diff_hunk:
        texts["diff_hunk"] = thread.diff_hunk
    shown, proposal_texts = _proposal_view(proposal) if proposal else (None, {})
    past, past_texts = _history(history)
    texts |= proposal_texts | past_texts | {"discussion:message": message}
    prompt = Prompt.load(TRIAGE_PROMPT)
    data = ThreadTurnInput(
        project=ctx.project,
        thread=labelled_thread(thread),
        proposal=shown,
        may_revise=may_revise,
        history=past,
        message=label("discussion:message", message),
        conventions=CONVENTIONS,
        prompt_version=prompt.version,
    )
    output = turn_model(triage_agent.AgentProposal if may_revise else None)
    tools = triage_agent.TRIAGE_TOOLS
    return TurnRequest(
        BackendRequest(
            triage_agent.ROLE,
            prompt,
            data,
            output,
            tools,
            ctx.max_steps,
            summary=one_line(f"Discuss thread {thread.id}"),
        ),
        texts,
    )


def deferral_message(note: str) -> str:
    """What a triage turn is told when the user defers its thread to a new issue (S40): the
    user chose the outcome, and the agent writes the issue and the reply."""
    text = note.strip() or "(none)"
    return (
        "The user chose to defer this thread to a new issue. Revise your proposal to `defer`, "
        "with an `issue_draft` in the house format (§7.5) and a `reply_draft` that says where "
        "the work went, using #<issue> for the new issue's number. Keep `duplicate_of` empty. "
        f"The user's note for the issue: {text}"
    )


def discuss_thread(
    ctx: triage_agent.TriageContext,
    thread: ReviewThread,
    proposal: TriageProposal | None,
    history: Sequence[DiscussionMessage],
    message: str,
    *,
    discussion_id: str,
    revise: bool | None = None,
) -> TurnOutcome:
    """One turn on a triage row. A `needs_you` proposal can be revised into an ordinary one
    (§5.2). Never raises for an agent or repo failure."""
    reviewers = ctx.reviewers(thread)
    turn = thread_turn(ctx, thread, proposal, history, message, revise=revise)
    texts = turn.texts
    calls: list[ToolCall] = []

    def scan(more: Sequence[ToolCall] = ()) -> list[str]:
        return _scan(ctx.project, thread.id, texts, [*calls, *more], reviewers)

    try:
        answer: Any = _run(ctx.backends, turn, calls)
    except StepLimitReached as limit:
        reply = _limit_reply("triage", limit)
        return TurnOutcome(reply=reply, step_limit=True, flags=scan(limit.calls))
    except SchemaError as error:
        return TurnOutcome(error=str(error), raw=dumps_raw(error.raw), flags=scan())
    except BackendError as error:
        return TurnOutcome(error=str(error), flags=scan())
    flags = scan()
    outcome = TurnOutcome(reply=answer.reply.strip(), summary=answer.summary.strip(), flags=flags)
    if answer.revised is None or not (proposal is not None if revise is None else revise):
        return outcome
    try:
        checked = triage_agent._checked(ctx, thread, answer.revised)
    except (GitError, LookupError, ValueError, OSError) as error:
        return TurnOutcome(error=f"could not check the revised proposal: {error}", flags=flags)
    outcome.proposal = checked.model_copy(
        update={
            "discussion_id": discussion_id,
            "revised": True,
            "input_flags": sorted(set(proposal.input_flags if proposal else []) | set(flags)),
        }
    )
    return outcome
