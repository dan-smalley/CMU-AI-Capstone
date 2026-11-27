"""The interrupt payload and resume value (spec §4.4)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from dogg.models.actions import Action
from dogg.models.common import Step
from dogg.models.decisions import Decision
from dogg.models.gates import Blocker
from dogg.models.review import TriageProposal


class DecisionAnswer(BaseModel):
    decision_id: str
    option: str | None = None
    write_in: str | None = None
    note: str | None = None
    # The discussion summary as the user left it in the preview, for the Record body (S10).
    summary: str | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def _one_choice(self) -> DecisionAnswer:
        if (self.option is None) == (self.write_in is None):
            raise ValueError("a decision answer has exactly one of option or write_in")
        return self


class ApprovalAnswer(BaseModel):
    doc: str
    verdict: Literal["approve", "revise", "reject"]
    note: str | None = None


class TriageAnswer(BaseModel):
    thread_id: str
    verdict: Literal["accept", "edit", "reject"]
    edited: TriageProposal | None = None
    confirmed_commit: str | None = None
    # The discussion summary as the user left it, for the reply when the discussion changed
    # the proposal (S10).
    summary: str | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def _check(self) -> TriageAnswer:
        if self.verdict == "edit" and self.edited is None:
            raise ValueError("an edit answer carries the edited proposal")
        if self.verdict != "edit" and self.edited is not None:
            raise ValueError("only an edit answer carries an edited proposal")
        if self.edited is not None:
            if self.edited.thread_id != self.thread_id:
                raise ValueError("the edited proposal is for a different thread")
            if self.edited.disposition == "needs_you":
                raise ValueError("an edited proposal must be fix, defer or dismiss")
            if self.confirmed_commit is not None and self.edited.disposition != "fix":
                raise ValueError("confirmed_commit applies only to a fix")
        if self.verdict == "reject" and self.confirmed_commit is not None:
            raise ValueError("a rejected proposal has no confirmed_commit")
        return self


class ActionAnswer(BaseModel):
    action_id: str
    approved: bool


class GatePayload(BaseModel):
    gate: str
    title: str
    blockers: list[Blocker]
    decisions: list[Decision] = Field(default_factory=list)
    proposals: list[TriageProposal] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)  # why the last answer was not fully applied
    notes: list[str] = Field(default_factory=list)  # lines that inform and never block


class GateAnswer(BaseModel):
    # A field this doesn't name, such as a forged done_actions, is refused rather than dropped.
    model_config = ConfigDict(extra="forbid")

    decisions: list[DecisionAnswer] = Field(default_factory=list)
    approvals: list[ApprovalAnswer] = Field(default_factory=list)
    triage: list[TriageAnswer] = Field(default_factory=list)
    actions: list[ActionAnswer] = Field(default_factory=list)
    move_to_step: Step | None = None  # moving a project back a step (spec §10.1)
    # What the client was shown: a decision ID -> its chosen option's label, or a thread ID ->
    # its row's revision. An answer to something that has changed since is refused.
    seen: dict[str, str] = Field(default_factory=dict)
