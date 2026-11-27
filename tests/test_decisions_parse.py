"""The decision parser and "Decide by" mapping (spec §2.3, §7.2)."""

from __future__ import annotations

import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

from dogg.conventions.decisions import map_decide_by, parse_decisions, resolve_dependencies
from dogg.conventions.discovery import discover
from dogg.gitops import read_file_at, resolve_ref
from dogg.models import AgentAnswer, Decision, DocAnchor
from dogg.store import Store

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE = REPO_ROOT / "fixtures" / "repos" / "sample.bundle"
TRUTH = json.loads((REPO_ROOT / "fixtures" / "decisions" / "sample.json").read_text())
PLANNING = TRUTH["branch"]
TODAY = date(2026, 11, 2)
OPTIONS = "| Option | R |\n|---|---|\n| (a) A | x |\n| (b) B | y |\n"
ANCHOR = DocAnchor(path="x.md", branch="m")


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    path = tmp_path / "sample"
    subprocess.run(["git", "clone", "--quiet", str(BUNDLE), str(path)], check=True)
    return path


def _parse_sample(repo: Path) -> dict[str, Decision]:
    found = discover(repo)
    decisions: list[Decision] = []
    for doc in found.docs:
        if doc.lifecycle == "retired" or not doc.path.endswith(".md"):
            continue
        text = read_file_at(repo, resolve_ref(repo, doc.branch), doc.path) or ""
        anchor = DocAnchor(path=doc.path, branch=doc.branch, commit=doc.commit)
        decisions.extend(parse_decisions(text, anchor, fallback_date=TODAY).decisions)
    return {d.id: d for d in resolve_dependencies(decisions)}


# --- The sample project ---


def test_parser_reads_every_sample_decision(sample: Path) -> None:
    parsed = _parse_sample(sample)
    assert set(parsed) == {d["id"] for d in TRUTH["decisions"]}
    for want in TRUTH["decisions"]:
        got = parsed[want["id"]]
        context = want["id"]
        assert got.source.path == want["doc"], context
        assert [o.key for o in got.options] == want["options"], context
        assert got.recommendation == want["recommendation"], context
        assert got.status == want["status"], context
        assert (got.answer.option if got.answer else None) == want["answer"], context
        assert got.gate == want["gate"], context
        assert got.depends_on == want["depends_on"], context
        assert got.gate_unmapped == want.get("unmapped", False), context
        assert bool(got.parse_warnings) == want.get("conflict", False), context
        assert got.origin == "parsed", context


def test_prose_decisions_come_back_as_candidates(sample: Path) -> None:
    for want in TRUTH["prose_only"]:
        text = read_file_at(sample, "origin/main", want["path"]) or ""
        parsed = parse_decisions(
            text, DocAnchor(path=want["path"], branch="main"), fallback_date=TODAY
        )
        assert parsed.decisions == []
        assert any(want["contains"] in c.text for c in parsed.candidates)


def test_review_log_fills_an_answer_and_its_date(sample: Path) -> None:
    decision = _parse_sample(sample)["P2"]
    assert decision.answer is not None
    assert decision.answer.decided_on == date(2026, 10, 9)
    assert decision.answer.note == "two roles are enough"


def test_a_heading_with_an_id_and_no_decision_shape_is_only_a_candidate() -> None:
    parsed = parse_decisions(
        "### Q1 results\n\nRevenue went up.\n",
        DocAnchor(path="x.md", branch="main"),
        fallback_date=TODAY,
    )
    assert parsed.decisions == []
    assert [c.heading for c in parsed.candidates] == ["Q1 results"]


def test_an_answer_outside_the_options_stays_open() -> None:
    text = (
        "### S1 — Q\n\n**decided 2026-01-01, (z) Nope**\n\n"
        "| Option | R |\n|---|---|\n| (a) A | x |\n"
    )
    parsed = parse_decisions(text, DocAnchor(path="x.md", branch="m"), fallback_date=TODAY)
    assert parsed.decisions[0].status == "open"
    assert parsed.warnings


SUMMARY = "| ID | Decision | Recommended | Decided |\n|---|---|---|---|\n"


def test_a_summary_row_alone_offers_its_recommended_option() -> None:
    """S35: with no options table, the Recommended cell is the decision's one option."""
    text = SUMMARY + "| S13 | Spec review | (a) One reader | |\n"
    decision = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    assert [(o.key, o.label) for o in decision.options] == [("a", "One reader")]
    assert decision.recommendation == "a"
    assert decision.status == "open"


