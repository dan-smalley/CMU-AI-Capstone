"""Doc discovery, the stage table and doc lifecycle (spec §7.1, §2.2, S26)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from dogg.conventions.discovery import DiscoveryError, discover, parse_stage_table
from dogg.conventions.lifecycle import content_hash, find_status, read_lifecycle
from dogg.gitops import commit_all, ensure_worktree, git, read_file_at, remove_worktree
from tests.support import clone_sample

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE = REPO_ROOT / "fixtures" / "repos" / "sample.bundle"
TRUTH = json.loads((REPO_ROOT / "fixtures" / "decisions" / "sample.json").read_text())
PLANNING = TRUTH["branch"]


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    """A plain clone: only `main` is local, and the planning branch is origin's."""
    path = tmp_path / "sample"
    subprocess.run(["git", "clone", "--quiet", str(BUNDLE), str(path)], check=True)
    return path


@pytest.fixture
def tracked(tmp_path: Path) -> Path:
    """A clone with the planning branch local too, so the tests can commit to it."""
    return clone_sample(tmp_path / "sample")


def _commit(repo: Path, tmp_path: Path, path: str, text: str, subject: str) -> None:
    """Commit `text` to `path` on the planning branch, as a writer would."""
    worktree = ensure_worktree(repo, tmp_path / "seed", "p", "seed", PLANNING)
    target = worktree / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="")
    commit_all(worktree, [path], subject, allow_empty=True)
    remove_worktree(repo, worktree)


def _with_status(text: str, line: str) -> str:
    assert text, "the doc to approve is missing"
    title, _, body = text.partition("\n\n")
    return f"{title}\n\n{line}\n\n{body}"


# --- Discovery ---


def test_discovery_finds_every_doc(sample: Path) -> None:
    found = discover(sample)
    docs = {d.path: d for d in found.docs}
    expected = {
        "docs/idea.md": (1, "idea", "main"),
        "reports/prior-art.md": (2, "research", "main"),
        "architecture/feasibility.md": (3, "architecture", "main"),
        "docs/naming.md": (4, "naming", "main"),
        "trailpost-design-reference.md": (5, "design_reference", PLANNING),
        "trailpost-implementation-plan.md": (6, "plan", PLANNING),
        "spec/README.md": (7, "spec", PLANNING),
        "README.md": (8, "roadmap", PLANNING),
        "docs/superpowers/plans/stage-0.md": (8, "stage_plan", PLANNING),
        "docs/superpowers/plans/stage-1.md": (8, "stage_plan", PLANNING),
        "docs/superpowers/plans/stage-2.md": (8, "stage_plan", PLANNING),
        "trailpost-proposal.md": (6, "proposal", "main"),
    }
    assert set(docs) == set(expected)
    for path, (step, kind, branch) in expected.items():
        assert (docs[path].step, docs[path].kind, docs[path].branch) == (step, kind, branch), path


def test_discovery_retired_doc_points_at_its_last_version(sample: Path) -> None:
    doc = next(d for d in discover(sample).docs if d.lifecycle == "retired")
    assert doc.path == TRUTH["retired"][0]
    assert doc.commit is not None
    assert "early pitch" in (read_file_at(sample, doc.commit, doc.path) or "")


def test_discovery_infers_step_and_stages(sample: Path) -> None:
    found = discover(sample)
    assert found.step == TRUTH["built_at_step"]
    assert [s.id for s in found.stages] == TRUTH["stages"]
    assert found.stages[1].name == "Notices"


def test_discovery_with_this_repos_layout(tmp_path: Path) -> None:
    # A copy, because CI checks this repo out on a detached HEAD with no default branch to find.
    copy = tmp_path / "dogg-foo"
    shutil.copytree(REPO_ROOT / "spec", copy / "spec")
    shutil.copytree(REPO_ROOT / "docs" / "plans", copy / "docs" / "plans")
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", str(copy)], check=True)
    git(copy, "add", ".")
    git(copy, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "x")
    found = discover(copy, overrides={"stage_plan": ["docs/plans/stage-*.md"]})
    docs = {d.path: d for d in found.docs}
    assert docs["spec/README.md"].kind == "spec"
    assert docs["docs/plans/stage-0.md"].kind == "stage_plan"
    assert docs["docs/plans/stage-1.md"].kind == "stage_plan"
    assert [s.id for s in found.stages][:2] == ["0", "1"]
    assert found.step == 8


def test_stage_table_ignores_other_tables() -> None:
    text = (
        "| Option | R |\n|---|---|\n| (a) | x |\n\n| Phase | Scope |\n|---|---|\n| Phase 3 | y |\n"
    )
    assert [s.id for s in parse_stage_table(text)] == ["3"]


