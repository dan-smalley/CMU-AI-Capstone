"""The reply shorthand (spec §7.3)."""

from __future__ import annotations

import pytest

from dogg.conventions.shorthand import parse_shorthand
from dogg.models import Decision, DecisionAnswer, DocAnchor, Option


def _decision(decision_id: str, keys: str = "abc") -> Decision:
    return Decision(
        id=decision_id,
        question="q",
        options=[Option(key=k, label=k.upper()) for k in keys],
        status="open",
        origin="parsed",
        source=DocAnchor(path="x.md", branch="m"),
    )


OPEN = [_decision("R1"), _decision("S4"), _decision("Q7")]


def test_shorthand_spec_example() -> None:
    result = parse_shorthand(
        "R1: a, S4: (b) - prefer the cheaper one, Q7: other: wait for the user survey", OPEN
    )
    assert not result.errors
    assert result.answers == [
        DecisionAnswer(decision_id="R1", option="a"),
        DecisionAnswer(decision_id="S4", option="b", note="prefer the cheaper one"),
        DecisionAnswer(decision_id="Q7", write_in="wait for the user survey"),
    ]


@pytest.mark.parametrize("sep", [",", ";", "\n", ", ", " ;\n"])
def test_shorthand_separators(sep: str) -> None:
    result = parse_shorthand(f"R1: a{sep}S4: b", OPEN)
    assert not result.errors
    assert [a.decision_id for a in result.answers] == ["R1", "S4"]


@pytest.mark.parametrize("dash", ["—", "-"])
def test_shorthand_notes(dash: str) -> None:
    result = parse_shorthand(f"R1: a {dash} because, mostly, cost", OPEN)
    assert result.answers[0].note == "because, mostly, cost"


def test_shorthand_write_in_keeps_hyphens_and_takes_a_note() -> None:
    result = parse_shorthand("R1: other: a read-only mode - cheapest", OPEN)
    assert result.answers[0].write_in == "a read-only mode"
    assert result.answers[0].note == "cheapest"


@pytest.mark.parametrize(
    ("text", "position", "fragment"),
    [
        ("Z9: a", 0, "not an open decision"),
        ("R1: a, Z9: b", 7, "not an open decision"),
        ("R1: z", 4, "no option"),
        ("R1:", 3, "expected an option"),
        ("R1: other:", 4, "needs some text"),
        ("R1: a, nonsense", 5, "unexpected text"),
        ("nonsense", 0, "Expected ID"),
        ("R1: a, R1: b", 7, "answered twice"),
        ("", 0, "Nothing"),
    ],
)
def test_shorthand_errors(text: str, position: int, fragment: str) -> None:
    result = parse_shorthand(text, OPEN)
    assert result.answers == []
    assert result.errors
    assert result.errors[0].position == position
    assert fragment in result.errors[0].message
