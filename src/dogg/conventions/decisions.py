"""Decision parsing from the markdown AST, and "Decide by" mapping (spec §7.2, §2.3).

No LLM here. Whatever looks like a decision but does not parse comes back as a `Candidate` for
stage 4's extraction pass.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date

from markdown_it import MarkdownIt
from markdown_it.token import Token

from dogg.models import AgentAnswer, Answer, Decision, DocAnchor, Option

_ID = r"[A-Z]{1,3}[0-9]{1,3}"
_HEADING_ID = re.compile(
    rf"^(?P<id>{_ID})(?![A-Za-z0-9])\s*(?:[—\u2013:.\-]+\s*)?(?P<rest>.*)$", re.DOTALL
)
_BOLD_ID = re.compile(rf"^\*\*(?P<id>{_ID})\.?\*\*[.:]?\s*(?P<rest>.*)$", re.DOTALL)
_ID_CELL = re.compile(rf"^{_ID}\Z")
_MARKER = re.compile(
    r"\*\*decided\s+(?P<date>\d{4}-\d{2}-\d{2}),\s*"
    r"(?:\((?P<key>[A-Za-z])\)\s*(?P<label>.*?)|other:\s*(?P<write_in>.+?))\*\*(?=\s|$)",
    re.MULTILINE,
)
# A code span opens and closes with backtick runs of the same length (CommonMark): a lone `
# does not close at the first backtick of a longer run.
_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(?:.|\n)+?(?<!`)\1(?!`)")
# CommonMark keeps adjacent lines in one paragraph; each of these lines is its own statement.
_STATEMENT_START = re.compile(
    rf"^(?=\*\*(?:{_ID}\.?\*\*|decided\s|Decided by:|Recommended:|Agent-answered:))", re.MULTILINE
)


def _statements(content: str) -> list[tuple[int, str]]:
    """Split a paragraph into its statements, with each one's line offset in the paragraph.

    A statement start inside a code span, which may run across lines, is only an example.
    """
    code = [span.span() for span in _CODE_SPAN.finditer(content)]
    starts = [0] + [
        m.start()
        for m in _STATEMENT_START.finditer(content)
        if m.start() > 0 and not any(a < m.start() < b for a, b in code)
    ]
    ends = [*starts[1:], len(content)]
    return [(content.count("\n", 0, a), content[a:b]) for a, b in zip(starts, ends, strict=True)]


_DECIDED_BY = re.compile(r"^\*\*Decided by:\*\*\s*(?P<text>.+)$", re.DOTALL)
_RECOMMENDED = re.compile(r"\*\*Recommended:\s*\(?(?P<key>[A-Za-z])\)?[.,]?\*\*")
# `**Agent-answered: (b) Label.** Basis` (S36): the key and label in bold, the basis after it.
_AGENT_ANSWERED = re.compile(
    r"^\*\*Agent-answered:\s*\((?P<key>[A-Za-z])\)\s*(?P<label>.*?)\.?\s*\*\*(?P<basis>.*)$",
    re.DOTALL,
)
_KEY_ONLY = re.compile(r"^(?:Option\s+)?\(?(?P<key>[a-z])\)?\.?\Z")
_KEY_LABEL = re.compile(r"^\((?P<key>[a-z])\)\s+(?P<label>.+)$", re.DOTALL)
_LEADING_KEY = re.compile(r"^\((?P<key>[A-Za-z])\)")
_LOG_LINE = re.compile(
    rf"^(?:[-*]\s+)?(?P<id>{_ID})\s*:\s*"
    r"(?:other\s*:\s*(?P<write_in>.+?)|\(?(?P<key>[A-Za-z])\)?)"
    r"(?:\s*(?:—|\s-)\s*(?P<note>.*?))?"
    r"(?:,?\s*(?P<date>\d{4}-\d{2}-\d{2}))?\s*$"
)
# Prose that reads like a decision someone has yet to make, for the extraction pass.
_PROSE_HINT = re.compile(
    r"\b(?:we need to decide|need to choose|open question|to be decided|tbd:)", re.I
)

_GATE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"before (?:the )?design(?: reference)?\Z"), "before:design"),
    (re.compile(r"before (?:the )?spec\Z"), "before:spec"),
    (re.compile(r"before (?:the roadmap|planning)\Z"), "before:roadmap"),
    (re.compile(r"(?:before )?(?:stage|phase) (\d+)\Z"), "before:stage:{}"),
    (re.compile(r"before (?:merge|the pr merges)\Z"), "before:merge:*"),
)
_DEPENDENCY = re.compile(rf"^(?:once ({_ID}) is answered|after ({_ID}))\Z", re.IGNORECASE)


@dataclass(frozen=True)
class GateMapping:
    gate: str | None = None
    depends_on: tuple[str, ...] = ()
    unmapped: bool = False


def normalize_decide_by(text: str) -> str:
    """The form "Decide by" text is compared and saved in: case and spacing do not count."""
    return " ".join(text.casefold().split())


def map_decide_by(raw: str | None, saved: Mapping[str, str] | None = None) -> GateMapping:
    """Turn "Decide by" text into a gate key or a dependency (spec §2.3).

    A "Decided by" line may name a person first ("Alex, before Stage 0"), so each comma-separated
    part is tried, last first.
    """
    if raw is None or not raw.strip():
        return GateMapping()
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    for part in reversed(parts):
        text = normalize_decide_by(part)
        for pattern, gate in _GATE_PATTERNS:
            match = pattern.match(text)
            if match:
                return GateMapping(gate=gate.format(*match.groups()))
        dependency = _DEPENDENCY.match(" ".join(part.split()))
        if dependency:
            return GateMapping(depends_on=((dependency[1] or dependency[2]).upper(),))
    if saved:
        for key in (raw, *reversed(parts)):
            saved_gate = saved.get(normalize_decide_by(key))
            if saved_gate:
                return GateMapping(gate=saved_gate)
    return GateMapping(unmapped=True)


@dataclass(frozen=True)
class ParseWarning:
    decision_id: str | None
    message: str
    line: int | None = None


@dataclass(frozen=True)
class Candidate:
    """Text that looks like a decision but does not parse (spec §7.2)."""

    text: str
    line: int | None
    heading: str | None


@dataclass
class ParsedDoc:
    decisions: list[Decision] = field(default_factory=list)
    warnings: list[ParseWarning] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)


@dataclass(frozen=True)
class _Choice:
    key: str | None
    write_in: str | None
    on: date | None
    note: str | None
    where: str
    bad_date: str | None = None  # the date as written, when it is not a real date

    @property
    def same_as(self) -> tuple[str | None, str | None]:
        return (self.key, self.write_in)


@dataclass
class _Draft:
    id: str
    line: int | None = None
    heading: str | None = None
    question: str | None = None
    summary_question: str | None = None
    options: list[Option] = field(default_factory=list)
    recommendation: str | None = None
    # The summary row's Recommended cell as an option, `(a) One reader`: the decision's only
    # option when it has no options table of its own (S35).
    summary_option: Option | None = None
    decide_by: str | None = None
    # The first Agent-answered line (S36): its key, its label as written, and its basis.
    agent_answer: tuple[str, str, str] | None = None
    agent_line: int | None = None
    choices: list[_Choice] = field(default_factory=list)
    has_section_body: bool = False
    in_summary: bool = False


def _clean(text: str) -> str:
    text = text.strip()
    while len(text) > 4 and text.startswith("**") and text.endswith("**"):
        text = text[2:-2].strip()
    return text


def _table_rows(
    tokens: list[Token], start: int
) -> tuple[list[str], list[tuple[int | None, list[str]]], int]:
    """Read the table at `tokens[start]`. Returns its header, rows with lines, and the end index."""
    header: list[str] = []
    rows: list[tuple[int | None, list[str]]] = []
    row: list[str] = []
    in_head = False
    row_line: int | None = None
    index = start
    while True:
        token = tokens[index]
        if token.type == "thead_open":
            in_head = True
        elif token.type == "thead_close":
            in_head = False
        elif token.type == "tr_open":
            row = []
            row_line = token.map[0] + 1 if token.map else None
        elif token.type == "inline":
            row.append(token.content.strip())
        elif token.type == "tr_close":
            if in_head:
                header = row
            else:
                rows.append((row_line, row))
        elif token.type == "table_close":
            return header, rows, index
        index += 1


def _parse_options(
    header: list[str], rows: list[tuple[int | None, list[str]]]
) -> list[Option] | None:
    """An options table's rows as options, or None if this is not an options table."""
    options: list[Option] = []
    for _, cells in rows:
        if not cells:
            return None
        first = _clean(cells[0])
        only = _KEY_ONLY.match(first)
        joined = _KEY_LABEL.match(first)
        if only and len(cells) >= 2:
            ramifications = " ".join(c for c in cells[2:] if c) or None
            options.append(
                Option(key=only["key"], label=_clean(cells[1]), ramifications=ramifications)
            )
        elif joined:
            ramifications = " ".join(c for c in cells[1:] if c) or None
            options.append(
                Option(
                    key=joined["key"], label=joined["label"].strip(), ramifications=ramifications
                )
            )
        else:
            return None
    if not options or len({o.key for o in options}) != len(options):
        return None
    return options


