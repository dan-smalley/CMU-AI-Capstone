"""Executor runs (spec §3.6)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from dogg.models.common import DocAnchor

ExecutorKind = Literal["replay", "claude"]  # S16, S25: Codex reviews, never executes


class TaskSpec(BaseModel):
    kind: Literal["build", "doc"] = "build"
    doc_path: str | None = None
    project_id: str
    stage: str
    task_ref: str
    prompt: str
    plan_ref: DocAnchor
    branch: str
    base: str


# The six §8.3 checks, and doc_scope: a doc run writing outside its doc (§8.4).
BoundaryCheck = Literal[
    "dependency", "ci_file", "secret", "network_call", "shell_call", "obfuscation", "doc_scope"
]


class BoundaryFinding(BaseModel):
    check: BoundaryCheck
    severity: Literal["block", "warn"]
    path: str
    line: int | None = None
    detail: str


class ExecutorRun(BaseModel):
    id: str
    executor: ExecutorKind
    provider: str
    task: TaskSpec
    worktree: Path
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    started_at: datetime | None = None
    finished_at: datetime | None = None
    head_sha: str | None = None
    boundary: list[BoundaryFinding] = Field(default_factory=list)
    summary: str | None = None  # the executor's last message
    report: dict[str, Any] | None = None  # a fix run's {fixed, notes} (S31)
    error: str | None = None  # why a failed run failed
