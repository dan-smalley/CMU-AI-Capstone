"""The `codex_cli` backend: `codex exec` with an output schema (spec §9.1).

Codex sends the schema in OpenAI's strict mode, which needs every property listed as required
and `additionalProperties: false` on every object. `strict_schema` makes optional fields
required-but-nullable, and `restore_optional` drops the nulls it gets back, so the model's
own defaults apply.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from pydantic import BaseModel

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
from dogg.backends.events import StepCounter, codex_tool_events, run_cli


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    options = schema.get("anyOf")
    if isinstance(options, list) and any(o == {"type": "null"} for o in options):
        return schema
    return {"anyOf": [schema, {"type": "null"}]}


def _strict(node: Any) -> Any:
    if isinstance(node, list):
        return [_strict(v) for v in node]
    if not isinstance(node, dict):
        return node
    properties = node.get("properties")
    node = {
        k: (
            {name: _strict(sub) for name, sub in v.items()}  # a field may be named "default"
            if k in ("properties", "$defs") and isinstance(v, dict)
            else _strict(v)
        )
        for k, v in node.items()
        if k != "default"
    }
    properties = node.get("properties") if isinstance(properties, dict) else None
    if isinstance(properties, dict):
        required = set(node.get("required") or [])
        node["properties"] = {
            k: (v if k in required else _nullable(v)) for k, v in properties.items()
        }
        node["required"] = list(properties)
        node["additionalProperties"] = False
    return node


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    result: dict[str, Any] = _strict(model.model_json_schema())
    return result


def _resolve(schema: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        return _resolve(defs[ref.removeprefix("#/$defs/")], defs)
    return schema


def _branch_fits(value: Any, branch: dict[str, Any], defs: dict[str, Any]) -> bool:
    """Whether a value is valid for one `anyOf` branch, checked as Codex produced it: against the
    branch's strict schema, with every JSON Schema constraint (types, const, enum, ranges,
    lengths, patterns, and the formats jsonschema checks without extra packages, such as
    date), not just property names."""
    schema = {**_strict(_resolve(branch, defs)), "$defs": _strict(defs)}
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    return bool(validator.is_valid(value))


def _restore(value: Any, schema: dict[str, Any], defs: dict[str, Any]) -> Any:
    schema = _resolve(schema, defs)
    options = schema.get("anyOf")
    if isinstance(options, list):  # a union: restore against the branch the value fits
        branch = next((o for o in options if _branch_fits(value, o, defs)), None)
        return value if branch is None else _restore(value, _resolve(branch, defs), defs)
    if isinstance(value, list):
        items = schema.get("items") or {}
        return [_restore(v, items, defs) for v in value]
    if not isinstance(value, dict):
        return value
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    return {
        k: _restore(v, properties.get(k) or {}, defs)
        for k, v in value.items()
        if not (v is None and k not in required)
    }


def restore_optional(value: Any, model: type[BaseModel]) -> Any:
    """Drop the nulls strict mode put in optional fields, at any depth."""
    schema = model.model_json_schema()
    return _restore(value, schema, schema.get("$defs") or {})


# Codex features that would give the agent a tool beyond its role's MCP read tools: a shell,
# apps and plugins, browsers, image tools, sub-agents and hooks (checked against codex-cli
# 0.162's `codex features list`, where each is on by default).
OFF_FEATURES = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "in_app_browser",
    "image_generation",
    "view_image",
    "multi_agent",
    "hooks",
    "skill_search",
    "skill_mcp_dependency_install",
    "tool_suggest",
)


def _toml(value: Any) -> str:
    return json.dumps(value)  # a JSON string or list of strings is also valid TOML


class CodexCliBackend(Backend):
    family = "openai"

    def __init__(
        self, name: str, cfg: config.CodexCliBackend, servers: list[McpServerSpec]
    ) -> None:
        self.name = name
        self.config = cfg
        self.servers = servers

    def command(self, request: BackendRequest, schema: Path, out: Path) -> list[str]:
        command = [
            self.config.binary, "exec",
            "--json",
            "--output-schema", str(schema),
            "-o", str(out),
            "--ignore-user-config",  # no user MCP servers or profiles
            "--ephemeral",
            "--skip-git-repo-check",
            "-s", "read-only",
        ]  # fmt: skip
        if self.config.model:
            command += ["-m", self.config.model]
        settings = ['web_search="disabled"', *(f"features.{f}=false" for f in OFF_FEATURES)]
        if self.config.effort:
            settings.append(f"model_reasoning_effort={_toml(self.config.effort)}")
        for server in self.servers:
            key = f"mcp_servers.{server.name}"
            settings += [
                f"{key}.command={_toml(server.command[0])}",
                f"{key}.args={_toml(server.command[1:])}",
                f"{key}.required=true",
            ]
        # Each server exposes only the request's tools (enabled_tools), and exec mode cannot ask
        # for approval, so each of those is approved up front.
        allowed = allowed_tools(request, self.servers)
        for server in self.servers:
            names = [tool for name, tool in allowed if name == server.name]
            settings.append(f"mcp_servers.{server.name}.enabled_tools={_toml(names)}")
        for server_name, tool in allowed:
            settings.append(f'mcp_servers.{server_name}.tools.{tool}.approval_mode="approve"')
        for setting in settings:
            command += ["-c", setting]
        return [*command, "-"]  # the prompt is read from stdin

    def call(self, request: BackendRequest) -> BackendResponse:
        allowed_tools(request, self.servers)  # refuse an unknown tool before anything starts
        with tempfile.TemporaryDirectory(prefix="dogg-codex-") as tmp:
            schema = Path(tmp) / "schema.json"
            schema.write_text(json.dumps(strict_schema(request.output)), encoding="utf-8")
            out = Path(tmp) / "out.json"
            work = Path(tmp) / "work"
            work.mkdir()
            run = run_cli(
                self.command(request, schema, out),
                build_prompt(request),
                codex_tool_events,
                StepCounter(request.role, request.max_steps),
                work,
            )
            text = out.read_text(encoding="utf-8") if out.is_file() else ""
        errors = [
            str(e.get("message") or (e.get("error") or {}).get("message") or "")
            for e in run.events
            if e.get("type") in ("error", "turn.failed")
        ]
        if run.returncode != 0 or errors:
            failure = self._failure(run.stderr, errors, run.returncode)
            failure.calls = run.calls
            raise failure
        run.raise_for_tool_errors(request.role, self.name)
        try:
            output: Any = restore_optional(json.loads(text), request.output)
        except ValueError:
            output = text  # not JSON: a schema failure, and the runner retries once
        usage = next(
            (
                e.get("usage") or {}
                for e in reversed(run.events)
                if e.get("type") == "turn.completed"
            ),
            {},
        )
        return BackendResponse(
            output=output,
            model=self.config.model,
            tokens_in=usage.get("input_tokens"),  # includes the cached part
            tokens_out=usage.get("output_tokens"),
            tokens_cache_read=usage.get("cached_input_tokens"),
            tokens_cache_write=usage.get("cache_write_input_tokens"),
            calls=run.calls,
        )

    def _failure(self, stderr: str, errors: list[str], returncode: int) -> BackendError:
        # Only failure text is matched: an answer that mentions rate limits is not one (§9.2).
        text = "\n".join(t for t in [stderr, *errors] if t).strip()
        if matches_rate_limit(text, self.config.rate_limit_patterns):
            return RateLimited(f"{self.name}: {text[:300]}")
        return BackendError(f"{self.name} exited with {returncode}: {text[:500] or 'no output'}")
