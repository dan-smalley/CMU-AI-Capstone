"""Task 2.3: the `claude_cli` and `codex_cli` backends, run against fake CLIs in `tests/fakes/`."""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, Field

from dogg import config, tracing
from dogg.backends import (
    BackendError,
    BackendRequest,
    McpServerSpec,
    Prompt,
    RateLimited,
    RecordingBackend,
    SchemaError,
    StepLimitReached,
    ToolError,
    build_backend,
    run_on,
)
from dogg.backends.claude_cli import ClaudeCliBackend
from dogg.backends.codex_cli import CodexCliBackend, restore_optional, strict_schema
from dogg.backends.replay import fixture_path

FAKES = Path(__file__).resolve().parent / "fakes"
SERVERS = [
    McpServerSpec(
        name="github",
        command=["dogg", "mcp", "github", "--tools", "list_issues,find_pr"],
        tools=("list_issues", "find_pr"),
    ),
    McpServerSpec(name="ledger", command=["dogg", "mcp", "ledger"], tools=("search_docs",)),
]


class In(BaseModel):
    thread: str


class Draft(BaseModel):
    title: str
    body: str


class Out(BaseModel):
    answer: str
    note: str | None = None
    tags: list[str] = Field(default_factory=list)
    draft: Draft | None = None


PROMPT = Prompt("triage", "You triage review threads.")


def _request(**overrides: Any) -> BackendRequest:
    fields: dict[str, Any] = {
        "role": "triage",
        "prompt": PROMPT,
        "input": In(thread='<untrusted source="thread:T1">\nfix it\n</untrusted>'),
        "output": Out,
        "tools": ("list_issues",),
        "max_steps": 3,
    }
    return BackendRequest(**(fields | overrides))


def _claude() -> ClaudeCliBackend:
    cfg = config.ClaudeCliBackend(kind="claude_cli", binary=str(FAKES / "claude"))
    return ClaudeCliBackend("claude", cfg, SERVERS)


def _codex() -> CodexCliBackend:
    cfg = config.CodexCliBackend(kind="codex_cli", binary=str(FAKES / "codex"), model="gpt-test")
    return CodexCliBackend("codex", cfg, SERVERS)


BACKENDS = {"claude": _claude, "codex": _codex}


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    log = tmp_path / "calls"
    monkeypatch.setenv("FAKE_CLI_LOG", str(log))
    monkeypatch.setenv("FAKE_CLI_OUTPUT", json.dumps({"answer": "fix"}))
    yield log


def _calls(log: Path) -> list[dict[str, Any]]:
    return [json.loads(p.read_text()) for p in sorted(log.glob("call-*.json"))]


