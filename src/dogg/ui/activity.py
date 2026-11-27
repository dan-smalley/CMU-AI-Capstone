"""The activity pane (S39): a bar fixed to the bottom of every page.

"Now" shows the architecture as a strip of blocks that light while they work (agents, MCP
servers, retrieval, guardrails, Langfuse) and, under it, each agent call with its one-line task
summary and the tool calls it made. "Trace" shows the page's project's traces as trees, with a
link to each in Langfuse when spans go there.

The pane reads the in-process span feed (`dogg.tracing.FEED`) and the trace files, never the
graph; it keeps updating while a long call holds the service lock. Collapsing it is remembered
in the browser's local storage.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from nicegui import ui

from dogg.api.service import Services
from dogg.tracing import FEED, current_sink
from dogg.tracing.langfuse_sink import BOOKKEEPING
from dogg.tracing.read import TraceNode, load_traces
from dogg.ui.activity_model import BLOCKS, ActivityModel, Item

TICK_SECONDS = 0.5
TRACE_SECONDS = 2.0
TRACE_LIMIT = 40  # traces shown in the Trace tab

ACTIVITY_STYLE = """
body { padding-bottom: 16rem; }
body.dg-act-collapsed { padding-bottom: 3rem; }
.dg-aside { max-height: calc(100vh - 17rem) !important; }
body.dg-act-collapsed .dg-aside { max-height: calc(100vh - 4.5rem) !important; }
.dg-act { position: fixed; left: 0; right: 0; bottom: 0; z-index: 2000; height: 15rem;
  background: var(--sheet); border-top: 1px solid var(--rule); display: flex;
  flex-direction: column; box-shadow: 0 -6px 18px rgba(0,0,0,.35); }
body.dg-act-collapsed .dg-act { height: 2.5rem; }
body.dg-act-collapsed .dg-act-body { display: none; }
.dg-act-head { display: flex; align-items: center; gap: .75rem; padding: .35rem 1rem;
  border-bottom: 1px solid var(--rule); min-height: 2.5rem; }
.dg-act-title { font-weight: 600; letter-spacing: .02em; }
.dg-act-count { font-size: .75rem; color: var(--paper); background: var(--green);
  border-radius: 999px; padding: 0 .5rem; }
.dg-act-count.dg-zero { background: var(--rule); color: var(--muted); }
.dg-act-toggle { margin-left: auto; cursor: pointer; color: var(--muted); user-select: none; }
.dg-act-body { flex: 1; overflow: auto; padding: .5rem 1rem; }
.dg-strip { display: flex; gap: 1rem; flex-wrap: wrap; align-items: flex-start; }
.dg-grp { display: flex; flex-direction: column; gap: .25rem; }
.dg-grp-label { font-size: .65rem; text-transform: uppercase; letter-spacing: .08em;
  color: var(--muted); }
.dg-grp-row { display: flex; gap: .35rem; }
.dg-blk { border: 1px solid var(--rule); border-radius: .4rem; padding: .25rem .6rem;
  font-size: .8rem; color: var(--muted); background: var(--paper);
  transition: background 1.5s, color 1.5s, border-color 1.5s; }
.dg-blk-active { background: #1F3A2A; color: var(--ink); border-color: var(--green);
  animation: dg-pulse 1.2s ease-in-out infinite; transition: none; }
