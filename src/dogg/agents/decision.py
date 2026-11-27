"""The decision agent's draft pass: an open question in, a drafted decision or one clarifying
question out (spec §3.2, §5.2, S19).

The agent writes and scores the options and picks one. Code does the rest: it labels and scans
what the agent reads (S17), checks the output's shape against the request (S18's one retry
covers a failure), keeps only conflicts with decisions that exist and are answered, and gives
the draft its ID, the next free number in the target doc's family. The agent never picks an ID.

With `options` given (S34), the agent scores and recommends among them and may not add or drop
any; the `decisions-draft` suite runs that way, with no tools, so it cannot read the recorded
answers.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator, model_validator

from dogg import config as config_module
from dogg import tracing
from dogg.agents.untrusted import flag_inputs, flag_tool_results, label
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
from dogg.ledger import Ledger
from dogg.models import Clarification, Decision, DocAnchor, DocRef, Option
from dogg.store import ProjectRecord

ROLE = "decision"
DECISION_TOOLS = ("search_docs", "list_decisions")  # read tools only (§5.2, §6.5)
MIN_OPTIONS, MAX_OPTIONS = 2, 5
MAX_CRITERIA = 6
DEFAULT_FAMILY = "D"  # for a doc that holds no decisions yet
KEYS = "abcde"
_FAMILY = re.compile(r"([A-Z]+)([0-9]+)\Z")


class DraftRequest(BaseModel):
    """What the user asks for. `options` is set only by the `decisions-draft` suite (S34)."""

    question: str = Field(min_length=1)
    criteria: list[Annotated[str, Field(min_length=1)]] = Field(
        min_length=1, max_length=MAX_CRITERIA
    )
    doc: str
    gate: str | None = None
    options: list[str] | None = Field(default=None, min_length=MIN_OPTIONS, max_length=MAX_OPTIONS)
    clarification: Clarification | None = None  # an earlier question and the user's answer

    @field_validator("criteria")
    @classmethod
    def _distinct_criteria(cls, value: list[str]) -> list[str]:
        # Scores are keyed by criterion, so two alike would keep only one score.
        seen = [" ".join(c.split()).casefold() for c in value]
        if len(set(seen)) != len(seen):
            raise ValueError("each criterion must be different")
        return value


class DraftInput(BaseModel):
    """What the agent is given. Every text the user typed is labelled (S17)."""

    project: str
    doc: str
    question: str
    criteria: list[str]
    options_to_consider: list[str] | None
    clarification: Clarification | None
    may_ask: bool  # False once the user has answered a clarifying question, and in the suite
    prompt_version: str


class AgentDraftBase(BaseModel):
    """The shape the agent fills; `output_model` narrows it to one request's criteria and
    options, so the CLI enforces the counts and a miss gets S18's retry."""

    model_config = ConfigDict(title="AgentDraft")

    kind: Literal["draft", "clarify"]
    clarifying_question: str | None = None
    draft: Any = None

    @model_validator(mode="after")
    def _one_kind(self) -> AgentDraftBase:
        if self.kind == "clarify" and (not self.clarifying_question or self.draft is not None):
            raise ValueError("a clarify answer has a clarifying_question and no draft")
        if self.kind == "draft" and (self.draft is None or self.clarifying_question):
            raise ValueError("a draft answer has a draft and no clarifying_question")
        if self.kind == "draft" and self.draft.recommendation > len(self.draft.options):
            raise ValueError("the recommendation is not one of the options")
        return self


def output_model(request: DraftRequest) -> type[AgentDraftBase]:
    """The agent's output schema for this request: one score per criterion, in order, each
    1 to 5; 2 to 5 options, or exactly the given ones; `clarify` only while the agent may ask;
    and, after a clarification, the question restated so it stands on its own."""
    body: Any = body_model(request)
    kinds: Any = Literal["draft", "clarify"] if may_ask(request) else Literal["draft"]
    model: type[AgentDraftBase] = create_model(
        "AgentDraft",
        __base__=AgentDraftBase,
        kind=(kinds, ...),
        draft=(body | None, None),
    )
    return model


