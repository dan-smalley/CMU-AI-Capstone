"""Wire tracing up from config, once, at startup (spec §13, S23)."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path

from dogg.config import Config, ConfigError, secret_env_names
from dogg.secrets import Redactor
from dogg.tracing.langfuse_sink import (
    LangfuseLike,
    LangfuseSink,
    default_client,
    langfuse_env_ready,
)
from dogg.tracing.spans import JsonlWriter, configure, current_sink

logger = logging.getLogger(__name__)

KEY_NAMES = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")


def short_error(exc: Exception) -> str:
    """The server's message when the SDK error carries one, not its whole response dump."""
    body = getattr(exc, "body", None)
    message = body.get("message") if isinstance(body, dict) else None
    status = getattr(exc, "status_code", None)
    if isinstance(message, str):
        return f"HTTP {status}: {message}" if status else message
    first_line = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    return first_line[:200]


def _langfuse_sink(
    config: Config, redactor: Redactor, client_factory: Callable[[], LangfuseLike]
) -> LangfuseSink | None:
    """The sink, or None when Langfuse is not used. `"on"` turns every reason into an error."""
    mode = config.tracing.langfuse
    if mode == "off":
        return None
    if not langfuse_env_ready():
        missing = ", ".join(name for name in KEY_NAMES if not os.environ.get(name))
        reason = f"{missing} not set"
    else:
        try:
            client = client_factory()
            if client.auth_check():
                return LangfuseSink(client, redactor)
            reason = "the auth check failed (wrong keys or host)"
        except Exception as exc:
            reason = f"the auth check failed ({short_error(exc)})"
        host = os.environ.get("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")
        reason = f"{reason} at {host}"
    reason = redactor.text(reason)
    if mode == "on":
        raise ConfigError(f'tracing.langfuse = "on", but {reason}')
    logger.warning("Langfuse export is off for this run: %s", reason)
    return None


def setup_tracing(
    config: Config,
    state_dir: Path,
    client_factory: Callable[[], LangfuseLike] = default_client,
) -> tuple[JsonlWriter | None, LangfuseSink | None]:
    """Decide once where spans go. Langfuse is used when `[tracing] langfuse` allows it and the
    host accepts the keys; JSONL is written when `jsonl = true` or Langfuse is not used, so spans
    always land somewhere. An outage after startup is not re-checked: export errors are logged
    and swallowed, and with `jsonl = false` those spans are lost."""
    redactor = Redactor.from_env(secret_env_names(config))
    sink = _langfuse_sink(config, redactor, client_factory)
    writer = None
    if config.tracing.jsonl or sink is None:
        writer = JsonlWriter(state_dir / "traces", redactor)
    configure(writer, sink)
    return writer, sink


def shutdown_tracing() -> None:
    """Flush whatever the sink still holds and stop recording. The CLI calls this on exit."""
    sink = current_sink()
    if sink is not None:
        try:
            sink.flush()
        except Exception as exc:
            # The SDK's error can carry request data; redact it like every other trace log line.
            redactor = getattr(sink, "redactor", None)
            if not isinstance(redactor, Redactor):
                redactor = Redactor.from_env(KEY_NAMES)
            logger.warning("could not flush trace spans to Langfuse: %s", redactor.text(str(exc)))
    configure(None)