def test_an_options_table_wins_over_the_summary_row() -> None:
    text = SUMMARY + "| S1 | Q | (a) A | |\n\n### S1 — Q\n\n" + OPTIONS
    decision = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    assert [(o.key, o.label) for o in decision.options] == [("a", "A"), ("b", "B")]


@pytest.mark.parametrize("cell", ["(a)", "One reader", ""])
def test_a_recommended_cell_without_a_key_and_label_adds_no_option(cell: str) -> None:
    text = SUMMARY + f"| S1 | Q | {cell} | |\n"
    assert parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0].options == []


def test_a_summary_row_answered_off_its_lone_option_stands() -> None:
    """The row's option isn't the whole list, so another key is not ruled out."""
    text = SUMMARY + "| S1 | Q | (a) A | (b) B |\n"
    parsed = parse_decisions(text, ANCHOR, fallback_date=TODAY)
    decision = parsed.decisions[0]
    assert decision.status == "decided"
    assert decision.answer is not None and decision.answer.option == "b"
    assert not parsed.warnings


def test_code_fences_are_not_decisions() -> None:
    text = "```markdown\n### S1 — Q\n\n**decided 2026-01-01, (a) A**\n```\n"
    parsed = parse_decisions(text, DocAnchor(path="x.md", branch="m"), fallback_date=TODAY)
    assert parsed.decisions == []


@pytest.mark.parametrize(
    ("raw", "gate"),
    [
        ("Before design", "before:design"),
        ("before the design reference", "before:design"),
        ("Before the spec", "before:spec"),
        ("before spec", "before:spec"),
        ("Before the roadmap", "before:roadmap"),
        ("before planning", "before:roadmap"),
        ("Stage 3", "before:stage:3"),
        ("Before Stage 2", "before:stage:2"),
        ("phase 4", "before:stage:4"),
        ("Before Phase 5", "before:stage:5"),
        ("before merge", "before:merge:*"),
        ("Before the PR merges", "before:merge:*"),
        ("Alex, before Stage 0", "before:stage:0"),
    ],
)
def test_decide_by_table(raw: str, gate: str) -> None:
    assert map_decide_by(raw).gate == gate


def test_decide_by_dependencies_unmapped_and_saved() -> None:
    assert map_decide_by("Once Q12 is answered").depends_on == ("Q12",)
    assert map_decide_by("after S4").depends_on == ("S4",)
    assert map_decide_by(None).gate is None
    assert not map_decide_by(None).unmapped
    assert map_decide_by("when funded").unmapped
    saved = map_decide_by("When Funded", {"when funded": "before:stage:2"})
    assert saved.gate == "before:stage:2"
    assert not saved.unmapped


def _dep(decision_id: str, parent: str) -> Decision:
    return Decision(
        id=decision_id,
        question="q",
        options=[],
        depends_on=[parent],
        status="open",
        origin="parsed",
        source=DocAnchor(path="x.md", branch="m"),
    )


def test_dependency_cycles_and_unknown_parents_warn() -> None:
    cycle = {d.id: d for d in resolve_dependencies([_dep("A1", "A2"), _dep("A2", "A1")])}
    assert cycle["A1"].gate is None
    assert cycle["A1"].parse_warnings
    unknown = resolve_dependencies([_dep("A1", "Z9")])
    assert unknown[0].gate is None
    assert unknown[0].parse_warnings


# --- This repo's own spec ---


def test_parses_our_own_spec() -> None:
    text = (REPO_ROOT / "spec" / "README.md").read_text(encoding="utf-8")
    parsed = parse_decisions(
        text, DocAnchor(path="spec/README.md", branch="main"), fallback_date=date(2026, 11, 21)
    )
    by_id = {d.id: d for d in parsed.decisions}
    assert sorted(by_id, key=lambda i: int(i[1:])) == [f"S{n}" for n in range(1, 43)]
    assert all(d.status == "decided" for d in by_id.values())
    assert all(d.options and d.recommendation for d in by_id.values())
    assert all(not d.parse_warnings for d in by_id.values())
    assert not parsed.warnings
    s1, s23 = by_id["S1"].answer, by_id["S23"].answer
    assert s1 is not None and s1.option == "b"
    assert s1.decided_on == date(2026, 10, 21)
    assert by_id["S1"].recommendation == "c"
    assert by_id["S1"].gate == "before:stage:1"
    assert s23 is not None and s23.write_in == "Langfuse Cloud"


