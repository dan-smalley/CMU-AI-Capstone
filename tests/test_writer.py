"""The decision writer: answers, added decisions and status lines as commits (spec §7.4, S26)."""

from __future__ import annotations

import json
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from dogg.conventions.decisions import parse_decisions, resolve_dependencies
from dogg.conventions.discovery import discover
from dogg.conventions.lifecycle import find_status, read_lifecycle
from dogg.conventions.writer import (
    RecordItem,
    WriteContext,
    WriterError,
    _check_recorded,
    add_decision,
    apply_answer,
    apply_status,
    insert_decision,
    record_answers,
    set_doc_lifecycle,
    target_branch,
)
from dogg.gitops import (
    BranchCheckedOutError,
    NotTextError,
    commit_all,
    detached_worktree,
    ensure_worktree,
    git,
    list_branches,
    read_file_at,
    remove_worktree,
    resolve_ref,
)
from dogg.models import Decision, DecisionAnswer, DocAnchor, Option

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
    git(path, "config", "user.name", "Test User")
    git(path, "config", "user.email", "test@example.com")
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


# --- Task 1: the fixture ---


def _hand_edit(repo: Path, tmp_path: Path, path: str) -> str:
    """Commit a prose edit to `path` on the planning branch, as a person would; returns the
    doc's new text."""
    tree = tmp_path / "hand-edit"
    git(repo, "worktree", "add", "--quiet", str(tree), PLANNING)
    with (tree / path).open("a", encoding="utf-8") as handle:
        handle.write("\nA later edit.\n")
    git(tree, "commit", "--quiet", "-am", "Edit by hand")
    git(repo, "worktree", "remove", "--force", str(tree))
    return read_file_at(repo, PLANNING, path) or ""


def _ctx(repo: Path, tmp_path: Path) -> WriteContext:
    return WriteContext(
        repo=repo, state=tmp_path / "state", project="sample", default_branch="main"
    )


def _item(
    decisions: dict[str, Decision], decision_id: str, key: str, note: str | None = None
) -> RecordItem:
    return RecordItem(
        decisions[decision_id],
        DecisionAnswer(decision_id=decision_id, option=key, note=note),
        TODAY,
    )


def test_three_answers_make_three_commits_on_the_right_branch(sample: Path, tmp_path: Path) -> None:
    decisions = _parse_sample(sample)
    results = record_answers(
        _ctx(sample, tmp_path),
        [
            _item(decisions, "S1", "a", "one club at a time"),
            _item(decisions, "S6", "b"),
            _item(decisions, "P1", "a"),
        ],
        dry_run=False,
        today=TODAY,
    )
    assert [r.commit is not None for r in results] == [True] * 3
    assert {r.branch for r in results} == {PLANNING}
    log = git(sample, "log", "-3", "--format=%s", PLANNING).stdout.splitlines()
    assert log == ["Record P1: Invite only", "Record S6: Daily", "Record S1: SQLite"]

    spec = read_file_at(sample, PLANNING, "spec/README.md") or ""
    assert "### S1 — Database\n\n**decided 2026-11-02, (a) SQLite**\n" in spec
    assert "| S1 | Database | (a) SQLite | Before planning | (a) SQLite |" in spec
    assert "S1: a — one club at a time, 2026-11-02" in spec
    assert "S6: b — Daily, 2026-11-02" in spec

    body = git(sample, "log", "-1", "--format=%b", results[0].commit or "").stdout
    assert "one club at a time" in body

    plan = read_file_at(sample, PLANNING, "trailpost-implementation-plan.md") or ""
    assert "**P1.** How do clubs sign up?\n\n**decided 2026-11-02, (a) Invite only**" in plan

    # What was written reads back as answered, and the user's checkout did not move.
    after = _parse_sample(sample)
    assert after["S1"].status == "decided"
    assert after["S6"].answer is not None
    assert after["S6"].answer.option == "b"
    assert after["P1"].status == "decided"
    assert git(sample, "status", "--porcelain").stdout == ""
    assert git(sample, "branch", "--show-current").stdout.strip() == "main"


def test_dry_run_changes_nothing(sample: Path, tmp_path: Path) -> None:
    decisions = _parse_sample(sample)
    before = git(sample, "rev-parse", f"origin/{PLANNING}").stdout
    results = record_answers(
        _ctx(sample, tmp_path),
        [_item(decisions, "S1", "a"), _item(decisions, "S6", "a")],
        dry_run=True,
        today=TODAY,
    )
    assert all(r.commit is None for r in results)
    assert "+**decided 2026-11-02, (a) SQLite**" in results[0].diff
    assert "+**decided 2026-11-02, (a) Weekly**" in results[1].diff
    assert PLANNING not in {
        line.strip()
        for line in git(sample, "branch", "--format=%(refname:short)").stdout.splitlines()
    }
    assert git(sample, "rev-parse", f"origin/{PLANNING}").stdout == before
    assert not (tmp_path / "state").exists()


def test_doc_on_the_default_branch_falls_back_to_the_planning_branch(
    sample: Path, tmp_path: Path
) -> None:
    decisions = _parse_sample(sample)
    assert decisions["N1"].source.branch == "main"
    results = record_answers(
        _ctx(sample, tmp_path), [_item(decisions, "N1", "a")], dry_run=False, today=TODAY
    )
    assert results[0].branch == PLANNING
    assert "**decided 2026-11-02, (a) Trailpost**" in (
        read_file_at(sample, PLANNING, "docs/naming.md") or ""
    )
    assert "decided" not in (read_file_at(sample, "origin/main", "docs/naming.md") or "")


def test_long_label_and_write_in_subjects(sample: Path, tmp_path: Path) -> None:
    decisions = _parse_sample(sample)
    write_in = "x" * 80
    item = RecordItem(
        decisions["S1"],
        DecisionAnswer(decision_id="S1", write_in=write_in, note="why"),
        TODAY,
    )
    result = record_answers(_ctx(sample, tmp_path), [item], dry_run=False, today=TODAY)[0]
    assert result.subject == f"Record S1: {'x' * 60}"
    after = _parse_sample(sample)["S1"]
    assert after.answer is not None
    assert after.answer.write_in == write_in


