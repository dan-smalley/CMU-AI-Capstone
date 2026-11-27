"""The activity pane's model: spans mapped onto the architecture, and traces read as trees."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from dogg import tracing
from dogg.tracing.feed import Feed, SpanEvent
from dogg.tracing.read import load_traces
from dogg.ui.activity_model import ActivityModel, blocks_for


def _rec(kind: str, name: str, span_id: str = "s1", **extra: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "kind": kind,
        "name": name,
        "span_id": span_id,
        "parent_id": extra.pop("parent_id", None),
        "trace_id": extra.pop("trace_id", "t1"),
        "project": extra.pop("project", "p"),
        "attrs": extra.pop("attrs", {}),
        "summary": extra.pop("summary", None),
        "replay": extra.pop("replay", False),
        "error": extra.pop("error", None),
        "start": extra.pop("start", "2026-11-25T10:00:00+00:00"),
        "end": extra.pop("end", None),
    }
    record.update(extra)
    return record


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_search_docs_lights_ledger_and_retrieval() -> None:
    record = _rec("tool", "search_docs", attrs={"server": "ledger"})
    assert blocks_for(record) == ["ledger", "retrieval"]


def test_replayed_tool_without_server_maps_by_name() -> None:
    assert blocks_for(_rec("tool", "list_review_threads")) == ["github"]


def test_agents_and_graph_map_to_their_blocks() -> None:
    assert blocks_for(_rec("llm", "triage:claude", attrs={"role": "triage"})) == ["triage"]
    assert blocks_for(_rec("llm", "reviewer:codex")) == ["reviewer"]
    assert blocks_for(_rec("llm", "executor:replay", attrs={"role": "executor"})) == ["executor"]
    assert blocks_for(_rec("node", "triage")) == ["graph"]
    assert blocks_for(_rec("action", "p · step 6")) == ["graph"]
    assert blocks_for(_rec("guardrail", "retrieval-bm25-only")) == ["guardrails"]
    assert blocks_for(_rec("tool", "get_diff", attrs={"server": "executor"})) == ["executor-mcp"]


def test_block_lingers_then_idles() -> None:
    clock = Clock()
    model = ActivityModel(linger=20, clock=clock, feed=Feed())
    started = _rec("llm", "triage:claude", attrs={"role": "triage"})
    model.apply([SpanEvent(1, "started", started)], gap=False)
    assert model.block_states()["triage"] == "active"
    model.apply([SpanEvent(2, "ended", {**started, "end": "x"})], gap=False)
    clock.now += 5
    assert model.block_states()["triage"] == "recent"
    clock.now += 16
    assert model.block_states()["triage"] == "idle"
    assert model.seq == 2


def test_error_span_marks_block_error() -> None:
    model = ActivityModel(linger=20, clock=Clock())
    record = _rec("tool", "search_docs", attrs={"server": "ledger"})
    model.apply([SpanEvent(1, "started", record)], gap=False)
    model.apply([SpanEvent(2, "ended", {**record, "error": "boom", "end": "x"})], gap=False)
    assert model.block_states()["ledger"] == "error"


def test_items_list_agents_with_their_tools() -> None:
    model = ActivityModel(linger=20, clock=Clock())
    llm = _rec("llm", "triage:claude", "a", attrs={"role": "triage"}, summary="Triage thread 2")
    tool = _rec("tool", "search_docs", "b", parent_id="a", attrs={"server": "ledger"})
    model.apply([SpanEvent(1, "started", llm), SpanEvent(2, "started", tool)], gap=False)
    (item,) = model.items()
    assert item.record["summary"] == "Triage thread 2"
    assert item.state == "active"
    assert [t["name"] for t in item.tools] == ["search_docs"]


def test_gap_reseeds_from_open_spans() -> None:
    feed = Feed(capacity=2)
    model = ActivityModel(linger=20, clock=Clock(), feed=feed)
    open_one = tracing.Span(
        "llm", "triage:claude", "p", "t", "keep", None, attrs={"role": "triage"}
    )
    feed.publish("started", open_one)
    for n in range(3):
        done = tracing.Span("tool", "search_docs", "p", "t", f"x{n}", None)
        feed.publish("started", done)
        feed.publish("ended", done)
    events, gap = feed.since(0)
    assert gap
    model.apply(events, gap)
    assert model.block_states()["triage"] == "active"
    assert model.seq == feed.latest()


def test_open_span_at_page_load_is_active() -> None:
    feed = Feed()
    feed.publish(
        "started",
        tracing.Span("llm", "reviewer:codex", "p", "t", "r", None, attrs={"role": "reviewer"}),
    )
    model = ActivityModel(linger=20, clock=Clock(), feed=feed)
    assert model.block_states()["reviewer"] == "active"


def test_load_traces_builds_tree_and_skips_bad_lines(tmp_path: Path) -> None:
    chain = [
        _rec("action", "p · step 6 · start", "a"),
        _rec("node", "triage", "n", parent_id="a"),
        _rec("llm", "triage:claude", "l", parent_id="n"),
        _rec("tool", "search_docs", "t", parent_id="l"),
        _rec("node", "other", "o", project="q", trace_id="t2"),
    ]
    lines = [json.dumps(r) for r in reversed(chain)] + ["not json"]
    (tmp_path / "2026-11-25.jsonl").write_text("\n".join(lines) + "\n")
    (root,) = load_traces(tmp_path, "p", date(2026, 11, 25), feed=Feed())
    depth, node = 1, root
    while node.children:
        (node,) = node.children
        depth += 1
    assert (root.record["name"], depth) == ("p · step 6 · start", 4)
    assert len(load_traces(tmp_path, None, date(2026, 11, 25), feed=Feed())) == 2


def test_load_traces_reads_only_what_was_appended(tmp_path: Path, monkeypatch: Any) -> None:
    """I4: a refresh reads the new tail of the day's file, not the whole file again."""
    import json as json_module

    path = tmp_path / "2026-11-25.jsonl"
    path.write_text(json.dumps(_rec("action", "first", "a")) + "\n")
    assert len(load_traces(tmp_path, "p", date(2026, 11, 25), feed=Feed())) == 1
    parsed: list[str] = []
    original = json_module.loads

    def counting(text: str) -> Any:
        parsed.append(text)
        return original(text)

    monkeypatch.setattr(json_module, "loads", counting)
    with path.open("a") as out:
        out.write(
            json.dumps(_rec("action", "second", "b", start="2026-11-25T11:00:00+00:00")) + "\n"
        )
    roots = load_traces(tmp_path, "p", date(2026, 11, 25), feed=Feed())
    assert [r.record["name"] for r in roots] == ["second", "first"]
    assert len(parsed) == 1
    path.write_text(json.dumps(_rec("action", "rewritten", "c")) + "\n")  # truncated: read again
    assert [
        r.record["name"] for r in load_traces(tmp_path, "p", date(2026, 11, 25), feed=Feed())
    ] == ["rewritten"]


