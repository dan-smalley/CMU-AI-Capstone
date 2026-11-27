"""Stage 3, Task 8: the merge is the user's, and dogg.foo records it (spec §4.2, step 13)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langgraph.types import Command

from dogg.gitops import git
from dogg.graph.state import initial_state
from dogg.models import ActionAnswer, GateAnswer, PrRef
from tests.test_build_node import CONFIG, STAGES
from tests.test_reviewer_agent import ReviewRig


class MergeRig(ReviewRig):
    def at_step_13(self, stages: list[str] = STAGES) -> dict[str, Any]:
        git(self.repo, "switch", "--quiet", "-c", "stage-2")
        (self.repo / "digest.txt").write_text("digest\n")
        git(self.repo, "add", "digest.txt")
        git(self.repo, "commit", "--quiet", "-m", "Task 1: Build the digest")
        git(self.repo, "switch", "--quiet", "main")
        state = initial_state("sample", 13, stages)
        state["roadmap_stage"] = "2"
        state["pr"] = PrRef(repo="sample", base="main", head="stage-2")
        return self.pending(self.graph.invoke(state, CONFIG))

    def check_again(self) -> dict[str, Any]:
        return self.send(GateAnswer())

    def send(self, answer: GateAnswer) -> dict[str, Any]:
        resume = answer.model_dump(mode="json")
        return self.pending(self.graph.invoke(Command(resume=resume), CONFIG))

    def merge(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Click Merge on the step's offered merge (S38)."""
        (action,) = [a for a in payload["actions"] if a["kind"] == "merge"]
        return self.send(GateAnswer(actions=[ActionAnswer(action_id=action["id"], approved=True)]))

    def sha(self, ref: str) -> str:
        return git(self.repo, "rev-parse", ref).stdout.strip()


def test_an_unmerged_stage_keeps_waiting(tmp_path: Path) -> None:
    rig = MergeRig(tmp_path)
    payload = rig.at_step_13()
    assert payload["gate"] == "step:13"
    (blocker,) = payload["blockers"]
    assert blocker["kind"] == "waiting_external" and blocker["ref"] == "merged"
    assert blocker["summary"] == "Merge stage-2 into main here, or with git and then Check again."
    again = rig.check_again()
    assert again["gate"] == "step:13"
    assert rig.values()["merges"] == {}


def test_a_merge_is_recorded_and_the_next_stage_comes_up(tmp_path: Path) -> None:
    rig = MergeRig(tmp_path)
    rig.at_step_13()
    git(rig.repo, "merge", "--quiet", "--no-ff", "-m", "Merge stage-2", "stage-2")
    merge = git(rig.repo, "rev-parse", "main").stdout.strip()
    payload = rig.check_again()
    values = rig.values()
    assert values["merges"] == {"2": merge}
    assert payload["gate"] == "before:stage:3"
    assert values["at_gate"] == "before:stage:3" or values["step"] == 9


def test_a_fast_forward_merge_of_a_stage_with_no_threads_is_recorded(tmp_path: Path) -> None:
    """The stand-in found nothing, so no thread names the PR: the stage's own run commits do."""
    from dogg.models import DocAnchor, ExecutorRun, TaskSpec

    rig = MergeRig(tmp_path)
    git(rig.repo, "switch", "--quiet", "-c", "stage-2")
    (rig.repo / "digest.txt").write_text("digest\n")
    git(rig.repo, "add", "digest.txt")
    git(rig.repo, "commit", "--quiet", "-m", "Task 1: Build the digest")
    git(rig.repo, "switch", "--quiet", "main")
    head = git(rig.repo, "rev-parse", "stage-2").stdout.strip()
    run = ExecutorRun(
        id="run-1",
        executor="replay",
        provider="replay",
        task=TaskSpec(
            project_id="sample",
            stage="2",
            task_ref="Task 1",
            prompt="Build it.",
            plan_ref=DocAnchor(path="plan.md", branch="main"),
            branch="stage-2",
            base="main",
        ),
        worktree=tmp_path / "wt",
        status="succeeded",
        head_sha=head,
    )
    state = initial_state("sample", 13, STAGES)
    state["roadmap_stage"] = "2"
    state["pr"] = PrRef(repo="sample", base="main", head="stage-2")
    state["runs"] = {run.id: run.model_dump(mode="json")}
    assert rig.pending(rig.graph.invoke(state, CONFIG))["gate"] == "step:13"
    git(rig.repo, "merge", "--quiet", "--ff-only", "stage-2")
    payload = rig.check_again()
    assert rig.values()["merges"] == {"2": head}
    assert payload["gate"] == "before:stage:3"


