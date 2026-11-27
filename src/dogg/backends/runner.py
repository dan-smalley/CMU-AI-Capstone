"""Running a role: the one schema retry (S18) and the fallback chain (spec §5.1, §9.2)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import get_args

from pydantic import BaseModel, ValidationError
from pydantic_core.core_schema import ErrorType

from dogg.backends.base import (
    Answered,
    Backend,
    BackendError,
    BackendRequest,
    Prompt,
    RateLimited,
    SchemaError,
    StepLimitReached,
    ToolCall,
)
from dogg.backends.pacing import current_pacing
from dogg.models.review import HOUSE_FORMAT
from dogg.tracing import refresh_span, span
from dogg.tracing.tools import ToolSpans


class AllBackendsLimited(BackendError):
    """Every backend in the chain was rate- or quota-limited."""

    def __init__(self, role: str, errors: list[tuple[str, RateLimited]]) -> None:
        detail = "; ".join(f"{name}: {error}" for name, error in errors)
        super().__init__(f"Every backend for {role} is rate-limited: {detail}")
        self.errors = errors


def _validate[T: BaseModel](output: type[T], raw: object) -> T:
    if isinstance(raw, str):
        return output.model_validate_json(raw)
    return output.model_validate(raw)


# Error types whose messages may quote the rejected value: free text from custom validators,
# and the few built-in messages that echo the input (a discriminated union's tag, for one).
# Other built-in messages describe only what was expected.
# Pydantic's own error types; a message is shown only for these, minus the free-text ones.
_BUILTIN_TYPES = frozenset(get_args(ErrorType))
_FREE_TEXT_TYPES = frozenset(
    {"value_error", "assertion_error", "union_tag_invalid", "uuid_parsing", "get_attribute_error"}
)


def _field_names(model: type[BaseModel]) -> frozenset[str]:
    """Every property name declared anywhere in the model's JSON schema."""
    names: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                names.update(str(key) for key in properties)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(model.model_json_schema())
    return frozenset(names)


def describe_validation_error(error: ValidationError, model: type[BaseModel]) -> str:
    """The validation error built only from parts that cannot hold the rejected values.

    It is an allowlist, because these lines reach traces, retry prompts and SchemaError:
    - a location part is kept when it is a list index or a field name declared in `model`;
      anything else (a dict key, an extra field's name) becomes `<key>`;
    - a message is kept only for built-in error types that never echo the input. A custom
      validator's message is free text, and a few built-in messages quote the value, so for
      those only the type is given.
    The raw output is kept apart, on the span's redacted output and on SchemaError.raw.
    """
    known = _field_names(model)
    lines = [f"{error.error_count()} validation error(s) for {model.__name__}"]
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        parts = [
            str(part) if isinstance(part, int) or part in known else "<key>" for part in item["loc"]
        ]
        where = ".".join(parts) or "(root)"
        kind = item["type"]
        if kind == HOUSE_FORMAT:
            message = item["msg"]  # fixed sentences naming the §7.5 rule broken, no values
        elif kind not in _BUILTIN_TYPES:
            # A PydanticCustomError names its own type and formats its own message, either of
            # which may carry the value; neither is copied.
            kind, message = "custom", "failed a custom check"
        elif kind in _FREE_TEXT_TYPES:
            message = "failed a custom check"
        else:
            message = item["msg"]
        lines.append(f"  {where}: {message} [type={kind}]")
    return "\n".join(lines)


class _InvalidOutput(Exception):
    """An attempt's output failed validation. Raised inside the attempt's span so the span
    records the error, then unwrapped by `run_on`."""

    def __init__(self, error: ValidationError, raw: object, model: type[BaseModel]) -> None:
        self.description = describe_validation_error(error, model)
        super().__init__(f"output does not match the schema:\n{self.description}")
        self.error = error
        self.raw = raw


