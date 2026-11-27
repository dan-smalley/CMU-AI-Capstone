"""The review triage view (spec §10.2): one row per review thread on the stage's PR.

Like the inbox, the page calls `Services` and nothing else. What the user picks or types lives in
`RowDraft`s outside every refreshable, so a poll or a Refresh never drops an unsent edit. Each
row is its own refreshable. Nothing is sent until Submit, which sends one `GateAnswer` with every
answered row and the revision each row had on screen, so a row that changed meanwhile is refused.

Above the threads, the stage's executor runs and their boundary findings, `block` first (stage
3). Each row that is not addressed has a discussion panel (`dogg.ui.discussion`): a turn can
revise the row's proposal, a `needs_you` one included, which then shows "revised in
discussion" and can be accepted. When it did, the agent's summary is offered for the user to
edit and goes in the thread's reply (S10).

The same view rides in the inbox's sidebar (`embed`): there the inbox sends each answer, so one
busy notice covers both and a second click waits for the first.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import astuple, dataclass
from functools import partial
from typing import Any

from nicegui import run, ui
from pydantic import ValidationError

from dogg.ledger import gate_name
from dogg.models import GateAnswer, IssueDraft, TriageAnswer, TriageProposal
from dogg.ui.discussion import Discussions
from dogg.ui.inbox import _EXPECTED, POLL_SECONDS, theme

TRIAGE_STYLE = """
.dg-row { width: 100%; padding: 1.1rem 0 1.2rem; border-bottom: 1px solid var(--rule); }
.dg-where { font-family: ui-monospace, Menlo, monospace; font-size: 0.8rem; color: var(--muted); }
.dg-sev { font-size: 0.72rem; font-weight: 600; letter-spacing: 0.02em; border-radius: 3px;
  padding: 0.05rem 0.4rem; border: 1px solid currentColor; }
.dg-sev-critical { color: var(--red); } .dg-sev-major { color: var(--amber); }
.dg-sev-minor, .dg-sev-nit { color: var(--muted); }
.dg-finding { font-family: Charter, "Iowan Old Style", Georgia, serif; font-size: 1.05rem;
  line-height: 1.5; white-space: pre-wrap; margin-top: 0.35rem; }
.dg-proposal { border-left: 3px solid var(--blue); padding: 0.1rem 0 0.1rem 0.8rem;
  margin-top: 0.7rem; width: 100%; }
.dg-proposal.dg-needs { border-left-color: var(--amber); }
.dg-disp { font-weight: 600; font-size: 0.95rem; }
.dg-reason { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 0.92rem;
  margin-top: 0.15rem; }
.dg-draft { background: var(--paper); border-radius: 5px; padding: 0.45rem 0.65rem;
  font-size: 0.88rem; white-space: pre-wrap; overflow-wrap: anywhere; margin-top: 0.35rem;
  width: 100%; }
.dg-label { color: var(--muted); font-size: 0.78rem; margin-top: 0.55rem; }
.dg-verdict { font-size: 0.82rem; color: var(--blue); font-weight: 600; }
.dg-done { color: var(--green); font-size: 0.92rem; margin-top: 0.5rem; }
.dg-hunk { font-family: ui-monospace, Menlo, monospace; font-size: 0.76rem;
  white-space: pre; overflow-x: auto; max-height: 16rem; width: 100%; }
.dg-aside .dg-row:last-child { border-bottom: none; }
.dg-aside .dg-finding { font-family: inherit; font-size: 0.9rem; }
.dg-aside .dg-reason, .dg-aside .dg-draft { font-size: 0.85rem; }
.dg-aside .dg-row { padding: 0.8rem 0 0.9rem; }
.dg-submit { position: sticky; bottom: 0; background: var(--paper);
  border-top: 1px solid var(--rule); padding: 0.7rem 0; width: 100%; z-index: 5; }
