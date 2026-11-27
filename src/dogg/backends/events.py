"""Running a CLI agent and reading its event stream (spec §5.1, §9.1, §13).

Both CLIs print one JSON event per line. This module starts the process, reads the stream as it
arrives, turns each CLI's tool events into `ToolCall`s, enforces the step limit, and records one
`tool` span per call under the attempt's `llm` span.

The step limit stops the process when the agent starts one call more than its budget, so the
extra call is never waited on (Review Focus 2).
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dogg.backends.base import StepLimitReached, ToolCall, ToolError
from dogg.tracing.tools import ToolSpans


@dataclass(frozen=True)
class ToolStart:
    id: str
    name: str
    arguments: dict[str, Any]
    server: str | None = None  # the MCP server, when the CLI says


@dataclass(frozen=True)
class ToolEnd:
    id: str
    result: Any
    error: str | None = None


ToolEvent = ToolStart | ToolEnd
Parser = Callable[[dict[str, Any]], list[ToolEvent]]


def _decode(text: str) -> Any:
    """A tool result as JSON when it is JSON, else the text."""
    try:
        return json.loads(text)
    except ValueError:
        return text


def _content_text(content: Any) -> Any:
    """MCP content blocks (`[{"type": "text", "text": ...}]`) or a bare string, decoded."""
    if isinstance(content, str):
        return _decode(content)
    if isinstance(content, list):
        texts = [
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        ]
        if not texts:
            return content
        # A list result can come back as one text block per item; decode each on its own, so
        # each item stays JSON a scan can read.
        return _decode(texts[0]) if len(texts) == 1 else [_decode(t) for t in texts]
    return content


# --- Claude: `tool_use` blocks in assistant messages, `tool_result` blocks in user messages ---

CLAUDE_INTERNAL_TOOLS = frozenset({"StructuredOutput"})  # how the CLI returns the answer


def claude_tool_events(event: dict[str, Any]) -> list[ToolEvent]:
    kind = event.get("type")
    if kind not in ("assistant", "user"):
        return []
    blocks = (event.get("message") or {}).get("content") or []
    found: list[ToolEvent] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use" and block.get("name") not in CLAUDE_INTERNAL_TOOLS:
            name = str(block.get("name", ""))
            parts = name.split("__", 2) if name.startswith("mcp__") else []
            short = parts[-1] if len(parts) == 3 else name
            server = parts[1] if len(parts) == 3 else None
            found.append(
                ToolStart(str(block.get("id")), short, dict(block.get("input") or {}), server)
            )
        elif block.get("type") == "tool_result":
            error = _content_text(block.get("content")) if block.get("is_error") else None
            found.append(
                ToolEnd(
                    str(block.get("tool_use_id")),
                    _content_text(block.get("content")),
                    str(error) if error is not None else None,
                )
            )
    return found


# --- Codex: `mcp_tool_call` items, started and completed ---


def codex_tool_events(event: dict[str, Any]) -> list[ToolEvent]:
    item = event.get("item") or {}
    if item.get("type") != "mcp_tool_call":
        return []
    if event.get("type") == "item.started":
        server = item.get("server")
        return [
            ToolStart(
                str(item.get("id")),
                str(item.get("tool")),
                dict(item.get("arguments") or {}),
                str(server) if server else None,
            )
        ]
    if event.get("type") == "item.completed":
        error = (item.get("error") or {}).get("message")
        result = item.get("result") or {}
        value = result.get("structured_content")
        if value is None:
            value = _content_text(result.get("content"))
        return [ToolEnd(str(item.get("id")), value, error)]
    return []


@dataclass
class StepCounter:
    """Counts tool calls; raises `StepLimitReached` when the agent starts one past the limit."""

    role: str
    max_steps: int | None
    calls: list[ToolCall] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    _started: dict[str, ToolStart] = field(default_factory=dict)
    _count: int = 0
    _spans: ToolSpans = field(default_factory=ToolSpans)

    def feed(self, event: ToolEvent) -> None:
        if isinstance(event, ToolStart):
            if event.id in self._started:
                return  # a repeated start event for the same call
            if self.max_steps is not None and self._count >= self.max_steps:
                self.close_spans(f"step limit reached ({self.max_steps} calls)")
                raise StepLimitReached(self.role, self.max_steps, list(self.calls))
            self._count += 1
            self._started[event.id] = event
            self._spans.start(event.id, event.name, event.server, event.arguments)
            return
        start = self._started.pop(event.id, None)
        if start is None:
            return
        failed = event.error is not None  # an empty message is still a failure
        result = {"error": event.error} if failed else event.result
        call = ToolCall(start.name, start.arguments, result)
        self.calls.append(call)
        if failed:
            self.failed.append((call.name, event.error or "(no message)"))
        self._spans.end(event.id, call.result, (event.error or "(no message)") if failed else None)

    def close_spans(self, error: str) -> None:
        """Close the spans of calls that never returned."""
        self._spans.close_all(error)


@dataclass
class CliRun:
    events: list[dict[str, Any]]
    stderr: str
    returncode: int
    calls: list[ToolCall]
    failed: list[tuple[str, str]] = field(default_factory=list)  # (tool, error)

    def raise_for_tool_errors(self, role: str, backend: str) -> None:
        """A tool call that failed is shown to the user even if the agent then answered
        (spec §9.2): the answer may rest on a lookup that never happened."""
        if self.failed:
            detail = "; ".join(f"{tool}: {error}" for tool, error in self.failed)
            error = ToolError(f"{role} on {backend}: a tool call failed ({detail[:400]})")
            error.calls = list(self.calls)
            raise error


def _kill_group(pgid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):  # the group is already gone
        os.killpg(pgid, sig)


def _stop(proc: subprocess.Popen[str]) -> None:
    """Stop the CLI and the MCP servers it started (they share its process group): ask with
    SIGTERM, then SIGKILL whatever is left, even if the CLI itself exited at once."""
    _kill_group(proc.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)
    _kill_group(proc.pid, signal.SIGKILL)
    proc.wait()


def run_cli(
    command: Sequence[str],
    stdin: str,
    parse: Parser,
    counter: StepCounter,
    cwd: Path,
    env: Mapping[str, str] | None = None,
) -> CliRun:
    """Run `command` with `stdin`, read its JSON-lines stream and count tool calls.

    Lines that are not JSON objects are ignored. Raises `StepLimitReached` after stopping the
    process when the agent goes over its budget.
    """
    proc = subprocess.Popen(
        list(command),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        env=None if env is None else dict(env),
        start_new_session=True,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    stderr: list[str] = []
    reader = threading.Thread(target=lambda: stderr.extend(proc.stderr or []), daemon=True)
    reader.start()
    events: list[dict[str, Any]] = []
    try:
        try:
            proc.stdin.write(stdin)
            proc.stdin.close()
        except BrokenPipeError:
            pass  # the CLI exited early; its stderr says why
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            events.append(event)
            for tool_event in parse(event):
                counter.feed(tool_event)
        proc.wait()
    except BaseException:
        _stop(proc)
        raise
    finally:
        counter.close_spans("the agent stopped before the tool returned")
        # Anything the CLI left running in its group, such as an MCP server, goes with it.
        _kill_group(proc.pid, signal.SIGKILL)
        reader.join(timeout=5)
    return CliRun(
        events, "".join(stderr), proc.returncode, list(counter.calls), list(counter.failed)
    )
