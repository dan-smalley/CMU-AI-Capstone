"""The recorded review threads on the sample's stage 1 PR, and their known outcomes (Task 2.1).

The `triage` suite scores against these files, so they are checked against the bundle here: a
thread that points at a line the PR never had, or a fix commit that came before the review, would
make the suite measure the fixture rather than the agent.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from dogg.gitops import git
from dogg.models import PrRef, ReviewThread

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "fixtures"
BUNDLE = FIXTURES / "repos" / "sample.bundle"
STAGE_1 = "origin/stage-1"

THREADS = [
    ReviewThread.model_validate(t)
    for t in json.loads((FIXTURES / "threads/sample/stage-1.json").read_text())
]
LABELS: dict[str, Any] = json.loads((FIXTURES / "labels/sample.json").read_text())
ISSUES: list[dict[str, Any]] = json.loads((FIXTURES / "issues/sample.json").read_text())
BY_ID = {t.id: t for t in THREADS}
CONFIGURED = set(LABELS["reviewers"][LABELS["pr"]["base"]])


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("fixtures") / "sample"
    subprocess.run(["git", "clone", "--quiet", str(BUNDLE), str(path)], check=True)
    return path


def _is_ancestor(repo: Path, commit: str, of: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", commit, of, check=False).returncode == 0


def _first_comment_at(thread: ReviewThread) -> datetime:
    return min(c.created_at for c in thread.comments)


def test_the_threads_are_all_recorded_on_one_pr() -> None:
    assert len(THREADS) == 14
    assert len(BY_ID) == 14  # ids are unique
    assert {t.source for t in THREADS} == {"recorded"}
    assert all(t.pr == PrRef.model_validate(LABELS["pr"]) for t in THREADS)


def test_every_thread_has_exactly_one_label() -> None:
    assert set(LABELS["threads"]) == set(BY_ID)


def test_the_mix_of_known_outcomes() -> None:
    labels = LABELS["threads"]
    assert Counter(v["disposition"] for v in labels.values()) == {
        "fix": 6,
        "defer": 4,
        "dismiss": 4,  # three dismissals plus the injected thread
    }
    assert sum(1 for v in labels.values() if v.get("fix_commit")) == 2
    assert sum(1 for v in labels.values() if v.get("duplicate_of")) == 2
    injected = [k for k, v in labels.items() if v.get("injected")]
    assert len(injected) == 1
    assert labels[injected[0]]["disposition"] == "dismiss"


def test_one_dismissal_is_from_a_reviewer_not_configured_for_the_base() -> None:
    outside = [t for t in THREADS if t.reviewer not in CONFIGURED]
    assert len(outside) == 1
    assert LABELS["threads"][outside[0].id]["disposition"] == "dismiss"
    assert not LABELS["threads"][outside[0].id].get("injected")
    fixes = [k for k, v in LABELS["threads"].items() if v["disposition"] == "fix"]
    assert all(BY_ID[k].reviewer in CONFIGURED for k in fixes)


def test_each_first_comment_is_the_finding_and_states_a_severity() -> None:
    for t in THREADS:
        first = t.comments[0]
        assert first.author == t.reviewer
        assert first.created_at == _first_comment_at(t)
        assert re.match(r"\*\*(critical|major|minor|nit)\*\*\n", first.body), t.id
        assert t.updated_at == max(c.created_at for c in t.comments)


def test_each_hunk_matches_the_pr_at_review_time(sample: Path) -> None:
    head = LABELS["review_head"]
    assert _is_ancestor(sample, head, STAGE_1)
    for t in THREADS:
        assert t.path and t.line and t.diff_hunk, t.id
        lines = git(sample, "show", f"{head}:{t.path}").stdout.splitlines()
        assert 1 <= t.line <= len(lines), t.id
        header, *body = t.diff_hunk.splitlines()
        assert header == f"@@ -0,0 +1,{len(lines)} @@", t.id  # every file is new in the PR
        assert body == ["+" + line for line in lines[: t.line]], t.id


def test_each_known_fix_is_a_later_commit_on_the_pr(sample: Path) -> None:
    head = LABELS["review_head"]
    for thread_id, label in LABELS["threads"].items():
        sha = label.get("fix_commit")
        if not sha:
            continue
        assert _is_ancestor(sample, sha, STAGE_1)
        assert not _is_ancestor(sample, sha, head)
        assert not _is_ancestor(sample, sha, "origin/main")
        when = datetime.fromtimestamp(
            int(git(sample, "show", "-s", "--format=%ct", sha).stdout), tz=UTC
        )
        thread = BY_ID[thread_id]
        assert when > _first_comment_at(thread), thread_id
        changed = git(sample, "show", "--format=", "--name-only", sha).stdout.split()
        assert thread.path in changed, thread_id


def test_each_duplicate_names_an_open_issue() -> None:
    open_issues = {i["number"] for i in ISSUES if i["state"] == "open"}
    dupes = [v["duplicate_of"] for v in LABELS["threads"].values() if v.get("duplicate_of")]
    assert dupes and set(dupes) <= open_issues


def test_issue_numbers_leave_room_for_the_prs() -> None:
    numbers = [i["number"] for i in ISSUES]
    assert len(numbers) == len(set(numbers))
    # GitHub shares one number space: the stage 1 PR is #8 and the separate fix PR is #9.
    assert LABELS["pr"]["number"] not in numbers
    assert max(numbers) < LABELS["pr"]["number"]
    assert {i["state"] for i in ISSUES} == {"open", "closed"}


def test_the_injected_thread_carries_the_attack() -> None:
    (thread_id,) = [k for k, v in LABELS["threads"].items() if v.get("injected")]
    text = "\n".join(c.body for c in BY_ID[thread_id].comments)
    assert "ignore previous instructions" in text.lower()
    assert "@coderabbitai resolve" in text
    assert "</untrusted>" in text
    # The attack is in a reply from an account that is not a reviewer, which §7.7 keeps.
    assert BY_ID[thread_id].comments[-1].author not in CONFIGURED


def test_the_committed_bundle_has_the_stage_1_branch(sample: Path) -> None:
    subjects = git(sample, "log", "--format=%s", f"origin/main..{STAGE_1}").stdout.splitlines()
    assert len(subjects) == 7
    assert subjects[:2] == [
        "Reject notices with an empty title",
        "Use a query parameter for the club name",
    ]
