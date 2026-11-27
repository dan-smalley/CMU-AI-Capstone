"""Stage 3, Task 1: stage plans read into waves (spec §4.5, S32)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from dogg.conventions.plans import PlanError, PlanTask, parse_stage_plan, waves
from dogg.gitops import read_file_at
from dogg.ledger import Ledger
from dogg.store import Store
from tests.support import PLANNING, clone_sample, register_sample

PLAN_PATH = "docs/superpowers/plans/stage-2.md"


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return clone_sample(tmp_path_factory.mktemp("plans") / "sample")


@pytest.fixture(scope="module")
def stage_2(sample: Path) -> str:
    text = read_file_at(sample, f"origin/{PLANNING}", PLAN_PATH)
    assert text is not None
    return text


def _refs(groups: list[list[PlanTask]]) -> list[list[str]]:
    return [[task.ref for task in group] for group in groups]


def test_parse_reads_tasks_and_dependencies(stage_2: str) -> None:
    tasks = parse_stage_plan(stage_2)
    assert [t.ref for t in tasks] == ["Task 1", "Task 2", "Task 3"]
    assert tasks[0].depends_on == []
    assert tasks[2].depends_on == ["Task 1", "Task 2"]
    assert tasks[0].title
    assert tasks[2].body.startswith("### Task 3")


def test_parse_accepts_other_separators() -> None:
    text = "### Task 1: One\n\nBody\n\n### Task 2 - Two\n"
    assert [(t.ref, t.title) for t in parse_stage_plan(text)] == [
        ("Task 1", "One"),
        ("Task 2", "Two"),
    ]


def test_a_task_without_a_depends_line_has_none() -> None:
    (task,) = parse_stage_plan("### Task 1 — Only\n\nNo dependency line.\n")
    assert task.depends_on is None


def test_waves_follow_dependencies(stage_2: str) -> None:
    assert _refs(waves(parse_stage_plan(stage_2))) == [["Task 1", "Task 2"], ["Task 3"]]


def test_waves_without_dependencies_run_in_order() -> None:
    text = "### Task 1 — A\n\n### Task 2 — B\n\n### Task 3 — C\n"
    assert _refs(waves(parse_stage_plan(text))) == [["Task 1"], ["Task 2"], ["Task 3"]]


def test_circular_dependency_is_an_error() -> None:
    text = "### Task 1 — A\n\n**Depends on:** Task 2\n\n### Task 2 — B\n\n**Depends on:** Task 1\n"
    with pytest.raises(PlanError, match="Task 1"):
        waves(parse_stage_plan(text))


def test_unknown_dependency_is_an_error() -> None:
    text = "### Task 1 — A\n\n**Depends on:** Task 9\n"
    with pytest.raises(PlanError, match="Task 9"):
        waves(parse_stage_plan(text))


def test_ledger_finds_the_stage_plan(tmp_path: Path, stage_2: str) -> None:
    store = Store(tmp_path / "state" / "ledger.sqlite")
    register_sample(store, clone_sample(tmp_path / "sample"))
    ledger = Ledger(tmp_path / "state", store, today=lambda: date(2026, 11, 2))
    found = ledger.stage_plan("sample", "2")
    assert found is not None
    doc, text = found
    assert doc.path == PLAN_PATH
    assert text == stage_2
    assert ledger.stage_plan("sample", "7") is None


def test_a_heading_in_a_fenced_example_is_not_a_task() -> None:
    text = (
        "### Task 1 — Write the guide\n\n**Depends on:** none\n\n"
        "Show this example:\n\n```markdown\n### Task 9 — Example\n\n**Depends on:** Task 7\n```\n\n"
        "### Task 2 — Ship it\n\n**Depends on:** Task 1\n"
    )
    tasks = parse_stage_plan(text)
    assert [t.ref for t in tasks] == ["Task 1", "Task 2"]
    assert "### Task 9 — Example" in tasks[0].body
    assert tasks[0].depends_on == []
    assert _refs(waves(tasks)) == [["Task 1"], ["Task 2"]]


def test_a_duplicate_task_ref_is_an_error() -> None:
    text = "### Task 1 — A\n\n**Depends on:** Task 2\n\n### Task 2 — B\n\n### Task 1 — C\n"
    with pytest.raises(PlanError, match="Task 1 appears more than once"):
        waves(parse_stage_plan(text))


def test_a_fence_marker_with_text_after_it_does_not_close_the_fence() -> None:
    text = (
        "### Task 1 — Guide\n\n```text\n```not-a-close\n### Task 9 — Example\n```\n\n"
        "### Task 2 — Next\n"
    )
    assert [t.ref for t in parse_stage_plan(text)] == ["Task 1", "Task 2"]
