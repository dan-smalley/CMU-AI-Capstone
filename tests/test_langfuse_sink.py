from __future__ import annotations

import json
import os
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest

from dogg import tracing
from dogg.config import ConfigError, parse_config
from dogg.secrets import Redactor
from dogg.tracing.langfuse_sink import AS_TYPE, LangfuseSink, langfuse_env_ready
from dogg.tracing.setup import setup_tracing, shutdown_tracing

SECRET = "sk-lf-abcdef0123456789"


class FakeObservation:
    def __init__(self, client: FakeClient, kwargs: dict[str, Any]) -> None:
        self.client = client
        self.kwargs = kwargs
        self.updates: list[dict[str, Any]] = []

    def end(self) -> None:
        self.client.events.append(("end", self.kwargs["name"]))

    def update(self, **kwargs: Any) -> FakeObservation:
        if self.client.fail_update:
            raise RuntimeError("update failed")
        self.updates.append(kwargs)
        return self


class FakeContext:
    def __init__(self, client: FakeClient, observation: FakeObservation) -> None:
        self.client = client
        self.observation = observation

    def __enter__(self) -> FakeObservation:
        self.client.events.append(("enter", self.observation.kwargs["name"]))
        return self.observation

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.client.events.append(("exit", self.observation.kwargs["name"]))
        self.client.exit_errors.append(exc)


class FakeClient:
    def __init__(self, auth_ok: bool = True, fail_start: bool = False) -> None:
        self.auth_ok = auth_ok
        self.fail_start = fail_start
        self.fail_update = False
        self.observations: list[FakeObservation] = []
        self.events: list[tuple[str, str]] = []
        self.exit_errors: list[BaseException | None] = []
        self.flushed = 0
        self.fail_url = False
        self.propagated: list[dict[str, Any]] = []

    def start_as_current_observation(self, **kwargs: Any) -> FakeContext:
        if self.fail_start:
            raise RuntimeError("Langfuse is down")
        observation = FakeObservation(self, kwargs)
        self.observations.append(observation)
        return FakeContext(self, observation)

    def flush(self) -> None:
        self.flushed += 1

    def auth_check(self) -> bool:
        return self.auth_ok

    def start_observation(self, **kwargs: Any) -> FakeObservation:
        observation = FakeObservation(self, kwargs)
        self.observations.append(observation)
        self.events.append(("start", kwargs["name"]))
        return observation

    def get_trace_url(self, *, trace_id: str | None = None) -> str:
        if self.fail_url:
            raise RuntimeError("no project id")
        return f"https://langfuse.example/trace/{trace_id}"


def _propagate(client: FakeClient) -> Any:
    from contextlib import contextmanager

    @contextmanager
    def propagate(**kwargs: Any) -> Any:
        client.propagated.append(kwargs)
        yield

    return propagate


@pytest.fixture
def fake() -> FakeClient:
    client = FakeClient()
    tracing.configure(None, LangfuseSink(client, Redactor(), propagate=_propagate(client)))
    return client


def _exported(client: FakeClient) -> str:
    """Everything the sink handed to the client, as one string."""
    parts = [repr(o.kwargs) + repr(o.updates) for o in client.observations]
    return "".join(parts)


def test_nested_spans_reach_the_client_with_types(fake: FakeClient) -> None:
    with tracing.span("node", "gate", project="sample"), tracing.span("llm", "triage"):
        pass
    assert [o.kwargs["as_type"] for o in fake.observations] == ["chain", "generation"]
    assert fake.events == [
        ("enter", "gate"),
        ("enter", "triage"),
        ("exit", "triage"),
        ("exit", "gate"),
    ]
    assert fake.observations[1].kwargs["metadata"] == {
        "project": "sample",
        "kind": "llm",
        "attrs": {},
        "summary": None,
        "replay": False,
    }


def test_every_span_kind_has_a_langfuse_type() -> None:
    assert set(AS_TYPE) == set(tracing.SPAN_KINDS)


