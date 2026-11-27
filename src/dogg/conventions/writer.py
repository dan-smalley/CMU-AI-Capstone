"""Record answers, add decisions and write status lines, as commits (spec §7.4, S26, S5).

Every function takes `dry_run`, on by default, and returns the diff. Writes happen in a dogg-managed
worktree, so the user's checkout is never touched. Commits stay local; pushing is an outward action.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from functools import partial
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.token import Token

from dogg.conventions.decisions import _STATEMENT_START, _clean, parse_decisions
from dogg.conventions.lifecycle import LifecycleState, find_status, read_lifecycle
from dogg.gitops import (
    GitError,
    NotTextError,
    check_branch_free,
    commit_all,
    detached_worktree,
    git,
    is_protected,
    is_symlink_at,
    list_branches,
    publish,
    read_file_at,
    remove_worktree,
    resolve_ref,
    rev_parse,
    worktree_lock,
)
from dogg.gitops.repo import _checked_out_at
from dogg.models import Decision, DecisionAnswer, DocAnchor, Option

SUBJECT_LABEL_MAX = 60


class WriterError(Exception):
    """An answer cannot be recorded. The message is for the user."""


@dataclass(frozen=True)
class WriteContext:
    repo: Path
    state: Path
    project: str
    default_branch: str


@dataclass(frozen=True)
class RecordItem:
    decision: Decision
    answer: DecisionAnswer
    decided_on: date
    summary: str | None = None  # the discussion summary, when there is one (S10)


@dataclass(frozen=True)
class WriteResult:
    subject: str
    branch: str
    path: str
    diff: str
    commit: str | None  # None on a dry run


def target_branch(ctx: WriteContext, doc_branch: str, *, today: date) -> str:
    """The doc's own branch, or the planning branch when that is the default or protected (S5)."""
    if not is_protected(doc_branch, ctx.default_branch):
        return doc_branch
    existing = [
        b
        for b in list_branches(ctx.repo, ("docs/planning-*", "planning/*"))
        if not is_protected(b, ctx.default_branch)
    ]
    if existing:
        return existing[-1]
    planning = f"docs/planning-{today:%Y-%m}"
    if is_protected(planning, ctx.default_branch):
        raise WriterError(f"{doc_branch} and {planning} are both protected; nowhere to commit.")
    return planning


def _subject_text(text: str) -> str:
    one_line = " ".join(text.split())
    if len(one_line) <= SUBJECT_LABEL_MAX:
        return one_line
    return one_line[:SUBJECT_LABEL_MAX].rstrip()


def _label(item: RecordItem) -> str:
    if item.answer.write_in is not None:
        return item.answer.write_in
    for option in item.decision.options:
        if option.key == item.answer.option:
            return option.label
    raise WriterError(f"{item.decision.id} has no option {item.answer.option!r}")


def _marker(item: RecordItem) -> str:
    if item.answer.write_in is not None:
        return (
            f"**decided {item.decided_on.isoformat()}, other: {_one_line(item.answer.write_in)}**"
        )
    return f"**decided {item.decided_on.isoformat()}, ({item.answer.option}) {_label(item)}**"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _table_cell(text: str) -> str:
    """Text that stays in one table cell: on one line, with its pipes escaped."""
    return " ".join(text.split()).replace("|", "\\|")


def _row_cells(tokens: list[Token], start: int) -> list[str]:
    cells: list[str] = []
    index = start
    while tokens[index].type != "tr_close":
        if tokens[index].type == "inline":
            cells.append(tokens[index].content)
        index += 1
    return cells