def _column(header: list[str], *names: str) -> int | None:
    lowered = [cell.strip().casefold() for cell in header]
    for name in names:
        if name in lowered:
            return lowered.index(name)
    return None


def _decided_cell(cell: str) -> _Choice | None:
    text = _clean(cell)
    if (
        not text
        or text in {"—", "-", "\u2013"}
        or text.casefold() in {"tbd", "open", "no", "pending"}
    ):
        return None
    match = _LEADING_KEY.match(text)
    if match:
        return _Choice(match["key"], None, None, None, "the Decided column")
    write_in = re.sub(r"^other:\s*", "", text, flags=re.IGNORECASE)
    return _Choice(None, write_in, None, None, "the Decided column")


def parse_decisions(
    text: str,
    source: DocAnchor,
    *,
    fallback_date: date,
    decided_by: str = "unknown",
    gate_mappings: Mapping[str, str] | None = None,
) -> ParsedDoc:
    """Parse one doc. `fallback_date` dates an answer the doc gives no date for."""
    tokens = MarkdownIt("commonmark").enable("table").parse(text)
    drafts: dict[str, _Draft] = {}
    result = ParsedDoc()
    log_lines: list[tuple[int | None, str]] = []
    prose: list[tuple[str, int | None, str | None]] = []

    def draft(decision_id: str) -> _Draft:
        return drafts.setdefault(decision_id, _Draft(decision_id))

    current: _Draft | None = None
    current_level: int | None = None  # the heading level a decision opened at; None for **S1.**
    heading_text: str | None = None
    log_level: int | None = None
    index = 0
    list_depth = 0
    while index < len(tokens):
        token = tokens[index]
        if token.type == "heading_open":
            level = int(token.tag[1:])
            inline = tokens[index + 1].content.strip()
            line = token.map[0] + 1 if token.map else None
            heading_text = inline
            if log_level is not None and level <= log_level:
                log_level = None
            match = _HEADING_ID.match(_without_markers(inline))
            is_log = inline.casefold() == "review log"
            # A plain subheading such as `#### Options` stays part of the decision above it; a
            # heading at the decision's own level or higher ends it.
            if is_log or match or current_level is None or level <= current_level:
                current, current_level = None, None
            if is_log:
                log_level = level
            else:
                if match:
                    current, current_level = draft(match["id"]), level
                    current.line = current.line or line
                    current.heading = inline
                    current.question = match["rest"].strip() or current.question
                    _take_markers(inline, current)
            index += 3
            continue

        if token.type == "table_open":
            header, rows, end = _table_rows(tokens, index)
            _read_table(header, rows, current, draft)
            index = end + 1
            continue

        if token.type in {"bullet_list_open", "ordered_list_open"}:
            list_depth += 1
        elif token.type in {"bullet_list_close", "ordered_list_close"}:
            list_depth -= 1

        if token.type == "inline":
            line = token.map[0] + 1 if token.map else None
            content = token.content.strip()
            if log_level is not None:
                log_lines.extend((line, part) for part in content.splitlines())
            else:
                found_bold = False
                if list_depth == 0:
                    for offset, statement in _statements(content):
                        text = statement.strip()
                        if not text:
                            continue
                        bold = _BOLD_ID.match(_without_markers(text))
                        if bold:
                            found_bold = True
                            # A bold decision ends at any heading, whatever opened the one before.
                            current, current_level = draft(bold["id"]), None
                            here = None if line is None else line + offset
                            current.line = current.line or here
                            current.heading = current.heading or text
                            current.question = bold["rest"].strip() or current.question
                            _take_markers(text, current)
                        else:
                            here = None if line is None else line + offset
                            current = _read_paragraph(text, current, here, result)
                if _PROSE_HINT.search(content) and not found_bold:
                    prose.append((content, line, heading_text))
        index += 1

    for line, part in log_lines:
        _read_log_line(part, line, drafts, result)

    for item in drafts.values():
        if not (
            item.options
            or item.choices
            or item.decide_by
            or item.in_summary
            or item.has_section_body
        ):
            result.candidates.append(Candidate(item.question or item.id, item.line, item.heading))
            continue
        result.decisions.append(
            _finish(item, source, fallback_date, decided_by, gate_mappings, result)
        )
    result.candidates.extend(Candidate(t, ln, h) for t, ln, h in prose)
    return result


