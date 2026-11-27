"""Building a configured backend by name (spec §9.1)."""

from __future__ import annotations

from dogg import config
from dogg.backends.base import Backend, BackendError, McpServerSpec
from dogg.backends.claude_cli import ClaudeCliBackend
from dogg.backends.codex_cli import CodexCliBackend
from dogg.backends.replay import ReplayBackend


def build_backend(name: str, cfg: config.Config, servers: list[McpServerSpec]) -> Backend:
    """The backend `[backends.<name>]` describes, launching `servers` for its tools."""
    backend = cfg.backends.get(name)
    if backend is None:
        raise BackendError(f"No [backends.{name}] section in the config")
    if isinstance(backend, config.ClaudeCliBackend):
        return ClaudeCliBackend(name, backend, servers)
    if isinstance(backend, config.CodexCliBackend):
        return CodexCliBackend(name, backend, servers)
    return ReplayBackend(cfg.resolve_path(backend.fixtures), name=name)
