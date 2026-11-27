"""Task 10: the service layer, API and CLI."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from dogg.api.app import HOST, PORT, create_app
from dogg.api.service import ServiceError, Services
from dogg.cli import app as cli
from dogg.examples import EXAMPLE, example_text
from dogg.gitops import git
from tests.support import PLANNING, clone_sample

PLAN = "trailpost-implementation-plan.md"
LOCAL = "http://127.0.0.1"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return clone_sample(tmp_path / "sample")


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(Services(tmp_path / "state")), base_url=LOCAL)


def test_adding_infers_the_step_and_saves_nothing_until_confirmed(
    client: TestClient, repo: Path
) -> None:
    first = client.post("/api/projects", json={"path": str(repo)}).json()
    assert first == {
        "project_id": "sample",
        "inferred_step": 8,
        "confirmed": False,
        "pending": None,
    }
    assert client.get("/api/projects").json() == []

    second = client.post("/api/projects", json={"path": str(repo), "step": 6}).json()
    assert second["confirmed"] is True
    assert second["pending"]["gate"] == "before:spec"
    summary = client.get("/api/projects").json()[0]
    assert (summary["id"], summary["step"], summary["at_gate"]) == ("sample", 6, "before:spec")
    assert client.post("/api/projects", json={"path": str(repo), "step": 6}).status_code == 409


@pytest.mark.slow
def test_answering_g2_by_shorthand_passes_the_gate(client: TestClient, repo: Path) -> None:
    client.post("/api/projects", json={"path": str(repo), "step": 6})
    text = "A1: b, P1: (a) - invites first, S13: other: One reader"
    refs = git(repo, "for-each-ref").stdout
    parsed = client.post("/api/projects/sample/parse-shorthand", json={"text": text}).json()
    assert parsed["errors"] == []
    assert [a["decision_id"] for a in parsed["answers"]] == ["A1", "P1", "S13"]
    assert git(repo, "for-each-ref").stdout == refs  # parsing has no side effects

    result = client.post(
        "/api/projects/sample/resume",
        json={
            "decisions": parsed["answers"],
            "approvals": [{"doc": PLAN, "verdict": "approve"}],
        },
    ).json()
    assert result["step"] == 7
    assert result["at_gate"] == "before:roadmap"
    assert result["passed"]["passed"] is True
    assert result["pending"]["gate"] == "before:roadmap"
    made = [(c["branch"], c["subject"]) for c in result["commits"]]
    assert made == [
        (PLANNING, f"Approve {PLAN}"),
        (PLANNING, "Record S13: One reader"),
        (PLANNING, "Record P1: Invite only"),
        (PLANNING, "Record A1: A managed platform"),
    ]

    subjects = git(repo, "log", "--format=%s", PLANNING).stdout.splitlines()
    assert subjects[:4] == [
        f"Approve {PLAN}",
        "Record S13: One reader",
        "Record P1: Invite only",
        "Record A1: A managed platform",
    ]
    body = git(repo, "log", "--format=%b", "-1", f"{PLANNING}~2").stdout
    assert "invites first" in body

    decided = client.get("/api/projects/sample/decisions", params={"status": "decided"}).json()
    assert {"A1", "P1", "S13"} <= {decision["id"] for decision in decided}
    assert client.get("/api/projects/sample/history").json()


def test_a_bad_shorthand_reports_and_applies_nothing(client: TestClient, repo: Path) -> None:
    client.post("/api/projects", json={"path": str(repo), "step": 6})
    parsed = client.post("/api/projects/sample/parse-shorthand", json={"text": "ZZ9: a"}).json()
    assert parsed["answers"] == []
    assert parsed["errors"]


@pytest.mark.parametrize(
    "body",
    [
        {"done_actions": ["anything"]},
        {"decisions": [{"decision_id": "ZZ9", "option": "a"}]},
        {"decisions": [{"decision_id": "A1", "option": "z"}]},
        {"decisions": [{"decision_id": "A2", "option": "a"}]},
        {"decisions": [{"decision_id": "A1", "option": "a"}, {"decision_id": "A1", "option": "b"}]},
        {"actions": [{"action_id": "mark_step_done:x:y", "approved": True}]},
        {"approvals": [{"doc": "nope.md", "verdict": "approve"}]},
        {"move_to_step": 9},
    ],
)
def test_resume_refuses_what_cannot_apply(client: TestClient, repo: Path, body: dict) -> None:  # type: ignore[type-arg]
    client.post("/api/projects", json={"path": str(repo), "step": 6})
    before = git(repo, "for-each-ref").stdout
    assert client.post("/api/projects/sample/resume", json=body).status_code == 422
    assert git(repo, "for-each-ref").stdout == before
    assert client.get("/api/projects").json()[0]["at_gate"] == "before:spec"


def test_step_13_routes_to_the_next_stage(client: TestClient, repo: Path) -> None:
    added = client.post("/api/projects", json={"path": str(repo), "step": 13}).json()
    action = added["pending"]["actions"][0]["id"]
    done = client.post(
        "/api/projects/sample/resume", json={"actions": [{"action_id": action, "approved": True}]}
    ).json()
    assert done["finished"] is False
    assert done["pending"]["gate"] == "before:stage:1"


def test_resume_with_no_interrupt_is_a_conflict(client: TestClient, tmp_path: Path) -> None:
    ended = tmp_path / "ended"
    ended.mkdir()
    git(ended, "init", "--quiet", "--initial-branch=main")
    git(ended, "-c", "user.name=Sam", "-c", "user.email=sam@example.com",
        "commit", "--quiet", "--allow-empty", "-m", "Start")  # fmt: skip
    added = client.post("/api/projects", json={"path": str(ended), "step": 13}).json()
    action = added["pending"]["actions"][0]["id"]
    body = {"actions": [{"action_id": action, "approved": True}]}
    done = client.post("/api/projects/ended/resume", json=body).json()
    assert done["finished"] is True
    assert client.post("/api/projects/ended/resume", json={}).status_code == 409


def test_unknown_project_is_404_and_unknown_host_is_refused(client: TestClient) -> None:
    assert client.get("/api/projects/nope").status_code == 404
    assert client.get("/api/projects", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/api/projects", headers={"host": "testserver"}).status_code == 400


def test_cli_project_add_confirms_the_inferred_step(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DOGG_HOME", str(tmp_path / "home"))
    result = CliRunner().invoke(cli, ["project", "add", str(repo)], input="7\n")
    assert result.exit_code == 0, result.output
    assert "at step 7 (inferred 8)" in result.output


def test_cli_project_add_uses_the_configured_id(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DOGG_HOME", str(tmp_path / "home"))
    config = tmp_path / "dogg.toml"
    config.write_text(
        # Relative to the config file, not to where the command runs.
        example_text(EXAMPLE) + f'\n[[project]]\nid = "my-notes"\npath = "{repo.name}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("DOGG_CONFIG", str(config))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = CliRunner().invoke(cli, ["project", "add", str(repo), "--step", "7"])
    assert result.exit_code == 0, result.output
    assert "Added my-notes at step 7" in result.output


def test_the_api_adds_a_configured_repo_under_its_configured_id(tmp_path: Path, repo: Path) -> None:
    services = Services(tmp_path / "state", project_ids={repo.resolve(): "my-notes"})
    client = TestClient(create_app(services), base_url=LOCAL)
    added = client.post("/api/projects", json={"path": str(repo)}).json()
    assert added["project_id"] == "my-notes"


def test_serve_binds_to_loopback_only() -> None:
    assert (HOST, PORT) == ("127.0.0.1", 7420)


def test_an_unplaced_decide_by_can_be_mapped_to_a_gate(tmp_path: Path, repo: Path) -> None:
    services = Services(tmp_path / "state")
    services.add_project(repo, step=6)
    assert "S9" not in {d.id for d in services.list_decisions("sample", gate="before:design")}
    services.save_gate_mapping("sample", "When the budget allows", "before:design")
    assert "S9" in {d.id for d in services.list_decisions("sample", gate="before:design")}

    with pytest.raises(ServiceError, match="not a gate key"):
        services.save_gate_mapping("sample", "When the budget allows", "whenever")
    with pytest.raises(ServiceError, match="empty"):
        services.save_gate_mapping("sample", "  ", "before:design")
    with pytest.raises(ServiceError, match="No project"):
        services.save_gate_mapping("nope", "When the budget allows", "before:design")


def test_a_project_id_comes_from_the_folder_name(tmp_path: Path) -> None:
    folder = tmp_path / "My Notes.app"
    folder.mkdir()
    git(folder, "init", "--quiet", "--initial-branch=main")
    git(folder, "-c", "user.name=Sam", "-c", "user.email=sam@example.com",
        "commit", "--quiet", "--allow-empty", "-m", "Start")  # fmt: skip
    assert Services(tmp_path / "state").add_project(folder).project_id == "my-notes-app"


def test_an_add_that_stopped_before_the_graph_started_can_be_retried(
    tmp_path: Path, repo: Path
) -> None:
    services = Services(tmp_path / "state")
    services.add_project(repo, step=6)
    record = services.store.get_project("sample")
    assert record is not None
    # Another state dir holds the same record but no checkpoint, as if the process had
    # stopped between saving the project and the graph's first checkpoint.
    fresh = Services(tmp_path / "other-state")
    fresh.store.create_project(record)
    retried = fresh.add_project(repo, step=6)
    assert retried.pending is not None
    assert retried.pending["gate"] == "before:spec"
    # Once the graph has started, adding again is a conflict.
    with pytest.raises(ServiceError) as raised:
        fresh.add_project(repo, step=6)
    assert raised.value.status == 409


def test_a_repo_that_moved_is_a_conflict_not_a_crash(client: TestClient, repo: Path) -> None:
    client.post("/api/projects", json={"path": str(repo), "step": 6})
    repo.rename(repo.with_name("moved"))
    response = client.get("/api/projects/sample/decisions")
    assert response.status_code == 409
    assert "can't be read" in response.json()["detail"]


def test_an_answer_is_refused_when_the_option_text_changed_since_shown(
    tmp_path: Path, repo: Path
) -> None:
    from dogg.models import GateAnswer

    services = Services(tmp_path / "state")
    services.add_project(repo, step=6)
    answer = GateAnswer.model_validate({"decisions": [{"decision_id": "A1", "option": "b"}]})
    with pytest.raises(ServiceError, match=r"A1's option \(b\) now reads") as raised:
        services.resume("sample", answer, seen={"A1": "Self-hosted"})
    assert raised.value.status == 409
    result = services.resume("sample", answer, seen={"A1": "A managed platform"})
    assert [c["subject"] for c in result["commits"]] == ["Record A1: A managed platform"]


def test_new_commits_lists_every_commit_on_a_new_branch(repo: Path) -> None:
    from dogg.api.service import _heads, _new_commits

    before = _heads(repo)
    git(repo, "switch", "--quiet", "-c", "docs/new")
    for name in ("one", "two"):
        git(repo, "commit", "--quiet", "--allow-empty", "-m", f"Commit {name}")
    made = [(c["branch"], c["subject"]) for c in _new_commits(repo, before)]
    assert made == [("docs/new", "Commit two"), ("docs/new", "Commit one")]


def test_a_published_build_lists_its_commits_and_not_run_branches(repo: Path) -> None:
    """A run's branch is internal (spec §8.1): its commits show once the stage branch moves."""
    from dogg.api.service import _all_refs, _heads, _new_commits

    git(repo, "switch", "--quiet", "-c", "dogg/run/r1")
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "Task 1: Build the digest")
    run_tip = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "switch", "--quiet", "main")
    git(repo, "branch", "--quiet", "stage-2", "main")
    before, known = _heads(repo), _all_refs(repo)
    git(repo, "update-ref", "refs/heads/stage-2", run_tip)  # the push
    made = [(c["branch"], c["subject"]) for c in _new_commits(repo, before, known)]
    assert made == [("stage-2", "Task 1: Build the digest")]
    before, known = _heads(repo), _all_refs(repo)  # taken before r2 exists
    git(repo, "switch", "--quiet", "-c", "dogg/run/r2")
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "Task 2")
    assert _new_commits(repo, before, known) == []  # an unpublished run commit isn't listed