# --- Edge cases ---


OTHER_SECTION = "### S2 — Other\n\n| Option | R |\n|---|---|\n| (a) A | x |\n\n"


@pytest.mark.parametrize(
    "section",
    [
        "### S1 — Q\n\n**decided 2026-02-30, (a) A**\n\n| Option | R |\n|---|---|\n| (a) A | x |\n",
        "### S1 — Q\n\n| Option | R |\n|---|---|\n| (a) A | x |\n\n"
        "### Review log\n\nS1: a — why, 2026-02-30\n",
    ],
)
def test_an_impossible_date_leaves_only_that_decision_open(section: str) -> None:
    anchor = DocAnchor(path="x.md", branch="m")
    parsed = parse_decisions(OTHER_SECTION + section, anchor, fallback_date=TODAY)
    by_id = {d.id: d for d in parsed.decisions}
    assert set(by_id) == {"S1", "S2"}
    assert by_id["S1"].status == "open"
    assert "2026-02-30" in by_id["S1"].parse_warnings[0]


@pytest.mark.parametrize("between", [" ", "\n"])
def test_a_bold_heading_can_carry_its_decided_marker(between: str) -> None:
    text = (
        f"**S1.** Question{between}**decided 2026-11-02, (a) A**\n\n"
        "| Option | R |\n|---|---|\n| (a) A | x |\n"
    )
    parsed = parse_decisions(text, DocAnchor(path="x.md", branch="m"), fallback_date=TODAY)
    decision = parsed.decisions[0]
    assert decision.question == "Question"
    assert decision.answer is not None
    assert decision.answer.option == "a"
    assert decision.answer.decided_on == date(2026, 11, 2)


def test_prose_decisions_in_lists_are_candidates() -> None:
    parsed = parse_decisions(
        "- We need to decide whether to retain backups\n", ANCHOR, fallback_date=TODAY
    )
    assert [c.text for c in parsed.candidates] == ["We need to decide whether to retain backups"]


def test_a_marker_stays_with_its_own_decision_on_adjacent_lines() -> None:
    text = f"**S1.** First\n\n{OPTIONS}\n**decided 2026-11-02, (a) A**\n**S2.** Second\n\n{OPTIONS}"
    by_id = {d.id: d for d in parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions}
    assert by_id["S1"].status == "decided"
    assert by_id["S2"].status == "open"
    assert by_id["S2"].question == "Second"


def test_a_marker_in_inline_code_is_only_an_example() -> None:
    # The space after the closing ** lets the marker pattern match, so only the span check saves it.
    text = f"**S1.** Emit `**decided 2026-11-02, (a) A** here`?\n\n{OPTIONS}"
    decision = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    assert decision.status == "open"
    assert "decided 2026-11-02" in decision.question


@pytest.mark.parametrize("start", ["### S1 — Q", "**S1.** Q"])
def test_two_markers_on_one_decision_conflict(start: str) -> None:
    text = f"{start} **decided 2026-11-02, (a) A** **decided 2026-11-02, (b) B**\n\n{OPTIONS}"
    decision = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    assert decision.status == "open"
    assert decision.parse_warnings


def test_saved_gate_mapping_matches_however_it_is_spaced(tmp_path: Path) -> None:
    store = Store(tmp_path / "ledger.sqlite")
    store.save_gate_mapping("p", "When\n  Funded", "before:stage:2")
    assert map_decide_by("when funded", store.gate_mappings("p")).gate == "before:stage:2"
    assert map_decide_by("WHEN   FUNDED", store.gate_mappings("p")).gate == "before:stage:2"


def test_a_subheading_stays_part_of_its_decision() -> None:
    text = (
        "### S1 — Which database?\n\n#### Options\n\n"
        f"{OPTIONS}\n#### Answer\n\n**decided 2026-11-02, (b) B**\n\n"
        "### S2 — Next\n\n"
        f"{OPTIONS}\n## Appendix\n\n**decided 2026-11-02, (a) A**\n"
    )
    by_id = {d.id: d for d in parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions}
    assert [o.key for o in by_id["S1"].options] == ["a", "b"]
    assert by_id["S1"].answer is not None
    assert by_id["S1"].answer.option == "b"
    # A heading at a higher level ends S2, so the marker under it is not S2's answer.
    assert by_id["S2"].status == "open"


