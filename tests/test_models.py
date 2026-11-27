from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from dogg import models as m

NOW = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
ANCHOR = m.DocAnchor(path="spec/README.md", branch="main", commit="abc123", heading="S4")
PR = m.PrRef(repo="example-org/acme-notes", number=7, base="test", head="stage-1")
COMMENT = m.ThreadComment(author="coderabbitai[bot]", body="**major** fix this", created_at=NOW)
SOURCES = m.ProjectSources(threads="recorded")
OPTION = m.Option(key="a", label="Platform data dir", ramifications="One place", scores={"x": 4})
ANSWER = m.Answer(option="a", decided_on=date(2026, 10, 21), decided_by="Dan")
DECISION = m.Decision(
    id="S4",
    question="Where local state lives",
    options=[OPTION, m.Option(key="b", label="In the repo")],
    recommendation="a",
    decide_by_raw="Before Stage 0",
    gate="before:stage:0",
    status="decided",
    answer=ANSWER,
    origin="parsed",
    source=ANCHOR,
)
BLOCKER = m.Blocker(kind="open_decision", ref="S4", summary="Where local state lives")
THREAD = m.ReviewThread(
    id="PRRT_1",
    source="recorded",
    pr=PR,
    path="src/app.py",
    line=10,
    reviewer="coderabbitai[bot]",
    comments=[COMMENT],
    diff_hunk="@@ -1 +1 @@",
    resolved=False,
    updated_at=NOW,
)
DRAFT = m.IssueDraft(
    title="Retry webhook delivery with backoff",
    body=(
        "Raised by review on #7 and deferred there because it needs a queue.\n\n"
        "**What was deferred**\nRetries.\n\n**Why**\nNo queue yet.\n\n"
        "Review thread: https://github.com/example/app/pull/7#discussion_r1"
    ),
)
PROPOSAL = m.TriageProposal(
    thread_id="PRRT_1",
    disposition="defer",
    reason="Out of scope",
    issue_draft=DRAFT,
    reply_draft="",
)
TASK = m.TaskSpec(
    project_id="acme-notes",
    stage="1",
    task_ref="Task 7",
    prompt="Build it",
    plan_ref=ANCHOR,
    branch="stage-1-task-7",
    base="stage-1",
)
FINDING = m.BoundaryFinding(check="ci_file", severity="block", path=".github/x.yml", detail="ci")
RUN = m.ExecutorRun(
    id="run1",
    executor="replay",
    provider="login",
    task=TASK,
    worktree=Path("/tmp/wt"),
    status="succeeded",
    started_at=NOW,
    finished_at=NOW,
    head_sha="def456",
    boundary=[FINDING],
)
ACTION = m.Action(
    id=m.action_key("reply", "PRRT_1", "Deferred to #3."),
    kind="reply",
    gate="before:merge:7",
    subject="PRRT_1",
    preview="Deferred to #3.",
    created_at=NOW,
)
GATE_STATUS = m.GateStatus(
    key="before:stage:2",
    kinds={"decision", "approval"},
    passed=False,
    blockers=[BLOCKER],
    checked_at=NOW,
)

COMMIT = m.CommitInfo(
    sha="b" * 40,
    message="Fix it",
    committed_at=datetime(2026, 10, 15, tzinfo=UTC),
    paths=["a.py"],
    touches_thread=True,
)

INSTANCES: list[BaseModel] = [
    ANCHOR,
    PR,
    COMMENT,
    m.RetrievedPassage(doc="spec/README.md", anchor=ANCHOR, text="state", score=0.8),
    SOURCES,
    m.RepoRef(path=Path("/src/acme"), default_branch="main"),
    m.DocRef(path="spec/README.md", branch="main", commit=None, step=7, kind="spec"),
    m.Project(
        id="acme-notes",
        repo=m.RepoRef(path=Path("/src/acme"), default_branch="main"),
        step=9,
        roadmap_stage="1",
        docs=[m.DocRef(path="docs/idea.md", branch="main", step=1, kind="idea")],
        sources=SOURCES,
    ),
    OPTION,
    ANSWER,
    m.Answer(write_in="Something else", decided_on=date(2026, 10, 21), decided_by="Dan"),
    m.AgentAnswer(option="b", basis="Follows from S2 (a)."),
    DECISION,
    BLOCKER,
    GATE_STATUS,
    THREAD,
    DRAFT,
    PROPOSAL,
    m.TriageProposal(
        thread_id="PRRT_2",
        disposition="dismiss",
        reason="Conflicts with S4",
        reply_draft="Dismissed: S4 chose the platform data dir.",
        cites=["S4"],
        input_flags=["instruction addressed to an agent"],
    ),
    m.Addressing(thread_id="PRRT_1", how="issue", ref="3", reply_url=None, recorded_at=NOW),
    TASK,
    FINDING,
    RUN,
    m.Clarification(subject="Which database?", question="What load do you expect?"),
    m.DiscussionMessage(role="user", text="Why?", at=NOW),
    m.Discussion(id="d1", subject="S4", agent="decision", backend="claude", messages=[]),
    ACTION,
    m.DecisionAnswer(decision_id="S4", option="b", note="cheaper"),
    m.ApprovalAnswer(doc="spec/README.md", verdict="approve"),
    m.TriageAnswer(
        thread_id="PRRT_1",
        verdict="edit",
        edited=PROPOSAL.model_copy(update={"disposition": "fix", "issue_draft": None}),
        confirmed_commit="def456",
    ),
    m.ActionAnswer(action_id=ACTION.id, approved=True),
    m.GatePayload(
        gate="before:stage:2",
        title="Before Stage 2",
        blockers=[BLOCKER],
        decisions=[DECISION],
        proposals=[PROPOSAL],
        actions=[ACTION],
    ),
    m.GateAnswer(decisions=[m.DecisionAnswer(decision_id="S4", option="a")], move_to_step=5),
    m.PrState(state="open", base="main", head="stage-1", head_sha="a" * 40),
    m.IssueSummary(number=3, title="Let only officers post", body="", url="file:///3.md"),
    COMMIT,
    m.CommitsSinceReview(commits=[COMMIT]),
]