def _find_section(lines: list[str], decision_id: str) -> tuple[int | None, int | None, int | None]:
    """0-based lines: the end of the decision's heading or bold paragraph, its summary row, and
    that row's table header. The ID column is found by its header, as the parser finds it."""
    tokens = MarkdownIt("commonmark").enable("table").parse("\n".join(lines))
    heading_end: int | None = None
    row: int | None = None
    header_line: int | None = None
    table_line: int | None = None
    id_column: int | None = None
    pattern = re.compile(rf"^(?:\*\*)?{decision_id}(?![A-Za-z0-9])")
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and token.map and pattern.match(tokens[index + 1].content):
            heading_end = token.map[1] - 1
        elif token.type == "paragraph_open" and token.map:
            # Adjacent lines share a paragraph, so look for the statement as the parser reads it.
            start, end = token.map
            for at in range(start, end):
                if lines[at].lstrip().startswith("**") and pattern.match(lines[at].lstrip()):
                    last = at
                    while last + 1 < end and not _STATEMENT_START.match(lines[last + 1].lstrip()):
                        last += 1
                    heading_end = last
        elif token.type == "table_open" and token.map:
            table_line = token.map[0]
            id_column = None
        elif token.type == "tr_open" and token.map:
            cells = _row_cells(tokens, index)
            if tokens[index - 1].type == "thead_open":
                headers = [cell.strip().casefold() for cell in cells]
                is_summary = "id" in headers and "decision" in headers
                id_column = headers.index("id") if is_summary else None
            elif (
                id_column is not None
                and id_column < len(cells)
                and _clean(cells[id_column]) == decision_id
            ):
                row = token.map[0]
                header_line = table_line
    return heading_end, row, header_line


_CELL_SPLIT = re.compile(r"(?<!\\)\|")


def _fill_decided_column(lines: list[str], row: int, header_line: int, value: str) -> bool:
    """Fill the row's Decided cell. False when the table has no such column."""
    _, header_cells, _, _ = _split_row(lines[header_line])
    headers = [cell.strip().casefold() for cell in header_cells]
    names = [name for name in ("decided", "answer") if name in headers]  # as the parser reads them
    if not names:
        return False
    column = headers.index(names[0])
    indent, cells, leading, trailing = _split_row(lines[row])
    # A row may stop short of the header's columns; Markdown reads the missing cells as empty.
    if column >= len(cells):
        cells[-1] = cells[-1].rstrip() + " "
    cells.extend([" "] * (column + 1 - len(cells)))
    cells[column] = f" {value} "
    lines[row] = indent + ("|" if leading else "") + "|".join(cells) + ("|" if trailing else "")
    return True


def _split_row(line: str) -> tuple[str, list[str], bool, bool]:
    """A table row's indent and cells, and whether it has each outer pipe, which are optional."""
    body = line.strip()
    indent = line[: len(line) - len(line.lstrip())]
    leading = body.startswith("|")
    trailing = len(body) > 1 and body.endswith("|") and not body.endswith("\\|")
    inner = body[1 if leading else 0 : -1 if trailing else None]
    return indent, _CELL_SPLIT.split(inner), leading, trailing


def _review_log_section(lines: list[str]) -> tuple[int, int] | None:
    """0-based lines of the "Review log" heading and the end of its section, from the AST, so a
    fenced example of one doesn't count."""
    tokens = MarkdownIt("commonmark").enable("table").parse("\n".join(lines))
    start: int | None = None
    level = 0
    for index, token in enumerate(tokens):
        if token.type != "heading_open" or not token.map:
            continue
        if start is None:
            if tokens[index + 1].content.strip().casefold() == "review log":
                start, level = token.map[0], int(token.tag[1:])
        elif int(token.tag[1:]) <= level:
            return start, token.map[0]
    return None if start is None else (start, len(lines))


def _append_review_log(lines: list[str], entry: str) -> None:
    """Append to the doc's "Review log" section, in the form its entries already use."""
    section = _review_log_section(lines)
    if section is None:
        return
    start, end = section
    last = end - 1
    while last > start and not lines[last].strip():
        last -= 1
    bullet = lines[last].lstrip().startswith(("- ", "* "))
    is_entry = re.match(r"^(?:[-*]\s+)?[A-Z]{1,3}[0-9]{1,3}\s*:", lines[last]) is not None
    text = f"- {entry}" if bullet else entry
    if is_entry:
        lines.insert(last + 1, text)
    else:
        lines[last + 1 : last + 1] = ["", text]


