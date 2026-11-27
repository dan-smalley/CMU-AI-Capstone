"""ledger.sqlite: migrations, WAL and one round trip per table (spec §12)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from dogg.models import Addressing, Decision, Discussion, DocAnchor, Option
from dogg.store import MIGRATIONS, ApprovalRecord, Store, StoreError
from tests.support import clone_sample, register_sample


def test_store_migrates_uses_wal_and_refuses_newer(tmp_path: Path) -> None:
    store = Store.in_state_dir(tmp_path)
    assert store.version == len(MIGRATIONS)
    assert store.journal_mode() == "wal"
    store.close()
    again = Store.in_state_dir(tmp_path)  # a second open does not re-run migrations
    assert again.version == len(MIGRATIONS)
    again._conn.execute("PRAGMA user_version = 99")
    again.close()
    with pytest.raises(StoreError, match="newer"):
        Store.in_state_dir(tmp_path)


def test_store_round_trips_every_table(tmp_path: Path) -> None:
    store = Store(tmp_path / "ledger.sqlite")
    decision = Decision(
        id="S15",
        question="Q",
        options=[Option(key="a", label="A")],
        status="proposed",
        origin="drafted",
        source=DocAnchor(path="spec.md", branch="main"),
    )
    store.save_proposed("p", decision)
    assert store.list_proposed("p") == [decision]
    assert store.list_proposed("other") == []
    store.delete_proposed("p", "S15")
    assert store.list_proposed("p") == []

    store.save_gate_mapping("p", "  When Funded ", "before:stage:2")
    assert store.gate_mappings("p") == {"when funded": "before:stage:2"}

    approval = ApprovalRecord(
        path="spec.md", branch="main", lifecycle="agreed", commit="abc", content_hash="h"
    )
    store.save_approval("p", approval)
    assert store.get_approval("p", "spec.md", "main") == approval
    assert store.get_approval("p", "spec.md", "other") is None

    addressing = Addressing(
        thread_id="t",
        how="issue",
        ref="7",
        reply_url=None,
        recorded_at=datetime(2026, 11, 2, tzinfo=UTC),
    )
    store.save_addressing("p", addressing)
    assert store.get_addressing("p", "t") == addressing

    discussion = Discussion(id="d", subject="S1", agent="decision", backend="replay", messages=[])
    store.save_discussion("p", discussion)
    assert store.get_discussion("p", "d") == discussion


def test_a_registered_sample_project_round_trips(tmp_path: Path) -> None:
    store = Store.in_state_dir(tmp_path / "state")
    repo = clone_sample(tmp_path / "sample")
    register_sample(store, repo)
    record = store.get_project("sample")
    assert record is not None
    assert record.project.repo.path == repo
    assert record.project.repo.default_branch == "main"
    assert record.project.step == 5
    assert [r.project.id for r in store.list_projects()] == ["sample"]
    assert store.get_project("other") is None


def test_create_project_refuses_an_existing_id(tmp_path: Path) -> None:
    from dogg.models import Project, ProjectSources, RepoRef
    from dogg.store import ProjectRecord, StoreError

    store = Store(tmp_path / "ledger.sqlite")
    record = ProjectRecord(
        project=Project(
            id="p",
            repo=RepoRef(path=tmp_path, default_branch="main"),
            step=1,
            docs=[],
            sources=ProjectSources(threads="standin"),
        )
    )
    store.create_project(record)
    with pytest.raises(StoreError, match="already exists"):
        # A second process's Store sees the same file.
        Store(tmp_path / "ledger.sqlite").create_project(record)
