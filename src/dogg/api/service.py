"""The service functions behind the API and the UI (spec §10)."""

from __future__ import annotations

import hashlib
import re
import threading
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi.encoders import jsonable_encoder
from langgraph.types import Command
from pydantic import BaseModel

from dogg.agents.decision import (
    DecisionFactory,
    DraftOutcome,
    DraftRequest,
    draft_decision,
    next_free_id,
)
from dogg.agents.reviewer import ReviewerFactory
from dogg.conventions.discovery import DiscoveryError, discover
from dogg.conventions.shorthand import parse_shorthand
from dogg.discussions import (
    MAX_MESSAGE,
    TurnOutcome,
    deferral_message,
    discuss_decision,
    discuss_thread,
    proposal_hash,
)
from dogg.gitops import GitError, default_branch, git
from dogg.graph.build import BuildFactory
from dogg.graph.conductor import build_graph, open_checkpointer
from dogg.graph.review import Review, TriageFactory
from dogg.graph.state import initial_state
from dogg.ledger import Ledger, LedgerError, gate_title, is_gate_key
from dogg.models import (
    Clarification,
    Decision,
    Discussion,
    DiscussionMessage,
    GateAnswer,
    Project,
    ProjectSources,
    RepoRef,
    TriageProposal,
    discussion_id,
)
from dogg.store import ProjectRecord, Store, StoreError
from dogg.tracing import span

_NOT_SLUG = re.compile(r"[^a-z0-9]+")
_SLUG_MAX = 40


class ServiceError(Exception):
    """A request cannot be met. The message is for the user, the status for the API."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class PendingClarification(BaseModel):
    """A clarifying question waiting for the user's answer, with the request it came from, so
    the answer can re-run the draft (S19)."""

    id: str
    request: DraftRequest
    clarification: Clarification
    flags: list[str] = []


class DraftResult(BaseModel):
    """What one draft pass left: a stored draft, a stored question, or the error to show."""

    decision: Decision | None = None
    clarification: PendingClarification | None = None
    error: str | None = None
    raw: str | None = None
    flags: list[str] = []


def _same_text(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def _already_added(draft: Decision, known: list[Decision]) -> Decision | None:
    """The decision in the draft's doc that a previous add of this draft wrote: open, with the
    same question, options (labels and ramifications), recommendation and gate. A decision that
    only shares a question and labels is a different one, and the draft is added after it."""
    for decision in known:
        if (
            decision.status == "open"
            and decision.source.path == draft.source.path
            and _same_text(decision.question, draft.question)
            and decision.recommendation == draft.recommendation
            and decision.gate == draft.gate
            and len(decision.options) == len(draft.options)
            and all(
                _same_text(a.label, b.label)
                and _same_text(a.ramifications or "", b.ramifications or "")
                for a, b in zip(decision.options, draft.options, strict=True)
            )
        ):
            return decision
    return None


class DiscussionTurn(BaseModel):
    """What one discussion turn left (§10.1): the discussion as saved, and whether the turn
    replaced the item's proposal. An `error` saves nothing, so the user can send it again."""

    discussion: Discussion | None = None
    reply: str = ""
    revised: bool = False
    step_limit: bool = False
    error: str | None = None
    raw: str | None = None
    flags: list[str] = []


def draft_revision(draft: Decision) -> str:
    """What the user saw of a draft: a preview's confirm must match it (a discussion can
    revise the draft in between)."""
    return hashlib.sha256(draft.model_dump_json().encode("utf-8")).hexdigest()[:16]


def _decide_by(gate: str) -> str:
    """The "Decide by" text the parser maps back to `gate` (§2.3). Of the merge gates only
    `before:merge:*` reaches here: `draft_decision` refuses one PR's."""
    return "Before merge" if gate == "before:merge:*" else gate_title(gate)


class AddResult(BaseModel):
    """`confirmed` is false until the user has accepted a step; nothing is saved before that."""

    project_id: str
    inferred_step: int
    confirmed: bool
    pending: dict[str, Any] | None = None


def _slug(text: str) -> str:
    """A project ID from a repo's folder name, when the config gives none."""
    slug = _NOT_SLUG.sub("-", text.casefold()).strip("-")[:_SLUG_MAX].strip("-")
    return slug or "project"