def apply_answer(text: str, item: RecordItem) -> str:
    """Return the doc with this answer written in (spec §7.4)."""
    # The decision in hand may be stale, and filling a Decided cell would erase the earlier answer.
    anchor = DocAnchor(path=item.decision.source.path, branch=item.decision.source.branch)
    parsed = parse_decisions(text, anchor, fallback_date=item.decided_on)
    target = next((d for d in parsed.decisions if d.id == item.decision.id), None)
    if target is None:
        # Its options or its heading are gone, so there is nothing to check the answer against.
        raise WriterError(
            f"{item.decision.id} is no longer a decision in the doc being written to; read the "
            "doc again."
        )
    if target.answer is not None:
        raise WriterError(f"{item.decision.id} is already answered in the doc being written to.")
    if target is not None and target.parse_warnings:
        # A conflict leaves the decision open, but writing would erase the evidence of it (§7.4).
        raise WriterError(
            f"{target.parse_warnings[0]} Fix the doc by hand before recording an answer."
        )
    if target is not None and _one_line(target.question) != _one_line(item.decision.question):
        raise WriterError(
            f"{item.decision.id}'s question has changed in the doc being written to; read the "
            "decision again and answer it afresh."
        )
    if target is not None and item.answer.option is not None:
        # The label and its ramifications are what the user agreed to; either changing means the
        # answer was given to different terms.
        now = next((o for o in target.options if o.key == item.answer.option), None)
        was = next((o for o in item.decision.options if o.key == item.answer.option), None)
        if (
            now is None
            or _one_line(now.label) != _one_line(_label(item))
            or (was is not None and _one_line(now.ramifications or "")
                != _one_line(was.ramifications or ""))
        ):  # fmt: skip
            raise WriterError(
                f"{item.decision.id} option ({item.answer.option}) has changed in the doc being "
                "written to; read the decision again and answer it afresh."
            )

    trailing_newline = text.endswith("\n")
    lines = text.split("\n")
    if trailing_newline:
        lines.pop()
    heading_end, row, header_line = _find_section(lines, item.decision.id)

    wrote = False
    if row is not None and header_line is not None:
        cell = (
            _marker(item)
            .removeprefix(f"**decided {item.decided_on.isoformat()}, ")
            .removesuffix("**")
        )
        wrote = _fill_decided_column(lines, row, header_line, _table_cell(cell))
    if heading_end is not None:
        lines[heading_end + 1 : heading_end + 1] = ["", _marker(item)]
        wrote = True
    if not wrote:
        raise WriterError(
            f"{item.decision.id} has no heading and no Decided column to record the answer in."
        )

    choice = item.answer.option or f"other: {_one_line(item.answer.write_in or '')}"
    detail = _one_line(item.answer.note) if item.answer.note else _one_line(_label(item))
    _append_review_log(
        lines, f"{item.decision.id}: {choice} — {detail}, {item.decided_on.isoformat()}"
    )
    return "\n".join(lines) + ("\n" if trailing_newline else "")


