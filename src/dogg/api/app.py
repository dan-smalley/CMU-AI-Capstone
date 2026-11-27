"""The FastAPI app (spec §10.1)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from dogg.agents.decision import MAX_CRITERIA, DraftRequest
from dogg.api.service import AddResult, DiscussionTurn, DraftResult, ServiceError, Services
from dogg.conventions.discovery import DiscoveryError
from dogg.gitops import GitError
from dogg.ledger import LedgerError
from dogg.models import Decision, Discussion, GateAnswer
from dogg.models.decisions import check_decision_id

HOST = "127.0.0.1"
PORT = 7420


class AddProject(BaseModel):
    """`{path, step?}` adds a repo. Without `step` it only infers one; nothing is saved."""

    model_config = ConfigDict(extra="forbid")

    path: Path
    step: int | None = None


class DraftBody(BaseModel):
    """What the draft form sends (S33). The suite's `options` are not taken here."""

    model_config = ConfigDict(extra="forbid")
    # The same limits as DraftRequest, so a bad body is a 422 here, not a 500 on conversion.
    question: str = Field(min_length=1)
    criteria: list[Annotated[str, Field(min_length=1)]] = Field(
        min_length=1, max_length=MAX_CRITERIA
    )
    doc: str
    gate: str | None = None


class AddDraft(BaseModel):
    """`seen` is the `revision` a preview returned; a confirm with it is refused if the
    draft changed since (a discussion revised it)."""

    model_config = ConfigDict(extra="forbid")
    dry_run: bool = True
    seen: str | None = None


class ClarificationAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str


class DiscussBody(BaseModel):
    """`{subject, message}` (§10.1). `kind` says whether the subject is a decision or a review
    thread; without it, a subject that reads as a decision ID is one."""

    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1)
    message: str
    kind: Literal["decision", "thread"] | None = None


def _kind(body: DiscussBody) -> Literal["decision", "thread"]:
    if body.kind is not None:
        return body.kind
    try:
        check_decision_id(body.subject)
    except ValueError:
        return "thread"
    return "decision"


class ShorthandRequest(BaseModel):
    text: str


def create_app(services: Services, *, inbox: bool = False) -> FastAPI:
    """The API, and with `inbox` the NiceGUI pages on the same app (spec §10).

    NiceGUI keeps its pages in one global app, so only `dogg serve` mounts them; the API tests
    build many apps and leave `inbox` off.
    """
    app = FastAPI(title="dogg.foo")
    # It only listens on loopback, but a page elsewhere can still reach that by rebinding its DNS.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"])

    @app.exception_handler(ServiceError)
    def _service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(LedgerError)
    def _ledger_error(_: Request, exc: LedgerError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(GitError)
    @app.exception_handler(DiscoveryError)
    def _repo_error(_: Request, exc: Exception) -> JSONResponse:
        # The project's repo moved, vanished or can't be read; nothing was changed.
        return JSONResponse({"detail": f"The project's repo can't be read: {exc}"}, 409)

    @app.get("/api/projects")
    def list_projects() -> list[dict[str, Any]]:
        return services.list_projects()

    @app.post("/api/projects")
    def add_project(body: AddProject) -> AddResult:
        return services.add_project(body.path, step=body.step)

    @app.get("/api/projects/{project}")
    def get_project(project: str) -> dict[str, Any]:
        return services.get_project(project)

    @app.get("/api/projects/{project}/decisions")
    def list_decisions(
        project: str, status: str | None = None, gate: str | None = None
    ) -> list[Decision]:
        return services.list_decisions(project, status=status, gate=gate)

    @app.get("/api/projects/{project}/history")
    def history(project: str) -> list[dict[str, Any]]:
        return services.history(project)

    @app.get("/api/projects/{project}/threads")
    def threads(project: str, pr: str | None = None) -> list[dict[str, Any]]:
        """The stage PR's threads; `pr` (a number or head branch) narrows to that PR."""
        rows = services.threads(project)
        if pr is None:
            return rows
        return [
            row
            for row in rows
            if pr in (str(row["thread"]["pr"].get("number")), row["thread"]["pr"]["head"])
        ]

    @app.get("/api/projects/{project}/runs")
    def runs(project: str) -> list[dict[str, Any]]:
        """The stage's executor runs, each with its boundary findings, `block` first."""
        return services.runs(project)

    @app.post("/api/projects/{project}/parse-shorthand")
    def shorthand(project: str, body: ShorthandRequest) -> dict[str, Any]:
        return services.parse_shorthand(project, body.text)

    @app.get("/api/projects/{project}/drafts")
    def drafts(project: str) -> dict[str, Any]:
        """Stored drafts, clarifying questions waiting for an answer, and the docs a draft may
        go to."""
        return {
            "drafts": services.drafts(project),
            "clarifications": services.clarifications(project),
            "targets": services.draft_targets(project),
        }

    @app.post("/api/projects/{project}/drafts")
    def draft(project: str, body: DraftBody) -> DraftResult:
        try:
            request = DraftRequest.model_validate(body.model_dump())
        except ValidationError as exc:  # rules beyond the body's own, such as distinct criteria
            raise ServiceError(422, "; ".join(e["msg"] for e in exc.errors())) from exc
        return services.draft_decision(project, request)

    @app.post("/api/projects/{project}/drafts/{draft_id}/add")
    def add_draft(project: str, draft_id: str, body: AddDraft) -> dict[str, Any]:
        return services.add_drafted(project, draft_id, dry_run=body.dry_run, seen=body.seen)

    @app.post("/api/projects/{project}/drafts/{draft_id}/discard")
    def discard_draft(project: str, draft_id: str) -> dict[str, Any]:
        services.discard_draft(project, draft_id)
        return {"discarded": draft_id}

    @app.post("/api/projects/{project}/clarifications/{clarification_id}")
    def answer_clarification(
        project: str, clarification_id: str, body: ClarificationAnswer
    ) -> DraftResult:
        return services.answer_clarification(project, clarification_id, body.answer)

    @app.post("/api/projects/{project}/clarifications/{clarification_id}/discard")
    def discard_clarification(project: str, clarification_id: str) -> dict[str, Any]:
        services.discard_clarification(project, clarification_id)
        return {"discarded": clarification_id}

    @app.post("/api/projects/{project}/discuss")
    def discuss(project: str, body: DiscussBody) -> DiscussionTurn:
        """One discussion turn. A plain JSON reply, not the SSE stream §10.1 names: a turn is
        one agent call under the service lock, so there is nothing to stream before it ends."""
        return services.discuss(project, _kind(body), body.subject, body.message)

    @app.get("/api/projects/{project}/discussions/{kind}/{subject}")
    def discussion(
        project: str, kind: Literal["decision", "thread"], subject: str
    ) -> Discussion | None:
        return services.discussion(project, kind, subject)

    @app.post("/api/projects/{project}/resume")
    def resume(project: str, answer: GateAnswer) -> dict[str, Any]:
        return services.resume(project, answer)

    if inbox:
        from dogg.ui.inbox import mount

        mount(app, services)
    return app
