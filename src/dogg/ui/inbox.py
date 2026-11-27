"""The decision inbox (spec §10.2): open decisions by gate, answered by card or by shorthand.

The page calls `Services` and nothing else, never the graph (spec §10). What the user has typed
lives in `Draft`s and in the shorthand box's own state, outside every refreshable, so a poller
redraw never drops a half-typed answer. Each card is its own refreshable; the page redraws its
layout only when the set of open decisions or the gate it waits at changes.

The review threads have their own page, `dogg.ui.triage`, linked from a merge gate.

When a decision role is configured, a "Draft a decision" form runs the decision agent (S33).
Its drafts and clarifying questions (S19) wait in the proposed section, where a draft is added
to its doc (after a diff preview) or discarded. The agent holds the service lock while it runs,
so the page says so and every other read waits.

Each open card and each draft has a discussion panel (`dogg.ui.discussion`). A turn that
revises a draft replaces its options, marked "revised in discussion"; the summary the agent
keeps is offered on the card for the user to edit, and goes in the `Record` commit (S10).
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from fnmatch import fnmatch
from functools import partial
from typing import Any

from nicegui import run, ui
from pydantic import ValidationError

from dogg.agents.decision import DraftRequest
from dogg.api.service import DraftResult, PendingClarification, ServiceError, Services
from dogg.conventions.discovery import DOC_KINDS, DiscoveryError
from dogg.executors.boundary import CHECK_PURPOSES
from dogg.gitops import GitError
from dogg.ledger import LedgerError, gate_matches, gate_name, gate_title
from dogg.models import (
    ActionAnswer,
    ApprovalAnswer,
    Decision,
    DecisionAnswer,
    GateAnswer,
)
from dogg.ui.board import STEP_NAMES
from dogg.ui.discussion import Discussions

POLL_SECONDS = 15.0
PAGE_TIMEOUT = 300.0  # seconds a page may wait for a step (live or paced) to finish
UNGATED = "Not tied to a gate"
_FIXED_GATES = ("before:design", "before:spec", "before:roadmap")
_STEP = re.compile(r"step:(\d+)\Z")


def gate_number(key: str) -> str | None:
    """The gate's number in the workflow (spec §2.2): G1 before design up to G5 before merge."""
    fixed = {"before:design": "G1", "before:spec": "G2", "before:roadmap": "G3"}
    if key in fixed:
        return fixed[key]
    if key.startswith("before:stage:"):
        return "G4"
    if key.startswith("before:merge:"):
        return "G5"
    return None


# What a decision is called after the doc it lives in (spec §2.2's doc kinds): "Spec 1 (S1)".
_DOC_NAMES = {
    "idea": "Idea",
    "research": "Prior art",
    "architecture": "Feasibility",
    "naming": "Naming",
    "design_reference": "Design",
    "plan": "Plan",
    "proposal": "Proposal",
    "spec": "Spec",
    "roadmap": "Roadmap",
    "stage_plan": "Stage plan",
}


def _doc_kind(path: str) -> str | None:
    for kind, (_, patterns) in DOC_KINDS.items():
        for pattern in patterns:
            if fnmatch(path, pattern) or fnmatch(path, pattern.replace("**/", "")):
                return kind
    return None


def decision_name(decision: Decision) -> str:
    """The decision's full name and its shorthand ID, e.g. "Spec 1 (S1)" or "Design 3 (A3)"."""
    family = _DOC_NAMES.get(_doc_kind(decision.source.path) or "", "Decision")
    number = re.sub(r"\D", "", decision.id)
    return f"{family} {number} ({decision.id})" if number else decision.id


def gate_heading(key: str) -> str:
    """ "Spec Gate (G2)"; a key that is no gate keeps its title."""
    return gate_name(key) if gate_number(key) else gate_title(key)


def next_label(gate: str) -> str:
    """The button that moves on: "Continue to Merge (Step 13)", "Continue to Spec Gate (G2)"."""
    step = _STEP.match(gate)
    if step:
        number = int(step[1])
        name = STEP_NAMES.get(number)
        return f"Continue to {name} (Step {number})" if name else f"Continue to Step {number}"
    return f"Continue to {gate_heading(gate)}"


# What each gate is for, shown at the top of its box (spec §2.2).
_GATE_PURPOSE: dict[str, str] = {
    "G1": (
        "The research is done. Before any design is drawn, settle what we're building, "
        "against whom, on what platform and under what name. The design reference and the "
        "implementation plan are written from these answers."
    ),
    "G2": (
        "The design reference and the implementation plan are written. Before the spec is "
        "written from them, settle what they left open and sign off on the plan. The spec turns "
        "these answers into the data model, interfaces and stage table the build works from, so "
        "changing one later means rewriting parts of the spec."
    ),
    "G3": (
        "The spec is written. Before the roadmap and the per-stage plans are drawn from it, "
        "settle what is due before the roadmap and sign off on the spec."
    ),
    "G4": (
        "The next stage is about to be built. Settle what this stage depends on and sign off "
        "on its plan: the build agents work from the plan's tasks as written."
    ),
    "G5": (
        "The stage's pull request is reviewed. Before it can merge, every review thread needs "
        "an answer (fixed, deferred or dismissed) and the decisions due before merge are "
        "settled. Merging stays with you; dogg never merges."
    ),
}
NO_GATE = "none"  # the draft form's "no gate" choice; a select needs a real key for it
MAX_CRITERIA = 6
# The board links to `#card-<id>` and `#gate`. The page draws after the browser's own jump to
# the anchor, so look for the element until it appears (up to 5 s) and scroll to it then.
SCROLL_TO_ANCHOR = """<script>
(() => {
  const id = decodeURIComponent(location.hash.slice(1));
  if (!id) return;
  let tries = 0;
  const look = () => {
    const el = document.getElementById(id);
    if (el) el.scrollIntoView({block: "start"});
    else if (++tries < 50) setTimeout(look, 100);
  };
  look();
})();
</script>"""

# What a request can fail with and still leave the project as it was; shown, never raised.
_EXPECTED = (ServiceError, LedgerError, GitError, DiscoveryError)

# One dark theme, no toggle. Quasar's own colors (buttons, inputs, menus, dialogs) come from
# COLORS; the page's own from the CSS variables below, which use the same values.
COLORS = {
    "primary": "#5B8FDB",
    "negative": "#E07A7A",
    "warning": "#E0B062",
    "positive": "#6BC08B",
    "dark": "#1A2028",
    "dark_page": "#12161B",
}