def test_an_older_fast_forward_is_the_stage_head(tmp_path: Path) -> None:
    """Fast-forwarded, then more work on the base before Check again: the merge is the head."""
    from dogg.graph.build import merge_commit

    repo = MergeRig(tmp_path).repo
    git(repo, "switch", "--quiet", "-c", "stage-2")
    (repo / "digest.txt").write_text("digest\n")
    git(repo, "add", "digest.txt")
    git(repo, "commit", "--quiet", "-m", "Task 1")
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "switch", "--quiet", "main")
    git(repo, "merge", "--quiet", "--ff-only", "stage-2")
    (repo / "later.txt").write_text("later\n")
    git(repo, "add", "later.txt")
    git(repo, "commit", "--quiet", "-m", "Later work")
    assert merge_commit(repo, head, "main") == head


def test_a_stage_the_roadmap_gained_meanwhile_comes_next(tmp_path: Path) -> None:
    """The stored stage list predates stage 3; the roadmap has it, so it is not skipped."""
    rig = MergeRig(tmp_path)
    rig.at_step_13(stages=["0", "1", "2"])
    git(rig.repo, "merge", "--quiet", "--no-ff", "-m", "Merge stage-2", "stage-2")
    payload = rig.check_again()
    assert payload["gate"] == "before:stage:3"
    assert "3" in rig.values()["stages"]


def test_the_merge_button_merges_the_stage_in_the_users_checkout(tmp_path: Path) -> None:
    """S38: the click is the user's merge, made where they would make it, and recorded."""
    rig = MergeRig(tmp_path)
    payload = rig.at_step_13()
    head, base = rig.sha("stage-2"), rig.sha("main")
    (action,) = payload["actions"]
    assert action["kind"] == "merge"
    assert action["preview"] == f"git merge --no-ff stage-2 into main ({head[:7]} into {base[:7]})"
    after = rig.merge(payload)
    merge = rig.sha("main")
    assert git(rig.repo, "rev-parse", "main^1", "main^2").stdout.split() == [base, head]
    assert (rig.repo / "digest.txt").read_text() == "digest\n"  # the checkout moved with main
    assert git(rig.repo, "status", "--porcelain", "--untracked-files=no").stdout == ""
    assert rig.values()["merges"] == {"2": merge}
    assert after["gate"] == "before:stage:3"


def test_the_merge_button_moves_a_base_no_checkout_holds(tmp_path: Path) -> None:
    rig = MergeRig(tmp_path)
    payload = rig.at_step_13()
    git(rig.repo, "switch", "--quiet", "--detach", "main")
    head, base = rig.sha("stage-2"), rig.sha("main")
    rig.merge(payload)
    assert git(rig.repo, "rev-parse", "main^1", "main^2").stdout.split() == [base, head]
    assert rig.sha("HEAD") == base  # the user's detached checkout is left where it was
    assert not (rig.repo / "digest.txt").exists()
    assert rig.values()["merges"] == {"2": rig.sha("main")}


def test_a_dirty_checkout_refuses_the_merge(tmp_path: Path) -> None:
    rig = MergeRig(tmp_path)
    payload = rig.at_step_13()
    base = rig.sha("main")
    tracked = git(rig.repo, "ls-files").stdout.split()[0]
    (rig.repo / tracked).write_text("edited by hand\n")
    after = rig.merge(payload)
    assert any("uncommitted changes" in e for e in after["errors"])
    assert rig.sha("main") == base
    assert (rig.repo / tracked).read_text() == "edited by hand\n"
    assert after["gate"] == "step:13" and rig.values()["merges"] == {}


