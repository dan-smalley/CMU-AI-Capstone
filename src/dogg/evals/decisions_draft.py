"""`decisions-draft`: the decision agent's pick against the option the user chose (spec §14.2).

The history is this repo's own spec, S1-S32 in §17, as `fixtures/decisions/drafts/dogg-foo.json`
(S34). Each decision's question, criteria and recorded options go to the agent, which scores
them and recommends one; the score is whether that is the option the user chose. The agent
never sees the choice or the spec's recommendation, and it runs with no tools, since this repo's
docs would hand it the answers. Write-ins (no recorded option can match) are reported apart.

With `DOGG_REPLAY_RECORD=1` a live run writes each answer to `fixtures/replay/decision/`, which
the `replay` backend reads back in CI.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dogg import config as config_module
from dogg.agents.decision import DecisionContext, DraftRequest, draft_decision
from dogg.backends.base import Backend
from dogg.backends.build import build_backend
from dogg.backends.replay import ReplayBackend, maybe_record
from dogg.evals import SuiteResult
from dogg.evals.meter import Metered
from dogg.evals.triage import EXAMPLE_CONFIG, FIXTURES, REPLAY
from dogg.gitops import git
from dogg.ledger import Ledger
from dogg.models import Project, ProjectSources, RepoRef
from dogg.store import ProjectRecord, Store

# Not beside decisions-parse's truth files, which each name a repo bundle (§14.1).
HISTORY = FIXTURES / "decisions" / "drafts" / "dogg-foo.json"
HARNESS = "sample"  # a project to hold the draft; with no tools the agent never reads it
TARGET_DOC = "spec/README.md"
PARALLEL = 4


@dataclass(frozen=True)
class Drafted:
    """One decision's outcome: the recommended key, or the error."""

    id: str
    got: str | None
    error: str | None
    seconds: float


def load_history(path: Path = HISTORY) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return items


def request_for(item: dict[str, Any]) -> DraftRequest:
    """The agent's request: the question with its context, the criteria, and the recorded
    options in order. Never the choice or the recommendation."""
    question = item["question"]
    if item.get("context"):
        question = f"{question}\n\n{item['context']}"
    options = [
        f"{o['label']}: {o['ramifications']}" if o.get("ramifications") else o["label"]
        for o in item["options"]
    ]
    return DraftRequest(
        question=question, criteria=item["criteria"], doc=TARGET_DOC, options=options
    )


def score(
    history: list[dict[str, Any]], results: Iterable[Drafted]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    by_id = {r.id: r for r in results}
    cases, hits, scored, overrode, overrode_hits, with_spec, errors = [], 0, 0, 0, 0, 0, 0
    for item in history:
        result = by_id.get(item["id"])
        chosen, recommended = item["chosen"], item["recommended"]
        got = result.got if result else None
        error = result.error if result else "no result"
        write_in = chosen == "write-in"
        agree = None if write_in else got == chosen
        if error:
            errors += 1
        if not write_in:
            scored += 1
            hits += bool(agree)
            if chosen != recommended:
                overrode += 1
                overrode_hits += bool(agree)
        with_spec += got is not None and got == recommended
        cases.append(
            {
                "id": item["id"],
                "chosen": chosen,
                "spec_recommended": recommended,
                "got": got or "",
                "agree": "write-in" if write_in else agree,
                "error": (error or "")[:120],
                "seconds": round(result.seconds, 1) if result else "",
            }
        )
    total = len(history)
    metrics: dict[str, Any] = {
        "decisions": total,
        "scored": scored,
        "write_ins": total - scored,
        "agreement": hits / scored if scored else 0.0,
        "agreement_where_user_overrode_the_spec": (overrode_hits / overrode if overrode else 0.0),
        "user_overrode_the_spec": overrode,
        "agrees_with_spec_recommendation": with_spec / total if total else 0.0,
        "format_conformance": (total - errors) / total if total else 1.0,
        "seconds_mean": (sum(r.seconds for r in by_id.values()) / len(by_id) if by_id else 0.0),
    }
    return metrics, cases


def _backend(name: str) -> Backend:
    """Replay reads the recorded answers; any other backend comes from the user's config, else
    the example config, with no MCP servers at all (S34)."""
    if name == "replay":
        return ReplayBackend(REPLAY)
    cfg = config_module.load_optional_config()
    if cfg is None or name not in cfg.backends:
        cfg = config_module.load_config(EXAMPLE_CONFIG)
    return maybe_record(build_backend(name, cfg, []), REPLAY)


def _harness(root: Path) -> Path:
    """The sample, registered in a fresh state dir. Returns the state dir."""
    git(root, "clone", "--quiet", str(FIXTURES / "repos" / f"{HARNESS}.bundle"), HARNESS)
    repo = root / HARNESS
    branch = "docs/planning-2026-10"
    git(repo, "branch", "--quiet", "--track", branch, f"origin/{branch}")
    state = root / "state"
    store = Store.in_state_dir(state)
    try:
        store.save_project(
            ProjectRecord(
                project=Project(
                    id=HARNESS,
                    repo=RepoRef(path=repo, default_branch="main"),
                    step=6,
                    docs=[],
                    sources=ProjectSources(threads="recorded"),
                )
            )
        )
    finally:
        store.close()
    return state


def run_history(
    backend: str, history: list[dict[str, Any]], root: Path, meter: list[Metered] | None = None
) -> list[Drafted]:
    """Draft every decision. A list passed as `meter` gets the backend's usage meter."""
    state = _harness(root)
    agent = Metered(_backend(backend))
    if meter is not None:
        meter.append(agent)
    local = threading.local()
    opened: list[Store] = []
    guard = threading.Lock()

    def context() -> DecisionContext:
        # One sqlite connection per worker: the store's connection is not shared across threads.
        if not hasattr(local, "ctx"):
            store = Store.in_state_dir(state)
            with guard:
                opened.append(store)
            ledger = Ledger(state, store, hybrid=False)
            local.ctx = DecisionContext(HARNESS, [agent], ledger, tools=())
        ctx: DecisionContext = local.ctx
        return ctx

    def one(item: dict[str, Any]) -> Drafted:
        started = time.monotonic()
        outcome = draft_decision(context(), request_for(item))
        seconds = time.monotonic() - started
        got = outcome.decision.recommendation if outcome.decision else None
        error = outcome.error if outcome.decision is None else None
        return Drafted(item["id"], got, error or (None if got else "no draft"), seconds)

    # Live CLI calls take tens of seconds each; a few at once keeps a run under ~15 min.
    workers = 1 if backend == "replay" else PARALLEL
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(one, history))
    finally:
        for store in opened:
            store.close()


def run(backend: str) -> SuiteResult:
    history = load_history()
    with tempfile.TemporaryDirectory() as tmp:
        meter: list[Metered] = []
        results = run_history(backend, history, Path(tmp).resolve(), meter)
    metrics, cases = score(history, results)
    metrics.update(meter[0].metrics())
    # No target yet (§14.2: reported per model); the run must at least answer every decision.
    passed = metrics["scored"] > 0 and metrics["format_conformance"] == 1.0
    return SuiteResult("decisions-draft", backend, passed, metrics, cases)