def test_an_answer_lands_under_its_own_id_not_a_longer_one() -> None:
    text = (
        "**S10.** Later question\n\n| Option | R |\n|---|---|\n| (a) A | x |\n\n"
        "**S1.** Earlier question\n\n| Option | R |\n|---|---|\n| (a) B | y |\n"
    )
    anchor = DocAnchor(path="x.md", branch="m")
    decisions = {d.id: d for d in parse_decisions(text, anchor, fallback_date=TODAY).decisions}
    item = RecordItem(decisions["S1"], DecisionAnswer(decision_id="S1", option="a"), TODAY)
    after = {
        d.id: d
        for d in parse_decisions(apply_answer(text, item), anchor, fallback_date=TODAY).decisions
    }
    assert after["S1"].status == "decided"
    assert after["S10"].status == "open"


def test_writer_refuses_bad_answers(sample: Path, tmp_path: Path) -> None:
    decisions = _parse_sample(sample)
    ctx = _ctx(sample, tmp_path)
    with pytest.raises(WriterError, match="already decided"):
        record_answers(ctx, [_item(decisions, "S2", "a")], today=TODAY)
    with pytest.raises(WriterError, match="no option"):
        record_answers(ctx, [_item(decisions, "S1", "z")], today=TODAY)


@pytest.mark.parametrize("key", ["a", "b"])
def test_a_conflicting_doc_is_not_recorded_over(sample: Path, tmp_path: Path, key: str) -> None:
    # S5's summary row says (a) and its marker says (b). Either answer would erase one of them.
    decisions = _parse_sample(sample)
    with pytest.raises(WriterError, match="S5 has conflicting answers"):
        record_answers(_ctx(sample, tmp_path), [_item(decisions, "S5", key)], today=TODAY)


def test_add_decision_commits_and_parses(sample: Path, tmp_path: Path) -> None:
    new = Decision(
        id="S15",
        question="Backups",
        options=[Option(key="a", label="Nightly", ramifications="Cheap")],
        recommendation="a",
        decide_by_raw="Stage 1",
        status="proposed",
        origin="drafted",
        source=DocAnchor(path="spec/README.md", branch=PLANNING),
    )
    ctx = _ctx(sample, tmp_path)
    assert add_decision(ctx, new, "spec/README.md", PLANNING, today=TODAY).commit is None
    result = add_decision(ctx, new, "spec/README.md", PLANNING, dry_run=False, today=TODAY)
    assert result.subject == "Add S15: Backups"
    after = _parse_sample(sample)["S15"]
    assert after.gate == "before:stage:1"
    assert [o.label for o in after.options] == ["Nightly"]
    assert after.recommendation == "a"
    with pytest.raises(WriterError, match="already has"):
        add_decision(ctx, new, "spec/README.md", PLANNING, today=TODAY)


def test_approval_status_line_and_going_back_to_draft(sample: Path, tmp_path: Path) -> None:
    ctx = _ctx(sample, tmp_path)
    path = "spec/README.md"
    dry = set_doc_lifecycle(ctx, path, PLANNING, "agreed", today=TODAY)
    assert dry.commit is None
    assert "+**Status:** agreed 2026-11-02" in dry.diff

    result = set_doc_lifecycle(ctx, path, PLANNING, "agreed", dry_run=False, today=TODAY)
    assert result.subject == f"Approve {path}"
    text = read_file_at(sample, PLANNING, path) or ""
    assert text.startswith("# Trailpost spec\n\n**Status:** agreed 2026-11-02\n")
    assert read_lifecycle(sample, PLANNING, path, text).state == "agreed"
    assert next(d for d in discover(sample).docs if d.path == path).lifecycle == "agreed"

    # Recording an answer the gate asked for keeps the approval (S26).
    decisions = _parse_sample(sample)
    record_answers(ctx, [_item(decisions, "S1", "a")], dry_run=False, today=TODAY)
    answered = read_file_at(sample, PLANNING, path) or ""
    assert read_lifecycle(sample, PLANNING, path, answered).state == "agreed"

    # Any other edit means the approval no longer holds.
    edited = _hand_edit(sample, tmp_path, path)
    assert read_lifecycle(sample, PLANNING, path, edited).state == "draft"


def test_superseded_uses_the_same_line(sample: Path, tmp_path: Path) -> None:
    ctx = _ctx(sample, tmp_path)
    path = "trailpost-implementation-plan.md"
    set_doc_lifecycle(ctx, path, PLANNING, "agreed", dry_run=False, today=TODAY)
    set_doc_lifecycle(
        ctx,
        path,
        PLANNING,
        "superseded",
        superseded_by="spec/README.md",
        dry_run=False,
        today=TODAY,
    )
    text = read_file_at(sample, PLANNING, path) or ""
    assert text.count("**Status:**") == 1
    doc = next(d for d in discover(sample).docs if d.path == path)
    assert doc.lifecycle == "superseded"
    assert doc.superseded_by == "spec/README.md"


# --- Review fixes ---


def _commit_bytes(repo: Path, tmp_path: Path, path: str, data: bytes) -> None:
    worktree = ensure_worktree(repo, tmp_path / "seed", "p", "seed", PLANNING)
    target = worktree / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    commit_all(worktree, [path], f"Add {path}")
    remove_worktree(repo, worktree)


