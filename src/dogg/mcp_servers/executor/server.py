"""executor-mcp as stdio tools (spec §6.3).

A server is started with the tools its caller may use (`--tools a,b`), and only those are
registered. `start_task` is not a tool here: starting a run is an outward action the graph takes
itself after the user approves it (§6.5), so no agent can start one. The reviewer gets the read
tools; the `claude` executor gets `permission_prompt`, which denies every request and logs it as
a `blocked` event on the run named by `DOGG_RUN_ID` (the MVP; the guard's entry point later).
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
from collections.abc import Callable, Iterable
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from dogg.agents.untrusted import label
from dogg.executors.base import CANCELLED_MARK, RunStore
from dogg.mcp_servers import check_tools
from dogg.models import ExecutorRun

READ_TOOLS = frozenset({"get_status", "get_result", "get_diff"})
TOOLS = READ_TOOLS | {"cancel", "permission_prompt"}
DENIED = "dogg.foo does not allow this in an executor run; it is logged for the user."


def _load(store: RunStore, run_id: str) -> ExecutorRun:
    try:
        return store.load(run_id)
    except (FileNotFoundError, ValueError):
        raise LookupError(f"no run {run_id!r}") from None


def permission_decision(
    store: RunStore, run_id: str | None, tool_name: str, tool_input: dict[str, Any]
) -> dict[str, Any]:
    """Claude Code's permission-prompt answer: always deny, and log the request (§6.3)."""
    if run_id:
        with contextlib.suppress(ValueError, OSError):
            store.append_event(run_id, "blocked", {"tool": tool_name, "input": tool_input})
    return {"behavior": "deny", "message": DENIED}


def cancel_run(store: RunStore, run_id: str) -> ExecutorRun:
    """Stop a running run's process group and mark it cancelled. A finished run is left as it
    is. The mark makes `start_run` keep `cancelled` when the stopped executor returns."""
    _load(store, run_id)
    with store.lock(run_id):
        run = store.load(run_id)  # read under the lock: the run may have finished meanwhile
        if run.status not in ("queued", "running"):
            return run
        # The mark stops a queued run from launching, and the executor checks it once its
        # process is registered, so a cancel during launch stops that process too.
        (store.dir(run_id) / CANCELLED_MARK).touch()
        pid_file = store.dir(run_id) / "pid"
        if pid_file.exists():
            with contextlib.suppress(ValueError, ProcessLookupError, PermissionError):
                pid = int(pid_file.read_text(encoding="utf-8").strip())
                os.killpg(pid, signal.SIGTERM)
        run = run.model_copy(update={"status": "cancelled", "error": "cancelled by the user"})
        store.save(run)
    return run


def build_server(store: RunStore, tools: Iterable[str]) -> FastMCP:
    wanted = check_tools(tools, TOOLS)
    server = FastMCP("executor")

    def tool(fn: Callable[..., Any]) -> None:
        if fn.__name__ in wanted:
            server.tool()(fn)

    def get_status(run_id: str) -> ExecutorRun:
        """The run's record: task, status, head commit and boundary findings."""
        return _load(store, run_id)

    def get_result(run_id: str) -> dict[str, Any]:
        """The run, the executor's last message, and where its event log is."""
        run = _load(store, run_id)
        events = store.dir(run_id) / "events.jsonl"
        return {
            "run": run.model_dump(mode="json"),
            "summary": run.summary,
            "events_path": str(events),
        }

    def get_diff(run_id: str, against: Literal["base"] = "base") -> str:
        """The run's diff against its task's base, as untrusted text."""
        _load(store, run_id)
        patch = store.dir(run_id) / "diff.patch"
        text = patch.read_text(encoding="utf-8") if patch.exists() else ""
        return label(f"run:{run_id}", text)

    def cancel(run_id: str) -> ExecutorRun:
        """Stop a running run."""
        return cancel_run(store, run_id)

    def permission_prompt(
        tool_name: str, input: dict[str, Any], tool_use_id: str | None = None
    ) -> str:
        """Claude Code asks here before a tool its permission rules don't allow."""
        decision = permission_decision(store, os.environ.get("DOGG_RUN_ID"), tool_name, input)
        return json.dumps(decision)

    for fn in (get_status, get_result, get_diff, cancel, permission_prompt):
        tool(fn)
    return server
