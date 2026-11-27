"""Supporting types the spec uses without spelling out (spec §3.8)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

Step = Annotated[int, Field(ge=1, le=13)]
"""A workflow step, 1 to 13 (spec §2.2)."""


class DocAnchor(BaseModel):
    """A place in a doc: the file, the branch and commit it was read from, and a heading or line."""

    path: str
    branch: str
    commit: str | None = None
    heading: str | None = None
    line: int | None = None


class PrRef(BaseModel):
    """A pull request, or a local run standing in for one."""

    repo: str
    number: int | None = None
    local_run: str | None = None
    base: str
    head: str


class ThreadComment(BaseModel):
    author: str
    body: str
    created_at: datetime
    url: str | None = None


class RetrievedPassage(BaseModel):
    doc: str
    anchor: DocAnchor
    text: str
    score: float


class ProjectSources(BaseModel):
    """Where a project's review threads come from and how its stages are built (spec §11)."""

    threads: Literal["standin", "recorded"]  # live GitHub threads are Future (S15)
    reviewers: dict[str, list[str]] = Field(default_factory=dict)  # base branch -> logins (§7.7)
    build_mode: Literal["tasks", "stage"] = "tasks"  # S8
    resolve_after_reply: bool = True  # S12
