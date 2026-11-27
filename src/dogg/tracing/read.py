"""Reading recorded spans back as trace trees, for the activity pane's Trace tab."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from dogg.tracing.feed import FEED, Feed


@dataclass
class TraceNode:
    record: dict[str, Any]
    children: list[TraceNode] = field(default_factory=list)


@dataclass
class _Read:
    offset: int  # bytes read so far, up to the last complete line
    records: list[dict[str, Any]]


_cache: dict[Path, _Read] = {}
_cache_lock = threading.Lock()


def _parse(text: str) -> list[dict[str, Any]]:
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue  # a line cut short by a crash
        if isinstance(record, dict) and "span_id" in record:
            records.append(record)
    return records


def _read(path: Path) -> list[dict[str, Any]]:
    """The file's records. Trace files only grow, so a later read parses just the lines added
    since the last; a file that shrank is read again from the start."""
    try:
        size = path.stat().st_size
    except OSError:
        return []
    with _cache_lock:
        seen = _cache.get(path)
        if seen is None or size < seen.offset:
            seen = _Read(0, [])
        if size > seen.offset:
            with path.open("rb") as handle:
                handle.seek(seen.offset)
                chunk = handle.read(size - seen.offset)
            complete = chunk.rfind(b"\n") + 1  # leave a half-written last line for next time
            text = chunk[:complete].decode("utf-8", errors="replace")
            seen = _Read(seen.offset + complete, seen.records + _parse(text))
        _cache[path] = seen
        return seen.records


def load_traces(
    traces_dir: Path, project: str | None, today: date, feed: Feed = FEED
) -> list[TraceNode]:
    """Today's and yesterday's traces for `project` (every project when None), with the spans
    still open in this process, as trees; the newest trace first."""
    records: dict[str, dict[str, Any]] = {}
    paths = [traces_dir / f"{day:%Y-%m-%d}.jsonl" for day in (today - timedelta(days=1), today)]
    with _cache_lock:  # older days are not shown again: let their records go
        for old in [p for p in _cache if p.parent == traces_dir and p not in paths]:
            del _cache[old]
    for path in paths:
        for record in _read(path):
            records[record["span_id"]] = record
    for record in feed.open_spans():
        records.setdefault(record["span_id"], record)
    if project is not None:
        records = {k: r for k, r in records.items() if r.get("project") == project}
    nodes = {k: TraceNode(r) for k, r in records.items()}
    roots: list[TraceNode] = []
    for node in nodes.values():
        parent = nodes.get(node.record.get("parent_id") or "")
        (parent.children if parent is not None else roots).append(node)
    for node in nodes.values():
        node.children.sort(key=lambda n: str(n.record.get("start")))
    roots.sort(key=lambda n: str(n.record.get("start")), reverse=True)
    return roots
