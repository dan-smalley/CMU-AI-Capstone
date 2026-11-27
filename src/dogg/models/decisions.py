"""Decisions (spec §3.2)."""

from __future__ import annotations

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from dogg.models.common import DocAnchor

# ASCII digits only, and \Z rather than $, which would also match before a trailing newline.
DECISION_ID_RE = re.compile(r"^[A-Z]{1,3}[0-9]{1,3}\Z")


def check_decision_id(value: str) -> str:
    if not DECISION_ID_RE.match(value):
        raise ValueError(f"decision ID {value!r} does not match {DECISION_ID_RE.pattern}")
    return value


class Option(BaseModel):
    key: str
    label: str
    ramifications: str | None = None
    scores: dict[str, float] = Field(default_factory=dict)
    conflicts_with: list[str] = Field(default_factory=list)


class Answer(BaseModel):
    option: str | None = None
    write_in: str | None = None
    decided_on: date
    decided_by: str
    note: str | None = None

    @model_validator(mode="after")
    def _one_choice(self) -> Answer:
        if (self.option is None) == (self.write_in is None):
            raise ValueError("an answer has exactly one of option or write_in")
        return self


class AgentAnswer(BaseModel):
    """An answer a doc agent is confident about (S36). Only a suggestion: the decision stays open
    until the user records it, or accepts it by approving the doc."""

    option: str
    basis: str


class Decision(BaseModel):
    id: str
    question: str
    options: list[Option]
    recommendation: str | None = None
    # Why the agent recommends it (drafted only). Left out of dumps when empty, so parsed
    # decisions dump as before and replay keys that hold them don't move.
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    decide_by_raw: str | None = None
    gate: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    status: Literal["proposed", "open", "decided", "withdrawn"]
    answer: Answer | None = None
    # An Agent-answered line on an open decision (S36). Left out of dumps when there is none.
    agent_answer: AgentAnswer | None = Field(default=None, exclude_if=lambda v: v is None)
    origin: Literal["parsed", "extracted", "drafted"]
    source: DocAnchor
    record_commit: str | None = None
    discussion_id: str | None = None
    # A discussion turn replaced the draft's options (§5.2). Left out of dumps when false.
    revised: bool = Field(default=False, exclude_if=lambda v: not v)
    gate_unmapped: bool = False  # "Decide by" text no gate key matches; the inbox asks once (§2.3)
    parse_warnings: list[str] = Field(
        default_factory=list
    )  # for example conflicting answers (§7.2)
    # S17 flags on a drafted decision's inputs. Left out of dumps when empty, as `reason` is.
    input_flags: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        return check_decision_id(value)

    @field_validator("depends_on")
    @classmethod
    def _check_depends_on(cls, value: list[str]) -> list[str]:
        for item in value:
            check_decision_id(item)
        return value

    @field_validator("options")
    @classmethod
    def _unique_keys(cls, value: list[Option]) -> list[Option]:
        seen: set[str] = set()
        for option in value:
            if option.key in seen:
                raise ValueError(f"option key {option.key!r} appears more than once")
            seen.add(option.key)
        return value


class Clarification(BaseModel):
    """A question the decision agent asks before it drafts options (S19)."""

    subject: str
    question: str
    answer: str | None = None
