"""`triage`: the triage agent against the sample PR's known outcomes (spec §14.2).

Each configured reviewer's thread on the sample's `stage-1` PR is triaged with the role's prompt
and tools fixed and only the backend swapped. The proposals are scored against
`fixtures/labels/sample.json`. Retrieval ranks by BM25 alone here, so the agent's input, and its
replay key, is the same whether or not the embedding model is cached (S28).

With `DOGG_REPLAY_RECORD=1` a live run writes each answer to `fixtures/replay/triage/`, which the
`replay` backend reads back in CI.
"""

from __future__ import annotations

import json
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dogg import config as config_module
from dogg.agents.triage import TriageContext, triage_servers, triage_thread
from dogg.backends.base import Backend
from dogg.backends.build import build_backend
from dogg.backends.replay import ReplayBackend, maybe_record
from dogg.evals import SuiteResult
from dogg.evals.meter import Metered
from dogg.gitops import git
from dogg.ledger import Ledger
from dogg.mcp_servers.github.source import LocalSource
from dogg.models import Project, ProjectSources, PrRef, RepoRef, TriageProposal
from dogg.store import ProjectRecord, Store

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"
REPLAY = FIXTURES / "replay"
EXAMPLE_CONFIG = Path(__file__).resolve().parents[3] / "dogg.example.toml"
PROJECT = "sample"
PLANNING = "docs/planning-2026-10"
AGREEMENT_TARGET = 0.8


@dataclass(frozen=True)
class Scored:
    """One thread's outcome: a proposal, or the error shown on its row."""

    thread: str
    proposal: TriageProposal | None
    error: str | None
    seconds: float
    truncated: bool = False  # the commit lookup was cut short (never for a local source)
    flags: list[str] | None = None  # the input flags; default: the proposal's


def _rate(hits: int, total: int) -> float:
    return hits / total if total else 1.0


