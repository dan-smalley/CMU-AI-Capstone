"""mcp_servers."""

from __future__ import annotations

from collections.abc import Iterable


def check_tools(names: Iterable[str], known: Iterable[str]) -> set[str]:
    """The named tools, or a startup error naming any this server does not have (§6.5)."""
    wanted, known = set(names), set(known)
    unknown = sorted(wanted - known)
    if unknown:
        raise ValueError(
            f"Unknown tool(s): {', '.join(unknown)}. Known tools: {', '.join(sorted(known))}"
        )
    return wanted