def test_reapproval_after_a_same_day_edit(sample: Path, tmp_path: Path) -> None:
    ctx = _ctx(sample, tmp_path)
    path = "spec/README.md"
    set_doc_lifecycle(ctx, path, PLANNING, "agreed", dry_run=False, today=TODAY)
    edited = _hand_edit(sample, tmp_path, path)
    assert read_lifecycle(sample, PLANNING, path, edited).state == "draft"

    result = set_doc_lifecycle(ctx, path, PLANNING, "agreed", dry_run=False, today=TODAY)
    assert result.commit is not None
    assert read_lifecycle(sample, PLANNING, path, edited).state == "agreed"

    # Approving a doc that is already agreed has nothing to record.
    with pytest.raises(WriterError, match="nothing to commit"):
        set_doc_lifecycle(ctx, path, PLANNING, "agreed", dry_run=False, today=TODAY)


def test_a_longer_path_is_not_this_docs_approval(sample: Path, tmp_path: Path) -> None:
    ctx = _ctx(sample, tmp_path)
    path = "docs/superpowers/plans/stage-0.md"
    set_doc_lifecycle(ctx, path, PLANNING, "agreed", dry_run=False, today=TODAY)
    text = read_file_at(sample, PLANNING, path) or ""
    worktree = ensure_worktree(sample, tmp_path / "state", "sample", f"ledger-{PLANNING}", PLANNING)
    (worktree / "other.md").write_text("x\n")
    commit_all(worktree, ["other.md"], f"Approve {path}.bak")
    assert read_lifecycle(sample, PLANNING, path, text).state == "agreed"
    assert read_lifecycle(sample, PLANNING, path, text + "more\n").state == "draft"


def test_add_decision_checks_the_branch_it_writes_to(sample: Path, tmp_path: Path) -> None:
    ctx = _ctx(sample, tmp_path)
    new = Decision(
        id="N2",
        question="Tagline",
        options=[Option(key="a", label="Short")],
        status="proposed",
        origin="drafted",
        source=DocAnchor(path="docs/naming.md", branch="main"),
    )
    first = add_decision(ctx, new, "docs/naming.md", "main", dry_run=False, today=TODAY)
    assert first.branch == PLANNING
    with pytest.raises(WriterError, match="already has"):
        add_decision(ctx, new, "docs/naming.md", "main", dry_run=False, today=TODAY)


def test_a_bad_answer_leaves_the_earlier_ones_uncommitted(sample: Path, tmp_path: Path) -> None:
    decisions = _parse_sample(sample)
    with pytest.raises(WriterError, match="S5 has conflicting answers"):
        record_answers(
            _ctx(sample, tmp_path),
            [_item(decisions, "S1", "a"), _item(decisions, "S5", "a")],
            dry_run=False,
            today=TODAY,
        )
    assert not (tmp_path / "state").exists()
    assert git(sample, "branch", "--list", PLANNING).stdout == ""


def _reject_commits_mentioning(repo: Path, text: str) -> None:
    hook = repo / ".git" / "hooks" / "commit-msg"
    hook.write_text(f'#!/bin/sh\nif grep -q "{text}" "$1"; then exit 1; fi\n')
    hook.chmod(0o755)


@pytest.mark.parametrize("local", [False, True])
def test_a_commit_that_fails_midway_undoes_the_batch(
    sample: Path, tmp_path: Path, local: bool
) -> None:
    if local:
        git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    start = git(sample, "branch", "--list", "--format=%(objectname)", PLANNING).stdout
    _reject_commits_mentioning(sample, "Record S6")
    decisions = _parse_sample(sample)
    with pytest.raises(WriterError, match=r"1 earlier commit.*undone.*Nothing from this batch"):
        record_answers(
            _ctx(sample, tmp_path),
            [_item(decisions, "S1", "a"), _item(decisions, "S6", "b"), _item(decisions, "P1", "a")],
            dry_run=False,
            today=TODAY,
        )
    assert git(sample, "branch", "--list", "--format=%(objectname)", PLANNING).stdout == start
    assert git(sample, "status", "--porcelain").stdout == ""


