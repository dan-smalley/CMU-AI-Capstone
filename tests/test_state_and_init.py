from __future__ import annotations

from pathlib import Path

import pytest

from dogg.config import parse_config
from dogg.state import LAYOUT, ensure_state_dir, resolve_state_dir


def test_dogg_home_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOGG_HOME", str(tmp_path / "home"))
    config = parse_config('[state]\ndir = "/somewhere/else"\n')
    assert resolve_state_dir(config) == tmp_path / "home"


def test_state_dir_from_config(tmp_path: Path) -> None:
    config = parse_config(f'[state]\ndir = "{tmp_path / "configured"}"\n')
    assert resolve_state_dir(config) == tmp_path / "configured"


def test_state_dir_platform_default(tmp_path: Path) -> None:
    assert resolve_state_dir(parse_config("")) == tmp_path / "xdg-data" / "dogg"


def test_ensure_state_dir_makes_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOGG_HOME", str(tmp_path / "state"))
    assert ensure_state_dir() == tmp_path / "state"
    for name in LAYOUT:
        assert (tmp_path / "state" / name).is_dir()