.dg-blk-recent { background: #1C2A22; color: var(--ink); border-color: #3E6B50; }
.dg-blk-error { background: #3A1F1F; color: var(--ink); border-color: var(--red); }
.dg-blk-off { opacity: .4; border-style: dashed; }
@keyframes dg-pulse { 50% { box-shadow: 0 0 0 3px rgba(107,192,139,.25); } }
.dg-items { margin-top: .6rem; display: flex; flex-direction: column; gap: .2rem;
  font-size: .82rem; }
.dg-item { display: flex; gap: .5rem; align-items: baseline; }
.dg-item-agent { color: var(--blue); min-width: 6rem; }
.dg-item-time { color: var(--muted); margin-left: auto; font-variant-numeric: tabular-nums; }
.dg-item.dg-done { opacity: .6; }
.dg-item.dg-failed .dg-item-summary { color: var(--red); }
.dg-tool { padding-left: 6.5rem; color: var(--muted); font-size: .76rem; }
.dg-pill { font-size: .65rem; border: 1px solid var(--amber-rule); color: var(--amber);
  border-radius: 999px; padding: 0 .4rem; }
.dg-trow { display: flex; gap: .6rem; font-size: .8rem; align-items: baseline;
  cursor: pointer; }
.dg-trow:hover { background: var(--paper); }
.dg-tkind { color: var(--muted); min-width: 4.5rem; font-size: .7rem; text-transform: uppercase; }
.dg-tmeta { color: var(--muted); margin-left: auto; font-size: .74rem; }
.dg-terr { color: var(--red); }
"""

# Restores the collapsed state before first paint, and toggles it on click.
ACTIVITY_SCRIPT = """
<script>
(function () {
  window.doggToggleActivity = function () {
    const on = document.body.classList.toggle('dg-act-collapsed');
    try { localStorage.setItem('dogg-activity-collapsed', on ? '1' : '0'); } catch (e) {}
  };
  try {
    if (localStorage.getItem('dogg-activity-collapsed') === '1')
      document.body.classList.add('dg-act-collapsed');
  } catch (e) {}  // storage blocked: the pane starts open and still toggles
})();
</script>
"""


def _agent(record: dict[str, Any]) -> str:
    return (record.get("attrs") or {}).get("role") or str(record.get("name", "")).split(":")[0]


def _seconds(record: dict[str, Any]) -> float | None:
    try:
        start = datetime.fromisoformat(record["start"])
        end = datetime.fromisoformat(record["end"]) if record.get("end") else datetime.now(UTC)
    except (KeyError, TypeError, ValueError):
        return None
    return max((end - start).total_seconds(), 0.0)


def _duration(record: dict[str, Any]) -> str:
    seconds = _seconds(record)
    if seconds is None:
        return ""
    return f"{seconds:.1f}s" if seconds < 60 else f"{int(seconds // 60)}m{int(seconds % 60):02d}s"


class ActivityPane:
    def __init__(self, services: Services, project: str | None) -> None:
        self.services = services
        self.project = project
        self.model = ActivityModel(services.activity_linger)
        self.blocks: dict[str, ui.element] = {}
        self.show_bookkeeping = False
        self.urls: dict[str, str | None] = {}
        self.expanded: set[str] = set()  # trace rows the viewer opened, kept across redraws
        self.shown: tuple[object, ...] = ()
        self.detail: dict[str, Any] = {}
        self.tab = "Now"

    def build(self) -> None:
        ui.add_css(ACTIVITY_STYLE)
        ui.add_body_html(ACTIVITY_SCRIPT)
        with ui.element("div").classes("dg-act").mark("activity"):
            with ui.element("div").classes("dg-act-head"):
                ui.label("Activity").classes("dg-act-title")
                with ui.tabs().props("dense no-caps inline-label") as tabs:
                    now_tab = ui.tab("Now").mark("activity-now")
                    trace_tab = ui.tab("Trace").mark("activity-trace")
                self.count = ui.label("0").classes("dg-act-count dg-zero").mark("activity-count")
                ui.html("Hide / show").classes("dg-act-toggle").on(
                    "click", js_handler="() => doggToggleActivity()"
                ).mark("activity-toggle")
            with (
                ui.element("div").classes("dg-act-body"),
                ui.tab_panels(tabs, value=now_tab, on_change=self._tab_changed).props(
                    "animated=false"
                ),
            ):
                with ui.tab_panel(now_tab).classes("p-0"):
                    self._strip()
                    self.items()
                with ui.tab_panel(trace_tab).classes("p-0"):
                    ui.checkbox("Show bookkeeping steps", on_change=self._toggle_bookkeeping).props(
                        "dense"
                    ).mark("activity-bookkeeping")
                    self.traces()
        # One dialog for a row's detail, outside the Trace tab's redraws (which would delete it).
        with (
            ui.dialog().mark("trace-dialog") as self.dialog,
            ui.card().classes("w-full max-w-3xl").mark("trace-detail"),
        ):
            self.detail_body()
            ui.button("Close", on_click=self.dialog.close).props("flat no-caps")
        self._tick()
        ui.timer(TICK_SECONDS, self._tick)
        ui.timer(TRACE_SECONDS, self._trace_tick)

    # --- Now ---

    def _strip(self) -> None:
        with ui.element("div").classes("dg-strip"):
            groups: dict[str, list[Any]] = {}
            for block in BLOCKS:
                groups.setdefault(block.group, []).append(block)
            for group, blocks in groups.items():
                with ui.element("div").classes("dg-grp"):
                    ui.label(group).classes("dg-grp-label")
                    with ui.element("div").classes("dg-grp-row"):
                        for block in blocks:
                            self.blocks[block.key] = (
                                ui.label(block.label).classes("dg-blk").mark(f"blk-{block.key}")
                            )

    def _tick(self) -> None:
        events, gap = FEED.since(self.model.seq)
        self.model.apply(events, gap)
        states = self.model.block_states()
        sink = current_sink()
        busy = [s for k, s in states.items() if k != "langfuse"]
        if sink is None:
            states["langfuse"] = "idle"
        elif "active" in busy:
            states["langfuse"] = "active"
        elif "recent" in busy:
            states["langfuse"] = "recent"
        for key, element in self.blocks.items():
            off = key == "langfuse" and sink is None
            element.classes(
                remove="dg-blk-active dg-blk-recent dg-blk-error dg-blk-off",
                add="dg-blk-off"
                if off
                else ("" if states[key] == "idle" else f"dg-blk-{states[key]}"),
            )
        active = sum(1 for i in self.model.items() if i.ended_at is None)
        self.count.set_text(str(active))
        self.count.classes(remove="dg-zero", add="" if active else "dg-zero")
        self.items.refresh()

    @ui.refreshable_method
    def items(self) -> None:
        shown = self.model.items()
        with ui.element("div").classes("dg-items").mark("activity-items"):
            if not shown:
                ui.label("Nothing running. Agent calls and their tool calls show here.").classes(
                    "dg-sub"
                )
            for item in shown:
                self._item(item)

    def _item(self, item: Item) -> None:
        record = item.record
        state = {"recent": "dg-done", "error": "dg-failed"}.get(item.state, "")
        with ui.element("div").classes(f"dg-item {state}"):
            ui.label(_agent(record)).classes("dg-item-agent")
            ui.label(record.get("summary") or record.get("name", "")).classes("dg-item-summary")
            if record.get("replay"):
                ui.label("replay").classes("dg-pill")
            elapsed = (item.ended_at or time.monotonic()) - item.started_at
            ui.label(f"{elapsed:.1f}s" + ("" if item.ended_at else " …")).classes("dg-item-time")
        for tool in item.tools[-6:]:
            server = (tool.get("attrs") or {}).get("server")
            where = f"{server} · " if server else ""
            mark = " ✕" if tool.get("error") else ("" if tool.get("end") else " …")
            ui.label(f"↳ {where}{tool.get('name')}{mark}").classes("dg-tool")

    # --- Trace ---

    def _tab_changed(self, event: Any) -> None:
        self.tab = str(getattr(event.value, "_props", {}).get("name", event.value))
        if self.tab == "Trace":
            self.traces.refresh()

    def _fingerprint(self) -> tuple[object, ...]:
        """What the Trace tab shows depends on: the trace files' sizes and the open spans."""
        folder = self.services.state / "traces"
        today = datetime.now(UTC).date()
        sizes = []
        for day in (today - timedelta(days=1), today):
            try:
                sizes.append((folder / f"{day:%Y-%m-%d}.jsonl").stat().st_size)
            except OSError:
                sizes.append(-1)
        open_ids = frozenset(r["span_id"] for r in FEED.open_spans())
        return (*sizes, open_ids, self.show_bookkeeping)

    def _trace_tick(self) -> None:
        """Redraw the Trace tab only when there is something new, so the trees the viewer
        opened stay as they are."""
        if self.tab != "Trace":
            return
        current = self._fingerprint()
        if current != self.shown:
            self.traces.refresh()

    def _toggle_bookkeeping(self, event: Any) -> None:
        self.show_bookkeeping = bool(event.value)
        self.traces.refresh()

    @ui.refreshable_method
    def traces(self) -> None:
        self.shown = self._fingerprint()
        roots = load_traces(self.services.state / "traces", self.project, datetime.now(UTC).date())
        with ui.column().classes("gap-1 w-full").mark("activity-traces"):
            if not roots:
                ui.label("No traces yet for this project today.").classes("dg-sub")
            for root in self._visible(roots)[:TRACE_LIMIT]:
                if isinstance(root, int):
                    ui.label(f"bookkeeping ({root})").classes("dg-sub text-xs")
                else:
                    self._tree(root, self._url(root.record["trace_id"]))

    def _url(self, trace_id: str) -> str | None:
        """The trace's Langfuse link, asked once per trace: the client may go to the network."""
        if trace_id not in self.urls:
            trace_url = getattr(current_sink(), "trace_url", None)
            self.urls[trace_id] = trace_url(trace_id) if callable(trace_url) else None
        return self.urls[trace_id]

    def _tree(self, node: TraceNode, url: str | None = None) -> None:
        children = self._visible(node.children)
        if not children:
            self._row(node.record, url)
            return
        span_id = node.record["span_id"]
        with (
            ui.expansion(
                value=span_id in self.expanded,
                on_value_change=lambda e, k=span_id: self._expand(k, bool(e.value)),
            )
            .classes("w-full")
            .props("dense") as box
        ):
            with box.add_slot("header"):
                self._row(node.record, url)
            with ui.column().classes("gap-0 pl-4 w-full"):
                for child in children:
                    if isinstance(child, int):
                        ui.label(f"bookkeeping ({child})").classes("dg-sub text-xs")
                    else:
                        self._tree(child)

    def _expand(self, span_id: str, opened: bool) -> None:
        (self.expanded.add if opened else self.expanded.discard)(span_id)

    def _visible(self, children: list[TraceNode]) -> list[TraceNode | int]:
        if self.show_bookkeeping:
            return list(children)
        shown: list[TraceNode | int] = []
        for child in children:
            hidden = child.record.get("kind") == "node" and child.record.get("name") in BOOKKEEPING
            if not hidden or child.children:
                shown.append(child)
            elif shown and isinstance(shown[-1], int):
                shown[-1] += 1
            else:
                shown.append(1)
        return shown

    def _row(self, record: dict[str, Any], url: str | None) -> None:
        with (
            ui.element("div")
            .classes("dg-trow w-full")
            .mark(f"trow:{record.get('span_id')}")
            .on("click.stop", lambda r=record: self._detail(r))
        ):
            ui.label(str(record.get("kind"))).classes("dg-tkind")
            ui.label(str(record.get("name")))
            if record.get("summary") and record.get("summary") != record.get("name"):
                ui.label(f"— {record['summary']}").classes("dg-sub")
            if record.get("replay"):
                ui.label("replay").classes("dg-pill")
            if record.get("error"):
                ui.label(str(record["error"])[:80]).classes("dg-terr")
            meta = [_duration(record) if record.get("end") else "running"]
            if record.get("model"):
                meta.append(str(record["model"]))
            if record.get("tokens_in") or record.get("tokens_out"):
                meta.append(f"{record.get('tokens_in') or 0}→{record.get('tokens_out') or 0} tok")
            if record.get("cost_usd"):
                meta.append(f"${record['cost_usd']:.4f}")
            ui.label(" · ".join(m for m in meta if m)).classes("dg-tmeta")
            if url:
                ui.link("View in Langfuse", url, new_tab=True).classes("text-xs").on(
                    "click.stop", lambda: None
                )

    def _detail(self, record: dict[str, Any]) -> None:
        self.detail = record
        self.detail_body.refresh()
        self.dialog.open()

    @ui.refreshable_method
    def detail_body(self) -> None:
        record = self.detail
        ui.label(f"{record.get('kind')} · {record.get('name')}").classes("font-semibold")
        for part in ("input", "output", "error", "attrs"):
            if record.get(part) not in (None, {}, ""):
                ui.label(part).classes("dg-sub")
                text = json.dumps(record[part], indent=2, ensure_ascii=False, default=str)
                ui.code(text[:20000], language="json").classes("w-full")


def activity_pane(services: Services, project: str | None) -> ActivityPane:
    """Add the pane to the page being built."""
    pane = ActivityPane(services, project)
    pane.build()
    return pane
