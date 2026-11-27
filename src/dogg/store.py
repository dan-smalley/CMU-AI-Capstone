"""ledger.sqlite: the local store (spec §12).

Proposed decisions, gate-key mappings per project, the approval cache (S26), the addressing cache
and discussions. Everything but discussions and local addressing can be rebuilt from the repos.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from dogg.conventions.decisions import normalize_decide_by
from dogg.models import Addressing, Decision, Discussion, Project

# Plain SQL migrations, in order. PRAGMA user_version holds how many have run.
MIGRATIONS = (
    """
    CREATE TABLE proposed_decisions (
        project TEXT NOT NULL,
        id TEXT NOT NULL,
        body TEXT NOT NULL,
        PRIMARY KEY (project, id)
    );
    CREATE TABLE gate_mappings (
        project TEXT NOT NULL,
        decide_by TEXT NOT NULL,
        gate TEXT NOT NULL,
        PRIMARY KEY (project, decide_by)
    );
    CREATE TABLE approvals (
        project TEXT NOT NULL,
        path TEXT NOT NULL,
        branch TEXT NOT NULL,
        lifecycle TEXT NOT NULL,
        commit_sha TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        PRIMARY KEY (project, path, branch)
    );
    CREATE TABLE addressing (
        project TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        body TEXT NOT NULL,
        PRIMARY KEY (project, thread_id)
    );
    CREATE TABLE discussions (
        project TEXT NOT NULL,
        id TEXT NOT NULL,
        body TEXT NOT NULL,
        PRIMARY KEY (project, id)
    );
    """,
    """
    CREATE TABLE projects (
        id TEXT PRIMARY KEY,
        body TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE rejections (
        project TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        PRIMARY KEY (project, thread_id)
    );
    """,
    """
    CREATE TABLE clarifications (
        project TEXT NOT NULL,
        id TEXT NOT NULL,
        body TEXT NOT NULL,
        PRIMARY KEY (project, id)
    );
    """,
)


class StoreError(Exception):
    """The store cannot be used. The message is for the user."""


class ApprovalRecord(BaseModel):
    """A cached approval. The doc's status line is the record (S26); this only saves a re-read."""

    path: str
    branch: str
    lifecycle: Literal["draft", "agreed", "superseded", "retired"]
    commit: str
    content_hash: str


class ProjectRecord(BaseModel):
    """A project dogg.foo was told about. Its step lives in the graph; its docs in the repo."""

    project: Project
    doc_overrides: dict[str, list[str]] = Field(default_factory=dict)  # [project.docs]
    extra_branches: list[str] = Field(default_factory=list)  # [[project]] branches (§7.1)


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # The API serves requests on a thread pool; a lock in the service keeps writes in turn.
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    @classmethod
    def in_state_dir(cls, state: Path) -> Store:
        return cls(state / "ledger.sqlite")

    def close(self) -> None:
        self._conn.close()

    @property
    def version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def journal_mode(self) -> str:
        return str(self._conn.execute("PRAGMA journal_mode").fetchone()[0])

    def _migrate(self) -> None:
        current = self.version
        if current > len(MIGRATIONS):
            raise StoreError(
                f"ledger.sqlite is at schema version {current}, newer than this dogg.foo "
                f"({len(MIGRATIONS)}). Upgrade dogg.foo."
            )
        for number, script in enumerate(MIGRATIONS[current:], start=current + 1):
            self._conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._conn:
            yield self._conn

    # --- Projects ---

    def save_project(self, record: ProjectRecord) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO projects VALUES (?, ?)",
                (record.project.id, record.model_dump_json()),
            )

    def create_project(self, record: ProjectRecord) -> None:
        """Save a new project. A project with that ID already, even from another process, is an
        error rather than a silent replacement."""
        try:
            with self._write() as conn:
                conn.execute(
                    "INSERT INTO projects VALUES (?, ?)",
                    (record.project.id, record.model_dump_json()),
                )
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"A project named {record.project.id!r} already exists.") from exc

    def get_project(self, project: str) -> ProjectRecord | None:
        row = self._conn.execute("SELECT body FROM projects WHERE id = ?", (project,)).fetchone()
        return None if row is None else ProjectRecord.model_validate_json(row[0])

    def list_projects(self) -> list[ProjectRecord]:
        rows = self._conn.execute("SELECT body FROM projects ORDER BY id")
        return [ProjectRecord.model_validate_json(row[0]) for row in rows]

    # --- Proposed decisions ---

    def save_proposed(self, project: str, decision: Decision) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO proposed_decisions VALUES (?, ?, ?)",
                (project, decision.id, decision.model_dump_json()),
            )

    def list_proposed(self, project: str) -> list[Decision]:
        rows = self._conn.execute(
            "SELECT body FROM proposed_decisions WHERE project = ? ORDER BY id", (project,)
        )
        return [Decision.model_validate_json(row[0]) for row in rows]

    def delete_proposed(self, project: str, decision_id: str) -> None:
        with self._write() as conn:
            conn.execute(
                "DELETE FROM proposed_decisions WHERE project = ? AND id = ?",
                (project, decision_id),
            )

    # --- Clarifying questions waiting for the user (S19) ---

    def save_clarification(self, project: str, clarification_id: str, body: str) -> None:
        """`body` is the service's JSON: the draft request and the agent's question."""
        with self._write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO clarifications VALUES (?, ?, ?)",
                (project, clarification_id, body),
            )

    def list_clarifications(self, project: str) -> list[tuple[str, str]]:
        rows = self._conn.execute(
            "SELECT id, body FROM clarifications WHERE project = ? ORDER BY rowid", (project,)
        )
        return [(row[0], row[1]) for row in rows]

    def delete_clarification(self, project: str, clarification_id: str) -> None:
        with self._write() as conn:
            conn.execute(
                "DELETE FROM clarifications WHERE project = ? AND id = ?",
                (project, clarification_id),
            )

    # --- Gate-key mappings ---

    def save_gate_mapping(self, project: str, decide_by: str, gate: str) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO gate_mappings VALUES (?, ?, ?)",
                (project, normalize_decide_by(decide_by), gate),
            )

    def gate_mappings(self, project: str) -> dict[str, str]:
        rows = self._conn.execute(
            "SELECT decide_by, gate FROM gate_mappings WHERE project = ?", (project,)
        )
        return {row[0]: row[1] for row in rows}

    # --- Approval cache ---

    def save_approval(self, project: str, record: ApprovalRecord) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO approvals VALUES (?, ?, ?, ?, ?, ?)",
                (
                    project,
                    record.path,
                    record.branch,
                    record.lifecycle,
                    record.commit,
                    record.content_hash,
                ),
            )

    def get_approval(self, project: str, path: str, branch: str) -> ApprovalRecord | None:
        row = self._conn.execute(
            "SELECT lifecycle, commit_sha, content_hash FROM approvals "
            "WHERE project = ? AND path = ? AND branch = ?",
            (project, path, branch),
        ).fetchone()
        if row is None:
            return None
        return ApprovalRecord(
            path=path, branch=branch, lifecycle=row[0], commit=row[1], content_hash=row[2]
        )

    # --- Addressing cache ---

    def save_addressing(self, project: str, addressing: Addressing) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO addressing VALUES (?, ?, ?)",
                (project, addressing.thread_id, addressing.model_dump_json()),
            )

    def get_addressing(self, project: str, thread_id: str) -> Addressing | None:
        row = self._conn.execute(
            "SELECT body FROM addressing WHERE project = ? AND thread_id = ?",
            (project, thread_id),
        ).fetchone()
        return None if row is None else Addressing.model_validate_json(row[0])

    def delete_addressing(self, project: str, thread_id: str) -> None:
        with self._write() as conn:
            conn.execute(
                "DELETE FROM addressing WHERE project = ? AND thread_id = ?", (project, thread_id)
            )

    def list_addressing(self, project: str) -> dict[str, Addressing]:
        rows = self._conn.execute(
            "SELECT thread_id, body FROM addressing WHERE project = ?", (project,)
        ).fetchall()
        return {thread_id: Addressing.model_validate_json(body) for thread_id, body in rows}

    # --- Rejected triage proposals (S29) ---

    def save_rejection(self, project: str, thread_id: str) -> None:
        """The row waits for the user's own edit; no agent runs on it again by itself."""
        with self._write() as conn:
            conn.execute("INSERT OR IGNORE INTO rejections VALUES (?, ?)", (project, thread_id))

    def clear_rejection(self, project: str, thread_id: str) -> None:
        with self._write() as conn:
            conn.execute(
                "DELETE FROM rejections WHERE project = ? AND thread_id = ?", (project, thread_id)
            )

    def rejected_threads(self, project: str) -> set[str]:
        rows = self._conn.execute(
            "SELECT thread_id FROM rejections WHERE project = ?", (project,)
        ).fetchall()
        return {row[0] for row in rows}

    # --- Discussions ---

    def save_discussion(self, project: str, discussion: Discussion) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO discussions VALUES (?, ?, ?)",
                (project, discussion.id, discussion.model_dump_json()),
            )

    def get_discussion(self, project: str, discussion_id: str) -> Discussion | None:
        row = self._conn.execute(
            "SELECT body FROM discussions WHERE project = ? AND id = ?",
            (project, discussion_id),
        ).fetchone()
        return None if row is None else Discussion.model_validate_json(row[0])

    def list_discussions(self, project: str) -> list[Discussion]:
        rows = self._conn.execute(
            "SELECT body FROM discussions WHERE project = ? ORDER BY id", (project,)
        ).fetchall()
        return [Discussion.model_validate_json(row[0]) for row in rows]

    def settle_draft(self, project: str, draft_id: str, moved: Discussion | None) -> None:
        """Remove an added draft and, when its ID changed, move its discussion to the new ID,
        in one transaction: a crash between the two can't lose the transcript."""
        with self._write() as conn:
            conn.execute(
                "DELETE FROM proposed_decisions WHERE project = ? AND id = ?", (project, draft_id)
            )
            if moved is not None:
                conn.execute(
                    "DELETE FROM discussions WHERE project = ? AND id = ?",
                    (project, f"decision:{draft_id}"),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO discussions VALUES (?, ?, ?)",
                    (project, moved.id, moved.model_dump_json()),
                )

    def delete_discussion(self, project: str, discussion_id: str) -> None:
        with self._write() as conn:
            conn.execute(
                "DELETE FROM discussions WHERE project = ? AND id = ?", (project, discussion_id)
            )
