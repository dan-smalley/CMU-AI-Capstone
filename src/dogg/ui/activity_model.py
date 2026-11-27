"""What the activity pane shows, worked out from span events (no UI here).

Each span lights one or more blocks of the architecture strip: graph nodes the graph, agent
calls their agent, MCP tool calls their server (and `search_docs` retrieval too), guardrails
the guardrails. A block is active while one of its spans is open, then recent for `linger`
seconds, then idle; a span that ended in an error marks it until the next one starts.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from dogg.tracing.feed import FEED, Feed, SpanEvent
from dogg.tracing.tools import TOOL_SERVERS

State = Literal["idle", "active", "recent", "error"]


@dataclass(frozen=True)
class Block:
    key: str
    label: str
    group: str


BLOCKS: tuple[Block, ...] = (
    Block("graph", "Conductor graph", "Graph"),
    Block("decision", "Decision", "Agents"),
    Block("reviewer", "Reviewer", "Agents"),
    Block("triage", "Triage", "Agents"),
    Block("discussion", "Discussion", "Agents"),
    Block("executor", "Executor", "Agents"),
    Block("ledger", "ledger", "MCP servers"),
    Block("github", "github", "MCP servers"),
    Block("executor-mcp", "executor", "MCP servers"),
    Block("retrieval", "search_docs (RAG)", "Retrieval"),
    Block("guardrails", "Guardrails", "Guardrails"),
    Block("langfuse", "Langfuse", "Observability"),
)
AGENTS = frozenset(b.key for b in BLOCKS if b.group == "Agents")
MAX_ITEMS = 30


def blocks_for(record: dict[str, Any]) -> list[str]:
    kind, name = record.get("kind"), str(record.get("name") or "")
    attrs = record.get("attrs") or {}
    if kind in ("node", "action", "interrupt", "resume"):
        return ["graph"]
    if kind == "discussion":
        return ["discussion"]
    if kind == "guardrail":
        return ["guardrails"]
    if kind in ("llm", "switch"):
        role = attrs.get("role") or name.split(":", 1)[0]
        return [role] if role in AGENTS else []
    if kind == "tool":
        # "direct" is a search run in-process, not through an MCP server: retrieval only.
        server = attrs.get("server") or TOOL_SERVERS.get(name, "")
        mcp = {"ledger": "ledger", "github": "github", "executor": "executor-mcp"}
        found = [mcp[server]] if server in mcp else []
        if name == "search_docs":
            found.append("retrieval")
        return found
    return []


@dataclass
class Item:
    """One agent call or graph action in the list under the strip."""

    record: dict[str, Any]
    state: State
    started_at: float
    ended_at: float | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)


class ActivityModel:
    def __init__(
        self,
        linger: float,
        clock: Callable[[], float] = time.monotonic,
        feed: Feed = FEED,
    ) -> None:
        self.linger = linger
        self.clock = clock
        self.feed = feed
        self.seq = 0
        self._open: dict[str, dict[str, Any]] = {}  # span_id -> record
        self._ended: dict[str, tuple[float, bool]] = {}  # block -> (when, failed)
        self._items: dict[str, Item] = {}  # span_id -> item, agent calls only
        self._reseed()

    def _reseed(self) -> None:
        self._open.clear()
        self._items.clear()
        self.seq, still_open = self.feed.snapshot()
        for record in still_open:
            self._start(record)

    def _start(self, record: dict[str, Any]) -> None:
        span_id = record["span_id"]
        self._open[span_id] = record
        for block in blocks_for(record):
            self._ended.pop(block, None)
        if record.get("kind") == "llm":
            known = self._items.get(span_id)
            if known is not None:  # republished with a field that changed (replay)
                known.record = record
            else:
                self._items[span_id] = Item(record, "active", self._started_at(record))
        elif record.get("kind") == "tool" and record.get("parent_id") in self._items:
            self._items[record["parent_id"]].tools.append(record)

    def _started_at(self, record: dict[str, Any]) -> float:
        """When the span started, on this model's clock: a call already running when the page
        opened keeps its elapsed time."""
        now = self.clock()
        try:
            started = datetime.fromisoformat(str(record["start"]))
        except (KeyError, ValueError):
            return now
        return now - max((datetime.now(UTC) - started).total_seconds(), 0.0)

    def _end(self, record: dict[str, Any]) -> None:
        span_id = record["span_id"]
        self._open.pop(span_id, None)
        now = self.clock()
        failed = bool(record.get("error"))
        for block in blocks_for(record):
            self._ended[block] = (now, failed)
        item = self._items.get(span_id)
        if item is not None:
            item.record, item.ended_at = record, now
            item.state = "error" if failed else "recent"
        parent = self._items.get(record.get("parent_id") or "")
        if parent is not None and record.get("kind") == "tool":
            parent.tools = [record if t["span_id"] == span_id else t for t in parent.tools]

    def apply(self, events: list[SpanEvent], gap: bool) -> None:
        if gap:  # fell behind the feed: start again from what is still open
            self._reseed()
            return
        for event in events:
            if event.phase == "started":
                self._start(event.record)
            else:
                self._end(event.record)
            self.seq = max(self.seq, event.seq)
        while len(self._items) > MAX_ITEMS:
            oldest = next((k for k, v in self._items.items() if v.ended_at is not None), None)
            if oldest is None:
                break  # every item is still running: they stay until they end
            del self._items[oldest]

    def block_states(self) -> dict[str, State]:
        now = self.clock()
        states: dict[str, State] = {b.key: "idle" for b in BLOCKS}
        for block, (when, failed) in self._ended.items():
            if failed:
                states[block] = "error"
            elif now - when <= self.linger:
                states[block] = "recent"
        for record in self._open.values():
            for block in blocks_for(record):
                states[block] = "active"
        return states

    def items(self) -> list[Item]:
        now = self.clock()
        shown = [
            i
            for i in self._items.values()
            if i.ended_at is None or i.state == "error" or now - i.ended_at <= self.linger
        ]
        return sorted(shown, key=lambda i: (i.ended_at is not None, -i.started_at))
