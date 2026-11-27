"""Shared by the fake `claude` and `codex` scripts (Task 2.3). Standard library only.

Env:
  FAKE_CLI_SCENARIO  which canned stream to play; "a,b" plays a on the first call, b after
  FAKE_CLI_LOG       a directory; each call writes call-<n>.json with argv, stdin and files
  FAKE_CLI_OUTPUT    the JSON answer for the "ok" scenarios
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def call_number() -> int:
    log = Path(os.environ["FAKE_CLI_LOG"])
    log.mkdir(parents=True, exist_ok=True)
    return len(list(log.glob("call-*.json"))) + 1


def scenario(n: int) -> str:
    names = os.environ.get("FAKE_CLI_SCENARIO", "ok").split(",")
    return names[min(n, len(names)) - 1]


def log_call(n: int, stdin: str, files: dict[str, str | None]) -> None:
    record = {
        "argv": sys.argv[1:],
        "stdin": stdin,
        "files": files,
        "cwd": os.getcwd(),
        "effort_env": os.environ.get("CLAUDE_CODE_EFFORT_LEVEL"),
    }
    (Path(os.environ["FAKE_CLI_LOG"]) / f"call-{n}.json").write_text(json.dumps(record))


def emit(event: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def answer() -> dict[str, object]:
    value: dict[str, object] = json.loads(os.environ.get("FAKE_CLI_OUTPUT", '{"answer": "ok"}'))
    return value


def read_file(path: str | None) -> str | None:
    return Path(path).read_text() if path and Path(path).is_file() else None


def start_stubborn_child() -> None:
    """A stand-in MCP server that ignores SIGTERM; its pid goes to FAKE_CLI_LOG/child.pid.
    Returns only once the child has installed its handler, so the test really checks that a
    SIGTERM-ignoring child is killed."""
    import subprocess
    import time

    ready = Path(os.environ["FAKE_CLI_LOG"]) / "child.ready"
    code = (
        "import signal, sys, time, pathlib; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "pathlib.Path(sys.argv[1]).write_text('ok'); time.sleep(60)"
    )
    proc = subprocess.Popen([sys.executable, "-c", code, str(ready)])
    deadline = time.monotonic() + 10
    while not ready.exists():
        if time.monotonic() > deadline:
            raise SystemExit("the stubborn child never became ready")
        time.sleep(0.01)
    (Path(os.environ["FAKE_CLI_LOG"]) / "child.pid").write_text(str(proc.pid))
