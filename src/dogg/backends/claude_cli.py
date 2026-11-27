"""The `claude_cli` backend: `claude -p` with structured output (spec §9.1)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from dogg import config
from dogg.backends.base import (
    Backend,
    BackendError,
    BackendRequest,
    BackendResponse,
    McpServerSpec,
    RateLimited,
    allowed_tools,
    build_prompt,
)
from dogg.backends.errors import matches_rate_limit
from dogg.backends.events import StepCounter, claude_tool_events, run_cli


class ClaudeCliBackend(Backend):
    family = "anthropic"

    def __init__(
        self, name: str, cfg: config.ClaudeCliBackend, servers: list[McpServerSpec]
    ) -> None:
        self.name = name
        self.config = cfg
        self.servers = servers

    def _env(self) -> dict[str, str] | None:
        """The CLI's environment: inherited, minus CLAUDE_CODE_EFFORT_LEVEL when effort is set,
        since that variable takes precedence over `--effort`."""
        if not self.config.effort:
            return None
        return {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_EFFORT_LEVEL"}

    def command(self, request: BackendRequest, mcp_config: Path) -> list[str]:
        command = [
            self.config.binary,
            "-p",
            "--output-format", "stream-json",
            "--verbose",
            "--json-schema", json.dumps(request.output.model_json_schema()),
            "--mcp-config", str(mcp_config),
            "--strict-mcp-config",
            "--tools", "",  # built-in tools off
            "--setting-sources", "",  # no user hooks, plugins or CLAUDE.md
            "--disable-slash-commands",
        ]  # fmt: skip
        allowed = allowed_tools(request, self.servers)
        tools = [f"mcp__{server}__{tool}" for server, tool in allowed]
        if tools:
            command += ["--allowedTools", ",".join(tools)]
        # --allowedTools only pre-approves; every other tool a server offers is removed outright.
        others = [
            f"mcp__{server.name}__{tool}"
            for server in self.servers
            for tool in server.tools
            if (server.name, tool) not in allowed
        ]
        if others:
            command += ["--disallowedTools", ",".join(others)]
        if self.config.model:
            command += ["--model", self.config.model]
        if self.config.effort:
            command += ["--effort", self.config.effort]
        return command

    def call(self, request: BackendRequest) -> BackendResponse:
        allowed_tools(request, self.servers)  # refuse an unknown tool before anything starts
        with tempfile.TemporaryDirectory(prefix="dogg-claude-") as tmp:
            mcp_config = Path(tmp) / "mcp.json"
            servers = {
                s.name: {"command": s.command[0], "args": s.command[1:]} for s in self.servers
            }
            mcp_config.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
            work = Path(tmp) / "work"  # an empty cwd, so no project CLAUDE.md is picked up
            work.mkdir()
            run = run_cli(
                self.command(request, mcp_config),
                build_prompt(request),
                claude_tool_events,
                StepCounter(request.role, request.max_steps),
                work,
                self._env(),
            )
        result = next((e for e in reversed(run.events) if e.get("type") == "result"), None)
        if result is None or result.get("is_error") or run.returncode != 0:
            failure = self._failure(run.stderr, result, run.returncode)
            failure.calls = run.calls
            raise failure
        run.raise_for_tool_errors(request.role, self.name)
        output: Any = result.get("structured_output")
        if output is None:
            output = result.get("result") or ""  # a schema failure: the runner retries once
        return BackendResponse(
            output=output,
            model=next(iter(result.get("modelUsage") or {}), None) or self._init_model(run.events),
            tokens_in=_tokens_in(result.get("usage") or {}),
            tokens_out=(result.get("usage") or {}).get("output_tokens"),
            tokens_cache_read=(result.get("usage") or {}).get("cache_read_input_tokens"),
            tokens_cache_write=(result.get("usage") or {}).get("cache_creation_input_tokens"),
            cost_usd=result.get("total_cost_usd"),
            calls=run.calls,
        )

    def _failure(self, stderr: str, result: dict[str, Any] | None, returncode: int) -> BackendError:
        # Only failure text is matched: an answer that mentions rate limits is not one (§9.2).
        texts = [stderr]
        if result is not None and result.get("is_error"):
            # The result text is the CLI's error only on an error result; otherwise it is the
            # model's answer.
            texts += [str(result.get("result") or ""), str(result.get("api_error_status") or "")]
        text = "\n".join(t for t in texts if t).strip()
        if matches_rate_limit(text, self.config.rate_limit_patterns):
            return RateLimited(f"{self.name}: {text[:300]}")
        return BackendError(f"{self.name} exited with {returncode}: {text[:500] or 'no output'}")

    @staticmethod
    def _init_model(events: list[dict[str, Any]]) -> str | None:
        init = next((e for e in events if e.get("subtype") == "init"), {})
        model = init.get("model")
        return str(model) if model else None


def _tokens_in(usage: dict[str, Any]) -> int | None:
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    values = [usage[k] for k in keys if isinstance(usage.get(k), int)]
    return sum(values) if values else None