def test_a_conflict_leaves_nothing_behind(tmp_path: Path) -> None:
    rig = MergeRig(tmp_path)
    payload = rig.at_step_13()
    (rig.repo / "digest.txt").write_text("a different digest\n")
    git(rig.repo, "add", "digest.txt")
    git(rig.repo, "commit", "--quiet", "-m", "Digest on main")
    # Main moved, so the offered merge is stale; the new one conflicts.
    stale = rig.merge(payload)
    assert any("moved since the merge was offered" in e for e in stale["errors"])
    base = rig.sha("main")
    after = rig.merge(stale)
    assert any("does not merge cleanly" in e and "digest.txt" in e for e in after["errors"])
    assert rig.sha("main") == base
    assert git(rig.repo, "status", "--porcelain", "--untracked-files=no").stdout == ""
    assert not (rig.repo / ".git" / "MERGE_HEAD").exists()
    assert rig.values()["merges"] == {}


def test_a_conflict_without_a_checkout_moves_nothing(tmp_path: Path) -> None:
    rig = MergeRig(tmp_path)
    rig.at_step_13()
    (rig.repo / "digest.txt").write_text("a different digest\n")
    git(rig.repo, "add", "digest.txt")
    git(rig.repo, "commit", "--quiet", "-m", "Digest on main")
    payload = rig.check_again()
    git(rig.repo, "switch", "--quiet", "--detach", "main")
    base = rig.sha("main")
    after = rig.merge(payload)
    assert any("does not merge cleanly" in e for e in after["errors"])
    assert rig.sha("main") == base


def test_no_merge_is_offered_when_the_branch_has_nothing_new(tmp_path: Path) -> None:
    rig = MergeRig(tmp_path)
    git(rig.repo, "branch", "stage-2")
    state = initial_state("sample", 13, STAGES)
    state["roadmap_stage"] = "2"
    state["pr"] = PrRef(repo="sample", base="main", head="stage-2")
    payload = rig.pending(rig.graph.invoke(state, CONFIG))
    assert payload["actions"] == []
    assert (
        payload["blockers"][0]["summary"] == "Merge stage-2 into main with git, then Check again."
    )


def test_a_no_commit_merge_option_still_commits_the_merge(tmp_path: Path) -> None:
    """A repo that sets `--no-commit` for its base: the button's merge is still committed."""
    rig = MergeRig(tmp_path)
    payload = rig.at_step_13()
    git(rig.repo, "config", "branch.main.mergeOptions", "--no-commit --squash")
    head, base = rig.sha("stage-2"), rig.sha("main")
    after = rig.merge(payload)
    assert git(rig.repo, "rev-parse", "main^1", "main^2").stdout.split() == [base, head]
    assert not (rig.repo / ".git" / "MERGE_HEAD").exists()
    assert rig.values()["merges"] == {"2": rig.sha("main")}
    assert after["gate"] == "before:stage:3"


def test_an_ignored_file_in_the_checkout_is_not_overwritten(tmp_path: Path) -> None:
    """The stage adds a file the user's checkout has, ignored: the merge refuses it."""
    rig = MergeRig(tmp_path)
    payload = rig.at_step_13()
    exclude = rig.repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("digest.txt\n")
    (rig.repo / "digest.txt").write_text("mine, never committed\n")
    base = rig.sha("main")
    after = rig.merge(payload)
    assert any("where digest.txt is an ignored file" in e for e in after["errors"])
    assert (rig.repo / "digest.txt").read_text() == "mine, never committed\n"
    assert rig.sha("main") == base and rig.values()["merges"] == {}


def test_a_stage_that_moves_while_merging_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base and the stage tip are checked in one ref transaction, so a stage commit made
    after the click's check still refuses the merge."""
    import dogg.graph.build as building

    rig = MergeRig(tmp_path)
    rig.at_step_13()
    git(rig.repo, "switch", "--quiet", "--detach", "main")
    head, base = rig.sha("stage-2"), rig.sha("main")
    from dogg.gitops import checked_out_at as real

    calls = []

    def moving(repo: Path, branch: str) -> Path | None:
        calls.append(branch)
        if len(calls) == 2:  # just before the ref moves: someone commits to the stage
            late = git(repo, "commit-tree", "-p", head, "-m", "late", f"{head}^{{tree}}")
            git(repo, "update-ref", "refs/heads/stage-2", late.stdout.strip())
        return real(repo, branch)

    monkeypatch.setattr(building, "checked_out_at", moving)
    with pytest.raises(building.BuildError, match="moved while merging"):
        building.merge_stage(rig.repo, "2", "main", head, base)
    assert rig.sha("main") == base


