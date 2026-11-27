"""The reply shorthand (spec §7.3). Parses only: nothing is applied here.

A separator splits replies only where another reply's `ID:` follows it, so a comma inside a note or
a write-in stays in the text. `R1: a, nonsense` is still an error, because "nonsense" is not a note.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from dogg.models import Decision, DecisionAnswer

_SPLIT = re.compile(r"[,;\n]\s*(?=[A-Z]{1,3}[0-9]+\s*:)")
_REPLY = re.compile(r"\s*(?P<id>[^\s:]+)\s*:\s*(?P<rest>.*)\Z", re.DOTALL)
_ID = re.compile(r"[A-Z]{1,3}[0-9]{1,3}\Z")
_OPTION = re.compile(r"(?:\((?P<paren>[A-Za-z])\)|(?P<bare>[A-Za-z]))(?=[\s,;—-]|\Z)")
_OTHER = re.compile(r"other\s*:\s*", re.IGNORECASE)
_NOTE = re.compile(r"\s+(?:—|-)\s*|(?:—)\s*")


@dataclass(frozen=True)
class ShorthandError:
    position: int  # offset into the input
    message: str


@dataclass
class ShorthandResult:
    answers: list[DecisionAnswer] = field(default_factory=list)
    errors: list[ShorthandError] = field(default_factory=list)


def _segments(text: str) -> list[tuple[int, str]]:
    segments: list[tuple[int, str]] = []
    start = 0
    for match in _SPLIT.finditer(text):
        segments.append((start, text[start : match.start()]))
        start = match.end()
    segments.append((start, text[start:]))
    return segments


def _split_note(text: str) -> tuple[str, str | None]:
    match = _NOTE.search(text)
    if match is None:
        return text.strip(), None
    return text[: match.start()].strip(), text[match.end() :].strip() or None


def parse_shorthand(text: str, open_decisions: Iterable[Decision]) -> ShorthandResult:
    """Parse replies against a project's open decisions. Any error means no answers at all."""
    known = {decision.id: decision for decision in open_decisions}
    result = ShorthandResult()
    if not text.strip():
        result.errors.append(ShorthandError(0, "Nothing to parse."))
        return result

    seen: set[str] = set()
    for start, segment in _segments(text):
        if not segment.strip():
            continue
        position = start + len(segment) - len(segment.lstrip())
        match = _REPLY.match(segment)
        if match is None or not _ID.match(match["id"]):
            result.errors.append(
                ShorthandError(position, f"Expected ID: choice, got {segment.strip()!r}.")
            )
            continue
        decision_id = match["id"]
        rest_at = start + match.start("rest")
        decision = known.get(decision_id)
        if decision is None:
            result.errors.append(
                ShorthandError(position, f"{decision_id} is not an open decision.")
            )
            continue
        if decision_id in seen:
            result.errors.append(ShorthandError(position, f"{decision_id} is answered twice."))
            continue
        seen.add(decision_id)
        answer = _parse_choice(decision, match["rest"], rest_at, result)
        if answer is not None:
            result.answers.append(answer)

    if result.errors:
        result.answers = []
    return result


def _parse_choice(
    decision: Decision, rest: str, position: int, result: ShorthandResult
) -> DecisionAnswer | None:
    other = _OTHER.match(rest)
    if other is not None:
        write_in, note = _split_note(rest[other.end() :])
        if not write_in:
            result.errors.append(ShorthandError(position, f"{decision.id}: other needs some text."))
            return None
        return DecisionAnswer(decision_id=decision.id, write_in=write_in, note=note)

    option = _OPTION.match(rest)
    if option is None:
        result.errors.append(
            ShorthandError(position, f"{decision.id}: expected an option key or other: text.")
        )
        return None
    key = option["paren"] or option["bare"]
    if key not in {o.key for o in decision.options}:
        result.errors.append(ShorthandError(position, f"{decision.id} has no option {key!r}."))
        return None
    tail = rest[option.end() :]
    if not tail.strip():
        return DecisionAnswer(decision_id=decision.id, option=key)
    note_match = _NOTE.match(tail)
    if note_match is None:
        result.errors.append(
            ShorthandError(
                position + option.end(), f"{decision.id}: unexpected text after the option."
            )
        )
        return None
    return DecisionAnswer(
        decision_id=decision.id, option=key, note=tail[note_match.end() :].strip() or None
    )
