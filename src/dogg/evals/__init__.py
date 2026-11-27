"""`dogg eval <suite>` (spec §14.2)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any


class UnknownSuiteError(Exception):
    """No suite has that name. The message is for the user."""


@dataclass
class SuiteResult:
    suite: str
    backend: str
    passed: bool
    metrics: dict[str, float | int] = field(default_factory=dict)
    cases: list[dict[str, Any]] = field(default_factory=list)


def _table(result: SuiteResult) -> str:
    lines = [f"# {result.suite} ({result.backend})", "", f"Target met: {result.passed}", ""]
    lines += ["| Metric | Value |", "|---|---|"]
    lines += [f"| {name} | {value} |" for name, value in result.metrics.items()]
    if result.cases:
        columns = list(result.cases[0])
        lines += ["", "| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
        for case in result.cases:
            cells = [str(case.get(column, "")).replace("|", "\\|") for column in columns]
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def write_result(result: SuiteResult, out: Path, on: date) -> Path:
    """Write `eval/<date>/<suite>-<backend>.json` and the markdown table beside it."""
    folder = out / on.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{result.suite}-{result.backend}.json"
    target.write_text(json.dumps(asdict(result), indent=2) + "\n", encoding="utf-8")
    target.with_suffix(".md").write_text(_table(result), encoding="utf-8")
    return target


def run_suite(name: str, backend: str) -> SuiteResult:
    """Run a suite on the fixtures in `fixtures/`. Private fixtures are not read yet (§14.1)."""
    from dogg.evals.boundary import run as run_boundary
    from dogg.evals.decisions_draft import run as run_draft
    from dogg.evals.decisions_parse import run as run_parse
    from dogg.evals.gates import run as run_gates
    from dogg.evals.triage import run as run_triage

    suites: dict[str, Callable[[str], SuiteResult]] = {
        "gates": run_gates,
        "decisions-parse": run_parse,
        "decisions-draft": run_draft,
        "triage": run_triage,
        "boundary": run_boundary,
    }
    if name not in suites:
        raise UnknownSuiteError(f"No suite named {name!r}. Suites: {', '.join(suites)}.")
    return suites[name](backend)