def test_a_branch_that_moves_after_the_read_is_not_overwritten(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dogg.conventions import writer

    def worktree_then_someone_commits(*args: Any, **kwargs: Any) -> Path:
        worktree = detached_worktree(*args, **kwargs)
        _commit_on(sample, PLANNING, "other.md", "theirs\n", "A commit that arrives in between")
        return worktree

    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    monkeypatch.setattr(writer, "detached_worktree", worktree_then_someone_commits)
    decisions = _parse_sample(sample)
    with pytest.raises(WriterError, match=r"moved while spec/README\.md was being written"):
        record_answers(
            _ctx(sample, tmp_path), [_item(decisions, "S1", "a")], dry_run=False, today=TODAY
        )
    log = git(sample, "log", "-1", "--format=%s", PLANNING).stdout.strip()
    assert log == "A commit that arrives in between"


def test_a_commit_that_lands_right_after_ours_is_kept(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The race between `git commit` and publishing: ours is never published over theirs.
    from dogg.conventions import writer

    def commit_then_someone_commits(*args: Any, **kwargs: Any) -> str:
        sha = commit_all(*args, **kwargs)
        _commit_on(sample, PLANNING, "other.md", "theirs\n", "Someone else's commit")
        return sha

    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    monkeypatch.setattr(writer, "commit_all", commit_then_someone_commits)
    with pytest.raises(WriterError, match="moved while"):
        set_doc_lifecycle(
            _ctx(sample, tmp_path), "spec/README.md", PLANNING, "agreed", dry_run=False, today=TODAY
        )
    log = git(sample, "log", "-2", "--format=%s", PLANNING).stdout.splitlines()
    assert log[0] == "Someone else's commit"
    assert "Approve spec/README.md" not in log


def test_an_invalid_commit_is_never_published(sample: Path, tmp_path: Path) -> None:
    # A hook that rewrites the subject makes the commit invalid. It must not reach the branch at
    # all, so a branch that moves meanwhile can't strand it there.
    hook = sample / ".git" / "hooks" / "commit-msg"
    hook.write_text('#!/bin/sh\nprintf "[docs] %s" "$(cat "$1")" > "$1"\n')
    hook.chmod(0o755)
    log = sample / ".git" / "ref-updates.log"
    log.write_text("")
    watch = sample / ".git" / "hooks" / "reference-transaction"
    watch.write_text(
        f'#!/bin/sh\nif [ "$1" = committed ]; then cat >> "{log}"; else cat > /dev/null; fi\n'
    )
    watch.chmod(0o755)
    with pytest.raises(WriterError, match="hook changed the commit subject"):
        set_doc_lifecycle(
            _ctx(sample, tmp_path), "spec/README.md", PLANNING, "agreed", dry_run=False, today=TODAY
        )
    assert git(sample, "branch", "--list", PLANNING).stdout == ""
    every = git(sample, "log", "--all", "--format=%s").stdout
    assert "[docs]" not in every
    # Not even briefly: no committed update ever touched the branch.
    assert f"refs/heads/{PLANNING}" not in (sample / ".git" / "ref-updates.log").read_text()


def test_a_changed_question_is_refused() -> None:
    text = f"### S1 — Which database?\n\n{OPTIONS}"
    stale = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    changed = text.replace("Which database?", "Which   database for photos?")
    item = RecordItem(stale, DecisionAnswer(decision_id="S1", option="a"), TODAY)
    with pytest.raises(WriterError, match="question has changed"):
        apply_answer(changed, item)
    # Spacing alone is not a change.
    respaced = text.replace("Which database?", "Which  database?")
    assert "**decided 2026-11-02, (a) A**" in apply_answer(respaced, item)


def test_an_edit_that_changes_nothing_is_a_clear_error(sample: Path, tmp_path: Path) -> None:
    ctx = _ctx(sample, tmp_path)
    path = "spec/README.md"
    assert set_doc_lifecycle(ctx, path, PLANNING, "draft", today=TODAY).diff == ""
    with pytest.raises(WriterError, match="nothing to commit"):
        set_doc_lifecycle(ctx, path, PLANNING, "draft", dry_run=False, today=TODAY)


def test_a_crlf_doc_keeps_its_line_endings(sample: Path, tmp_path: Path) -> None:
    path = "docs/superpowers/plans/crlf.md"
    source = "# Title\r\n\r\n### C1 — Q\r\n\r\n| Option | R |\r\n|---|---|\r\n| (a) A | x |\r\n"
    _commit_bytes(sample, tmp_path, path, source.encode())
    assert read_file_at(sample, PLANNING, path) == source

    anchor = DocAnchor(path=path, branch=PLANNING)
    decision = parse_decisions(source, anchor, fallback_date=TODAY).decisions[0]
    assert [o.key for o in decision.options] == ["a"]
    item = RecordItem(decision, DecisionAnswer(decision_id="C1", option="a"), TODAY)
    result = record_answers(_ctx(sample, tmp_path), [item], dry_run=False, today=TODAY)[0]

    after = read_file_at(sample, PLANNING, path) or ""
    assert after.count("\n") == after.count("\r\n")
    assert "\r\n\r\n**decided 2026-11-02, (a) A**\r\n" in after
    removed = [x for x in result.diff.splitlines() if x.startswith("-") and x[1:3] != "--"]
    assert removed == []


def test_invalid_utf8_stops_a_write_but_not_discovery(sample: Path, tmp_path: Path) -> None:
    path = "docs/superpowers/plans/latin.md"
    _commit_bytes(sample, tmp_path, path, b"# Caf\xe9\n")
    assert path in {d.path for d in discover(sample).docs}
    with pytest.raises(NotTextError):
        read_file_at(sample, PLANNING, path, strict=True)
    with pytest.raises(WriterError, match="not valid UTF-8"):
        set_doc_lifecycle(_ctx(sample, tmp_path), path, PLANNING, "agreed", today=TODAY)


def test_a_summary_row_is_found_by_its_id_column() -> None:
    text = "| Decision | ID | Decided |\n|---|---|---|\n| Backups | **S1** | |\n"
    anchor = DocAnchor(path="x.md", branch="m")
    decision = parse_decisions(text, anchor, fallback_date=TODAY).decisions[0]
    item = RecordItem(decision, DecisionAnswer(decision_id="S1", write_in="a | b"), TODAY)
    after = apply_answer(text, item)
    assert r"| Backups | **S1** | other: a \| b |" in after
    answer = parse_decisions(after, anchor, fallback_date=TODAY).decisions[0].answer
    assert answer is not None
    assert answer.write_in == "a | b"


def test_option_text_with_pipes_and_newlines_survives_being_added(
    sample: Path, tmp_path: Path
) -> None:
    new = Decision(
        id="S15",
        question="Format | encoding",
        options=[Option(key="a", label="JSON | YAML", ramifications="Two\nlines | here")],
        status="proposed",
        origin="drafted",
        source=DocAnchor(path="spec/README.md", branch=PLANNING),
    )
    ctx = _ctx(sample, tmp_path)
    add_decision(ctx, new, "spec/README.md", PLANNING, dry_run=False, today=TODAY)
    option = _parse_sample(sample)["S15"].options[0]
    assert option.label == "JSON | YAML"
    assert option.ramifications == "Two lines | here"


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_symlinked_doc_is_refused_and_its_target_untouched(
    sample: Path, tmp_path: Path, dry_run: bool
) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("precious\n")
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "doc.md").write_text("precious\n")

    worktree = ensure_worktree(sample, tmp_path / "seed", "p", "seed", PLANNING)
    (worktree / "link.md").symlink_to(outside)
    (worktree / "linked").symlink_to(outside_dir)
    commit_all(worktree, ["link.md", "linked"], "Add links")
    remove_worktree(sample, worktree)

    ctx = _ctx(sample, tmp_path)
    with pytest.raises(WriterError, match="symlink"):
        set_doc_lifecycle(ctx, "link.md", PLANNING, "agreed", dry_run=dry_run, today=TODAY)
    with pytest.raises(WriterError, match="not on"):
        set_doc_lifecycle(ctx, "linked/doc.md", PLANNING, "agreed", dry_run=dry_run, today=TODAY)
    assert outside.read_text() == "precious\n"
    assert (outside_dir / "doc.md").read_text() == "precious\n"


def test_a_checked_out_target_stops_the_batch_before_any_commit(
    sample: Path, tmp_path: Path
) -> None:
    decisions = _parse_sample(sample)
    text = "### O1 — Q\n\n| Option | R |\n|---|---|\n| (a) A | x |\n"
    git(sample, "switch", "--quiet", "-c", "docs/other")
    (sample / "docs/other.md").write_text(text)
    git(sample, "add", "docs/other.md")
    git(sample, "commit", "--quiet", "-m", "Add other")
    anchor = DocAnchor(path="docs/other.md", branch="docs/other")
    other = parse_decisions(text, anchor, fallback_date=TODAY).decisions[0]
    later = RecordItem(other, DecisionAnswer(decision_id="O1", option="a"), TODAY)

    with pytest.raises(BranchCheckedOutError):
        record_answers(
            _ctx(sample, tmp_path),
            [_item(decisions, "S1", "a"), later],
            dry_run=False,
            today=TODAY,
        )
    assert git(sample, "branch", "--list", PLANNING).stdout == ""


def test_a_protected_fallback_branch_is_refused(tmp_path: Path) -> None:
    # The default branch is this month's planning branch and there is no other to fall back to.
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", str(repo)], check=True)
    ctx = WriteContext(
        repo=repo, state=tmp_path / "state", project="p", default_branch="docs/planning-2026-11"
    )
    with pytest.raises(WriterError, match="both protected"):
        target_branch(ctx, "docs/planning-2026-11", today=TODAY)


def test_a_write_in_keeps_its_asterisks() -> None:
    text = f"### S1 — Q\n\n{OPTIONS}"
    decision = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    answer = DecisionAnswer(decision_id="S1", write_in="Only process *.csv")
    after = apply_answer(text, RecordItem(decision, answer, TODAY))
    _check_recorded(after, RecordItem(decision, answer, TODAY), "x.md", "m")
    found = parse_decisions(after, ANCHOR, fallback_date=TODAY).decisions[0].answer
    assert found is not None
    assert found.write_in == "Only process *.csv"


def test_a_write_in_that_cannot_round_trip_is_refused() -> None:
    text = f"### S1 — Q\n\n{OPTIONS}"
    decision = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    item = RecordItem(decision, DecisionAnswer(decision_id="S1", write_in="a** b"), TODAY)
    with pytest.raises(WriterError):
        _check_recorded(apply_answer(text, item), item, "x.md", "m")


def test_an_answer_finds_a_decision_in_a_shared_paragraph() -> None:
    text = f"**S1.** First\n\n{OPTIONS}\n**decided 2026-11-02, (a) A**\n**S2.** Second\n\n{OPTIONS}"
    second = {d.id: d for d in parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions}["S2"]
    item = RecordItem(second, DecisionAnswer(decision_id="S2", option="b"), TODAY)
    after = apply_answer(text, item)
    by_id = {d.id: d for d in parse_decisions(after, ANCHOR, fallback_date=TODAY).decisions}
    assert by_id["S1"].answer is not None
    assert by_id["S1"].answer.option == "a"
    assert by_id["S2"].answer is not None
    assert by_id["S2"].answer.option == "b"


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("S1 | Question |", "S1 | Question | (a) A |"),
        ("S1 | Question", "S1 | Question | (a) A "),
        ("| S1 | Question | |", "| S1 | Question | (a) A |"),
    ],
)
def test_the_decided_cell_is_found_whatever_the_outer_pipes(row: str, expected: str) -> None:
    text = f"| ID | Decision | Decided |\n|---|---|---|\n{row}\n\n### S1 — Question\n\n{OPTIONS}"
    decision = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    item = RecordItem(decision, DecisionAnswer(decision_id="S1", option="a"), TODAY)
    after = apply_answer(text, item)
    assert expected in after.split("\n")
    assert parse_decisions(after, ANCHOR, fallback_date=TODAY).decisions[0].status == "decided"


