"""The discussion panel (spec §10.2), one per inbox card and per triage row.

The user pushes back and the item's own agent replies; a reply can revise the item's proposal,
which the page then shows marked "revised in discussion". A turn holds the service lock while
the agent runs, so the panel says the page waits. What the user types, and the summary they
edit for the answer (S10), live in `Talk`s outside every refreshable, so a redraw keeps them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal

from nicegui import run, ui

from dogg.models import Discussion, discussion_id

Kind = Literal["decision", "thread"]


@dataclass
class Talk:
    """One item's unsent message and its summary as the user edits it."""

    text: str = ""
    open: bool = False
    busy: bool = False
    error: str | None = None
    summary: str = ""
    seeded: str | None = None  # the agent's summary the field was last filled from


class Discussions:
    """The discussion panels of one page. `on_turn` re-reads the page after a turn."""

    def __init__(
        self,
        services: Any,
        project: str,
        expected: tuple[type[Exception], ...],
        on_turn: Callable[[], Awaitable[None]],
    ) -> None:
        self.services = services
        self.project = project
        self.expected = expected
        self.on_turn = on_turn
        self.saved: dict[str, Discussion] = {}
        self.talks: dict[str, Talk] = {}
        self.panels: dict[str, Any] = {}
        self.root: ui.element | None = None

    # --- Reading ---

    def read(self) -> dict[str, Discussion]:
        """Every saved discussion, by ID. Called off the event loop."""
        return {d.id: d for d in self.services.discussions(self.project)}

    def apply(self, saved: dict[str, Discussion]) -> None:
        self.saved = saved

    def get(self, kind: Kind, item: str) -> Discussion | None:
        return self.saved.get(discussion_id(kind, item))

    def key(self, kind: Kind, item: str) -> str:
        """What a card or row redraws on: the saved discussion."""
        found = self.get(kind, item)
        return found.model_dump_json() if found is not None else ""

    def talk(self, kind: Kind, item: str) -> Talk:
        return self.talks.setdefault(discussion_id(kind, item), Talk())

    def summary(self, kind: Kind, item: str) -> str | None:
        """The summary to send with the answer: as the user left it, else the agent's."""
        found = self.get(kind, item)
        if found is None or not found.summary:
            return None
        talk = self.talk(kind, item)
        text = talk.summary.strip() if talk.seeded is not None else found.summary
        return text or None

    # --- Writing ---

    async def send(self, kind: Kind, item: str, noun: str) -> None:
        talk = self.talk(kind, item)
        sent = talk.text
        text = sent.strip()
        if not text:
            ui.notify("Write a message first.", type="warning")
            return
        if talk.busy:
            return
        talk.busy, talk.error = True, None
        self._refresh(kind, item)
        try:
            result = await run.io_bound(
                partial(self.services.discuss, self.project, kind, item, text)
            )
        except self.expected as exc:
            result = None
            talk.error = str(exc)
        finally:
            talk.busy = False
        if result is not None and result.error:
            talk.error = result.error
        elif result is not None:
            if talk.text == sent:  # anything typed while the agent replied stays
                talk.text = ""
            if result.discussion is not None:
                self.saved[result.discussion.id] = result.discussion
            if result.revised:
                ui.notify(f"The agent revised the {noun}.", type="positive")
            elif result.step_limit:
                ui.notify("The agent ran out of steps; nothing changed.", type="warning")
        self._refresh(kind, item)
        await self.on_turn()

    def _refresh(self, kind: Kind, item: str) -> None:
        panel = self.panels.get(discussion_id(kind, item))
        if panel is not None:
            panel.refresh()

    async def _steady(self, work: Awaitable[None]) -> None:
        """Run in the page's own slot: the button that started it may be redrawn away."""
        if self.root is None:
            await work
            return
        with self.root:
            await work

    # --- Drawing ---

    def panel(self, kind: Kind, item: str, *, noun: str, waits: str) -> None:
        """The panel for one item. `noun` names what a revision changes ("draft",
        "proposal"); `waits` names the page that waits during a turn."""

        def draw() -> None:  # a refreshable needs a named function, not a partial
            self._draw(kind, item, noun, waits)

        refreshable = ui.refreshable(draw)
        self.panels[discussion_id(kind, item)] = refreshable
        refreshable()

    def _draw(self, kind: Kind, item: str, noun: str, waits: str) -> None:
        talk = self.talk(kind, item)
        found = self.get(kind, item)
        messages = found.messages if found is not None else []
        title = f"Discuss ({len(messages)} messages)" if messages else "Discuss with the agent"
        if found is not None and found.flags:
            title += ": text aimed at an agent"  # seen while the panel is closed
        with ui.expansion(title).bind_value(talk, "open").classes("w-full dg-sub mt-1") \
                .mark(f"discuss:{item}"):  # fmt: skip
            for index, message in enumerate(messages):
                who = "You" if message.role == "user" else "Agent"
                with ui.column().classes("gap-0 w-full mt-1"):
                    ui.label(who).classes("dg-meta font-semibold")
                    ui.label(message.text).classes("dg-reason").mark(
                        f"discuss-message:{item}:{index}"
                    )
                    if message.revised:
                        ui.label(f"Revised the {noun}.").classes("dg-meta")
            if found is not None and found.flags:
                ui.label(
                    "Text in this discussion looks aimed at an agent: "
                    f"{', '.join(found.flags)}. Weigh the replies and the summary with that "
                    "in mind."
                ).classes("dg-warn").mark(f"discuss-flags:{item}")
            if talk.busy:
                ui.label(f"The agent is replying. The {waits} waits until it does.").classes(
                    "dg-busy mt-1"
                ).mark(f"discuss-busy:{item}")
            if talk.error:
                ui.label(talk.error).classes("dg-err mt-1").mark(f"discuss-error:{item}")
            ui.textarea("Your message").bind_value(talk, "text").props(
                "outlined dense autogrow"
            ).classes("w-full mt-1").mark(f"discuss-input:{item}")
            send = (
                ui.button("Send", on_click=lambda: self._steady(self.send(kind, item, noun)))
                .props("no-caps dense")
                .classes("self-start mt-1 px-3")
            )
            send.mark(f"discuss-send:{item}")
            send.set_enabled(not talk.busy)

    def summary_field(self, kind: Kind, item: str, *, where: str, show: bool = True) -> None:
        """The agent's summary, for the user to edit before answering (S10). Refilled when
        the agent writes a new one; what the user typed stays until then."""
        found = self.get(kind, item)
        if not show or found is None or not found.summary:
            return
        talk = self.talk(kind, item)
        if talk.seeded != found.summary:
            talk.summary, talk.seeded = found.summary, found.summary
        ui.textarea(f"Discussion summary ({where})").bind_value(talk, "summary").props(
            "dense outlined autogrow"
        ).classes("w-full mt-1").mark(f"summary:{item}")
