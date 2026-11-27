"""Tool-call spans that open when the call starts and close when its result arrives.

A call's span is detached: it nests under the agent's span without becoming current, because
other calls can start and end while it is open. The activity pane shows it as active for as
long as the call really runs.
"""

from __future__ import annotations

from typing import Any

from dogg.tracing.spans import Span, finish_span, start_span

# Which MCP server serves each tool, for calls whose server was not recorded (replays).
TOOL_SERVERS: dict[str, str] = {
    **dict.fromkeys(
        (
            "search_docs",
            "list_decisions",
            "get_decision",
            "get_gate_status",
            "list_docs",
            "add_decision",
            "record_decision",
            "set_doc_lifecycle",
        ),
        "ledger",
    ),
    **dict.fromkeys(
        (
            "list_review_threads",
            "get_pr_state",
            "find_pr",
            "list_commits_since_review",
            "reply_to_thread",
            "file_deferred_issue",
            "list_issues",
        ),
        "github",
    ),
    **dict.fromkeys(
        ("get_status", "get_result", "get_diff", "cancel", "permission_prompt"), "executor"
    ),
}


class ToolSpans:
    """Open tool spans by call ID."""

    def __init__(self, replay: bool = False) -> None:
        self.replay = replay
        self._open: dict[str, Span] = {}

    def start(
        self,
        call_id: str,
        name: str,
        server: str | None,
        arguments: dict[str, Any],
        *,
        replay: bool | None = None,
    ) -> None:
        if call_id in self._open:
            return
        self._open[call_id] = start_span(
            "tool",
            name,
            input=arguments,
            replay=self.replay if replay is None else replay,
            attrs={"server": server or TOOL_SERVERS.get(name, "")},
            current=False,
        )

    def end(self, call_id: str, result: Any, error: str | None = None) -> None:
        opened = self._open.pop(call_id, None)
        if opened is None:
            return
        opened.output = result
        finish_span(opened, error)

    def close_all(self, error: str) -> None:
        """Close every call still open, as failed: the agent stopped before it returned."""
        for call_id in list(self._open):
            self.end(call_id, None, error)