def _real_date(text: str | None) -> tuple[date | None, str | None]:
    """The date, and the text as written if it has the right shape but is no real date."""
    if text is None:
        return None, None
    try:
        return date.fromisoformat(text), None
    except ValueError:
        return None, text


def _markers(text: str) -> list[re.Match[str]]:
    """The decided markers in the text, leaving out examples inside inline code."""
    code = [span.span() for span in _CODE_SPAN.finditer(text)]
    return [m for m in _MARKER.finditer(text) if not any(a <= m.start() < b for a, b in code)]


def _without_markers(text: str) -> str:
    for marker in reversed(_markers(text)):
        text = text[: marker.start()] + text[marker.end() :]
    return text.strip()


def _take_markers(text: str, item: _Draft) -> None:
    for marker in _markers(text):
        item.choices.append(_marker_choice(marker))
        item.has_section_body = True


def _marker_choice(marker: re.Match[str]) -> _Choice:
    on, bad_date = _real_date(marker["date"])
    return _Choice(
        marker["key"],
        marker["write_in"].strip() if marker["write_in"] else None,
        on,
        None,
        "the decided marker",
        bad_date,
    )


def _read_table(
    header: list[str],
    rows: list[tuple[int | None, list[str]]],
    current: _Draft | None,
    draft: Callable[[str], _Draft],
) -> None:
    id_col = _column(header, "id")
    question_col = _column(header, "decision")
    if id_col is not None and question_col is not None:
        recommended_col = _column(header, "recommended", "recommendation")
        decide_col = _column(header, "decide by")
        decided_col = _column(header, "decided", "answer")
        for line, cells in rows:
            if id_col >= len(cells) or not _ID_CELL.match(_clean(cells[id_col])):
                continue
            item = draft(_clean(cells[id_col]))
            item.in_summary = True
            item.line = item.line or line
            if question_col < len(cells):
                item.summary_question = _clean(cells[question_col])
            if recommended_col is not None and recommended_col < len(cells):
                cell = _clean(cells[recommended_col])
                match = _LEADING_KEY.match(cell)
                item.recommendation = item.recommendation or (match["key"] if match else None)
                label = cell[match.end() :].strip() if match else ""
                if match and label and item.summary_option is None:
                    item.summary_option = Option(key=match["key"], label=label)
            if decide_col is not None and decide_col < len(cells) and _clean(cells[decide_col]):
                item.decide_by = item.decide_by or _clean(cells[decide_col])
            if decided_col is not None and decided_col < len(cells):
                choice = _decided_cell(cells[decided_col])
                if choice:
                    item.choices.append(choice)
        return
    if current is not None and not current.options:
        options = _parse_options(header, rows)
        if options:
            current.options = options
            current.has_section_body = True


