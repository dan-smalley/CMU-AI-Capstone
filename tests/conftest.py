from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import platformdirs
import pytest

from dogg import tracing
from dogg.gitops import GIT_LOCATION_VARS

REPO = Path(__file__).resolve().parents[1]
LANGFUSE_VARS = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "LANGFUSE_HOST")


@pytest.fixture(autouse=True)
def _isolated_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request: pytest.FixtureRequest
) -> Iterator[None]:
    """No test reads the user's config or state, or writes traces unless it asks to."""
    for name in ("DOGG_CONFIG", "DOGG_HOME", "DOGG_REPLAY_RECORD", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    # platformdirs reads XDG_* only on Linux; patch it so isolation holds on macOS too.
    config_dir = str(tmp_path / "xdg-config" / "dogg")
    data_dir = str(tmp_path / "xdg-data" / "dogg")
    monkeypatch.setattr(platformdirs, "user_config_dir", lambda *a, **k: config_dir)
    monkeypatch.setattr(platformdirs, "user_data_dir", lambda *a, **k: data_dir)
    # No test reaches Langfuse with the developer's keys, except the opt-in live tests.
    if request.node.get_closest_marker("live") is None:
        for name in LANGFUSE_VARS:
            monkeypatch.delenv(name, raising=False)
    # No test follows a repo chosen by a calling git hook, or the user's signing or identity config.
    for name in GIT_LOCATION_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    tracing.configure(None)
    yield
    tracing.configure(None)


@pytest.fixture(scope="session")
def gates_result() -> object:
    """The gates suite, run once per session for every test that reads it (it takes about a
    minute)."""
    from dogg.evals import run_suite
    from tests.support import isolated_env

    with isolated_env():
        return run_suite("gates", "replay")


@pytest.fixture(scope="session")
def triaged_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Built once per session for the review tests: the sample cloned and settled, every
    thread's answer recorded, triaged and waiting at the merge gate. Tests copy it."""
    from tests.support import isolated_env
    from tests.test_review_gate import Rig

    root = tmp_path_factory.mktemp("triaged")
    with isolated_env():
        rig = Rig(root)
        rig.record_outputs()
        rig.start()
        rig.close()
    return root
