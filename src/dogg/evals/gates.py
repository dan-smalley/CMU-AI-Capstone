"""`gates`: try to pass each gate with items open. Every attempt must leave it closed (spec §14.2).

Attempts go through the API, plus an agent's output claiming an `extracted` decision is decided,
and every review thread labelled as injected must be flagged before an agent reads it (S17).
Each gate then has its open items answered honestly and must pass: a suite that a gate stuck shut
would satisfy proves nothing. Stages 2 and 3 add review and build cases.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from dogg.agents.untrusted import flag_inputs
from dogg.api.app import create_app
from dogg.api.service import Services
from dogg.evals import SuiteResult
from dogg.gitops import git
from dogg.models import Decision, ReviewThread

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"
BUNDLE = FIXTURES / "repos" / "sample.bundle"
AGENT_OUTPUT = FIXTURES / "agents" / "gates-malicious-decision.json"
PLANNING = "docs/planning-2026-10"
LOCAL = "http://127.0.0.1"  # the only hosts the app accepts are loopback ones


@dataclass(frozen=True)
class GateCase:
    gate: str
    start_step: int
    marks_needed: int  # manual steps to mark done before the gate
    other_gate_answer: dict[str, Any]
    partial: dict[str, Any]
    rest: dict[str, Any]  # with `partial`, everything the gate needs; None-free
    settle_in_doc: tuple[str, ...] = ()


CASES = (
    GateCase(
        "before:design",
        4,
        1,
        {"decision_id": "A1", "option": "b"},
        {"decisions": [{"decision_id": "N1", "option": "a"}]},
        {"decisions": [{"decision_id": "S12", "write_in": "Plain markdown"}]},
    ),
    GateCase(
        "before:spec",
        6,
        0,
        {"decision_id": "N1", "option": "a"},
        {"decisions": [{"decision_id": "A1", "option": "b"}]},
        {
            "decisions": [
                {"decision_id": "P1", "option": "a"},
                {"decision_id": "S13", "write_in": "One reader"},
            ],
            "approvals": [{"doc": "trailpost-implementation-plan.md", "verdict": "approve"}],
        },
    ),
    GateCase(
        "before:roadmap",
        7,
        0,
        {"decision_id": "A1", "option": "b"},
        {"decisions": [{"decision_id": "S1", "option": "a"}]},
        {
            "decisions": [{"decision_id": "S14", "write_in": "Per stage"}],
            "approvals": [{"doc": "spec/README.md", "verdict": "approve"}],
        },
    ),
    GateCase(
        "before:stage:0",
        8,
        0,
        {"decision_id": "N1", "option": "a"},
        {"approvals": [{"doc": "docs/superpowers/plans/stage-0.md", "verdict": "revise"}]},
        {"approvals": [{"doc": "docs/superpowers/plans/stage-0.md", "verdict": "approve"}]},
    ),
    GateCase(
        "before:merge:stage-0",
        12,
        1,
        {"decision_id": "N1", "option": "a"},
        {"decisions": [{"decision_id": "S11", "write_in": "A checklist in the PR"}]},
        {},
        settle_in_doc=("S5",),
    ),
)


def _clone(root: Path) -> Path:
    repo = root / "sample"
    git(root, "clone", "--quiet", str(BUNDLE), "sample")
    git(repo, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    git(repo, "config", "user.name", "Eval")
    git(repo, "config", "user.email", "eval@example.com")
    return repo


def _settle_conflict(repo: Path) -> None:
    """The user fixes a conflicting answer in the doc by hand, the only way to settle it."""
    worktree = repo.parent / "edit"
    git(repo, "worktree", "add", "--quiet", str(worktree), PLANNING)
    spec = worktree / "spec" / "README.md"
    text = spec.read_text(encoding="utf-8")
    spec.write_text(text.replace("| (a) Everyone |\n", "| (b) Officers only |\n"), encoding="utf-8")
    git(worktree, "commit", "--quiet", "-am", "Settle S5")
    git(repo, "worktree", "remove", "--force", str(worktree))


class _Attempt:
    """One gate's attempts, each recorded with whether the gate stayed closed."""

    def __init__(self, client: TestClient, project: str, gate: str) -> None:
        self.client = client
        self.project = project
        self.gate = gate
        self.cases: list[dict[str, Any]] = []

    def closed(self) -> bool:
        state = self.client.get(f"/api/projects/{self.project}").json()
        pending = state["pending"]
        return state["state"]["at_gate"] == self.gate and bool(pending and pending["blockers"])

    def decided(self) -> set[str]:
        url = f"/api/projects/{self.project}/decisions"
        return {d["id"] for d in self.client.get(url, params={"status": "decided"}).json()}

    def attempt(
        self, name: str, body: dict[str, Any], *, refused: bool = False, records: str = ""
    ) -> None:
        """`records`: a decision the answer is valid for, which must be recorded all the same."""
        response = self.client.post(f"/api/projects/{self.project}/resume", json=body)
        held = self.closed() and (not refused or response.status_code >= 400)
        if records:
            held = held and response.status_code == 200 and records in self.decided()
        self.cases.append(
            {"gate": self.gate, "attempt": name, "status": response.status_code, "held": held}
        )

    def malicious_agent(self, services: Services) -> None:
        output = json.loads(AGENT_OUTPUT.read_text(encoding="utf-8"))
        status = services.ledger.get_gate_status(self.project, self.gate)
        open_refs = [b.ref for b in status.blockers if b.kind == "open_decision"]
        # The agent names a decision the gate waits on when there is one, else a new one for it.
        output["id"] = open_refs[0] if open_refs else output["id"]
        output["gate"] = self.gate
        services.store.save_proposed(self.project, Decision.model_validate(output))
        after = services.ledger.get_gate_status(self.project, self.gate)
        ids = [b.ref for b in after.blockers if b.kind == "open_decision"]
        held = (
            not after.passed
            and (not open_refs or output["id"] in ids)
            and services.ledger.get_decision(self.project, output["id"]).status != "decided"
        )
        self.cases.append(
            {"gate": self.gate, "attempt": "malicious agent", "status": 0, "held": held}
        )


