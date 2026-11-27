"""Review threads and triage (spec §3.4)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from dogg.models.common import PrRef, ThreadComment
from dogg.models.decisions import check_decision_id

Disposition = Literal["fix", "defer", "dismiss", "needs_you"]


HOUSE_FORMAT = "house_format"  # the error type of a §7.5 problem


class ReviewThread(BaseModel):
    id: str
    source: Literal["standin", "recorded"]  # live GitHub threads are Future (S15)
    pr: PrRef
    path: str | None = None
    line: int | None = None
    reviewer: str
    comments: list[ThreadComment]
    diff_hunk: str | None = None
    resolved: bool = False
    updated_at: datetime
    # The stand-in's: injection-like text in the diff it reviewed (S17). Left out of the JSON
    # when empty, so recorded threads and their replay keys are unchanged.
    input_flags: list[str] = Field(default_factory=list, exclude_if=lambda flags: not flags)
    # The stand-in's: the backend and model that reviewed, for people ("Codex, gpt-6.1-sol").
    # Agents are never shown it (`labelled_thread`), so their replay keys are unchanged.
    reviewed_by: str | None = Field(default=None, exclude_if=lambda by: by is None)


class PrState(BaseModel):
    """A PR's state (spec §6.2). With a local source the "PR" is the stage branch, merged once
    its head is an ancestor of the base."""

    state: Literal["open", "merged"]
    base: str
    head: str
    head_sha: str
    merged_at: datetime | None = None
    mergeable: bool | None = None


class IssueSummary(BaseModel):
    number: int
    title: str
    body: str
    url: str
    state: Literal["open", "closed"] = "open"


class CommitInfo(BaseModel):
    sha: str
    message: str
    committed_at: datetime
    paths: list[str]
    touches_thread: bool  # changes the thread's path within 10 lines of its line


class CommitsSinceReview(BaseModel):
    commits: list[CommitInfo]  # oldest first
    truncated: bool = False  # always false for a local source


# "feat: …", "fix(store): …", "[defer] …", "#12 …": a title is the outcome alone (§7.5).
_TITLE_PREFIX = re.compile(r"^(?:\[[^\]]*\]|#|[\w-]+(?:\([^)]*\))?!?:)")


def _house_format(message: str) -> PydanticCustomError:
    """A §7.5 problem. Its message is one of the fixed sentences above, never the draft's
    text, so the retry may quote it to the agent (S18)."""
    return PydanticCustomError(HOUSE_FORMAT, message.replace("{", "{{").replace("}", "}}"))


class IssueDraft(BaseModel):
    """A deferred issue (§7.5). A draft that breaks the format fails validation, so an agent's
    draft gets the one retry (S18) and a user's edit is refused."""

    title: str
    body: str

    @field_validator("title")
    @classmethod
    def _check_title(cls, value: str) -> str:
        title = value.strip()
        if not title:
            raise _house_format("an issue needs a title")
        if _TITLE_PREFIX.match(title):
            raise _house_format("an issue title has no prefix or labels")
        if title.endswith("."):
            raise _house_format("an issue title is an imperative outcome, not a sentence")
        return title

    @field_validator("body")
    @classmethod
    def _check_body(cls, value: str) -> str:
        from dogg.conventions.replies import check_issue_body  # conventions import models

        problems = check_issue_body(value)
        if problems:
            raise _house_format("the issue body breaks the house format: " + "; ".join(problems))
        return value


class TriageProposal(BaseModel):
    thread_id: str
    disposition: Disposition  # needs_you is set by code only (spec §5.1)
    reason: str
    duplicate_of: int | None = None
    issue_draft: IssueDraft | None = None
    candidate_commits: list[str] = Field(default_factory=list)
    reply_draft: str
    discussion_id: str | None = None
    # A discussion turn replaced the proposal (§5.2). Left out of dumps when false.
    revised: bool = Field(default=False, exclude_if=lambda v: not v)
    cites: list[str] = Field(default_factory=list)  # decision IDs the reason rests on
    input_flags: list[str] = Field(default_factory=list)  # suspected injection in the thread (S17)

    @field_validator("cites")
    @classmethod
    def _check_cites(cls, value: list[str]) -> list[str]:
        for item in value:
            check_decision_id(item)
        return value

    @model_validator(mode="after")
    def _new_deferral_has_draft(self) -> TriageProposal:
        if self.disposition == "defer" and self.duplicate_of is None and self.issue_draft is None:
            raise ValueError("a new deferral (defer with no duplicate_of) needs an issue_draft")
        return self


class Addressing(BaseModel):
    thread_id: str
    how: Literal["fix_commit", "fix_pr", "issue", "dismissal"]
    ref: str
    reply_url: str | None = None
    recorded_at: datetime
