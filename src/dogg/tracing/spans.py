"""A small span API: `with span(kind, name, project, input=...) as s: s.output = ...`."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, get_args

from pydantic import BaseModel

from dogg.secrets import Redactor
from dogg.tracing.feed import FEED

logger = logging.getLogger(__name__)

SpanKind = Literal[
    "action", "node", "llm", "tool", "guardrail", "interrupt", "resume", "switch", "discussion"
]
SPAN_KINDS: tuple[str, ...] = get_args(SpanKind)


def jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [jsonable(v) for v in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


@dataclass
class Span:
    kind: SpanKind
    name: str
    project: str | None
    trace_id: str
    span_id: str
    parent_id: str | None
    input: Any = None
    output: Any = None
    error: str | None = None
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: float | None = None
    quota_share: float | None = None
    summary: str | None = None  # one line on what the span was asked to do, for the pane
    replay: bool = False  # replayed from a recording, not run live
    attrs: dict[str, str] = field(default_factory=dict)  # role, backend, MCP server
    start: datetime = field(default_factory=lambda: datetime.now(UTC))
    end: datetime | None = None
    _handle: object = field(default=None, repr=False, compare=False)
    _token: Any = field(default=None, repr=False, compare=False)
    _sink: Any = field(default=None, repr=False, compare=False)
    _finished: bool = field(default=False, repr=False, compare=False)
    detached: bool = field(default=False, repr=False, compare=False)  # opened with current=False

    def record(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_id": self.parent_id,
            "kind": self.kind,
            "name": self.name,
            "project": self.project,
            "start": self.start.isoformat(),
            "end": self.end.isoformat() if self.end else None,
            "input": jsonable(self.input),
            "output": jsonable(self.output),
            "error": self.error,
            "model": self.model,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": self.cost_usd,
            "quota_share": self.quota_share,
            "summary": self.summary,
            "replay": self.replay,
            "attrs": dict(self.attrs),
        }


class JsonlWriter:
    """Appends redacted records to one file per UTC day."""

    def __init__(self, traces_dir: Path, redactor: Redactor | None = None) -> None:
        self.traces_dir = traces_dir
        self.redactor = redactor or Redactor()
        self._lock = threading.Lock()

    def path_for(self, when: datetime) -> Path:
        return self.traces_dir / f"{when.astimezone(UTC):%Y-%m-%d}.jsonl"

    def write(self, record: dict[str, Any], when: datetime) -> None:
        line = json.dumps(self.redactor(record), ensure_ascii=False, separators=(",", ":"))
        path = self.path_for(when)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")


class SpanSink(Protocol):
    """Somewhere besides JSONL that spans go, such as Langfuse Cloud."""

    def open(self, span: Span) -> object: ...

    def close(self, span: Span, handle: object) -> None: ...

    def flush(self) -> None: ...


_writer: JsonlWriter | None = None
_sink: SpanSink | None = None
_current: ContextVar[Span | None] = ContextVar("dogg_current_span", default=None)


def configure(writer: JsonlWriter | None, sink: SpanSink | None = None) -> None:
    """Set where spans go. With neither, spans are still created but not recorded. The feed
    redacts with the same redactor as the records."""
    global _writer, _sink
    _writer = writer
    _sink = sink
    redactor = writer.redactor if writer is not None else getattr(sink, "redactor", None)
    FEED.redactor = redactor if isinstance(redactor, Redactor) else Redactor()


def current_sink() -> SpanSink | None:
    return _sink


def _for_log(text: object) -> str:
    """Log text redacted like the records: a span's name or an error can hold a secret."""
    redactor = _writer.redactor if _writer is not None else getattr(_sink, "redactor", None)
    return (redactor if isinstance(redactor, Redactor) else Redactor()).text(str(text))


def current_span() -> Span | None:
    return _current.get()


def _publish(phase: Literal["started", "ended"], current: Span) -> None:
    try:
        FEED.publish(phase, current)
    except Exception as feed_error:  # the pane is a view: it never changes the traced call
        logger.warning(
            "could not publish trace span %s: %s", _for_log(current.name), _for_log(feed_error)
        )


def start_span(
    kind: SpanKind,
    name: str,
    project: str | None = None,
    input: Any = None,
    *,
    summary: str | None = None,
    replay: bool = False,
    attrs: dict[str, str] | None = None,
    current: bool = True,
) -> Span:
    """Open a span. With `current=False` it nests under the current span but does not become
    current itself: a tool call that starts and ends while other code runs. Close it with
    `finish_span`."""
    if kind not in SPAN_KINDS:
        raise ValueError(f"unknown span kind {kind!r}")
    parent = _current.get()
    if project is None and parent is not None:
        project = parent.project
    opened = Span(
        kind=kind,
        name=name,
        project=project,
        trace_id=parent.trace_id if parent else uuid.uuid4().hex,
        span_id=uuid.uuid4().hex,
        parent_id=parent.span_id if parent else None,
        input=input,
        summary=summary,
        replay=replay,
        attrs=dict(attrs or {}),
        detached=not current,
    )
    sink = _sink
    opened._sink = sink
    if sink is not None:
        try:
            opened._handle = sink.open(opened)
        except Exception as sink_error:
            logger.warning(
                "could not export trace span %s: %s", _for_log(opened.name), _for_log(sink_error)
            )
    if current:
        opened._token = _current.set(opened)
    _publish("started", opened)
    return opened


def refresh_span(opened: Span) -> None:
    """Publish an open span's record again after a field the pane shows changed, such as
    `replay` once the backend has answered."""
    if not opened._finished:
        _publish("started", opened)


def finish_span(opened: Span, error: str | None = None) -> None:
    """Close a span: write it, export it and publish its end. A second call does nothing."""
    if opened._finished:
        return
    opened._finished = True
    if error is not None:
        opened.error = error
    if opened._token is not None:
        _current.reset(opened._token)
        opened._token = None
    opened.end = datetime.now(UTC)
    if _writer is not None:
        # Tracing never changes the traced call: a failed write must not lose its result
        # or replace the exception it raised (a RateLimited the fallback chain needs).
        try:
            _writer.write(opened.record(), opened.start)
        except Exception as write_error:  # not only OSError: a bad record must not leak out
            logger.warning(
                "could not write trace span %s: %s", _for_log(opened.name), _for_log(write_error)
            )
    sink, handle = opened._sink, opened._handle
    if sink is not None and handle is not None:
        try:
            sink.close(opened, handle)
        except Exception as sink_error:
            logger.warning(
                "could not export trace span %s: %s", _for_log(opened.name), _for_log(sink_error)
            )
    _publish("ended", opened)


@contextmanager
def span(
    kind: SpanKind,
    name: str,
    project: str | None = None,
    input: Any = None,
    *,
    summary: str | None = None,
    replay: bool = False,
    attrs: dict[str, str] | None = None,
) -> Iterator[Span]:
    current = start_span(kind, name, project, input, summary=summary, replay=replay, attrs=attrs)
    try:
        yield current
    except BaseException as exc:
        current.error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        finish_span(current)