def test_a_git_failure_in_the_merge_is_reported_and_the_merge_stays_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dogg.graph.build as building
    from dogg.gitops import GitError

    rig = MergeRig(tmp_path)
    payload = rig.at_step_13()

    def failing(*args: Any) -> str:
        raise GitError("git commit-tree failed: Author identity unknown")

    monkeypatch.setattr(building, "merge_stage", failing)
    after = rig.merge(payload)
    assert any("Author identity unknown" in e for e in after["errors"])
    assert [a["kind"] for a in after["actions"]] == ["merge"]
    assert rig.values()["merges"] == {}


def test_a_rename_onto_an_ignored_file_is_refused(tmp_path: Path) -> None:
    rig = MergeRig(tmp_path)
    git(rig.repo, "switch", "--quiet", "-c", "stage-2")
    tracked = git(rig.repo, "ls-files").stdout.split()[0]
    git(rig.repo, "mv", tracked, "renamed.txt")
    git(rig.repo, "commit", "--quiet", "-m", "Rename it")
    git(rig.repo, "switch", "--quiet", "main")
    state = initial_state("sample", 13, STAGES)
    state["roadmap_stage"] = "2"
    state["pr"] = PrRef(repo="sample", base="main", head="stage-2")
    payload = rig.pending(rig.graph.invoke(state, CONFIG))
    (rig.repo / ".git" / "info").mkdir(exist_ok=True)
    (rig.repo / ".git" / "info" / "exclude").write_text("renamed.txt\n")
    (rig.repo / "renamed.txt").write_text("mine, never committed\n")
    after = rig.merge(payload)
    assert any("where renamed.txt is an ignored file" in e for e in after["errors"])
    assert (rig.repo / "renamed.txt").read_text() == "mine, never committed\n"


def test_an_unfinished_merge_of_the_users_is_left_alone(tmp_path: Path) -> None:
    rig = MergeRig(tmp_path)
    payload = rig.at_step_13()
    git(rig.repo, "switch", "--quiet", "-c", "other")
    git(rig.repo, "commit", "--quiet", "--allow-empty", "-m", "Other work")
    git(rig.repo, "switch", "--quiet", "main")
    git(rig.repo, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "other")
    assert (rig.repo / ".git" / "MERGE_HEAD").exists()
    after = rig.merge(payload)
    assert any("in the middle of a merge" in e for e in after["errors"])
    assert (rig.repo / ".git" / "MERGE_HEAD").exists()


def test_a_base_commit_made_during_the_merge_survives_the_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base gains a commit just before `git merge` runs: the merge is refused, and only
    the merge commit is undone, never the user's commit."""
    import dogg.graph.build as building
    from dogg.gitops import git as real_git

    rig = MergeRig(tmp_path)
    rig.at_step_13()
    head, base = rig.sha("stage-2"), rig.sha("main")

    def racing(repo: Path, *args: str, **kwargs: Any) -> Any:
        if args[:1] == ("merge",) and "--no-ff" in args:
            (rig.repo / "mine.txt").write_text("mine\n")
            real_git(rig.repo, "add", "mine.txt")
            real_git(rig.repo, "commit", "--quiet", "-m", "My own commit")
        return real_git(repo, *args, **kwargs)

    monkeypatch.setattr(building, "git", racing)
    with pytest.raises(building.BuildError, match="moved while merging"):
        building.merge_stage(rig.repo, "2", "main", head, base)
    assert git(rig.repo, "log", "-1", "--format=%s", "main").stdout.strip() == "My own commit"
    assert (rig.repo / "mine.txt").read_text() == "mine\n"
    assert not (rig.repo / "digest.txt").exists()


