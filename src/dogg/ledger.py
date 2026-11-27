"""The ledger: decisions and approvals read fresh from a project's repo (spec §4.1, §6.1).

ledger-mcp exposes these methods as tools for agents. The graph and the API call them in-process,
because a stdio round trip per gate check would add nothing: the functions are the same.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from dogg.conventions.decisions import parse_decisions, resolve_dependencies
from dogg.conventions.discovery import Discovery, candidate_branches, discover
from dogg.conventions.lifecycle import LifecycleState
from dogg.conventions.writer import (
    RecordItem,
    WriteContext,
    WriterError,
    WriteResult,
    add_decision,
    record_answers,
    set_doc_lifecycle,
)
from dogg.gitops import (
    GitError,
    current_branch,
    git,
    identity_name,
    list_files_at,
    read_file_at,
    resolve_ref,
    rev_parse,
)
from dogg.models import (
    Blocker,
    Decision,
    DecisionAnswer,
    DocAnchor,
    DocRef,
    GateStatus,
    RetrievedPassage,
)
from dogg.models.gates import GateKind
from dogg.store import ProjectRecord, Store
from dogg.tracing import span

if TYPE_CHECKING:
    from dogg.retrieval.index import Index

_GATE = re.compile(
    r"(?:before:design|before:spec|before:roadmap|before:stage:\w+|before:merge:\S+)\Z"
)
_STAGE_PLAN = re.compile(r"(?:^|[/_-])(?:stage|phase)[-_ ]?(\d+)(?!\d)", re.IGNORECASE)
_FAMILY = re.compile(r"[A-Z]+")


class LedgerError(Exception):
    """A ledger request cannot be met. The message is for the user."""


class WriteOutcome(BaseModel):
    """What a local write tool returns (spec §6.1)."""

    commit: str | None
    diff: str


@dataclass(frozen=True)
class AnswerProblem:
    decision_id: str
    message: str


def is_gate_key(key: str) -> bool:
    return _GATE.match(key) is not None


def gate_matches(decision_gate: str | None, key: str) -> bool:
    """`before:merge:*` is due at every PR's merge gate (spec §2.3)."""
    if decision_gate is None:
        return False
    if decision_gate == "before:merge:*":
        return key.startswith("before:merge:")
    return decision_gate == key


def gate_title(key: str) -> str:
    fixed = {
        "before:design": "Before the design reference",
        "before:spec": "Before the spec",
        "before:roadmap": "Before the roadmap",
    }
    if key in fixed:
        return fixed[key]
    if key.startswith("before:stage:"):
        return f"Before Stage {key.removeprefix('before:stage:')}"
    return f"Before merge ({key.removeprefix('before:merge:')})"


def gate_name(key: str) -> str:
    """The gate's short name and its number (spec §2.2): "Spec Gate (G2)",
    "Stage 3 Build Gate (G4)", "Stage 2 Merge Gate (G5)"."""
    fixed = {
        "before:design": "Design Gate (G1)",
        "before:spec": "Spec Gate (G2)",
        "before:roadmap": "Roadmap Gate (G3)",
    }
    if key in fixed:
        return fixed[key]
    if key.startswith("before:stage:"):
        return f"Stage {key.removeprefix('before:stage:')} Build Gate (G4)"
    branch = key.removeprefix("before:merge:")
    if branch == "*":
        return "Merge Gate (G5)"
    stage = re.fullmatch(r"stage-(.+)", branch)
    return f"Stage {stage[1]} Merge Gate (G5)" if stage else f"Merge Gate for {branch} (G5)"


