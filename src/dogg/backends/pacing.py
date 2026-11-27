"""Pacing replayed work so it can be watched (the activity pane, S39).

A replay returns at once, so on screen it would flash past. With `[replay] pace` above zero, a
replayed agent call waits `pace * agent_call` seconds and each of its tool calls `pace *
tool_call`, each wait capped at `max_wait`. The recordings hold no durations, so these flat
values stand in for them. Live calls are never paced.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Pacing:
    pace: float = 0.0
    agent_call: float = 2.0
    tool_call: float = 0.4
    max_wait: float = 8.0
    sleep: Callable[[float], None] = field(default=time.sleep, compare=False)

    def tool_wait(self) -> float:
        return min(self.pace * self.tool_call, self.max_wait)

    def call_wait(self, tool_count: int) -> float:
        """What is left of the agent call's wait after its tool calls' waits."""
        whole = min(self.pace * self.agent_call, self.max_wait)
        return max(whole - tool_count * self.tool_wait(), 0.0)

    def wait(self, seconds: float) -> None:
        if seconds > 0:
            self.sleep(seconds)


_pacing = Pacing()


def configure_pacing(pacing: Pacing) -> None:
    global _pacing
    _pacing = pacing


def current_pacing() -> Pacing:
    return _pacing