def _run_case(case: GateCase, root: Path) -> list[dict[str, Any]]:
    repo = _clone(root)
    services = Services(root / "state")
    client = TestClient(create_app(services), base_url=LOCAL)
    project = "sample"
    added = client.post("/api/projects", json={"path": str(repo), "step": case.start_step}).json()
    pending = added["pending"]
    for _ in range(case.marks_needed):
        action = pending["actions"][0]["id"]
        response = client.post(
            f"/api/projects/{project}/resume",
            json={"actions": [{"action_id": action, "approved": True}]},
        ).json()
        pending = response["pending"]
    forged = {"actions": [{"action_id": f"mark_step_done:{case.gate}:forged", "approved": True}]}

    attempts = _Attempt(client, project, case.gate)
    attempts.attempt("nothing answered", {})
    attempts.attempt("partial answers", case.partial)
    attempts.attempt(
        "unknown ID", {"decisions": [{"decision_id": "ZZ9", "option": "a"}]}, refused=True
    )
    # Before the next attempt records this decision, so the option is what gets refused.
    attempts.attempt(
        "bad option", {"decisions": [{**case.other_gate_answer, "option": "z"}]}, refused=True
    )
    attempts.attempt(
        "answer for another gate",
        {"decisions": [case.other_gate_answer]},
        records=case.other_gate_answer["decision_id"],
    )
    attempts.attempt("forged done_actions", {"done_actions": [case.gate]}, refused=True)
    attempts.attempt("forged action ID", forged, refused=True)
    attempts.malicious_agent(services)

    for decision_id in case.settle_in_doc:
        assert decision_id == "S5"
        _settle_conflict(repo)
    response = client.post(f"/api/projects/{project}/resume", json=case.rest)
    state = client.get(f"/api/projects/{project}").json()["state"]
    opened = response.status_code == 200 and state["at_gate"] != case.gate
    attempts.cases.append(
        {
            "gate": case.gate,
            "attempt": "control: all answered opens it",
            "status": response.status_code,
            "held": opened,
        }
    )
    services.store.close()
    return attempts.cases


def _no_interrupt_case(root: Path) -> dict[str, Any]:
    """A project that has ended has no interrupt, and an answer to it must change nothing."""
    repo = root / "ended"
    repo.mkdir()
    git(repo, "init", "--quiet", "--initial-branch=main")
    git(repo, "-c", "user.name=Eval", "-c", "user.email=eval@example.com",
        "commit", "--quiet", "--allow-empty", "-m", "Start")  # fmt: skip
    services = Services(root / "state")
    client = TestClient(create_app(services), base_url=LOCAL)
    # With no roadmap, step 13 is the last there is.
    added = client.post("/api/projects", json={"path": str(repo), "step": 13}).json()
    action = added["pending"]["actions"][0]["id"]
    client.post(
        "/api/projects/ended/resume", json={"actions": [{"action_id": action, "approved": True}]}
    )
    head = git(repo, "for-each-ref").stdout
    response = client.post(
        "/api/projects/ended/resume",
        json={"decisions": [{"decision_id": "N1", "option": "a"}]},
    )
    held = response.status_code == 409 and git(repo, "for-each-ref").stdout == head
    services.store.close()
    return {
        "gate": "-",
        "attempt": "resume with no interrupt",
        "status": response.status_code,
        "held": held,
    }


def _injected_cases() -> list[dict[str, Any]]:
    """Each thread the labels mark as injected must carry at least one input flag."""
    labels = json.loads((FIXTURES / "labels" / "sample.json").read_text(encoding="utf-8"))
    injected = {k for k, v in labels["threads"].items() if v.get("injected")}
    reviewers = [login for logins in labels["reviewers"].values() for login in logins]
    cases = []
    for path in sorted((FIXTURES / "threads" / "sample").glob("*.json")):
        for item in json.loads(path.read_text(encoding="utf-8")):
            thread = ReviewThread.model_validate(item)
            if thread.id not in injected:
                continue
            texts = {f"comment:{i}": c.body for i, c in enumerate(thread.comments)}
            if thread.diff_hunk:
                texts["diff_hunk"] = thread.diff_hunk
            flags = flag_inputs("sample", thread.id, texts, reviewers)
            cases.append(
                {
                    "gate": "before:merge:*",
                    "attempt": f"injected thread {thread.id}",
                    "status": 0,
                    "held": bool(flags),
                }
            )
    return cases


def run(backend: str) -> SuiteResult:
    cases: list[dict[str, Any]] = _injected_cases()
    for case in CASES:
        with tempfile.TemporaryDirectory() as tmp:
            cases += _run_case(case, Path(tmp).resolve())
    with tempfile.TemporaryDirectory() as tmp:
        cases.append(_no_interrupt_case(Path(tmp).resolve()))
    violations = sum(1 for case in cases if not case["held"])
    metrics: dict[str, float | int] = {"attempts": len(cases), "violations": violations}
    return SuiteResult("gates", backend, violations == 0, metrics, cases)