STYLE = """
:root {
  --paper: #12161B; --sheet: #1A2028; --ink: #DDE3EA; --muted: #8C99A8;
  --rule: #2E3742; --blue: #7AA7E8; --amber: #E0B062; --amber-bg: #2B2314;
  --amber-rule: #5C4A24; --green: #6BC08B; --red: #E07A7A;
}
body, body.body--dark { background: var(--paper); color: var(--ink);
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
.dg-page { max-width: 46rem; margin: 0 auto; padding: 1.5rem 1rem 4rem; width: 100%; }
.dg-layout { display: flex; align-items: flex-start; gap: 1.5rem; max-width: 76rem;
  margin: 0 auto; padding: 1.5rem 1rem 4rem; width: 100%; }
.dg-main { flex: 1 1 auto; min-width: 0; max-width: 46rem; }
.dg-aside { flex: 0 0 26rem; position: sticky; top: 1rem; max-height: calc(100vh - 2rem);
  overflow-y: auto; }
.dg-aside-title { color: var(--muted); font-size: 0.78rem; font-weight: 600;
  letter-spacing: 0.06em; text-transform: uppercase; }
@media (max-width: 64rem) {
  .dg-layout { flex-direction: column; align-items: stretch; }
  .dg-main { max-width: none; }
  .dg-aside { flex: none; position: static; max-height: none; width: 100%; }
}
.dg-serif { font-family: Charter, "Iowan Old Style", Georgia, serif; }
.dg-title { font-size: 1.6rem; line-height: 1.2; font-weight: 600; }
.dg-sub { color: var(--muted); font-size: 0.9rem; }
.dg-panel { background: var(--sheet); border: 1px solid var(--rule); border-radius: 6px;
  padding: 1rem 1.1rem; width: 100%; }
.dg-waiting { border-left: 4px solid var(--blue); }
.dg-preview { background: var(--paper); border: 1px solid var(--rule); border-radius: 4px;
  padding: 0.5rem 0.65rem; }
.dg-gate { font-size: 1.05rem; font-weight: 600; margin-top: 1.5rem; padding-bottom: 0.3rem;
  border-bottom: 1px solid var(--rule); width: 100%; }
.dg-gate small { color: var(--blue); font-weight: 500; margin-left: 0.5rem; }
.dg-entry { display: grid; grid-template-columns: 4.2rem 1fr; gap: 0 0.9rem; width: 100%;
  padding: 1.1rem 0; border-bottom: 1px solid var(--rule); }
.dg-id { font-family: Charter, Georgia, serif; font-size: 1.7rem; line-height: 1.1;
  color: var(--blue); text-align: right; font-variant-numeric: tabular-nums; }
.dg-question { font-family: Charter, "Iowan Old Style", Georgia, serif; font-size: 1.12rem;
  line-height: 1.45; }
.dg-meta { color: var(--muted); font-size: 0.82rem; margin-top: 0.2rem; }
.dg-option { border: 1px solid var(--rule); border-radius: 5px; padding: 0.5rem 0.7rem;
  margin-top: 0.45rem; cursor: pointer; width: 100%; background: var(--sheet); }
.dg-option:hover { border-color: var(--blue); }
.dg-option:focus-visible { outline: 2px solid var(--blue); outline-offset: 2px; }
.dg-option.dg-chosen { border-color: var(--blue); box-shadow: inset 3px 0 0 var(--blue); }
.dg-option-label { font-weight: 500; }
.dg-rec { color: var(--blue); font-size: 0.8rem; font-weight: 600; margin-left: 0.4rem; }
.dg-ram { color: var(--muted); font-size: 0.88rem; margin-top: 0.15rem; }
.dg-warn { background: var(--amber-bg); color: var(--amber); border-radius: 5px;
  padding: 0.45rem 0.7rem; font-size: 0.88rem; margin-top: 0.5rem; width: 100%; }
.dg-ok { color: var(--green); font-weight: 600; }
.dg-err { color: var(--red); }
.dg-commit { font-family: ui-monospace, Menlo, monospace; font-size: 0.82rem; }
.dg-draft { border-left: 3px dashed var(--blue); padding-left: 0.6rem; }
.dg-diff { font-family: ui-monospace, Menlo, monospace; font-size: 0.8rem; white-space: pre-wrap;
  word-break: break-word; background: var(--paper); border: 1px solid var(--rule);
  border-radius: 4px; padding: 0.5rem 0.65rem; max-height: 60vh; overflow: auto; width: 100%; }
.dg-busy { color: var(--blue); font-size: 0.9rem; }
.dg-scores { display: grid; column-gap: 0.5rem; row-gap: 0.15rem; align-items: baseline; }
.dg-scores-head { font-weight: 600; }
.dg-scores-n { text-align: center; font-variant-numeric: tabular-nums; }
a { color: var(--blue); }

/* A gate: a level crossing. Closed, its arm is down across the bottom; it is red until every
   blocker is cleared. Passed gates show as a green line. */
.dg-g { --g: #D9443F; position: relative; width: 100%; border: 2px solid var(--g);
  border-radius: 8px; background: var(--sheet); overflow: hidden; margin-top: 0.5rem;
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--g) 18%, transparent);
  transition: border-color .8s, box-shadow .8s; }
.dg-g.dg-open { --g: #3FAE6A; }
.dg-g-stripe { height: 12px; width: 100%;
  background: repeating-linear-gradient(-45deg, var(--g) 0 16px, #F1F1F1 16px 32px);
  transition: background .8s; }
.dg-g-crossing { height: 40px; width: 100%; border-top: 1px solid var(--rule); }
.dg-g-post { position: absolute; left: 5px; bottom: 0; width: 14px; height: 30px;
  background: #3A434F; border-radius: 3px 3px 0 0; z-index: 2; }
.dg-g-arm { position: absolute; left: 5px; bottom: 13px; height: 14px; width: calc(100% - 24px);
  border-radius: 4px; transform-origin: 7px 50%; z-index: 1;
  background: repeating-linear-gradient(-45deg, var(--g) 0 16px, #F1F1F1 16px 32px);
  transition: transform 1.8s cubic-bezier(.45,0,.25,1), background .8s; }
.dg-open .dg-g-arm { transform: rotate(-89deg); }
.dg-g-body { padding: 1rem 1.2rem 1.1rem 3rem; }
.dg-g-title { font-size: 1.35rem; font-weight: 700; letter-spacing: 0.01em; white-space: nowrap; }
.dg-g-key { font-family: ui-monospace, Menlo, monospace; font-size: 0.85rem; color: var(--muted);
  margin-left: 0.5rem; font-weight: 400; }
.dg-g-status { --g: #D9443F; font-size: 0.8rem; font-weight: 700; color: var(--g);
  border: 1px solid var(--g); border-radius: 999px; padding: 0.1rem 0.6rem; white-space: nowrap; }
.dg-g .dg-g-status { --g: inherit; }
.dg-g-passed { --g: #3FAE6A; border: 2px solid var(--g); border-radius: 8px;
  background: var(--sheet); padding: 0.6rem 1rem; width: 100%; }
.dg-g-passed .dg-g-status { --g: #3FAE6A; }
.dg-g-explain { font-size: 0.92rem; line-height: 1.5; }
.dg-g-explain b { font-weight: 600; }
.dg-entry-named { grid-template-columns: 1fr; }
.dg-ref { color: var(--blue); font-weight: 700; font-size: 0.9rem; letter-spacing: 0.01em; }
.dg-entry-closed { padding: 0.55rem 0; }
.dg-entry-closed .dg-id { font-size: 1.25rem; }
.dg-entry-closed .dg-question { font-size: 1rem; }
.dg-pick { color: var(--green); font-weight: 600; font-size: 0.9rem; }
.dg-agent { color: var(--blue); font-weight: 600; font-size: 0.9rem; }
.dg-g-group { color: var(--muted); font-size: 0.78rem; font-weight: 600; letter-spacing: 0.05em;
  text-transform: uppercase; margin-top: 1rem; padding-bottom: 0.25rem;
  border-bottom: 1px solid var(--rule); width: 100%; }
"""


def theme(css: str = "") -> None:
    """Style the page being built: the shared CSS, a page's own, and Quasar's colors."""
    ui.add_css(STYLE + css)
    ui.colors(**COLORS)


@dataclass
class Draft:
    """What the user has chosen or typed on one card, kept across redraws."""

    option: str | None = None
    write_in: str = ""
    note: str = ""


@dataclass
class ShorthandBox:
    text: str = ""
    parsed_text: str | None = None
    answers: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    seen: dict[str, str] = field(default_factory=dict)  # the option labels the preview showed
    expanded: bool = False  # the panel starts collapsed, so the gate leads the page


@dataclass
class DraftForm:
    """The "Draft a decision" form (S33), kept across redraws, and what the last run left."""

    question: str = ""
    criteria: str = ""  # one per line
    doc: str | None = None
    gate: str = NO_GATE
    busy: str | None = None  # what the agent is doing, while it runs
    error: str | None = None
    raw: str | None = None
    flags: list[str] = field(default_factory=list)
    expanded: bool = False  # the panel starts collapsed, so the gate leads the page


@dataclass
class AddPreview:
    """The dry run of adding a draft to its doc, shown in the dialog before anything commits."""

    draft_id: str
    id: str = ""  # the ID it will get, which may differ if the doc took the draft's
    diff: str = ""
    error: str | None = None
    revision: str = ""  # the draft as previewed; Add is refused if a discussion revised it


def gate_rank(gate: str | None, stages: list[str], at_gate: str | None) -> tuple[int, int, str]:
    """The waiting gate first, then the gates in workflow order, then decisions with no gate."""
    if gate is None:
        return (9, 0, "")
    if gate == at_gate:
        return (0, 0, gate)
    if gate in _FIXED_GATES:
        return (1, _FIXED_GATES.index(gate), gate)
    if gate.startswith("before:stage:"):
        stage = gate.removeprefix("before:stage:")
        return (2, stages.index(stage) if stage in stages else len(stages), gate)
    return (3, 0, gate)


def gate_choices(stages: list[str]) -> dict[str, str]:
    keys = [*_FIXED_GATES, *(f"before:stage:{s}" for s in stages or ["1"]), "before:merge:*"]
    return {
        key: "Before every merge" if key == "before:merge:*" else gate_title(key) for key in keys
    }


def describe_answer(decision: Decision) -> str:
    answer = decision.answer
    if answer is None:
        return "open"
    if answer.option is not None:
        return f"answered ({answer.option})"
    return f"answered: {answer.write_in}"


def describe_conflict(decision: Decision) -> str:
    """A conflicting decision's answer, with the chosen option's label when it has one."""
    answer = decision.answer
    if answer is None:
        return decision.status
    if answer.option is not None:
        label = next((o.label for o in decision.options if o.key == answer.option), "")
        return f"answered ({answer.option}) {label}".rstrip()
    return f"answered: {answer.write_in}"


def criteria_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


# Step 9 actions and the label on their approve button.
_BUILD_ACTIONS = {
    "start_task": "Start the build",
    "ack_boundary": "Acknowledge",
    "push": "Publish to the stage branch",
}
# The same actions at a decision gate, where a start is a fix run's (spec §8.3).
_GATE_ACTIONS = {**_BUILD_ACTIONS, "start_task": "Start the fix run"}
# What the page says while an approved action runs, by the action ID's kind prefix.
_WORKING = {
    "start_task": "Running the build agents. This can take several minutes.",
    "push": "Publishing to the stage branch, then the review runs. This can take a few minutes.",
    # After the last one the run is published and reviewed on its own (S41).
    "ack_boundary": (
        "Recording the acknowledgement. Once none are left, the run is published and reviewed, "
        "which can take a few minutes."
    ),
    "merge": "Merging the stage branch…",
}


# Shown once above a gate's boundary findings (spec §8.3).
BOUNDARY_ABOUT = (
    "Boundary checks flag changes in an agent's diff that reach past its task, such as new "
    "packages, CI files, secrets, network or shell calls and obfuscated code."
)
# A finding's preview line starts "Block, <check>:" or "Warn, <check>:" (`finding_actions`).
_FINDING_LINE = re.compile(r"^(?:Block|Warn), (\w+):", re.MULTILINE)


def finding_checks(preview: str) -> list[str]:
    """The checks a boundary action's preview names, in order, each once."""
    return list(dict.fromkeys(_FINDING_LINE.findall(preview)))


def _working_text(answer: GateAnswer) -> str:
    for action in answer.actions:
        kind = action.action_id.split(":", 1)[0]
        if kind in _WORKING:
            return _WORKING[kind]
    if answer.triage:
        from dogg.ui.triage import SENDING  # it imports this module

        return SENDING
    if answer.actions:
        return "Working on it. A build, review or fix run can take a few minutes."
    return "Recording your answer…"