def test_a_restarted_span_updates_its_item() -> None:
    model = ActivityModel(linger=20, clock=Clock(), feed=Feed())
    record = _rec("llm", "triage:replay", "a", attrs={"role": "triage"})
    model.apply([SpanEvent(1, "started", record)], gap=False)
    model.apply([SpanEvent(2, "started", {**record, "replay": True})], gap=False)
    (item,) = model.items()
    assert item.record["replay"] is True


def test_reseed_reads_one_snapshot() -> None:
    feed = Feed()
    calls: list[str] = []
    real = feed.snapshot

    def snap() -> tuple[int, list[dict[str, Any]]]:
        calls.append("snapshot")
        return real()

    feed.snapshot = snap  # type: ignore[method-assign]
    ActivityModel(linger=20, clock=Clock(), feed=feed)
    assert calls == ["snapshot"]


def test_reseeded_call_keeps_its_elapsed_time() -> None:
    from datetime import UTC, datetime, timedelta

    feed = Feed()
    span = tracing.Span("llm", "triage:claude", "p", "t", "x", None, attrs={"role": "triage"})
    span.start = datetime.now(UTC) - timedelta(seconds=120)
    feed.publish("started", span)
    clock = Clock()
    (item,) = ActivityModel(linger=20, clock=clock, feed=feed).items()
    assert clock.now - item.started_at >= 119


def test_more_open_items_than_the_limit_do_not_raise() -> None:
    model = ActivityModel(linger=20, clock=Clock(), feed=Feed())
    events = [
        SpanEvent(n + 1, "started", _rec("llm", "triage:claude", f"s{n}", attrs={"role": "triage"}))
        for n in range(35)
    ]
    model.apply(events, gap=False)
    assert len(model.items()) == 35


def test_trace_cache_forgets_old_days(tmp_path: Path) -> None:
    from dogg.tracing import read

    for day in ("2026-11-23", "2026-11-24", "2026-11-25"):
        (tmp_path / f"{day}.jsonl").write_text(json.dumps(_rec("action", day, day)) + "\n")
    load_traces(tmp_path, "p", date(2026, 11, 24), feed=Feed())
    load_traces(tmp_path, "p", date(2026, 11, 25), feed=Feed())
    assert tmp_path / "2026-11-23.jsonl" not in read._cache
