"""The interface every role runs through (spec §5.1, §9)."""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "agents" / "prompts"


@dataclass(frozen=True)
class Prompt:
    """A role's system prompt. Its version is the hash of its text, so editing it changes it."""

    role: str
    text: str

    @property
    def version(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @classmethod
    def load(cls, role: str, prompts_dir: Path = PROMPTS_DIR) -> Prompt:
        return cls(role, (prompts_dir / f"{role}.md").read_text(encoding="utf-8"))


def one_line(text: str, limit: int = 80) -> str:
    """`text` as one line of at most `limit` characters, for a task summary."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


@dataclass(frozen=True)
class BackendRequest:
    role: str
    prompt: Prompt
    input: BaseModel
    output: type[BaseModel]
    tools: Sequence[str] = ()
    max_steps: int | None = None  # tool calls this call may make; None for no tools
    retry_feedback: str | None = None  # the validation error from the previous attempt
    summary: str | None = None  # one line on the task, for the activity pane; not hashed


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]
    result: Any


@dataclass
class BackendResponse:
    """What a backend returned, before validation: a JSON value or the raw text."""

    output: Any
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    # Parts of tokens_in that a cache served or wrote, priced apart (evals/meter.py).
    tokens_cache_read: int | None = None
    tokens_cache_write: int | None = None
    cost_usd: float | None = None
    calls: list[ToolCall] = field(default_factory=list)  # tool calls and what they returned
    replayed: bool = False  # read from a recording, not run live; paced when [replay] says
    by: str | None = None  # a recording's: the backend that made it, when not the one called


@dataclass(frozen=True)
class Answered:
    """The backend and model that gave a call's answer."""

    backend: str
    model: str | None = None

    def label(self) -> str:
        """For people: "Codex, gpt-6.1-sol"."""
        name = self.backend[:1].upper() + self.backend[1:]
        return f"{name}, {self.model}" if self.model else name


@dataclass(frozen=True)
class McpServerSpec:
    """How a role's MCP server is launched, and the tools it was started with (spec §6.5)."""

    name: str
    command: list[str]
    tools: tuple[str, ...] = ()


def build_prompt(request: BackendRequest) -> str:
    """The role prompt, then the input JSON (labelled by the caller, S17), then any retry note."""
    parts = [
        request.prompt.text.rstrip(),
        "## Input\n\n```json\n" + request.input.model_dump_json(indent=2) + "\n```",
    ]
    if request.retry_feedback:
        parts.append(
            "## Your previous answer did not match the schema\n\n"
            + request.retry_feedback
            + "\n\nAnswer again with output that matches the schema."
        )
    return "\n\n".join(parts) + "\n"


def allowed_tools(
    request: BackendRequest, servers: Sequence[McpServerSpec]
) -> list[tuple[str, str]]:
    """(server, tool) for each tool the request names. A tool no server offers is an error, so
    an agent is never launched with a tool its role was not given."""
    offered = {tool: server.name for server in servers for tool in server.tools}
    unknown = [tool for tool in request.tools if tool not in offered]
    if unknown:
        raise BackendError(
            f"{request.role} asks for tool(s) no configured MCP server offers: {', '.join(unknown)}"
        )
    return [(offered[tool], tool) for tool in request.tools]


class BackendError(Exception):
    """A backend failed in a way that is shown to the user and does not fall back.

    `calls` holds the tool calls the agent completed before it failed, so what it read can
    still be scanned (S17)."""

    calls: Sequence[ToolCall] = ()


class RateLimited(BackendError):
    """A CLI usage-limit or rate-limit message (spec §9.2). The chain moves on."""


class ToolError(BackendError):
    """A tool the agent called failed."""


class SchemaError(BackendError):
    """The output did not validate after the one retry. Carries the raw output."""

    def __init__(self, message: str, raw: Any) -> None:
        super().__init__(message)
        self.raw = raw


@dataclass
class StepLimitReached(BackendError):
    """The call used its whole step budget. Carries the tool calls and results so far."""

    role: str
    max_steps: int
    calls: list[ToolCall] = field(default_factory=list)
    replayed: bool = False  # read from a recording: its calls are shown, paced, before it raises

    def __post_init__(self) -> None:
        super().__init__(f"{self.role} reached its step limit of {self.max_steps} tool calls")


class Backend(ABC):
    """One configured backend. `call` does one attempt; the runner validates and falls back."""

    name: str
    family: str | None

    @abstractmethod
    def call(self, request: BackendRequest) -> BackendResponse: ...

    def discuss(self, request: BackendRequest, session: str | None, message: str) -> Any:
        raise NotImplementedError(f"{type(self).__name__} does not support discussions yet")