def body_model(request: DraftRequest) -> type[BaseModel]:
    """A draft's own shape for `request`, also what a discussion turn revises (§5.2)."""
    criteria = len(request.criteria)
    low, high = (len(request.options),) * 2 if request.options else (MIN_OPTIONS, MAX_OPTIONS)
    option = create_model(
        "DraftOption",
        label=(str, Field(min_length=1)),
        ramifications=(str, Field(min_length=1)),
        scores=(
            list[Annotated[int, Field(ge=1, le=5)]],
            Field(
                min_length=criteria,
                max_length=criteria,
                description="One score per criterion, in the order the criteria are given",
            ),
        ),
        conflicts_with=(
            list[str],
            Field(description="IDs of answered decisions this option goes against"),
        ),
    )
    restated: dict[str, Any] = {}
    if request.clarification is not None:  # the answer narrowed the question; say it whole
        restated["question"] = (
            str,
            Field(
                min_length=1,
                description="The question restated with the clarification's answer folded in",
            ),
        )
    body: type[BaseModel] = create_model(
        "DraftBody",
        **restated,
        options=(list[option], Field(min_length=low, max_length=high)),
        recommendation=(
            int,
            Field(ge=1, le=high, description="The recommended option's number, from 1"),
        ),
        reason=(str, Field(min_length=1)),
    )
    return body


def may_ask(request: DraftRequest) -> bool:
    """S19: one clarifying question. Not after the user answered one, and not in the suite."""
    return request.clarification is None and request.options is None


class DraftOutcome(BaseModel):
    """A drafted decision, a clarifying question, or the error to show, with the raw output
    for a schema error. `flags` are kept even when there is no draft (S17)."""

    decision: Decision | None = None
    clarification: Clarification | None = None
    error: str | None = None
    raw: str | None = None
    flags: list[str] = Field(default_factory=list)


@dataclass
class DecisionContext:
    project: str
    backends: Sequence[Backend]
    ledger: Ledger
    tools: tuple[str, ...] = DECISION_TOOLS  # () in the suite (S34)
    max_steps: int = 8
    prompt: Prompt = field(default_factory=lambda: Prompt.load(ROLE))


def decision_servers(state: Path) -> list[McpServerSpec]:
    """ledger-mcp with the role's read tools only (§6.5)."""
    command = [sys.executable, "-m", "dogg.cli", "mcp", "ledger", "--tools"]
    command += [",".join(DECISION_TOOLS), "--state", str(state.expanduser().resolve())]
    return [McpServerSpec("ledger", command, DECISION_TOOLS)]


DecisionFactory = Callable[[ProjectRecord, Ledger], DecisionContext]


def decision_factory(cfg: config_module.Config, state: Path) -> DecisionFactory:
    """Builds a project's decision context from `[roles] decision` (§9, §11)."""
    from dogg.backends.build import build_backend

    def build(record: ProjectRecord, ledger: Ledger) -> DecisionContext:
        servers = decision_servers(state)
        return DecisionContext(
            project=record.project.id,
            backends=[build_backend(n, cfg, servers) for n in cfg.roles.get(ROLE, [])],
            ledger=ledger,
        )

    return build


# --- The input ---


def _texts(request: DraftRequest) -> dict[str, str]:
    """Every text the user typed, by name, for labelling and the scan."""
    texts = {"question": request.question}
    texts |= {f"criterion:{i}": c for i, c in enumerate(request.criteria)}
    texts |= {f"option:{i}": o for i, o in enumerate(request.options or [])}
    if request.clarification is not None:
        texts["clarification:question"] = request.clarification.question
        if request.clarification.answer:
            texts["clarification:answer"] = request.clarification.answer
    return texts


def draft_input(ctx: DecisionContext, request: DraftRequest) -> DraftInput:
    """The agent's input for `request`, labelled (S17)."""

    def wrap(name: str, text: str) -> str:
        return label(f"draft-request:{name}", text)

    clarification = request.clarification
    if clarification is not None:
        clarification = Clarification(
            subject=wrap("question", clarification.subject),
            question=wrap("clarification:question", clarification.question),
            answer=wrap("clarification:answer", clarification.answer)
            if clarification.answer
            else None,
        )
    return DraftInput(
        project=ctx.project,
        doc=request.doc,
        question=wrap("question", request.question),
        criteria=[wrap(f"criterion:{i}", c) for i, c in enumerate(request.criteria)],
        options_to_consider=[wrap(f"option:{i}", o) for i, o in enumerate(request.options)]
        if request.options
        else None,
        clarification=clarification,
        may_ask=may_ask(request),
        prompt_version=ctx.prompt.version,
    )


# --- IDs (§5.2) ---


