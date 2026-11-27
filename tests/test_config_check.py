from __future__ import annotations

import os
import stat
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from dogg import reachability
from dogg.cli import app
from dogg.config import parse_config

from .conftest import REPO
from .test_langfuse_sink import FakeClient

runner = CliRunner()
EXAMPLE = str(REPO / "dogg.example.toml")


def _fake_binary(bin_dir: Path, name: str, version: str) -> None:
    path = bin_dir / name
    path.write_text(f"#!/bin/sh\necho '{version}'\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def empty_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    return bin_dir


@pytest.fixture
def langfuse_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-0123456789abcdef")


def test_example_passes_with_nothing_installed(empty_path: Path) -> None:
    result = runner.invoke(app, ["config", "check", "--path", EXAMPLE])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "dogg.example.toml: valid" in out
    assert "--  backend claude (claude_cli): unreachable, claude is not on PATH" in out
    assert "--  backend codex (codex_cli): unreachable, codex is not on PATH" in out
    assert "backend replay (replay): " in out
    assert "--  executor claude (claude): unreachable, claude is not on PATH" in out
    assert (
        "--  tracing langfuse (langfuse_cloud): unreachable, "
        "LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY not set"
    ) in out


def test_reachable_binaries(empty_path: Path) -> None:
    _fake_binary(empty_path, "claude", "2.1.0 (Claude Code)")
    _fake_binary(empty_path, "codex", "codex-cli 0.98.0")
    result = runner.invoke(app, ["config", "check", "--path", EXAMPLE])
    assert result.exit_code == 0, result.output
    assert "ok  backend claude (claude_cli): reachable, 2.1.0 (Claude Code)" in result.output
    assert "ok  backend codex (codex_cli): reachable, codex-cli 0.98.0" in result.output
    assert "ok  executor claude (claude): reachable, 2.1.0 (Claude Code)" in result.output


def test_replay_executor_needs_no_binary(empty_path: Path, tmp_path: Path) -> None:
    path = tmp_path / "dogg.toml"
    path.write_text('[executors]\ndefault = "replay"\n')
    result = runner.invoke(app, ["config", "check", "--path", str(path)])
    assert "ok  executor replay (replay): reachable, needs no binary" in result.output


def test_invalid_file_exits_nonzero(tmp_path: Path) -> None:
    bad = tmp_path / "dogg.toml"
    bad.write_text('[executors.opencode]\nbackend = "x"\n')
    result = runner.invoke(app, ["config", "check", "--path", str(bad)])
    assert result.exit_code == 1
    assert "executors.opencode: the OpenCode executor is future work" in result.output


def test_independence_rule_applied(tmp_path: Path) -> None:
    bad = tmp_path / "dogg.toml"
    bad.write_text('[backends.claude]\nkind = "claude_cli"\n[roles]\nreviewer = ["claude"]\n')
    result = runner.invoke(app, ["config", "check", "--path", str(bad)])
    assert result.exit_code == 1
    assert "same model family" in result.output


def test_missing_replay_fixtures(tmp_path: Path) -> None:
    path = tmp_path / "dogg.toml"
    path.write_text('[backends.replay]\nkind = "replay"\nfixtures = "missing"\n')
    result = runner.invoke(app, ["config", "check", "--path", str(path)])
    assert result.exit_code == 0
    assert "unreachable, fixtures dir" in result.output


def test_finds_config_through_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "custom.toml"
    path.write_text("")
    monkeypatch.setenv("DOGG_CONFIG", str(path))
    result = runner.invoke(app, ["config", "check"])
    assert result.exit_code == 0, result.output
    assert f"{path}: valid" in result.output
    assert os.environ["DOGG_CONFIG"] == str(path)


def test_langfuse_keys_set_offline(langfuse_keys: None, empty_path: Path) -> None:
    def no_client() -> FakeClient:
        raise AssertionError("offline check must not call Langfuse")

    reach, client = reachability.check_langfuse(
        parse_config(""), online=False, client_factory=no_client
    )
    assert reach.reachable and "use --online" in reach.reason and client is None


def test_langfuse_off_in_config() -> None:
    reach, _ = reachability.check_langfuse(parse_config('[tracing]\nlangfuse = "off"\n'))
    assert not reach.reachable and reach.reason == 'tracing.langfuse = "off"'


def test_config_check_online_reports_langfuse(
    langfuse_keys: None, empty_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeClient()
    monkeypatch.setattr(reachability, "_default_client", lambda: client)
    monkeypatch.setattr(reachability, "_observation_exists", lambda c, trace_id, timeout: True)
    result = runner.invoke(app, ["config", "check", "--path", EXAMPLE, "--online"])
    assert result.exit_code == 0, result.output
    assert "ok  tracing langfuse (langfuse_cloud): reachable, " in result.output
    assert "Langfuse confirmed the config-check span." in result.output
    (observation,) = client.observations
    assert observation.kwargs["name"] == "config-check"
    assert observation.kwargs["as_type"] == "chain"
    assert client.flushed == 1


def test_config_check_online_rejected_keys(
    langfuse_keys: None, empty_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reachability, "_default_client", lambda: FakeClient(auth_ok=False))
    result = runner.invoke(app, ["config", "check", "--path", EXAMPLE, "--online"])
    assert result.exit_code == 0, result.output
    assert "--  tracing langfuse (langfuse_cloud): unreachable, the auth check failed" in (
        result.output
    )
    assert "confirmed the config-check span." not in result.output
    assert "sk-lf-0123456789abcdef" not in result.output


def test_undecodable_config_is_a_config_error(tmp_path: Path) -> None:
    bad = tmp_path / "dogg.toml"
    bad.write_bytes(b'[state]\ndir = "\xff"\n')
    result = runner.invoke(app, ["config", "check", "--path", str(bad)])
    assert result.exit_code == 1
    assert "Cannot read" in result.output


def test_undecodable_version_output_does_not_abort(empty_path: Path) -> None:
    path = empty_path / "claude"
    path.write_bytes(b"#!/bin/sh\nprintf '2.1.0 \\377 build\\n'\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    result = runner.invoke(app, ["config", "check", "--path", EXAMPLE])
    assert result.exit_code == 0, result.output
    assert "ok  backend claude (claude_cli): reachable, 2.1.0" in result.output
    assert "tracing langfuse" in result.output  # the check ran to the end


def test_config_check_online_export_failure_is_reported(
    langfuse_keys: None, empty_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reachability, "_default_client", lambda: FakeClient(fail_start=True))
    result = runner.invoke(app, ["config", "check", "--path", EXAMPLE, "--online"])
    assert result.exit_code == 0, result.output
    assert (
        "--  tracing langfuse (langfuse_cloud): unreachable, keys accepted, "
        "but the config-check span was not confirmed: Langfuse is down"
    ) in result.output
    assert "confirmed the config-check span." not in result.output


def test_config_check_online_span_never_shows_up(
    langfuse_keys: None, empty_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reachability, "_default_client", lambda: FakeClient())
    monkeypatch.setattr(reachability, "_observation_exists", lambda c, trace_id, timeout: False)
    monkeypatch.setattr(reachability, "CONFIRM_TIMEOUT", 0.0)
    result = runner.invoke(app, ["config", "check", "--path", EXAMPLE, "--online"])
    assert result.exit_code == 0, result.output  # the file is valid (spec §11)
    assert "not confirmed: Langfuse did not show the span within 0s" in result.output
    assert "confirmed the config-check span." not in result.output


def test_send_check_span_retries_until_the_span_shows_up() -> None:
    answers: Iterator[Exception | bool] = iter([RuntimeError("HTTP 503"), False, True])
    sleeps: list[float] = []

    def confirm(client: object, trace_id: str | None, timeout: float) -> bool:
        assert 0 < timeout <= 10  # each read is bounded by what is left of the deadline
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    client = FakeClient()
    reachability.send_check_span(
        parse_config(""), client, confirm=confirm, timeout=10, interval=0.5, sleep=sleeps.append
    )
    assert sleeps == [0.5, 0.5]
    assert client.flushed == 1


def test_send_check_span_reports_the_last_read_error() -> None:
    def confirm(client: object, trace_id: str | None, timeout: float) -> bool:
        raise RuntimeError("HTTP 503")

    with pytest.raises(RuntimeError, match=r"within 0s; last read failed: HTTP 503"):
        reachability.send_check_span(
            parse_config(""), FakeClient(), confirm=confirm, timeout=0, sleep=lambda s: None
        )


def test_reads_disable_sdk_retries_and_fit_the_deadline() -> None:
    calls: list[dict[str, object]] = []

    class Observations:
        def get_many(self, **kwargs: object) -> object:
            calls.append(kwargs)
            return type("Found", (), {"data": [object()]})()

    client = FakeClient()
    client.api = type("Api", (), {"observations": Observations()})()  # type: ignore[attr-defined]
    assert reachability._observation_exists(client, "trace-1", 2.4)
    (call,) = calls
    assert call["request_options"] == {"max_retries": 0, "timeout_in_seconds": 2.4}


def test_sleep_never_passes_the_deadline() -> None:
    sleeps: list[float] = []
    with pytest.raises(RuntimeError):
        reachability.send_check_span(
            parse_config(""),
            FakeClient(),
            confirm=lambda c, t, timeout: False,
            timeout=0.05,
            interval=10,
            sleep=sleeps.append,
        )
    assert sleeps and all(s <= 0.05 for s in sleeps)


def test_no_read_starts_after_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    budgets: list[float] = []

    def confirm(client: object, trace_id: str | None, timeout: float) -> bool:
        budgets.append(timeout)
        now[0] += 0.4  # each read takes 0.4s
        return False

    def sleep(seconds: float) -> None:
        now[0] += seconds

    with pytest.raises(RuntimeError, match="within 1s"):
        reachability.send_check_span(
            parse_config(""), FakeClient(), confirm=confirm, timeout=1, interval=10, sleep=sleep
        )
    # One read at t=0 (1.0s left); the pause is capped at the 0.6s left and ends exactly at the
    # deadline, where no further read starts.
    assert budgets == pytest.approx([1.0])


def _api_client(get_many: Callable[..., object]) -> FakeClient:
    client = FakeClient()
    observations = type("Observations", (), {"get_many": staticmethod(get_many)})()
    client.api = type("Api", (), {"observations": observations})()  # type: ignore[attr-defined]
    return client


def test_a_slow_read_is_cut_off_at_the_deadline() -> None:
    release = threading.Event()

    def trickling(**kwargs: object) -> object:
        release.wait(5)  # a response that keeps arriving, slower than the deadline
        return type("Found", (), {"data": [object()]})()

    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError, match=r"did not finish within 0\.2s"):
            reachability._observation_exists(_api_client(trickling), "trace-1", 0.2)
        assert time.monotonic() - started < 1.0
    finally:
        release.set()


def test_a_read_error_is_raised_to_the_loop() -> None:
    def failing(**kwargs: object) -> object:
        raise RuntimeError("HTTP 503")

    with pytest.raises(RuntimeError, match="HTTP 503"):
        reachability._observation_exists(_api_client(failing), "trace-1", 1.0)
