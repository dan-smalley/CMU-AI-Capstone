"""Discussions (spec §3.7)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class DiscussionMessage(BaseModel):
    role: Literal["user", "agent"]
    text: str
    at: datetime
    revised: bool = False


class Discussion(BaseModel):
    """One item's discussion. `summary` is the agent's latest one-paragraph summary, which the
    answer preview offers for the user to edit (S10). For a thread, `proposal` is the revised
    proposal and `base` the hash of the one it replaced: the revision stands only while the
    graph still holds that one, so a re-triage after a new comment supersedes it."""

    id: str
    subject: str
    agent: Literal["decision", "triage"]
    backend: str
    backend_session: str | None = None
    messages: list[DiscussionMessage] = Field(default_factory=list)
    summary: str | None = None
    proposal: dict[str, Any] | None = None
    base: str | None = None
    reply_summary: str | None = None  # the summary as answered, for the thread's reply (S10)
    flags: list[str] = Field(default_factory=list)  # S17 flags found in any turn so far


def discussion_id(kind: Literal["decision", "thread"], subject: str) -> str:
    """One discussion per item."""
    return f"{kind}:{subject}"