def _config(project: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": project}}


RUN_BRANCH_PREFIX = "dogg/run/"  # executor runs' branches (spec §8.1)


def _heads(repo: Path) -> dict[str, str]:
    lines = git(
        repo, "for-each-ref", "--format=%(objectname) %(refname:short)", "refs/heads"
    ).stdout
    return {name: sha for sha, name in (line.split(" ", 1) for line in lines.splitlines())}


def _all_refs(repo: Path) -> set[str]:
    """Every commit a ref points at: local and remote branches and tags, except executor runs'
    branches, whose commits count as made once they reach a real branch."""
    lines = git(repo, "for-each-ref", "--format=%(objectname) %(refname)").stdout.splitlines()
    return {
        sha
        for sha, ref in (line.split(" ", 1) for line in lines)
        if not ref.startswith(f"refs/heads/{RUN_BRANCH_PREFIX}")
    }


def _new_commits(
    repo: Path, before: dict[str, str], known: set[str] | None = None
) -> list[dict[str, str]]:
    """The commits an answer made, newest first per branch, for the inbox to show (spec §10.2)."""
    made: list[dict[str, str]] = []
    for branch, sha in sorted(_heads(repo).items()):
        if before.get(branch) == sha or branch.startswith(RUN_BRANCH_PREFIX):
            # A run's own branch is internal: its work shows once it reaches the stage branch.
            continue
        # Everything new on the branch: reachable from its head and from no ref that was there
        # before. Remote refs count too: a branch the writer creates from origin's tip must not
        # list origin's older commits as the answer's.
        old = (known or set()) | {
            sha for name, sha in before.items() if not name.startswith(RUN_BRANCH_PREFIX)
        }
        log = git(repo, "log", "--format=%H %s", sha, "--not", *old).stdout
        made += [
            {"branch": branch, "sha": line[:40], "subject": line[41:]} for line in log.splitlines()
        ]
    return made


def _pending(snapshot: Any) -> dict[str, Any] | None:
    for task in snapshot.tasks:
        for pending in task.interrupts:
            value: dict[str, Any] = pending.value
            return value
    return None


class Services:
    def __init__(
        self,
        state: Path,
        *,
        today: Callable[[], date] = date.today,
        doc_overrides: Mapping[str, dict[str, list[str]]] | None = None,
        project_ids: Mapping[Path, str] | None = None,
        project_sources: Mapping[str, ProjectSources] | None = None,
        project_branches: Mapping[str, list[str]] | None = None,
        triage: TriageFactory | None = None,
        build: BuildFactory | None = None,
        reviewer: ReviewerFactory | None = None,
        decision: DecisionFactory | None = None,
        activity_linger: float = 20.0,
    ) -> None:
        """`project_ids` maps a configured repo's resolved path to the ID its overrides use;
        `project_sources` gives a configured project its thread source and reviewers; `triage`
        builds the triage agent's context for a project (without it, steps 11 and 12 are marked
        done by hand); `build` sets up a project's executor runs (without it, step 9 is marked
        done by hand); `reviewer` builds the stand-in's context (without it, step 10 is);
        `decision` builds the decision agent's context (without it, drafting is off)."""
        self.state = state
        self.activity_linger = activity_linger  # seconds the activity pane keeps finished work lit
        self.store = Store.in_state_dir(state)
        self.ledger = Ledger(state, self.store, today=today)
        self._saver = open_checkpointer(state)
        self._triage = triage
        self._decision = decision
        self._graph = build_graph(self.ledger, self._saver, triage, build, reviewer)
        self._overrides = doc_overrides or {}
        self._ids = dict(project_ids or {})
        self._sources = dict(project_sources or {})
        self._branches = {k: list(v) for k, v in (project_branches or {}).items()}
        # The graph and sqlite take one writer at a time, and two answers must not interleave.
        self._lock = threading.RLock()

    def _require(self, project: str) -> ProjectRecord:
        # The store shares one sqlite connection between threads: read it under the lock too.
        with self._lock:
            record = self.store.get_project(project)
        if record is None:
            raise ServiceError(404, f"No project named {project!r}.")
        return record

    # --- Reads ---

    def _summary(self, record: ProjectRecord) -> dict[str, Any]:
        snapshot = self._graph.get_state(_config(record.project.id))
        values = snapshot.values
        pending = _pending(snapshot)
        return {
            "id": record.project.id,
            "path": str(record.project.repo.path),
            "step": values.get("step", record.project.step),
            "roadmap_stage": values.get("roadmap_stage"),
            "at_gate": values.get("at_gate"),
            "finished": values.get("finished", False),
            "blockers": pending["blockers"] if pending else [],
        }

    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._summary(record) for record in self.store.list_projects()]

    def get_project(self, project: str) -> dict[str, Any]:
        self._require(project)
        with self._lock:
            snapshot = self._graph.get_state(_config(project))
        result: dict[str, Any] = {
            "state": jsonable_encoder(snapshot.values),
            "pending": _pending(snapshot),
        }
        return result

    def snapshot(self, project: str) -> dict[str, Any]:
        """The graph state, its pending payload and every decision, read under one lock, so a
        page never pairs a gate with decisions from after it passed."""
        with self._lock:
            result = self.get_project(project)
            result["decisions"] = self.ledger.list_decisions(project)
            result["clarifications"] = self._clarifications(project)
            return result

    def list_decisions(
        self, project: str, *, status: str | None = None, gate: str | None = None
    ) -> list[Decision]:
        self._require(project)
        with self._lock:
            return self.ledger.list_decisions(project, status=status, gate=gate)

    def history(self, project: str) -> list[dict[str, Any]]:
        self._require(project)
        with self._lock:
            return [
                {
                    "checkpoint_id": item.config["configurable"]["checkpoint_id"],
                    "created_at": item.created_at,
                    "next": list(item.next),
                    "step": item.values.get("step"),
                    "at_gate": item.values.get("at_gate"),
                }
                for item in self._graph.get_state_history(_config(project))
            ]

    def _rows(self, project: str) -> list[Any]:
        record = self._require(project)
        if self._triage is None:
            return []
        values = self._graph.get_state(_config(project)).values
        return Review(self._triage(record, self.ledger), self.store, record).rows(values)

    def threads(self, project: str) -> list[dict[str, Any]]:
        """The stage PR's review threads with their proposal, addressing and revision (§10.1)."""
        with self._lock:
            return [row.model_dump(mode="json") for row in self._rows(project)]

    def runs(self, project: str) -> list[dict[str, Any]]:
        """The current stage's executor runs and their boundary findings, `block` first, each
        with its acknowledged state (§10.2)."""
        from dogg.graph.build import run_rows

        record = self._require(project)
        with self._lock:
            values = self._graph.get_state(_config(project)).values
            if not values:
                return []
            stage = values.get("roadmap_stage") or "1"
            return run_rows(
                values.get("runs") or {},
                stage,
                set(values.get("done_actions") or ()),
                Path(record.project.repo.path),
                self.state,
            )

    def parse_shorthand(self, project: str, text: str) -> dict[str, Any]:
        """Parsed answers or errors, with no side effects (spec §10.1)."""
        result = parse_shorthand(text, self.list_decisions(project, status="open"))
        return {
            "answers": [answer.model_dump(mode="json") for answer in result.answers],
            "errors": [
                {"position": error.position, "message": error.message} for error in result.errors
            ],
        }

    # --- Drafting decisions (§5.2, S19, S33) ---

    @property
    def drafting_enabled(self) -> bool:
        """Whether a decision role is configured, so the inbox shows its draft form."""
        return self._decision is not None

    def _clarifications(self, project: str) -> list[PendingClarification]:
        with self._lock:
            rows = self.store.list_clarifications(project)
        return [PendingClarification.model_validate_json(body) for _, body in rows]

    def clarifications(self, project: str) -> list[PendingClarification]:
        """Clarifying questions waiting for the user, oldest first."""
        self._require(project)
        return self._clarifications(project)

    def drafts(self, project: str) -> list[Decision]:
        """Drafted decisions not yet added to a doc."""
        self._require(project)
        with self._lock:
            return [d for d in self.store.list_proposed(project) if d.origin == "drafted"]

    def _draft_targets(self, project: str) -> dict[str, str]:
        """The docs a draft may go to, path to branch: the live spec and plan docs (S33)."""
        docs = self.ledger.list_docs(project)
        return {
            d.path: d.branch
            for d in docs
            if d.kind in {"spec", "plan"} and d.lifecycle in {"draft", "agreed"}
        }

    def draft_targets(self, project: str) -> list[str]:
        """The docs a draft may go to, the spec first."""
        self._require(project)
        with self._lock:
            targets = self._draft_targets(project)
            kinds = {d.path: d.kind for d in self.ledger.list_docs(project)}
        return sorted(targets, key=lambda path: (kinds.get(path) != "spec", path))

    def draft_decision(self, project: str, request: DraftRequest) -> DraftResult:
        """Run the decision agent's draft pass and store what it returns (S33).

        Runs under the service lock, as triage does: the UI's reads wait for the agent.
        """
        record = self._require(project)
        if self._decision is None:
            raise ServiceError(409, "Drafting is off: no decision role is configured.")
        if request.gate is not None and not is_gate_key(request.gate):
            raise ServiceError(422, f"{request.gate!r} is not a gate key.")
        if (
            request.gate is not None
            and request.gate.startswith("before:merge:")
            and (request.gate != "before:merge:*")
        ):
            # A doc's "Decided by" line can say "Before merge", which is every PR's merge gate;
            # it can't name one PR, so one PR's gate would quietly widen to all of them.
            raise ServiceError(
                422, "A drafted decision can be due before every merge, not one PR's."
            )
        with self._lock:
            if request.doc not in self._draft_targets(project):
                raise ServiceError(422, f"{request.doc} is not a live spec or plan doc.")
            with span("action", f"{project} · draft a decision", project):
                outcome = draft_decision(self._decision(record, self.ledger), request)
            return self._keep(project, request, outcome)

    def _keep(self, project: str, request: DraftRequest, outcome: DraftOutcome) -> DraftResult:
        result = DraftResult(error=outcome.error, raw=outcome.raw, flags=outcome.flags)
        if outcome.decision is not None:
            decision = outcome.decision.model_copy(update={"input_flags": outcome.flags})
            self.store.save_proposed(project, decision)
            result.decision = decision
        elif outcome.clarification is not None:
            pending = PendingClarification(
                id=uuid.uuid4().hex[:12],
                request=request,
                clarification=outcome.clarification,
                flags=outcome.flags,
            )
            self.store.save_clarification(project, pending.id, pending.model_dump_json())
            result.clarification = pending
        return result

    def answer_clarification(self, project: str, clarification_id: str, answer: str) -> DraftResult:
        """Re-run the draft with the user's answer (S19). The question is kept until a draft
        comes back, so an error can be retried."""
        record = self._require(project)
        if self._decision is None:
            raise ServiceError(409, "Drafting is off: no decision role is configured.")
        if not answer.strip():
            raise ServiceError(422, "The answer is empty.")
        with self._lock:
            pending = self._find_clarification(project, clarification_id)
            asked = pending.clarification.model_copy(update={"answer": answer.strip()})
            request = pending.request.model_copy(update={"clarification": asked})
            with span("action", f"{project} · answer a clarification", project):
                outcome = draft_decision(self._decision(record, self.ledger), request)
            # The first pass's flags (its input and tool results) stay with the draft (S17).
            flags = sorted(set(pending.flags) | set(outcome.flags))
            result = self._keep(project, request, outcome.model_copy(update={"flags": flags}))
            if result.decision is not None:
                self.store.delete_clarification(project, clarification_id)
            return result

    def discard_clarification(self, project: str, clarification_id: str) -> None:
        self._require(project)
        with self._lock:
            self._find_clarification(project, clarification_id)
            self.store.delete_clarification(project, clarification_id)

    def _find_clarification(self, project: str, clarification_id: str) -> PendingClarification:
        for found_id, body in self.store.list_clarifications(project):
            if found_id == clarification_id:
                return PendingClarification.model_validate_json(body)
        raise ServiceError(404, f"No clarifying question {clarification_id!r} in {project}.")

    def _find_draft(self, project: str, decision_id: str) -> Decision:
        for decision in self.store.list_proposed(project):
            if decision.id == decision_id and decision.origin == "drafted":
                return decision
        raise ServiceError(404, f"No drafted decision {decision_id!r} in {project}.")

    def add_drafted(
        self, project: str, decision_id: str, *, dry_run: bool = True, seen: str | None = None
    ) -> dict[str, Any]:
        """Add a draft to its doc: one `Add S15: …` commit on the doc's branch (§3.2, §6.1).

        A dry run returns the diff. The ID is checked again here: if the doc gained that ID
        since the draft, the draft takes the next free number. Once added, the decision is
        parsed from the doc, `open`, and blocks its gate like any other.
        """
        self._require(project)
        with self._lock:
            draft = self._find_draft(project, decision_id)
            if seen is not None and seen != draft_revision(draft):
                # A discussion revised the draft after its preview: the user never saw this.
                raise ServiceError(
                    409, f"{decision_id} has changed since its preview. Preview it again."
                )
            known = self.ledger.list_decisions(project)  # a doc's S15 hides a stored S15
            added = _already_added(draft, known)
            if added is not None:
                # A retry after a crash between the commit and the draft's removal: the doc has
                # it already, under its own ID, so nothing is written again.
                if not dry_run:
                    self._settle_draft(project, draft.id, added.id)
                return {
                    "id": added.id,
                    "commit": None,
                    "diff": "",
                    "already_added": True,
                    "revision": draft_revision(draft),
                }
            decision = draft
            if any(d.id == draft.id and d.status != "proposed" for d in known):
                family = re.match(r"[A-Z]+", draft.id)
                decision = draft.model_copy(
                    update={"id": next_free_id(known, family[0] if family else "D")}
                )
            if decision.gate and not decision.decide_by_raw:
                decision = decision.model_copy(update={"decide_by_raw": _decide_by(decision.gate)})
            try:
                outcome = self.ledger.add_decision(
                    project, decision, decision.source.path, dry_run=dry_run
                )
            except LedgerError as exc:
                raise ServiceError(409, str(exc)) from exc
            if not dry_run:
                self._settle_draft(project, draft.id, decision.id)
            return {
                "id": decision.id,
                "commit": outcome.commit,
                "diff": outcome.diff,
                "revision": draft_revision(draft),
            }

    def _settle_draft(self, project: str, old: str, new: str) -> None:
        """Remove the added draft; one that took the next free number keeps its discussion
        under the new ID. Both in one store transaction."""
        found = self.store.get_discussion(project, discussion_id("decision", old))
        moved = None
        if found is not None and old != new:
            moved = found.model_copy(update={"id": discussion_id("decision", new), "subject": new})
        self.store.settle_draft(project, old, moved)

    def discard_draft(self, project: str, decision_id: str) -> None:
        self._require(project)
        with self._lock:
            self._find_draft(project, decision_id)
            self.store.delete_proposed(project, decision_id)
            self.store.delete_discussion(project, discussion_id("decision", decision_id))

    # --- Discussions (§3.7, §5.2, S10) ---

    def discussions(self, project: str) -> list[Discussion]:
        """Every discussion kept for the project (S10: the transcripts stay here)."""
        self._require(project)
        with self._lock:
            return self.store.list_discussions(project)

    def discussion(
        self, project: str, kind: Literal["decision", "thread"], item_id: str
    ) -> Discussion | None:
        self._require(project)
        with self._lock:
            return self.store.get_discussion(project, discussion_id(kind, item_id))

    def defer_thread(self, project: str, thread_id: str, note: str = "") -> TriageProposal:
        """The triage agent's deferral of a thread to a new issue, written from the thread and
        the user's optional note (S40). The user chose to defer; the agent writes the issue and
        the reply. Nothing is answered or kept: the caller sends the proposal as an edited
        answer, which files the issue."""
        record = self._require(project)
        if len(note) > MAX_MESSAGE:
            raise ServiceError(422, f"The note is longer than {MAX_MESSAGE} characters.")
        with self._lock:
            if self._triage is None:
                raise ServiceError(409, "Deferring by agent is off: no triage role is configured.")
            row = next((r for r in self._rows(project) if r.thread.id == thread_id), None)
            if row is None:
                raise ServiceError(404, f"No review thread {thread_id!r} in {project}.")
            if row.addressed or row.approved:
                raise ServiceError(409, f"{thread_id} is already answered.")
            ctx = self._triage(record, self.ledger)
            if not ctx.backends:  # the CLI always passes a factory; no role means no backends
                raise ServiceError(409, "Deferring by agent is off: no triage role is configured.")
            with span("action", f"{project} · defer {thread_id}", project):
                outcome = discuss_thread(
                    ctx,
                    row.thread,
                    row.proposal,
                    [],
                    deferral_message(note),
                    discussion_id=discussion_id("thread", thread_id),
                    revise=True,  # a rejected or failed row has no proposal to revise
                )
        proposal = outcome.proposal
        if outcome.error or proposal is None or proposal.disposition != "defer":
            why = outcome.error or "it answered without a deferral"
            raise ServiceError(422, f"The triage agent did not write the issue: {why}")
        if proposal.issue_draft is None:
            raise ServiceError(422, "The triage agent did not write the issue: no issue draft.")
        return proposal

    def discuss(
        self, project: str, kind: Literal["decision", "thread"], item_id: str, message: str
    ) -> DiscussionTurn:
        """One turn with the item's own agent. A revision replaces the pending proposal and is
        marked revised; nothing is answered. Runs under the service lock, as a draft does."""
        record = self._require(project)
        text = message.strip()
        if not text:
            raise ServiceError(422, "The message is empty.")
        if len(text) > MAX_MESSAGE:
            raise ServiceError(422, f"The message is longer than {MAX_MESSAGE} characters.")
        key = discussion_id(kind, item_id)
        base = None  # the graph's own proposal, which a thread revision replaces
        made: str | None = None  # when the triage run that made it read the thread
        with self._lock:
            found = self.store.get_discussion(project, key)
            if kind == "decision":
                if self._decision is None:
                    raise ServiceError(409, "Discussions are off: no decision role is configured.")
                decision = self._discussable_decision(project, item_id)
                ctx = self._decision(record, self.ledger)
                history = found.messages if found else []
                with span("action", f"{project} · discuss {item_id}", project):
                    outcome = discuss_decision(ctx, decision, history, text, discussion_id=key)
                agent: Literal["decision", "triage"] = "decision"
                backend = ctx.backends[0].name if ctx.backends else ""
            else:
                if self._triage is None:
                    raise ServiceError(409, "Discussions are off: no triage role is configured.")
                values = self._graph.get_state(_config(project)).values
                row = next((r for r in self._rows(project) if r.thread.id == item_id), None)
                if row is None:
                    raise ServiceError(404, f"No review thread {item_id!r} in {project}.")
                if row.addressed or row.approved:
                    raise ServiceError(409, f"{item_id} is already answered.")
                tctx = self._triage(record, self.ledger)
                history = found.messages if found else []
                with span("action", f"{project} · discuss {item_id}", project):
                    outcome = discuss_thread(
                        tctx, row.thread, row.proposal, history, text, discussion_id=key
                    )
                agent = "triage"
                backend = tctx.backends[0].name if tctx.backends else ""
                base = (values.get("proposals") or {}).get(item_id)
                made = (values.get("triaged_at") or {}).get(item_id)
            result = DiscussionTurn(
                reply=outcome.reply,
                revised=outcome.revised,
                step_limit=outcome.step_limit,
                error=outcome.error,
                raw=outcome.raw,
                flags=outcome.flags,
                discussion=found,
            )
            if outcome.error is not None:
                return result
            discussion = found or Discussion(id=key, subject=item_id, agent=agent, backend=backend)
            discussion = self._turn(discussion, text, outcome)
            if outcome.decision is not None:
                self.store.save_proposed(project, outcome.decision)
            if outcome.proposal is not None:
                discussion = discussion.model_copy(
                    update={
                        "proposal": outcome.proposal.model_dump(mode="json"),
                        "base": proposal_hash(base, made),
                    }
                )
            self.store.save_discussion(project, discussion)
            result.discussion = discussion
            return result

    def _turn(self, discussion: Discussion, text: str, outcome: TurnOutcome) -> Discussion:
        now = datetime.now(UTC)
        messages = [
            *discussion.messages,
            DiscussionMessage(role="user", text=text, at=now),
            DiscussionMessage(role="agent", text=outcome.reply, at=now, revised=outcome.revised),
        ]
        summary = outcome.summary or discussion.summary
        flags = sorted(set(discussion.flags) | set(outcome.flags))
        return discussion.model_copy(
            update={"messages": messages, "summary": summary, "flags": flags}
        )

    def _discussable_decision(self, project: str, decision_id: str) -> Decision:
        """A draft, or a decision still open in its doc. An answered one is settled."""
        known = self.ledger.list_decisions(project)
        for draft in self.store.list_proposed(project):
            if draft.id == decision_id and draft.origin == "drafted":
                if any(d.id == decision_id and d.status != "proposed" for d in known):
                    # Both would share one discussion: settle the draft (it takes the next
                    # free number when added) before discussing either.
                    raise ServiceError(
                        409,
                        f"The doc now has its own {decision_id}; add or discard the draft "
                        f"{decision_id} first.",
                    )
                return draft
        for decision in known:
            if decision.id == decision_id:
                if decision.status != "open":
                    raise ServiceError(409, f"{decision_id} is {decision.status}, not open.")
                return decision
        raise ServiceError(404, f"No decision {decision_id!r} in {project}.")

    # --- Adding projects ---

    def add_project(
        self,
        path: Path,
        *,
        step: int | None = None,
        project_id: str | None = None,
    ) -> AddResult:
        """Infer the step and return it. With a confirmed `step`, save the project and start it."""
        repo = path.expanduser().resolve()
        slug = project_id or self._ids.get(repo) or _slug(repo.name)
        overrides = self._overrides.get(slug, {})
        try:
            branch = default_branch(repo)
            found = discover(repo, overrides=overrides, extra_branches=self._branches.get(slug, []))
        except (GitError, DiscoveryError) as exc:
            raise ServiceError(422, f"{repo} can't be read as a project: {exc}") from exc
        if step is None:
            return AddResult(project_id=slug, inferred_step=found.step, confirmed=False)
        if not 1 <= step <= 13:
            raise ServiceError(422, f"Step {step} is not between 1 and 13.")
        record = ProjectRecord(
            project=Project(
                id=slug,
                repo=RepoRef(path=repo, default_branch=branch),
                step=step,
                docs=[],
                # Live GitHub threads are Future (S15); unconfigured projects get the stand-in.
                sources=self._sources.get(slug) or ProjectSources(threads="standin"),
            ),
            doc_overrides=overrides,
            extra_branches=self._branches.get(slug, []),
        )
        pending = self._start(record, step, [stage.id for stage in found.stages])
        return AddResult(project_id=slug, inferred_step=found.step, confirmed=True, pending=pending)

    def _invoke(self, project: str, step: object, what: str, arg: Any, config: Any) -> None:
        """Run the graph inside one `action` span: one trace per answer, start or resume, which
        Langfuse shows as one trace in the project's session (S39)."""
        name = f"{project} · step {step} · {what}"
        with span("action", name, project, summary=name):
            self._graph.invoke(arg, config, durability="sync")

    def _start(self, record: ProjectRecord, step: int, stages: list[str]) -> dict[str, Any] | None:
        project = record.project.id
        config = _config(project)
        with self._lock:
            existing = self.store.get_project(project)
            if existing is None:
                try:
                    self.store.create_project(record)
                except StoreError as exc:
                    raise ServiceError(409, str(exc)) from exc
            elif (
                existing.project.repo.path != record.project.repo.path
                or self._graph.get_state(config).values
            ):
                raise ServiceError(409, f"A project named {project!r} already exists.")
            # Otherwise an earlier add stopped before the graph's first checkpoint: start it now.
            self._invoke(project, step, "start", initial_state(project, step, stages), config)
            return _pending(self._graph.get_state(config))

    # --- Gate mappings ---

    def save_gate_mapping(self, project: str, decide_by: str, gate: str) -> None:
        """Map a "Decide by" phrase the parser couldn't place to a gate (spec §2.3).

        Every decision with that phrase is due at that gate from the next read on.
        """
        self._require(project)
        if not decide_by.strip():
            raise ServiceError(422, 'The "Decide by" text is empty.')
        if not is_gate_key(gate):
            raise ServiceError(422, f"{gate!r} is not a gate key.")
        with self._lock:
            self.store.save_gate_mapping(project, decide_by.strip(), gate)

    # --- Answering ---

    def resume(
        self, project: str, answer: GateAnswer, *, seen: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        """Check the answer, resume the graph and return where it stopped (spec §10.1).

        `seen` maps a decision ID to the label of the option the user was shown for it; if the
        doc has since changed what that option says, the answer is refused, not recorded. For
        a review thread it maps the thread ID to the row's `revision`, which changes with the
        thread's comments and the row's proposal.

        Nothing is resumed when the answer can't apply. The graph checks again in `apply_answers`,
        so this is for the message, not the rule.
        """
        repo = self._require(project).project.repo.path
        with self._lock:
            config = _config(project)
            snapshot = self._graph.get_state(config)
            before, known = _heads(repo), _all_refs(repo)
            if _pending(snapshot) is None and snapshot.next:
                # A crash stopped the last answer partway; finish it before reading this one.
                self._invoke(project, snapshot.values["step"], "resume", None, config)
                snapshot = self._graph.get_state(config)
            pending = _pending(snapshot)
            if pending is None:
                raise ServiceError(409, f"{project} is not waiting for an answer.")
            self._check(project, answer, pending, snapshot.values)
            shown = {**answer.seen, **(seen or {})}
            self._check_seen(project, answer, shown)
            # Saved with the answer, so a replay after a crash checks the same revisions.
            answer = answer.model_copy(update={"seen": shown})
            # "sync" saves each checkpoint before the next node runs, so the answer is on disk
            # before apply_answers commits anything.
            command: Command[Any] = Command(resume=answer.model_dump(mode="json"))
            what = f"{pending.get('title') or gate_title(pending['gate'])}: answer"
            self._invoke(project, snapshot.values["step"], what, command, config)
            after = self._graph.get_state(config)
            stopped = _pending(after)
            return {
                "step": after.values["step"],
                "at_gate": after.values["at_gate"],
                "finished": after.values["finished"],
                "passed": jsonable_encoder(after.values["gates"].get(pending["gate"])),
                "pending": stopped,
                "errors": after.values["errors"],
                "commits": _new_commits(repo, before, known),
            }

    def _check_seen(self, project: str, answer: GateAnswer, seen: Mapping[str, str]) -> None:
        if not seen:
            return
        if any(reply.thread_id in seen for reply in answer.triage):
            revisions = {row.thread.id: row.revision for row in self._rows(project)}
            for reply in answer.triage:
                shown = seen.get(reply.thread_id)
                if shown is not None and revisions.get(reply.thread_id) != shown:
                    raise ServiceError(
                        409,
                        f"{reply.thread_id} has changed since it was shown (a new comment or a "
                        "new proposal). Look at it again before answering.",
                    )
        decisions = {d.id: d for d in self.ledger.list_decisions(project)}
        for item in answer.decisions:
            if item.option is None or item.decision_id not in seen:
                continue
            decision = decisions.get(item.decision_id)
            label = next((o.label for o in decision.options if o.key == item.option), None) \
                if decision else None  # fmt: skip
            if label != seen[item.decision_id]:
                now = f"now reads {label!r}" if label is not None else "is gone"
                raise ServiceError(
                    409,
                    f"{item.decision_id}'s option ({item.option}) {now}, not "
                    f"{seen[item.decision_id]!r} as shown. Look at it again before answering.",
                )

    def _check(
        self,
        project: str,
        answer: GateAnswer,
        pending: dict[str, Any],
        values: Mapping[str, Any],
    ) -> None:
        ids = [item.decision_id for item in answer.decisions]
        repeated = sorted({item for item in ids if ids.count(item) > 1})
        if repeated:
            raise ServiceError(422, f"Answered twice: {', '.join(repeated)}.")
        problems = self.ledger.check_answers(project, answer.decisions)
        if problems:
            raise ServiceError(422, " ".join(problem.message for problem in problems))
        waiting = {action["id"] for action in pending["actions"]}
        for reply in answer.actions:
            if reply.action_id not in waiting:
                raise ServiceError(422, f"{reply.action_id} is not waiting for approval.")
        if answer.approvals:
            try:
                docs = {doc.path: doc.lifecycle for doc in self.ledger.list_docs(project)}
            except LedgerError as exc:  # pragma: no cover - the project was just found
                raise ServiceError(404, str(exc)) from exc
            for approval in answer.approvals:
                if docs.get(approval.doc) not in {"draft", "agreed"}:
                    raise ServiceError(422, f"{approval.doc} is not a live doc in this project.")
        threads = [item.thread_id for item in answer.triage]
        repeated = sorted({item for item in threads if threads.count(item) > 1})
        if repeated:
            raise ServiceError(422, f"Answered twice: {', '.join(repeated)}.")
        target = answer.move_to_step
        if target is not None and target >= values["step"]:
            raise ServiceError(422, f"A project moves back only; it is at step {values['step']}.")
