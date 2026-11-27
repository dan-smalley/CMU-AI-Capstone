"""Spans written as JSONL to `<state>/traces/YYYY-MM-DD.jsonl` and sent to Langfuse (§13)."""

from dogg.tracing import feed
from dogg.tracing.feed import FEED, SpanEvent
from dogg.tracing.spans import (
    SPAN_KINDS,
    JsonlWriter,
    Span,
    SpanKind,
    SpanSink,
    configure,
    current_sink,
    current_span,
    finish_span,
    refresh_span,
    span,
    start_span,
)

__all__ = [
    "FEED",
    "SPAN_KINDS",
    "JsonlWriter",
    "Span",
    "SpanEvent",
    "SpanKind",
    "SpanSink",
    "configure",
    "current_sink",
    "current_span",
    "feed",
    "finish_span",
    "refresh_span",
    "span",
    "start_span",
]
