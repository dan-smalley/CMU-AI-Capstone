"""The replay backend: recorded outputs keyed by an input hash (spec §9.1)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from dogg.backends.base import (
    Backend,
    BackendError,
    BackendRequest,
    BackendResponse,
    StepLimitReached,
    ToolCall,
)
from dogg.secrets import Redactor

RECORD_ENV = "DOGG_REPLAY_RECORD"


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def input_hash(request: BackendRequest) -> str:
    """SHA-256 of canonical JSON of `{role, prompt_version, input}`.

    Canonical means sorted keys, no whitespace, UTF-8, and the input dumped in pydantic's JSON
    mode. The retry feedback is not part of the key, so a replayed retry gets the same output.
    """
    payload = {
        "role": request.role,
        "prompt_version": request.prompt.version,
        "input": request.input.model_dump(mode="json"),
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


class ReplayMiss(BackendError):
    def __init__(self, role: str, digest: str, path: Path) -> None:
        super().__init__(
            f"No replay fixture for role {role!r} with input hash {digest}. Record one at {path} "
            f"(run with {RECORD_ENV}=1 and a real backend, or write the output there by hand)"
        )
        self.role = role
        self.digest = digest
        self.path = path


def fixture_path(fixtures: Path, request: BackendRequest) -> Path:
    return fixtures / request.role / f"{input_hash(request)}.json"


class ReplayBackend(Backend):
    family = None

    def __init__(self, fixtures: Path, name: str = "replay") -> None:
        self.fixtures = fixtures
        self.name = name

    def call(self, request: BackendRequest) -> BackendResponse:
        path = fixture_path(self.fixtures, request)
        if not path.is_file():
            raise ReplayMiss(request.role, input_hash(request), path)
        data = json.loads(path.read_text(encoding="utf-8"))
        limit = data.get("step_limit")
        if limit is not None:  # a recorded run that reached its step limit
            calls = _calls(limit["calls"])
            raise StepLimitReached(request.role, int(limit["max_steps"]), calls, replayed=True)
        return BackendResponse(
            output=data["output"],
            model=data.get("model"),
            calls=_calls(data.get("calls") or []),
            replayed=True,
        )


def _calls(items: list[dict[str, Any]]) -> list[ToolCall]:
    return [ToolCall(i["name"], dict(i.get("arguments") or {}), i.get("result")) for i in items]


def _dump_calls(calls: list[ToolCall]) -> list[dict[str, Any]]:
    return [{"name": c.name, "arguments": c.arguments, "result": c.result} for c in calls]


class RecordingBackend(Backend):
    """Wraps a real backend and writes each response as a replay fixture.

    What it writes is redacted, because fixtures are committed. The caller still gets the
    unredacted response, and the fixture's file name is the hash of the unredacted input, so a
    replay of the same input finds it.
    """

    def __init__(self, inner: Backend, fixtures: Path, redactor: Redactor | None = None) -> None:
        self.inner = inner
        self.fixtures = fixtures
        self.redactor = redactor or Redactor()
        self.name = inner.name
        self.family = inner.family

    def call(self, request: BackendRequest) -> BackendResponse:
        try:
            response = self.inner.call(request)
        except StepLimitReached as limit:
            # The limit is an outcome to replay too: the triage row it gives is part of a suite.
            self._write(
                request,
                {"step_limit": {"max_steps": limit.max_steps, "calls": _dump_calls(limit.calls)}},
            )
            raise
        self._write(
            request,
            {
                "output": response.output,
                "model": response.model,
                "calls": _dump_calls(response.calls),
            },
        )
        return response

    def _write(self, request: BackendRequest, outcome: dict[str, Any]) -> None:
        path = fixture_path(self.fixtures, request)
        path.parent.mkdir(parents=True, exist_ok=True)
        if request.retry_feedback and path.is_file():
            # A schema retry has the same key as its first attempt, and replay answers both
            # from one file: keep what the first attempt read, so a replay scans it too.
            earlier = json.loads(path.read_text(encoding="utf-8"))
            first = earlier.get("calls") or (earlier.get("step_limit") or {}).get("calls") or []
            for where in (outcome, outcome.get("step_limit")):
                if isinstance(where, dict) and "calls" in where:
                    where["calls"] = [*first, *where["calls"]]
        record = {
            "role": request.role,
            "prompt_version": request.prompt.version,
            "input": request.input.model_dump(mode="json"),
            **outcome,
        }
        record = self.redactor(record)
        path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def maybe_record(backend: Backend, fixtures: Path) -> Backend:
    """Wrap `backend` for recording when `DOGG_REPLAY_RECORD=1`."""
    if os.environ.get(RECORD_ENV) == "1" and not isinstance(backend, ReplayBackend):
        return RecordingBackend(backend, fixtures)
    return backend
