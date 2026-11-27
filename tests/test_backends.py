from __future__ import annotations

import json
import traceback
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic_core import PydanticCustomError

from dogg import tracing
from dogg.backends import (
    AllBackendsLimited,
    Backend,
    BackendRequest,
    BackendResponse,
    Prompt,
    RateLimited,
    RecordingBackend,
    ReplayBackend,
    ReplayMiss,
    SchemaError,
    StepLimitReached,
    ToolCall,
    ToolError,
    maybe_record,
    run,
)
from dogg.backends.base import Answered
from dogg.backends.errors import matches_rate_limit
from dogg.backends.replay import canonical_json, input_hash
from dogg.backends.runner import describe_validation_error
from dogg.config import CLAUDE_RATE_LIMIT_PATTERNS, CODEX_RATE_LIMIT_PATTERNS
from dogg.models import Decision

SECRET = "Zx8Qp2Lm9Rt4Vw7Ks1Nb6Hc3"


class In(BaseModel):
    question: str
    n: int = 1


class Out(BaseModel):
    answer: str


PROMPT = Prompt("triage", "You triage review threads.")


@dataclass
class Fake(Backend):
    name: str
    responses: list[object] = field(default_factory=list)
    family: str | None = "fake"
    seen: list[BackendRequest] = field(default_factory=list)

    def call(self, request: BackendRequest) -> BackendResponse:
        self.seen.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return BackendResponse(output=item)


def _request(question: str = "q") -> BackendRequest:
    return BackendRequest("triage", PROMPT, In(question=question), Out)


def test_hash_is_canonical_json_of_role_prompt_and_input() -> None:
    expected_payload = canonical_json(
        {"role": "triage", "prompt_version": PROMPT.version, "input": {"question": "q", "n": 1}}
    )
    assert expected_payload == (
        '{"input":{"n":1,"question":"q"},"prompt_version":"' + PROMPT.version + '","role":"triage"}'
    )
    import hashlib

    assert input_hash(_request()) == hashlib.sha256(expected_payload.encode()).hexdigest()


def test_prompt_change_changes_hash() -> None:
    other = BackendRequest("triage", Prompt("triage", "Changed."), In(question="q"), Out)
    assert input_hash(other) != input_hash(_request())


def test_replay_hit(tmp_path: Path) -> None:
    request = _request()
    path = tmp_path / "triage" / f"{input_hash(request)}.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"output": {"answer": "recorded"}}))
    result = run([ReplayBackend(tmp_path)], "triage", PROMPT, In(question="q"), Out)
    assert result == Out(answer="recorded")


def test_replay_miss_message(tmp_path: Path) -> None:
    digest = input_hash(_request())
    with pytest.raises(ReplayMiss) as info:
        ReplayBackend(tmp_path).call(_request())
    message = str(info.value)
    assert "'triage'" in message
    assert digest in message
    assert str(tmp_path / "triage" / f"{digest}.json") in message


def test_recording_writes_a_fixture_replay_reads(tmp_path: Path) -> None:
    inner = Fake("claude", [{"answer": "live"}])
    recorder = RecordingBackend(inner, tmp_path)
    assert run([recorder], "triage", PROMPT, In(question="q"), Out) == Out(answer="live")
    replayed = run([ReplayBackend(tmp_path)], "triage", PROMPT, In(question="q"), Out)
    assert replayed == Out(answer="live")


def test_maybe_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inner = Fake("claude")
    assert maybe_record(inner, tmp_path) is inner
    monkeypatch.setenv("DOGG_REPLAY_RECORD", "1")
    assert isinstance(maybe_record(inner, tmp_path), RecordingBackend)
    replay = ReplayBackend(tmp_path)
    assert maybe_record(replay, tmp_path) is replay