def doc_family(decisions: Iterable[Decision], doc: str) -> str:
    """The ID family the doc's own decisions use most, the first seen on a tie."""
    found = Counter(m[1] for d in decisions if d.source.path == doc and (m := _FAMILY.match(d.id)))
    return found.most_common(1)[0][0] if found else DEFAULT_FAMILY


def next_free_id(decisions: Iterable[Decision], family: str) -> str:
    """One past the highest number in `family` across the project, parsed and proposed."""
    numbers = [int(m[2]) for d in decisions if (m := _FAMILY.match(d.id)) and m[1] == family]
    return f"{family}{max(numbers, default=0) + 1}"


# --- Running the agent ---


def _target(ctx: DecisionContext, doc: str) -> DocRef:
    for ref in ctx.ledger.list_docs(ctx.project):
        if ref.path == doc:
            return ref
    raise LookupError(f"{ctx.project} has no doc {doc}")


def draft_decision(ctx: DecisionContext, request: DraftRequest) -> DraftOutcome:
    """Draft one decision, or ask one question first. Never raises for an agent or repo
    failure: the outcome carries the error, and the flags whatever the scan found."""
    texts = _texts(request)
    flags = set(flag_inputs(ctx.project, "draft", texts))
    try:
        target = _target(ctx, request.doc)
        data = draft_input(ctx, request)
    except (LookupError, ValueError, OSError) as error:
        return DraftOutcome(error=f"could not start the draft: {error}", flags=sorted(flags))
    calls: list[ToolCall] = []

    def read_flags(more: Sequence[ToolCall] = ()) -> list[str]:
        results = [c.result for c in [*calls, *more]]
        return sorted(flags | set(flag_tool_results(ctx.project, "draft", results)))

    try:
        answer = run(
            ctx.backends,
            ROLE,
            ctx.prompt,
            data,
            output_model(request),
            ctx.tools,
            ctx.max_steps,
            calls,
            summary=one_line(f"Draft a decision: {request.question}"),
        )
    except StepLimitReached as limit:
        found = read_flags(limit.calls)
        return DraftOutcome(
            error=f"The decision agent reached its step limit of {limit.max_steps} tool calls "
            "before drafting. Try a narrower question.",
            flags=found,
        )
    except SchemaError as error:
        return DraftOutcome(error=str(error), raw=dumps_raw(error.raw), flags=read_flags())
    except BackendError as error:
        return DraftOutcome(error=str(error), flags=read_flags())
    found = read_flags()
    if answer.kind == "clarify":
        assert answer.clarifying_question is not None  # the model's own check
        question = Clarification(subject=request.question, question=answer.clarifying_question)
        return DraftOutcome(clarification=question, flags=found)
    try:
        decision = _checked(ctx, request, target, answer.draft)
    except (LookupError, ValueError, OSError) as error:
        return DraftOutcome(error=f"could not check the draft: {error}", flags=found)
    return DraftOutcome(decision=decision, flags=found)


def _checked(ctx: DecisionContext, request: DraftRequest, target: DocRef, body: Any) -> Decision:
    """The draft as a proposed decision: keys and an ID from code, the user's own labels in the
    suite, and only conflicts with decisions that exist and are answered."""
    known = ctx.ledger.list_decisions(ctx.project)
    answered = {d.id for d in known if d.status == "decided"}
    options, dropped = [], {}
    for index, drafted in enumerate(body.options):
        key = KEYS[index]
        keep = [c for c in dict.fromkeys(i.strip() for i in drafted.conflicts_with) if c]
        unknown = [c for c in keep if c not in answered]
        if unknown:
            dropped[key] = unknown
        options.append(
            Option(
                key=key,
                label=request.options[index] if request.options else drafted.label.strip(),
                ramifications=drafted.ramifications.strip(),
                scores={c: float(s) for c, s in zip(request.criteria, drafted.scores, strict=True)},
                conflicts_with=[c for c in keep if c in answered],
            )
        )
    if dropped:
        with tracing.span(
            "guardrail", "draft-conflicts", project=ctx.project, input={"dropped": dropped}
        ) as s:
            s.output = {"reason": "not an answered decision in this project"}
    family = doc_family(known, target.path)
    return Decision(
        id=next_free_id(known, family),
        question=(getattr(body, "question", None) or request.question).strip(),
        options=options,
        recommendation=KEYS[body.recommendation - 1],
        reason=body.reason.strip(),
        gate=request.gate,
        status="proposed",
        origin="drafted",
        source=DocAnchor(path=target.path, branch=target.branch),
    )