def test_every_model_has_an_instance() -> None:
    covered = {type(instance) for instance in INSTANCES}
    exported = {
        obj
        for name in m.__all__
        if isinstance(obj := getattr(m, name), type) and issubclass(obj, BaseModel)
    }
    assert exported - covered == set()


@pytest.mark.parametrize("instance", INSTANCES, ids=lambda i: type(i).__name__)
def test_round_trips_through_json(instance: BaseModel) -> None:
    text = instance.model_dump_json()
    assert type(instance).model_validate_json(text) == instance


@pytest.mark.parametrize("bad", ["s4", "S", "ABCD1", "S1234", "S-4", "", "S4\n", "S\u0664"])
def test_decision_id_regex_rejects(bad: str) -> None:
    with pytest.raises(ValidationError, match="does not match"):
        DECISION.model_validate({**DECISION.model_dump(), "id": bad})


@pytest.mark.parametrize("good", ["S4", "D12", "ABC123", "N1"])
def test_decision_id_regex_accepts(good: str) -> None:
    assert DECISION.model_validate({**DECISION.model_dump(), "id": good}).id == good


def test_depends_on_ids_checked() -> None:
    with pytest.raises(ValidationError, match="does not match"):
        DECISION.model_validate({**DECISION.model_dump(), "depends_on": ["nope"]})


def test_option_keys_unique() -> None:
    data = DECISION.model_dump()
    data["options"] = [OPTION.model_dump(), OPTION.model_dump()]
    with pytest.raises(ValidationError, match="appears more than once"):
        m.Decision.model_validate(data)


def test_new_deferral_needs_issue_draft() -> None:
    with pytest.raises(ValidationError, match="needs an issue_draft"):
        m.TriageProposal(thread_id="t", disposition="defer", reason="r", reply_draft="")


def test_duplicate_deferral_needs_no_draft() -> None:
    proposal = m.TriageProposal(
        thread_id="t", disposition="defer", reason="r", duplicate_of=3, reply_draft=""
    )
    assert proposal.issue_draft is None


def test_answer_needs_exactly_one_choice() -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        m.DecisionAnswer(decision_id="S4")
    with pytest.raises(ValidationError, match="exactly one"):
        m.DecisionAnswer(decision_id="S4", option="a", write_in="x")


def test_confirmed_commit_only_on_fix() -> None:
    with pytest.raises(ValidationError, match="only to a fix"):
        m.TriageAnswer(
            thread_id="PRRT_1", verdict="edit", edited=PROPOSAL, confirmed_commit="def456"
        )


def test_edit_cannot_leave_needs_you() -> None:
    needs_you = PROPOSAL.model_copy(update={"disposition": "needs_you"})
    with pytest.raises(ValidationError, match="fix, defer or dismiss"):
        m.TriageAnswer(thread_id="PRRT_1", verdict="edit", edited=needs_you)


def test_move_to_step_in_range() -> None:
    with pytest.raises(ValidationError):
        m.GateAnswer(move_to_step=14)


def test_action_key_shape() -> None:
    key = m.action_key("issue", "PRRT_1", "body")
    kind, subject, digest = key.split(":")
    assert (kind, subject, len(digest)) == ("issue", "PRRT_1", 16)
    assert m.action_key("issue", "PRRT_1", "body") == key
    assert m.action_key("issue", "PRRT_1", "other") != key


def test_triage_proposal_rejects_bad_cite() -> None:
    with pytest.raises(ValidationError, match="does not match"):
        m.TriageProposal(
            thread_id="t1", disposition="dismiss", reason="r", reply_draft="r", cites=["s4"]
        )


def test_clarification_answer_defaults_to_none() -> None:
    assert m.Clarification(subject="s", question="q").answer is None


def test_out_of_scope_literals_rejected() -> None:
    with pytest.raises(ValidationError):
        m.ProjectSources.model_validate({"threads": "github"})
    with pytest.raises(ValidationError):
        m.ReviewThread.model_validate({**THREAD.model_dump(), "source": "github"})
    for executor in ("codex", "opencode"):
        with pytest.raises(ValidationError):
            m.ExecutorRun.model_validate({**RUN.model_dump(), "executor": executor})
