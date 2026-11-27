"""`decisions-parse`: parser recall and precision against known decisions (spec §14.2).

The parser and discovery run as the ledger runs them, on the bundles in `fixtures/repos/` scored
against `fixtures/decisions/`. Stage 5 adds a run on this repo's own `spec/README.md`.
"""

from __future__ import annotations

import json
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from dogg.conventions.decisions import parse_decisions, resolve_dependencies
from dogg.conventions.discovery import discover
from dogg.evals import SuiteResult
from dogg.gitops import git, list_branches, read_file_at, resolve_ref
from dogg.models import Decision, DocAnchor

RECALL_TARGET = 0.98
FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"
_FALLBACK = date(2000, 1, 1)


def _parse_repo(bundle: Path) -> dict[str, Decision]:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        git(Path(tmp), "clone", "--quiet", str(bundle), "repo")
        for branch in list_branches(repo):
            if branch != "HEAD":
                git(repo, "branch", "--quiet", "--track", branch, f"origin/{branch}", check=False)
        found: dict[str, Decision] = {}
        for doc in discover(repo).docs:
            if doc.lifecycle == "retired" or not doc.path.endswith(".md"):
                continue
            text = read_file_at(repo, resolve_ref(repo, doc.branch), doc.path) or ""
            anchor = DocAnchor(path=doc.path, branch=doc.branch)
            for decision in parse_decisions(text, anchor, fallback_date=_FALLBACK).decisions:
                found.setdefault(decision.id, decision)
        return {decision.id: decision for decision in resolve_dependencies(found.values())}


def _answer(decision: Decision) -> str | None:
    """The option key, a marker for a write-in, or None when there is no answer at all."""
    if decision.answer is None:
        return None
    return decision.answer.option or f"write-in: {decision.answer.write_in}"


def _matches(item: dict[str, Any], decision: Decision) -> bool:
    answer = _answer(decision)
    return bool(
        decision.status == item["status"]
        and answer == item["answer"]
        and decision.gate == item["gate"]
        and decision.recommendation == item["recommendation"]
        and [option.key for option in decision.options] == item["options"]
        and decision.depends_on == item["depends_on"]
    )


def score(truth: dict[str, Any], parsed: dict[str, Decision]) -> dict[str, int]:
    known = truth["decisions"]
    ids = {item["id"] for item in known}
    wrong_answers = 0
    correct = 0
    for item in known:
        decision = parsed.get(item["id"])
        if decision is None:
            continue
        answer = _answer(decision)
        # Reading an open decision as answered, or the wrong option, is the error that matters.
        if answer != item["answer"]:
            wrong_answers += 1
        if _matches(item, decision):
            correct += 1
    return {
        "known": len(known),
        "found": sum(1 for item in known if item["id"] in parsed),
        "correct": correct,
        "extra": sum(1 for decision_id in parsed if decision_id not in ids),
        "wrong_answers": wrong_answers,
    }


def _rates(counts: dict[str, int]) -> dict[str, float | int]:
    returned = counts["found"] + counts["extra"]
    return {
        **counts,
        "recall": counts["correct"] / counts["known"] if counts["known"] else 1.0,
        "precision": counts["correct"] / returned if returned else 1.0,
    }


def _score_dir(root: Path) -> dict[str, int]:
    total = {"known": 0, "found": 0, "correct": 0, "extra": 0, "wrong_answers": 0, "missing": 0}
    for truth_path in sorted((root / "decisions").glob("*.json")):
        bundle = root / "repos" / f"{truth_path.stem}.bundle"
        if not bundle.exists():
            total["missing"] += 1
            continue
        truth = json.loads(truth_path.read_text(encoding="utf-8"))
        for key, value in score(truth, _parse_repo(bundle)).items():
            total[key] += value
    return total


def run(backend: str) -> SuiteResult:
    synthetic = _rates(_score_dir(FIXTURES))
    metrics: dict[str, float | int] = dict(synthetic)
    # The fixtures live in the repo, not the wheel: with none found, nothing was scored.
    passed = (
        synthetic["known"] > 0
        and synthetic["missing"] == 0
        and synthetic["recall"] >= RECALL_TARGET
        and synthetic["wrong_answers"] == 0
    )
    return SuiteResult("decisions-parse", backend, passed, metrics)
