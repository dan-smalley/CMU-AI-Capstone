"""The `claude` executor (spec §8.2, S25).

`claude -p` runs in the worktree with generated settings (`sandbox.py`), only dogg's executor MCP
server (for the permission-prompt tool), and an environment that is an allowlist. Never `--bare`,
which cannot use the user's own login. `--setting-sources ""` keeps the user's own settings out,
so an `allow` rule there cannot widen what the run may do; the generated file comes in through
`--settings`. Its stream-json events are normalized into the run's `events.jsonl` (§8.1).
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from dogg.backends.events import ToolStart, claude_tool_events
from dogg.executors.base import ExecContext, RunResult, RunStore
from dogg.executors.sandbox import generate_settings, private_dirs
from dogg.gitops import git
from dogg.models import TaskSpec

# Passed through to the run; everything else in dogg's environment stays behind (spec §8.2).
ENV_ALLOWLIST = (
    "PATH", "HOME", "LANG", "TERM",
    # What the CLI needs to find its own login and a temp dir on macOS and Linux.
    "USER", "LOGNAME", "SHELL", "TMPDIR", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME",
)  # fmt: skip
PERMISSION_TOOL = "mcp__executor__permission_prompt"
FIX_REPORT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "fixed": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "string"},
    },
    "required": ["fixed", "notes"],
    "additionalProperties": False,
}


# Set for every run: no bytecode caches in the worktree. dogg.foo commits all a run leaves
# (S31), and two parallel runs' `__pycache__/*.pyc` differ by timestamp, so a wave's merge
# conflicted on them in the live stage 3 build.
RUN_ENV = {"PYTHONDONTWRITEBYTECODE": "1"}


def run_env() -> dict[str, str]:
    allowed = {name: os.environ[name] for name in ENV_ALLOWLIST if name in os.environ}
    return {**allowed, **RUN_ENV}


def _kill_group(pid: int) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, sig)


class ClaudeExecutor:
    def __init__(self, ctx: ExecContext) -> None:
        self.ctx = ctx

    def _settings(self, worktree: Path) -> dict[str, Any]:
        """The run's settings, denying the CLI's own config dir wherever it is configured."""
        return generate_settings(
            worktree, self.ctx.allowlist, self._git_dir(), private_dirs(run_env())
        )

    def _git_dir(self) -> Path:
        """The repo's shared git dir, which a run's sandbox must not write (spec §8.2)."""
        common = git(self.ctx.repo, "rev-parse", "--git-common-dir").stdout.strip()
        path = Path(common)
        return (path if path.is_absolute() else self.ctx.repo / path).resolve()

    def _paths(self, run_id: str) -> tuple[Path, Path]:
        run_dir = self.ctx.state / "runs" / run_id
        return run_dir / "settings.json", run_dir / "mcp.json"

    def _mcp(self, run_id: str) -> dict[str, Any]:
        state = str(self.ctx.state.expanduser().resolve())
        command = [sys.executable, "-m", "dogg.cli", "mcp", "executor"]
        args = [*command[1:], "--tools", "permission_prompt", "--state", state]
        return {
            "mcpServers": {
                "executor": {"command": command[0], "args": args, "env": {"DOGG_RUN_ID": run_id}}
            }
        }

    def command(self, run_id: str, worktree: Path, *, fix: bool) -> list[str]:
        settings, mcp = self._paths(run_id)
        command = [
            self.ctx.claude_binary,
            "-p",
            "--output-format", "stream-json",
            "--verbose",
            "--settings", str(settings),
            "--setting-sources", "",
            "--mcp-config", str(mcp),
            "--strict-mcp-config",
            "--permission-prompt-tool", PERMISSION_TOOL,
            "--disable-slash-commands",
        ]  # fmt: skip
        if fix:
            command += ["--json-schema", json.dumps(FIX_REPORT_SCHEMA)]
        return command

    def preview(self, task: TaskSpec, run_id: str, worktree: Path) -> str:
        settings = self._settings(worktree)
        line = shlex.join(self.command(run_id, worktree, fix=task.task_ref.startswith("fix")))
        return f"$ cd {worktree}\n$ {line}\n\nsettings.json:\n{json.dumps(settings, indent=2)}"

    def run(
        self, task: TaskSpec, run_id: str, worktree: Path, store: RunStore, prompt: str
    ) -> RunResult:
        settings_path, mcp_path = self._paths(run_id)
        store.dir(run_id)
        settings_path.write_text(
            json.dumps(self._settings(worktree), indent=2),
            "utf-8",
        )
        mcp_path.write_text(json.dumps(self._mcp(run_id), indent=2), "utf-8")
        fix = task.task_ref.startswith("fix")
        proc = subprocess.Popen(
            self.command(run_id, worktree, fix=fix),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=worktree,
            env=run_env(),
            start_new_session=True,
        )
        with store.lock(run_id):
            (store.dir(run_id) / "pid").write_text(str(proc.pid), "utf-8")
            if store.cancelled(run_id):  # cancelled during launch
                _kill_group(proc.pid)
        timed_out = threading.Event()

        def stop_late() -> None:
            timed_out.set()
            _kill_group(proc.pid)

        timer = threading.Timer(self.ctx.timeout, stop_late)
        timer.start()
        stderr: list[str] = []
        reader = threading.Thread(target=lambda: stderr.extend(proc.stderr or []), daemon=True)
        reader.start()
        result: dict[str, Any] | None = None
        summary = ""
        try:
            assert proc.stdin and proc.stdout
            with contextlib.suppress(BrokenPipeError):
                proc.stdin.write(prompt)
                proc.stdin.close()
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "result":
                    result = event
                    store.append_event(run_id, "final", _final(event))
                    continue
                summary = self._record(store, run_id, event) or summary
            proc.wait()
        finally:
            timer.cancel()
            _kill_group(proc.pid)  # anything left in its group, such as the MCP server
            reader.join(timeout=5)
            (store.dir(run_id) / "pid").unlink(missing_ok=True)
        if timed_out.is_set():
            error = f"stopped after {self.ctx.timeout:.0f}s"
            store.append_event(run_id, "error", {"error": error})
            return RunResult(status="failed", summary=summary, error=error)
        if result is None or result.get("is_error"):
            error = str((result or {}).get("result") or "".join(stderr).strip()[-500:])
            error = error or f"claude exited {proc.returncode} with no result"
            store.append_event(run_id, "error", {"error": error})
            return RunResult(status="failed", summary=summary, error=error)
        report = result.get("structured_output") if fix else None
        if fix and not isinstance(report, dict):
            report = {"fixed": [], "notes": "the run gave no report"}
        return RunResult(
            status="succeeded", summary=str(result.get("result") or summary), report=report
        )

    @staticmethod
    def _record(store: RunStore, run_id: str, event: dict[str, Any]) -> str | None:
        """Normalize one stream-json event (spec §8.1); returns the text of a message."""
        text: str | None = None
        if event.get("type") == "assistant":
            for block in (event.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                    text = str(block["text"])
                    store.append_event(run_id, "message", {"text": text})
        for tool in claude_tool_events(event):
            if isinstance(tool, ToolStart):
                store.append_event(
                    run_id,
                    "tool_call",
                    {
                        "id": tool.id,
                        "name": tool.name,
                        "server": tool.server,
                        "input": tool.arguments,
                    },
                )
            else:
                store.append_event(
                    run_id,
                    "tool_result",
                    {"id": tool.id, "error": tool.error, "result": _short(tool.result)},
                )
        return text


def _short(value: Any, limit: int = 2000) -> Any:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= limit else text[:limit] + "…"


def _final(event: dict[str, Any]) -> dict[str, Any]:
    keep = ("subtype", "is_error", "result", "num_turns", "total_cost_usd", "duration_ms")
    return {key: event.get(key) for key in keep if key in event}
