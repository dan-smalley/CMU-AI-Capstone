"""`dogg.toml`: models, lookup and the load-time rules (spec §11, §9.1, §9.4)."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Annotated, Any, Literal

import platformdirs
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from dogg.models import ProjectSources

APP_NAME = "dogg"
CONFIG_FILENAME = "dogg.toml"

ROLES = ("triage", "decision", "reviewer", "guard")  # guard is reserved
INDEPENDENT_ROLES = ("reviewer", "guard")  # spec §9.4

# Shipped defaults for CLI usage-limit messages (spec §9.2). Matched case-insensitively.
CLAUDE_RATE_LIMIT_PATTERNS = [
    r"usage limit reached",
    r"rate[ _-]?limit",
    r"\b429\b",
    r"overloaded",
]
CODEX_RATE_LIMIT_PATTERNS = [
    r"you'?ve hit your usage limit",
    r"usage limit",
    r"rate[ _-]?limit",
    r"\b429\b",
    r"quota",
]


class ConfigError(Exception):
    """The config file is missing, unreadable or breaks a rule. The message is for the user."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Backends (spec §9.1) -------------------------------------------------------------------

# Passed to the Claude CLI as `--effort` and to Codex as `model_reasoning_effort` (S42).
# None keeps each CLI's own default.
Effort = Literal["low", "medium", "high", "xhigh", "max"]


class ClaudeCliBackend(_Strict):
    kind: Literal["claude_cli"]
    binary: str = "claude"
    model: str | None = None
    effort: Effort | None = None
    skills: list[str] = Field(default_factory=list)
    rate_limit_patterns: list[str] = Field(default_factory=lambda: list(CLAUDE_RATE_LIMIT_PATTERNS))


class CodexCliBackend(_Strict):
    kind: Literal["codex_cli"]
    binary: str = "codex"
    model: str | None = None
    effort: Effort | None = None
    rate_limit_patterns: list[str] = Field(default_factory=lambda: list(CODEX_RATE_LIMIT_PATTERNS))


class ReplayBackend(_Strict):
    kind: Literal["replay"]
    fixtures: str = "fixtures/replay"


BackendConfig = Annotated[
    ClaudeCliBackend | CodexCliBackend | ReplayBackend,
    Field(discriminator="kind"),
]


def model_family(backend: BackendConfig) -> str | None:
    """The model family the independence rule compares (spec §9.4). None for replay."""
    if isinstance(backend, ClaudeCliBackend):
        return "anthropic"
    if isinstance(backend, CodexCliBackend):
        return "openai"
    return None  # replay


# --- Other sections ------------------------------------------------------------------------


class StateConfig(_Strict):
    dir: str = ""


class TracingConfig(_Strict):
    langfuse: Literal["auto", "on", "off"] = "auto"
    jsonl: bool = True


class ReplayConfig(_Strict):
    """How replayed work is paced so it can be watched (S39). `pace = 0` turns it off."""

    pace: float = Field(default=0.0, ge=0)
    agent_call: float = Field(default=2.0, ge=0)
    tool_call: float = Field(default=0.4, ge=0)
    max_wait: float = Field(default=8.0, ge=0)


class UiConfig(_Strict):
    activity_linger: float = Field(default=20.0, ge=0)  # seconds finished work stays lit


class TriageConfig(_Strict):
    max_steps: int = Field(default=12, ge=1)


class CliExecutor(_Strict):
    binary: str


ExecutorName = Literal["replay", "claude"]  # S25: Codex reviews, never executes


class ExecutorsConfig(_Strict):
    default: ExecutorName = "claude"
    claude: CliExecutor | None = None


class ReviewConfig(_Strict):
    max_rounds: int = Field(default=2, ge=1)  # reviewer passes on fix runs (S21)
    max_steps: int = Field(default=8, ge=1)  # the stand-in's tool calls per run
    standin_login: str = "dogg-reviewer"  # the stand-in's threads' author (§5.2)


class SandboxConfig(_Strict):
    network_allowlist: list[str] = Field(default_factory=list)