def test_output_model_and_usage_sent_on_close(fake: FakeClient) -> None:
    with tracing.span("llm", "triage", input={"thread": "t1"}) as s:
        s.output = {"disposition": "fix"}
        s.model = "claude-opus-5-5"
        s.tokens_in, s.tokens_out = 120, 30
    (observation,) = fake.observations
    assert observation.kwargs["input"] == {"summary": None, "input": {"thread": "t1"}}
    assert observation.updates == [
        {
            "output": {"disposition": "fix"},
            "metadata": {
                "project": None,
                "kind": "llm",
                "attrs": {},
                "summary": None,
                "replay": False,
            },
            "model": "claude-opus-5-5",
            "usage_details": {"input": 120, "output": 30},
        }
    ]


def test_secret_value_redacted_before_export(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", SECRET)
    client = FakeClient()
    redactor = Redactor.from_env(["LANGFUSE_SECRET_KEY"])
    tracing.configure(None, LangfuseSink(client, redactor, propagate=_propagate(client)))
    with (
        pytest.raises(RuntimeError),
        tracing.span("node", f"call {SECRET}", input={"key": SECRET}) as s,
    ):
        s.output = f"echo {SECRET}"
        raise RuntimeError(f"rejected {SECRET}")
    exported = _exported(client)
    assert exported  # the span did reach the client
    assert SECRET not in exported
    assert client.exit_errors == [None]  # the raw exception never reaches the SDK


def test_error_span_sets_level_error(fake: FakeClient) -> None:
    with pytest.raises(ValueError), tracing.span("node", "apply"):
        raise ValueError("bad answer")
    (update,) = fake.observations[0].updates
    assert update["level"] == "ERROR"
    assert update["status_message"] == "ValueError: bad answer"


def test_client_failure_does_not_change_the_call(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client = FakeClient(fail_start=True)
    tracing.configure(tracing.JsonlWriter(tmp_path), LangfuseSink(client, Redactor()))

    def traced() -> int:
        with tracing.span("node", "gate"):
            return 42

    assert traced() == 42
    (line,) = next(tmp_path.glob("*.jsonl")).read_text().splitlines()
    assert json.loads(line)["name"] == "gate"
    assert "Langfuse is down" in caplog.text


def test_failed_update_still_closes_the_observation(fake: FakeClient) -> None:
    fake.fail_update = True
    with tracing.span("node", "gate"):
        pass
    assert fake.events == [("enter", "gate"), ("exit", "gate")]


def test_client_failure_keeps_the_original_exception() -> None:
    tracing.configure(None, LangfuseSink(FakeClient(fail_start=True), Redactor()))
    with pytest.raises(LookupError, match="the real error"), tracing.span("llm", "x"):
        raise LookupError("the real error")


def test_langfuse_host_maps_to_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com")
    # Set, not deleted: monkeypatch records a deletion only when the variable existed, so the
    # value the helper creates would otherwise outlive this test.
    monkeypatch.setenv("LANGFUSE_BASE_URL", "")
    assert langfuse_env_ready()
    assert os.environ["LANGFUSE_BASE_URL"] == "https://us.cloud.langfuse.com"


def test_base_url_wins_over_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")
    monkeypatch.setenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com")
    langfuse_env_ready()
    assert os.environ["LANGFUSE_BASE_URL"] == "https://cloud.langfuse.com"


def _clear_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


def test_on_without_keys_is_a_config_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_keys(monkeypatch)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    config = parse_config('[tracing]\nlangfuse = "on"\n')
    with pytest.raises(ConfigError, match="LANGFUSE_SECRET_KEY") as err:
        setup_tracing(config, tmp_path, client_factory=FakeClient)
    assert "LANGFUSE_PUBLIC_KEY" not in str(err.value)


def test_on_with_rejected_keys_is_a_config_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    config = parse_config('[tracing]\nlangfuse = "on"\n')
    with pytest.raises(ConfigError, match="auth check failed"):
        setup_tracing(config, tmp_path, client_factory=lambda: FakeClient(auth_ok=False))


@pytest.mark.parametrize(
    ("jsonl", "keys", "auth_ok", "want_writer", "want_sink"),
    [
        (True, True, True, True, True),
        (False, True, True, False, True),
        (False, True, False, True, False),  # host doesn't answer → JSONL despite jsonl = false
        (False, False, False, True, False),  # no keys → JSONL despite jsonl = false
    ],
)
def test_auto_mode_picks_sinks(
    jsonl: bool,
    keys: bool,
    auth_ok: bool,
    want_writer: bool,
    want_sink: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _clear_keys(monkeypatch)
    if keys:
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    config = parse_config(f'[tracing]\nlangfuse = "auto"\njsonl = {str(jsonl).lower()}\n')
    writer, sink = setup_tracing(config, tmp_path, client_factory=lambda: FakeClient(auth_ok))
    assert (writer is not None) == want_writer
    assert (sink is not None) == want_sink
    if not want_sink:
        assert "Langfuse export is off" in caplog.text


def test_off_never_builds_a_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")

    def boom() -> FakeClient:
        raise AssertionError("no client when langfuse is off")

    config = parse_config('[tracing]\nlangfuse = "off"\njsonl = false\n')
    writer, sink = setup_tracing(config, tmp_path, client_factory=boom)
    assert sink is None and writer is not None  # spans always land somewhere


def test_shutdown_flushes_the_sink(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    client = FakeClient()
    setup_tracing(parse_config(""), tmp_path, client_factory=lambda: client)
    shutdown_tracing()
    assert client.flushed == 1


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("DOGG_LIVE_LANGFUSE") != "1", reason="DOGG_LIVE_LANGFUSE=1")
def test_live_span_reaches_langfuse_cloud(tmp_path: Path) -> None:
    config = parse_config('[tracing]\nlangfuse = "on"\n')
    _, sink = setup_tracing(config, tmp_path)  # "on" raises unless auth_check() passes
    assert sink is not None
    with tracing.span("node", "dogg-live-test", project="sample", input={"check": "stage 0"}) as s:
        s.output = {"ok": True}
    shutdown_tracing()


class _Unauthorized(Exception):
    def __init__(self) -> None:
        super().__init__("headers: {'date': '...', 'etag': '...'}, status_code: 401, body: ...")
        self.status_code = 401
        self.body = {
            "message": "Invalid credentials. Confirm that you've configured the correct host."
        }


def test_auth_error_is_one_short_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")

    class Rejecting(FakeClient):
        def auth_check(self) -> bool:
            raise _Unauthorized()

    config = parse_config('[tracing]\nlangfuse = "on"\n')
    with pytest.raises(ConfigError) as err:
        setup_tracing(config, tmp_path, client_factory=Rejecting)
    message = str(err.value)
    assert "HTTP 401: Invalid credentials" in message
    assert "headers" not in message and "\n" not in message


def test_failure_log_lines_are_redacted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", SECRET)
    redactor = Redactor.from_env(["LANGFUSE_SECRET_KEY"])

    class Failing(FakeClient):
        def start_as_current_observation(self, **kwargs: Any) -> FakeContext:
            raise RuntimeError(f"rejected {SECRET}")

    failing = Failing()
    tracing.configure(None, LangfuseSink(failing, redactor, propagate=_propagate(failing)))
    with tracing.span("node", f"call {SECRET}"):
        pass
    assert "could not export trace span" in caplog.text
    assert SECRET not in caplog.text


def test_flush_failure_log_is_redacted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", SECRET)

    class FailingFlush(FakeClient):
        def flush(self) -> None:
            raise RuntimeError(f"export failed with key {SECRET}")

    tracing.configure(
        None, LangfuseSink(FailingFlush(), Redactor.from_env(["LANGFUSE_SECRET_KEY"]))
    )
    shutdown_tracing()
    assert "could not flush trace spans to Langfuse" in caplog.text
    assert SECRET not in caplog.text


def test_model_name_redacted_before_export(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", SECRET)
    client = FakeClient()
    tracing.configure(None, LangfuseSink(client, Redactor.from_env(["LANGFUSE_SECRET_KEY"])))
    with tracing.span("llm", "triage") as s:
        s.model = f"proxy/{SECRET}"
    assert SECRET not in _exported(client)


# --- One trace per action, sessions, tags and a link (S39) ---


def test_root_span_sets_trace_id_session_and_tags(fake: FakeClient) -> None:
    with (
        tracing.span("action", "sample · step 12 · answer", "sample") as root,
        tracing.span("node", "triage"),
    ):
        pass
    first = fake.observations[0].kwargs
    assert first["trace_context"] == {"trace_id": root.trace_id}
    assert "trace_context" not in fake.observations[1].kwargs
    (attrs,) = fake.propagated
    assert attrs["session_id"] == "sample"
    assert attrs["trace_name"] == "sample · step 12 · answer"
    assert "sample" in attrs["tags"] and "live" in attrs["tags"]


def test_bookkeeping_nodes_are_debug(fake: FakeClient) -> None:
    with tracing.span("node", "route"), tracing.span("node", "triage"):
        pass
    assert fake.observations[0].kwargs.get("level") == "DEBUG"
    assert "level" not in fake.observations[1].kwargs


def test_tool_spans_are_not_current(fake: FakeClient) -> None:
    with tracing.span("llm", "triage:claude"):
        opened = tracing.start_span("tool", "search_docs", current=False)
        tracing.finish_span(opened)
    assert ("start", "search_docs") in fake.events and ("end", "search_docs") in fake.events
    assert ("enter", "search_docs") not in fake.events


def test_summary_is_the_llm_input_and_redacted(fake: FakeClient) -> None:
    tracing.configure(None, LangfuseSink(fake, Redactor([SECRET]), propagate=_propagate(fake)))
    with tracing.span("llm", "triage:claude", input={"q": 1}, summary=f"use {SECRET}"):
        pass
    kwargs = fake.observations[0].kwargs
    assert kwargs["input"]["input"] == {"q": 1}
    assert SECRET not in _exported(fake)
    assert kwargs["input"]["summary"].startswith("use ")


def test_replayed_llm_model_is_marked(fake: FakeClient) -> None:
    with tracing.span("llm", "triage:replay", replay=True) as s:
        s.model = "claude-opus"
    assert fake.observations[0].updates[-1]["model"] == "replay:claude-opus"


def test_trace_url_swallows_errors(fake: FakeClient) -> None:
    sink = LangfuseSink(fake, Redactor(), propagate=_propagate(fake))
    assert sink.trace_url("abc") == "https://langfuse.example/trace/abc"
    fake.fail_url = True
    assert LangfuseSink(fake, Redactor(), propagate=_propagate(fake)).trace_url("abc") is None


def test_trace_url_asks_the_client_once(fake: FakeClient) -> None:
    """I3: the link is worked out once; a failure is not retried on every trace."""
    calls: list[str | None] = []
    real = fake.get_trace_url

    def counted(*, trace_id: str | None = None) -> str:
        calls.append(trace_id)
        return real(trace_id=trace_id)

    fake.get_trace_url = counted  # type: ignore[method-assign]
    sink = LangfuseSink(fake, Redactor(), propagate=_propagate(fake))
    assert sink.trace_url("abc") == "https://langfuse.example/trace/abc"
    assert sink.trace_url("def") == "https://langfuse.example/trace/def"
    assert len(calls) == 1
    failing = LangfuseSink(fake, Redactor(), propagate=_propagate(fake))
    fake.fail_url = True
    assert failing.trace_url("x") is None
    assert failing.trace_url("y") is None
    assert len(calls) == 2


def test_replay_known_after_open_reaches_langfuse(fake: FakeClient) -> None:
    with tracing.span("llm", "triage:replay") as s:
        s.replay = True
    assert fake.observations[0].updates[-1]["metadata"]["replay"] is True


def test_a_root_tool_span_gets_its_trace_and_session(fake: FakeClient) -> None:
    opened = tracing.start_span("tool", "search_docs", "sample", current=False)
    tracing.finish_span(opened)
    (observation,) = fake.observations
    assert observation.kwargs["trace_context"] == {"trace_id": opened.trace_id}
    assert fake.propagated and fake.propagated[0]["session_id"] == "sample"


def test_project_tags_are_redacted(fake: FakeClient) -> None:
    tracing.configure(None, LangfuseSink(fake, Redactor([SECRET]), propagate=_propagate(fake)))
    with tracing.span("action", "a", SECRET):
        pass
    assert SECRET not in repr(fake.propagated)


def test_a_synchronous_tool_span_is_current_for_its_children(fake: FakeClient) -> None:
    """A tool span used as a context (retrieval) nests what runs inside it in Langfuse."""
    with (
        tracing.span("node", "triage"),
        tracing.span("tool", "search_docs"),
        tracing.span("guardrail", "retrieval-bm25-only"),
    ):
        pass
    assert ("enter", "search_docs") in fake.events
    assert ("start", "search_docs") not in fake.events