def test_a_preflight_reads_later_docs_from_the_new_branchs_source(
    sample: Path, tmp_path: Path
) -> None:
    # No planning branch yet: the real run would create it from main, where b.md does not exist.
    git(sample, "update-ref", "-d", f"refs/remotes/origin/{PLANNING}")
    git(sample, "branch", "test")
    worktree = ensure_worktree(sample, tmp_path / "seed", "p", "seed", "test")
    text = f"### B1 — Q\n\n{OPTIONS}"
    (worktree / "b.md").write_text(text)
    commit_all(worktree, ["b.md"], "Add b")
    remove_worktree(sample, worktree)

    naming = read_file_at(sample, "main", "docs/naming.md") or ""
    first = parse_decisions(
        naming, DocAnchor(path="docs/naming.md", branch="main"), fallback_date=TODAY
    ).decisions[0]
    second = parse_decisions(
        text, DocAnchor(path="b.md", branch="test"), fallback_date=TODAY
    ).decisions[0]
    with pytest.raises(WriterError, match=r"b\.md is not on"):
        record_answers(
            _ctx(sample, tmp_path),
            [
                RecordItem(first, DecisionAnswer(decision_id="N1", option="a"), TODAY),
                RecordItem(second, DecisionAnswer(decision_id="B1", option="a"), TODAY),
            ],
            dry_run=False,
            today=TODAY,
        )
    assert list_branches(sample, ("docs/planning-*",)) == []


def test_a_stale_decision_cannot_replace_a_recorded_answer() -> None:
    text = "| ID | Decision | Decided |\n|---|---|---|\n| S1 | Backups | |\n"
    stale = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    first = RecordItem(stale, DecisionAnswer(decision_id="S1", write_in="Nightly"), TODAY)
    answered = apply_answer(text, first)
    second = RecordItem(stale, DecisionAnswer(decision_id="S1", write_in="Weekly"), TODAY)
    with pytest.raises(WriterError, match="already answered"):
        apply_answer(answered, second)


