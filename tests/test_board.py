"""The stage board (spec §10.2): one row per project, built only from `GET /api/projects`."""

from __future__ import annotations

import asyncio
import os
import re
import sys
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from nicegui import core, run, ui
from nicegui.testing.general import nicegui_reset_globals, prepare_simulation
from nicegui.testing.user import User

from dogg.api.service import Services
from dogg.ui.board import BoardPage, blocker_link, step_label
from tests.support import clone_sample

# Polls 0.05 s apart: up to 20 s for a read through the service (as in test_inbox.py).
SERVICE_WAIT = 400

PLAN = "trailpost-implementation-plan.md"


@pytest.fixture
def services(tmp_path: Path) -> Services:
    services = Services(tmp_path / "state")
    repo = clone_sample(tmp_path / "sample")
    services.add_project(repo, step=6)  # waits before the spec: A1, P1, S13 and the plan
    return services


async def _user(services: Services) -> AsyncIterator[User]:
    from dogg.ui.inbox import register_pages

    with nicegui_reset_globals():
        os.environ["NICEGUI_USER_SIMULATION"] = "true"
        try:
            register_pages(services)
            prepare_simulation()
            ui.run(storage_secret="test")
            async with (
                core.app.router.lifespan_context(core.app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(core.app), base_url="http://test"
                ) as client,
            ):
                yield User(client)
        finally:
            os.environ.pop("NICEGUI_USER_SIMULATION", None)


@pytest_asyncio.fixture
async def user(services: Services) -> AsyncIterator[User]:
    async for each in _user(services):
        yield each


def _href(user: User, marker: str) -> str:
    (element,) = user.find(marker=marker).elements
    return str(element.props["href"])


async def test_the_board_is_the_home_page(user: User) -> None:
    await user.open("/")
    await user.should_see(marker="board")
    await user.should_see(marker="row:sample", retries=SERVICE_WAIT)
    await user.should_see("Step 6, Implementation plan")
    await user.should_see("Spec Gate (G2)")
    assert _href(user, "project:sample") == "/projects/sample"


async def test_each_blocker_links_to_its_card(user: User) -> None:
    await user.open("/")
    await user.should_see(marker="blocker:sample:A1", retries=SERVICE_WAIT)
    assert _href(user, "blocker:sample:A1") == "/projects/sample#card-A1"
    assert _href(user, f"blocker:sample:{PLAN}") == "/projects/sample#gate"


async def test_the_board_has_no_new_button_by_default(user: User) -> None:
    await user.open("/")
    await user.should_see(marker="row:sample", retries=SERVICE_WAIT)
    await user.should_not_see(marker="new-project")


async def test_a_new_project_url_adds_a_new_button(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The class the page uses now: resetting NiceGUI's globals can import the module afresh,
    # leaving this file's BoardPage a stale copy.
    monkeypatch.setattr(sys.modules["dogg.ui.board"].BoardPage, "new_project_url", "/new")
    await user.open("/")
    await user.should_see(marker="new-project")


async def test_the_board_with_no_projects(tmp_path: Path) -> None:
    async for user in _user(Services(tmp_path / "state")):
        await user.open("/board")
        await user.should_see("No projects yet", retries=SERVICE_WAIT)


async def test_the_inbox_links_back_to_the_board(user: User) -> None:
    await user.open("/projects/sample")
    await user.should_see(marker="board-link")
    assert _href(user, "board-link") == "/"


async def test_a_card_has_the_anchor_the_board_links_to(user: User) -> None:
    await user.open("/projects/sample")
    await user.should_see(marker="card:A1")
    (card,) = user.find(marker="card:A1").elements
    assert card.props["id"] == "card-A1"
    (gate,) = user.find(marker="gate").elements
    assert gate.props["id"] == "gate"


def test_blocker_links_by_kind() -> None:
    def link(kind: str, ref: str) -> str:
        return blocker_link("p", {"kind": kind, "ref": ref, "summary": ""})

    assert link("open_decision", "S4") == "/projects/p#card-S4"
    assert link("pending_approval", "docs/plan.md") == "/projects/p#gate"
    assert link("unaddressed_thread", "t1") == "/projects/p/review"
    assert link("pending_action", "a1") == "/projects/p#gate"
    assert link("failed_run", "build:1") == "/projects/p#gate"
    assert link("waiting_external", "merged") == "/projects/p#gate"


def test_step_labels() -> None:
    assert step_label({"step": 9, "finished": False}) == "Step 9, Build"
    assert step_label({"step": 13, "finished": True}) == "Finished"
    assert step_label({"step": 99, "finished": False}) == "Step 99"


def test_the_board_calls_services_only() -> None:
    text = (Path(__file__).resolve().parents[1] / "src/dogg/ui/board.py").read_text()
    assert "dogg.graph" not in text
    assert not re.findall(r"from dogg\.(agents|backends|gitops)", text)


async def test_the_board_draws_while_the_service_is_busy(
    services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An agent call holding the service lock: the page draws first, then fills in.
    release = threading.Event()
    real = services.list_projects

    def held() -> list[dict[str, Any]]:
        release.wait(10)
        return real()

    monkeypatch.setattr(services, "list_projects", held)
    async for user in _user(services):
        await user.open("/")
        await user.should_see(marker="board-loading")
        release.set()
        await user.should_see(marker="row:sample", retries=SERVICE_WAIT)


async def test_a_poll_with_no_change_keeps_the_rows(services: Services) -> None:
    page = BoardPage(services)
    redraws = 0

    class Rows:
        def refresh(self) -> None:
            nonlocal redraws
            redraws += 1

    page.__dict__["rows"] = Rows()
    await page.poll()
    await page.poll()
    assert redraws == 1


async def test_an_older_read_that_finishes_last_is_dropped(
    services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = BoardPage(services)
    page.__dict__["rows"] = type("Rows", (), {"refresh": lambda self: None})()
    first_started, release_first = asyncio.Event(), asyncio.Event()
    answers = iter([[{"id": "old"}], [{"id": "new"}]])

    async def io_bound(fn: Any) -> Any:
        answer = next(answers)
        if answer == [{"id": "old"}]:
            first_started.set()
            await release_first.wait()
        return answer

    monkeypatch.setattr(run, "io_bound", io_bound)
    slow = asyncio.create_task(page.poll())
    await first_started.wait()
    await page.poll()
    release_first.set()
    await slow
    assert page.projects == [{"id": "new"}]
    assert page.drawn == ([{"id": "new"}], None)
