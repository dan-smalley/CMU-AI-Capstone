"""Export spans to Langfuse Cloud (spec §13, S23).

Every field sent to Langfuse goes through the redactor first, as the JSONL record does. The
traced call's exception is never handed to the SDK: OpenTelemetry would record its raw message
on the span, past the redactor. The sink sets the error level and the redacted message instead.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol, cast

from dogg.secrets import Redactor
from dogg.tracing.spans import Span, SpanKind, jsonable

AS_TYPE: dict[SpanKind, str] = {
    "action": "span",
    "node": "chain",
    "llm": "generation",
    "tool": "tool",
    "guardrail": "guardrail",
    "interrupt": "span",
    "resume": "span",
    "switch": "span",
    "discussion": "span",
}


# Graph steps that only move between nodes: hidden in Langfuse's default view.
BOOKKEEPING = frozenset({"route", "wait_at_gate", "gate", "apply_answers"})


class LangfuseLike(Protocol):
    """The part of the Langfuse client the sink uses, so tests can pass a fake."""

    def start_as_current_observation(self, **kwargs: Any) -> AbstractContextManager[Any]: ...

    def start_observation(self, **kwargs: Any) -> Any: ...

    def get_trace_url(self, *, trace_id: str | None = None) -> str | None: ...

    def flush(self) -> None: ...

    def auth_check(self) -> bool: ...


def langfuse_env_ready() -> bool:
    """Whether both keys are set. Copies `LANGFUSE_HOST` (the spec's name) into
    `LANGFUSE_BASE_URL` (the SDK's) when only the former is set."""
    host = os.environ.get("LANGFUSE_HOST")
    if host and not os.environ.get("LANGFUSE_BASE_URL"):
        os.environ["LANGFUSE_BASE_URL"] = host
    return bool(os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"))


def default_client() -> LangfuseLike:
    """A Langfuse client configured from the environment. Imported lazily: with Langfuse off,
    nothing loads the SDK."""
    from langfuse import Langfuse

    return cast(LangfuseLike, Langfuse())


def default_propagate(**kwargs: Any) -> AbstractContextManager[Any]:
    """Langfuse's trace-level attributes (session, name, tags) for what runs inside."""
    from langfuse import propagate_attributes

    return cast(AbstractContextManager[Any], propagate_attributes(**kwargs))


@dataclass
class _Handle:
    context: AbstractContextManager[Any] | None  # None for a detached (tool) observation
    observation: Any
    attributes: AbstractContextManager[Any] | None = None


class LangfuseSink:
    def __init__(
        self,
        client: LangfuseLike,
        redactor: Redactor,
        propagate: Callable[..., AbstractContextManager[Any]] = default_propagate,
    ) -> None:
        self.client = client
        self.redactor = redactor
        self.propagate = propagate
        self._url_prefix: str | None = None
        self._url_tried = False

    def _fields(self, span: Span) -> dict[str, Any]:
        data = jsonable(span.input)
        if span.kind == "llm":  # the summary is what Langfuse's list shows
            data = {"summary": span.summary, "input": data}
        fields: dict[str, Any] = {
            "name": self.redactor(span.name),
            "as_type": AS_TYPE[span.kind],
            "input": self.redactor(data),
            "metadata": self.redactor(
                {
                    "project": span.project,
                    "kind": span.kind,
                    "attrs": dict(span.attrs),
                    "summary": span.summary,
                    "replay": span.replay,
                }
            ),
        }
        if span.kind == "node" and span.name in BOOKKEEPING:
            fields["level"] = "DEBUG"
        return fields

    def open(self, span: Span) -> object:
        fields = self._fields(span)
        attributes = None
        if span.parent_id is None:
            # One dogg trace is one Langfuse trace, in the project's session.
            fields["trace_context"] = {"trace_id": span.trace_id}
            attributes = self.propagate(
                session_id=self.redactor(span.project or "dogg"),
                trace_name=self.redactor(span.name),
                tags=self.redactor([span.project or "dogg", "replay" if span.replay else "live"]),
            )
            attributes.__enter__()
        try:
            if span.detached:  # opened and closed while other work runs: never current
                return _Handle(None, self.client.start_observation(**fields), attributes)
            context = self.client.start_as_current_observation(**fields)
            return _Handle(context, context.__enter__(), attributes)
        except BaseException:
            if attributes is not None:
                attributes.__exit__(None, None, None)
            raise

    def trace_url(self, trace_id: str) -> str | None:
        """Where this trace is in Langfuse, or None when the client can't say. The client is
        asked once (it may go to the network for the project); later links reuse its answer,
        and a failure is not retried."""
        if not self._url_tried:
            self._url_tried = True
            try:
                first = self.client.get_trace_url(trace_id=trace_id)
            except Exception:
                first = None
            if first and first.endswith(trace_id):
                self._url_prefix = first[: -len(trace_id)]
        return f"{self._url_prefix}{trace_id}" if self._url_prefix else None

    def close(self, span: Span, handle: object) -> None:
        assert isinstance(handle, _Handle)
        try:
            fields: dict[str, Any] = {
                "output": self.redactor(jsonable(span.output)),
                "metadata": self._fields(span)["metadata"],  # replay may be known only now
            }
            if span.model or span.replay:
                model = span.model or "recorded"
                fields["model"] = self.redactor(f"replay:{model}" if span.replay else model)
            usage = {
                key: value
                for key, value in (("input", span.tokens_in), ("output", span.tokens_out))
                if value is not None
            }
            if usage:
                fields["usage_details"] = usage
            if span.error:
                fields["level"] = "ERROR"
                fields["status_message"] = self.redactor(span.error)
            handle.observation.update(**fields)
        finally:
            if handle.context is None:
                handle.observation.end()
            else:
                handle.context.__exit__(None, None, None)
            if handle.attributes is not None:
                handle.attributes.__exit__(None, None, None)

    def flush(self) -> None:
        self.client.flush()
