"""Chunking markdown by heading (spec §12).

Each section (a heading and its text) is one chunk, split into windows of at most 1,200
characters with 150 of overlap when it is longer. Decision tables are dropped: decisions are read
through `list_decisions`, and their option rows would crowd out the prose around them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_CHARS = 1200
OVERLAP = 150
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_DECISION_HEADERS = {"option", "ramifications", "recommended", "decision", "decide by", "decided"}
_OPTION_ROW = re.compile(r"^\|\s*(?:\([a-z]\)|option [a-z]\b|[a-z]\s*\|)", re.IGNORECASE)


@dataclass(frozen=True)
class Chunk:
    path: str
    heading: str | None
    line: int  # 1-based line of the section's first line
    text: str


def _is_decision_table(rows: list[str]) -> bool:
    header = {cell.strip().lower() for cell in rows[0].strip().strip("|").split("|")}
    return bool(header & _DECISION_HEADERS) or any(_OPTION_ROW.match(r) for r in rows[2:])


def _drop_decision_tables(lines: list[str]) -> list[str]:
    kept: list[str] = []
    table: list[str] = []
    for line in [*lines, ""]:
        if line.lstrip().startswith("|"):
            table.append(line)
            continue
        if table and not _is_decision_table(table):
            kept += table
        table = []
        kept.append(line)
    return kept[:-1]


def _windows(text: str) -> list[str]:
    if len(text) <= MAX_CHARS:
        return [text]
    windows, start = [], 0
    while True:
        windows.append(text[start : start + MAX_CHARS])
        if start + MAX_CHARS >= len(text):
            return windows
        start += MAX_CHARS - OVERLAP


def chunk(text: str, path: str) -> list[Chunk]:
    sections: list[tuple[str | None, int, list[str]]] = [(None, 1, [])]
    for number, line in enumerate(text.splitlines(), 1):
        match = _HEADING.match(line)
        if match:
            sections.append((match.group(2), number, [line]))
        else:
            sections[-1][2].append(line)
    chunks = []
    for heading, first_line, lines in sections:
        body = "\n".join(_drop_decision_tables(lines)).strip()
        body = re.sub(r"\n{3,}", "\n\n", body)
        if not body:
            continue
        chunks += [Chunk(path, heading, first_line, window) for window in _windows(body)]
    return chunks
