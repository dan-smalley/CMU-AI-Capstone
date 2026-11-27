"""A doc's lifecycle, recorded as a status line under its title (S26)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from dogg.gitops import git, read_file_at

LifecycleState = Literal["draft", "agreed", "superseded", "retired"]

STATUS_LINE = re.compile(
    r"^\*\*Status:\*\* (?P<state>agreed|superseded|retired)\b"
    # `by` runs to the end of the line, so a path with spaces is captured whole, and the match
    # always takes the whole line, so rewriting it never leaves part of the old one behind.
    r"(?: (?P<date>\d{4}-\d{2}-\d{2}))?(?: by (?P<by>[^\r\n]*[^\s]))?[^\r\n]*(?:\r?\n|\Z)",
    re.MULTILINE,
)


# Blank lines and the title, which are all that may come before the status line.
_BEFORE_STATUS = re.compile(r"\A(?:[ \t]*\r?\n)*(?:#[ \t][^\n]*\n)?(?:[ \t]*\r?\n)*")


def find_status(text: str) -> re.Match[str] | None:
    """The status line directly under the title (S26). One further down is only an example."""
    start = _BEFORE_STATUS.match(text)
    return STATUS_LINE.match(text, start.end() if start else 0)


@dataclass(frozen=True)
class Lifecycle:
    state: LifecycleState = "draft"
    superseded_by: str | None = None


def without_status_line(text: str) -> str:
    """The doc as it was approved: the status line and the blank line after it don't count."""
    match = find_status(text)
    if match is None:
        return text
    tail = text[match.end() :]
    if tail.startswith("\r\n"):
        tail = tail[2:]
    elif tail.startswith("\n"):
        tail = tail[1:]
    return text[: match.start()] + tail


def content_hash(text: str) -> str:
    return hashlib.sha256(without_status_line(text).encode("utf-8")).hexdigest()


def read_lifecycle(repo: Path, ref: str, path: str, text: str) -> Lifecycle:
    """Read the status line. A doc changed since its `Approve` commit is a draft again (S26).

    An `agreed` line with no `Approve <path>` commit behind it, as after a squash merge, a rename or
    a hand-typed line, also reads as a draft: there is nothing to compare the doc against.
    """
    match = find_status(text)
    if match is None:
        return Lifecycle()
    state = match["state"]
    if state == "superseded":
        return Lifecycle("superseded", match["by"])
    if state == "retired":
        return Lifecycle("retired")
    # Not limited to the path: approving again on the same day changes no file, so that `Approve`
    # commit is empty. The subject is compared whole because --grep also matches longer paths.
    subject = f"Approve {path}"
    log = git(repo, "log", "--format=%H %s", "--fixed-strings", f"--grep={subject}", ref).stdout
    for line in log.splitlines():
        sha, _, found = line.partition(" ")
        if found == subject:
            at_approval = read_file_at(repo, sha, path)
            if at_approval is None:
                return Lifecycle("draft")
            if content_hash(at_approval) == content_hash(text):
                return Lifecycle("agreed")
            # Answers the gate asked for, recorded in this doc, don't undo its approval.
            return Lifecycle("agreed" if _only_answers(repo, sha, ref, path) else "draft")
    return Lifecycle("draft")


_RECORD = re.compile(r"Record (?P<id>[A-Z]{1,3}[0-9]{1,3}): ")
# The writer always dates its mark; an undated one gets this date, which then won't match.
_NO_DATE = date(1970, 1, 1)


def _answer_only(before: str, after: str, path: str, decision_id: str) -> bool:
    """Whether `after` is exactly `before` with that decision's answer recorded by the writer.

    The answer is read back from `after` and written into `before` with the writer's own
    `apply_answer`, so its mark, summary-table cell and review-log line follow the same rules
    (table layouts, escaped pipes, where the mark goes). Any other change makes them differ.
    """
    # Local imports: the writer and the parser both import this module.
    from dogg.conventions.decisions import parse_decisions
    from dogg.conventions.writer import RecordItem, WriterError, apply_answer
    from dogg.models import DecisionAnswer, DocAnchor

    anchor = DocAnchor(path=path, branch="")
    recorded = next(
        (
            d
            for d in parse_decisions(after, anchor, fallback_date=_NO_DATE).decisions
            if d.id == decision_id
        ),
        None,
    )
    open_before = next(
        (
            d
            for d in parse_decisions(before, anchor, fallback_date=_NO_DATE).decisions
            if d.id == decision_id
        ),
        None,
    )
    if recorded is None or recorded.answer is None or open_before is None:
        return False
    answer = recorded.answer
    item = RecordItem(
        decision=open_before,
        answer=DecisionAnswer(
            decision_id=decision_id,
            option=answer.option,
            write_in=answer.write_in,
            note=answer.note,
        ),
        decided_on=answer.decided_on,
    )
    try:
        rewritten = apply_answer(before.replace("\r\n", "\n"), item)
    except (WriterError, ValueError):
        return False
    return rewritten == after.replace("\r\n", "\n")


def _only_answers(repo: Path, approved: str, ref: str, path: str) -> bool:
    """Whether every commit to `path` since its approval only recorded one decision's answer:
    a `Record <ID>: ...` commit whose change is exactly what the writer makes for that answer
    (see `_answer_only`). Anything else, a forged subject included, is an edit, and the doc
    needs approving again (S26)."""
    log = git(repo, "log", "--format=%H %s", f"{approved}..{ref}", "--", path).stdout
    if not log.strip():
        return False
    for line in log.splitlines():
        sha, _, subject = line.partition(" ")
        match = _RECORD.match(subject)
        if match is None:
            return False
        before = read_file_at(repo, f"{sha}^", path)
        after = read_file_at(repo, sha, path)
        if before is None or after is None or not _answer_only(before, after, path, match["id"]):
            return False
    return True
