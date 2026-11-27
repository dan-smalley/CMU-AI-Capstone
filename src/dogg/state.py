"""The local state dir (spec §12, S4)."""

from __future__ import annotations

import os
from pathlib import Path

import platformdirs

from dogg.config import APP_NAME, Config

# Directories created on first use. Files (checkpoints.sqlite, ledger.sqlite) are made by
# their owners.
LAYOUT = ("chroma", "worktrees", "runs", "traces", "projects")


def resolve_state_dir(config: Config | None = None) -> Path:
    """`$DOGG_HOME`, then `[state] dir`, then the platform data dir."""
    env = os.environ.get("DOGG_HOME")
    if env:
        return Path(env).expanduser()
    if config is not None and config.state.dir:
        return config.resolve_path(config.state.dir)
    return Path(platformdirs.user_data_dir(APP_NAME))


def ensure_state_dir(config: Config | None = None) -> Path:
    state = resolve_state_dir(config)
    for name in LAYOUT:
        (state / name).mkdir(parents=True, exist_ok=True)
    return state


def private_fixtures_dir(config: Config, state: Path) -> Path:
    if config.eval.private_fixtures:
        return config.resolve_path(config.eval.private_fixtures)
    return state / "private-fixtures"