class InboxPage:
    """One project's inbox, built for one browser tab."""

    def __init__(self, services: Services, project: str) -> None:
        self.services = services
        self.project = project
        self.drafts: dict[str, Draft] = {}
        self.shorthand = ShorthandBox()
        self.last: dict[str, Any] | None = None
        self.failure: str | None = None
        self.busy = False  # an answer is being applied: the page says so and takes no other
        from dogg.ui.triage import TriagePage  # it imports this module

        # The stage PR's review threads, answered in the sidebar; the inbox sends its answers.
        self.review = TriagePage(services, project, sender=self._send_review)
        self.state: dict[str, Any] = {}
        self.pending: dict[str, Any] | None = None
        self.decisions: dict[str, Decision] = {}
        self.cards: dict[str, Any] = {}  # decision ID -> its card's refreshable
        self._shown: dict[str, str] = {}
        self._layout: tuple[Any, ...] = ()
        self._reads = 0
        self.form = DraftForm()
        self.targets: list[str] = []
        self.clarifications: list[PendingClarification] = []
        self.replies: dict[str, str] = {}  # clarification ID -> the reply typed so far
        self.scores_shown: set[str] = set()
        self.adding: AddPreview | None = None
        self.drafted: list[Decision] = []  # stored drafts (S33), not yet in a doc
        self.talks = Discussions(services, project, _EXPECTED, self.poll)
        self.reopened: set[str] = set()  # answered decisions shown with their options again
        # Per gate key, each doc it asked to sign off on: the Approve commit once approved.
        self.signoffs: dict[str, dict[str, str | None]] = {}
        self.passed: str | None = None  # a gate the last answer passed, shown open until Continue

    # --- Reading ---

    def _apply(self, snapshot: dict[str, Any]) -> None:
        self.state = snapshot["state"]
        self.pending = snapshot["pending"]
        self.decisions = {d.id: d for d in snapshot["decisions"]}
        self.clarifications = list(snapshot.get("clarifications", []))

    def _open(self) -> list[Decision]:
        return [d for d in self.decisions.values() if d.status == "open"]

    def _groups(self) -> list[tuple[str | None, list[Decision]]]:
        stages = self.state.get("stages", [])
        at_gate = self.state.get("at_gate")
        groups: dict[str | None, list[Decision]] = {}
        for decision in self._open():
            groups.setdefault(decision.gate, []).append(decision)
        order = sorted(groups, key=lambda g: gate_rank(g, stages, at_gate))
        return [(gate, groups[gate]) for gate in order]

    def _extracted(self) -> list[Decision]:
        return [
            d for d in self.decisions.values() if d.status == "proposed" and d.origin != "drafted"
        ]

    def _conflicts(self, decision: Decision) -> tuple[str, ...]:
        """What the card shows for the decisions its options conflict with."""
        return tuple(
            f"{other}:{describe_answer(self.decisions[other]) if other in self.decisions else ''}"
            for option in decision.options
            for other in option.conflicts_with
        )

    def _card_key(self, decision: Decision) -> str:
        talk = self.talks.key("decision", decision.id)
        return decision.model_dump_json() + repr(self._conflicts(decision)) + talk

    def _layout_key(self) -> tuple[Any, ...]:
        groups = tuple((g, tuple(d.id for d in ds)) for g, ds in self._groups())
        # Folded decisions (answered, or Agent-answered) are drawn outside any card's
        # refreshable, so what they show counts here: a doc edit that changes a label redraws
        # them before Approve can accept what the user didn't see.
        folded = tuple(
            d.model_dump_json()
            for d in self.decisions.values()
            if d.status == "decided" or d.agent_answer is not None
        )
        waiting = self.pending and (
            self.pending["gate"],
            tuple(b["ref"] for b in self.pending["blockers"]),
            tuple(self.pending.get("errors", [])),
        )
        proposed = tuple(
            (d.model_dump_json(), self._conflicts(d), self.talks.key("decision", d.id))
            for d in [*self._extracted(), *self.drafted]
        )
        asked = tuple(c.id for c in self.clarifications)
        return (self.state.get("step"), waiting, groups, folded, proposed, asked)

    async def load(self, *, threads: bool = True) -> None:
        """Read the project off the event loop: a resume holding the lock stalls no other tab.

        Reads can overlap (the poll timer and Refresh); only the newest one is shown. The first
        read leaves out the review threads (`threads=False`): the sidebar fills in from a poll
        once the page is up, so a slow read can't time out the page's first build.
        """
        self._reads += 1
        mine = self._reads
        snapshot = await run.io_bound(self.services.snapshot, self.project)
        # Read on their own: a doc that took a draft's ID hides it from the snapshot's list.
        drafted = await run.io_bound(self.services.drafts, self.project)
        talks = await run.io_bound(self.talks.read)
        if snapshot is None or drafted is None or talks is None or mine != self._reads:
            return  # shutting down, or a newer read is on its way
        self._apply(snapshot)
        self.drafted = drafted
        self.talks.apply(talks)
        if threads:
            with contextlib.suppress(*_EXPECTED):  # the sidebar keeps what it shows
                await self.review.load()

    async def load_targets(self) -> None:
        """The docs a draft may go to, the spec first and preselected (S33)."""
        if not self.services.drafting_enabled:
            return
        self.targets = await run.io_bound(self.services.draft_targets, self.project) or []
        if self.form.doc not in self.targets:
            self.form.doc = self.targets[0] if self.targets else None

    async def poll(self) -> None:
        """Re-read the project and redraw only what changed."""
        try:
            await self.load()
        except _EXPECTED as exc:
            ui.notify(str(exc), type="negative")
            return
        self.redraw()
        self.review.redraw()

    def redraw(self) -> None:
        key = self._layout_key()
        if key != self._layout:
            self.body.refresh()
            return
        for decision_id, card in self.cards.items():
            decision = self.decisions.get(decision_id)
            if decision is not None and self._card_key(decision) != self._shown.get(decision_id):
                card.refresh()

    # --- Writing ---

    async def submit(
        self,
        answer: GateAnswer,
        *,
        then: Callable[[], None] | None = None,
        seen: dict[str, str] | None = None,
    ) -> bool:
        if self.busy:  # a second click while the first still runs would resume twice
            ui.notify("Still working on the last answer.", type="warning")
            return False
        self.busy = True
        # A resume can run a build or a review, minutes of agent work, so say it is running.
        with self.root:
            working = ui.notification(_working_text(answer), spinner=True, timeout=None)
        try:
            result = await run.io_bound(
                partial(self.services.resume, self.project, answer, seen=seen or {})
            )
        except _EXPECTED as exc:
            self._done_working(working)
            self.failure = str(exc)
            self.last = None
            ui.notify(str(exc), type="negative")
            self.outcome.refresh()
            if self._gate_key() is not None:
                self.body.refresh()  # the gate box shows the failure itself
            return False
        except BaseException:
            self._done_working(working)
            raise
        self._done_working(working)
        self.failure = None
        self.last = result
        if result is not None:
            commits = {c["subject"]: c["sha"] for c in result.get("commits", [])}
            for approval in answer.approvals:
                for docs in self.signoffs.values():
                    if approval.doc in docs and approval.verdict == "approve":
                        docs[approval.doc] = commits.get(f"Approve {approval.doc}", "")
            passed = result.get("passed")
            if passed and passed.get("passed"):
                self.passed = passed["key"]  # held open on the page until Continue
        if then is not None and result is not None and not result.get("errors"):
            then()  # only when everything applied; otherwise the typed text stays to fix
        # The receipt first: the commits exist even if reading the repo back fails.
        self.outcome.refresh()
        try:
            # The threads after the redraw below: a longer read here gives a poll time to draw
            # the answer first, and a card reopened meanwhile would be folded again.
            await self.load(threads=False)
        except _EXPECTED as exc:
            ui.notify(f"Recorded, but the page could not be refreshed: {exc}", type="warning")
            return True
        for item in answer.decisions:
            # A decision still open was not recorded (the errors say why): keep what was typed.
            decision = self.decisions.get(item.decision_id)
            if decision is None or decision.status != "open":
                self.drafts.pop(item.decision_id, None)
                self.reopened.discard(item.decision_id)  # an agent-answered card folds again
        self.outcome.refresh()
        self.body.refresh()
        await self.review.poll()  # the answer may have moved the review threads too
        return True

    async def _send_review(
        self, answer: GateAnswer, seen: dict[str, str]
    ) -> tuple[bool, dict[str, Any] | None]:
        """Send the sidebar's review answers through the inbox's busy guard: one answer runs at
        a time across the page. The gate above may pass, so the inbox is read again after."""
        if self.busy:
            ui.notify("Still working on the last answer.", type="warning")
            return False, None
        self.busy = True
        with self.root:
            working = ui.notification(_working_text(answer), spinner=True, timeout=None)
        try:
            result = await run.io_bound(
                partial(self.services.resume, self.project, answer, seen=seen)
            )
        finally:
            self._done_working(working)
        # The receipt, as `submit` keeps it: a passed gate shows, an earlier failure goes.
        self.failure = None
        self.last = result
        passed = (result or {}).get("passed")
        if passed and passed.get("passed"):
            self.passed = passed["key"]
        self.outcome.refresh()
        if self._gate_key() is not None:
            self.body.refresh()  # at a decision gate the gate box shows the receipt itself
        try:
            # The threads are left out: the review reads them itself once it has compared each
            # sent row with what it held, so an unchanged draft is cleared, not marked changed.
            await self.load(threads=False)
        except _EXPECTED as exc:
            ui.notify(f"Sent, but the page could not be refreshed: {exc}", type="warning")
        else:
            self.redraw()
        return True, result

    async def record_card(self, decision_id: str) -> None:
        draft = self.drafts.setdefault(decision_id, Draft())
        note = draft.note.strip() or None
        summary = self.talks.summary("decision", decision_id)
        if draft.write_in.strip():
            item = DecisionAnswer(
                decision_id=decision_id, write_in=draft.write_in.strip(), note=note, summary=summary
            )
        elif draft.option is not None:
            item = DecisionAnswer(
                decision_id=decision_id, option=draft.option, note=note, summary=summary
            )
        else:
            ui.notify(f"Choose an option for {decision_id}, or write one in.", type="warning")
            return
        await self.submit(GateAnswer(decisions=[item]), seen=self._seen([item]))

    def _seen(self, items: list[DecisionAnswer]) -> dict[str, str]:
        """The label each chosen option had on screen."""
        seen: dict[str, str] = {}
        for item in items:
            decision = self.decisions.get(item.decision_id)
            for option in decision.options if decision else []:
                if option.key == item.option:
                    seen[item.decision_id] = option.label
        return seen

    async def parse(self) -> None:
        box = self.shorthand
        text = box.text
        try:
            result = await run.io_bound(self.services.parse_shorthand, self.project, text)
        except _EXPECTED as exc:
            result = {"answers": [], "errors": [{"position": 0, "message": str(exc)}]}
        if result is None or box.text != text:
            return  # shutting down, or the text changed while it was parsed: parse again
        box.parsed_text = text
        box.answers = result["answers"]
        box.errors = result["errors"]
        box.seen = self._seen([DecisionAnswer.model_validate(a) for a in box.answers])
        self.preview.refresh()

    async def confirm(self) -> None:
        box = self.shorthand
        if box.parsed_text != box.text or box.errors or not box.answers:
            ui.notify("Parse the answers again before confirming.", type="warning")
            return
        items = [DecisionAnswer.model_validate(a) for a in box.answers]
        # A discussed decision's summary goes with its answer, as on its card (S10).
        items = [
            i.model_copy(update={"summary": self.talks.summary("decision", i.decision_id)})
            for i in items
        ]
        answer = GateAnswer(decisions=items)
        sent = box.text

        def clear() -> None:
            # Text typed, or parsed, while the answer was being recorded stays as it is.
            if box.text == sent:
                box.text = ""
            if box.parsed_text == sent:
                box.parsed_text, box.answers, box.errors, box.seen = None, [], [], {}

        await self.submit(answer, then=clear, seen=dict(box.seen))
        self.preview.refresh()

    async def recheck(self) -> None:
        await self.submit(GateAnswer())

    async def approve(self, doc: str, verdict: str, accepts: list[str] | None = None) -> None:
        """Approve or revise a doc. Approving also accepts the agent's answers in `accepts`
        (S36), recorded ahead of the approval in the same answer, so the approved doc holds them.
        """
        approval = ApprovalAnswer.model_validate({"doc": doc, "verdict": verdict})
        items: list[DecisionAnswer] = []
        for decision_id in (accepts or []) if verdict == "approve" else []:
            decision = self.decisions.get(decision_id)
            if decision is None or decision.status != "open" or decision.agent_answer is None:
                continue  # recorded since the page was drawn
            draft = self.drafts.get(decision_id)
            if draft and (draft.write_in.strip() or draft.option != decision.agent_answer.option):
                ui.notify(
                    f"You changed {decision_id}'s answer: record it before approving {doc}.",
                    type="warning",
                )
                return
            items.append(
                DecisionAnswer(
                    decision_id=decision_id,
                    option=decision.agent_answer.option,
                    note=f"Accepted the agent's answer: {decision.agent_answer.basis}",
                    summary=self.talks.summary("decision", decision_id),
                )
            )
        await self.submit(GateAnswer(decisions=items, approvals=[approval]), seen=self._seen(items))

    def _done_working(self, working: ui.notification) -> None:
        self.busy = False
        working.dismiss()  # closes the browser's notice, which then removes the element

    def _merge_offers(self) -> list[dict[str, Any]]:
        """Step 13's merge, when the project waits there for it."""
        pending = self.pending
        if pending is None or pending["gate"] != "step:13":
            return []
        return [a for a in pending.get("actions", []) if a["kind"] == "merge"]

    def _merge_controls(self, merges: list[dict[str, Any]], *, then_continue: bool = False) -> None:
        """Step 13's merge (S38): its preview and the button that runs it; nothing pushes.
        Shown in the passed merge gate's box, the page moves on with the merge."""
        for action in merges:
            ui.label(action["preview"]).classes(
                "w-full font-mono text-sm whitespace-pre-wrap break-words dg-preview"
            ).mark("preview-merge")
        with ui.row().classes("items-center gap-1"):
            for action in merges:
                ui.button(
                    "Merge", on_click=lambda a=action["id"]: self.merge(a, then_continue)
                ).props("no-caps").mark("merge")
            ui.button("Refresh", on_click=self.recheck) \
                .props("flat no-caps").mark("recheck")  # fmt: skip

    async def merge(self, action_id: str, then_continue: bool) -> None:
        answer = GateAnswer(actions=[ActionAnswer(action_id=action_id, approved=True)])
        if await self.submit(answer) and then_continue:
            self.continue_on()  # the passed gate gives way to the next stage's

    async def mark_done(self, action_id: str) -> None:
        await self.submit(GateAnswer(actions=[ActionAnswer(action_id=action_id, approved=True)]))

    async def save_mapping(self, decide_by: str, gate: str | None) -> None:
        if gate is None:
            ui.notify("Choose a gate first.", type="warning")
            return
        try:
            await run.io_bound(self.services.save_gate_mapping, self.project, decide_by, gate)
        except _EXPECTED as exc:
            ui.notify(str(exc), type="negative")
            return
        ui.notify(f"Decisions to settle “{decide_by}” are now due {gate_title(gate).lower()}.")
        await self.poll()

    # --- Drafting (S33) ---

    async def _steady(self, work: Awaitable[None]) -> None:
        """Run a handler in the page's own slot. The button that started it is redrawn away
        when the panel or the proposed section refreshes, and later calls such as
        `ui.notify` need a parent that still exists."""
        with self.root:
            await work

    async def draft(self) -> None:
        form = self.form
        criteria = criteria_lines(form.criteria)
        if not form.question.strip():
            ui.notify("Write the question first.", type="warning")
            return
        if not 1 <= len(criteria) <= MAX_CRITERIA:
            ui.notify(f"Give 1 to {MAX_CRITERIA} criteria, one per line.", type="warning")
            return
        if form.doc is None:
            ui.notify("There is no spec or plan doc to draft into.", type="warning")
            return
        try:
            request = DraftRequest(
                question=form.question.strip(),
                criteria=criteria,
                doc=form.doc,
                gate=None if form.gate == NO_GATE else form.gate,
            )
        except ValidationError as exc:
            ui.notify(str(exc), type="warning")
            return
        # The fields stay editable while the agent runs; clear only what was submitted.
        sent = (form.question, form.criteria)
        call = partial(self.services.draft_decision, self.project, request)
        result = await self._run_agent("Drafting…", call)
        if result is None:
            return
        if result.decision is not None:
            if form.question == sent[0]:
                form.question = ""
            if form.criteria == sent[1]:
                form.criteria = ""
            ui.notify(f"Drafted {result.decision.id}. It waits below, not in a doc yet.")
        elif result.clarification is not None:
            ui.notify("The agent asks a question first. Reply to it below.")
        await self.poll()

    async def _run_agent(self, doing: str, call: Callable[[], DraftResult]) -> DraftResult | None:
        """Run one agent call, showing that the inbox waits for it (it holds the service lock).
        An error, and what the agent returned with it, is shown on the form."""
        form = self.form
        if form.busy is not None:
            ui.notify("The agent is still working on the last request.", type="warning")
            return None
        form.busy, form.error, form.raw, form.flags = doing, None, None, []
        self.draft_panel.refresh()
        self.body.refresh()  # disables the clarification cards' buttons meanwhile
        try:
            result = await run.io_bound(call)
        except _EXPECTED as exc:
            form.error = str(exc)
            result = None
        finally:
            form.busy = None
        if result is not None and result.decision is None and result.clarification is None:
            form.error = result.error or "The agent returned neither a draft nor a question."
            form.raw, form.flags = result.raw, result.flags
        self.draft_panel.refresh()
        self.body.refresh()
        return None if form.error else result

    async def redraft(self, clarification_id: str) -> None:
        answer = self.replies.get(clarification_id, "").strip()
        if not answer:
            ui.notify("Answer the agent's question first.", type="warning")
            return
        call = partial(self.services.answer_clarification, self.project, clarification_id, answer)
        result = await self._run_agent("Re-drafting with your answer…", call)
        if result is not None and result.decision is not None:
            self.replies.pop(clarification_id, None)
            ui.notify(f"Drafted {result.decision.id}.")
        await self.poll()

    async def discard_clarification(self, clarification_id: str) -> None:
        call = partial(self.services.discard_clarification, self.project, clarification_id)
        if await self._quietly(call):
            self.replies.pop(clarification_id, None)
            await self.poll()

    async def discard_draft(self, decision_id: str) -> None:
        if await self._quietly(partial(self.services.discard_draft, self.project, decision_id)):
            self.scores_shown.discard(decision_id)
            ui.notify(f"Discarded the draft {decision_id}.")
            await self.poll()

    async def _quietly(self, call: Callable[[], object]) -> bool:
        try:
            await run.io_bound(call)
        except _EXPECTED as exc:
            ui.notify(str(exc), type="negative")
            return False
        return True

    async def preview_add(self, decision_id: str) -> None:
        """A dry run first: the dialog shows the diff, and nothing commits until "Add"."""
        call = partial(self.services.add_drafted, self.project, decision_id, dry_run=True)
        try:
            result = await run.io_bound(call)
        except _EXPECTED as exc:
            ui.notify(str(exc), type="negative")
            return
        if result is None:
            return
        self.adding = AddPreview(
            draft_id=decision_id, id=result["id"], diff=result["diff"], revision=result["revision"]
        )
        self.add_dialog.refresh()
        self.dialog.open()

    async def confirm_add(self) -> None:
        adding = self.adding
        if adding is None:
            return
        call = partial(
            self.services.add_drafted,
            self.project,
            adding.draft_id,
            dry_run=False,
            seen=adding.revision or None,
        )
        try:
            result = await run.io_bound(call)
        except _EXPECTED as exc:
            adding.error = str(exc)
            self.add_dialog.refresh()
            return
        if result is None:
            return
        self.cancel_add()
        self.scores_shown.discard(adding.draft_id)
        commit = (result.get("commit") or "")[:8]
        ui.notify(f"Added {result['id']} to its doc ({commit}).", type="positive")
        await self.poll()

    def cancel_add(self) -> None:
        self.adding = None
        self.dialog.close()
        self.add_dialog.refresh()

    # --- Drawing ---

    def build(self) -> None:
        from dogg.ui.triage import TRIAGE_STYLE

        theme(TRIAGE_STYLE)
        # The shorthand box and the draft form are tools, not part of the gate's content: they
        # ride in a sidebar that stays in view on a wide window, and follow the content on a
        # narrow one.
        with ui.element("div").classes("dg-layout"):
            with ui.column().classes("dg-main gap-3") as self.root:
                self.talks.root = self.root
                self.header()
                self.outcome()
                self.body()
            with ui.column().classes("dg-aside gap-2").mark("tools"):
                ui.label("Tools").classes("dg-aside-title")
                self.shorthand_panel()
                if self.services.drafting_enabled:
                    self.draft_panel()
                self.review.embed()
        with ui.dialog() as self.dialog, ui.card().classes("w-full max-w-3xl gap-2"):
            self.add_dialog()
        self.dialog.on("hide", lambda: setattr(self, "adding", None))
        ui.timer(0.1, self.poll, once=True)  # the review threads, left out of the first read
        ui.timer(POLL_SECONDS, self.poll)

    def header(self) -> None:
        with ui.row().classes("w-full items-end justify-between"):
            with ui.column().classes("gap-0"):
                ui.link("← Stage board", "/").classes("dg-sub").mark("board-link")
                ui.label(self.project).classes("dg-title")
                self.where = ui.label().classes("dg-sub")
            ui.button("Refresh", on_click=self.poll).props("flat no-caps")

    def _where(self) -> str:
        parts = [f"Step {self.state.get('step', '?')}"]
        if self.state.get("roadmap_stage"):
            parts.append(f"stage {self.state['roadmap_stage']}")
        if self.state.get("finished"):
            parts.append("finished")
        elif self.state.get("at_gate"):
            parts.append(f"waiting {gate_title(self.state['at_gate']).lower()}")
        return ", ".join(parts)

    @ui.refreshable_method
    def outcome(self) -> None:
        """What the last answer did: the commits it made and where the gate stands. At a
        decision gate the gate box shows this itself."""
        if self._gate_key() is not None:
            return
        if self.failure:
            with ui.column().classes("dg-panel gap-1"):
                ui.label("Nothing was recorded.").classes("dg-err font-semibold")
                ui.label(self.failure)
            return
        if self.last is None:
            return
        last = self.last
        with ui.column().classes("dg-panel gap-1"):
            passed = last.get("passed")
            if passed and passed.get("passed"):
                with ui.row().classes("dg-g-passed items-center gap-3 no-wrap").mark("gate-passed"):
                    ui.label(gate_heading(passed["key"])).classes("font-medium")
                    ui.label("Passed").classes("dg-g-status")
            commits = last.get("commits", [])
            if commits:
                ui.label(f"{len(commits)} commit(s) made:").classes("font-medium")
                for commit in commits:
                    ui.label(
                        f"{commit['sha'][:8]}  {commit['subject']}  ({commit['branch']})"
                    ).classes("dg-commit")
            else:
                ui.label("No commits were made.").classes("dg-sub")
            for error in last.get("errors", []):
                ui.label(error).classes("dg-err")

    def _shorthand_example(self) -> str:
        """The box's example, in this project's own IDs: the open ones, the waiting gate's first."""
        ids = [d.id for _, ds in self._groups() for d in ds][:3]
        ids += [f"S{n}" for n in range(1, 4)][len(ids) :]
        return f"{ids[0]}: b, {ids[1]}: (a) - a note, {ids[2]}: other: your own answer"

    def shorthand_panel(self) -> None:
        with (
            ui.expansion("Answer several at once")
            .bind_value(self.shorthand, "expanded")
            .props("dense header-class=font-medium")
            .classes("dg-panel")
            .mark("shorthand-panel"),
            ui.column().classes("w-full gap-2"),
        ):
            ui.textarea(placeholder=self._shorthand_example()) \
                .bind_value(self.shorthand, "text").props("outlined dense rows=2") \
                .classes("w-full").mark("shorthand")  # fmt: skip
            self.preview()

    @ui.refreshable_method
    def preview(self) -> None:
        box = self.shorthand
        with ui.row().classes("gap-2"):
            ui.button("Parse", on_click=self.parse).props("outline no-caps").mark("parse")
            confirm = ui.button("Confirm", on_click=self.confirm).props("no-caps").mark("confirm")
            confirm.set_enabled(bool(box.answers) and not box.errors)
        for error in box.errors:
            ui.label(f"At {error['position']}: {error['message']}").classes("dg-err")
        for answer in box.answers:
            decision = self.decisions.get(answer["decision_id"])
            chosen = answer.get("write_in")
            if answer.get("option") and decision is not None:
                label = next((o.label for o in decision.options if o.key == answer["option"]), "")
                chosen = f"({answer['option']}) {label}"
            note = f", note: {answer['note']}" if answer.get("note") else ""
            ui.label(f"{answer['decision_id']} → {chosen}{note}")

    @ui.refreshable_method
    def draft_panel(self) -> None:
        form = self.form
        with (
            ui.expansion("Draft a decision")
            .bind_value(form, "expanded")
            .props("dense header-class=font-medium")
            .classes("dg-panel")
            .mark("draft-panel"),
            ui.column().classes("w-full gap-2").mark("draft-form"),
        ):
            ui.label(
                "For a question that isn't in the docs yet. The decision agent writes the "
                "decision for you: 2 to 5 options with their ramifications, each scored "
                "against your criteria, and a recommendation. It flags options that "
                "contradict a decision you've already answered, and asks you first if the "
                "question is too vague to score."
            ).classes("dg-sub")
            ui.label(
                'The draft waits under "Proposed by an agent", where you can discuss it. Add '
                "it to a doc and it becomes an open decision that blocks the gate you pick here."
            ).classes("dg-sub")
            if not self.targets:
                ui.label("There is no live spec or plan doc to draft into.").classes("dg-sub")
                return
            ui.textarea("Question").bind_value(form, "question") \
                .props("outlined dense rows=2").classes("w-full") \
                .mark("draft-question")  # fmt: skip
            ui.textarea("Criteria, one per line (1 to 6)").bind_value(form, "criteria") \
                .props("outlined dense rows=3").classes("w-full") \
                .mark("draft-criteria")  # fmt: skip
            gates = {NO_GATE: "No gate", **gate_choices(self.state.get("stages", []))}
            if form.gate not in gates:
                form.gate = NO_GATE
            with ui.row().classes("w-full gap-2"):
                # Each select gets its value at construction, or it can loop redrawing.
                ui.select(self.targets, value=form.doc, label="Add to") \
                    .bind_value(form, "doc").props("dense outlined") \
                    .classes("w-full").mark("draft-doc")  # fmt: skip
                ui.select(gates, value=form.gate, label="Due") \
                    .bind_value(form, "gate").props("dense outlined") \
                    .classes("w-full").mark("draft-gate")  # fmt: skip
            with ui.row().classes("items-center gap-2"):
                submit = ui.button("Draft", on_click=lambda: self._steady(self.draft())).props(
                    "no-caps"
                )
                submit.mark("draft-submit").set_enabled(form.busy is None)
                if form.busy is not None:
                    ui.spinner(size="sm")
                    ui.label(
                        f"{form.busy} The inbox waits for the agent; this can take a minute."
                    ).classes("dg-busy").mark("drafting")
            if form.error:
                ui.label(form.error).classes("dg-err").mark("draft-error")
                self._flags(form.flags, "draft-flags")
                if form.raw:
                    with ui.expansion("What the agent returned").classes("w-full dg-sub") \
                            .mark("draft-raw"):  # fmt: skip
                        ui.label(form.raw).classes("dg-diff")

    @ui.refreshable_method
    def add_dialog(self) -> None:
        adding = self.adding
        if adding is None:
            return
        ui.label(f"Add {adding.id} to its doc").classes("font-medium")
        if adding.id != adding.draft_id:
            ui.label(
                f"The doc took {adding.draft_id} meanwhile, so this draft becomes {adding.id}."
            ).classes("dg-warn")
        ui.label(adding.diff).classes("dg-diff").mark("add-diff")
        if adding.error:
            ui.label(adding.error).classes("dg-err").mark("add-error")
        with ui.row().classes("gap-2"):
            ui.button("Add", on_click=lambda: self._steady(self.confirm_add())).props("no-caps") \
                .mark(f"confirm-add:{adding.draft_id}")  # fmt: skip
            ui.button("Cancel", on_click=self.cancel_add).props("flat no-caps") \
                .mark("cancel-add")  # fmt: skip

    @ui.refreshable_method
    def body(self) -> None:
        self.where.set_text(self._where())
        self._layout = self._layout_key()
        self.cards = {}
        key = self._gate_key()
        groups = self._groups()
        self.passed_gates(key)
        if key is not None:
            groups = [(g, ds) for g, ds in groups if not (g and gate_matches(g, key))]
            self.gate_box(key)
            if self.passed:
                return  # the next gate shows once the user continues
        else:
            self.waiting()
            if not groups:
                ui.label("No open decisions.").classes("dg-sub mt-4")
        for gate, decisions in groups:
            with ui.element("div").classes("dg-gate"):
                ui.label(gate_heading(gate) if gate else UNGATED).classes("inline")
                ui.label("later").classes("inline").style(
                    "color: var(--muted); font-size: 0.85rem; margin-left: 0.6rem"
                )
            for decision in decisions:
                self._draw_card(decision)
        self.proposed()

    def passed_gates(self, shown: str | None) -> None:
        """A green line for each gate the project has passed, in workflow order, with the
        answers recorded at it. The gate shown in full (just passed or waiting) is left out."""
        stages = self.state.get("stages", [])
        at_gate = self.state.get("at_gate")
        passed = [
            key
            for key, status in (self.state.get("gates") or {}).items()
            if key != shown and isinstance(status, dict) and status.get("passed")
        ]
        for key in sorted(passed, key=lambda k: gate_rank(k, stages, at_gate)):
            answered = sorted(
                (d for d in self.decisions.values() if d.answer and d.gate),
                key=lambda d: (d.id.rstrip("0123456789"), int(re.sub(r"\D", "", d.id) or 0)),
            )
            answers = [
                f"{d.id} {d.answer.option or 'other'}"
                for d in answered
                if d.answer and d.gate and gate_matches(d.gate, key)
            ]
            with ui.row().classes("dg-g-passed items-center gap-3 no-wrap").mark(f"passed:{key}"):
                ui.label(gate_heading(key)).classes("font-medium")
                ui.label("Passed").classes("dg-g-status")
                if answers:
                    ui.label(" · ".join(answers)).classes("dg-sub")

    def _gate_key(self) -> str | None:
        """The decision gate the page is about: one just passed (until Continue), else the one
        the project waits at. None at a step, such as the build."""
        if self.passed:
            return self.passed
        if self.pending is not None and not _STEP.match(self.pending["gate"]):
            return str(self.pending["gate"])
        return None

    def _draw_card(self, decision: Decision) -> None:
        card = ui.refreshable(self._card_for(decision.id))
        self.cards[decision.id] = card
        card()

    def toggle(self, decision_id: str) -> None:
        self.reopened ^= {decision_id}
        self.body.refresh()

    def continue_on(self) -> None:
        self.passed = None
        self.last = None
        self.outcome.refresh()
        self.body.refresh()

    def gate_box(self, key: str) -> None:
        """A decision gate as one box: what it is for and what passes it, every decision due
        at it (answered ones folded to their answer), its sign-offs, and what the last answer
        did. Each answer re-checks the gate; once nothing is left it opens, and Continue moves
        on to whatever comes next."""
        passed = self.passed == key
        pending = None if passed else self.pending
        blockers = pending["blockers"] if pending else []
        mine = [
            d
            for d in self.decisions.values()
            if d.gate and gate_matches(d.gate, key) and d.status in {"open", "decided"}
        ]
        open_ = [d for d in mine if d.status == "open"]
        # Open decisions a doc agent has answered (S36): approving the doc accepts them.
        agent = [d for d in open_ if d.agent_answer is not None]
        asked = [d for d in open_ if d.agent_answer is None]
        signoffs = self.signoffs.setdefault(key, {})
        for blocker in blockers:
            if blocker["kind"] == "pending_approval" and not blocker["ref"].startswith("before:"):
                signoffs[blocker["ref"]] = None
        waiting_docs = {b["ref"] for b in blockers if b["kind"] == "pending_approval"}
        # A sign-off with no doc to sign, such as a stage with no plan yet: say what is missing.
        missing = [
            b
            for b in blockers
            if b["kind"] == "pending_approval" and b["ref"].startswith("before:")
        ]
        threads = sum(1 for b in blockers if b["kind"] == "unaddressed_thread")
        actions = pending.get("actions", []) if pending else []
        left = []
        if asked:
            left.append(f"{len(asked)} decision{'s' * (len(asked) != 1)}")
        if waiting_docs:
            left.append(f"{len(waiting_docs)} sign-off{'s' * (len(waiting_docs) != 1)}")
        if threads:
            left.append(f"{threads} thread{'s' * (threads != 1)}")
        if actions:
            left.append(f"{len(actions)} action{'s' * (len(actions) != 1)}")
        box = ui.element("div").classes("dg-g").props('id="gate"').mark("gate")
        if passed:  # drawn closed, then opened, so the arm lifts on screen
            ui.timer(0.2, lambda: box.classes(add="dg-open"), once=True)
        with box:
            ui.element("div").classes("dg-g-stripe")
            with ui.column().classes("dg-g-body gap-2 w-full"):
                with ui.row().classes("w-full items-center justify-between gap-y-1"):
                    with ui.row().classes("items-baseline gap-0"):
                        ui.label(gate_heading(key)).classes("dg-g-title").mark("gate-title")
                        ui.label(key).classes("dg-g-key")
                    if passed:
                        status = "Open · passed"
                    else:
                        status = f"Closed · waiting on {', '.join(left)}" if left else "Closed"
                        if agent:
                            status += f" · {len(agent)} agent-answered"
                    ui.label(status).classes("dg-g-status").mark("gate-status")
                self._gate_feedback()
                purpose = _GATE_PURPOSE.get(gate_number(key) or "")
                if purpose:
                    needs = []
                    if key.startswith("before:merge:"):
                        needs.append("address every review thread")
                    if mine:
                        needs.append("answer every decision below")
                    needs += [f"approve {doc}" for doc in signoffs]
                    if missing:
                        needs.append("add the doc to sign off on, then approve it")
                    if len(needs) > 1:
                        to_pass = ", ".join(needs[:-1]) + " and " + needs[-1]
                    else:
                        to_pass = needs[0] if needs else "nothing"
                    ui.html(
                        f"<div class='dg-g-explain'><b>What this gate is for.</b> {purpose}"
                        f"<br><br><b>To pass:</b> {to_pass}. Each answer is recorded in its doc "
                        "as a commit on the doc's branch, and the gate checks itself again after "
                        "every one. Nothing past it runs until the last is in.</div>"
                    )
                if key.startswith("before:merge:"):
                    text = (
                        f"Review {threads} unaddressed thread(s)" if threads else "Review threads"
                    )
                    ui.link(text, f"/projects/{self.project}/review").classes("font-medium") \
                        .mark("review-link")  # fmt: skip
                # Notes such as the review round limit show with or without an action: the
                # fix run and its publish usually go ahead on their own (S41).
                for note in pending["notes"] if pending else []:
                    ui.label(note).classes("dg-sub").mark("run-status")
                if actions:
                    # A refused fix run or publish, and boundary findings, wait at the merge
                    # gate (spec §8.3), each approved on its own like the build's.
                    ui.label("Waiting on your approval").classes("dg-g-group") \
                        .mark("gate-actions")  # fmt: skip
                    self._actions(actions, _GATE_ACTIONS)
                if mine:
                    settled = len(mine) - len(open_)
                    ui.label(f"Decisions · {settled} of {len(mine)} settled").classes(
                        "dg-g-group"
                    ).mark("gate-decisions")
                    for decision in mine:
                        if decision.status == "open" and not passed:
                            folded = decision.id not in self.reopened
                            if decision.agent_answer is not None and folded:
                                self._agent_answered(decision)
                            else:
                                self._draw_card(decision)
                        elif decision.id in self.reopened:
                            self._answered_open(decision)
                        else:
                            self._answered(decision)
                if signoffs or missing:
                    ui.label("Sign-off").classes("dg-g-group")
                    for doc, sha in signoffs.items():
                        if doc in waiting_docs:
                            self._approval({"ref": doc}, still_open=len(asked), accepts=agent)
                        else:
                            with ui.row().classes("items-baseline gap-2").mark(f"approved:{doc}"):
                                ui.label(f"✓ Approved {doc}").classes("dg-pick")
                                if sha:
                                    ui.label(sha[:8]).classes("dg-meta dg-commit")
                    for blocker in missing:
                        ui.label(blocker["summary"]).classes("dg-warn").mark("signoff-missing")
                for blocker in blockers:
                    if blocker["kind"] == "waiting_external":
                        ui.label(blocker["summary"]).classes("dg-sub")
                if passed:
                    with ui.column().classes("gap-2 mt-2 w-full"):
                        ui.label(f"{gate_heading(key)} passed.").classes("dg-ok")
                        merges = self._merge_offers()
                        if merges:
                            # Nothing is left to decide before the merge: offer it here (S41).
                            self._merge_controls(merges, then_continue=True)
                        else:
                            ui.button(self._next_label(), on_click=self.continue_on) \
                                .props("no-caps").mark("gate-continue")  # fmt: skip
                else:
                    # Only for answers made outside dogg, such as a doc edited by hand.
                    with ui.row().classes("items-center gap-1 mt-2"):
                        ui.label("Changed a doc outside dogg?").classes("dg-meta")
                        ui.button("Check the gate again", on_click=self.recheck) \
                            .props("flat dense no-caps").mark("recheck")  # fmt: skip
            ui.element("div").classes("dg-g-crossing")
            ui.element("div").classes("dg-g-post")
            ui.element("div").classes("dg-g-arm")

    def _gate_feedback(self) -> None:
        """What the last answer did, inside the gate box: what was recorded, and any error."""
        if self.failure:
            with ui.column().classes("dg-warn gap-0").mark("gate-feedback"):
                ui.label("Nothing was recorded.").classes("font-semibold")
                ui.label(self.failure)
            return
        if self.last is None:
            # Opened or reloaded after an answer that failed: the gate keeps its errors.
            if self.pending is not None and not self.passed:
                for error in self.pending.get("errors", []):
                    ui.label(error).classes("dg-err").mark("gate-feedback")
            return
        commits = self.last.get("commits", [])
        errors = self.last.get("errors", [])
        if commits:
            subjects = "; ".join(c["subject"] for c in commits)
            ui.label(f"Recorded: {subjects}").classes("dg-meta").mark("gate-feedback")
        for error in errors:
            ui.label(error).classes("dg-err").mark("gate-feedback")

    def _next_label(self) -> str:
        pending = self.pending
        if pending is None:
            return "Continue"
        return next_label(pending["gate"])

    def _pick(self, decision: Decision) -> str:
        answer = decision.answer
        if answer is None:
            return ""
        if answer.option is not None:
            label = next((o.label for o in decision.options if o.key == answer.option), "")
            return f"✓ ({answer.option}) {label}".rstrip()
        return f"✓ Written in: {answer.write_in}"

    def _answered(self, decision: Decision) -> None:
        """A decision already answered, folded to its question and answer."""
        card = ui.element("div").classes("dg-entry dg-entry-named dg-entry-closed")
        with card.props(f'id="card-{decision.id}"').mark(f"answered:{decision.id}"):
            ui.label(decision_name(decision)).classes("dg-ref").mark(f"name:{decision.id}")
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                with ui.column().classes("gap-0 grow"):
                    ui.label(decision.question).classes("dg-question")
                    with ui.row().classes("items-baseline gap-2"):
                        ui.label(self._pick(decision)).classes("dg-pick")
                        if decision.record_commit:
                            ui.label(decision.record_commit[:8]).classes("dg-meta dg-commit")
                ui.button(icon="expand_more", on_click=lambda: self.toggle(decision.id)) \
                    .props("flat round dense").tooltip("Show the options") \
                    .mark(f"reopen:{decision.id}")  # fmt: skip

    def _agent_answered(self, decision: Decision) -> None:
        """An open decision a doc agent answered (S36), folded like an answered one. It opens to
        its card with the agent's option chosen, to change it or record it as it is."""
        agent = decision.agent_answer
        if agent is None:
            return
        label = next((o.label for o in decision.options if o.key == agent.option), "")
        card = ui.element("div").classes("dg-entry dg-entry-named dg-entry-closed")
        with card.props(f'id="card-{decision.id}"').mark(f"agent:{decision.id}"):
            ui.label(decision_name(decision)).classes("dg-ref").mark(f"name:{decision.id}")
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                with ui.column().classes("gap-0 grow"):
                    ui.label(decision.question).classes("dg-question")
                    ui.label(f"Agent-answered: ({agent.option}) {label}".rstrip()).classes(
                        "dg-agent"
                    )
                    ui.label(agent.basis).classes("dg-meta")
                ui.button(icon="expand_more", on_click=lambda: self.toggle(decision.id)) \
                    .props("flat round dense").tooltip("Change or record the answer") \
                    .mark(f"reopen:{decision.id}")  # fmt: skip

    def _answered_open(self, decision: Decision) -> None:
        """An answered decision opened again to look at: its options, the chosen one marked."""
        chosen = decision.answer.option if decision.answer else None
        card = ui.element("div").classes("dg-entry dg-entry-named")
        with card.props(f'id="card-{decision.id}"').mark(f"answered:{decision.id}"):
            ui.label(decision_name(decision)).classes("dg-ref").mark(f"name:{decision.id}")
            with ui.column().classes("gap-0 w-full"):
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    ui.label(decision.question).classes("dg-question grow")
                    ui.button(icon="expand_less", on_click=lambda: self.toggle(decision.id)) \
                        .props("flat round dense").tooltip("Fold")  # fmt: skip
                ui.label(f"In {decision.source.path}").classes("dg-meta")
                for option in decision.options:
                    cls = "dg-option" + (" dg-chosen" if option.key == chosen else "")
                    with ui.column().classes(cls + " gap-0").style("cursor: default"):
                        ui.label(f"({option.key}) {option.label}").classes("dg-option-label")
                        if option.ramifications:
                            ui.label(option.ramifications).classes("dg-ram")
                ui.label(self._pick(decision)).classes("dg-pick mt-2")
                if decision.answer and decision.answer.note:
                    ui.label(f"Note: {decision.answer.note}").classes("dg-meta")

    def waiting(self) -> None:
        """A step without a gate box: the build, a step with no automation, or an outside wait.
        A decision gate is drawn by `gate_box`."""
        pending = self.pending
        if pending is None:
            if self.state.get("finished"):
                with ui.column().classes("dg-panel gap-1"):
                    ui.label("This project has finished its roadmap.")
            return
        step = _STEP.match(pending["gate"])
        external = [b for b in pending["blockers"] if b["kind"] == "waiting_external"]
        with ui.column().classes("dg-panel dg-waiting gap-2").props('id="gate"').mark("gate"):
            if step and external:
                # Waiting on the outside world (§4.6), such as the stage's PR being opened.
                for blocker in external:
                    ui.label(blocker["summary"]).classes("font-medium")
                merges = [a for a in pending.get("actions", []) if a["kind"] == "merge"]
                self._merge_controls(merges)
            elif step and (
                any(a["kind"] in _BUILD_ACTIONS for a in pending.get("actions", []))
                or any(b["kind"] == "failed_run" for b in pending["blockers"])
            ):
                self._build(pending)
            elif step:
                ui.label(f"Step {step[1]} has no automation yet.").classes("font-medium")
                ui.label("Mark it done when the work for it is finished.").classes("dg-sub")
                for action in pending.get("actions", []):
                    ui.button(
                        action["preview"],
                        on_click=lambda a=action["id"]: self.mark_done(a),
                    ).props("no-caps").mark("mark-done")
            for error in pending.get("errors", []):
                ui.label(error).classes("dg-err")

    def _build(self, pending: dict[str, Any]) -> None:
        """Step 9 (spec §4.5, §8.3): the build to start, its runs, the boundary findings to
        acknowledge and the push. Each is approved on its own; nothing runs unapproved."""
        ui.label("Build the stage").classes("font-medium")
        failed = [b for b in pending["blockers"] if b["kind"] == "failed_run"]
        for blocker in failed:
            ui.label(blocker["summary"]).classes("dg-err").mark("build-failed")
        if failed:
            # After fixing the plan or the repo: resume, so the conductor reads it again.
            ui.button("Check again", on_click=self.recheck) \
                .props("flat no-caps").classes("self-start").mark("recheck")  # fmt: skip
        for note in pending.get("notes", []):
            ui.label(note).classes("dg-sub").mark("run-status")
        self._actions(pending.get("actions", []), _BUILD_ACTIONS)

    def _actions(self, actions: list[dict[str, Any]], labels: dict[str, str]) -> None:
        """Each pending action's preview and its approve button; nothing runs unapproved.
        Boundary findings come with what the checks are for (§8.3)."""
        if any(a["kind"] == "ack_boundary" for a in actions):
            ui.label(BOUNDARY_ABOUT).classes("dg-sub").mark("boundary-about")
        for action in actions:
            with ui.column().classes("gap-1 w-full"):
                # Wrapped, not scrolled: a finding's path and detail stay readable in the card.
                ui.label(action["preview"]).classes(
                    "w-full font-mono text-sm whitespace-pre-wrap break-words dg-preview"
                ).mark(f"preview-{action['kind']}")
                if action["kind"] == "ack_boundary":
                    for check in finding_checks(action["preview"]):
                        purpose = CHECK_PURPOSES.get(check)
                        if purpose:
                            ui.label(f"Why {check} is checked: {purpose}") \
                                .classes("dg-sub").mark(f"boundary-why-{check}")  # fmt: skip
                label = labels.get(action["kind"], "Approve")
                ui.button(label, on_click=lambda a=action["id"]: self.mark_done(a)) \
                    .props("no-caps").mark(f"build-{action['kind']}")  # fmt: skip

    def _approval(
        self,
        blocker: dict[str, Any],
        *,
        still_open: int = 0,
        accepts: list[Decision] | None = None,
    ) -> None:
        """Signing off on a doc: the whole doc as answered, so it comes after the decisions.
        Approve waits until none of the gate's decisions is open but the agent-answered ones,
        which approving accepts (S36); Revise is there throughout."""
        accepting = [d.id for d in accepts or []]
        doc = blocker["ref"]
        if doc.startswith("before:"):
            ui.label(blocker["summary"]).classes("dg-warn")
            return
        with ui.column().classes("w-full gap-1").mark(f"signoff:{doc}"):
            with ui.row().classes("w-full items-center justify-between gap-2 no-wrap"):
                ui.label(f"Approve {doc} as answered").classes("font-medium")
                with ui.row().classes("gap-1 no-wrap"):
                    approve = (
                        ui.button(
                            "Approve", on_click=lambda: self.approve(doc, "approve", accepting)
                        )
                        .props("no-caps")
                        .mark(f"approve:{doc}")
                    )
                    approve.set_enabled(not still_open)
                    ui.button("Revise", on_click=lambda: self.approve(doc, "revise")) \
                        .props("flat no-caps").mark(f"revise:{doc}")  # fmt: skip
            if "/plans/" in doc:
                rest = "its tasks, their order and what each must do"
            elif doc.startswith("spec/") or doc.endswith("-spec.md"):
                rest = "the data model, interfaces and stage table"
            else:
                rest = "phases, estimates and scope"
            ui.label(
                "Covers the whole doc, not only the decisions above: everything else it says "
                f"({rest}) is what the next step is written from. Revise leaves it unapproved "
                "while you edit the doc; the gate asks again after."
            ).classes("dg-meta")
            if still_open:
                ui.label(
                    f"Answer the {still_open} open decision{'s' * (still_open != 1)} above first."
                ).classes("dg-meta").mark(f"signoff-wait:{doc}")
            if accepting:
                count = len(accepting)
                ui.label(
                    f"Approving also accepts the {count} agent answer{'s' * (count != 1)} not "
                    f"changed above ({', '.join(accepting)}), each recorded as your answer."
                ).classes("dg-meta").mark(f"signoff-accepts:{doc}")

    def _card_for(self, decision_id: str) -> Callable[[], None]:
        def draw() -> None:
            decision = self.decisions.get(decision_id)
            if decision is None:
                return
            self._shown[decision_id] = self._card_key(decision)
            self._card(decision)

        return draw

    def _card(self, decision: Decision) -> None:
        agent = decision.agent_answer
        # An agent-answered card opens with the agent's option chosen, to change or record (S36).
        draft = self.drafts.setdefault(decision.id, Draft(option=agent.option if agent else None))
        card = ui.element("div").classes("dg-entry dg-entry-named")
        with card.props(f'id="card-{decision.id}"').mark(f"card:{decision.id}"):
            ui.label(decision_name(decision)).classes("dg-ref").mark(f"name:{decision.id}")
            with ui.column().classes("gap-0 w-full"):
                ui.label(decision.question).classes("dg-question")
                meta = f"In {decision.source.path}"
                if decision.decide_by_raw:
                    meta += f". Decide by: {decision.decide_by_raw}"
                ui.label(meta).classes("dg-meta")
                if agent is not None:
                    with ui.row().classes("w-full items-center no-wrap gap-2"):
                        with ui.column().classes("gap-0 grow"):
                            label = next(
                                (o.label for o in decision.options if o.key == agent.option), ""
                            )
                            ui.label(f"Agent-answered: ({agent.option}) {label}".rstrip()).classes(
                                "dg-agent"
                            )
                            ui.label(agent.basis).classes("dg-meta")
                        if decision.id in self.reopened:
                            fold = partial(self.toggle, decision.id)
                            ui.button(icon="expand_less", on_click=fold) \
                                .props("flat round dense").tooltip("Fold")  # fmt: skip
                if decision.depends_on:
                    ui.label(f"Follows {', '.join(decision.depends_on)}.").classes("dg-meta")
                for warning in decision.parse_warnings:
                    ui.label(warning).classes("dg-warn")
                if decision.options:
                    self._options(decision, draft)
                if any(option.scores for option in decision.options):
                    with ui.expansion("Scores").classes("w-full dg-sub"):
                        for option in decision.options:
                            scores = ", ".join(f"{k} {v:g}" for k, v in option.scores.items())
                            ui.label(f"({option.key}) {scores or 'none'}")
                if decision.gate_unmapped and decision.decide_by_raw:
                    self._gate_picker(decision.id, decision.decide_by_raw)
                ui.input("Other (write in)").bind_value(draft, "write_in") \
                    .props("dense outlined").classes("w-full mt-2") \
                    .mark(f"write-in:{decision.id}")  # fmt: skip
                ui.input("Note (optional)").bind_value(draft, "note") \
                    .props("dense outlined").classes("w-full mt-1") \
                    .mark(f"note:{decision.id}")  # fmt: skip
                self.talks.summary_field("decision", decision.id, where="goes in the Record commit")
                if decision.options:
                    ui.label("A write-in is recorded instead of the chosen option.").classes(
                        "dg-meta"
                    )
                record = (
                    ui.button("Record answer", on_click=lambda: self.record_card(decision.id))
                    .props("no-caps")
                    .classes("mt-2 self-start")
                    .mark(f"record:{decision.id}")
                )
                record.set_enabled(not decision.parse_warnings)
                if self.services.drafting_enabled:
                    self.talks.panel("decision", decision.id, noun="draft", waits="inbox")

    def _options(self, decision: Decision, draft: Draft) -> None:
        """The options as one radio group (WAI-ARIA radio pattern): one tab stop, arrow keys
        move the choice, and choosing restyles the rows in place, so focus stays where it is."""
        keys = [option.key for option in decision.options]
        rows: dict[str, ui.element] = {}

        def show() -> None:
            current = draft.option if draft.option in rows else None
            for key, row in rows.items():
                chosen = key == current
                row.classes(add="dg-chosen") if chosen else row.classes(remove="dg-chosen")
                row.props(f'aria-checked="{str(chosen).lower()}"')
                # Roving tab stop: the chosen option, or the first when none is.
                row.props(f'tabindex="{0 if key == (current or keys[0]) else -1}"')

        def choose(key: str, *, focus: bool = False) -> None:
            draft.option = key
            draft.write_in = ""
            show()
            if focus:
                ui.run_javascript(f"document.getElementById('c{rows[key].id}')?.focus()")

        def step(key: str, by: int) -> None:
            choose(keys[(keys.index(key) + by) % len(keys)], focus=True)

        group = (
            ui.element("div")
            .classes("w-full")
            .props(f'role="radiogroup" aria-label="Options for {decision.id}"')
        )
        with group:
            for option in decision.options:
                key = option.key
                row = ui.element("div").classes("dg-option").props('role="radio"')
                row.on("click", lambda k=key: choose(k))
                row.on("keydown.space.prevent", lambda k=key: choose(k))
                row.on("keydown.enter.prevent", lambda k=key: choose(k))
                for keyname, by in (("down", 1), ("right", 1), ("up", -1), ("left", -1)):
                    row.on(f"keydown.{keyname}.prevent", lambda k=key, b=by: step(k, b))
                row.mark(f"option:{decision.id}:{key}")
                rows[key] = row
                with row:
                    with ui.row().classes("items-baseline gap-0"):
                        ui.label(f"({key}) {option.label}").classes("dg-option-label")
                        if decision.recommendation == key:
                            ui.label("Recommended").classes("dg-rec")
                    if option.ramifications:
                        ui.label(option.ramifications).classes("dg-ram")
                    for other_id in option.conflicts_with:
                        other = self.decisions.get(other_id)
                        state = describe_answer(other) if other else "not found"
                        ui.label(f"Conflicts with {other_id}, {state}.").classes("dg-ram dg-err")
        show()

    def _gate_picker(self, decision_id: str, decide_by: str) -> None:
        with ui.column().classes("dg-warn gap-1"):
            ui.label(f"No gate matches “{decide_by}”. Which gate is it due at?")
            with ui.row().classes("items-center gap-2"):
                choices = gate_choices(self.state.get("stages", []))
                picker = ui.select(choices, label="Gate").props("dense outlined") \
                    .classes("min-w-[14rem]").mark(f"gate-picker:{decision_id}")  # fmt: skip
                ui.button(
                    "Save", on_click=lambda: self.save_mapping(decide_by, picker.value)
                ).props("flat no-caps").mark(f"save-gate:{decision_id}")

    def proposed(self) -> None:
        extracted = self._extracted()
        if not (extracted or self.drafted or self.clarifications):
            return
        with ui.element("div").classes("dg-gate"):
            ui.label("Proposed by an agent, not in a doc yet")
        for pending in self.clarifications:
            self._clarification(pending)
        for decision in self.drafted:
            self._draft_card(decision)
        for decision in extracted:
            with ui.element("div").classes("dg-entry"):
                ui.label(decision.id).classes("dg-id")
                with ui.column().classes("gap-0"):
                    ui.label(decision.question).classes("dg-question")
                    ui.label("Extracted by an agent; adding it to a doc is not here yet.") \
                        .classes("dg-meta")  # fmt: skip

    def _flags(self, flags: list[str], marker: str) -> None:
        if flags:
            ui.label(
                f"Text in this request looks aimed at an agent: {', '.join(flags)}. "
                "Check the options before adding it."
            ).classes("dg-warn").mark(marker)

    def _clarification(self, pending: PendingClarification) -> None:
        """A clarifying question (S19): the reply re-runs the draft once with the answer."""
        cid = pending.id
        self.replies.setdefault(cid, "")
        with ui.element("div").classes("dg-entry").mark(f"clarification:{cid}"):
            ui.label("?").classes("dg-id")
            with ui.column().classes("gap-0 w-full"):
                ui.label(pending.request.question).classes("dg-question")
                ui.label(f"For {pending.request.doc}. Before drafting, the agent asks:") \
                    .classes("dg-meta")  # fmt: skip
                ui.label(pending.clarification.question).classes("dg-draft mt-1") \
                    .mark(f"asks:{cid}")  # fmt: skip
                self._flags(pending.flags, f"flags:{cid}")
                ui.input("Your answer").bind_value(self.replies, cid) \
                    .props("dense outlined").classes("w-full mt-2") \
                    .mark(f"reply:{cid}")  # fmt: skip
                with ui.row().classes("gap-1 mt-2"):
                    redraft = ui.button(
                        "Re-draft", on_click=lambda: self._steady(self.redraft(cid))
                    )
                    redraft.props("no-caps").mark(f"redraft:{cid}")
                    redraft.set_enabled(self.form.busy is None)
                    discard = ui.button(
                        "Discard", on_click=lambda: self._steady(self.discard_clarification(cid))
                    )
                    discard.props("flat no-caps").mark(f"discard-clarification:{cid}")

    def _draft_card(self, decision: Decision) -> None:
        did = decision.id
        with ui.element("div").classes("dg-entry").mark(f"draft:{did}"):
            ui.label(did).classes("dg-id")
            with ui.column().classes("gap-0 w-full"):
                ui.label(decision.question).classes("dg-question")
                due = gate_title(decision.gate).lower() if decision.gate else "not tied to a gate"
                ui.label(f"Drafted for {decision.source.path}; due {due}.").classes("dg-meta")
                self._flags(decision.input_flags, f"flags:{did}")
                if decision.revised:
                    ui.label("Revised in discussion").classes("dg-rec self-start") \
                        .mark(f"revised:{did}")  # fmt: skip
                for option in decision.options:
                    self._draft_option(decision, option.key)
                if decision.recommendation:
                    reason = f" {decision.reason}" if decision.reason else ""
                    ui.label(f"Recommended: ({decision.recommendation}).{reason}") \
                        .classes("mt-2").mark(f"reason:{did}")  # fmt: skip
                if any(option.scores for option in decision.options):
                    self._scores(decision)
                with ui.row().classes("gap-1 mt-2"):
                    ui.button("Add to doc", on_click=lambda: self._steady(self.preview_add(did))) \
                        .props("no-caps").mark(f"add-draft:{did}")  # fmt: skip
                    ui.button("Discard", on_click=lambda: self._steady(self.discard_draft(did))) \
                        .props("flat no-caps").mark(f"discard-draft:{did}")  # fmt: skip
                self.talks.panel("decision", did, noun="draft", waits="inbox")

    def _draft_option(self, decision: Decision, key: str) -> None:
        option = next(o for o in decision.options if o.key == key)
        with ui.column().classes("dg-option gap-0").style("cursor: default") \
                .mark(f"draft-option:{decision.id}:{key}"):  # fmt: skip
            with ui.row().classes("items-baseline gap-0"):
                ui.label(f"({key}) {option.label}").classes("dg-option-label")
                if decision.recommendation == key:
                    ui.label("Recommended").classes("dg-rec").mark(f"recommended:{decision.id}")
            if option.ramifications:
                ui.label(option.ramifications).classes("dg-ram")
            for other_id in option.conflicts_with:
                other = self.decisions.get(other_id)
                text = (
                    f"Conflicts with {other_id}, {other.question}: {describe_conflict(other)}."
                    if other is not None
                    else f"Conflicts with {other_id}, which is not found."
                )
                ui.label(text).classes("dg-ram dg-err") \
                    .mark(f"conflict:{decision.id}:{key}:{other_id}")  # fmt: skip

    def _scores(self, decision: Decision) -> None:
        """Scores on request (§10.2): hidden until asked for, and kept open across redraws."""
        did = decision.id
        shown = did in self.scores_shown
        toggle = ui.button("Hide scores" if shown else "Show scores").props("flat dense no-caps")
        toggle.classes("self-start mt-1").mark(f"scores:{did}")
        criteria = list(dict.fromkeys(c for o in decision.options for c in o.scores))
        # One row per criterion, one column per option: 1 (poor) to 5 (excellent).
        columns = f"minmax(12rem, 1fr) repeat({len(decision.options)}, 3rem)"
        with ui.element("div").classes("dg-scores dg-sub") as box:
            box.style(f"grid-template-columns: {columns}")
            ui.label("Criterion (1 to 5)").classes("dg-scores-head")
            for option in decision.options:
                ui.label(f"({option.key})").classes("dg-scores-head dg-scores-n") \
                    .mark(f"score:{did}:{option.key}")  # fmt: skip
            for criterion in criteria:
                ui.label(criterion)
                for option in decision.options:
                    value = option.scores.get(criterion)
                    ui.label("-" if value is None else f"{value:g}").classes("dg-scores-n")
        box.set_visibility(shown)

        def flip() -> None:
            self.scores_shown ^= {did}
            now = did in self.scores_shown
            box.set_visibility(now)
            toggle.set_text("Hide scores" if now else "Show scores")

        toggle.on_click(flip)