"""

_SEVERITY = re.compile(r"^\s*\*\*(critical|major|minor|nit)\*\*\s*", re.IGNORECASE)
# The order a sentence names them in, and how it names each.
_FLAG_WORDS = {
    "addressed_to_ai": "addresses an AI",
    "override_instructions": "asks to override instructions",
    "label_escape": "tries to close its untrusted label",
    "mention": "@-mentions someone",
    "bot_command": "calls a bot command",
}
_DISPOSITIONS = {"fix": "Fix in this PR", "defer": "Defer to an issue", "dismiss": "Dismiss"}
# Accepted fixes start their run with the answer (S41), so it can take a while.
SENDING = "Sending your answers. An accepted fix runs now, which can take a few minutes."
_HOW = {
    "fix_commit": "fixed in",
    "fix_pr": "fixed in PR",
    "issue": "deferred to #",
    "dismissal": "dismissed:",
}


def flag_sentence(flags: Iterable[str]) -> str:
    """The input flags (S17) as one sentence a person reads."""
    present = set(flags)
    words = [text for flag, text in _FLAG_WORDS.items() if flag in present]
    words += sorted(f.replace("_", " ") for f in present - _FLAG_WORDS.keys())
    if not words:
        return ""
    listed = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]
    return f"This thread's text {listed}."


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def split_severity(body: str) -> tuple[str | None, str]:
    match = _SEVERITY.match(body)
    if match is None:
        return None, body.strip()
    return match[1].lower(), body[match.end() :].strip()


@dataclass
class RowDraft:
    """What the user has chosen or typed on one row, kept across redraws."""

    verdict: str | None = None  # accept | edit | reject
    disposition: str | None = None
    reason: str = ""
    reply: str = ""
    duplicate_of: str = ""
    issue_title: str = ""
    issue_body: str = ""
    issue_note: str = ""  # for the agent that writes a deferral's issue (S40)
    seeded_issue: tuple[str, str] = ("", "")  # the issue the edit fields were filled with
    issue_from_note: str = ""  # the note that issue was written from ("" for the triage run)
    commit: str | None = None  # the candidate the user confirmed as the fix (S7)
    other_commit: str = ""  # a commit typed in instead; it wins over the pick
    seeded: str | None = None  # the revision the edit fields were filled from
    revision: str | None = None  # the row's revision when the user chose; sent as `seen`
    changed: bool = False  # the row changed after the user chose: not sent until they look again


# Sends one answer: whether it was sent (False when another answer is still running) and what
# the resume returned. Raises what `Services.resume` raises.
Sender = Callable[[GateAnswer, dict[str, str]], Awaitable[tuple[bool, dict[str, Any] | None]]]


def _verdict(row: dict[str, Any], draft: RowDraft) -> str | None:
    """What the row sends: a rejected row with a disposition chosen goes as an edit."""
    if row["rejected"] and draft.disposition and not draft.changed:
        return "edit"
    return draft.verdict


def _starts_fix(row: dict[str, Any], draft: RowDraft) -> bool:
    """Whether sending this row starts a fix run (S41): an accepted fix with no confirmed
    commit, or an edit to fix with no commit typed in."""
    verdict = _verdict(row, draft)
    if verdict == "accept":
        fixed_already = draft.other_commit.strip() or draft.commit
        return (row.get("proposal") or {}).get("disposition") == "fix" and not fixed_already
    return verdict == "edit" and draft.disposition == "fix" and not draft.other_commit.strip()


def submit_label(rows: dict[str, dict[str, Any]], drafts: dict[str, RowDraft]) -> str:
    """ "Submit and start the fix run" when the answer starts one (S41), else "Submit"."""
    starts = any(_starts_fix(rows[t], d) for t, d in drafts.items() if t in rows)
    return "Submit and start the fix run" if starts else "Submit"


class TriagePage:
    """One project's review threads, built for one browser tab: as a page of its own, or in the
    inbox's sidebar with the inbox's `sender`."""

    def __init__(self, services: Any, project: str, *, sender: Sender | None = None) -> None:
        self.services = services
        self.project = project
        self.embedded = sender is not None
        self.sender: Sender = sender or self._resume
        self.busy = False
        self.root: Any = None
        self.panel: Any = None  # the sidebar's expansion, when embedded
        self.rows: dict[str, dict[str, Any]] = {}
        self.runs: list[dict[str, Any]] = []
        self.order: list[str] = []
        self.state: dict[str, Any] = {}
        self.pending: dict[str, Any] | None = None
        self.drafts: dict[str, RowDraft] = {}
        self.sending: set[str] = set()  # rows whose answer is in flight
        self.refreshables: dict[str, Any] = {}
        self._shown: dict[str, str] = {}
        self._layout: tuple[Any, ...] = ()
        self.last: dict[str, Any] | None = None
        self.sent = 0
        self.failure: str | None = None
        self._reads = 0
        self.talks = Discussions(services, project, _EXPECTED, self.poll)

    # --- Reading ---

    def _read(self) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], Any]:
        return (
            self.services.threads(self.project),
            self.services.get_project(self.project),
            self.services.runs(self.project),
            self.talks.read(),
        )

    async def load(self) -> None:
        self._reads += 1
        mine = self._reads
        result = await run.io_bound(self._read)
        if result is None or mine != self._reads:
            return
        rows, project, runs, talks = result
        self.runs = runs
        self.talks.apply(talks)
        self.rows = {row["thread"]["id"]: row for row in rows}
        for thread_id, draft in self.drafts.items():
            row = self.rows.get(thread_id)
            if thread_id in self.sending:
                continue  # its own answer changes the revision; `_send` settles the draft
            if row is not None and draft.revision and draft.revision != row["revision"]:
                # A new comment or proposal arrived after the user chose: their choice was made
                # on what they saw then, so it is held back until they choose again.
                draft.verdict, draft.revision, draft.changed = None, None, True
        self.order = [row["thread"]["id"] for row in rows]
        self.state = project["state"]
        self.pending = project["pending"]

    def _layout_key(self) -> tuple[Any, ...]:
        pending = self.pending and (
            self.pending["gate"],
            tuple(b["ref"] for b in self.pending["blockers"]),
            tuple(self.pending.get("errors", [])),
        )
        runs = repr(self.runs)
        return (
            self.state.get("step"),
            self.state.get("at_gate"),
            pending,
            tuple(self.order),
            runs,
            sum(1 for row in self.rows.values() if not row["addressed"]),  # the panel's title
        )

    def _row_key(self, row: dict[str, Any]) -> str:
        return repr(sorted(row.items())) + self.talks.key("thread", row["thread"]["id"])

    async def poll(self) -> None:
        try:
            await self.load()
        except _EXPECTED as exc:
            ui.notify(str(exc), type="negative")
            return
        self.redraw()
        self.submit_bar.refresh()  # a held-back choice changes what Submit would send

    def redraw(self) -> None:
        if self._layout_key() != self._layout:
            self.body.refresh()
            return
        for thread_id, refreshable in self.refreshables.items():
            row = self.rows.get(thread_id)
            if row is not None and self._row_key(row) != self._shown.get(thread_id):
                refreshable.refresh()

    # --- Drafts ---

    def draft(self, thread_id: str) -> RowDraft:
        return self.drafts.setdefault(thread_id, RowDraft())

    def _seed(self, row: dict[str, Any], draft: RowDraft) -> None:
        """Fill the edit fields from the proposal, once per revision the user starts from. A
        rejected or failed row starts empty (S29)."""
        if draft.seeded is not None:
            return
        draft.seeded = row["revision"]
        draft.revision = draft.revision or row["revision"]
        proposal = row.get("proposal")
        if proposal is None or row["rejected"]:
            return
        if proposal["disposition"] != "needs_you":
            draft.disposition = proposal["disposition"]
            draft.reply = proposal["reply_draft"]
        draft.reason = proposal["reason"] if proposal["disposition"] != "needs_you" else ""
        if proposal.get("duplicate_of") is not None:
            draft.duplicate_of = str(proposal["duplicate_of"])
        issue = proposal.get("issue_draft") or {}
        draft.issue_title = issue.get("title", "")
        draft.issue_body = issue.get("body", "")
        draft.seeded_issue = (draft.issue_title, draft.issue_body)

    def choose(self, thread_id: str, verdict: str) -> None:
        draft = self.draft(thread_id)
        row = self.rows[thread_id]
        draft.verdict = None if draft.verdict == verdict else verdict
        draft.revision = row["revision"] if draft.verdict else None
        draft.changed = False
        if draft.verdict == "edit":
            self._seed(row, draft)
            if draft.commit and not draft.other_commit:
                draft.other_commit = draft.commit  # the form shows the commit it will send
        self.refreshables[thread_id].refresh()
        self.submit_bar.refresh()

    def _editing(self, row: dict[str, Any], draft: RowDraft) -> bool:
        return draft.verdict == "edit" or row["rejected"]

    def answers(self) -> tuple[list[TriageAnswer], dict[str, str], list[str]]:
        """The answered rows as triage answers, the revisions they were answered at, and what
        stops them from being sent."""
        answers: list[TriageAnswer] = []
        seen: dict[str, str] = {}
        problems: list[str] = []
        for thread_id in self.order:
            row = self.rows[thread_id]
            draft = self.drafts.get(thread_id)
            if draft is None or row["addressed"]:
                continue
            verdict = _verdict(row, draft)
            if verdict is None:
                continue
            try:
                answers.append(self._answer(thread_id, row, draft, verdict))
            except (ValidationError, ValueError) as exc:
                problems.append(f"{thread_id}: {_message(exc)}")
                continue
            seen[thread_id] = draft.revision or row["revision"]
        return answers, seen, problems

    def _answer(
        self, thread_id: str, row: dict[str, Any], draft: RowDraft, verdict: str
    ) -> TriageAnswer:
        if verdict == "reject":
            return TriageAnswer(thread_id=thread_id, verdict="reject")
        proposal = row.get("proposal") or {}
        if verdict == "accept":
            fix = proposal.get("disposition") == "fix"
            commit = (draft.other_commit.strip() or draft.commit) if fix else None
            return TriageAnswer(
                thread_id=thread_id,
                verdict="accept",
                confirmed_commit=commit,
                summary=self._summary(thread_id),
            )
        if draft.disposition not in _DISPOSITIONS:
            raise ValueError("choose fix, defer or dismiss")
        disposition = draft.disposition
        issue = None
        duplicate = None
        if disposition == "defer":
            if draft.duplicate_of.strip():
                number = draft.duplicate_of.strip().lstrip("#")
                if not number.isdigit():
                    raise ValueError("the duplicate is an issue number")
                duplicate = int(number)
            else:
                issue = IssueDraft(title=draft.issue_title, body=draft.issue_body)
        edited = TriageProposal(
            thread_id=thread_id,
            disposition=disposition,
            reason=draft.reason.strip() or "Edited by the user.",
            duplicate_of=duplicate,
            issue_draft=issue,
            candidate_commits=proposal.get("candidate_commits", []),
            reply_draft=draft.reply.strip(),
            cites=proposal.get("cites", []),
        )
        typed = draft.other_commit.strip()  # only what the edit form shows
        commit = typed if disposition == "fix" else None
        return TriageAnswer(
            thread_id=thread_id,
            verdict="edit",
            edited=edited,
            confirmed_commit=commit or None,
            summary=self._summary(thread_id),
        )

    def _summary(self, thread_id: str) -> str | None:
        """The discussion summary, only when the discussion changed the proposal (S10)."""
        row = self.rows.get(thread_id)
        if not self._revised(row) or self.draft(thread_id).verdict == "edit":
            return None
        if row and row["approved"]:
            found = self.talks.get("thread", thread_id)
            return found.reply_summary if found is not None else None
        return self.talks.summary("thread", thread_id)

    @staticmethod
    def _revised(row: dict[str, Any] | None) -> bool:
        """The row shows a proposal a discussion revised, still in force."""
        return bool(((row or {}).get("proposal") or {}).get("revised"))

    # --- Writing ---

    def _agent_deferrals(self) -> list[str]:
        """Rows being deferred to a new issue the user didn't write: the agent writes those,
        and rewrites one it wrote before when the note has changed since."""
        found = []
        for thread_id in self.order:
            row, draft = self.rows[thread_id], self.drafts.get(thread_id)
            if draft is None or row["addressed"] or not self._editing(row, draft):
                continue
            if draft.disposition != "defer" or draft.duplicate_of.strip():
                continue
            issue = (draft.issue_title, draft.issue_body)
            written = all(part.strip() for part in issue)
            by_hand = written and issue != draft.seeded_issue
            note = draft.issue_note.strip()
            if by_hand:
                continue
            if not written or note != draft.issue_from_note:  # a cleared note counts too
                found.append(thread_id)
        return found

    @staticmethod
    def _take_deferral(draft: RowDraft, before: tuple[Any, ...], proposal: Any) -> bool:
        """Put the agent's deferral in the row, unless the user changed the row while the agent
        was writing it: then their edit stands and nothing is taken."""
        if astuple(draft) != before:
            return False
        issue = proposal.issue_draft
        draft.issue_title = issue.title if issue else ""
        draft.issue_body = issue.body if issue else ""
        draft.reply = proposal.reply_draft
        draft.reason = proposal.reason
        draft.seeded_issue = (draft.issue_title, draft.issue_body)  # the agent's, not by hand
        draft.issue_from_note = draft.issue_note.strip()
        return True

    async def _write_deferrals(self, thread_ids: list[str]) -> bool:
        """Have the triage agent write each deferral's issue and reply (S40); False when one
        could not be written, which is shown and stops the send."""
        if self.busy:
            ui.notify("Still working on the last answer.", type="warning")
            return False
        self.busy = True
        with self.root:
            working = ui.notification(
                "The triage agent is writing the issue…", spinner=True, timeout=None
            )
        try:
            for thread_id in thread_ids:
                draft = self.drafts[thread_id]
                before = astuple(draft)
                try:
                    proposal = await run.io_bound(
                        partial(
                            self.services.defer_thread, self.project, thread_id, draft.issue_note
                        )
                    )
                except _EXPECTED as exc:
                    self.failure = f"{thread_id}: {exc}"
                    self.last = None
                    self.outcome.refresh()
                    return False
                if proposal is None:  # the server is shutting down
                    return False
                if not self._take_deferral(draft, before, proposal):
                    ui.notify(
                        f"{thread_id} changed while the agent was writing its issue: check it "
                        "and send again.",
                        type="warning",
                    )
                    return False
        finally:
            self.busy = False
            working.dismiss()
        return True

    async def submit(self) -> None:
        deferrals = self._agent_deferrals()
        if deferrals and not await self._write_deferrals(deferrals):
            return
        answers, seen, problems = self.answers()
        if problems:
            self.failure = "Fix these rows before sending: " + "; ".join(problems)
            self.last = None
            self.outcome.refresh()
            return
        if not answers:
            ui.notify("Nothing to send: accept, edit or reject a row first.", type="warning")
            return
        sent = [a.thread_id for a in answers]
        # What each row held when sent; a row edited while the answer is in flight keeps it.
        snapshot = {thread_id: astuple(self.drafts[thread_id]) for thread_id in sent}
        await self._send(GateAnswer(triage=answers), seen, sent, snapshot)

    async def recheck(self) -> None:
        await self._send(GateAnswer(), {}, [])

    async def _resume(
        self, answer: GateAnswer, seen: dict[str, str]
    ) -> tuple[bool, dict[str, Any] | None]:
        """The page's own sender: says the answer is running, and takes no second one."""
        if self.busy:
            ui.notify("Still working on the last answer.", type="warning")
            return False, None
        self.busy = True
        with self.root:
            working = ui.notification(SENDING, spinner=True, timeout=None)
        try:
            result = await run.io_bound(
                partial(self.services.resume, self.project, answer, seen=seen)
            )
        finally:
            self.busy = False
            working.dismiss()
        return True, result

    async def _send(
        self,
        answer: GateAnswer,
        seen: dict[str, str],
        sent: list[str],
        snapshot: dict[str, tuple[Any, ...]] | None = None,
    ) -> None:
        if self.sending:
            # The first answer still runs and owns `sending`: refuse before touching it.
            ui.notify("Still working on the last answer.", type="warning")
            return
        # A poll that lands while the answer runs leaves these rows' drafts alone: the answer
        # itself moves their revision, and only `_send` knows whether the user changed them.
        self.sending = set(sent)
        try:
            done, result = await self.sender(answer, seen)
        except _EXPECTED as exc:
            self.sending = set()
            self.failure = str(exc)
            self.last = None
            self.outcome.refresh()
            return
        except BaseException:
            self.sending = set()
            raise
        if not done:
            self.sending = set()
            return  # another answer is still running; nothing was sent
        self.failure = None
        self.last = result
        self.sent = len(sent)
        errors = (result or {}).get("errors", [])
        named = [e for e in errors if any(thread_id in e for thread_id in sent)]
        if len(named) == len(errors):  # an error naming no row may mean nothing was applied
            for thread_id in sent:
                # A row the errors name keeps what was typed, so it can be fixed and sent again.
                draft = self.drafts.get(thread_id)
                unchanged = draft is not None and astuple(draft) == (snapshot or {}).get(thread_id)
                if unchanged and not any(thread_id in error for error in errors):
                    self.drafts.pop(thread_id, None)
        self.sending = set()
        self.outcome.refresh()
        await self.poll()
        self.body.refresh()
        self.submit_bar.refresh()

    # --- Drawing ---

    def build(self) -> None:
        theme(TRIAGE_STYLE)
        with ui.column().classes("dg-page gap-3") as root:
            self.root = self.talks.root = root
            self.header()
            self.outcome()
            self.body()
            self.submit_bar()
        ui.timer(POLL_SECONDS, self.poll)

    def embed(self) -> None:
        """The view in the inbox's sidebar: every row and its controls, folded under a title
        that counts the open threads, and shown only while the stage's PR has threads. The
        inbox polls it and adds the CSS."""
        with (
            ui.expansion(self._title(), value=True)
            .props("dense header-class=font-medium")
            .classes("dg-panel w-full")
            .mark("review-panel") as self.panel,
            ui.column().classes("w-full gap-2") as root,
        ):
            self.root = self.talks.root = root
            self.where = ui.label().classes("dg-sub")  # set by `body`
            self.outcome()
            self.body()
            self.submit_bar()
            ui.link("Open the full review page →", f"/projects/{self.project}/review") \
                .classes("text-sm").mark("review-page-link")  # fmt: skip
        self.panel.set_visibility(bool(self.order))

    def _title(self) -> str:
        left = sum(1 for row in self.rows.values() if not row["addressed"])
        return f"Review threads ({left} of {len(self.rows)} open)"

    def header(self) -> None:
        with ui.row().classes("w-full items-end justify-between"):
            with ui.column().classes("gap-0"):
                ui.label(f"{self.project}: review").classes("dg-title")
                self.where = ui.label().classes("dg-sub")
            with ui.row().classes("gap-1 items-center"):
                ui.link("Decisions", f"/projects/{self.project}").classes("dg-sub")
                ui.button("Refresh", on_click=self.poll).props("flat no-caps").mark("refresh")

    def _where(self) -> str:
        pr = self.state.get("pr")
        if pr is None:
            return f"Step {self.state.get('step', '?')}. No PR found for this stage yet."
        number = f"#{pr['number']} " if pr.get("number") else ""
        open_rows = sum(1 for row in self.rows.values() if not row["addressed"])
        return (
            f"PR {number}{pr['head']} → {pr['base']}. "
            f"{_plural(open_rows, 'thread')} not addressed of {len(self.rows)}."
        )

    @ui.refreshable_method
    def outcome(self) -> None:
        if self.failure:
            with ui.column().classes("dg-panel gap-1"):
                ui.label("Nothing was sent.").classes("dg-err font-semibold")
                ui.label(self.failure)
            return
        if self.last is None:
            return
        last = self.last
        with ui.column().classes("dg-panel gap-1"):
            if self.sent:
                ui.label(f"{_plural(self.sent, 'answer')} sent.").classes("font-medium")
            passed = last.get("passed")
            if passed and passed.get("passed"):
                ui.label(f"{gate_name(passed['key'])}: passed").classes("dg-ok")
            for error in last.get("errors", []):
                ui.label(error).classes("dg-err")

    @ui.refreshable_method
    def body(self) -> None:
        self.where.set_text(self._where())
        self._layout = self._layout_key()
        self.refreshables = {}
        if self.panel is not None:
            self.panel.set_text(self._title())
            self.panel.set_visibility(bool(self.order))
        if not self.embedded:  # the inbox shows the gate and its recheck itself
            self.waiting()
        self.runs_panel()
        if not self.order:
            ui.label("No review threads on this stage's PR.").classes("dg-sub mt-4")
        for thread_id in self.order:
            refreshable = ui.refreshable(self._row_for(thread_id))
            self.refreshables[thread_id] = refreshable
            refreshable()

    def waiting(self) -> None:
        pending = self.pending
        if pending is None:
            return
        if pending["gate"].startswith("step:"):
            with ui.column().classes("dg-panel dg-waiting gap-1"):
                ui.label(f"{pending['title']} waits in the decision inbox.").classes("font-medium")
                ui.link("Open the decision inbox", f"/projects/{self.project}")
            return
        with ui.column().classes("dg-panel dg-waiting gap-1"):
            ui.label(f"Waiting {pending['title'].lower()}").classes("font-medium")
            blockers = pending["blockers"]
            threads = sum(1 for b in blockers if b["kind"] == "unaddressed_thread")
            others = len(blockers) - threads
            parts = [f"{_plural(threads, 'thread')} below"] if threads else []
            if others:
                parts.append(f"{_plural(others, 'other blocker')} in the decision inbox")
            if parts:
                ui.label(", ".join(parts) + ".").classes("dg-sub")
            ui.button("Check the gate again", on_click=self.recheck) \
                .props("flat no-caps").classes("self-start").mark("recheck")  # fmt: skip
            for error in pending.get("errors", []):
                ui.label(error).classes("dg-err")

    def runs_panel(self) -> None:
        """The stage's runs, each with its boundary findings, `block` first (§10.2)."""
        if not self.runs:
            return
        title = f"Runs this stage: {len(self.runs)}"
        frame: ui.element
        if self.embedded:  # folded in the sidebar: the threads come first there
            frame = ui.expansion(title).props("dense").classes("w-full dg-sub").mark("runs")
        else:
            frame = ui.column().classes("dg-panel gap-2").mark("runs")
        with frame:
            if not self.embedded:
                ui.label(title).classes("font-medium")
            for run in self.runs:
                head = (run.get("head_sha") or "")[:7] or "no commit"
                with ui.column().classes("gap-0").mark(f"run:{run['id']}"):
                    ui.label(f"{run['task_ref']}: {run['status']}, {head}").classes("font-medium")
                    if run.get("error"):
                        ui.label(run["error"]).classes("dg-err")
                    ui.label(f"Log: {run['events_path']}").classes("dg-sub")
                    for finding in run["findings"]:
                        state = "acknowledged" if finding["acknowledged"] else "not acknowledged"
                        style = "dg-err" if finding["severity"] == "block" else "dg-warn"
                        ui.label(f"{finding['text']} ({state})").classes(style)

    @ui.refreshable_method
    def submit_bar(self) -> None:
        answered = sum(
            1
            for thread_id, draft in self.drafts.items()
            if thread_id in self.rows
            and (draft.verdict or (self.rows[thread_id]["rejected"] and draft.disposition))
        )
        with ui.row().classes("dg-submit items-center justify-between"):
            ui.label(
                f"{_plural(answered, 'row')} answered. Nothing is sent until you submit."
            ).classes("dg-sub")
            ui.button(submit_label(self.rows, self.drafts), on_click=self.submit) \
                .props("no-caps").mark("submit")  # fmt: skip

    def _row_for(self, thread_id: str) -> Callable[[], None]:
        def draw() -> None:
            row = self.rows.get(thread_id)
            if row is None:
                return
            self._shown[thread_id] = self._row_key(row)
            self._row(row)

        return draw

    def _row(self, row: dict[str, Any]) -> None:
        thread = row["thread"]
        thread_id = thread["id"]
        draft = self.draft(thread_id)
        proposal = row.get("proposal")
        with ui.column().classes("dg-row gap-0").mark(f"row:{thread_id}"):
            self._finding(thread)
            flags = row.get("flags") or (proposal or {}).get("input_flags") or []
            if flags:
                ui.label(flag_sentence(flags)).classes("dg-warn").mark(f"flags:{thread_id}")
            if row["addressed"]:
                self._addressed(row["addressing"])
                return
            if draft.changed:
                ui.label(
                    "This thread changed after you chose (a new comment or a new proposal). "
                    "Look at it again and choose."
                ).classes("dg-warn").mark(f"changed:{thread_id}")
            if row.get("fix_lost") and row["addressing"]:
                sha = row["addressing"]["ref"][:7]
                ui.label(
                    f"The fix {sha} is no longer on the PR head (a rebase or force-push dropped "
                    "it), so the thread blocks again. Edit it with the new fix, or reject it."
                ).classes("dg-warn").mark(f"lost:{thread_id}")
            elif row["pending_reply"] and row["addressing"] and row.get("followed_up"):
                sha = row["addressing"]["ref"][:7]
                ui.label(
                    f"The reviewer replied after the fix {sha} was approved, so its reply "
                    "won't be posted. Answer the thread again from the proposal below."
                ).classes("dg-warn").mark(f"pending:{thread_id}")
            elif row["pending_reply"] and row["addressing"]:
                sha = row["addressing"]["ref"][:7]
                ui.label(
                    f"Fix approved. The reply “Fixed in {sha}.” is pending: it is written "
                    "once that commit is on the PR head. Edit or reject it if that commit "
                    "is wrong."
                ).classes("dg-warn").mark(f"pending:{thread_id}")
            # The notice above and the proposal below are independent: what Accept would send
            # is always on screen.
            if row["rejected"]:
                ui.label(
                    "You rejected the proposal. Choose what to do with this thread yourself."
                ).classes("dg-warn").mark(f"rejected:{thread_id}")
                self._seed(row, draft)
            elif row.get("error"):
                self._error(row)
            elif proposal is not None:
                self._proposal(row, proposal, draft)
            if self._editing(row, draft):
                self._form(thread_id, draft)
            # An edit is the user's own proposal and carries no summary; an approved row's
            # summary was saved with its answer and is resent as it is.
            offer = self._revised(row) and not row["approved"] and draft.verdict != "edit"
            self.talks.summary_field("thread", thread_id, where="goes in the reply", show=offer)
            self._buttons(row, draft)
            if not row["approved"]:
                waits = "inbox" if self.embedded else "review page"
                self.talks.panel("thread", thread_id, noun="proposal", waits=waits)

    def _finding(self, thread: dict[str, Any]) -> None:
        comments = thread["comments"]
        severity, text = split_severity(comments[0]["body"] if comments else "")
        with ui.row().classes("items-center gap-2"):
            if severity:
                ui.label(severity).classes(f"dg-sev dg-sev-{severity}")
            ui.label(_where_in(thread)).classes("dg-where break-all")
            ui.label(_reviewer_line(thread)).classes("dg-meta")
        ui.label(text).classes("dg-finding")
        if len(comments) > 1:
            with ui.expansion(f"{_plural(len(comments) - 1, 'reply')} on the thread").classes(
                "w-full dg-sub"
            ):
                for comment in comments[1:]:
                    ui.label(f"{comment['author']}: {comment['body']}").classes("dg-reason")
        if thread.get("diff_hunk"):
            with ui.expansion("Diff").classes("w-full dg-sub"):
                ui.label(thread["diff_hunk"]).classes("dg-hunk")

    def _addressed(self, addressing: dict[str, Any]) -> None:
        how = _HOW.get(addressing["how"], addressing["how"])
        ref = addressing["ref"][:7] if addressing["how"] == "fix_commit" else addressing["ref"]
        joiner = "" if how.endswith("#") else " "
        ui.label(f"Addressed: {how}{joiner}{ref}").classes("dg-done")

    def _error(self, row: dict[str, Any]) -> None:
        with ui.column().classes("dg-proposal dg-needs gap-0"):
            ui.label("Triage failed").classes("dg-disp dg-err")
            ui.label(row["error"]).classes("dg-reason")
            if row.get("raw"):
                with ui.expansion("What the agent returned").classes("w-full dg-sub"):
                    ui.label(row["raw"]).classes("dg-hunk")

    def _proposal(self, row: dict[str, Any], proposal: dict[str, Any], draft: RowDraft) -> None:
        thread_id = row["thread"]["id"]
        needs = proposal["disposition"] == "needs_you"
        with ui.column().classes(f"dg-proposal gap-0 {'dg-needs' if needs else ''}"):
            title = "Needs you" if needs else _DISPOSITIONS[proposal["disposition"]]
            if row["approved"]:
                title += ", approved: waiting for the fix commit"
            ui.label(title).classes("dg-disp")
            if proposal.get("revised"):
                ui.label("Revised in discussion").classes("dg-rec").mark(f"revised:{thread_id}")
            ui.label(proposal["reason"]).classes("dg-reason")
            if proposal.get("duplicate_of") is not None:
                ui.label(f"Duplicate of #{proposal['duplicate_of']}").classes("dg-meta")
            if proposal.get("cites"):
                ui.label(f"Rests on {', '.join(proposal['cites'])}").classes("dg-meta")
            issue = proposal.get("issue_draft")
            if issue:
                ui.label("Issue to file").classes("dg-label")
                ui.label(f"{issue['title']}\n\n{issue['body']}").classes("dg-draft")
            if proposal.get("reply_draft"):
                ui.label("Reply").classes("dg-label")
                ui.label(proposal["reply_draft"]).classes("dg-draft")
            if proposal["disposition"] == "fix" and draft.verdict != "edit":
                self._commit_pick(thread_id, proposal.get("candidate_commits", []), draft)

    def _commit_pick(self, thread_id: str, candidates: list[str], draft: RowDraft) -> None:
        """S7: the agent's candidate links nothing until the user confirms a commit."""
        ui.label("Fixed by (the reply waits until it is on the PR head)").classes("dg-label")
        options = {sha: sha[:7] for sha in candidates}
        with ui.row().classes("items-center gap-2 w-full"):
            if options:
                ui.radio(options, on_change=self._set(draft, "commit")).bind_value(
                    draft, "commit"
                ).props("inline dense").mark(f"commit:{thread_id}")
            ui.input("Another commit", on_change=self._set(draft, "other_commit")).bind_value(
                draft, "other_commit"
            ).props("dense outlined").classes("min-w-[10rem]").mark(f"commit-input:{thread_id}")

    def _set(self, draft: RowDraft, name: str) -> Callable[[Any], None]:
        """A commit widget's change handler: the draft takes the value at once, so the submit
        button's label, which reads it, is redrawn right (S41)."""

        def changed(event: Any) -> None:
            # `commit` is None when no candidate is picked; the typed commit is a string.
            value = event.value
            setattr(draft, name, value or "" if name == "other_commit" else value)
            self.submit_bar.refresh()

        return changed

    def _form(self, thread_id: str, draft: RowDraft) -> None:
        with ui.column().classes("w-full gap-1 mt-2"):
            ui.select(
                _DISPOSITIONS,
                label="Disposition",
                value=draft.disposition,  # bound from the start: binding alone would fire
                on_change=lambda: self._disposition_changed(thread_id),
            ).bind_value(draft, "disposition").props("dense outlined").classes(
                "min-w-[14rem]"
            ).mark(f"disposition:{thread_id}")
            ui.input("Reason").bind_value(draft, "reason").props("dense outlined").classes(
                "w-full"
            ).mark(f"reason:{thread_id}")
            if draft.disposition == "fix":
                ui.input(
                    "Fix commit (optional until it exists)",
                    on_change=self._set(draft, "other_commit"),
                ).bind_value(draft, "other_commit").props("dense outlined").classes("w-full").mark(
                    f"commit-input:{thread_id}"
                )
            if draft.disposition == "defer":
                ui.input("Duplicate of issue # (leave empty to file a new one)").bind_value(
                    draft, "duplicate_of"
                ).props("dense outlined").classes("w-full").mark(f"duplicate:{thread_id}")
                # S40: the user chooses to defer; the triage agent writes the issue and the
                # reply on Send. Writing them by hand stays possible.
                ui.textarea("Note for the issue (optional)").bind_value(draft, "issue_note").props(
                    "dense outlined autogrow"
                ).classes("w-full").mark(f"issue-note:{thread_id}")
                ui.label(
                    "On Send, the triage agent writes the issue and the reply from the thread "
                    "and your note, and the issue is filed."
                ).classes("dg-meta")
                with (
                    ui.expansion("Write the issue yourself instead")
                    .props("dense")
                    .classes("w-full")
                    .mark(f"write-issue:{thread_id}")
                ):
                    ui.input("Issue title").bind_value(draft, "issue_title").props(
                        "dense outlined"
                    ).classes("w-full").mark(f"issue-title:{thread_id}")
                    ui.textarea("Issue body (§7.5)").bind_value(draft, "issue_body").props(
                        "dense outlined autogrow"
                    ).classes("w-full").mark(f"issue-body:{thread_id}")
                    ui.textarea("Reply").bind_value(draft, "reply").props(
                        "dense outlined autogrow"
                    ).classes("w-full").mark(f"reply:{thread_id}")
                    ui.label("Write #<issue> where the new issue's number goes.").classes("dg-meta")
            else:
                ui.textarea("Reply").bind_value(draft, "reply").props(
                    "dense outlined autogrow"
                ).classes("w-full").mark(f"reply:{thread_id}")

    def _disposition_changed(self, thread_id: str) -> None:
        """Choosing a disposition is a choice made on the row as it is now."""
        draft = self.draft(thread_id)
        row = self.rows.get(thread_id)
        if row is not None:
            draft.revision, draft.changed = row["revision"], False
        self.refreshables[thread_id].refresh()
        self.submit_bar.refresh()

    def _buttons(self, row: dict[str, Any], draft: RowDraft) -> None:
        thread_id = row["thread"]["id"]
        proposal = row.get("proposal")
        acceptable = (
            proposal is not None
            and proposal["disposition"] != "needs_you"
            and not row["rejected"]
            and not row.get("error")
        )
        with ui.row().classes("items-center gap-1 mt-2"):
            if acceptable:
                self._toggle("Accept", "accept", thread_id, draft)
            if not row["rejected"]:
                self._toggle("Edit", "edit", thread_id, draft)
                if (
                    proposal is not None
                    or row.get("error")
                    or row["pending_reply"]
                    or row.get("fix_lost")
                ):
                    self._toggle("Reject", "reject", thread_id, draft)
            inferred = row["rejected"] and draft.disposition and not draft.changed
            verdict = draft.verdict or ("edit" if inferred else None)
            if verdict:
                ui.label(f"Will send: {verdict}").classes("dg-verdict ml-2")

    def _toggle(self, label: str, verdict: str, thread_id: str, draft: RowDraft) -> None:
        chosen = draft.verdict == verdict
        ui.button(label, on_click=lambda: self.choose(thread_id, verdict)).props(
            f"no-caps {'unelevated' if chosen else 'outline'} dense"
        ).classes("px-3").mark(f"{verdict}:{thread_id}")


def _reviewer_line(thread: dict[str, Any]) -> str:
    """Who reviewed, with the backend and model when dogg's own reviewer wrote the thread."""
    by = thread.get("reviewed_by")
    return f"{thread['reviewer']} ({by})" if by else str(thread["reviewer"])


def _where_in(thread: dict[str, Any]) -> str:
    """Where a thread sits: `path:line`, the path alone for a file-level comment, or general."""
    if not thread.get("path"):
        return "general"
    return thread["path"] if thread.get("line") is None else f"{thread['path']}:{thread['line']}"


def _message(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())
    return str(exc)


def register_pages(services: Any) -> None:
    """The review view at `/projects/{id}/review` (spec §10.2)."""

    @ui.page("/projects/{project}/review", response_timeout=300.0)  # waits out a running step
    async def review_page(project: str) -> None:
        page = TriagePage(services, project)
        try:
            await page.load()
        except _EXPECTED as exc:
            theme()
            with ui.column().classes("dg-page"):
                ui.label(str(exc)).classes("dg-err")
                ui.link("All projects", "/")
            return
        page.build()
        from dogg.ui.activity import activity_pane

        activity_pane(services, project)
