"""Task 8: ledger-mcp, driven through MultiServerMCPClient over stdio."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from langchain_mcp_adapters.client import MultiServerMCPClient

from dogg.gitops import git
from dogg.ledger import Ledger, LedgerError, gate_matches, gate_name
from dogg.models import DecisionAnswer
from dogg.store import Store
from tests.support import PLANNING, clone_sample, register_sample

TODAY = date(2026, 11, 2)


@pytest.fixture
def ledger(tmp_path: Path) -> Ledger:
    store = Store(tmp_path / "state" / "ledger.sqlite")
    register_sample(store, clone_sample(tmp_path / "sample"))
    return Ledger(tmp_path / "state", store, today=lambda: TODAY)


def _refs(gate: dict[str, Any]) -> set[str]:
    return {blocker["ref"] for blocker in gate["blockers"]}


def _text(result: Any) -> str:
    if isinstance(result, str):
        return result
    return "".join(part["text"] for part in result if part.get("type") == "text")


@pytest.mark.slow
@pytest.mark.parametrize(
    ("key", "name"),
    [
        ("before:design", "Design Gate (G1)"),
        ("before:spec", "Spec Gate (G2)"),
        ("before:roadmap", "Roadmap Gate (G3)"),
        ("before:stage:3", "Stage 3 Build Gate (G4)"),
        ("before:merge:stage-2", "Stage 2 Merge Gate (G5)"),
        ("before:merge:*", "Merge Gate (G5)"),
        ("before:merge:feature-x", "Merge Gate for feature-x (G5)"),
    ],
)
def test_each_gate_has_a_short_name_with_its_number(key: str, name: str) -> None:
    assert gate_name(key) == name


def test_tools_over_stdio(tmp_path: Path) -> None:
    state = tmp_path / "state"
    store = Store(state / "ledger.sqlite")
    repo = clone_sample(tmp_path / "sample")
    register_sample(store, repo)
    store.close()

    async def drive() -> dict[str, dict[str, Any]]:
        client = MultiServerMCPClient(
            {
                "ledger": {
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": ["-m", "dogg.mcp_servers.ledger.server"],
                    "env": {**os.environ, "DOGG_HOME": str(state)},
                }
            }
        )
        tools = {tool.name: tool for tool in await client.get_tools()}
        assert set(tools) == {
            "list_decisions",
            "get_decision",
            "get_gate_status",
            "list_docs",
            "record_decision",
            "add_decision",
            "set_doc_lifecycle",
            "search_docs",
        }
        gates = {}
        for key in (
            "before:design",
            "before:spec",
            "before:roadmap",
            "before:stage:2",
            "before:merge:7",
        ):
            result = await tools["get_gate_status"].ainvoke({"project": "sample", "gate": key})
            gates[key] = json.loads(_text(result))
        return gates

    gates = asyncio.run(drive())
    assert _refs(gates["before:design"]) == {"N1", "S12"}
    assert _refs(gates["before:spec"]) == {"A1", "P1", "S13", "trailpost-implementation-plan.md"}
    assert _refs(gates["before:roadmap"]) == {"S1", "S14", "spec/README.md"}
    assert {"S3", "S6", "S7", "S8"} <= _refs(gates["before:stage:2"])
    assert _refs(gates["before:merge:7"]) == {"S5", "S11"}
    assert not any(gate["passed"] for gate in gates.values())
    assert set(gates["before:merge:7"]["kinds"]) == {"decision", "review"}


def test_writes_default_to_dry_run(ledger: Ledger, tmp_path: Path) -> None:
    repo = tmp_path / "sample"
    head = git(repo, "rev-parse", PLANNING).stdout
    outcome = ledger.record_decision("sample", DecisionAnswer(decision_id="A1", option="b"))
    assert outcome.commit is None
    assert "decided 2026-11-02, (b) A managed platform" in outcome.diff
    assert git(repo, "rev-parse", PLANNING).stdout == head


def test_extracted_decisions_never_block_or_answer(ledger: Ledger, tmp_path: Path) -> None:
    decision = ledger.get_decision("sample", "A1").model_copy(
        update={"id": "X1", "origin": "extracted", "gate": "before:design", "status": "decided"}
    )
    store = Store(tmp_path / "state" / "ledger.sqlite")
    store.save_proposed("sample", decision)
    assert "X1" not in _refs(ledger.get_gate_status("sample", "before:design").model_dump())
    assert ledger.get_decision("sample", "X1").status == "proposed"
    problems = ledger.check_answers("sample", [DecisionAnswer(decision_id="X1", option="a")])
    assert "only proposed" in problems[0].message


def test_an_agent_cannot_shadow_a_parsed_decision(ledger: Ledger, tmp_path: Path) -> None:
    forged = ledger.get_decision("sample", "A1").model_copy(
        update={"origin": "extracted", "status": "decided"}
    )
    Store(tmp_path / "state" / "ledger.sqlite").save_proposed("sample", forged)
    assert ledger.get_decision("sample", "A1").status == "open"
    assert "A1" in _refs(ledger.get_gate_status("sample", "before:spec").model_dump())


def test_a_saved_mapping_makes_an_unmapped_decision_block(ledger: Ledger, tmp_path: Path) -> None:
    assert "S9" not in _refs(ledger.get_gate_status("sample", "before:design").model_dump())
    store = Store(tmp_path / "state" / "ledger.sqlite")
    store.save_gate_mapping("sample", "When the budget allows", "before:design")
    assert "S9" in _refs(ledger.get_gate_status("sample", "before:design").model_dump())


def test_edited_approved_doc_blocks_again(ledger: Ledger, tmp_path: Path) -> None:
    plan = "trailpost-implementation-plan.md"
    ledger.set_doc_lifecycle("sample", plan, "agreed", dry_run=False)
    assert plan not in _refs(ledger.get_gate_status("sample", "before:spec").model_dump())
    repo = tmp_path / "sample"
    git(repo, "switch", "--quiet", PLANNING)
    with (repo / plan).open("a", encoding="utf-8") as handle:
        handle.write("\nA later edit.\n")
    git(repo, "commit", "--quiet", "-am", "Edit the plan")
    assert plan in _refs(ledger.get_gate_status("sample", "before:spec").model_dump())


def test_recording_an_answer_in_an_approved_doc_keeps_it_approved(ledger: Ledger) -> None:
    """P1 lives in the plan: answering it, as the gate asks, must not undo the plan's approval."""
    plan = "trailpost-implementation-plan.md"
    ledger.set_doc_lifecycle("sample", plan, "agreed", dry_run=False)
    ledger.record_decision(
        "sample", DecisionAnswer(decision_id="P1", option="a", note="invites first"), dry_run=False
    )
    assert ledger.get_decision("sample", "P1").status == "decided"
    assert plan not in _refs(ledger.get_gate_status("sample", "before:spec").model_dump())