def _scenario(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("FAKE_CLI_SCENARIO", name)


@pytest.mark.parametrize("which", BACKENDS)
def test_structured_output_is_returned(
    which: str, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "ok")
    response = BACKENDS[which]().call(_request())
    assert response.output == {"answer": "fix"}
    assert response.tokens_in and response.tokens_out
    (call,) = _calls(fake)
    # The prompt goes on stdin: the role prompt, then the labelled input.
    assert call["stdin"].startswith("You triage review threads.")
    assert '<untrusted source=\\"thread:T1\\">' in call["stdin"]


def test_claude_reports_cost_and_model(fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _scenario(monkeypatch, "ok")
    response = _claude().call(_request())
    assert response.model == "claude-test"
    assert response.cost_usd == 0.01
    assert response.tokens_in == 18  # input plus cache reads and writes


@pytest.mark.parametrize("which", BACKENDS)
def test_a_missing_answer_gets_the_one_retry(
    which: str, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "missing,ok")
    assert run_on(BACKENDS[which](), _request(), Out) == Out(answer="fix")
    first, second = _calls(fake)
    assert "did not match" not in first["stdin"]
    assert "did not match" in second["stdin"]  # the retry carries the feedback


@pytest.mark.parametrize("which", BACKENDS)
def test_a_second_miss_is_a_schema_error(
    which: str, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "missing")
    with pytest.raises(SchemaError):
        run_on(BACKENDS[which](), _request(), Out)
    assert len(_calls(fake)) == 2


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed child the init process has not reaped yet is a zombie, not running.
    status = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(status.stdout.strip()) and not status.stdout.strip().startswith("Z")


@pytest.mark.parametrize("which", BACKENDS)
def test_the_process_is_stopped_at_the_step_limit(
    which: str, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "wander")
    started = time.monotonic()
    with pytest.raises(StepLimitReached) as info:
        BACKENDS[which]().call(_request(max_steps=3))
    assert time.monotonic() - started < 15  # the fake sleeps 30s after its calls
    # Its child, standing in for an MCP server that ignores SIGTERM, is gone too.
    pid = int((fake / "child.pid").read_text())
    deadline = time.monotonic() + 5
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(pid)
    assert info.value.max_steps == 3
    assert [c.name for c in info.value.calls] == ["list_issues"] * 3
    assert [c.arguments["n"] for c in info.value.calls] == [1, 2, 3]
    assert info.value.calls[0].result == [{"number": 1}]


@pytest.mark.parametrize("which", BACKENDS)
def test_a_usage_limit_is_rate_limited(
    which: str, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "limited")
    with pytest.raises(RateLimited):
        BACKENDS[which]().call(_request())


@pytest.mark.parametrize("which", BACKENDS)
def test_rate_limit_words_in_a_good_answer_do_not_fall_back(
    which: str, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "ok")
    text = "Retry with backoff when the API returns 429: rate limit reached, usage limit"
    monkeypatch.setenv("FAKE_CLI_OUTPUT", json.dumps({"answer": text}))
    assert BACKENDS[which]().call(_request()).output == {"answer": text}


@pytest.mark.parametrize("which", BACKENDS)
def test_a_failed_tool_call_is_a_tool_error_despite_an_answer(
    which: str, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "tool_fails")
    with pytest.raises(ToolError, match="list_issues: boom"):
        BACKENDS[which]().call(_request())


def test_an_empty_tool_error_still_counts() -> None:
    from dogg.backends.events import StepCounter, ToolEnd, ToolStart

    counter = StepCounter("triage", 3)
    counter.feed(ToolStart("t1", "list_issues", {}))
    counter.feed(ToolEnd("t1", "", ""))
    assert counter.failed == [("list_issues", "(no message)")]
    assert counter.calls[0].result == {"error": ""}


def test_a_failed_exit_after_a_good_answer_is_not_a_rate_limit(
    fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "ok_then_exit_1")
    monkeypatch.setenv("FAKE_CLI_OUTPUT", json.dumps({"answer": "rate limit reached, 429"}))
    with pytest.raises(BackendError) as info:
        _claude().call(_request())
    assert not isinstance(info.value, RateLimited)


@pytest.mark.parametrize("which", BACKENDS)
def test_any_other_failure_is_a_backend_error(
    which: str, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "broken")
    with pytest.raises(BackendError, match="something unexpected broke") as info:
        BACKENDS[which]().call(_request())
    assert not isinstance(info.value, RateLimited)


def test_claude_runs_with_only_the_allow_listed_tools(
    fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "ok")
    _claude().call(_request(tools=("list_issues", "search_docs")))
    (call,) = _calls(fake)
    argv = call["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert (
        argv[argv.index("--allowedTools") + 1]
        == "mcp__github__list_issues,mcp__ledger__search_docs"
    )
    assert argv[argv.index("--disallowedTools") + 1] == "mcp__github__find_pr"
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--setting-sources") + 1] == ""  # no user hooks or plugins
    servers = json.loads(call["files"]["mcp_config"])["mcpServers"]
    assert servers["github"] == {"command": "dogg", "args": SERVERS[0].command[1:]}
    assert set(servers) == {"github", "ledger"}


def test_claude_with_no_tools_allows_none(fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _scenario(monkeypatch, "ok")
    _claude().call(_request(tools=(), max_steps=None))
    (call,) = _calls(fake)
    assert "--allowedTools" not in call["argv"]


def test_the_generated_files_are_deleted(fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _scenario(monkeypatch, "ok")
    _claude().call(_request())
    _codex().call(_request())
    claude_call, codex_call = _calls(fake)
    mcp = claude_call["argv"][claude_call["argv"].index("--mcp-config") + 1]
    schema = codex_call["argv"][codex_call["argv"].index("--output-schema") + 1]
    out = codex_call["argv"][codex_call["argv"].index("-o") + 1]
    assert claude_call["files"]["mcp_config"] is not None
    assert not Path(mcp).exists()
    assert not Path(schema).exists() and not Path(out).exists()


def test_an_unknown_tool_is_refused_before_launch(
    fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for backend in (_claude(), _codex()):
        with pytest.raises(BackendError, match="reply_to_thread"):
            backend.call(_request(tools=("reply_to_thread",)))
    assert _calls(fake) == []


def test_codex_runs_with_only_the_allow_listed_tools(
    fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "ok")
    _codex().call(_request(tools=("list_issues",)))
    (call,) = _calls(fake)
    argv = call["argv"]
    settings = [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]
    assert 'web_search="disabled"' in settings
    for feature in ("shell_tool", "apps", "plugins", "browser_use", "computer_use", "view_image"):
        assert f"features.{feature}=false" in settings
    assert 'mcp_servers.github.command="dogg"' in settings
    assert 'mcp_servers.github.args=["mcp", "github", "--tools", "list_issues,find_pr"]' in settings
    assert "mcp_servers.github.required=true" in settings
    approved = [s for s in settings if s.endswith('approval_mode="approve"')]
    assert approved == ['mcp_servers.github.tools.list_issues.approval_mode="approve"']
    # find_pr is on the github server but not in the request, so Codex never sees it.
    assert 'mcp_servers.github.enabled_tools=["list_issues"]' in settings
    assert "mcp_servers.ledger.enabled_tools=[]" in settings
    assert "--ignore-user-config" in argv
    assert argv[argv.index("-m") + 1] == "gpt-test"
    assert argv[argv.index("-s") + 1] == "read-only"


def test_configured_effort_drops_an_inherited_effort_variable(
    fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLAUDE_CODE_EFFORT_LEVEL would override --effort, so a configured effort removes it."""
    _scenario(monkeypatch, "ok")
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "max")
    cfg = config.ClaudeCliBackend(kind="claude_cli", binary=str(FAKES / "claude"), effort="low")
    ClaudeCliBackend("claude", cfg, SERVERS).call(_request())
    (call,) = _calls(fake)
    assert call["effort_env"] is None


def test_unset_effort_keeps_an_inherited_effort_variable(
    fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "ok")
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "high")
    cfg = config.ClaudeCliBackend(kind="claude_cli", binary=str(FAKES / "claude"))
    ClaudeCliBackend("claude", cfg, SERVERS).call(_request())
    (call,) = _calls(fake)
    assert call["effort_env"] == "high"


def test_claude_passes_effort(fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _scenario(monkeypatch, "ok")
    cfg = config.ClaudeCliBackend(kind="claude_cli", binary=str(FAKES / "claude"), effort="medium")
    ClaudeCliBackend("claude", cfg, SERVERS).call(_request())
    (call,) = _calls(fake)
    argv = call["argv"]
    assert argv[argv.index("--effort") + 1] == "medium"


def test_codex_passes_effort(fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _scenario(monkeypatch, "ok")
    cfg = config.CodexCliBackend(
        kind="codex_cli", binary=str(FAKES / "codex"), model="gpt-test", effort="medium"
    )
    CodexCliBackend("codex", cfg, SERVERS).call(_request())
    (call,) = _calls(fake)
    argv = call["argv"]
    settings = [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]
    assert 'model_reasoning_effort="medium"' in settings


def test_no_effort_sends_no_effort_flag(fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _scenario(monkeypatch, "ok")
    _claude().call(_request())
    _codex().call(_request())
    claude, codex = _calls(fake)
    assert "--effort" not in claude["argv"]
    assert not any(a.startswith("model_reasoning_effort") for a in codex["argv"])


def test_codex_gets_a_strict_schema_and_its_nulls_are_dropped(
    fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenario(monkeypatch, "nulls")
    assert run_on(_codex(), _request(), Out) == Out(answer="fix")
    (call,) = _calls(fake)
    schema = json.loads(call["files"]["output_schema"])
    assert schema["additionalProperties"] is False
    assert sorted(schema["required"]) == ["answer", "draft", "note", "tags"]
    assert "default" not in json.dumps(schema)


def test_restore_picks_the_union_branch_the_value_fits() -> None:
    from typing import Literal

    class A(BaseModel):
        kind: Literal["a"]
        x: int
        extra: str | None = None

    class B(BaseModel):
        kind: Literal["b"]
        note: str | None  # required, nullable

    class Item(BaseModel):
        name: str
        note: str | None  # required, nullable
        hint: str | None = None

    class Holder(BaseModel):
        result: A | B
        items: list[Item] | None = None

    value = {
        "result": {"kind": "b", "note": None},
        "items": [{"name": "n", "note": None, "hint": None}],
    }
    restored = restore_optional(value, Holder)
    assert restored == {
        "result": {"kind": "b", "note": None},
        "items": [{"name": "n", "note": None}],
    }
    assert Holder.model_validate(restored).result == B(kind="b", note=None)


def test_restore_matches_union_branches_by_value_type() -> None:
    class A(BaseModel):
        x: int
        note: str | None = None

    class B(BaseModel):
        x: str
        note: str | None  # required, nullable

    class Holder(BaseModel):
        result: A | B

    restored = restore_optional({"result": {"x": "word", "note": None}}, Holder)
    assert restored == {"result": {"x": "word", "note": None}}
    assert Holder.model_validate(restored).result == B(x="word", note=None)
    # An A value still loses its optional null.
    assert restore_optional({"result": {"x": 1, "note": None}}, Holder) == {"result": {"x": 1}}


def test_restore_respects_constraints_when_picking_a_branch() -> None:
    class A(BaseModel):
        x: int = Field(ge=10)
        note: str | None = None

    class B(BaseModel):
        x: int
        note: str | None  # required, nullable

    class Holder(BaseModel):
        result: A | B

    restored = restore_optional({"result": {"x": 1, "note": None}}, Holder)
    assert Holder.model_validate(restored).result == B(x=1, note=None)
    assert restore_optional({"result": {"x": 12, "note": None}}, Holder) == {"result": {"x": 12}}


def test_restore_checks_formats_when_picking_a_branch() -> None:
    from datetime import date

    class A(BaseModel):
        x: date
        note: str | None = None

    class B(BaseModel):
        x: str
        note: str | None  # required, nullable

    class Holder(BaseModel):
        result: A | B

    restored = restore_optional({"result": {"x": "not a date", "note": None}}, Holder)
    assert Holder.model_validate(restored).result == B(x="not a date", note=None)
    dated = restore_optional({"result": {"x": "2026-11-22", "note": None}}, Holder)
    assert dated == {"result": {"x": "2026-11-22"}}


def test_strict_schema_keeps_a_field_named_default() -> None:
    class WithDefault(BaseModel):
        default: str
        other: int = 0

    schema = strict_schema(WithDefault)
    assert set(schema["properties"]) == {"default", "other"}
    assert sorted(schema["required"]) == ["default", "other"]
    assert "default" not in schema["properties"]["other"]["anyOf"][0]


def test_strict_schema_reaches_nested_models() -> None:
    schema = strict_schema(Out)
    draft = schema["$defs"]["Draft"]
    assert draft["additionalProperties"] is False
    assert sorted(draft["required"]) == ["body", "title"]
    value = {"answer": "a", "note": None, "tags": None, "draft": {"title": "t", "body": "b"}}
    assert restore_optional(value, Out) == {"answer": "a", "draft": {"title": "t", "body": "b"}}


def _records(traces: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for path in sorted(traces.glob("*.jsonl"))
        for line in path.read_text().splitlines()
    ]


@pytest.mark.parametrize("which", BACKENDS)
def test_each_tool_call_is_a_child_span_of_the_attempt(
    which: str, fake: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _scenario(monkeypatch, "ok")
    tracing.configure(tracing.JsonlWriter(tmp_path / "traces"))
    run_on(BACKENDS[which](), _request(), Out)
    records = _records(tmp_path / "traces")
    (llm,) = [r for r in records if r["kind"] == "llm"]
    (tool,) = [r for r in records if r["kind"] == "tool"]
    assert tool["parent_id"] == llm["span_id"]
    assert tool["name"] == "list_issues"
    assert tool["input"] == {"repo": "sample", "n": 1}


def test_the_recorder_redacts_what_it_writes(
    fake: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _scenario(monkeypatch, "ok")
    token = "sk-ant-" + "a1B2" * 8
    monkeypatch.setenv("FAKE_CLI_OUTPUT", json.dumps({"answer": f"use {token}"}))
    request = _request(input=In(thread=f"my key is {token}"))
    response = RecordingBackend(_claude(), tmp_path / "agents").call(request)
    assert token in response.output["answer"]  # the caller still gets the real answer
    written = fixture_path(tmp_path / "agents", request).read_text()
    assert token not in written
    assert "[redacted]" in written


def test_build_backend_by_name(tmp_path: Path) -> None:
    cfg = config.Config.model_validate(
        {
            "backends": {
                "claude": {"kind": "claude_cli"},
                "codex": {"kind": "codex_cli"},
                "replay": {"kind": "replay", "fixtures": str(tmp_path)},
            },
            "roles": {"triage": ["claude", "codex"]},
        }
    )
    assert isinstance(build_backend("claude", cfg, SERVERS), ClaudeCliBackend)
    assert isinstance(build_backend("codex", cfg, SERVERS), CodexCliBackend)
    assert build_backend("replay", cfg, SERVERS).name == "replay"
    with pytest.raises(BackendError, match="nope"):
        build_backend("nope", cfg, SERVERS)


LIVE = pytest.mark.skipif(os.environ.get("DOGG_LIVE_CLI") != "1", reason="DOGG_LIVE_CLI=1")


class Trivial(BaseModel):
    sum: int
    note: str | None = None


@pytest.mark.live
@LIVE
@pytest.mark.parametrize("which", ["claude_cli", "codex_cli"])
def test_live_cli_answers_a_trivial_schema(which: str) -> None:
    backend: ClaudeCliBackend | CodexCliBackend
    if which == "claude_cli":
        backend = ClaudeCliBackend("claude", config.ClaudeCliBackend(kind="claude_cli"), [])
    else:
        backend = CodexCliBackend("codex", config.CodexCliBackend(kind="codex_cli"), [])
    request = BackendRequest(
        role="live",
        prompt=Prompt("live", "Add the two numbers in the input. Leave note empty."),
        input=In(thread="2 + 5"),
        output=Trivial,
    )
    assert run_on(backend, request, Trivial).sum == 7


# --- Tool spans for the activity pane ---


def _tool_records(seq: int, phase: str) -> list[dict[str, Any]]:
    events, _ = tracing.FEED.since(seq)
    return [e.record for e in events if e.phase == phase and e.record["kind"] == "tool"]


def test_tool_span_opens_at_start(tmp_path: Path) -> None:
    from dogg.backends.events import StepCounter, ToolEnd, ToolStart

    tracing.configure(tracing.JsonlWriter(tmp_path))
    seq = tracing.FEED.latest()
    counter = StepCounter("triage", 3)
    counter.feed(ToolStart("1", "search_docs", {"query": "auth"}, server="ledger"))
    (opened,) = [r for r in tracing.FEED.open_spans() if r["kind"] == "tool"]
    assert opened["name"] == "search_docs"
    assert opened["attrs"]["server"] == "ledger"
    counter.feed(ToolEnd("1", {"hits": 2}))
    assert not [r for r in tracing.FEED.open_spans() if r["kind"] == "tool"]
    (ended,) = _tool_records(seq, "ended")
    assert ended["output"] == {"hits": 2}


def test_parallel_tool_calls_close_independently(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from dogg.backends.events import StepCounter, ToolEnd, ToolStart

    tracing.configure(tracing.JsonlWriter(tmp_path))
    seq = tracing.FEED.latest()
    counter = StepCounter("triage", 3)
    counter.feed(ToolStart("a", "search_docs", {}, server="ledger"))
    counter.feed(ToolStart("b", "list_review_threads", {}, server="github"))
    counter.feed(ToolEnd("b", "B"))
    counter.feed(ToolEnd("a", "A"))
    ended = _tool_records(seq, "ended")
    assert [(r["name"], r["output"]) for r in ended] == [
        ("list_review_threads", "B"),
        ("search_docs", "A"),
    ]
    assert "detach" not in caplog.text


def test_step_limit_closes_open_tool_spans(tmp_path: Path) -> None:
    from dogg.backends.events import StepCounter, ToolStart

    tracing.configure(tracing.JsonlWriter(tmp_path))
    seq = tracing.FEED.latest()
    counter = StepCounter("triage", 1)
    counter.feed(ToolStart("1", "search_docs", {}))
    with pytest.raises(StepLimitReached):
        counter.feed(ToolStart("2", "search_docs", {}))
    (ended,) = _tool_records(seq, "ended")
    assert "step limit" in ended["error"]
    assert not [r for r in tracing.FEED.open_spans() if r["kind"] == "tool"]


def test_unknown_server_falls_back_to_the_tool_name(tmp_path: Path) -> None:
    from dogg.backends.events import StepCounter, ToolStart

    tracing.configure(tracing.JsonlWriter(tmp_path))
    counter = StepCounter("reviewer", 3)
    counter.feed(ToolStart("1", "get_diff", {}))
    (opened,) = [r for r in tracing.FEED.open_spans() if r["kind"] == "tool"]
    assert opened["attrs"]["server"] == "executor"
    counter.close_spans("done")


def test_claude_tool_events_keep_server() -> None:
    from dogg.backends.events import ToolStart, claude_tool_events

    event = {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "tool_use", "id": "t1", "name": "mcp__ledger__search_docs", "input": {}}
            ]
        },
    }
    (start,) = claude_tool_events(event)
    assert isinstance(start, ToolStart)
    assert (start.name, start.server) == ("search_docs", "ledger")


def test_codex_tool_events_keep_server() -> None:
    from dogg.backends.events import ToolStart, codex_tool_events

    event = {
        "type": "item.started",
        "item": {"type": "mcp_tool_call", "id": "i1", "server": "github", "tool": "find_pr"},
    }
    (start,) = codex_tool_events(event)
    assert isinstance(start, ToolStart)
    assert (start.name, start.server) == ("find_pr", "github")