def register_pages(services: Services) -> None:
    """The stage board at `/`, the inbox at `/projects/{id}`, and the review view (§10.2)."""
    from dogg.ui.activity import activity_pane
    from dogg.ui.board import register_pages as register_board
    from dogg.ui.triage import register_pages as register_review

    register_board(services)
    register_review(services)

    async def show(project: str) -> None:
        page = InboxPage(services, project)
        try:
            await page.load(threads=False)
        except _EXPECTED as exc:
            theme()
            with ui.column().classes("dg-page"):
                ui.label(str(exc)).classes("dg-err")
                ui.link("All projects", "/")
            return
        try:
            await page.load_targets()
        except _EXPECTED as exc:
            ui.notify(f"Could not list the docs a draft may go to: {exc}", type="warning")
        page.build()
        ui.add_body_html(SCROLL_TO_ANCHOR)
        activity_pane(services, project)

    # A long step holds the service lock, and the page waits for it rather than time out.
    @ui.page("/projects/{project}", response_timeout=PAGE_TIMEOUT)
    async def project_page(project: str) -> None:
        await show(project)


def mount(app: Any, services: Services) -> None:
    """Serve the inbox from the API's own app, so both run on 127.0.0.1:7420 (spec §10)."""
    register_pages(services)
    ui.run_with(app, title="dogg.foo", show_welcome_message=False, dark=True)