class ProjectConfig(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    path: str
    threads: Literal["standin", "recorded"] = "standin"
    build_mode: Literal["tasks", "stage"] = "tasks"
    resolve_after_reply: bool = True
    reviewers: dict[str, list[str]] = Field(default_factory=dict)  # base branch -> logins (§7.7)
    branches: list[str] = Field(default_factory=list)  # read docs here too (§7.1)
    docs: dict[str, list[str]] = Field(default_factory=dict)


def project_sources(project: ProjectConfig) -> ProjectSources:
    """The `ProjectSources` a configured project is registered with."""
    return ProjectSources(
        threads=project.threads,
        reviewers=project.reviewers,
        build_mode=project.build_mode,
        resolve_after_reply=project.resolve_after_reply,
    )


class EvalConfig(_Strict):
    private_fixtures: str = ""


class Config(_Strict):
    state: StateConfig = Field(default_factory=StateConfig)
    tracing: TracingConfig = Field(default_factory=TracingConfig)
    replay: ReplayConfig = Field(default_factory=ReplayConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    backends: dict[str, BackendConfig] = Field(default_factory=dict)
    roles: dict[str, list[str]] = Field(default_factory=dict)
    triage: TriageConfig = Field(default_factory=TriageConfig)
    review: ReviewConfig = Field(default_factory=ReviewConfig)
    executors: ExecutorsConfig = Field(default_factory=ExecutorsConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    projects: list[ProjectConfig] = Field(default_factory=list, alias="project")
    eval: EvalConfig = Field(default_factory=EvalConfig)

    # Where the file was read from; relative paths in it resolve against its directory.
    source: Path | None = Field(default=None, exclude=True)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    def resolve_path(self, value: str) -> Path:
        path = Path(value).expanduser()
        if path.is_absolute() or self.source is None:
            return path
        return self.source.parent / path

    def executor_family(self) -> str | None:
        """The model family of the default executor, or None for replay."""
        return "anthropic" if self.executors.default == "claude" else None


def _check_rules(config: Config) -> None:
    for role, names in config.roles.items():
        if role not in ROLES:
            raise ConfigError(f"[roles] has unknown role {role!r}; roles are {', '.join(ROLES)}")
        for name in names:
            if name not in config.backends:
                raise ConfigError(
                    f"roles.{role} names backend {name!r}, which has no [backends.{name}] section"
                )

    executor_family = config.executor_family()
    if executor_family is None:
        return
    for role in INDEPENDENT_ROLES:
        chain = config.roles.get(role)
        if not chain:
            continue
        names = chain
        backend_family = model_family(config.backends[names[0]])
        if backend_family == executor_family:
            raise ConfigError(
                f'roles.{role}[0] = "{names[0]}" (family {backend_family}) is the same model '
                f'family as executors.default = "{config.executors.default}" '
                f"(family {executor_family}). The {role} must run on a different family from "
                "the executor it reviews (spec §9.4)"
            )


_BACKEND_KINDS = "use claude_cli, codex_cli or replay"


def _future(where: str, what: str, decision: str, instead: str) -> ConfigError:
    return ConfigError(
        f"{where}: {what} is future work in this version (spec {decision}); {instead}"
    )


def _check_future_settings(data: dict[str, Any]) -> None:
    """Name settings from the full spec that this version leaves out, before validation.

    Pydantic would report them too, but as a multi-line dump; these get one line each that
    says why (S15, S16, S25).
    """
    backends = data.get("backends")
    if isinstance(backends, dict):
        for name, backend in backends.items():
            if isinstance(backend, dict) and backend.get("kind") == "openai_compat":
                raise _future(f"backends.{name}", 'kind "openai_compat"', "S16", _BACKEND_KINDS)
    roles = data.get("roles")
    if isinstance(roles, dict) and "research" in roles:
        raise _future("roles.research", "the research role", "S16", f"roles are {', '.join(ROLES)}")
    executors = data.get("executors")
    if isinstance(executors, dict):
        if "opencode" in executors or executors.get("default") == "opencode":
            where = "executors.opencode" if "opencode" in executors else "executors.default"
            raise _future(where, "the OpenCode executor", "S16", 'use "claude" or "replay"')
        if "codex" in executors or executors.get("default") == "codex":
            where = "executors.codex" if "codex" in executors else "executors.default"
            raise ConfigError(
                f"{where}: Codex is the reviewer, never the executor (spec S25); "
                'use "claude" or "replay"'
            )
    projects = data.get("project")
    if isinstance(projects, list):
        for project in projects:
            if not isinstance(project, dict):
                continue
            if project.get("threads") == "github":
                raise _future(
                    "project.threads", 'threads = "github"', "S15", 'use "standin" or "recorded"'
                )
            if "github" in project:
                raise _future("project.github", "live GitHub", "S15", "remove project.github")


def _format_validation_error(error: ValidationError) -> str:
    lines = []
    for item in error.errors():
        where = ".".join(str(part) for part in item["loc"] if not isinstance(part, int)) or "file"
        lines.append(f"  {where}: {item['msg']}")
    return "\n".join(lines)


def parse_config(text: str, source: Path | None = None) -> Config:
    where = str(source) if source else "config"
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{where} is not valid TOML: {exc}") from exc
    _check_future_settings(data)
    try:
        config = Config.model_validate(data)
    except ValidationError as exc:
        message = f"{where} is not a valid dogg config:\n{_format_validation_error(exc)}"
        raise ConfigError(message) from exc
    config.source = source
    _check_rules(config)
    return config


def config_dir() -> Path:
    return Path(platformdirs.user_config_dir(APP_NAME))


def load_optional_config() -> Config | None:
    """The config, or None when there is no file anywhere. A broken file is still an error."""
    env = os.environ.get("DOGG_CONFIG")
    candidates = [Path.cwd() / CONFIG_FILENAME, config_dir() / CONFIG_FILENAME]
    if not env and not any(path.is_file() for path in candidates):
        return None
    return load_config()


def find_config(cwd: Path | None = None) -> Path:
    """`$DOGG_CONFIG`, then `./dogg.toml`, then `<config dir>/dogg.toml` (spec §11)."""
    env = os.environ.get("DOGG_CONFIG")
    if env:
        path = Path(env).expanduser()
        if not path.is_file():
            raise ConfigError(f"$DOGG_CONFIG points at {path}, which is not a file")
        return path
    candidates = [(cwd or Path.cwd()) / CONFIG_FILENAME, config_dir() / CONFIG_FILENAME]
    for path in candidates:
        if path.is_file():
            return path
    looked = ", ".join(str(p) for p in candidates)
    raise ConfigError(
        f"No dogg.toml found. Looked at $DOGG_CONFIG (unset), {looked}. Run `dogg init` to "
        "write one"
    )


def load_config(path: Path | None = None, cwd: Path | None = None) -> Config:
    path = path or find_config(cwd)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    return parse_config(text, source=path.resolve())


def secret_env_names(config: Config) -> list[str]:
    """Environment variables whose values are secrets and must never be written out."""
    # The MVP backends are CLIs that hold their own logins, so the list is fixed for now; it
    # takes the config so future HTTP backends can add their key variables.
    return sorted(["GITHUB_TOKEN", "LANGFUSE_SECRET_KEY"])