def test_unknown_doc_kind_is_an_error(sample: Path) -> None:
    with pytest.raises(DiscoveryError, match="unknown kind"):
        discover(sample, overrides={"nonsense": ["x.md"]})


def test_a_stage_table_in_the_spec_means_the_roadmap_step(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "spec").mkdir(parents=True)
    (repo / "spec/README.md").write_text("| Stage | Scope |\n|---|---|\n| 0 Skeleton | x |\n")
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", str(repo)], check=True)
    git(repo, "add", ".")
    git(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "x")
    found = discover(repo)
    assert [d.step for d in found.docs] == [7]
    assert found.step == 8


def test_a_retired_doc_with_a_non_ascii_path_keeps_its_name(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", str(repo)], check=True)
    ident = ("-c", "user.name=T", "-c", "user.email=t@example.com")
    (repo / "reports").mkdir()
    (repo / "reports" / "café.md").write_text("# Café notes\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, *ident, "commit", "--quiet", "-m", "Add notes")
    git(repo, "rm", "--quiet", "reports/café.md")
    git(repo, *ident, "commit", "--quiet", "--allow-empty", "-m", "Retire notes")
    retired = [d for d in discover(repo).docs if d.lifecycle == "retired"]
    assert [d.path for d in retired] == ["reports/café.md"]
    assert read_file_at(repo, retired[0].commit or "", "reports/café.md") == "# Café notes\n"


def test_a_doc_ref_names_the_commit_its_text_was_read_at(sample: Path) -> None:
    spec = next(d for d in discover(sample).docs if d.path == "spec/README.md")
    assert spec.commit == git(sample, "rev-parse", f"origin/{PLANNING}").stdout.strip()


def _repo_with(tmp_path: Path, files: dict[str, str], delete: tuple[str, ...] = ()) -> Path:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", str(repo)], check=True)
    ident = ("-c", "user.name=T", "-c", "user.email=t@example.com")
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    git(repo, "add", ".")
    git(repo, *ident, "commit", "--quiet", "-m", "Add")
    if delete:
        git(repo, "rm", "--quiet", *delete)
        git(repo, *ident, "commit", "--quiet", "-m", "Retire")
    return repo


STAGE_TABLE = "# Roadmap\n\n| Stage | Scope |\n|---|---|\n| 0 Skeleton | x |\n"


def test_a_deleted_readme_with_a_stage_table_is_a_retired_roadmap(tmp_path: Path) -> None:
    repo = _repo_with(
        tmp_path, {"README.md": STAGE_TABLE, "docs/idea.md": "# Idea\n"}, ("README.md",)
    )
    retired = [d for d in discover(repo).docs if d.lifecycle == "retired"]
    assert [(d.path, d.kind) for d in retired] == [("README.md", "roadmap")]


def test_a_deleted_plain_readme_is_not_a_doc(tmp_path: Path) -> None:
    repo = _repo_with(tmp_path, {"README.md": "# Hi\n", "docs/idea.md": "# Idea\n"}, ("README.md",))
    assert "README.md" not in {d.path for d in discover(repo).docs}


def test_a_retired_roadmap_gives_no_stages(tmp_path: Path) -> None:
    text = STAGE_TABLE.replace("# Roadmap\n\n", "# Roadmap\n\n**Status:** retired 2026-11-02\n\n")
    found = discover(_repo_with(tmp_path, {"README.md": text}))
    assert found.stages == []
    assert found.step == 1


# --- Lifecycle (S26) ---


def test_an_approved_doc_reads_as_agreed(tracked: Path, tmp_path: Path) -> None:
    path = "spec/README.md"
    text = _with_status(
        read_file_at(tracked, PLANNING, path) or "", "**Status:** agreed 2026-11-02"
    )
    _commit(tracked, tmp_path, path, text, f"Approve {path}")
    assert read_lifecycle(tracked, PLANNING, path, text).state == "agreed"
    assert next(d for d in discover(tracked).docs if d.path == path).lifecycle == "agreed"


def test_an_approved_doc_edited_after_approval_reads_as_draft(
    tracked: Path, tmp_path: Path
) -> None:
    path = "spec/README.md"
    approved = _with_status(
        read_file_at(tracked, PLANNING, path) or "", "**Status:** agreed 2026-11-02"
    )
    _commit(tracked, tmp_path, path, approved, f"Approve {path}")
    edited = approved.replace(
        "| S1 | Database | (a) SQLite | Before planning | |",
        "| S1 | Database | (a) SQLite | Before planning | (a) SQLite |",
    )
    assert edited != approved
    _commit(tracked, tmp_path, path, edited, "Fill in S1 by hand")
    # The line still says agreed; dogg.foo reads the doc as a draft (S26).
    assert find_status(edited) is not None
    assert read_lifecycle(tracked, PLANNING, path, edited).state == "draft"
    assert next(d for d in discover(tracked).docs if d.path == path).lifecycle == "draft"

    # Approving again on the same day changes no file, so that commit is empty.
    _commit(tracked, tmp_path, path, edited, f"Approve {path}")
    assert read_lifecycle(tracked, PLANNING, path, edited).state == "agreed"


def test_a_longer_path_is_not_this_docs_approval(tracked: Path, tmp_path: Path) -> None:
    path = "docs/superpowers/plans/stage-0.md"
    text = _with_status(
        read_file_at(tracked, PLANNING, path) or "", "**Status:** agreed 2026-11-02"
    )
    _commit(tracked, tmp_path, path, text, f"Approve {path}")
    _commit(tracked, tmp_path, "other.md", "x\n", f"Approve {path}.bak")
    assert read_lifecycle(tracked, PLANNING, path, text).state == "agreed"
    assert read_lifecycle(tracked, PLANNING, path, text + "more\n").state == "draft"


def test_an_agreed_line_with_no_approve_commit_reads_as_draft(
    tracked: Path, tmp_path: Path
) -> None:
    # A squash merge, a rename or a hand-typed line leaves no `Approve <path>` commit to compare.
    path = "spec/README.md"
    text = _with_status(
        read_file_at(tracked, PLANNING, path) or "", "**Status:** agreed 2026-11-02"
    )
    _commit(tracked, tmp_path, path, text, "Squashed docs PR (#3)")
    assert find_status(text) is not None
    assert read_lifecycle(tracked, PLANNING, path, text).state == "draft"
    assert read_lifecycle(tracked, PLANNING, path, text + "more\n").state == "draft"


def test_superseded_and_retired_lines(tracked: Path, tmp_path: Path) -> None:
    path = "trailpost-implementation-plan.md"
    text = _with_status(
        read_file_at(tracked, PLANNING, path) or "",
        "**Status:** superseded 2026-11-02 by spec/README.md",
    )
    _commit(tracked, tmp_path, path, text, f"Supersede {path}")
    doc = next(d for d in discover(tracked).docs if d.path == path)
    assert doc.lifecycle == "superseded"
    assert doc.superseded_by == "spec/README.md"
    retired = read_lifecycle(tracked, PLANNING, path, "**Status:** retired 2026-11-02\n\nBody\n")
    assert retired.state == "retired"


def test_the_status_line_does_not_count_toward_the_content_hash() -> None:
    body = "# T\n\nBody.\n"
    assert content_hash(_with_status(body, "**Status:** agreed 2026-11-02")) == content_hash(body)
    assert content_hash(body + "More.\n") != content_hash(body)
    crlf = "# T\r\n\r\nBody.\r\n"
    approved = "# T\r\n\r\n**Status:** agreed 2026-11-02\r\n\r\nBody.\r\n"
    assert content_hash(approved) == content_hash(crlf)


@pytest.mark.parametrize(
    "doc",
    [
        "# Title\n\n```markdown\n**Status:** agreed 2026-11-02\n```\n",
        "# Title\n\nSome text.\n\n**Status:** agreed 2026-11-02\n",
    ],
)
def test_a_status_line_further_down_is_only_an_example(doc: str) -> None:
    assert find_status(doc) is None


def test_a_status_line_under_the_title_is_found_with_any_line_endings() -> None:
    assert find_status("# T\n\n**Status:** agreed 2026-11-02\n") is not None
    assert find_status("# T\r\n\r\n**Status:** agreed 2026-11-02\r\n") is not None
    assert find_status("**Status:** retired 2026-11-02\n\nBody\n") is not None


def test_a_superseding_path_with_spaces_is_read_whole() -> None:
    from dogg.conventions.lifecycle import without_status_line

    text = "# T\n\n**Status:** superseded 2026-11-02 by docs/new spec.md\n\nBody.\n"
    match = find_status(text)
    assert match is not None
    assert match["by"] == "docs/new spec.md"
    assert without_status_line(text) == "# T\n\nBody.\n"
    # Trailing text on the line still belongs to the status line.
    noted = "# T\n\n**Status:** agreed 2026-11-02 (see notes)\n\nBody.\n"
    assert without_status_line(noted) == "# T\n\nBody.\n"