def _attempt[T: BaseModel](
    backend: Backend,
    request: BackendRequest,
    output: type[T],
    calls: list[ToolCall] | None = None,
    answered: list[Answered] | None = None,
) -> T:
    """One call, validated inside its span, so a schema failure is on the span's record. The
    call's tool calls are added to `calls`, and who answered to `answered` once it is valid."""
    with span(
        "llm",
        f"{request.role}:{backend.name}",
        input=request.input,
        summary=request.summary or request.role,
        attrs={"role": request.role, "backend": backend.name},
    ) as s:
        try:
            response = backend.call(request)
        except StepLimitReached as limit:
            if limit.replayed:  # a recorded limit: show what it read, as a replay does
                s.replay = True
                refresh_span(s)
                _replay_calls(limit.calls)
            raise  # it carries its own calls, and the caller reads them from it
        except BackendError as error:
            if calls is not None:
                calls.extend(error.calls)  # what the agent read before it failed
            raise
        if calls is not None:
            calls.extend(response.calls)
        if response.replayed:
            s.replay = True
            refresh_span(s)  # labelled "replay" while it is paced, not only once it ends
            _replay_calls(response.calls)
        s.output = response.output
        s.model = response.model
        s.tokens_in = response.tokens_in
        s.tokens_out = response.tokens_out
        s.cost_usd = response.cost_usd
        try:
            result = _validate(output, response.output)
        except ValidationError as exc:
            # from None: the ValidationError's own text holds the rejected values, and a
            # chained cause would print them in any traceback. run_on reads .error instead.
            raise _InvalidOutput(exc, response.output, output) from None
        if answered is not None:
            answered.append(Answered(response.by or backend.name, response.model))
        return result


def _replay_calls(calls: Sequence[ToolCall]) -> None:
    """Show a replayed call's tool calls one by one, paced by `[replay]`, then wait out the rest
    of the call's own pace."""
    pacing = current_pacing()
    spans = ToolSpans(replay=True)
    try:
        for index, call in enumerate(calls):
            key = str(index)
            spans.start(key, call.name, None, call.arguments)
            pacing.wait(pacing.tool_wait())
            spans.end(key, call.result)
        pacing.wait(pacing.call_wait(len(calls)))
    finally:
        spans.close_all("the replay was interrupted")


def run_on[T: BaseModel](
    backend: Backend,
    request: BackendRequest,
    output: type[T],
    calls: list[ToolCall] | None = None,
    answered: list[Answered] | None = None,
) -> T:
    """One backend, with one visible retry on a schema failure (S18): the retry carries the
    validation error, and a second failure is a `SchemaError`. Rate limits propagate to the
    chain. Every attempt's tool calls are added to `calls`."""
    try:
        return _attempt(backend, request, output, calls, answered)
    except _InvalidOutput as first:
        retry = BackendRequest(
            role=request.role,
            prompt=request.prompt,
            input=request.input,
            output=request.output,
            tools=request.tools,
            max_steps=request.max_steps,  # a retry is a separate call with the full budget
            retry_feedback=first.description,
            summary=request.summary,
        )
        try:
            return _attempt(backend, retry, output, calls, answered)
        except _InvalidOutput as second:
            raise SchemaError(
                f"{request.role} on {backend.name} returned output that does not match "
                f"{output.__name__} after one retry:\n{second.description}",
                raw=second.raw,
            ) from None  # see _attempt; the raw output stays on SchemaError.raw


def run[T: BaseModel](
    backends: Sequence[Backend],
    role: str,
    prompt: Prompt,
    input: BaseModel,
    output: type[T],
    tools: Sequence[str] = (),
    max_steps: int | None = None,
    calls: list[ToolCall] | None = None,
    summary: str | None = None,
    answered: list[Answered] | None = None,
) -> T:
    """Run `role` on the first backend that is not rate-limited.

    Moves on only for `RateLimited`. Schema errors, tool errors and `StepLimitReached` are
    raised to the caller. Each backend gets the role's full step budget. The tool calls of
    every attempt that returned are added to `calls`, so the caller can scan what the agent
    read (S17). The backend and model that gave the answer are added to `answered`.
    """
    if not backends:
        raise BackendError(f"No backends configured for {role}")
    request = BackendRequest(role, prompt, input, output, tools, max_steps, summary=summary)
    limited: list[tuple[str, RateLimited]] = []
    for index, backend in enumerate(backends):
        try:
            return run_on(backend, request, output, calls, answered)
        except RateLimited as error:
            limited.append((backend.name, error))
            following = backends[index + 1] if index + 1 < len(backends) else None
            with span(
                "switch",
                f"{role}:{backend.name}->{following.name if following else 'none'}",
                input={"from": backend.name, "reason": str(error)},
            ) as s:
                s.output = {"to": following.name if following else None}
    raise AllBackendsLimited(role, limited)


def dumps_raw(raw: object) -> str:
    """The raw output as text, for showing on the item."""
    return raw if isinstance(raw, str) else json.dumps(raw, indent=2, ensure_ascii=False)
