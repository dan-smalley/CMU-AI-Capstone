"""Task 4.5: the discussion panel on an inbox card and on a triage row (spec §10.2)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest_asyncio
from nicegui import core, ui
from nicegui.testing.general import nicegui_reset_globals, prepare_simulation
from nicegui.testing.user import User

from dogg.agents.decision import DecisionContext
from dogg.api.service import Services
from dogg.discussions import decision_turn, thread_turn
from dogg.models import ReviewThread, TriageProposal
from tests.test_discussions import DISMISSAL, PUSHBACK, REVISED, SUMMARY, THREAD_SUMMARY, _write
from tests.test_inbox_drafts import Rig as InboxRig
from tests.test_inbox_drafts import _drafted
from tests.test_review_gate import Rig as ReviewRig
from tests.test_review_gate import tid

SERVICE_WAIT = 400  # polls 0.05 s apart: up to 20 s for a service call (see test_inbox.py)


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
async def inbox(tmp_path: Path) -> AsyncIterator[tuple[User, InboxRig]]:
    rig = InboxRig(tmp_path)
    async for user in _user(rig.services):
        yield user, rig


@pytest_asyncio.fixture
async def review(triaged_template: Path, tmp_path: Path) -> AsyncIterator[tuple[User, ReviewRig]]:
    rig = ReviewRig.from_template(triaged_template, tmp_path)
    async for user in _user(rig.services):
        yield user, rig
    with rig.services._lock:
        rig.close()


def _send(user: User, item: str, text: str) -> None:
    user.find(marker=f"discuss-input:{item}").type(text)
    user.find(marker=f"discuss-send:{item}").click()


async def test_the_panel_on_an_inbox_card_revises_the_draft(
    inbox: tuple[User, InboxRig],
) -> None:
    user, rig = inbox
    await _drafted(user, rig)
    draft = rig.services.drafts("sample")[0]
    ctx = DecisionContext(project="sample", backends=[], ledger=rig.services.ledger)
    output = {"reply": "You're right; push wins.", "summary": SUMMARY, "revised": REVISED}
    _write(rig.fixtures, decision_turn(ctx, draft, [], PUSHBACK), {"output": output})
    await user.should_see(marker="discuss:S15")
    _send(user, "S15", PUSHBACK)
    await user.should_see(marker="revised:S15", retries=SERVICE_WAIT)
    await user.should_see("You're right; push wins.")
    await user.should_see(marker="discuss-message:S15:1")
    (after,) = rig.services.drafts("sample")
    assert after.recommendation == "b"


async def test_the_panel_on_a_triage_row_makes_needs_you_acceptable(
    review: tuple[User, ReviewRig],
) -> None:
    user, rig = review
    thread_id = tid(6)
    row: dict[str, Any] = {r["thread"]["id"]: r for r in rig.services.threads("sample")}[thread_id]
    ctx = rig.context(rig.record, rig.services.ledger)
    thread = ReviewThread.model_validate(row["thread"])
    proposal = TriageProposal.model_validate(row["proposal"])
    message = "This is validated upstream; dismiss it."
    output = {"reply": "Agreed.", "summary": THREAD_SUMMARY, "revised": DISMISSAL}
    _write(rig.replay, thread_turn(ctx, thread, proposal, [], message), {"output": output})
    await user.open("/projects/sample/review")
    await user.should_see(marker=f"row:{thread_id}")
    await user.should_not_see(marker=f"accept:{thread_id}")
    _send(user, thread_id, message)
    await user.should_see(marker=f"revised:{thread_id}", retries=SERVICE_WAIT)
    await user.should_see(marker=f"accept:{thread_id}")
    await user.should_see(marker=f"summary:{thread_id}")