def _diff(path: str, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


def _check_recorded(text: str, item: RecordItem, path: str, branch: str) -> None:
    """Read the edited doc back: it must now say what was answered, or nothing is committed."""
    parsed = parse_decisions(
        text, DocAnchor(path=path, branch=branch), fallback_date=item.decided_on
    )
    found = next((d for d in parsed.decisions if d.id == item.decision.id), None)
    if found is None or found.answer is None:
        reason = "; ".join(found.parse_warnings) if found else "the decision is gone"
        raise WriterError(f"Recording {item.decision.id} would not read back as decided: {reason}")
    if (found.answer.option, found.answer.write_in) != (item.answer.option, _write_in(item)):
        raise WriterError(f"Recording {item.decision.id} would read back as a different answer.")


def _write_in(item: RecordItem) -> str | None:
    return _one_line(item.answer.write_in) if item.answer.write_in is not None else None


def record_answers(
    ctx: WriteContext, items: Iterable[RecordItem], *, dry_run: bool = True, today: date
) -> list[WriteResult]:
    """Record each answer as its own commit, `Record S4: <label>`."""
    pending = list(items)
    for item in pending:
        if item.decision.status == "decided":
            raise WriterError(f"{item.decision.id} is already decided.")
        if item.answer.decision_id != item.decision.id:
            raise WriterError(
                f"An answer for {item.answer.decision_id} came with {item.decision.id}."
            )
        _label(item)
    if not dry_run:
        # A later answer that can't be recorded must not leave the earlier ones committed.
        record_answers(ctx, pending, dry_run=True, today=today)
        for item in pending:
            branch = target_branch(ctx, item.decision.source.branch, today=today)
            check_branch_free(ctx.repo, ctx.state, ctx.project, f"ledger-{branch}", branch)

    results: list[WriteResult] = []
    drafts: dict[tuple[str, str], str] = {}  # (branch, path) -> text so far on a dry run
    origins: dict[str, str] = {}  # target branch -> the doc branch it is first read from
    if dry_run:
        _record_each(ctx, pending, results, drafts, origins, dry_run=True, today=today)
        return results
    # The dry run above catches a bad answer, but not a commit that fails, such as one a hook
    # rejects. Each target branch is put back where it was, so a batch lands whole or not at all.
    targets = {target_branch(ctx, i.decision.source.branch, today=today) for i in pending}
    starts = {branch: _local_head(ctx.repo, branch) for branch in targets}
    try:
        _record_each(
            ctx, pending, results, drafts, origins, dry_run=False, today=today, tips=dict(starts)
        )
    except (GitError, WriterError, OSError) as exc:
        undone, kept = _undo(ctx.repo, starts, results)
        count = sum(n for n, _ in undone)
        detail = (
            f" The {count} earlier commit(s) in this batch were undone: "
            + "; ".join(text for _, text in undone)
            + "."
            if undone
            else ""
        )
        if kept:
            outcome = " Not rolled back: " + "; ".join(kept) + "."
        else:
            outcome = " Nothing from this batch was recorded."
        raise WriterError(f"{exc}{detail}{outcome}") from exc
    return results


def _local_head(repo: Path, branch: str) -> str | None:
    result = git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    return result.stdout.strip() or None


def _undo(
    repo: Path, starts: dict[str, str | None], made: list[WriteResult]
) -> tuple[list[tuple[int, str]], list[str]]:
    """Move each branch this batch committed to back to where it started.

    Every commit in a batch is checked to sit directly on the one before it, so `start..ours` holds
    only this batch's commits. A branch is left alone, and reported, when it has moved on since or
    is checked out somewhere: rewinding it would lose someone's commit or desync their checkout.
    Returns each branch undone, as its commit count and a description, and each one left in place.
    """
    last: dict[str, str] = {}
    ours_on: dict[str, list[WriteResult]] = {}
    for result in made:
        if result.commit is not None:
            last[result.branch] = result.commit
            ours_on.setdefault(result.branch, []).append(result)
    undone: list[tuple[int, str]] = []
    kept: list[str] = []
    for branch, ours in last.items():
        start = starts.get(branch)
        subjects = ", ".join(r.subject for r in ours_on[branch])
        if _local_head(repo, branch) != ours:
            # Reset, deleted or committed to since: whether these commits are still on it is for
            # the user to check, and rewinding it would lose whatever happened there.
            kept.append(f"{subjects} on {branch}: the branch no longer ends at this batch's commit")
            continue
        try:
            holder = _checked_out_at(repo, branch)
        except GitError as exc:
            kept.append(f"{subjects} on {branch}: could not tell where it is checked out ({exc})")
            continue
        if holder is not None:
            kept.append(f"{subjects} on {branch}, which is checked out at {holder}")
            continue
        try:
            if start is None:
                git(repo, "update-ref", "-d", f"refs/heads/{branch}", ours)
            else:
                git(repo, "update-ref", f"refs/heads/{branch}", start, ours)
        except GitError as exc:
            kept.append(f"{subjects} on {branch}: moving it back failed ({exc})")
            continue
        undone.append((len(ours_on[branch]), f"{subjects} on {branch}"))
    return undone, kept


def _record_each(
    ctx: WriteContext,
    pending: list[RecordItem],
    results: list[WriteResult],
    drafts: dict[tuple[str, str], str],
    origins: dict[str, str],
    *,
    dry_run: bool,
    today: date,
    tips: dict[str, str | None] | None = None,
) -> None:
    """Write each answer. On a real run `tips` holds where each branch must be for the next write:
    its start, then this batch's last commit on it."""
    for item in pending:
        path = item.decision.source.path
        branch = target_branch(ctx, item.decision.source.branch, today=today)
        subject = f"Record {item.decision.id}: {_subject_text(_label(item))}"
        body = "\n\n".join(x for x in (item.answer.note, item.summary) if x)
        results.append(
            _write(
                ctx,
                branch,
                item.decision.source.branch,
                path,
                subject,
                body,
                dry_run,
                drafts,
                edit=partial(apply_answer, item=item),
                check=partial(_check_recorded, item=item, path=path, branch=branch),
                origins=origins,
                expected=_ANY if tips is None else tips.get(branch),
            )
        )
        if tips is not None and results[-1].commit is not None:
            tips[branch] = results[-1].commit


def _read_target(ctx: WriteContext, branch: str, doc_branch: str, path: str) -> str | None:
    """The doc as the write will find it: on `branch`, or on its own branch until that exists."""
    return _read_target_at(ctx, branch, doc_branch, path)[0]


def _read_target_at(
    ctx: WriteContext, branch: str, doc_branch: str, path: str
) -> tuple[str | None, str, str, bool]:
    """The doc's text, the branch it was read from, the commit it was read at, and whether that
    commit was the local `branch` itself (rather than origin's copy or the doc's own branch)."""
    read_from = branch if branch in set(list_branches(ctx.repo)) else doc_branch
    full = resolve_ref(ctx.repo, read_from)
    local = read_from == branch and full == f"refs/heads/{branch}"
    ref = rev_parse(ctx.repo, full)
    if is_symlink_at(ctx.repo, ref, path):
        # git shows a link's target path as its text, and writing would follow the link.
        raise WriterError(
            f"{path} on {read_from} is a symlink; dogg.foo will not write through it."
        )
    try:
        return read_file_at(ctx.repo, ref, path, strict=True), read_from, ref, local
    except NotTextError as exc:
        raise WriterError(f"{exc}; dogg.foo will not rewrite it.") from exc


def _edit_keeping_line_endings(text: str, edit: Callable[[str], str]) -> str:
    """Edit a CRLF doc as LF and restore it, so only the changed lines differ (spec §7)."""
    if "\r\n" not in text or text.count("\r\n") != text.count("\n"):
        return edit(text)
    return edit(text.replace("\r\n", "\n")).replace("\n", "\r\n")


class _Any:
    """No expectation about the branch: a write that is not part of a batch."""


_ANY = _Any()


def _write(
    ctx: WriteContext,
    branch: str,
    doc_branch: str,
    path: str,
    subject: str,
    body: str,
    dry_run: bool,
    drafts: dict[tuple[str, str], str],
    *,
    edit: Callable[[str], str],
    check: Callable[[str], None] | None = None,
    allow_empty: bool | Callable[[str, str], bool] = False,
    origins: dict[str, str] | None = None,
    expected: str | _Any | None = _ANY,
) -> WriteResult:
    """Edit one doc and commit it, or on a dry run return the diff.

    `allow_empty` may be decided from the text and commit actually read. In a batch, `expected` is
    where the local branch must be: its start, then the batch's last commit on it, or None when it
    must still not exist. Outside a batch it is left as `_ANY`.
    """
    # A target branch that doesn't exist yet is created from the first doc's branch, so a dry run of
    # a batch has to read every later doc from there too, as the real run will.
    source = doc_branch if origins is None else origins.setdefault(branch, doc_branch)
    before = drafts.get((branch, path))
    read_at: str | None = None
    read_local = False
    if before is None:
        before, read_from, read_at, read_local = _read_target_at(ctx, branch, source, path)
        if before is None:
            raise WriterError(f"{path} is not on {read_from}.")
    # In a batch: the branch must be where the batch left it, or still absent if it was.
    in_batch = not isinstance(expected, _Any) and read_at is not None
    if in_batch and (
        (expected is None and read_local)
        or (expected is not None and (not read_local or read_at != expected))
    ):
        raise WriterError(_moved(branch, path))
    after = _edit_keeping_line_endings(before, edit)
    if check is not None:
        check(after)
    diff = _diff(path, before, after)
    if dry_run:
        drafts[(branch, path)] = after
        return WriteResult(subject, branch, path, diff, None)
    empty_ok = allow_empty(before, read_at or "") if callable(allow_empty) else allow_empty
    if after == before and not empty_ok:
        raise WriterError(f"{path} on {branch} already reads this way; there is nothing to commit.")

    name = f"ledger-{branch}"
    with worktree_lock(ctx.state, ctx.project, name):
        # The branch must not be checked out anywhere: moving it would desync that checkout.
        check_branch_free(ctx.repo, ctx.state, ctx.project, name, branch)
        # The branch is only moved if it is still as it was read: at `read_at` if the doc was read
        # from the local branch, else still absent. Fixed at read time, so a branch deleted or
        # created meanwhile fails the swap instead of being recreated or overwritten.
        publish_over = read_at if read_local else None
        base = read_at or rev_parse(ctx.repo, resolve_ref(ctx.repo, doc_branch))
        # Commit on a detached HEAD, so nothing is published until the commit has been checked.
        worktree = detached_worktree(ctx.repo, ctx.state, ctx.project, name, base)
        try:
            target = worktree / path
            if target.is_symlink() or not target.resolve().is_relative_to(worktree.resolve()):
                raise WriterError(
                    f"{path} leads outside the worktree; dogg.foo will not write through it."
                )
            target.write_text(after, encoding="utf-8", newline="")
            message = f"{subject}\n\n{body}" if body else subject
            sha = commit_all(worktree, [path], message, allow_empty=empty_ok)
            problem = _check_commit(worktree, sha, base, branch, path, subject, after)
        finally:
            remove_worktree(ctx.repo, worktree)
        if problem is not None:
            raise WriterError(problem)
        # Again, as a hook may have run long enough for someone to check the branch out.
        check_branch_free(ctx.repo, ctx.state, ctx.project, name, branch)
        try:
            publish(ctx.repo, branch, sha, publish_over)
        except GitError as exc:
            if _local_head(ctx.repo, branch) != publish_over:
                raise WriterError(_moved(branch, path)) from exc
            # Still where it was read, so something else stopped the update, such as a held lock.
            raise WriterError(f"Could not update {branch}; nothing was committed. {exc}") from exc
    return WriteResult(subject, branch, path, diff, sha)


def _moved(branch: str, path: str) -> str:
    return (
        f"{branch} moved while {path} was being written; nothing was committed. "
        "Read the doc again and retry."
    )


def _check_commit(
    worktree: Path, sha: str, read_at: str, branch: str, path: str, subject: str, after: str
) -> str | None:
    """What is wrong with the commit git made, if anything: the checks the preview relied on."""
    if rev_parse(worktree, f"{sha}^") != read_at:
        return (
            f"git did not commit {path} on top of the commit it was read from; "
            "nothing was committed."
        )
    changed = git(worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", read_at, sha)
    extra = sorted(set(changed.stdout.split("\0")[:-1]) - {path})
    if extra:
        # A hook staged more than the previewed edit.
        return (
            f"the commit also changed {', '.join(extra)}, which was not previewed; "
            "nothing was committed."
        )
    modes = [
        git(worktree, "ls-tree", ref, "--", path).stdout.split(" ", 1)[0] for ref in (read_at, sha)
    ]
    if modes[0] and modes[0] != modes[1]:
        # A hook changed the file's mode, e.g. made it executable.
        return (
            f"the commit changed the mode of {path}, which was not previewed; "
            "nothing was committed."
        )
    made = git(worktree, "log", "-1", "--format=%s", sha).stdout.rstrip("\n")
    if made != subject:
        # A hook rewrote the subject. An `Approve <path>` commit is found by its exact subject.
        return f"A git hook changed the commit subject to {made!r}; nothing was committed."
    try:
        stored = read_file_at(worktree, sha, path, strict=True)
    except NotTextError:
        stored = None
    if stored != after:
        # Git converted the text on the way in, e.g. line endings under a `text` attribute.
        return (
            f"git stored {path} differently from the previewed text (check its .gitattributes); "
            "nothing was committed."
        )
    return None


def _render_decision(decision: Decision, level: int) -> list[str]:
    lines = [f"{'#' * level} {decision.id} — {' '.join(decision.question.split())}", ""]
    if decision.decide_by_raw:
        lines += [f"**Decided by:** {decision.decide_by_raw}", ""]
    lines += ["| Option | Ramifications |", "|---|---|"]
    for option in decision.options:
        ramifications = _table_cell(option.ramifications or "")
        lines.append(f"| ({option.key}) {_table_cell(option.label)} | {ramifications} |")
    if decision.recommendation:
        reason = " ".join((decision.reason or "").split())
        lines += ["", f"**Recommended: ({decision.recommendation}).** {reason}".rstrip()]
    return lines


DECISION_HEADING = re.compile(r"^[A-Z]{1,3}[0-9]{1,3}(?![A-Za-z0-9])")


def insert_decision(text: str, decision: Decision) -> str:
    """Add a decision's section, and a row in the doc's summary table if it has one."""
    lines = text.rstrip("\n").split("\n")
    level = 3
    summary_end: int | None = None
    headers: list[str] = []
    # From the AST, so a fenced example of a heading or a table doesn't count.
    tokens = MarkdownIt("commonmark").enable("table").parse("\n".join(lines))
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and DECISION_HEADING.match(tokens[index + 1].content):
            level = int(token.tag[1:])
        elif token.type == "table_open" and token.map:
            cells = [cell.strip().casefold() for cell in _row_cells(tokens, index + 2)]
            if "id" in cells and "decision" in cells:
                summary_end = token.map[1]
                headers = cells
    if summary_end is not None:
        values = {
            "id": decision.id,
            "decision": _table_cell(decision.question),
            "recommended": f"({decision.recommendation})" if decision.recommendation else "",
            "decide by": _table_cell(decision.decide_by_raw or ""),
        }
        row = [values.get(name, "") for name in headers]
        lines.insert(summary_end, "| " + " | ".join(row) + " |")
    # After the row, so the log's position accounts for it wherever the table sits.
    log_section = _review_log_section(lines)
    section = _render_decision(decision, level)
    if log_section is not None:
        lines[log_section[0] : log_section[0]] = [*section, ""]
    else:
        lines.extend(["", *section])
    return "\n".join(lines) + "\n"


def _check_added(text: str, decision: Decision, path: str, branch: str, today: date) -> None:
    """Read the edited doc back: its options must still mean what was accepted."""
    anchor = DocAnchor(path=path, branch=branch)
    parsed = parse_decisions(text, anchor, fallback_date=today)
    found = next((d for d in parsed.decisions if d.id == decision.id), None)

    def shape(options: list[Option]) -> list[tuple[str, str, str]]:
        return [
            (o.key, " ".join(o.label.split()), " ".join((o.ramifications or "").split()))
            for o in options
        ]

    if found is None or shape(found.options) != shape(decision.options):
        raise WriterError(f"Adding {decision.id} would not read back as the same options.")


def add_decision(
    ctx: WriteContext,
    decision: Decision,
    doc: str,
    doc_branch: str,
    *,
    dry_run: bool = True,
    today: date,
) -> WriteResult:
    """Accept a proposed decision into a doc: one commit, `Add S15: <question>` (spec §3.2)."""
    branch = target_branch(ctx, doc_branch, today=today)

    def edit(text: str) -> str:
        # Checked on the very text that is edited, so an S15 added meanwhile is not added twice.
        parsed = parse_decisions(text, DocAnchor(path=doc, branch=branch), fallback_date=today)
        if any(d.id == decision.id for d in parsed.decisions):
            raise WriterError(f"{doc} already has a decision {decision.id}.")
        return insert_decision(text, decision)

    subject = f"Add {decision.id}: {_subject_text(decision.question)}"
    return _write(
        ctx, branch, doc_branch, doc, subject, "", dry_run, {},
        edit=edit,
        check=partial(_check_added, decision=decision, path=doc, branch=branch, today=today),
    )  # fmt: skip


def apply_status(
    text: str, state: LifecycleState, on: date, superseded_by: str | None = None
) -> str:
    """Write or replace the status line under the doc's title (S26). `draft` removes it."""
    match = find_status(text)
    line = ""
    if state != "draft":
        line = f"**Status:** {state} {on.isoformat()}"
        if superseded_by:
            line += f" by {superseded_by}"
        line += "\n"
    if match is not None:
        if line:
            return text[: match.start()] + line + text[match.end() :]
        return text[: match.start()] + text[match.end() :].removeprefix("\n")
    if not line:
        return text
    lines = text.split("\n")
    if lines and lines[0].startswith("# "):
        return "\n".join([lines[0], "", line.rstrip("\n"), *lines[1:]])
    return line + "\n" + text


def set_doc_lifecycle(
    ctx: WriteContext,
    doc: str,
    doc_branch: str,
    lifecycle: LifecycleState,
    *,
    superseded_by: str | None = None,
    dry_run: bool = True,
    today: date,
) -> WriteResult:
    """Record a doc's lifecycle. Approval commits as `Approve <path>` on the doc's branch (S26)."""
    branch = target_branch(ctx, doc_branch, today=today)
    subject = f"Approve {doc}" if lifecycle == "agreed" else f"Mark {doc} {lifecycle}"

    # Approving an edited doc again on the approval date leaves the status line as it is, but still
    # needs its own commit: that commit is what later edits are compared against (S26). Decided on
    # the same text and commit the write reads, so an edit in between is not missed.
    def reapproval(text: str, ref: str) -> bool:
        return lifecycle == "agreed" and read_lifecycle(ctx.repo, ref, doc, text).state != "agreed"

    return _write(
        ctx, branch, doc_branch, doc, subject, "", dry_run, {},
        edit=lambda text: apply_status(text, lifecycle, today, superseded_by),
        allow_empty=reapproval,
    )  # fmt: skip