def test_commits_on_a_branch_made_from_a_remote_tip_are_only_the_answers(
    tmp_path: Path, repo: Path
) -> None:
    from dogg.models import GateAnswer

    # The planning branch exists only on origin, with commits no local branch has.
    git(repo, "branch", "--quiet", "-D", PLANNING)
    services = Services(tmp_path / "state")
    services.add_project(repo, step=6)
    answer = GateAnswer.model_validate({"decisions": [{"decision_id": "A1", "option": "b"}]})
    result = services.resume("sample", answer)
    assert [c["subject"] for c in result["commits"]] == ["Record A1: A managed platform"]


def test_each_answer_is_one_action_trace(tmp_path: Path, repo: Path) -> None:
    import json

    from dogg import tracing
    from dogg.models import GateAnswer

    traces = tmp_path / "traces"
    tracing.configure(tracing.JsonlWriter(traces))
    services = Services(tmp_path / "state")
    services.add_project(repo, step=6)
    for path in traces.glob("*.jsonl"):
        path.unlink()
    answer = GateAnswer.model_validate({"decisions": [{"decision_id": "A1", "option": "a"}]})
    services.resume("sample", answer)
    records = [
        json.loads(line)
        for path in traces.glob("*.jsonl")
        for line in path.read_text().splitlines()
    ]
    (action,) = [r for r in records if r["kind"] == "action"]
    assert action["name"].startswith("sample · step 6 · ")
    assert action["summary"] == action["name"]
    nodes = [r for r in records if r["kind"] == "node"]
    assert nodes and all(r["trace_id"] == action["trace_id"] for r in nodes)


def test_a_step_gate_action_is_named_by_its_step(tmp_path: Path, repo: Path) -> None:
    import json

    from dogg import tracing
    from dogg.models import ActionAnswer, GateAnswer

    traces = tmp_path / "traces"
    tracing.configure(tracing.JsonlWriter(traces))
    services = Services(tmp_path / "state")
    added = services.add_project(repo, step=13)
    action = added.pending["actions"][0]["id"]  # type: ignore[index]
    services.resume("sample", GateAnswer(actions=[ActionAnswer(action_id=action, approved=True)]))
    lines = [line for path in traces.glob("*.jsonl") for line in path.read_text().splitlines()]
    names = [r["name"] for r in map(json.loads, lines) if r["kind"] == "action"]
    assert "sample · step 13 · Step 13: answer" in names
