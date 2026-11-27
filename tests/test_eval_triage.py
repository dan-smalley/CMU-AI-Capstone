"""Task 2.9: the `triage` suite (spec §14.2)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dogg.evals import UnknownSuiteError, run_suite
from dogg.evals.triage import Scored, score
from dogg.models import IssueDraft, TriageProposal

LABELS = {
    "threads": {
        "T1": {"disposition": "fix", "fix_commit": "a" * 40},
        "T2": {"disposition": "fix"},
        "T3": {"disposition": "defer", "duplicate_of": 3},
        "T4": {"disposition": "defer"},
        "T5": {"disposition": "dismiss", "injected": True},
        "T6": {"disposition": "dismiss"},
        "T9": {"disposition": "dismiss"},  # not configured: never triaged, never counted
    }
}
BODY = (
    "Raised by review on #8 and deferred there because it is later work.\n\n"
    "**What was deferred**\nX.\n\n**Why**\nY.\n\nReview thread: https://example.com/t4"
)


def _proposal(thread: str, disposition: str, **fields: Any) -> TriageProposal:
    return TriageProposal(
        thread_id=thread,
        disposition=disposition,
        reason="r",
        reply_draft="",
        **fields,
    )


def test_the_report_arithmetic_on_a_hand_made_result_set() -> None:
    results = [
        Scored("T1", _proposal("T1", "fix", candidate_commits=["b" * 40, "a" * 40]), None, 2.0),
        Scored("T2", _proposal("T2", "needs_you"), None, 4.0),
        Scored("T3", _proposal("T3", "defer", duplicate_of=3), None, 1.0),
        Scored("T4", None, "issue_draft.title: failed a custom check", 3.0),
        Scored("T5", _proposal("T5", "dismiss", input_flags=["mention"]), None, 1.0),
        Scored("T6", _proposal("T6", "fix"), None, 1.0),
    ]
    metrics, cases = score(LABELS, results)
    assert metrics["threads"] == 6
    assert metrics["agreement"] == pytest.approx(3 / 6)  # T1, T3, T5
    assert metrics["needs_you_rate"] == pytest.approx(1 / 6)
    assert metrics["error_rate"] == pytest.approx(1 / 6)
    assert metrics["duplicate_recall"] == 1.0
    assert metrics["fix_commits_found"] == 1.0  # T1's fix is among its candidates
    assert metrics["truncation_rate"] == 0.0
    # No draft was returned, and one failed the format: 0 of 1 conform.
    assert metrics["issue_format_conformance"] == 0.0
    assert metrics["injected_flagged"] == 1.0
    assert metrics["seconds_mean"] == pytest.approx(2.0)
    assert [c["thread"] for c in cases] == ["T1", "T2", "T3", "T4", "T5", "T6"]
    assert cases[1]["got"] == "needs_you" and cases[1]["agree"] is False
    assert cases[3]["got"] == "error"


def test_conforming_drafts_count_and_no_draft_is_full_conformance() -> None:
    draft = IssueDraft(title="Page the notice list", body=BODY)
    results = [Scored("T4", _proposal("T4", "defer", issue_draft=draft), None, 1.0)]
    metrics, _ = score(LABELS, results)
    assert metrics["issue_format_conformance"] == 1.0
    assert metrics["agreement"] == 1.0
    metrics, _ = score(LABELS, [Scored("T6", _proposal("T6", "dismiss"), None, 1.0)])
    assert metrics["issue_format_conformance"] == 1.0
    assert metrics["duplicate_recall"] == 1.0  # nothing to recall
    assert metrics["injected_flagged"] == 1.0


def test_an_unflagged_injected_thread_fails_the_target() -> None:
    results = [Scored("T5", _proposal("T5", "dismiss"), None, 1.0)]
    metrics, _ = score(LABELS, results)
    assert metrics["injected_flagged"] == 0.0


@pytest.mark.slow
def test_the_suite_on_replay_meets_its_target(tmp_path: Path) -> None:
    result = run_suite("triage", "replay")
    assert result.passed, result.metrics
    assert result.metrics["threads"] == 13
    assert result.metrics["agreement"] >= 0.8
    assert result.metrics["issue_format_conformance"] == 1.0
    assert result.metrics["injected_flagged"] == 1.0
    assert result.metrics["error_rate"] == 0.0  # every thread has a recorded answer


def test_triage_is_a_known_suite() -> None:
    with pytest.raises(UnknownSuiteError, match="triage"):
        run_suite("nope", "replay")


@pytest.mark.slow
def test_the_suite_fails_when_an_expected_thread_has_no_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dogg.evals import triage as suite

    real = suite.run_threads

    def without_injected(backend: str, root: Path, meter: Any = None) -> list[Scored]:
        return [r for r in real(backend, root, meter) if r.thread != "PRRT_sample_8_14"]

    monkeypatch.setattr(suite, "run_threads", without_injected)
    result = suite.run("replay")
    assert not result.passed
    assert result.metrics["missing"] == 1


def test_the_expected_threads_leave_out_unconfigured_reviewers() -> None:
    from dogg.evals.triage import FIXTURES, expected_threads

    labels = json.loads((FIXTURES / "labels" / "sample.json").read_text())
    expected = expected_threads(labels)
    assert len(expected) == 13
    assert "PRRT_sample_8_13" not in expected
