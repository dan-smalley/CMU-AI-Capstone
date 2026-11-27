"""Pins what stage 0's spike saw (spec §18 rows 1-2) for stage 2's stream-json parser."""

from __future__ import annotations

import json
from pathlib import Path

DATA = Path(__file__).parent / "data" / "claude-stream-json-structured.jsonl"


def test_structured_output_on_final_result_event() -> None:
    events = [json.loads(line) for line in DATA.read_text().splitlines()]
    final = events[-1]
    assert final["type"] == "result" and final["subtype"] == "success"
    assert final["structured_output"] == {"answer": 5, "word": "blue"}
    assert json.loads(final["result"]) == final["structured_output"]


def test_structured_output_arrives_as_a_tool_call() -> None:
    events = [json.loads(line) for line in DATA.read_text().splitlines()]
    init = events[0]
    assert init["subtype"] == "init" and init["tools"] == ["StructuredOutput"]
    tool_uses = [
        block
        for event in events
        if event["type"] == "assistant"
        for block in event["message"]["content"]
        if block["type"] == "tool_use"
    ]
    assert [block["name"] for block in tool_uses] == ["StructuredOutput"]