def _read_paragraph(
    content: str, current: _Draft | None, line: int | None, result: ParsedDoc
) -> _Draft | None:
    if current is None:
        return None
    agent = _AGENT_ANSWERED.match(content)
    if agent:
        basis = " ".join(agent["basis"].split())
        if not basis:
            result.warnings.append(
                ParseWarning(
                    current.id, f"{current.id}'s Agent-answered line gives no basis; ignored.", line
                )
            )
        elif current.agent_answer is not None:
            result.warnings.append(
                ParseWarning(
                    current.id,
                    f"{current.id} has more than one Agent-answered line; the first is used.",
                    line,
                )
            )
        else:
            label = " ".join(agent["label"].split())
            current.agent_answer = (agent["key"], label, basis)
            current.agent_line = line
            current.has_section_body = True
        return current
    if content.startswith("**decided") and _markers(content):
        _take_markers(content, current)
        return current
    decided_by = _DECIDED_BY.match(content)
    if decided_by:
        current.decide_by = decided_by["text"].strip()
        current.has_section_body = True
        return current
    recommended = _RECOMMENDED.search(content)
    if recommended and content.startswith("**Recommended"):
        current.recommendation = recommended["key"]
    return current


def _read_log_line(
    line_text: str, line: int | None, drafts: dict[str, _Draft], result: ParsedDoc
) -> None:
    match = _LOG_LINE.match(line_text.strip())
    if match is None:
        return  # prose in the log, such as "Answers in the order they are given."
    item = drafts.get(match["id"])
    if item is None:
        result.warnings.append(
            ParseWarning(
                match["id"], "the review log answers a decision this doc does not have", line
            )
        )
        return
    on, bad_date = _real_date(match["date"])
    item.choices.append(
        _Choice(
            match["key"],
            match["write_in"].strip() if match["write_in"] else None,
            on,
            match["note"].strip() if match["note"] else None,
            "the review log",
            bad_date,
        )
    )


