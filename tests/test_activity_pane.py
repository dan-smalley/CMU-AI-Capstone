"""The activity pane on each page (S39)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import cast

import pytest_asyncio
from nicegui import ui
from nicegui.testing.user import User

from dogg import tracing
from dogg.api.service import Services
from tests.test_board import SERVICE_WAIT, _user, services  # noqa: F401  (fixture)


@pytest_asyncio.fixture
async def user(services: Services) -> AsyncIterator[User]:  # noqa: F811
    async for each in _user(services):
        yield each


def _classes(user: User, marker: str) -> list[str]:
    (element,) = user.find(marker=marker).elements
    return list(element.classes)


async def _until(check: object, tries: int = 40) -> None:
    for _ in range(tries):
        if check():  # type: ignore[operator]
            return
        await asyncio.sleep(0.1)
    raise AssertionError("condition never held")


async def test_pane_is_on_board_inbox_and_review(user: User) -> None:
    for path in ("/", "/projects/sample", "/projects/sample/review"):
        await user.open(path)
        await user.should_see(marker="activity", retries=SERVICE_WAIT)


async def test_triage_span_lights_triage_block(user: User) -> None:
    await user.open("/")
    await user.should_see(marker="activity")
    opened = tracing.start_span(
        "llm", "triage:replay", "sample", summary="Triage thread 2", attrs={"role": "triage"}
    )
    try:
        await user.should_see("Triage thread 2")
        await _until(lambda: "dg-blk-active" in _classes(user, "blk-triage"))
    finally:
        tracing.finish_span(opened)
    await _until(lambda: "dg-blk-recent" in _classes(user, "blk-triage"))


async def test_langfuse_block_off_without_sink(user: User) -> None:
    tracing.configure(None, None)
    await user.open("/")
    await user.should_see(marker="activity")
    await _until(lambda: "dg-blk-off" in _classes(user, "blk-langfuse"))


async def test_trace_tab_shows_tree_and_folds_bookkeeping(user: User, services: Services) -> None:  # noqa: F811
    now = datetime.now(UTC).isoformat()

    def rec(kind: str, name: str, span_id: str, parent: str | None) -> dict[str, object]:
        return {
            "trace_id": "t1",
            "span_id": span_id,
            "parent_id": parent,
            "kind": kind,
            "name": name,
            "project": "sample",
            "start": now,
            "end": now,
            "summary": None,
            "replay": False,
            "attrs": {},
        }

    records = [
        rec("action", "sample · step 6 · start", "a", None),
        rec("node", "route", "r", "a"),
        rec("node", "triage", "n", "a"),
        rec("node", "wait_at_gate", "w", None),  # an old per-node root: folded too
    ]
    traces = services.state / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    day = datetime.now(UTC).date()
    (traces / f"{day:%Y-%m-%d}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    await user.open("/projects/sample")
    await user.should_see(marker="activity", retries=SERVICE_WAIT)
    user.find(marker="activity-trace").click()
    await user.should_see("sample · step 6 · start")
    await user.should_see("bookkeeping (1)")
    await user.should_not_see("route")
    await user.should_not_see("wait_at_gate")


async def test_trace_detail_survives_the_refresh(user: User, services: Services) -> None:  # noqa: F811
    """I1: the 2 s Trace refresh must not close a dialog the viewer opened."""
    now = datetime.now(UTC).isoformat()
    record = {
        "trace_id": "t9",
        "span_id": "a9",
        "parent_id": None,
        "kind": "action",
        "name": "sample · step 6 · detail",
        "project": "sample",
        "start": now,
        "end": now,
        "summary": None,
        "replay": False,
        "attrs": {},
        "input": {"answer": "kept open"},
    }
    traces = services.state / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    day = datetime.now(UTC).date()
    (traces / f"{day:%Y-%m-%d}.jsonl").write_text(json.dumps(record) + "\n")
    await user.open("/projects/sample")
    await user.should_see(marker="activity", retries=SERVICE_WAIT)
    user.find(marker="activity-trace").click()
    await user.should_see("sample · step 6 · detail")
    _click_row(user, "trow:a9")
    (found,) = user.find(marker="trace-dialog").elements
    dialog = cast(ui.dialog, found)
    await _until(lambda: dialog.value is True)
    later = {**record, "span_id": "b9", "trace_id": "t10", "name": "sample · step 6 · later"}
    with (traces / f"{day:%Y-%m-%d}.jsonl").open("a") as out:
        out.write(json.dumps(later) + "\n")  # forces the Trace tab to redraw
    await user.should_see("sample · step 6 · later", retries=60)
    assert dialog.value is True
    assert user.find(marker="trace-detail").elements


def _click_row(user: User, marker: str) -> None:
    """Fire a trace row's click handler. The row listens for `click.stop` (so a click doesn't
    also fold its tree), which the simulated user's click does not dispatch."""
    from nicegui import events

    (row,) = user.find(marker=marker).elements
    assert user.client
    with user.client:
        for listener in row._event_listeners.values():
            if listener.type.startswith("click"):
                args = events.GenericEventArguments(sender=row, client=user.client, args=None)
                events.handle_event(listener.handler, args)


async def test_inbox_loads_while_a_step_holds_the_lock(user: User, services: Services) -> None:  # noqa: F811
    """I2: a page opened during a paced step waits for the lock instead of timing out."""
    import threading

    held = threading.Event()

    def hold() -> None:
        with services._lock:
            held.set()
            threading.Event().wait(4.0)

    threading.Thread(target=hold, daemon=True).start()
    held.wait()
    await user.open("/projects/sample")
    await user.should_see(marker="activity", retries=SERVICE_WAIT)