def test_a_record_commit_that_edits_more_than_the_answer_needs_approval(
    ledger: Ledger, tmp_path: Path
) -> None:
    plan = "trailpost-implementation-plan.md"
    ledger.set_doc_lifecycle("sample", plan, "agreed", dry_run=False)
    repo = tmp_path / "sample"
    git(repo, "switch", "--quiet", PLANNING)
    with (repo / plan).open("a", encoding="utf-8") as handle:
        handle.write("\nA later edit.\n")
    git(repo, "commit", "--quiet", "-am", "Record P1: a forged subject")
    assert plan in _refs(ledger.get_gate_status("sample", "before:spec").model_dump())


def test_a_record_commit_that_rewrites_the_question_needs_approval(
    ledger: Ledger, tmp_path: Path
) -> None:
    """A line naming the ID is not enough: only the answer's own fields may change."""
    plan = "trailpost-implementation-plan.md"
    ledger.set_doc_lifecycle("sample", plan, "agreed", dry_run=False)
    repo = tmp_path / "sample"
    git(repo, "switch", "--quiet", PLANNING)
    text = (repo / plan).read_text(encoding="utf-8")
    question = "How do clubs sign up?"
    assert question in text
    (repo / plan).write_text(text.replace(question, "How do clubs join?"), encoding="utf-8")
    git(repo, "commit", "--quiet", "-am", "Record P1: Invite only")
    assert plan in _refs(ledger.get_gate_status("sample", "before:spec").model_dump())


def _record_by_hand(repo: Path, plan: str, edit: Any, subject: str) -> None:
    git(repo, "switch", "--quiet", PLANNING)
    text = (repo / plan).read_text(encoding="utf-8")
    (repo / plan).write_text(edit(text), encoding="utf-8")
    git(repo, "commit", "--quiet", "-am", subject)
    git(repo, "switch", "--quiet", "main")


def test_a_record_commit_that_also_deletes_a_line_needs_approval(
    ledger: Ledger, tmp_path: Path
) -> None:
    """A deleted line that reads like a patch header (`--x` shows as `---x`) is still an edit."""
    plan = "trailpost-implementation-plan.md"
    repo = tmp_path / "sample"
    git(repo, "switch", "--quiet", PLANNING)
    with (repo / plan).open("a", encoding="utf-8") as handle:
        handle.write("\n--require-auth\n")
    git(repo, "commit", "--quiet", "-am", "Add a flag")
    git(repo, "switch", "--quiet", "main")
    ledger.set_doc_lifecycle("sample", plan, "agreed", dry_run=False)
    _record_by_hand(repo, plan, lambda t: t.replace("\n--require-auth\n", "\n"), "Record P1: x")
    assert plan in _refs(ledger.get_gate_status("sample", "before:spec").model_dump())


def test_a_record_commit_that_touches_another_decision_needs_approval(
    ledger: Ledger, tmp_path: Path
) -> None:
    plan = "trailpost-implementation-plan.md"
    ledger.set_doc_lifecycle("sample", plan, "agreed", dry_run=False)
    p2 = ledger.get_decision("sample", "P2")
    assert p2.status == "decided"
    repo = tmp_path / "sample"
    text = git(repo, "show", f"{PLANNING}:{plan}").stdout
    # P2 is answered in the plan's review log; a "Record P1" commit rewrites P2's answer.
    entry = next(line for line in text.splitlines() if line.startswith("P2: "))
    _record_by_hand(
        repo, plan, lambda t: t.replace(entry, entry.replace("P2: a", "P2: b")), "Record P1: x"
    )
    assert plan in _refs(ledger.get_gate_status("sample", "before:spec").model_dump())


