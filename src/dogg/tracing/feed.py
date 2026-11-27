"""Span start and end events, held in memory for the activity pane.

`span()` publishes a `started` event when a span opens and an `ended` event when it closes. The
pane asks for the events after the last sequence number it saw; when that number has dropped
out of the buffer, it is told so and starts again from the spans still open. Records are
redacted as the JSONL is. Only spans made in this process appear here.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from dogg.secrets import Redactor

if TYPE_CHECKING:
    from dogg.tracing.spans import Span

Phase = Literal["started", "ended"]


@dataclass(frozen=True)
class SpanEvent:
    seq: int
    phase: Phase
    record: dict[str, Any]


class Feed:
    def __init__(self, capacity: int = 2000, redactor: Redactor | None = None) -> None:
        self.redactor = redactor or Redactor()
        self._events: deque[SpanEvent] = deque(maxlen=capacity)
        self._open: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._lock = threading.Lock()

    def publish(self, phase: Phase, span: Span) -> None:
        record = self.redactor(span.record())
        with self._lock:
            self._seq += 1
            self._events.append(SpanEvent(self._seq, phase, record))
            if phase == "started":
                self._open[span.span_id] = record
            else:
                self._open.pop(span.span_id, None)

    def since(self, seq: int) -> tuple[list[SpanEvent], bool]:
        """The events after `seq`, and whether some of them have already been dropped."""
        with self._lock:
            events = [e for e in self._events if e.seq > seq]
            oldest = self._events[0].seq if self._events else self._seq + 1
            return events, seq + 1 < oldest and seq < self._seq

    def open_spans(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._open.values())

    def snapshot(self) -> tuple[int, list[dict[str, Any]]]:
        """The last sequence number and the spans open at it, read together."""
        with self._lock:
            return self._seq, list(self._open.values())

    def latest(self) -> int:
        with self._lock:
            return self._seq


FEED = Feed()
