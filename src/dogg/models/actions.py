"""Outward actions awaiting approval (spec §4.4, §6.5)."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

ActionKind = Literal[
    "reply", "issue", "resolve", "start_task", "push", "mark_step_done", "ack_boundary", "merge"
]


def action_key(kind: ActionKind, subject: str, content: str) -> str:
    """The idempotency key `<kind>:<thread or decision id>:<content hash>` (spec §4.4)."""
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    return f"{kind}:{subject}:{digest}"


class Action(BaseModel):
    id: str  # the idempotency key, see action_key()
    kind: ActionKind
    gate: str
    subject: str  # thread ID, decision ID, run ID, branch or step
    preview: str  # the dry-run output: a diff, an issue body, a reply body, a command line
    created_at: datetime