def test_a_write_in_with_a_pipe_keeps_the_spec_approved(ledger: Ledger) -> None:
    """The writer escapes `|` in the summary table; the check reads it the same way."""
    spec = "spec/README.md"
    ledger.set_doc_lifecycle("sample", spec, "agreed", dry_run=False)
    ledger.record_decision(
        "sample",
        DecisionAnswer(decision_id="S1", write_in="SQLite | Postgres later"),
        dry_run=False,
    )
    assert ledger.get_decision("sample", "S1").status == "decided"
    assert spec not in _refs(ledger.get_gate_status("sample", "before:roadmap").model_dump())


def test_a_stage_with_no_plan_cannot_pass(ledger: Ledger) -> None:
    status = ledger.get_gate_status("sample", "before:stage:3")
    assert "before:stage:3" in _refs(status.model_dump())


def test_a_conflicted_decision_cannot_be_answered(ledger: Ledger) -> None:
    problems = ledger.check_answers("sample", [DecisionAnswer(decision_id="S5", option="a")])
    assert "conflicting answers" in problems[0].message
    with pytest.raises(LedgerError, match="conflicting answers"):
        ledger.record_decision("sample", DecisionAnswer(decision_id="S5", option="a"))


def test_merge_gate_matching() -> None:
    assert gate_matches("before:merge:*", "before:merge:12")
    assert not gate_matches("before:merge:*", "before:spec")
    assert not gate_matches(None, "before:spec")


def test_unknown_gate_and_project_are_errors(ledger: Ledger) -> None:
    with pytest.raises(LedgerError):
        ledger.get_gate_status("sample", "whenever")
    with pytest.raises(LedgerError):
        ledger.list_docs("nope")


def test_an_added_decision_cannot_reuse_another_docs_id(ledger: Ledger) -> None:
    taken = ledger.get_decision("sample", "S1").model_copy(update={"origin": "drafted"})
    with pytest.raises(LedgerError, match=r"already defined in spec/README\.md"):
        ledger.add_decision("sample", taken, "trailpost-implementation-plan.md")


def test_a_decided_copy_in_another_doc_does_not_pass_the_gate(
    ledger: Ledger, tmp_path: Path
) -> None:
    repo = tmp_path / "sample"
    git(repo, "switch", "--quiet", PLANNING)
    # naming.md sorts before trailpost-design-reference.md, so its copy of A1 would be held.
    with (repo / "docs" / "naming.md").open("a", encoding="utf-8") as handle:
        handle.write(
            "\n### A1 — Hosting\n\n**Decided by:** Sam, before the spec\n\n"
            "| Option | Ramifications |\n|---|---|\n| (a) Self-hosted | Cheap |\n"
            "| (b) A managed platform | Simple |\n\n**Decided:** (b) A managed platform\n"
        )
    git(repo, "commit", "--quiet", "-am", "Settle A1 in another doc")
    git(repo, "switch", "--quiet", "-")
    held = ledger.get_decision("sample", "A1")
    assert held.source.path == "docs/naming.md"
    assert held.status == "open"
    assert any("also defined" in warning for warning in held.parse_warnings)
    assert "A1" in _refs(ledger.get_gate_status("sample", "before:spec").model_dump())


def test_a_decision_in_two_docs_blocks_every_gate(ledger: Ledger, tmp_path: Path) -> None:
    repo = tmp_path / "sample"
    git(repo, "switch", "--quiet", PLANNING)
    # An open N1 due before the spec, in a doc that sorts after docs/naming.md (before design).
    with (repo / "trailpost-implementation-plan.md").open("a", encoding="utf-8") as handle:
        handle.write(
            "\n### N1 — Product name\n\n**Decided by:** Sam, before the spec\n\n"
            "| Option | Ramifications |\n|---|---|\n| (a) Trailpost | Taken |\n"
            "| (b) Cairn | Short |\n"
        )
    git(repo, "commit", "--quiet", "-am", "Ask N1 again for the spec")
    git(repo, "switch", "--quiet", "-")
    assert ledger.get_decision("sample", "N1").gate == "before:design"
    # A duplicated ID is a doc error: it blocks every gate, whatever each copy says.
    for key in ("before:design", "before:spec", "before:roadmap", "before:merge:7"):
        status = ledger.get_gate_status("sample", key)
        assert "N1" in _refs(status.model_dump())
    assert "more than one doc" in next(
        b.summary
        for b in ledger.get_gate_status("sample", "before:roadmap").blockers
        if b.ref == "N1"
    )


def test_ledger_mcp_registers_only_the_named_tools(ledger: Ledger) -> None:
    from dogg.mcp_servers.ledger.server import build_server

    server = build_server(ledger, {"list_decisions", "get_gate_status"})
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert names == {"list_decisions", "get_gate_status"}
    with pytest.raises(ValueError, match="record_everything"):
        build_server(ledger, {"record_everything"})