def _finish(
    item: _Draft,
    source: DocAnchor,
    fallback_date: date,
    decided_by: str,
    gate_mappings: Mapping[str, str] | None,
    result: ParsedDoc,
) -> Decision:
    warnings: list[str] = []
    answer: Answer | None = None
    distinct = {choice.same_as for choice in item.choices}
    bad_dates = [choice for choice in item.choices if choice.bad_date]
    if bad_dates:
        described = "; ".join(f"{c.bad_date} in {c.where}" for c in bad_dates)
        warnings.append(f"{item.id} has a date that does not exist: {described}. It stays open.")
    elif len(distinct) > 1:
        described = "; ".join(
            f"{choice.key or choice.write_in} in {choice.where}" for choice in item.choices
        )
        warnings.append(f"{item.id} has conflicting answers: {described}. It stays open.")
    elif item.choices:
        # A summary row's lone option doesn't list the others, so any key it's answered with
        # stands; only an options table can rule one out.
        keys = {option.key for option in item.options}
        chosen = item.choices[0]
        if chosen.key is not None and keys and chosen.key not in keys:
            warnings.append(
                f"{item.id} is answered {chosen.key!r}, which is not one of its options."
            )
        else:
            answer = Answer(
                option=chosen.key,
                write_in=chosen.write_in,
                decided_on=next((c.on for c in item.choices if c.on), fallback_date),
                decided_by=decided_by,
                note=next((c.note for c in item.choices if c.note), None),
            )
    mapping = map_decide_by(item.decide_by, gate_mappings)
    result.warnings.extend(ParseWarning(item.id, message, item.line) for message in warnings)
    options = item.options or ([item.summary_option] if item.summary_option else [])
    agent_answer = _agent_answer(item, options, answered=bool(item.choices), result=result)
    return Decision(
        id=item.id,
        question=item.question or item.summary_question or item.id,
        options=options,
        recommendation=item.recommendation,
        decide_by_raw=item.decide_by,
        gate=mapping.gate,
        depends_on=list(mapping.depends_on),
        status="decided" if answer else "open",
        answer=answer,
        agent_answer=agent_answer,
        origin="parsed",
        source=source.model_copy(update={"heading": item.heading, "line": item.line}),
        gate_unmapped=mapping.unmapped,
        parse_warnings=warnings,
    )


def _agent_answer(
    item: _Draft, options: list[Option], *, answered: bool, result: ParsedDoc
) -> AgentAnswer | None:
    """The decision's Agent-answered line, if it stands (S36). A human answer anywhere, even a
    conflicting one, wins over it. Its warnings are the doc's, not the decision's: a bad line is
    ignored and does not stop the user answering."""
    if item.agent_answer is None or answered:
        return None
    key, label, basis = item.agent_answer
    option = next((o for o in options if o.key == key), None)
    problem = None
    if option is None:
        problem = f"{item.id} is Agent-answered ({key}), which is not one of its options; ignored."
    elif label and label.casefold() != " ".join(option.label.split()).rstrip(".").casefold():
        problem = (
            f"{item.id} is Agent-answered ({key}) {label!r}, but ({key}) reads "
            f"{option.label!r}; ignored."
        )
    if problem:
        result.warnings.append(ParseWarning(item.id, problem, item.agent_line))
        return None
    return AgentAnswer(option=key, basis=basis)


def resolve_dependencies(decisions: Iterable[Decision]) -> list[Decision]:
    """Give each dependent decision its parent's gate (spec §2.3), across docs and chains.

    An unknown parent or a cycle leaves the gate empty, with a warning on the decision.
    """
    items = {decision.id: decision.model_copy(deep=True) for decision in decisions}

    def gate_of(decision: Decision, path: tuple[str, ...]) -> str | None:
        if decision.gate is not None or not decision.depends_on:
            return decision.gate
        for parent_id in decision.depends_on:
            if parent_id in path:
                decision.parse_warnings.append(
                    f"{decision.id} depends on itself through {parent_id}."
                )
                return None
            parent = items.get(parent_id)
            if parent is None:
                decision.parse_warnings.append(f"{decision.id} depends on unknown {parent_id}.")
                return None
            gate = gate_of(parent, (*path, parent_id))
            if gate is not None:
                return gate
        return None

    for decision in items.values():
        decision.gate = gate_of(decision, (decision.id,))
    return list(items.values())