@pytest.mark.parametrize(
    "header",
    ["| ID | Decision", "ID | Decision |", "ID | Decision", "| ID | Decision |"],
)
def test_an_added_summary_row_fills_every_column(header: str) -> None:
    text = f"{header}\n|---|---|\n| S1 | Backups |\n"
    new = Decision(
        id="S2",
        question="Restores",
        options=[Option(key="a", label="A")],
        status="proposed",
        origin="drafted",
        source=ANCHOR,
    )
    assert "| S2 | Restores |" in insert_decision(text, new).split("\n")


def test_an_option_that_changed_meaning_is_refused() -> None:
    stale = parse_decisions(f"### S1 — Q\n\n{OPTIONS}", ANCHOR, fallback_date=TODAY).decisions[0]
    changed = "### S1 — Q\n\n| Option | R |\n|---|---|\n| (a) Postgres | x |\n"
    item = RecordItem(stale, DecisionAnswer(decision_id="S1", option="a"), TODAY)
    with pytest.raises(WriterError, match="has changed"):
        apply_answer(changed, item)


@pytest.mark.parametrize(
    "doc",
    [
        "# Title\n\n```markdown\n**Status:** agreed 2026-11-02\n```\n",
        "# Title\n\nSome text.\n\n**Status:** agreed 2026-11-02\n",
    ],
)
def test_a_status_line_further_down_is_only_an_example(doc: str) -> None:
    assert find_status(doc) is None
    written = apply_status(doc, "agreed", TODAY)
    assert written.startswith("# Title\n\n**Status:** agreed 2026-11-02\n")
    assert doc.split("\n\n", 1)[1] in written


FENCED_LOG = "```markdown\n## Review log\n\nS9: a\n```\n\n"
REAL_LOG = "## Review log\n\nS8: a — earlier, 2026-11-01\n\n## After\n\nText.\n"


def test_an_answer_goes_in_the_real_review_log_not_a_fenced_example() -> None:
    text = f"### S1 — Q\n\n{OPTIONS}\n### S8 — R\n\n{OPTIONS}\n{FENCED_LOG}{REAL_LOG}"
    decision = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    answer = DecisionAnswer(decision_id="S1", option="a", note="why")
    after = apply_answer(text, RecordItem(decision, answer, TODAY))
    assert FENCED_LOG in after
    assert "S8: a — earlier, 2026-11-01\nS1: a — why, 2026-11-02\n\n## After" in after
    found = parse_decisions(after, ANCHOR, fallback_date=TODAY).decisions[0].answer
    assert found is not None
    assert found.note == "why"


def test_an_added_decision_goes_before_the_real_review_log() -> None:
    text = f"# T\n\n{FENCED_LOG}{REAL_LOG}"
    new = Decision(
        id="S2",
        question="Restores",
        options=[Option(key="a", label="A")],
        status="proposed",
        origin="drafted",
        source=ANCHOR,
    )
    after = insert_decision(text, new)
    assert after.index(FENCED_LOG) < after.index("### S2") < after.index(REAL_LOG)


def _new_s2() -> Decision:
    return Decision(
        id="S2",
        question="Restores",
        options=[Option(key="a", label="A")],
        status="proposed",
        origin="drafted",
        source=ANCHOR,
    )


SUMMARY = "| ID | Decision |\n|---|---|\n| S1 | Backups |\n"
NEW_ROW = "| S2 | Restores |"


def test_an_added_row_goes_in_the_real_table_not_a_fenced_example() -> None:
    fenced = "```markdown\n| ID | Decision |\n|---|---|\n| S9 | Example |\n```\n"
    after = insert_decision(f"# T\n\n{SUMMARY}\n{fenced}", _new_s2())
    assert f"{SUMMARY}{NEW_ROW}\n" in after
    assert fenced in after


def test_an_added_row_lands_in_a_table_after_the_review_log() -> None:
    text = f"# T\n\n## Review log\n\nS1: a\n\n## Summary\n\n{SUMMARY}"
    after = insert_decision(text, _new_s2())
    assert f"{SUMMARY}{NEW_ROW}\n" in after
    assert after.index("### S2") < after.index("## Review log")


# --- Second review: batches, publishing and hooks ---


def _commit_on(repo: Path, branch: str, path: str, text: str, subject: str) -> str:
    """Commit to a branch without a worktree, as another writer might while dogg.foo runs."""
    head = git(repo, "rev-parse", f"refs/heads/{branch}").stdout.strip()
    blob = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
        input=text, capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    index = repo / ".git" / "other-index"
    env = {"GIT_INDEX_FILE": str(index)}
    import os

    full = {**os.environ, **env}
    subprocess.run(["git", "-C", str(repo), "read-tree", head], env=full, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}"],
        env=full, check=True,
    )  # fmt: skip
    tree = subprocess.run(
        ["git", "-C", str(repo), "write-tree"], env=full, capture_output=True, text=True, check=True
    ).stdout.strip()
    index.unlink()
    sha = git(repo, "commit-tree", tree, "-p", head, "-m", subject).stdout.strip()
    git(repo, "update-ref", f"refs/heads/{branch}", sha, head)
    return sha