@pytest.mark.parametrize(
    ("adds", "ignored", "local"),
    [
        ("data/item", "data", "data"),  # an ignored file where the stage needs a directory
        ("cache", "cache/", "cache/local.bin"),  # ignored files where the stage adds a file
    ],
)
def test_an_ignored_path_in_the_way_is_refused(
    tmp_path: Path, adds: str, ignored: str, local: str
) -> None:
    rig = MergeRig(tmp_path)
    git(rig.repo, "switch", "--quiet", "-c", "stage-2")
    (rig.repo / adds).parent.mkdir(parents=True, exist_ok=True)
    (rig.repo / adds).write_text("the stage's\n")
    git(rig.repo, "add", adds)
    git(rig.repo, "commit", "--quiet", "-m", "Add it")
    git(rig.repo, "switch", "--quiet", "main")
    state = initial_state("sample", 13, STAGES)
    state["roadmap_stage"] = "2"
    state["pr"] = PrRef(repo="sample", base="main", head="stage-2")
    payload = rig.pending(rig.graph.invoke(state, CONFIG))
    (rig.repo / ".git" / "info").mkdir(exist_ok=True)
    (rig.repo / ".git" / "info" / "exclude").write_text(f"{ignored}\n")
    (rig.repo / local).parent.mkdir(parents=True, exist_ok=True)
    (rig.repo / local).write_text("mine, never committed\n")
    base = rig.sha("main")
    after = rig.merge(payload)
    assert any(f"where {local} is an ignored file" in e for e in after["errors"])
    assert (rig.repo / local).read_text() == "mine, never committed\n"
    assert rig.sha("main") == base


def test_ignored_files_elsewhere_dont_block_the_merge(tmp_path: Path) -> None:
    """An ignored file beside what the stage adds, in the same directory, is no collision."""
    rig = MergeRig(tmp_path)
    git(rig.repo, "switch", "--quiet", "-c", "stage-2")
    (rig.repo / "pkg").mkdir()
    (rig.repo / "pkg" / "mod.py").write_text("x = 1\n")
    git(rig.repo, "add", "pkg/mod.py")
    git(rig.repo, "commit", "--quiet", "-m", "Add it")
    git(rig.repo, "switch", "--quiet", "main")
    state = initial_state("sample", 13, STAGES)
    state["roadmap_stage"] = "2"
    state["pr"] = PrRef(repo="sample", base="main", head="stage-2")
    payload = rig.pending(rig.graph.invoke(state, CONFIG))
    (rig.repo / ".git" / "info").mkdir(exist_ok=True)
    (rig.repo / ".git" / "info" / "exclude").write_text("*.pyc\n")
    (rig.repo / "pkg").mkdir(exist_ok=True)
    (rig.repo / "pkg" / "other.pyc").write_text("cache\n")
    after = rig.merge(payload)
    assert after["errors"] == []
    assert (rig.repo / "pkg" / "other.pyc").exists()
    assert rig.values()["merges"] == {"2": rig.sha("main")}


def test_a_directory_rename_on_the_base_cant_overwrite_an_ignored_file(tmp_path: Path) -> None:
    """The base renamed old/ to new/ after the stage added old/item, so git would write
    new/item: the check reads the merge's result, not the stage's own paths."""
    rig = MergeRig(tmp_path)
    (rig.repo / "old").mkdir()
    (rig.repo / "old" / "a.txt").write_text("a\n")
    (rig.repo / "old" / "b.txt").write_text("b\n")
    git(rig.repo, "add", "old")
    git(rig.repo, "commit", "--quiet", "-m", "Add old/")
    git(rig.repo, "switch", "--quiet", "-c", "stage-2")
    (rig.repo / "old" / "item").write_text("the stage's\n")
    git(rig.repo, "add", "old/item")
    git(rig.repo, "commit", "--quiet", "-m", "Add old/item")
    git(rig.repo, "switch", "--quiet", "main")
    git(rig.repo, "mv", "old", "new")
    git(rig.repo, "commit", "--quiet", "-m", "Rename old/ to new/")
    state = initial_state("sample", 13, STAGES)
    state["roadmap_stage"] = "2"
    state["pr"] = PrRef(repo="sample", base="main", head="stage-2")
    payload = rig.pending(rig.graph.invoke(state, CONFIG))
    (rig.repo / ".git" / "info").mkdir(exist_ok=True)
    (rig.repo / ".git" / "info" / "exclude").write_text("new/item\n")
    (rig.repo / "new" / "item").write_text("mine, never committed\n")
    base = rig.sha("main")
    after = rig.merge(payload)
    assert after["errors"], "the merge went ahead over an ignored file"
    assert (rig.repo / "new" / "item").read_text() == "mine, never committed\n"
    assert rig.sha("main") == base
