from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from dogg.cli import app
from dogg.config import load_config
from dogg.state import LAYOUT

runner = CliRunner()


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOGG_HOME", str(tmp_path / "state"))
    monkeypatch.chdir(tmp_path)


def test_init_writes_config_and_layout(tmp_path: Path) -> None:
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 0, result.output
    assert "Wrote dogg.toml." in result.output
    assert load_config(tmp_path / "dogg.toml").roles["triage"][0] == "sonnet-low"
    for name in LAYOUT:
        assert (tmp_path / "state" / name).is_dir()


def test_init_leaves_existing_config(tmp_path: Path) -> None:
    (tmp_path / "dogg.toml").write_text("# mine\n")
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 0, result.output
    assert "dogg.toml already exists; left it untouched." in result.output
    assert (tmp_path / "dogg.toml").read_text() == "# mine\n"


def test_init_leaves_broken_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "dogg.toml"
    target.write_text("[roles]\nresearch = []\n")
    result = runner.invoke(app, ["init", "--path", str(target)])
    assert result.exit_code == 1
    assert "roles.research: the research role is future work" in result.output
    assert target.read_text() == "[roles]\nresearch = []\n"


def test_init_reports_invalid_toml(tmp_path: Path) -> None:
    (tmp_path / "dogg.toml").write_text("[state\n")
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 1
    assert "not valid TOML" in result.output
    assert (tmp_path / "dogg.toml").read_text() == "[state\n"


def test_init_expands_home_in_dogg_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DOGG_CONFIG", "~/cfg/dogg.toml")
    assert runner.invoke(app, ["init"]).exit_code == 0
    assert (tmp_path / "home" / "cfg" / "dogg.toml").is_file()
    assert not (tmp_path / "~").exists()
    result = runner.invoke(app, ["config", "check"])
    assert result.exit_code == 0, result.output
    assert f"{tmp_path / 'home' / 'cfg' / 'dogg.toml'}: valid" in result.output


def test_config_check_passes_on_example(tmp_path: Path) -> None:
    target = tmp_path / "out" / "dogg.toml"
    assert runner.invoke(app, ["init", "--path", str(target)]).exit_code == 0
    result = runner.invoke(app, ["config", "check", "--path", str(target)])
    assert result.exit_code == 0, result.output
    assert f"{target.resolve()}: valid" in result.output


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.startswith("dogg ")