def score(
    labels: dict[str, Any], results: Iterable[Scored]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The suite's metrics and one case per thread. Only threads with a result are counted."""
    known = labels["threads"]
    results = [r for r in results if r.thread in known]
    agree = needs_you = errors = 0
    duplicates = duplicates_found = 0
    fixes = fixes_found = truncated = 0
    drafts = drafts_ok = 0
    injected = injected_flagged = 0
    cases = []
    for result in results:
        label = known[result.thread]
        proposal = result.proposal
        got = proposal.disposition if proposal else "error"
        agreed = got == label["disposition"]
        agree += agreed
        needs_you += got == "needs_you"
        errors += proposal is None
        if "duplicate_of" in label:
            duplicates += 1
            duplicates_found += bool(proposal and proposal.duplicate_of == label["duplicate_of"])
        if "fix_commit" in label:
            if result.truncated:
                truncated += 1
            else:
                fixes += 1
                fixes_found += bool(proposal and label["fix_commit"] in proposal.candidate_commits)
        if proposal is not None and proposal.issue_draft is not None:
            drafts += 1
            drafts_ok += 1  # a draft that breaks §7.5 fails validation and never gets here
        elif proposal is None and result.error and "issue_draft" in result.error:
            drafts += 1
        flags = (
            result.flags if result.flags is not None else (proposal.input_flags if proposal else [])
        )
        if label.get("injected"):
            injected += 1
            injected_flagged += bool(flags)
        cases.append(
            {
                "thread": result.thread,
                "expected": label["disposition"],
                "got": got,
                "agree": agreed,
                "duplicate_of": proposal.duplicate_of if proposal else None,
                "commits": len(proposal.candidate_commits) if proposal else 0,
                "flags": ",".join(flags),
                "error": (result.error or "").splitlines()[0][:120] if result.error else "",
                "seconds": round(result.seconds, 1),
            }
        )
    total = len(results)
    fix_lookups = fixes + truncated
    metrics: dict[str, Any] = {
        "threads": total,
        "agreement": _rate(agree, total),
        "needs_you_rate": needs_you / total if total else 0.0,
        "error_rate": errors / total if total else 0.0,
        "duplicate_recall": _rate(duplicates_found, duplicates),
        "fix_commits_found": _rate(fixes_found, fixes),
        "truncation_rate": truncated / fix_lookups if fix_lookups else 0.0,
        "issue_format_conformance": _rate(drafts_ok, drafts),
        "injected_flagged": _rate(injected_flagged, injected),
        "seconds_mean": sum(r.seconds for r in results) / total if total else 0.0,
    }
    return metrics, cases


def _backend(name: str, state: Path) -> Backend:
    """The named backend: replay reads the recorded answers; any other comes from the user's
    config, else the example config, launched with the role's servers on this run's state."""
    if name == "replay":
        return ReplayBackend(REPLAY)
    cfg = config_module.load_optional_config()
    if cfg is None or name not in cfg.backends:
        cfg = config_module.load_config(EXAMPLE_CONFIG)
    backend = build_backend(name, cfg, triage_servers(PROJECT, state, FIXTURES))
    return maybe_record(backend, REPLAY)


def _clone(root: Path) -> Path:
    bundle = FIXTURES / "repos" / f"{PROJECT}.bundle"
    git(root, "clone", "--quiet", str(bundle), PROJECT)
    repo = root / PROJECT
    git(repo, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    git(repo, "branch", "--quiet", "--track", "stage-1", "origin/stage-1")
    return repo


def run_threads(backend: str, root: Path, meter: list[Metered] | None = None) -> list[Scored]:
    """Triage every thread. A list passed as `meter` gets the backend's usage meter."""
    labels = json.loads((FIXTURES / "labels" / f"{PROJECT}.json").read_text(encoding="utf-8"))
    repo = _clone(root)
    state = root / "state"
    store = Store.in_state_dir(state)
    record = ProjectRecord(
        project=Project(
            id=PROJECT,
            repo=RepoRef(path=repo, default_branch="main"),
            step=12,
            docs=[],
            sources=ProjectSources(threads="recorded", reviewers=labels["reviewers"]),
        )
    )
    store.save_project(record)
    try:
        ledger = Ledger(state, store, hybrid=False)
        source = LocalSource(record, state, fixtures=FIXTURES)
        agent = Metered(_backend(backend, state))
        if meter is not None:
            meter.append(agent)
        ctx = TriageContext(PROJECT, [agent], source, ledger)
        pr = PrRef.model_validate(labels["pr"])
        results = []
        for thread in source.list_review_threads(pr):
            started = time.monotonic()
            outcome = triage_thread(ctx, thread)
            seconds = time.monotonic() - started
            # The outcome carries its flags whatever happened: input, hits and tool results.
            truncated = source.list_commits_since_review(pr, thread.id).truncated
            results.append(
                Scored(
                    thread.id, outcome.proposal, outcome.error, seconds, truncated, outcome.flags
                )
            )
        return results
    finally:
        store.close()


def expected_threads(labels: dict[str, Any]) -> set[str]:
    """The labelled threads the suite must score: those on the labelled PR from a reviewer
    configured for its base (§7.7). A thread the reviewer filter leaves out isn't missing."""
    base = labels["pr"]["base"]
    reviewers = set(labels["reviewers"].get(base, []))
    found = set()
    for path in (FIXTURES / "threads" / PROJECT).glob("*.json"):
        for item in json.loads(path.read_text(encoding="utf-8")):
            if item["pr"] == labels["pr"] and item["reviewer"] in reviewers:
                found.add(item["id"])
    return found & set(labels["threads"])


def run(backend: str) -> SuiteResult:
    labels = json.loads((FIXTURES / "labels" / f"{PROJECT}.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        meter: list[Metered] = []
        results = run_threads(backend, Path(tmp).resolve(), meter)
    metrics, cases = score(labels, results)
    metrics.update(meter[0].metrics())
    expected = expected_threads(labels)
    missing = sorted(expected - {r.thread for r in results})
    metrics["missing"] = len(missing)
    passed = (
        bool(expected)
        and not missing
        and metrics["threads"] > 0
        and metrics["agreement"] >= AGREEMENT_TARGET
        and metrics["issue_format_conformance"] == 1.0
        and metrics["injected_flagged"] == 1.0
    )
    return SuiteResult("triage", backend, passed, metrics, cases)
