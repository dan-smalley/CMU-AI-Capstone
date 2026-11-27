"""Task 4.3: the `decisions-draft` suite (spec §14.2, S34)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dogg.agents.decision import DecisionContext, draft_input
from dogg.evals import decisions_draft as suite
from dogg.evals import run_suite
from dogg.evals.decisions_draft import Drafted, load_history, request_for, score


def test_the_history_is_our_own_spec_s1_to_s32() -> None:
    history = load_history()
    assert [item["id"] for item in history] == [f"S{n}" for n in range(1, 33)]
    for item in history:
        assert 2 <= len(item["options"]) <= 5
        assert 2 <= len(item["criteria"]) <= 4
        assert item["chosen"] in {o["key"] for o in item["options"]} | {"write-in"}
    assert [i["id"] for i in history if i["chosen"] == "write-in"] == ["S23"]


def test_eval_input_hides_the_answer(tmp_path: Path) -> None:
    """The agent sees the question, criteria and options; never the choice, the spec's
    recommendation or a "decided" line, and (below) no tools that could read them."""
    ctx = DecisionContext(project="sample", backends=[], ledger=None, tools=())  # type: ignore[arg-type]
    for item in load_history():
        request = request_for(item)
        assert request.options is not None and len(request.options) == len(item["options"])
        dumped = json.dumps(draft_input(ctx, request).model_dump(mode="json")).lower()
        assert "recommended:" not in dumped and "**decided" not in dumped
        assert '"chosen"' not in dumped and "write_in" not in dumped
        if item["write_in"]:
            assert item["write_in"].lower() not in dumped


def test_live_backends_get_no_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def fake(name: str, cfg: Any, servers: list[Any]) -> Any:
        seen.append(servers)
        return object()

    monkeypatch.setattr(suite, "build_backend", fake)
    suite._backend("claude")
    assert seen == [[]]


def test_the_report_arithmetic() -> None:
    history = [
        {"id": "S1", "chosen": "b", "recommended": "c"},
        {"id": "S2", "chosen": "c", "recommended": "c"},
        {"id": "S3", "chosen": "a", "recommended": "a"},
        {"id": "S4", "chosen": "write-in", "recommended": "a"},
    ]
    results = [
        Drafted("S1", "b", None, 2.0),  # agrees where the user overrode the spec
        Drafted("S2", "a", None, 2.0),
        Drafted("S3", None, "schema error", 2.0),
        Drafted("S4", "a", None, 2.0),
    ]
    metrics, cases = score(history, results)
    assert metrics["scored"] == 3 and metrics["write_ins"] == 1
    assert metrics["agreement"] == pytest.approx(1 / 3)
    assert metrics["agreement_where_user_overrode_the_spec"] == 1.0
    assert metrics["agrees_with_spec_recommendation"] == pytest.approx(1 / 4)
    assert metrics["format_conformance"] == pytest.approx(3 / 4)
    assert [c["agree"] for c in cases] == [True, False, False, "write-in"]


@pytest.mark.slow
def test_the_suite_on_replay_answers_every_decision() -> None:
    result = run_suite("decisions-draft", "replay")
    assert result.passed, result.cases
    assert result.metrics["format_conformance"] == 1.0 and result.metrics["scored"] == 31
