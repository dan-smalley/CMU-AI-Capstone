"""The stage board (spec §10.2): one row per project, with its step, roadmap stage, the gate it
waits at and each blocker as a link to its card.

Built only from `Services.list_projects`, the same data as `GET /api/projects`; no LLM call and
no graph access. It redraws on a timer, so a project that moves on shows up without a reload.
"""

from __future__ import annotations

from typing import Any

from nicegui import run, ui

from dogg.api.service import Services
from dogg.ledger import gate_name

POLL_SECONDS = 10.0

# Spec §2.2.
STEP_NAMES = {
    1: "Propose idea",
    2: "Prior art",
    3: "Architecture and feasibility",
    4: "Name, collisions, domain",
    5: "Design reference",
    6: "Implementation plan",
    7: "Spec",
    8: "Roadmap and per-stage plans",
    9: "Build",
    10: "Pre-PR review",
    11: "PR and AI review",
    12: "Address review",
    13: "Merge",
}

BOARD_STYLE = """
.dg-board { max-width: 64rem; }
.dg-board-table { display: grid; grid-template-columns: minmax(8rem, 1fr) minmax(10rem, 1.2fr)
  6rem minmax(9rem, 1fr) minmax(14rem, 2fr); width: 100%; background: var(--sheet);
  border: 1px solid var(--rule); border-radius: 6px; min-width: 48rem; }
.dg-board-scroll { width: 100%; overflow-x: auto; }
.dg-board-head, .dg-board-row > * { padding: 0.6rem 0.8rem;
  border-bottom: 1px solid var(--rule); }
.dg-board-row:last-child > * { border-bottom: none; }
.dg-board-head { font-weight: 600; font-size: 0.85rem; color: var(--muted); }
.dg-board-row { display: contents; }
.dg-blocker { display: block; font-size: 0.9rem; line-height: 1.35; margin-bottom: 0.3rem; }
.dg-blocker-kind { color: var(--muted); font-size: 0.78rem; margin-right: 0.35rem; }
"""

# What each blocker kind is called on the board.
KIND_LABELS = {
    "open_decision": "decision",
    "pending_approval": "approval",
    "unaddressed_thread": "thread",
    "pending_action": "action",
    "waiting_external": "waiting",
    "failed_run": "failed",
}


def step_label(project: dict[str, Any]) -> str:
    if project.get("finished"):
        return "Finished"
    step = project.get("step")
    name = STEP_NAMES.get(step) if isinstance(step, int) else None
    return f"Step {step}, {name}" if name else f"Step {step}"


def blocker_link(project: str, blocker: dict[str, Any]) -> str:
    """Where a blocker is dealt with: its decision card, the review page, or the inbox's gate
    panel, which holds the approvals, actions, failed runs and waits."""
    base = f"/projects/{project}"
    kind = blocker.get("kind")
    if kind == "open_decision":
        return f"{base}#card-{blocker['ref']}"
    if kind == "unaddressed_thread":
        return f"{base}/review"
    return f"{base}#gate"


class BoardPage:
    # Where a "New" button leads. Steps 1-7, which start a project from an idea, are not built
    # (S15), so dogg serves no such page and the board shows no button; a deployment that
    # serves one (the demo's stand-in) sets this.
    new_project_url: str | None = None

    def __init__(self, services: Services) -> None:
        self.services = services
        self.projects: list[dict[str, Any]] = []
        self.error: str | None = None
        self.loaded = False
        self.drawn: tuple[list[dict[str, Any]], str | None] | None = None  # what rows() shows
        self._reads = 0  # numbers each read, so an older one that finishes late is dropped

    async def load(self) -> bool:
        """Read the projects; False when a newer read started meanwhile (this one is dropped)."""
        self._reads += 1
        read = self._reads
        try:
            projects = await run.io_bound(self.services.list_projects) or []
            error = None
        except Exception as exc:  # shown on the board; the next poll tries again
            projects, error = self.projects, f"Could not read the projects: {exc}"
        if read != self._reads:
            return False
        self.projects, self.error = projects, error
        return True

    async def poll(self) -> None:
        if not await self.load():
            return
        self.loaded = True
        # A redraw replaces every link, which drops a focused one; skip it when the board
        # already shows this.
        if (self.projects, self.error) != self.drawn:
            self.drawn = (self.projects, self.error)
            self.rows.refresh()

    def build(self) -> None:
        from dogg.ui.inbox import theme

        theme(BOARD_STYLE)
        with ui.column().classes("dg-page dg-board gap-3").mark("board"):
            with ui.row().classes("w-full items-end justify-between"):
                with ui.column().classes("gap-0"):
                    ui.label("dogg.foo").classes("dg-title")
                    ui.label("Stage board").classes("dg-sub")
                with ui.row().classes("items-center gap-2"):
                    if self.new_project_url:
                        url = self.new_project_url
                        ui.button("New", icon="add", on_click=lambda: ui.navigate.to(url)) \
                            .props("unelevated no-caps").mark("new-project")  # fmt: skip
                    ui.button("Refresh", on_click=self.poll).props("flat no-caps")
            self.rows()
        # The first read runs once the page is up: an agent call holds the service lock, and a
        # page that waited for it before drawing would hit NiceGUI's page timeout.
        ui.timer(0.1, self.poll, once=True)
        ui.timer(POLL_SECONDS, self.poll)

    @ui.refreshable_method
    def rows(self) -> None:
        if not self.loaded:
            ui.label("Reading the projects…").classes("dg-busy").mark("board-loading")
            return
        if self.error:
            ui.label(self.error).classes("dg-err")
        if not self.projects:
            if not self.error:
                ui.label("No projects yet. Add one with `dogg project add <path>`.")
            return
        with (
            ui.element("div").classes("dg-board-scroll"),
            ui.element("div").classes("dg-board-table"),
        ):
            for head in ("Project", "Step", "Stage", "Waiting at", "Blockers"):
                ui.label(head).classes("dg-board-head")
            for project in self.projects:
                self._row(project)

    def _row(self, project: dict[str, Any]) -> None:
        pid = project["id"]
        with ui.element("div").classes("dg-board-row").mark(f"row:{pid}"):
            with ui.element("div"):
                ui.link(pid, f"/projects/{pid}").classes("font-medium").mark(f"project:{pid}")
            ui.label(step_label(project))
            stage = project.get("roadmap_stage")
            ui.label(str(stage) if stage is not None else "—")
            gate = project.get("at_gate")
            ui.label(gate_name(gate) if gate else "—")
            with ui.element("div"):
                blockers = project.get("blockers") or []
                if not blockers:
                    ui.label("None").classes("dg-sub")
                for blocker in blockers:
                    with ui.element("div").classes("dg-blocker"):
                        kind = KIND_LABELS.get(blocker.get("kind", ""), blocker.get("kind", ""))
                        ui.label(kind).classes("dg-blocker-kind inline")
                        ui.link(_blocker_text(blocker), blocker_link(pid, blocker)).mark(
                            f"blocker:{pid}:{blocker['ref']}"
                        )


def _blocker_text(blocker: dict[str, Any]) -> str:
    if blocker.get("kind") == "open_decision":
        return f"{blocker['ref']}: {blocker.get('summary', '')}"
    return str(blocker.get("summary") or blocker["ref"])


def register_pages(services: Services) -> None:
    """The board at `/` and `/board`."""

    def board() -> None:
        from dogg.ui.activity import activity_pane

        BoardPage(services).build()
        activity_pane(services, None)

    ui.page("/")(board)
    ui.page("/board")(board)