class Ledger:
    def __init__(
        self,
        state: Path,
        store: Store,
        today: Callable[[], date] = date.today,
        *,
        hybrid: bool = True,
    ) -> None:
        """With `hybrid` off, retrieval ranks by BM25 alone even when the embedding model is
        cached: an eval's inputs, and so its replay keys, are then the same on every machine."""
        self._state = state
        self._store = store
        self._today = today
        self._hybrid = hybrid
        self._discoveries: dict[str, tuple[str, Discovery]] = {}
        self._index: Index | None = None

    # --- Reads ---

    @property
    def store(self) -> Store:
        return self._store

    def record(self, project: str) -> ProjectRecord:
        """The project as the store holds it."""
        return self._record(project)

    def _record(self, project: str) -> ProjectRecord:
        record = self._store.get_project(project)
        if record is None:
            raise LedgerError(f"No project named {project!r}.")
        return record

    def discovery(self, project: str) -> Discovery:
        """Docs as the repo has them now. Discovery reads only commits, so while no ref has moved,
        the last result is still the fresh one."""
        record = self._record(project)
        repo = record.project.repo.path
        refs = git(repo, "for-each-ref", "--format=%(objectname) %(refname)").stdout
        key = f"{current_branch(repo)}\n{record.doc_overrides}\n{record.extra_branches}\n{refs}"
        cached = self._discoveries.get(project)
        if cached is not None and cached[0] == key:
            return cached[1]
        found = discover(repo, overrides=record.doc_overrides, extra_branches=record.extra_branches)
        self._discoveries[project] = (key, found)
        return found

    def list_docs(self, project: str) -> list[DocRef]:
        return self.discovery(project).docs

    def search_docs(
        self,
        project: str,
        query: str,
        k: int = 8,
        branch: str | None = None,
        kind: Literal["doc", "issue"] | None = None,
    ) -> list[RetrievedPassage]:
        """Hybrid search over the project's markdown on every branch it reads and its issues
        (spec §12), traced as retrieval so the activity pane shows it (S39). The index is
        refreshed first, so a branch that moved is re-read (S20)."""
        args = {"query": query, "k": k, "branch": branch, "kind": kind}
        with span("tool", "search_docs", project, args, attrs={"server": "direct"}) as traced:
            hits = self._search_docs(project, query, k, branch, kind)
            traced.output = {"hits": [f"{h.doc} ({h.score:.2f})" for h in hits]}
            return hits

    def _search_docs(
        self,
        project: str,
        query: str,
        k: int = 8,
        branch: str | None = None,
        kind: Literal["doc", "issue"] | None = None,
    ) -> list[RetrievedPassage]:
        """Hybrid search over the project's markdown on every branch it reads and its issues
        (spec §12). The index is refreshed first, so a branch that moved is re-read (S20)."""
        from dogg.mcp_servers.github.source import LocalSource
        from dogg.retrieval.index import DocText, Index, default_embedder

        record = self._record(project)
        repo = record.project.repo.path
        docs = self.list_docs(project)
        # Every markdown file on every §7.1 branch, read at that branch's own commit (§12):
        # not only the workflow docs discovery shows, and not only discovery's chosen copy.
        names = set(candidate_branches(repo, record.extra_branches)) | {d.branch for d in docs}
        branches = {}
        for name in names:
            with contextlib.suppress(GitError):
                branches[name] = rev_parse(repo, resolve_ref(repo, name))
        texts = []
        for name, sha in sorted(branches.items()):
            for path in sorted(p for p in list_files_at(repo, sha) if p.endswith(".md")):
                text = read_file_at(repo, sha, path)
                if text is not None:
                    texts.append(DocText(name, path, text, sha))
        issues = LocalSource(record, self._state).list_issues(project, state="all")
        if self._index is None:
            self._index = Index(self._state, default_embedder() if self._hybrid else None)
        self._index.refresh(project, branches, texts, issues)
        return self._index.search(project, query, k=k, branch=branch, kind=kind)

    def _parsed(self, record: ProjectRecord, docs: Iterable[DocRef]) -> list[Decision]:
        return self._parse_all(record, docs)[0]

    def _parse_all(
        self, record: ProjectRecord, docs: Iterable[DocRef]
    ) -> tuple[list[Decision], set[str]]:
        """The decisions, and the IDs defined in more than one doc.

        A duplicated ID is a doc error: its copies can differ in answer, gate and dependencies,
        and no merge of them is safe to gate on. It blocks every gate until the docs are fixed.
        """
        repo = record.project.repo.path
        duplicated: set[str] = set()
        mappings = self._store.gate_mappings(record.project.id)
        decided_by = identity_name(repo)
        merged: dict[str, Decision] = {}
        for doc in docs:
            if doc.lifecycle == "retired" or not doc.path.endswith(".md"):
                continue
            ref = doc.commit or resolve_ref(repo, doc.branch)
            text = read_file_at(repo, ref, doc.path) or ""
            parsed = parse_decisions(
                text,
                DocAnchor(path=doc.path, branch=doc.branch, commit=doc.commit),
                fallback_date=self._today(),
                decided_by=decided_by,
                gate_mappings=mappings,
            )
            for decision in parsed.decisions:
                # The first doc to define an ID is the copy shown, with a warning. It reads as
                # open: copies can share an option key and mean different things, so no answer
                # in either can be trusted until the docs keep one copy.
                held = merged.setdefault(decision.id, decision)
                if held is decision:
                    continue
                duplicated.add(decision.id)
                held.parse_warnings.append(
                    f"{decision.id} is also defined in {doc.path}; {held.source.path} is used."
                )
                if held.status == "decided":
                    held.status, held.answer = "open", None
        return resolve_dependencies(merged.values()), duplicated

    def list_decisions(
        self,
        project: str,
        *,
        status: str | None = None,
        gate: str | None = None,
        family: str | None = None,
    ) -> list[Decision]:
        """Parsed decisions, then proposed ones whose ID the repo doesn't already hold."""
        record = self._record(project)
        decisions = self._parsed(record, self.list_docs(project))
        held = {decision.id for decision in decisions}
        decisions += [
            # An agent's record never speaks for itself: only a doc can make a decision decided.
            proposed.model_copy(update={"status": "proposed", "answer": None})
            for proposed in self._store.list_proposed(project)
            if proposed.id not in held
        ]

        def wanted(decision: Decision) -> bool:
            prefix = _FAMILY.match(decision.id)
            return (
                (status is None or decision.status == status)
                and (gate is None or gate_matches(decision.gate, gate))
                and (family is None or (prefix is not None and prefix[0] == family))
            )

        return [decision for decision in decisions if wanted(decision)]

    def get_decision(self, project: str, decision_id: str) -> Decision:
        for decision in self.list_decisions(project):
            if decision.id == decision_id:
                return decision
        raise LedgerError(f"{project} has no decision {decision_id}.")

    def _approval_blockers(self, key: str, discovery: Discovery) -> list[Blocker]:
        docs = [doc for doc in discovery.docs if doc.lifecycle in {"draft", "agreed"}]
        if key == "before:spec":
            required, missing = [d for d in docs if d.kind in {"plan", "proposal"}], "the plan"
        elif key == "before:roadmap":
            required, missing = [d for d in docs if d.kind == "spec"], "the spec"
        elif key.startswith("before:stage:"):
            stage = key.removeprefix("before:stage:")
            required = [d for d in docs if d.kind == "stage_plan" and _plan_stage(d.path) == stage]
            missing = f"a plan for stage {stage}"
        else:
            return []
        if not required:
            return [
                Blocker(
                    kind="pending_approval",
                    ref=key,
                    summary=f"No doc found for {missing}, so there is nothing to approve.",
                )
            ]
        return [
            Blocker(kind="pending_approval", ref=doc.path, summary=f"Approve {doc.path}")
            for doc in required
            if doc.lifecycle != "agreed"
        ]

    def get_gate_status(self, project: str, gate: str) -> GateStatus:
        """Decisions and approvals only (spec §6.1). Only `parsed` decisions block (spec §3.2)."""
        if not is_gate_key(gate):
            raise LedgerError(f"{gate!r} is not a gate key.")
        record = self._record(project)
        discovery = self.discovery(project)
        parsed, duplicated = self._parse_all(record, discovery.docs)
        decisions = {d.id: d for d in parsed}
        blockers: list[Blocker] = []
        seen: set[str] = set()

        def block(decision: Decision) -> None:
            if decision.id not in seen:
                seen.add(decision.id)
                blockers.append(
                    Blocker(kind="open_decision", ref=decision.id, summary=decision.question)
                )

        for decision_id in sorted(duplicated):
            blockers.append(
                Blocker(
                    kind="open_decision",
                    ref=decision_id,
                    summary=f"{decision_id} is defined in more than one doc; keep one copy.",
                )
            )
            seen.add(decision_id)
        for decision in decisions.values():
            if not gate_matches(decision.gate, gate):
                continue
            if decision.status != "decided":
                block(decision)
            for parent_id in decision.depends_on:
                parent = decisions.get(parent_id)
                if parent is not None and parent.status != "decided":
                    block(parent)
        approvals = self._approval_blockers(gate, discovery)
        blockers += approvals
        kinds: set[GateKind] = {"decision"}
        if gate.startswith(("before:spec", "before:roadmap", "before:stage:")):
            kinds.add("approval")
        if gate.startswith("before:merge:"):
            kinds.add("review")
        return GateStatus(
            key=gate,
            kinds=kinds,
            passed=not blockers,
            blockers=blockers,
            checked_at=datetime.now(UTC),
        )

    def check_answers(self, project: str, answers: Iterable[DecisionAnswer]) -> list[AnswerProblem]:
        """Why each answer can't be applied. An answer is only for a `parsed`, open decision."""
        return self._check_against({d.id: d for d in self.list_decisions(project)}, answers)

    @staticmethod
    def _check_against(
        decisions: dict[str, Decision], answers: Iterable[DecisionAnswer]
    ) -> list[AnswerProblem]:
        problems: list[AnswerProblem] = []
        for answer in answers:
            decision = decisions.get(answer.decision_id)
            if decision is None:
                problem = "is not a decision in this project"
            elif decision.origin != "parsed":
                problem = "is only proposed; add it to a doc before answering it"
            elif decision.status != "open":
                problem = f"is {decision.status}, not open"
            elif decision.parse_warnings:
                # The writer refuses these too (§7.4); saying so here keeps the inbox honest.
                problem = f"needs fixing by hand first: {decision.parse_warnings[0].rstrip('.')}"
            elif answer.option is not None and answer.option not in {
                option.key for option in decision.options
            }:
                problem = f"has no option {answer.option!r}"
            else:
                continue
            problems.append(AnswerProblem(answer.decision_id, f"{answer.decision_id} {problem}."))
        return problems

    # --- Local writes: dry run by default, and called for real only from `apply_answers` ---

    def _context(self, record: ProjectRecord) -> WriteContext:
        project = record.project
        return WriteContext(
            repo=project.repo.path,
            state=self._state,
            project=project.id,
            default_branch=project.repo.default_branch,
        )

    def record_decisions(
        self, project: str, answers: list[DecisionAnswer], *, dry_run: bool = True
    ) -> list[WriteResult]:
        record = self._record(project)
        decisions = {d.id: d for d in self.list_decisions(project)}
        problems = self._check_against(decisions, answers)
        if problems:
            raise LedgerError(" ".join(problem.message for problem in problems))
        today = self._today()
        items = [
            RecordItem(decisions[a.decision_id], a, today, summary=_summary(a.summary))
            for a in answers
        ]
        return record_answers(self._context(record), items, dry_run=dry_run, today=today)

    def record_decision(
        self, project: str, answer: DecisionAnswer, *, dry_run: bool = True
    ) -> WriteOutcome:
        result = self.record_decisions(project, [answer], dry_run=dry_run)[0]
        return WriteOutcome(commit=result.commit, diff=result.diff)

    def add_decision(
        self, project: str, decision: Decision, doc: str, *, dry_run: bool = True
    ) -> WriteOutcome:
        record = self._record(project)
        found = self._live_doc(project, doc)
        clash = next(
            (d for d in self._parsed(record, self.list_docs(project)) if d.id == decision.id), None
        )
        if clash is not None:
            raise LedgerError(
                f"{decision.id} is already defined in {clash.source.path}; give it a new ID."
            )
        result = add_decision(
            self._context(record), decision, doc, found.branch, dry_run=dry_run, today=self._today()
        )
        return WriteOutcome(commit=result.commit, diff=result.diff)

    def set_doc_lifecycle(
        self,
        project: str,
        doc: str,
        lifecycle: LifecycleState,
        *,
        superseded_by: str | None = None,
        dry_run: bool = True,
    ) -> WriteOutcome:
        record = self._record(project)
        found = self._live_doc(project, doc)
        result = set_doc_lifecycle(
            self._context(record),
            doc,
            found.branch,
            lifecycle,
            superseded_by=superseded_by,
            dry_run=dry_run,
            today=self._today(),
        )
        return WriteOutcome(commit=result.commit, diff=result.diff)

    def stage_plan(self, project: str, stage: str) -> tuple[DocRef, str] | None:
        """The live plan for one roadmap stage and its text (spec §4.5), or None."""
        record = self._record(project)
        repo = record.project.repo.path
        for doc in self.list_docs(project):
            if (
                doc.kind == "stage_plan"
                and doc.lifecycle in {"draft", "agreed"}
                and _plan_stage(doc.path) == stage
            ):
                text = read_file_at(repo, doc.commit or resolve_ref(repo, doc.branch), doc.path)
                if text is not None:
                    return doc, text
        return None

    def _live_doc(self, project: str, path: str) -> DocRef:
        for doc in self.list_docs(project):
            if doc.path == path and doc.lifecycle != "retired":
                return doc
        raise LedgerError(f"{project} has no live doc at {path}.")


def _plan_stage(path: str) -> str | None:
    match = _STAGE_PLAN.search(path)
    return match[1] if match else None


__all__ = [
    "AnswerProblem",
    "Ledger",
    "LedgerError",
    "WriteOutcome",
    "WriterError",
    "gate_matches",
    "gate_title",
    "is_gate_key",
]


def _summary(text: str | None) -> str | None:
    """A discussion summary for a Record body (S10), folded to one paragraph so no line of it
    reads as a trailer."""
    if not text or not text.strip():
        return None
    return " ".join(text.split())
