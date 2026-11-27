from __future__ import annotations

import json
from pathlib import Path

import pytest

from dogg import tracing
from dogg.config import parse_config
from dogg.secrets import REDACTED, Redactor, find_secrets
from dogg.tracing.setup import setup_tracing


def _records(traces: Path) -> list[dict[str, object]]:
    lines = []
    for path in sorted(traces.glob("*.jsonl")):
        lines += [json.loads(line) for line in path.read_text().splitlines()]
    return lines


def test_nested_spans_link_parents(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    with tracing.span("node", "gate", project="acme", input={"key": "before:spec"}) as outer:
        with tracing.span("llm", "triage:claude") as inner:
            inner.output = {"ok": True}
            with tracing.span("tool", "list_issues") as innermost:
                pass
        with tracing.span("tool", "search_docs") as sibling:
            pass
    records = {r["span_id"]: r for r in _records(tmp_path)}
    assert len(records) == 4
    assert records[outer.span_id]["parent_id"] is None
    assert records[inner.span_id]["parent_id"] == outer.span_id
    assert records[innermost.span_id]["parent_id"] == inner.span_id
    assert records[sibling.span_id]["parent_id"] == outer.span_id
    assert {r["trace_id"] for r in records.values()} == {outer.trace_id}
    assert records[inner.span_id]["project"] == "acme"  # inherited
    assert records[inner.span_id]["output"] == {"ok": True}
    assert tracing.current_span() is None


def test_record_has_every_field(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    with tracing.span("interrupt", "gate"):
        pass
    (record,) = _records(tmp_path)
    assert set(record) == {
        "trace_id",
        "span_id",
        "parent_id",
        "kind",
        "name",
        "project",
        "start",
        "end",
        "input",
        "output",
        "error",
        "model",
        "tokens_in",
        "tokens_out",
        "cost_usd",
        "quota_share",
        "summary",
        "replay",
        "attrs",
    }


def test_error_recorded_and_raised(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    with pytest.raises(RuntimeError), tracing.span("node", "boom"):
        raise RuntimeError("nope")
    (record,) = _records(tmp_path)
    assert record["error"] == "RuntimeError: nope"


def test_guardrail_span_kind(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    with tracing.span("guardrail", "input_flags", project="sample", input={"thread": "t1"}) as s:
        s.output = {"flags": ["instruction addressed to an agent"]}
    (record,) = _records(tmp_path)
    assert record["kind"] == "guardrail"
    assert record["output"] == {"flags": ["instruction addressed to an agent"]}


def test_unknown_kind() -> None:
    with pytest.raises(ValueError), tracing.span("bogus", "x"):  # type: ignore[arg-type]
        pass


def test_token_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = "fake-token-value-0123"
    key = "lf-secret-abcdefgh"
    monkeypatch.setenv("GITHUB_TOKEN", token)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", key)
    setup_tracing(parse_config(""), tmp_path)
    with tracing.span("tool", "fetch", input={"headers": f"Bearer {token}", "k": [key]}) as s:
        s.output = f"echo {token}"
    text = (tmp_path / "traces").joinpath(next((tmp_path / "traces").iterdir()).name).read_text()
    assert token not in text
    assert key not in text
    assert text.count(REDACTED) == 3


GHP = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


@pytest.mark.parametrize(
    "secret",
    [
        GHP,
        "AKIA" + "ABCDEFGHIJKLMNOP",
        "sk-ant-" + "api03-abcdefghijklmnopqrstuv",
        "sk-proj-" + "abcdefghijklmnopqrstuvwx",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----",
    ],
)
def test_pattern_redacted(secret: str) -> None:
    out = Redactor().text(f"before {secret} after")
    assert secret not in out
    assert out == f"before {REDACTED} after"


def test_high_entropy_assignment() -> None:
    value = "Zx8Qp2Lm9Rt4Vw7Ks1Nb6Hc3"
    out = Redactor().text(f'API_KEY = "{value}"')
    assert value not in out
    assert out == f'API_KEY = "{REDACTED}"'


@pytest.mark.parametrize(
    "template",
    ['{{"password": "{v}"}}', "{{'api_key': '{v}'}}", '"client_secret":"{v}"'],
)
def test_quoted_key_assignment(template: str) -> None:
    value = "Zx8Qp2Lm9Rt4Vw7Ks1Nb6Hc3"
    out = Redactor().text(template.format(v=value))
    assert value not in out
    assert out == template.format(v=REDACTED)


def test_structured_secret_redacted() -> None:
    value = "Zx8Qp2Lm9Rt4Vw7Ks1Nb6Hc3"
    record = {"input": {"password": value, "nested": [{"api_key": value}]}, "author": "a[bot]"}
    out = Redactor()(record)
    assert out == {
        "input": {"password": REDACTED, "nested": [{"api_key": REDACTED}]},
        "author": "a[bot]",
    }


def test_structured_ordinary_values_kept() -> None:
    record = {"author": "coderabbitai[bot]", "token_count": 12, "auth_mode": "login"}
    assert Redactor()(record) == record


def test_structured_secret_reaches_no_trace(tmp_path: Path) -> None:
    value = "Zx8Qp2Lm9Rt4Vw7Ks1Nb6Hc3"
    tracing.configure(tracing.JsonlWriter(tmp_path))
    with tracing.span("tool", "login", input={"password": value}):
        pass
    assert value not in next(tmp_path.glob("*.jsonl")).read_text()


def test_low_entropy_assignment_kept() -> None:
    text = "token_path = aaaaaaaaaaaaaaaaaaaaaaaa"
    assert find_secrets(text) == []


def test_short_literals_ignored() -> None:
    assert Redactor(["abc"]).text("abc abc") == "abc abc"


class _FailingWriter(tracing.JsonlWriter):
    def write(self, record: dict[str, object], when: object) -> None:
        raise OSError("disk full")


def test_failed_write_keeps_the_result(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    tracing.configure(_FailingWriter(tmp_path))
    with tracing.span("llm", "triage:claude") as s:
        s.output = "ok"
    assert "could not write trace span triage:claude: disk full" in caplog.text


def test_failed_write_keeps_the_original_exception(tmp_path: Path) -> None:
    tracing.configure(_FailingWriter(tmp_path))
    with pytest.raises(LookupError, match="the real error"), tracing.span("llm", "x"):
        raise LookupError("the real error")


class _BrokenRecordWriter(tracing.JsonlWriter):
    def write(self, record: dict[str, object], when: object) -> None:
        raise TypeError("Object of type Thing is not JSON serializable")


def test_non_io_write_failure_keeps_the_result(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    tracing.configure(_BrokenRecordWriter(tmp_path))
    with tracing.span("tool", "x") as s:
        s.output = 42
    assert s.output == 42
    assert "could not write trace span x" in caplog.text


def test_bearer_token_redacted() -> None:
    token = "eyJhbGciOiJIUzI1NiJ9.payload.sig"
    assert Redactor().text(f"Authorization: Bearer {token}") == f"Authorization: Bearer {REDACTED}"
    assert Redactor()({"Authorization": f"Bearer {token}"}) == {
        "Authorization": f"Bearer {REDACTED}"
    }


def test_password_fields_redacted_whatever_the_value() -> None:
    record = {"password": "hunter2-correct-horse", "db_passwd": "short", "passwords_seen": 3}
    assert Redactor()(record) == {
        "password": REDACTED,
        "db_passwd": REDACTED,
        "passwords_seen": 3,
    }


@pytest.mark.parametrize("text", ["password=hunter2", "db_password: 'hunter2'", 'PASSWD="hunter2"'])
def test_short_password_assignment_redacted(text: str) -> None:
    out = Redactor().text(f"login failed: {text}")
    assert "hunter2" not in out and REDACTED in out


@pytest.mark.parametrize("value", ["blue meadow", "a,b", "a;b", "a&b", "with 'single' inside"])
def test_quoted_password_redacted_whole(value: str) -> None:
    out = Redactor().text(f'login failed: password="{value}" retry')
    assert out == f'login failed: password="{REDACTED}" retry'


def test_single_quoted_password_redacted_whole() -> None:
    assert Redactor().text("db_password: 'two words'") == f"db_password: '{REDACTED}'"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"password": "prefix\\"private-tail"}', f'{{"password": "{REDACTED}"}}'),
        ("password='it\\'s-private'", f"password='{REDACTED}'"),
        ('password="ends-with-backslash\\\\" next', f'password="{REDACTED}" next'),
    ],
)
def test_escaped_quotes_in_passwords_redacted_whole(text: str, expected: str) -> None:
    assert Redactor().text(text) == expected


def test_numeric_password_fields_redacted() -> None:
    record = {"password": 123456, "db_passwd": 4.5, "password_count": 3, "passwd": True}
    assert Redactor()(record) == {
        "password": REDACTED,
        "db_passwd": REDACTED,
        "password_count": 3,  # not a password field
        "passwd": True,  # a flag, not a value
    }


def test_numeric_password_reaches_no_trace(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    with tracing.span("tool", "login", input={"password": 918273}):
        pass
    assert "918273" not in next(tmp_path.glob("*.jsonl")).read_text()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('error near password="hunter2', f'error near password="{REDACTED}'),
        ("error near password='hunter2", f"error near password='{REDACTED}"),
    ],
)
def test_unclosed_quoted_password_redacted(text: str, expected: str) -> None:
    assert Redactor().text(text) == expected


# --- The span feed (activity pane) ---

from dogg.tracing.feed import FEED, Feed  # noqa: E402


def _after(seq: int) -> list[tracing.feed.SpanEvent]:
    events, _gap = FEED.since(seq)
    return events


def test_span_publishes_started_and_ended(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    seq = FEED.latest()
    with tracing.span("llm", "triage:claude", "p", summary="Triage thread 2"):
        (started,) = _after(seq)
        assert started.phase == "started"
        assert started.record["summary"] == "Triage thread 2"
        assert started.record["end"] is None
    ended = _after(started.seq)
    assert [e.phase for e in ended] == ["ended"]
    assert ended[0].record["end"] is not None


def test_open_spans_lists_only_unfinished(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    s = tracing.start_span("tool", "search_docs", current=False)
    assert s.span_id in {r["span_id"] for r in FEED.open_spans()}
    tracing.finish_span(s)
    assert s.span_id not in {r["span_id"] for r in FEED.open_spans()}
    seq = FEED.latest()
    tracing.finish_span(s)
    assert _after(seq) == []
    assert len(_records(tmp_path)) == 1


def test_feed_reports_a_gap() -> None:
    feed = Feed(capacity=3)
    for n in range(5):
        feed.publish("started", tracing.Span("tool", f"t{n}", None, "t", f"s{n}", None))
    events, gap = feed.since(0)
    assert gap is True
    assert [e.record["name"] for e in events] == ["t2", "t3", "t4"]
    assert feed.since(feed.latest()) == ([], False)


def test_feed_redacts(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path, Redactor(["sk-secret-value-123"])))
    seq = FEED.latest()
    with tracing.span(
        "tool", "fetch", input={"key": "sk-secret-value-123"}, summary="use sk-secret-value-123"
    ):
        pass
    for event in _after(seq):
        assert "sk-secret-value-123" not in json.dumps(event.record)


def test_detached_span_does_not_become_current(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))
    with tracing.span("llm", "triage:claude") as parent:
        child = tracing.start_span("tool", "search_docs", current=False)
        assert child.parent_id == parent.span_id
        assert tracing.current_span() is parent
        tracing.finish_span(child)
        assert tracing.current_span() is parent


def test_publish_failure_is_swallowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path))

    def boom(*_: object) -> None:
        raise RuntimeError("feed down")

    monkeypatch.setattr(FEED, "publish", boom)
    with tracing.span("node", "gate") as s:
        s.output = 1
    with pytest.raises(ValueError, match="mine"), tracing.span("node", "gate"):
        raise ValueError("mine")
