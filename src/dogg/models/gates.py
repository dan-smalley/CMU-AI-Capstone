"""Gates (spec §3.3)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

BlockerKind = Literal[
    "open_decision",
    "pending_approval",
    "unaddressed_thread",
    "pending_action",
    "waiting_external",
    "failed_run",  # an executor run failed or its merge conflicted; the stage stops (§4.5)
]
GateKind = Literal["decision", "approval", "review"]


class Blocker(BaseModel):
    kind: BlockerKind
    ref: str
    summary: str


class GateStatus(BaseModel):
    key: str
    kinds: set[GateKind]
    passed: bool
    blockers: list[Blocker]
    checked_at: datetime
