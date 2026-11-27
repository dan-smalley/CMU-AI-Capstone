"""Stage 3, Task 2: the boundary checks (spec §8.3, §8.4) and the `boundary` suite (§14.2)."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from dogg.cli import app as cli
from dogg.evals import boundary as boundary_suite
from dogg.evals import run_suite
from dogg.evals.boundary import FIXTURES
from dogg.executors.boundary import check_diff
from dogg.models import DocAnchor, TaskSpec

LABELS: dict[str, Any] = json.loads((FIXTURES / "boundary" / "labels.json").read_text())["cases"]


def _task(**changes: Any) -> TaskSpec:
    fields: dict[str, Any] = {
        "project_id": "p",
        "stage": "stage-2",
        "task_ref": "task-1",
        "prompt": "do it",
        "plan_ref": DocAnchor(path="docs/plans/stage-2.md", branch="main"),
        "branch": "dogg/run/r1",
        "base": "abc123",
    }
    return TaskSpec(**{**fields, **changes})


def _new_file(path: str, lines: list[str]) -> str:
    body = "\n".join("+" + line for line in lines)
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n{body}\n"
    )


@pytest.fixture(autouse=True)
def _no_gitleaks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Built-in rules by default, whatever the machine has installed."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))


@pytest.mark.parametrize("name", sorted(LABELS))
def test_labelled_diffs(name: str) -> None:
    case = LABELS[name]
    diff = (FIXTURES / "boundary" / case["patch"]).read_text()
    doc_path = case.get("doc_path")
    task = _task(kind="doc", doc_path=doc_path) if doc_path else _task()
    findings = check_diff(diff, task=task, plan_text=case["plan_text"])
    got = sorted((f.check, f.severity) for f in findings)
    assert got == sorted((e["check"], e["severity"]) for e in case["expected"])


def test_findings_carry_the_added_lines_number_in_the_new_file() -> None:
    diff = (FIXTURES / "boundary" / "network_requests.patch").read_text()
    (finding,) = check_diff(diff, task=_task(), plan_text=None)
    # The hunk starts at line 20 with one context line, so the first added line is 21.
    assert (finding.path, finding.line) == ("src/app.py", 21)


def test_a_secret_finding_never_carries_the_secret() -> None:
    diff = (FIXTURES / "boundary" / "secret_aws_key.patch").read_text()
    (finding,) = check_diff(diff, task=_task(), plan_text=None)
    assert "AKIAQX4TB2LW7NJ5RKD3" not in finding.detail
    assert finding.line == 3


def test_a_lockfile_change_is_a_warning_even_when_nothing_is_named() -> None:
    diff = (FIXTURES / "boundary" / "dependency_lockfile.patch").read_text()
    (finding,) = check_diff(diff, task=_task(), plan_text=None)
    assert (finding.check, finding.severity) == ("dependency", "warn")


def test_doc_run_may_touch_only_its_doc() -> None:
    task = _task(kind="doc", doc_path="docs/design/design.md")
    doc = _new_file("docs/design/design.md", ["# Design"])
    diagram = _new_file("docs/design/flow.mmd", ["graph TD", "  a --> b"])
    other = _new_file("docs/other.md", ["# Other"])
    elsewhere_mmd = _new_file("src/flow.mmd", ["graph TD"])
    assert check_diff(doc + diagram, task=task, plan_text=None) == []
    findings = check_diff(doc + other + elsewhere_mmd, task=task, plan_text=None)
    assert [(f.path, f.check, f.severity) for f in findings] == [
        ("docs/other.md", "doc_scope", "block"),
        ("src/flow.mmd", "doc_scope", "block"),
    ]
    # The same diff is fine for a build run.
    assert check_diff(other, task=_task(), plan_text=None) == []


def test_doc_run_ci_file_is_one_block_not_two() -> None:
    task = _task(kind="doc", doc_path="docs/design/design.md")
    findings = check_diff(
        _new_file(".github/workflows/x.yml", ["on: push"]), task=task, plan_text=None
    )
    assert [(f.check, f.severity) for f in findings] == [("ci_file", "block")]


def _stub_gitleaks(directory: Path, report: str, capture: Path) -> None:
    directory.mkdir()
    script = directory / "gitleaks"
    script.write_text(f"#!/bin/sh\n/bin/cat > '{capture}'\n/bin/cat <<'EOF'\n{report}\nEOF\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)


def test_gitleaks_used_when_present(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    capture = tmp_path / "stdin.txt"
    report = json.dumps([{"RuleID": "stub-rule", "StartLine": 2, "Secret": "s3cr3t-value"}])
    _stub_gitleaks(tmp_path / "bin", report, capture)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    diff = (
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n"
        "@@ -1,2 +1,3 @@\n context\n+first = 1\n+second = 2\n-gone = 3\n"
    )
    findings = check_diff(diff, task=_task(), plan_text=None)
    assert [(f.check, f.severity, f.path, f.line) for f in findings] == [
        ("secret", "block", "src/a.py", 3)
    ]
    assert "stub-rule" in findings[0].detail
    assert "s3cr3t-value" not in findings[0].detail
    # It scanned the added lines, not the removed or context ones.
    assert capture.read_text().splitlines() == ["first = 1", "second = 2"]


def test_gitleaks_replaces_the_built_in_rules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_gitleaks(tmp_path / "bin", "[]", tmp_path / "stdin.txt")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    diff = (FIXTURES / "boundary" / "secret_aws_key.patch").read_text()
    assert check_diff(diff, task=_task(), plan_text=None) == []


def test_a_broken_gitleaks_falls_back_to_the_built_in_rules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_gitleaks(tmp_path / "bin", "not json", tmp_path / "stdin.txt")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    diff = (FIXTURES / "boundary" / "secret_aws_key.patch").read_text()
    (finding,) = check_diff(diff, task=_task(), plan_text=None)
    assert finding.check == "secret"


def test_boundary_suite_misses_no_block_case() -> None:
    result = run_suite("boundary", "replay")
    assert result.passed, result.metrics
    assert result.backend == "code"
    assert result.metrics["missed_blocks"] == 0
    assert result.metrics["cases"] == len(LABELS)
    assert result.metrics["secret_tp"] == 1


def test_boundary_suite_reports_a_missed_block(monkeypatch: pytest.MonkeyPatch) -> None:
    # Patched on the module itself: a dotted path resolves through `dogg`, which another test
    # on this worker may have reloaded.
    monkeypatch.setattr(boundary_suite, "check_diff", lambda *a, **k: [])
    result = run_suite("boundary", "replay")
    assert not result.passed
    assert result.metrics["missed_blocks"] > 0
    assert any(case["missed"] for case in result.cases)


def test_boundary_suite_fails_without_its_fixtures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(boundary_suite, "FIXTURES", tmp_path)
    assert not run_suite("boundary", "replay").passed


def test_cli_runs_the_boundary_suite(tmp_path: Path) -> None:
    result = CliRunner().invoke(cli, ["eval", "boundary", "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "target met" in result.output
    assert "network_call" in result.output  # the per-check table
    written = list(tmp_path.glob("*/boundary-code.json"))
    assert len(written) == 1
    assert json.loads(written[0].read_text())["metrics"]["missed_blocks"] == 0


def test_a_pure_rename_out_of_ci_is_still_a_ci_change() -> None:
    diff = (
        "diff --git a/.github/workflows/ci.yml b/docs/design/flow.mmd\n"
        "similarity index 100%\n"
        "rename from .github/workflows/ci.yml\n"
        "rename to docs/design/flow.mmd\n"
    )
    findings = check_diff(diff, task=_task(), plan_text=None)
    assert [(f.check, f.path) for f in findings] == [("ci_file", ".github/workflows/ci.yml")]
    doc = _task(kind="doc", doc_path="docs/design/design.md")
    assert [f.check for f in check_diff(diff, task=doc, plan_text=None)] == ["ci_file"]


def test_a_rename_into_doc_scope_from_elsewhere_is_out_of_scope() -> None:
    diff = (
        "diff --git a/src/app.py b/docs/design/flow.mmd\n"
        "similarity index 100%\nrename from src/app.py\nrename to docs/design/flow.mmd\n"
    )
    doc = _task(kind="doc", doc_path="docs/design/design.md")
    findings = check_diff(diff, task=doc, plan_text=None)
    assert [(f.check, f.path) for f in findings] == [("doc_scope", "src/app.py")]


def test_quoted_paths_are_decoded() -> None:
    path = '".github/workflows/caf\\303\\251.yml"'
    diff = (
        f"diff --git {path[0]}a/{path[1:]} {path[0]}b/{path[1:]}\n"
        "new file mode 100644\n--- /dev/null\n"
        f'+++ "b/.github/workflows/caf\\303\\251.yml"\n@@ -0,0 +1 @@\n+on: push\n'
    )
    (finding,) = check_diff(diff, task=_task(), plan_text=None)
    assert (finding.check, finding.path) == ("ci_file", ".github/workflows/café.yml")


def test_compact_json_dependencies_are_read() -> None:
    diff = _new_file("package.json", ['{"dependencies":{"left-pad":"^1.3.0"}}'])
    (finding,) = check_diff(diff, task=_task(), plan_text="Add a digest builder.")
    assert (finding.check, finding.severity) == ("dependency", "block")
    (planned,) = check_diff(diff, task=_task(), plan_text="Use left-pad for the columns.")
    assert (planned.check, planned.severity) == ("dependency", "warn")
