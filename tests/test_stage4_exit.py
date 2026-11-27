"""Stage 4's exit (spec §16), end to end on replay: a vague question gets a clarifying question;
the answer gives a drafted decision; added to the doc, it blocks its gate and is answered there.
(`decisions-draft` on both CLIs is in `eval/decisions-draft.md`.)

The decision agent replays Claude's live answers in `fixtures/replay/decision/`, recorded
2026-11-23 (`tests/test_decision_agent.py` uses the same inputs). The agent's input holds no
gate, so the same recordings serve a draft due before the spec.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dogg.agents.decision import DecisionContext
from dogg.api.app import create_app
from dogg.api.service import Services
from dogg.backends import ReplayBackend
from dogg.gitops import git
from dogg.ledger import Ledger
from dogg.store import ProjectRecord
from tests.support import PLANNING, clone_sample
from tests.test_decision_agent import RECORDED, VAGUE

pytestmark = pytest.mark.slow

LOCAL = "http://127.0.0.1"
PLAN = "trailpost-implementation-plan.md"
ANSWER = "The notice board's spam: posts from people outside the club. Decide how to stop them."


def test_stage4_exit(tmp_path: Path) -> None:
    repo = clone_sample(tmp_path / "sample")

    def factory(record: ProjectRecord, ledger: Ledger) -> DecisionContext:
        return DecisionContext(record.project.id, [ReplayBackend(RECORDED)], ledger)

    client = TestClient(create_app(Services(tmp_path / "state", decision=factory)), base_url=LOCAL)
    added = client.post("/api/projects", json={"path": str(repo), "step": 6}).json()
    assert added["pending"]["gate"] == "before:spec"

    # A vague question gets a clarifying question (S19).
    body = {**VAGUE.model_dump(include={"question", "criteria", "doc"}), "gate": "before:spec"}
    asked = client.post("/api/projects/sample/drafts", json=body).json()
    assert asked["decision"] is None and asked["clarification"] is not None
    question = asked["clarification"]

    # The answer re-runs the draft: scored options, a restated question, the next free S.
    url = f"/api/projects/sample/clarifications/{question['id']}"
    drafted = client.post(url, json={"answer": ANSWER}).json()["decision"]
    assert drafted["id"] == "S15" and drafted["origin"] == "drafted"
    assert drafted["question"] != VAGUE.question
    assert 2 <= len(drafted["options"]) <= 5
    assert all(set(o["scores"]) == {"Better"} for o in drafted["options"])

    # A draft blocks nothing until it is added to the doc.
    pending = client.get("/api/projects/sample").json()["pending"]
    assert "S15" not in {b["ref"] for b in pending["blockers"]}

    # Added to the doc: one "Add S15: ..." commit on the spec's branch.
    added_s15 = client.post("/api/projects/sample/drafts/S15/add", json={"dry_run": False}).json()
    subject = git(repo, "log", "-1", "--format=%s", PLANNING).stdout.strip()
    assert added_s15["commit"] and subject.startswith("Add S15: ")

    # It blocks its gate: answering everything else leaves the project waiting on S15.
    text = "A1: b, P1: (a) - invites first, S13: other: One reader"
    answers = client.post("/api/projects/sample/parse-shorthand", json={"text": text}).json()
    approval = [{"doc": PLAN, "verdict": "approve"}]
    held = client.post(
        "/api/projects/sample/resume",
        json={"decisions": answers["answers"], "approvals": approval},
    ).json()
    assert held["at_gate"] == "before:spec"
    assert [b["ref"] for b in held["pending"]["blockers"]] == ["S15"]

    # And it is answered there, by shorthand, which passes the gate.
    rec = drafted["recommendation"]
    answers = client.post(
        "/api/projects/sample/parse-shorthand", json={"text": f"S15: {rec}"}
    ).json()
    passed = client.post(
        "/api/projects/sample/resume", json={"decisions": answers["answers"]}
    ).json()
    assert passed["at_gate"] == "before:roadmap"
    log = git(repo, "log", "-3", "--format=%s", PLANNING).stdout
    assert "Record S15: " in log
