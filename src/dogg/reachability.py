"""Whether each configured backend, executor and trace sink can be used (spec §11,
`dogg config check`)."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dogg.config import ClaudeCliBackend, CodexCliBackend, Config, ReplayBackend, secret_env_names
from dogg.secrets import Redactor
from dogg.tracing.langfuse_sink import LangfuseLike, langfuse_env_ready
from dogg.tracing.setup import KEY_NAMES, short_error

VERSION_TIMEOUT = 10.0


@dataclass(frozen=True)
class Reach:
    what: str  # "backend", "executor" or "tracing"
    name: str
    kind: str
    reachable: bool
    reason: str


def _version(binary: str) -> tuple[bool, str]:
    """(ok, version text or reason)."""
    path = shutil.which(binary)
    if path is None:
        return False, f"{binary} is not on PATH"
    try:
        done = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            errors="replace",  # odd bytes in a version line must not abort the whole check
            timeout=VERSION_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"`{binary} --version` failed: {exc}"
    if done.returncode != 0:
        return False, f"`{binary} --version` exited {done.returncode}"
    text = (done.stdout or done.stderr).strip().splitlines()
    return True, text[0] if text else "version unknown"


def check_backends(config: Config) -> list[Reach]:
    results = []
    for name, backend in config.backends.items():
        if isinstance(backend, ClaudeCliBackend | CodexCliBackend):
            ok, reason = _version(backend.binary)
        elif isinstance(backend, ReplayBackend):
            path = config.resolve_path(backend.fixtures)
            ok = path.is_dir()
            reason = f"fixtures at {path}" if ok else f"fixtures dir {path} does not exist"
        else:  # pragma: no cover - the union is closed
            ok, reason = False, "unknown backend kind"
        results.append(Reach("backend", name, backend.kind, ok, reason))
    return results


def configured_executors(config: Config) -> list[str]:
    names: list[str] = [config.executors.default]
    if config.executors.claude is not None and "claude" not in names:
        names.append("claude")
    return names


def check_executors(config: Config) -> list[Reach]:
    results = []
    for name in configured_executors(config):
        if name == "replay":
            results.append(Reach("executor", name, name, True, "needs no binary"))
            continue
        section = config.executors.claude
        ok, reason = _version(section.binary if section is not None else name)
        results.append(Reach("executor", name, name, ok, reason))
    return results


def _default_client() -> LangfuseLike:
    from dogg.tracing.langfuse_sink import default_client

    return default_client()


def check_langfuse(
    config: Config,
    online: bool = False,
    client_factory: Callable[[], LangfuseLike] | None = None,
) -> tuple[Reach, LangfuseLike | None]:
    """The Langfuse line, and the client when `--online` confirmed the keys."""

    def line(ok: bool, reason: str) -> Reach:
        return Reach("tracing", "langfuse", "langfuse_cloud", ok, reason)

    if config.tracing.langfuse == "off":
        return line(False, 'tracing.langfuse = "off"'), None
    if not langfuse_env_ready():
        missing = ", ".join(name for name in KEY_NAMES if not os.environ.get(name))
        return line(False, f"{missing} not set"), None
    host = os.environ.get("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")
    if not online:
        return line(True, f"keys are set (use --online to check them at {host})"), None
    try:
        client = (client_factory or _default_client)()
        if client.auth_check():
            return line(True, f"{host} accepted the keys"), client
        reason = "the auth check failed (wrong keys or host)"
    except Exception as exc:
        reason = f"the auth check failed ({short_error(exc)})"
    return line(False, Redactor.from_env(KEY_NAMES).text(f"{reason} at {host}")), None


CONFIRM_TIMEOUT = 30.0
CONFIRM_INTERVAL = 1.0


def _observation_exists(client: LangfuseLike, trace_id: str | None, timeout: float) -> bool:
    """Whether Langfuse has the config-check observation, read back through its v2 API.

    One attempt, bounded by `timeout` in total. The SDK's own retries are off (they honour
    Retry-After and could outlast the whole deadline), and because httpx's timeout applies to
    each network read rather than the whole response, the call runs in a daemon thread that is
    abandoned when time runs out. The caller's loop does the retrying."""
    api: Any = getattr(client, "api", None)
    if api is None or trace_id is None or timeout <= 0:
        return False
    outcome: list[object] = []

    def read() -> None:
        try:
            found = api.observations.get_many(
                trace_id=trace_id,
                name="config-check",
                fields="core",
                request_options={"max_retries": 0, "timeout_in_seconds": timeout},
            )
            outcome.append(bool(found.data))
        except Exception as exc:
            outcome.append(exc)

    worker = threading.Thread(target=read, name="dogg-config-check-read", daemon=True)
    worker.start()
    worker.join(timeout)
    if not outcome:
        raise TimeoutError(f"read did not finish within {timeout:.1f}s")
    result = outcome[0]
    if isinstance(result, Exception):
        raise result
    return bool(result)


def send_check_span(
    config: Config,
    client: LangfuseLike,
    *,
    confirm: Callable[[LangfuseLike, str | None, float], bool] | None = None,
    timeout: float | None = None,
    interval: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Send one `node` span named `config-check`, flush it, and wait until Langfuse has it.

    Unlike application tracing, which swallows export errors, this is a diagnostic, so any
    failure is raised. `flush()` does not report whether the export was accepted (the SDK
    ignores the exporter's result), so success means reading the observation back. Fields are
    redacted as the sink would redact them."""
    redactor = Redactor.from_env(secret_env_names(config))
    with client.start_as_current_observation(
        name="config-check",
        as_type="chain",
        input=redactor({"config": str(config.source)}),
        metadata={"project": None, "kind": "node"},
    ) as observation:
        observation.update(output={"valid": True})
        trace_id = getattr(observation, "trace_id", None)
    client.flush()
    check = confirm or _observation_exists
    timeout = CONFIRM_TIMEOUT if timeout is None else timeout
    interval = CONFIRM_INTERVAL if interval is None else interval
    deadline = time.monotonic() + timeout
    last_error = ""
    first = True
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 and not first:  # never start a read after the deadline
            raise RuntimeError(f"Langfuse did not show the span within {timeout:.0f}s{last_error}")
        first = False
        try:
            if check(client, trace_id, max(remaining, 0.0)):
                return
        except Exception as exc:  # a failed read is retried until the deadline
            last_error = f"; last read failed: {short_error(exc)}"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"Langfuse did not show the span within {timeout:.0f}s{last_error}")
        sleep(min(interval, remaining))
