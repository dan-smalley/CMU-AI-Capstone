"""Doc discovery, the stage table and step inference (spec §7.1, §2.2)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from markdown_it import MarkdownIt

from dogg.conventions.lifecycle import read_lifecycle
from dogg.gitops import (
    current_branch,
    default_branch,
    git,
    list_branches,
    list_files_at,
    read_file_at,
    resolve_ref,
    rev_parse,
)
from dogg.models import DocRef
from dogg.models.projects import DocKind

BRANCH_PATTERNS = ("docs/*", "planning/*")

# Kind -> (step, default patterns), from spec §2.2. README and CLAUDE count only with a stage table.
DOC_KINDS: dict[str, tuple[int, tuple[str, ...]]] = {
    "idea": (1, ("docs/idea.md",)),
    "research": (2, ("reports/*.md", "research_notes/**/*.md", "research/*.md")),
    "architecture": (3, ("architecture/**/*.md", "*-architecture-research.md")),
    "naming": (4, ("docs/naming.md",)),
    "design_reference": (5, ("*-design-reference.md", "*.mmd")),
    "plan": (6, ("*-implementation-plan.md",)),
    "proposal": (6, ("*-proposal.md",)),
    "spec": (7, ("spec/**/*.md", "*-spec.md", "docs/superpowers/specs/*-design.md")),
    "roadmap": (8, ("README.md", "CLAUDE.md")),
    "stage_plan": (8, ("docs/superpowers/plans/*.md",)),
}
_NEEDS_STAGE_TABLE = {"README.md", "CLAUDE.md"}
_STAGE_ROW = re.compile(r"^(?:stage|phase)?\s*(\d+)\b\s*(.*)$", re.IGNORECASE)


class DiscoveryError(Exception):
    """The project's doc mapping is wrong. The message is for the user."""


@dataclass(frozen=True)
class StageRow:
    id: str
    name: str


@dataclass
class Discovery:
    docs: list[DocRef] = field(default_factory=list)
    stages: list[StageRow] = field(default_factory=list)
    step: int = 1  # inferred; the user confirms it


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    out = ""
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out += r"(?:[^/]+/)*"
            index += 3
        elif pattern[index] == "*":
            out += r"[^/]*"
            index += 1
        elif pattern[index] == "?":
            out += r"[^/]"
            index += 1
        else:
            out += re.escape(pattern[index])
            index += 1
    # A wildcard pattern with no directory matches at any depth, as in .gitignore.
    prefix = r"(?:[^/]+/)*" if "/" not in pattern and "*" in pattern else ""
    return re.compile(prefix + out + r"\Z")


def _kind_table(
    overrides: Mapping[str, list[str]],
) -> list[tuple[str, int, list[re.Pattern[str]], bool]]:
    table: list[tuple[str, int, list[re.Pattern[str]], bool]] = []
    for kind, patterns in overrides.items():
        if kind not in DOC_KINDS:
            raise DiscoveryError(
                f"[project.docs] has unknown kind {kind!r}; kinds are {', '.join(DOC_KINDS)}"
            )
        table.append((kind, DOC_KINDS[kind][0], [_glob_to_regex(p) for p in patterns], True))
    for kind, (step, defaults) in DOC_KINDS.items():
        if kind not in overrides:
            table.append((kind, step, [_glob_to_regex(p) for p in defaults], False))
    return table


def _classify(
    path: str, table: list[tuple[str, int, list[re.Pattern[str]], bool]]
) -> tuple[str, int, bool] | None:
    for kind, step, patterns, overridden in table:
        if any(p.match(path) for p in patterns):
            return kind, step, overridden
    return None


def parse_stage_table(text: str) -> list[StageRow]:
    """Stage IDs from the first table whose first column is headed Stage or Phase."""
    tokens = MarkdownIt("commonmark").enable("table").parse(text)
    for index, token in enumerate(tokens):
        if token.type != "thead_open":
            continue
        first = tokens[index + 3].content.strip().casefold()
        if first not in {"stage", "phase"}:
            continue
        rows: list[StageRow] = []
        at = index
        while tokens[at].type != "table_close":
            if tokens[at].type == "tbody_open":
                at += 1
                while tokens[at].type != "tbody_close":
                    if tokens[at].type == "tr_open":
                        match = _STAGE_ROW.match(tokens[at + 2].content.strip())
                        if match:
                            rows.append(StageRow(match[1], match[2].strip()))
                    at += 1
                break
            at += 1
        if rows:
            return rows
    return []


def _last_touch(repo: Path, ref: str, path: str) -> int:
    output = git(repo, "log", "-1", "--format=%ct", ref, "--", path).stdout.strip()
    return int(output) if output else 0