def test_fallback_on_rate_limit(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    first = Fake("claude", [RateLimited("429")])
    second = Fake("codex", [{"answer": "from second"}])
    result = run([first, second], "triage", PROMPT, In(question="q"), Out, max_steps=12)
    assert result == Out(answer="from second")
    records = [json.loads(line) for p in tmp_path.glob("*.jsonl") for line in p.open()]
    switches = [r for r in records if r["kind"] == "switch"]
    assert len(switches) == 1
    assert switches[0]["input"] == {"from": "claude", "reason": "429"}
    assert switches[0]["output"] == {"to": "codex"}


def test_run_reports_the_backend_and_model_that_answered() -> None:
    @dataclass
    class Modelled(Backend):
        name: str
        model: str | None
        by: str | None = None
        family: str | None = "fake"

        def call(self, request: BackendRequest) -> BackendResponse:
            return BackendResponse(output={"answer": "ok"}, model=self.model, by=self.by)

    answered: list[Answered] = []
    run([Fake("claude", [RateLimited("429")]), Modelled("codex", "gpt-6.1-sol")], "triage",
        PROMPT, In(question="q"), Out, answered=answered)  # fmt: skip
    assert answered == [Answered("codex", "gpt-6.1-sol")]
    # A recording says which backend made it: that one answered, not the replay.
    answered.clear()
    run([Modelled("recorded-reviewer", "gpt-6.1-sol", by="codex")], "triage", PROMPT,
        In(question="q"), Out, answered=answered)  # fmt: skip
    assert answered == [Answered("codex", "gpt-6.1-sol")]
    assert Answered("codex", "gpt-6.1-sol").label() == "Codex, gpt-6.1-sol"
    assert Answered("claude", None).label() == "Claude"


def test_all_limited() -> None:
    backends = [Fake("a", [RateLimited("x")]), Fake("b", [RateLimited("y")])]
    with pytest.raises(AllBackendsLimited, match="a: x; b: y"):
        run(backends, "triage", PROMPT, In(question="q"), Out)


def test_no_fallback_on_schema_error() -> None:
    first = Fake("claude", [{"wrong": 1}, {"still": "wrong"}])
    second = Fake("codex", [{"answer": "unused"}])
    with pytest.raises(SchemaError) as info:
        run([first, second], "triage", PROMPT, In(question="q"), Out)
    assert info.value.raw == {"still": "wrong"}
    assert second.seen == []


def test_schema_failures_traced(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    backend = Fake("claude", [{"wrong": 1}, {"still": "wrong"}])
    with pytest.raises(SchemaError):
        run([backend], "triage", PROMPT, In(question="q"), Out)
    records = [json.loads(line) for p in tmp_path.glob("*.jsonl") for line in p.open()]
    llm = [r for r in records if r["kind"] == "llm"]
    assert [r["output"] for r in llm] == [{"wrong": 1}, {"still": "wrong"}]
    assert all("does not match the schema" in r["error"] for r in llm)
    assert all("answer" in r["error"] for r in llm)


class Secretive(BaseModel):
    password: int


def test_rejected_values_stay_out_of_errors(tmp_path: Path) -> None:
    secret = "Zx8Qp2Lm9Rt4Vw7Ks1Nb6Hc3"
    tracing.configure(tracing.JsonlWriter(tmp_path))
    backend = Fake("claude", [{"password": secret}, {"password": secret}])
    with pytest.raises(SchemaError) as info:
        run([backend], "triage", PROMPT, In(question="q"), Secretive)
    assert secret not in str(info.value)
    printed = "".join(traceback.format_exception(info.value))
    assert secret not in printed  # nor in the chained cause a traceback would print
    assert info.value.raw == {"password": secret}  # still shown to the user on the item
    feedback = backend.seen[1].retry_feedback
    assert feedback is not None and secret not in feedback and "password" in feedback
    text = next(tmp_path.glob("*.jsonl")).read_text()
    assert secret not in text
    assert "int_parsing" in text


class _TagA(BaseModel):
    kind: Literal["a"]


class _TagB(BaseModel):
    kind: Literal["b"]


class Tagged(BaseModel):
    x: Annotated[_TagA | _TagB, Field(discriminator="kind")]


class CustomRejects(BaseModel):
    answer: str

    @field_validator("answer")
    @classmethod
    def _private(cls, value: str) -> str:
        raise PydanticCustomError("private_answer", "rejected {value}", {"value": value})


class StrictOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str
    scores: dict[str, int] = {}


@pytest.mark.parametrize(
    ("model", "raw", "where", "kind"),
    [
        (StrictOut, {"answer": "a", SECRET: 1}, "<key>", "extra_forbidden"),
        (StrictOut, {"answer": "a", "scores": {SECRET: "x"}}, "scores.<key>", "int_parsing"),
        (Decision, {"id": SECRET}, "id", "value_error"),
        (Tagged, {"x": {"kind": SECRET}}, "x", "union_tag_invalid"),
        (CustomRejects, {"answer": SECRET}, "answer", "custom"),
    ],
)
def test_description_never_quotes_the_output(
    model: type[BaseModel], raw: dict[str, object], where: str, kind: str
) -> None:
    try:
        model.model_validate(raw)
    except ValidationError as error:
        text = describe_validation_error(error, model)
    else:  # pragma: no cover
        raise AssertionError("expected a validation error")
    assert SECRET not in text
    assert f"  {where}: " in text and f"[type={kind}]" in text


def test_description_keeps_builtin_messages() -> None:
    try:
        StrictOut.model_validate({"answer": 3})
    except ValidationError as error:
        text = describe_validation_error(error, StrictOut)
    assert "answer: Input should be a valid string [type=string_type]" in text


def test_successful_retry_traces_only_the_failure(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    run([Fake("claude", [{"wrong": 1}, {"answer": "ok"}])], "triage", PROMPT, In(question="q"), Out)
    records = [json.loads(line) for p in tmp_path.glob("*.jsonl") for line in p.open()]
    errors = [r["error"] for r in records if r["kind"] == "llm"]
    assert errors[0] is not None and errors[1] is None


def test_no_fallback_on_tool_error() -> None:
    second = Fake("codex", [{"answer": "unused"}])
    with pytest.raises(ToolError):
        run([Fake("claude", [ToolError("boom")]), second], "triage", PROMPT, In(question="q"), Out)
    assert second.seen == []


def test_no_fallback_on_step_limit() -> None:
    calls = [ToolCall("list_issues", {"repo": "r"}, [])]
    second = Fake("codex", [{"answer": "unused"}])
    with pytest.raises(StepLimitReached) as info:
        run(
            [Fake("claude", [StepLimitReached("triage", 12, calls)]), second],
            "triage",
            PROMPT,
            In(question="q"),
            Out,
            max_steps=12,
        )
    assert info.value.calls == calls
    assert "step limit of 12" in str(info.value)
    assert second.seen == []


def test_single_retry_with_the_error_appended() -> None:
    backend = Fake("claude", [{"wrong": 1}, {"answer": "fixed"}])
    assert run([backend], "triage", PROMPT, In(question="q"), Out) == Out(answer="fixed")
    assert len(backend.seen) == 2
    assert backend.seen[0].retry_feedback is None
    feedback = backend.seen[1].retry_feedback
    assert feedback is not None and "answer" in feedback and "Field required" in feedback


def test_raw_text_output_validated() -> None:
    backend = Fake("claude", ['{"answer": "text"}'])
    assert run([backend], "triage", PROMPT, In(question="q"), Out) == Out(answer="text")


def test_full_step_budget_on_retry_and_fallback() -> None:
    first = Fake("claude", [{"wrong": 1}, RateLimited("quota")])
    second = Fake("codex", [{"wrong": 2}, {"answer": "ok"}])
    run(
        [first, second],
        "triage",
        PROMPT,
        In(question="q"),
        Out,
        tools=["list_issues"],
        max_steps=12,
    )
    budgets = [r.max_steps for r in first.seen + second.seen]
    assert budgets == [12, 12, 12, 12]
    assert all(list(r.tools) == ["list_issues"] for r in first.seen + second.seen)
    # The fallback starts over: its first attempt carries no feedback from the other backend.
    assert second.seen[0].retry_feedback is None


@pytest.mark.parametrize(
    ("patterns", "output", "limited"),
    [
        (CLAUDE_RATE_LIMIT_PATTERNS, "Claude AI usage limit reached|1763769600", True),
        (CLAUDE_RATE_LIMIT_PATTERNS, "API Error: 529 Overloaded", True),
        (CODEX_RATE_LIMIT_PATTERNS, "You've hit your usage limit. Try again later.", True),
        (CODEX_RATE_LIMIT_PATTERNS, "stream error: 429 Too Many Requests", True),
        # Known: any mention matches, so stage 2 must test error output only, never the answer.
        (CLAUDE_RATE_LIMIT_PATTERNS, "Rate limiting is mentioned in the spec", True),
        (CLAUDE_RATE_LIMIT_PATTERNS, "Error: tool call failed", False),
        (CODEX_RATE_LIMIT_PATTERNS, "patch applied to 4291 lines", False),
    ],
)
def test_rate_limit_patterns(patterns: list[str], output: str, limited: bool) -> None:
    assert matches_rate_limit(output, patterns) is limited


# --- Pacing replayed calls (activity pane) ---


@dataclass
class Replayed(Backend):
    """Answers like a replay: a recorded response with its tool calls."""

    name: str = "replay"
    family: str | None = None
    calls: list[ToolCall] = field(default_factory=list)
    replayed: bool = True

    def call(self, request: BackendRequest) -> BackendResponse:
        return BackendResponse(
            output={"answer": "a"}, calls=list(self.calls), replayed=self.replayed
        )


TWO_CALLS = [
    ToolCall("search_docs", {"query": "auth"}, ["hit"]),
    ToolCall("list_review_threads", {}, []),
]


@pytest.fixture
def sleeps() -> Iterator[list[float]]:
    from dogg.backends.pacing import Pacing, configure_pacing

    waited: list[float] = []
    configure_pacing(Pacing(1.0, 2.0, 0.4, 8.0, sleep=waited.append))
    yield waited
    configure_pacing(Pacing(0.0, 2.0, 0.4, 8.0))


def test_replayed_call_is_paced(tmp_path: Path, sleeps: list[float]) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    seq = tracing.FEED.latest()
    run([Replayed(calls=TWO_CALLS)], "triage", PROMPT, In(question="q"), Out)
    assert sleeps == pytest.approx([0.4, 0.4, 1.2])
    ended = [e.record for e in tracing.FEED.since(seq)[0] if e.phase == "ended"]
    tools = [r for r in ended if r["kind"] == "tool"]
    (llm,) = [r for r in ended if r["kind"] == "llm"]
    assert [t["name"] for t in tools] == ["search_docs", "list_review_threads"]
    assert all(t["replay"] and t["parent_id"] == llm["span_id"] for t in tools)
    assert [t["attrs"]["server"] for t in tools] == ["ledger", "github"]
    assert llm["replay"] is True


def test_live_call_is_not_paced(sleeps: list[float]) -> None:
    run([Replayed(calls=TWO_CALLS, replayed=False)], "triage", PROMPT, In(question="q"), Out)
    assert sleeps == []


def test_pace_zero_is_off_but_tools_still_show(tmp_path: Path) -> None:
    from dogg.backends.pacing import Pacing, configure_pacing

    waited: list[float] = []
    configure_pacing(Pacing(0.0, 2.0, 0.4, 8.0, sleep=waited.append))
    tracing.configure(tracing.JsonlWriter(tmp_path))
    seq = tracing.FEED.latest()
    run([Replayed(calls=TWO_CALLS)], "triage", PROMPT, In(question="q"), Out)
    assert waited == []
    kinds = [e.record["kind"] for e in tracing.FEED.since(seq)[0] if e.phase == "ended"]
    assert kinds.count("tool") == 2


def test_max_wait_caps_each_sleep() -> None:
    from dogg.backends.pacing import Pacing, configure_pacing

    waited: list[float] = []
    configure_pacing(Pacing(10.0, 2.0, 0.4, 8.0, sleep=waited.append))
    try:
        run([Replayed(calls=TWO_CALLS)], "triage", PROMPT, In(question="q"), Out)
    finally:
        configure_pacing(Pacing(0.0, 2.0, 0.4, 8.0))
    assert waited and max(waited) <= 8.0


def test_summary_reaches_the_llm_span(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    seq = tracing.FEED.latest()
    run(
        [Fake("claude", [{"answer": "a"}])],
        "reviewer",
        PROMPT,
        In(question="q"),
        Out,
        summary="Review stage-0 Task 1",
    )
    (llm,) = [e.record for e in tracing.FEED.since(seq)[0] if e.phase == "ended"]
    assert llm["summary"] == "Review stage-0 Task 1"
    assert llm["attrs"] == {"role": "reviewer", "backend": "claude"}


def test_replay_label_shows_while_the_call_runs(tmp_path: Path) -> None:
    """The open span is marked replay before its paced wait, not only once it ends."""
    from dogg.backends.pacing import Pacing, configure_pacing

    seen: list[bool] = []

    def look(_seconds: float) -> None:
        (llm,) = [r for r in tracing.FEED.open_spans() if r["kind"] == "llm"]
        seen.append(llm["replay"])

    configure_pacing(Pacing(1.0, 2.0, 0.4, 8.0, sleep=look))
    try:
        tracing.configure(tracing.JsonlWriter(tmp_path))
        run([Replayed(calls=TWO_CALLS)], "triage", PROMPT, In(question="q"), Out)
    finally:
        configure_pacing(Pacing())
    assert seen and all(seen)


def test_a_replayed_step_limit_shows_its_calls(tmp_path: Path) -> None:
    from dogg.backends.pacing import Pacing, configure_pacing

    @dataclass
    class LimitReplay(Backend):
        name: str = "replay"
        family: str | None = None

        def call(self, request: BackendRequest) -> BackendResponse:
            raise StepLimitReached("triage", 2, list(TWO_CALLS), replayed=True)

    waited: list[float] = []
    configure_pacing(Pacing(1.0, 2.0, 0.4, 8.0, sleep=waited.append))
    tracing.configure(tracing.JsonlWriter(tmp_path))
    seq = tracing.FEED.latest()
    try:
        with pytest.raises(StepLimitReached):
            run([LimitReplay()], "triage", PROMPT, In(question="q"), Out)
    finally:
        configure_pacing(Pacing())
    ended = [e.record for e in tracing.FEED.since(seq)[0] if e.phase == "ended"]
    assert [r["name"] for r in ended if r["kind"] == "tool"] == [
        "search_docs",
        "list_review_threads",
    ]
    (llm,) = [r for r in ended if r["kind"] == "llm"]
    assert llm["replay"] is True
    assert waited[:2] == pytest.approx([0.4, 0.4])


def test_an_interrupted_replay_closes_its_tool_span(tmp_path: Path) -> None:
    from dogg.backends.pacing import Pacing, configure_pacing

    def stop(_seconds: float) -> None:
        raise KeyboardInterrupt

    configure_pacing(Pacing(1.0, 2.0, 0.4, 8.0, sleep=stop))
    tracing.configure(tracing.JsonlWriter(tmp_path))
    try:
        with pytest.raises(KeyboardInterrupt):
            run([Replayed(calls=TWO_CALLS)], "triage", PROMPT, In(question="q"), Out)
    finally:
        configure_pacing(Pacing())
    assert not [r for r in tracing.FEED.open_spans() if r["kind"] == "tool"]


def test_an_issue_reviewed_on_a_branch_has_a_valid_first_line() -> None:
    """Local stage reviews have no PR number: the first line may name the branch."""
    from dogg.conventions.replies import check_issue_body

    body = (
        "Raised by review on the stage-0 branch and deferred there because it needs a "
        "dependency.\n\n**What was deferred**\nAdd react-dom.\n\n**Why**\nA fix run may not add "
        "dependencies.\n\nReview thread: dogg://trailboard/stage-0/threads/t1"
    )
    assert check_issue_body(body) == []


def test_the_retry_names_what_breaks_the_issue_format() -> None:
    """A house-format problem is a fixed sentence, so the retry may quote it (S18)."""
    from dogg.models import IssueDraft

    class Holder(BaseModel):
        issue_draft: IssueDraft

    with pytest.raises(ValidationError) as caught:
        Holder.model_validate(
            {"issue_draft": {"title": "Add it", "body": f"Nothing useful {SECRET}"}}
        )
    text = describe_validation_error(caught.value, Holder)
    assert "missing the **What was deferred** section" in text
    assert SECRET not in text