def test_a_marker_in_a_multiline_code_span_is_only_an_example() -> None:
    text = (
        f"**S1.** Q\n\n{OPTIONS}\n"
        "Use `this form:\n**decided 2026-11-02, (a) A**\n` as an example.\n"
    )
    decision = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    assert decision.status == "open"


def test_a_bold_decision_after_a_heading_one_ends_at_any_heading() -> None:
    text = (
        f"### S1 — First\n\n{OPTIONS}\n**S2.** Second\n\n{OPTIONS}\n"
        "#### Appendix\n\n**decided 2026-11-02, (a) A**\n"
    )
    by_id = {d.id: d for d in parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions}
    assert by_id["S2"].status == "open"


def test_adjacent_bold_decisions_keep_their_own_lines() -> None:
    text = f"Intro.\n\n**S1.** First\n**S2.** Second\n\n{OPTIONS}"
    by_id = {d.id: d for d in parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions}
    assert by_id["S2"].source.line == 4


def test_a_lone_backtick_does_not_hide_the_next_decision() -> None:
    text = f"Use a literal ` here.\n**S2.** Choose ``cache``\n\n{OPTIONS}"
    by_id = {d.id: d for d in parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions}
    assert "S2" in by_id


# --- Agent-answered (S36) ---

AGENT = "**Agent-answered: (b) B.** Follows from S0 (a): posts are found by trail."


@pytest.mark.parametrize(
    "start", ["### S1 — Q\n\n{line}\n\n{options}", "**S1.** Q\n{line}\n\n{options}"]
)
def test_an_agent_answered_line_is_read_and_the_decision_stays_open(start: str) -> None:
    text = start.format(line=AGENT, options=OPTIONS)
    parsed = parse_decisions(text, ANCHOR, fallback_date=TODAY)
    decision = parsed.decisions[0]
    assert decision.status == "open"
    assert decision.answer is None
    assert decision.agent_answer == AgentAnswer(
        option="b", basis="Follows from S0 (a): posts are found by trail."
    )
    assert not decision.parse_warnings and not parsed.warnings
    assert "agent_answer" in decision.model_dump()


def test_a_decision_without_an_agent_answer_dumps_as_before() -> None:
    decision = parse_decisions(f"### S1 — Q\n\n{OPTIONS}", ANCHOR, fallback_date=TODAY).decisions[0]
    assert "agent_answer" not in decision.model_dump()


def test_an_agent_answered_line_needs_a_basis() -> None:
    text = f"### S1 — Q\n\n**Agent-answered: (b) B.**\n\n{OPTIONS}"
    parsed = parse_decisions(text, ANCHOR, fallback_date=TODAY)
    assert parsed.decisions[0].agent_answer is None
    assert [w.decision_id for w in parsed.warnings] == ["S1"]
    assert "no basis" in parsed.warnings[0].message
    assert not parsed.decisions[0].parse_warnings  # the user can still answer it


@pytest.mark.parametrize(
    "answer",
    ["**decided 2026-11-02, (a) A**\n\n", ""],
)
def test_a_human_answer_wins_over_the_agent(answer: str) -> None:
    log = "" if answer else "\n### Review log\n\nS1: a — mine, 2026-11-02\n"
    text = f"### S1 — Q\n\n{answer}{AGENT}\n\n{OPTIONS}{log}"
    parsed = parse_decisions(text, ANCHOR, fallback_date=TODAY)
    decision = parsed.decisions[0]
    assert decision.status == "decided"
    assert decision.answer is not None and decision.answer.option == "a"
    assert decision.agent_answer is None
    assert not parsed.warnings


@pytest.mark.parametrize(
    ("line", "wording"),
    [
        ("**Agent-answered: (c) C.** Because.", "not one of its options"),
        ("**Agent-answered: (b) Something else.** Because.", "reads 'B'"),
    ],
)
def test_an_agent_answer_off_the_options_warns_and_is_ignored(line: str, wording: str) -> None:
    parsed = parse_decisions(f"### S1 — Q\n\n{line}\n\n{OPTIONS}", ANCHOR, fallback_date=TODAY)
    decision = parsed.decisions[0]
    assert decision.agent_answer is None and decision.status == "open"
    assert len(parsed.warnings) == 1 and wording in parsed.warnings[0].message
    assert not decision.parse_warnings