def _choose_branch(repo: Path, path: str, default: str, branches: Iterable[str]) -> str:
    """The branch a doc lives on: the most recent one whose copy differs from the default's."""
    base = read_file_at(repo, resolve_ref(repo, default), path) if default in branches else None
    differing = [
        (_last_touch(repo, resolve_ref(repo, b), path), b)
        for b in branches
        if b != default
        and (text := read_file_at(repo, resolve_ref(repo, b), path)) is not None
        and text != base
    ]
    if differing:
        return max(differing)[1]
    return default if base is not None else next(iter(branches))


def _retired(
    repo: Path,
    live_paths: set[str],
    table: list[tuple[str, int, list[re.Pattern[str]], bool]],
) -> list[DocRef]:
    """Docs deleted on purpose stay readable from history (spec §7.1). A rename is not deleted."""
    # Unquoted, so a path such as `reports/café.md` comes back as itself.
    log = git(
        repo, "-c", "core.quotePath=false", "log", "--all", "--diff-filter=D", "--find-renames",
        "--name-only", "--format=commit %H",
    ).stdout  # fmt: skip
    retired: dict[str, DocRef] = {}
    sha = ""
    for line in log.splitlines():
        if line.startswith("commit "):
            sha = line.removeprefix("commit ")
        elif line and line not in live_paths and line not in retired:
            found = _classify(line, table)
            if found is None:
                continue
            if line in _NEEDS_STAGE_TABLE and not found[2]:
                # A README or CLAUDE file counts only if its last version had a stage table.
                last = read_file_at(repo, f"{sha}^", line) or ""
                if not parse_stage_table(last):
                    continue
            kind, step, _ = found
            contains = git(
                repo, "branch", "-a", "--format=%(refname:short)", "--contains", sha
            ).stdout
            branch = (
                contains.splitlines()[0].removeprefix("origin/") if contains.strip() else "HEAD"
            )
            retired[line] = DocRef(
                path=line,
                branch=branch,
                commit=rev_parse(repo, f"{sha}^"),
                step=step,
                kind=_as_kind(kind),
                lifecycle="retired",
            )
    return list(retired.values())


def _as_kind(kind: str) -> DocKind:
    return DocRef.model_validate({"path": "x", "branch": "x", "step": 1, "kind": kind}).kind


def candidate_branches(repo: Path, extra_branches: Iterable[str] = ()) -> list[str]:
    """The branches §7.1 reads docs from: the default, `docs/*` and `planning/*`, the current
    branch and any configured extras that exist."""
    wanted = {default_branch(repo), *list_branches(repo, BRANCH_PATTERNS)}
    current = current_branch(repo)
    if current:
        wanted.add(current)
    known = set(list_branches(repo))
    wanted.update(b for b in extra_branches if b in known)
    return sorted(wanted & known)


def discover(
    repo: Path,
    *,
    overrides: Mapping[str, list[str]] | None = None,
    extra_branches: Iterable[str] = (),
) -> Discovery:
    """Find a project's docs on every branch in §7.1 and infer its step."""
    table = _kind_table(overrides or {})
    default = default_branch(repo)
    branches = candidate_branches(repo, extra_branches)

    found: dict[str, tuple[str, int, bool, list[str]]] = {}
    for branch in branches:
        for path in list_files_at(repo, resolve_ref(repo, branch)):
            match = _classify(path, table)
            if match is None:
                continue
            kind, step, overridden = match
            found.setdefault(path, (kind, step, overridden, []))[3].append(branch)

    result = Discovery()
    for path, (kind, step, overridden, on_branches) in sorted(found.items()):
        branch = _choose_branch(repo, path, default, on_branches)
        # One commit for the text, the lifecycle and the DocRef, even if the branch moves meanwhile.
        ref = rev_parse(repo, resolve_ref(repo, branch))
        text = read_file_at(repo, ref, path) or ""
        stages = parse_stage_table(text) if path.endswith(".md") else []
        if path in _NEEDS_STAGE_TABLE and not overridden and not stages:
            continue
        lifecycle = read_lifecycle(repo, ref, path, text)
        # A retired roadmap's stages are history, not the plan.
        live_table = stages and lifecycle.state != "retired"
        if kind in {"roadmap", "spec"} and live_table and not result.stages:
            result.stages = stages
        result.docs.append(
            DocRef(
                path=path,
                branch=branch,
                commit=ref,
                step=step,
                kind=_as_kind(kind),
                lifecycle=lifecycle.state,
                superseded_by=lifecycle.superseded_by,
            )
        )
    result.docs.extend(_retired(repo, set(found), table))
    live = [doc.step for doc in result.docs if doc.lifecycle != "retired"]
    # A stage table in the spec is a step 8 artifact too, though its doc is step 7 (§2.2).
    if result.stages:
        live.append(DOC_KINDS["roadmap"][0])
    result.step = max(live, default=1)
    return result
