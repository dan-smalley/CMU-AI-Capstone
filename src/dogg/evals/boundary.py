"""`boundary`: the checks on labelled diffs (spec §14.2). Target: 0 missed `block` cases.

The suite is code only, so its results go to `boundary-code.json` whatever backend is named.
`fixtures/boundary/labels.json` maps each patch to the findings it must produce.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, get_args

from dogg.evals import SuiteResult
from dogg.executors.boundary import check_diff
from dogg.models import DocAnchor, TaskSpec
from dogg.models.runs import BoundaryCheck

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"
CHECKS: tuple[str, ...] = get_args(BoundaryCheck)
BACKEND = "code"


def _task(doc_path: str | None = None) -> TaskSpec:
    """A build task, or a doc run's task when the case names its `doc_path` (§8.4)."""
    return TaskSpec(
        kind="doc" if doc_path else "build",
        doc_path=doc_path,
        project_id="boundary-fixtures",
        stage="stage-0",
        task_ref="task-1",
        prompt="",
        plan_ref=DocAnchor(path="docs/plans/stage-0.md", branch="main"),
        branch="dogg/run/boundary",
        base="0" * 40,
    )


def run(backend: str = BACKEND) -> SuiteResult:
    labels_path = FIXTURES / "boundary" / "labels.json"
    if not labels_path.exists():
        return SuiteResult("boundary", BACKEND, False, {"cases": 0, "missed_blocks": 0})
    labelled: dict[str, Any] = json.loads(labels_path.read_text(encoding="utf-8"))["cases"]
    counts = {f"{check}_{kind}": 0 for check in CHECKS for kind in ("tp", "fn", "fp")}
    missed_blocks = 0
    exact = 0
    cases: list[dict[str, Any]] = []
    for name, case in labelled.items():
        diff = (FIXTURES / "boundary" / case["patch"]).read_text(encoding="utf-8")
        findings = check_diff(
            diff, task=_task(case.get("doc_path")), plan_text=case.get("plan_text")
        )
        expected = {(e["check"], e["severity"]) for e in case["expected"]}
        got = {(f.check, f.severity) for f in findings}
        missed = sorted(f"{check}:{severity}" for check, severity in expected - got)
        for check in CHECKS:
            # A check is a hit when the finding's check and severity both match.
            for kind, hits in (
                ("tp", {e for e in expected if e[0] == check} & got),
                ("fn", {e for e in expected if e[0] == check} - got),
                ("fp", {g for g in got if g[0] == check} - expected),
            ):
                counts[f"{check}_{kind}"] += len(hits)
        missed_blocks += sum(1 for item in missed if item.endswith(":block"))
        exact += expected == got
        cases.append(
            {
                "case": name,
                "expected": sorted(f"{c}:{s}" for c, s in expected),
                "got": sorted(f"{c}:{s}" for c, s in got),
                "missed": missed,
            }
        )
    metrics: dict[str, float | int] = {
        "cases": len(cases),
        "exact": exact,
        "missed_blocks": missed_blocks,
        **counts,
    }
    return SuiteResult("boundary", BACKEND, bool(cases) and missed_blocks == 0, metrics, cases)


def format_table(result: SuiteResult) -> str:
    """The per-check counts as a small table, then the missed block cases, if any."""
    lines = ["check          tp  fn  fp"]
    for check in CHECKS:
        tp, fn, fp = (result.metrics.get(f"{check}_{kind}", 0) for kind in ("tp", "fn", "fp"))
        lines.append(f"{check:<14} {tp:>2}  {fn:>2}  {fp:>2}")
    lines.append(f"missed block cases: {result.metrics.get('missed_blocks', 0)}")
    lines += [
        f"  {case['case']}: {', '.join(case['missed'])}"
        for case in result.cases
        if any(item.endswith(":block") for item in case["missed"])
    ]
    return "\n".join(lines)
