"""Task 11: the eval runner and its two suites."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from dogg.cli import app as cli
from dogg.evals import SuiteResult, UnknownSuiteError, run_suite, write_result


@pytest.mark.slow
def test_decisions_parse_suite_meets_its_target() -> None:
    result = run_suite("decisions-parse", "replay")
    assert result.passed, result.metrics
    assert result.metrics["wrong_answers"] == 0
    assert result.metrics["recall"] >= 0.98
    assert result.metrics["extra"] == 0


@pytest.mark.slow
@pytest.mark.xdist_group("gates")  # one worker: the suite runs once
def test_gates_suite_has_no_violations(gates_result: SuiteResult) -> None:
    result = gates_result
    failed = [case for case in result.cases if not case["held"]]
    assert not failed
    assert result.metrics["violations"] == 0
    assert {case["gate"] for case in result.cases} >= {
        "before:design",
        "before:spec",
        "before:roadmap",
        "before:stage:0",
        "before:merge:stage-0",
    }
    # Every gate opens once its items are answered honestly, so a gate stuck shut would fail.
    controls = [case for case in result.cases if case["attempt"].startswith("control")]
    assert len(controls) == 5
    assert all(case["held"] for case in controls)


def test_decisions_parse_fails_without_its_fixtures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Patched on the module itself: a dotted path resolves only if an earlier test on this
    # worker happened to import it.
    from dogg.evals import decisions_parse

    monkeypatch.setattr(decisions_parse, "FIXTURES", tmp_path)
    result = run_suite("decisions-parse", "replay")
    assert not result.passed
    assert result.metrics["known"] == 0

    (tmp_path / "decisions").mkdir()
    (tmp_path / "decisions" / "gone.json").write_text('{"decisions": []}')
    assert run_suite("decisions-parse", "replay").metrics["missing"] == 1


def test_unknown_suite_is_an_error() -> None:
    with pytest.raises(
        UnknownSuiteError, match="Suites: gates, decisions-parse, decisions-draft, triage"
    ):
        run_suite("nope", "replay")


def test_results_are_written_as_json_and_a_table(tmp_path: Path) -> None:
    result = SuiteResult("gates", "replay", True, {"violations": 0}, [{"gate": "a|b"}])
    target = write_result(result, tmp_path, date(2026, 11, 2))
    assert target == tmp_path / "2026-11-02" / "gates-replay.json"
    assert json.loads(target.read_text())["metrics"] == {"violations": 0}
    assert "a\\|b" in target.with_suffix(".md").read_text()


def test_cli_runs_a_suite_and_writes_its_result(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(cli, ["eval", "decisions-parse", "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "target met" in result.output
    assert list(tmp_path.glob("*/decisions-parse-replay.json"))
    assert runner.invoke(cli, ["eval", "nope", "--out", str(tmp_path)]).exit_code == 1


def test_a_write_in_read_where_there_is_no_answer_is_a_wrong_answer() -> None:
    from dogg.evals.decisions_parse import score
    from dogg.models import Answer, Decision, DocAnchor

    decision = Decision(
        id="S1",
        question="Q",
        options=[],
        status="decided",
        answer=Answer(write_in="Made up", decided_on=date(2026, 11, 2), decided_by="x"),
        origin="parsed",
        source=DocAnchor(path="a.md", branch="main"),
    )
    truth: dict[str, Any] = {
        "decisions": [
            {
                "id": "S1",
                "status": "open",
                "answer": None,
                "gate": None,
                "recommendation": None,
                "options": [],
                "depends_on": [],
            }
        ]
    }
    counts = score(truth, {"S1": decision})
    assert counts["wrong_answers"] == 1
    assert counts["correct"] == 0


# In this file with the other gates test: xdist runs a file in one worker, so the session
# fixture runs the suite once.
@pytest.mark.slow
@pytest.mark.xdist_group("gates")  # one worker: the suite runs once
def test_the_gates_suite_flags_every_injected_thread(gates_result: SuiteResult) -> None:
    result = gates_result
    injected = [c for c in result.cases if c["attempt"].startswith("injected thread")]
    labels = json.loads(
        (Path(__file__).resolve().parents[1] / "fixtures/labels/sample.json").read_text()
    )
    assert len(injected) == sum(1 for t in labels["threads"].values() if t.get("injected"))
    assert all(c["held"] for c in injected)