def test_a_commit_between_two_batch_writes_is_kept(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dogg.conventions import writer

    real = writer._read_target_at
    calls = {"n": 0}

    def read_after_someone_commits(*args: Any, **kwargs: Any) -> Any:
        tip = git(sample, "log", "-1", "--format=%s", PLANNING).stdout.strip()
        # The first read after the batch's first commit, before its second write.
        if tip == "Record S1: SQLite" and not calls["n"]:
            calls["n"] += 1
            _commit_on(sample, PLANNING, "other.md", "theirs\n", "Someone else's commit")
        return real(*args, **kwargs)

    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    decisions = _parse_sample(sample)
    monkeypatch.setattr(writer, "_read_target_at", read_after_someone_commits)
    with pytest.raises(
        WriterError, match=r"moved.*Not rolled back: Record S1.*no longer ends at this batch"
    ):
        record_answers(
            _ctx(sample, tmp_path),
            [_item(decisions, "S1", "a"), _item(decisions, "S6", "b")],
            dry_run=False,
            today=TODAY,
        )
    log = git(sample, "log", "-2", "--format=%s", PLANNING).stdout.splitlines()
    assert log == ["Someone else's commit", "Record S1: SQLite"]


def test_a_filesystem_error_midway_also_undoes_the_batch(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dogg.conventions import writer

    calls = {"n": 0}

    def commit_then_fail(*args: Any, **kwargs: Any) -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return commit_all(*args, **kwargs)

    monkeypatch.setattr(writer, "commit_all", commit_then_fail)
    decisions = _parse_sample(sample)
    with pytest.raises(
        WriterError,
        match=r"disk full.*1 earlier commit.*undone: Record S1: SQLite on docs/planning-2026-10"
        r".*Nothing from",
    ):
        record_answers(
            _ctx(sample, tmp_path),
            [_item(decisions, "S1", "a"), _item(decisions, "S6", "b")],
            dry_run=False,
            today=TODAY,
        )
    assert git(sample, "branch", "--list", PLANNING).stdout == ""


def test_undo_leaves_a_branch_checked_out_elsewhere(sample: Path, tmp_path: Path) -> None:
    from dogg.conventions import writer

    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    start = git(sample, "rev-parse", PLANNING).stdout.strip()
    decisions = _parse_sample(sample)
    made = record_answers(
        _ctx(sample, tmp_path), [_item(decisions, "S1", "a")], dry_run=False, today=TODAY
    )
    git(sample, "worktree", "add", "--quiet", str(tmp_path / "theirs"), PLANNING)
    undone, kept = writer._undo(sample, {PLANNING: start}, made)
    assert undone == []
    assert "checked out at" in kept[0]
    assert git(sample, "rev-parse", PLANNING).stdout.strip() == made[0].commit


def test_a_hook_that_rewrites_the_subject_is_refused(sample: Path, tmp_path: Path) -> None:
    hook = sample / ".git" / "hooks" / "commit-msg"
    hook.write_text('#!/bin/sh\nprintf "[docs] %s" "$(cat "$1")" > "$1"\n')
    hook.chmod(0o755)
    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    start = git(sample, "rev-parse", PLANNING).stdout
    with pytest.raises(WriterError, match="hook changed the commit subject"):
        set_doc_lifecycle(
            _ctx(sample, tmp_path), "spec/README.md", PLANNING, "agreed", dry_run=False, today=TODAY
        )
    assert git(sample, "rev-parse", PLANNING).stdout == start


def test_text_git_would_convert_is_refused(sample: Path, tmp_path: Path) -> None:
    path = "docs/superpowers/plans/crlf.md"
    source = "# Title\r\n\r\n### C1 — Q\r\n\r\n| Option | R |\r\n|---|---|\r\n| (a) A | x |\r\n"
    _commit_bytes(sample, tmp_path, path, source.encode())
    _commit_bytes(sample, tmp_path, ".gitattributes", b"*.md text eol=lf\n")
    start = git(sample, "rev-parse", PLANNING).stdout
    decision = parse_decisions(
        source, DocAnchor(path=path, branch=PLANNING), fallback_date=TODAY
    ).decisions[0]
    item = RecordItem(decision, DecisionAnswer(decision_id="C1", option="a"), TODAY)
    with pytest.raises(WriterError, match=r"stored .* differently"):
        record_answers(_ctx(sample, tmp_path), [item], dry_run=False, today=TODAY)
    assert git(sample, "rev-parse", PLANNING).stdout == start


def test_an_answer_needs_its_option_even_when_the_doc_lists_none() -> None:
    text = f"### S1 — Q\n\n**Decided by:** before spec\n\n{OPTIONS}"
    stale = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    changed = "### S1 — Q\n\n**Decided by:** before spec\n"
    assert parse_decisions(changed, ANCHOR, fallback_date=TODAY).decisions[0].options == []
    item = RecordItem(stale, DecisionAnswer(decision_id="S1", option="a"), TODAY)
    with pytest.raises(WriterError, match="has changed"):
        apply_answer(changed, item)


def test_a_branch_deleted_during_the_write_is_not_recreated(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dogg.conventions import writer

    def worktree_then_someone_deletes(*args: Any, **kwargs: Any) -> Path:
        worktree = detached_worktree(*args, **kwargs)
        git(sample, "branch", "--quiet", "-D", PLANNING)
        return worktree

    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    monkeypatch.setattr(writer, "detached_worktree", worktree_then_someone_deletes)
    with pytest.raises(WriterError, match="moved while"):
        set_doc_lifecycle(
            _ctx(sample, tmp_path), "spec/README.md", PLANNING, "agreed", dry_run=False, today=TODAY
        )
    assert git(sample, "branch", "--list", PLANNING).stdout == ""


def test_undo_does_not_claim_commits_on_a_deleted_branch(sample: Path, tmp_path: Path) -> None:
    from dogg.conventions import writer

    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    start = git(sample, "rev-parse", PLANNING).stdout.strip()
    made = record_answers(
        _ctx(sample, tmp_path),
        [_item(_parse_sample(sample), "S1", "a")],
        dry_run=False,
        today=TODAY,
    )
    git(sample, "branch", "--quiet", "-D", PLANNING)
    undone, kept = writer._undo(sample, {PLANNING: start}, made)
    assert undone == []
    assert "no longer ends at this batch's commit" in kept[0]


def test_undo_reports_the_git_error_when_moving_back_fails(sample: Path, tmp_path: Path) -> None:
    from dogg.conventions import writer

    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    start = git(sample, "rev-parse", PLANNING).stdout.strip()
    made = record_answers(
        _ctx(sample, tmp_path),
        [_item(_parse_sample(sample), "S1", "a")],
        dry_run=False,
        today=TODAY,
    )
    lock = sample / ".git" / "refs" / "heads" / f"{PLANNING}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    undone, kept = writer._undo(sample, {PLANNING: start}, made)
    assert undone == []
    assert "moving it back failed" in kept[0]
    assert ".lock" in kept[0]


def test_a_hook_that_stages_another_file_is_refused(sample: Path, tmp_path: Path) -> None:
    hook = sample / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho extra > other.txt && git add other.txt\n")
    hook.chmod(0o755)
    with pytest.raises(WriterError, match=r"also changed other\.txt"):
        set_doc_lifecycle(
            _ctx(sample, tmp_path), "spec/README.md", PLANNING, "agreed", dry_run=False, today=TODAY
        )
    assert git(sample, "branch", "--list", PLANNING).stdout == ""


def test_a_checkout_taken_during_the_commit_is_refused(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dogg.conventions import writer

    def commit_while_the_user_checks_out(*args: Any, **kwargs: Any) -> str:
        sha = commit_all(*args, **kwargs)
        git(sample, "worktree", "add", "--quiet", str(tmp_path / "theirs"), PLANNING)
        return sha

    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    start = git(sample, "rev-parse", PLANNING).stdout
    monkeypatch.setattr(writer, "commit_all", commit_while_the_user_checks_out)
    with pytest.raises(BranchCheckedOutError):
        set_doc_lifecycle(
            _ctx(sample, tmp_path), "spec/README.md", PLANNING, "agreed", dry_run=False, today=TODAY
        )
    assert git(sample, "rev-parse", PLANNING).stdout == start


def test_an_option_whose_ramifications_changed_is_refused() -> None:
    text = (
        "### S1 — Hosting\n\n| Option | R |\n|---|---|\n| (a) A VM | $5 a month |\n| (b) B | y |\n"
    )
    stale = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    assert stale.options[0].ramifications == "$5 a month"
    item = RecordItem(stale, DecisionAnswer(decision_id="S1", option="a"), TODAY)
    with pytest.raises(WriterError, match="has changed"):
        apply_answer(text.replace("$5 a month", "$500 a month"), item)
    # Spacing alone is not a change.
    assert "**decided" in apply_answer(text.replace("$5 a month", "$5  a month"), item)


def test_a_branch_created_by_someone_else_after_the_batch_starts_is_kept(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The batch saw no local branch. If one appears before its first write, the batch must stop
    # rather than commit on it and later delete the branch, with the other writer's work, on undo.
    from dogg.conventions import writer

    real = writer._record_each

    def someone_creates_it_first(*args: Any, **kwargs: Any) -> None:
        if not kwargs["dry_run"]:
            git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
            _commit_on(sample, PLANNING, "other.md", "theirs\n", "Someone else's commit")
        real(*args, **kwargs)

    monkeypatch.setattr(writer, "_record_each", someone_creates_it_first)
    decisions = _parse_sample(sample)
    with pytest.raises(WriterError, match="moved while"):
        record_answers(
            _ctx(sample, tmp_path),
            [_item(decisions, "S1", "a"), _item(decisions, "S6", "b")],
            dry_run=False,
            today=TODAY,
        )
    log = git(sample, "log", "-1", "--format=%s", PLANNING).stdout.strip()
    assert log == "Someone else's commit"


def test_an_answer_to_a_decision_gone_from_the_doc_is_refused() -> None:
    text = f"### S1 — Q\n\n{OPTIONS}"
    stale = parse_decisions(text, ANCHOR, fallback_date=TODAY).decisions[0]
    item = RecordItem(stale, DecisionAnswer(decision_id="S1", option="a"), TODAY)
    with pytest.raises(WriterError, match="no longer a decision"):
        apply_answer("### S1 — Q\n\nThe options were removed.\n", item)


def test_a_held_ref_lock_is_reported_as_such(sample: Path, tmp_path: Path) -> None:
    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    start = git(sample, "rev-parse", PLANNING).stdout
    lock = sample / ".git" / "refs" / "heads" / f"{PLANNING}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    with pytest.raises(WriterError, match=r"Could not update .*\.lock"):
        set_doc_lifecycle(
            _ctx(sample, tmp_path), "spec/README.md", PLANNING, "agreed", dry_run=False, today=TODAY
        )
    assert git(sample, "rev-parse", PLANNING).stdout == start


def test_a_hook_that_changes_the_file_mode_is_refused(sample: Path, tmp_path: Path) -> None:
    hook = sample / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\ngit update-index --chmod=+x spec/README.md\n")
    hook.chmod(0o755)
    with pytest.raises(WriterError, match=r"changed the mode of spec/README\.md"):
        set_doc_lifecycle(
            _ctx(sample, tmp_path), "spec/README.md", PLANNING, "agreed", dry_run=False, today=TODAY
        )
    assert git(sample, "branch", "--list", PLANNING).stdout == ""


def test_undo_reports_a_failed_checkout_lookup_and_goes_on(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dogg.conventions import writer
    from dogg.gitops import GitError

    git(sample, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    start = git(sample, "rev-parse", PLANNING).stdout.strip()
    made = record_answers(
        _ctx(sample, tmp_path),
        [_item(_parse_sample(sample), "S1", "a")],
        dry_run=False,
        today=TODAY,
    )

    def lookup_fails(*args: Any) -> None:
        raise GitError("git worktree list failed")

    monkeypatch.setattr(writer, "_checked_out_at", lookup_fails)
    undone, kept = writer._undo(sample, {PLANNING: start}, made)
    assert undone == []
    assert "could not tell where it is checked out" in kept[0]
