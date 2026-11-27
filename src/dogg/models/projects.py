"""Projects and documents (spec §3.1)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from dogg.models.common import ProjectSources, Step

DocKind = Literal[
    "idea",
    "research",
    "architecture",
    "naming",
    "design_reference",
    "plan",
    "proposal",
    "spec",
    "handoff",
    "roadmap",
    "stage_plan",
    "other",
]


class RepoRef(BaseModel):
    path: Path
    default_branch: str


class DocRef(BaseModel):
    path: str
    branch: str
    commit: str | None = None
    step: Step
    kind: DocKind
    lifecycle: Literal["draft", "agreed", "superseded", "retired"] = "draft"
    superseded_by: str | None = None


class Project(BaseModel):
    id: str
    repo: RepoRef
    step: Step
    roadmap_stage: str | None = None
    docs: list[DocRef]
    sources: ProjectSources
