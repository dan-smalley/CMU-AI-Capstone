from __future__ import annotations

from pathlib import Path

import pytest

from dogg.config import (
    ConfigError,
    find_config,
    load_config,
    model_family,
    parse_config,
    secret_env_names,
)
from dogg.examples import EXAMPLE, example_text

from .conftest import REPO

MINIMAL = """
[backends.claude]
kind = "claude_cli"
"""


def test_example_loads() -> None:
    config = load_config(REPO / "dogg.example.toml")
    assert set(config.backends) == {
        "claude",
        "codex",
        "sonnet-low",
        "sonnet",
        "terra-low",
        "terra",
        "replay",
    }
    assert config.roles["triage"] == ["sonnet-low", "terra-low"]
    assert config.roles["decision"] == ["terra", "sonnet"]
    assert config.roles["reviewer"] == ["codex"]
    assert config.projects[0].id == "sample"
    assert config.projects[0].threads == "recorded"
    assert config.projects[0].reviewers["main"] == [
        "coderabbitai[bot]",
        "copilot-pull-request-reviewer[bot]",
    ]
    assert config.triage.max_steps == 12
    assert config.review.max_rounds == 2


def test_examples_packaged_text_matches_repo() -> None:
    assert example_text(EXAMPLE) == (REPO / EXAMPLE).read_text()


def test_lookup_prefers_dogg_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / "elsewhere.toml"
    env_file.write_text(MINIMAL)
    (tmp_path / "dogg.toml").write_text(MINIMAL)
    monkeypatch.setenv("DOGG_CONFIG", str(env_file))
    assert find_config(cwd=tmp_path) == env_file


def test_lookup_dogg_config_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOGG_CONFIG", str(tmp_path / "nope.toml"))
    with pytest.raises(ConfigError, match=r"\$DOGG_CONFIG points at .*nope.toml, which is not"):
        find_config(cwd=tmp_path)


def test_lookup_cwd_then_config_dir(tmp_path: Path) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    config_dir = tmp_path / "xdg-config" / "dogg"
    config_dir.mkdir(parents=True)
    (config_dir / "dogg.toml").write_text(MINIMAL)
    assert find_config(cwd=cwd) == config_dir / "dogg.toml"
    (cwd / "dogg.toml").write_text(MINIMAL)
    assert find_config(cwd=cwd) == cwd / "dogg.toml"


def test_lookup_nothing_found(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"No dogg.toml found.*Run `dogg init`"):
        find_config(cwd=tmp_path)


def test_violating_reviewer() -> None:
    text = """
[backends.claude]
kind = "claude_cli"
[backends.codex]
kind = "codex_cli"
[roles]
reviewer = ["claude", "codex"]
[executors]
default = "claude"
"""
    with pytest.raises(ConfigError) as info:
        parse_config(text)
    assert str(info.value).startswith(
        'roles.reviewer[0] = "claude" (family anthropic) is the same model family as '
        'executors.default = "claude" (family anthropic).'
    )


def test_guard_also_checked() -> None:
    text = '[backends.c]\nkind = "claude_cli"\n[roles]\nguard = ["c"]\n'
    with pytest.raises(ConfigError, match=r'roles.guard\[0\] = "c"'):
        parse_config(text)


def test_replay_exempt_from_independence() -> None:
    text = """
[backends.replay]
kind = "replay"
[roles]
reviewer = ["replay"]
[executors]
default = "replay"
"""
    assert parse_config(text).executors.default == "replay"


def test_role_names_unknown_backend() -> None:
    with pytest.raises(ConfigError, match=r"roles.triage names backend 'nope'"):
        parse_config('[roles]\ntriage = ["nope"]\n')


def test_unknown_key_rejected() -> None:
    with pytest.raises(ConfigError, match=r"triage.max_step: Extra inputs"):
        parse_config("[triage]\nmax_step = 3\n")


def test_bad_toml() -> None:
    with pytest.raises(ConfigError, match="not valid TOML"):
        parse_config("[state\n")


def test_relative_paths_resolve_against_the_file(tmp_path: Path) -> None:
    path = tmp_path / "dogg.toml"
    path.write_text('[backends.replay]\nkind = "replay"\nfixtures = "fx"\n')
    config = load_config(path)
    assert config.resolve_path("fx") == tmp_path.resolve() / "fx"


@pytest.mark.parametrize(
    ("snippet", "where"),
    [
        ('[backends.openrouter]\nkind = "openai_compat"\nmodel = "x/y"\n', "backends.openrouter"),
        (
            '[backends.claude]\nkind = "claude_cli"\n[roles]\nresearch = ["claude"]\n',
            "roles.research",
        ),
        ('[executors.opencode]\nbackend = "x"\n', "executors.opencode"),
        ('[executors]\ndefault = "opencode"\n', "executors.default"),
        ('[[project]]\nid = "p"\npath = "."\nthreads = "github"\n', "project.threads"),
        ('[[project]]\nid = "p"\npath = "."\ngithub = "o/r"\n', "project.github"),
        ('[executors]\ndefault = "codex"\n', "executors.default"),
        ('[executors.codex]\nbinary = "codex"\n', "executors.codex"),
    ],
)
def test_future_settings_are_named(snippet: str, where: str) -> None:
    with pytest.raises(ConfigError) as err:
        parse_config(snippet)
    message = str(err.value)
    assert message.startswith(f"{where}: ")
    assert any(f"S{n}" in message for n in (15, 16, 25))
    assert "\n" not in message


def test_review_max_rounds_default_and_floor() -> None:
    assert parse_config("").review.max_rounds == 2
    with pytest.raises(ConfigError):
        parse_config("[review]\nmax_rounds = 0\n")


def test_example_config_parses_and_is_independent() -> None:
    config = parse_config(example_text())
    assert model_family(config.backends[config.roles["reviewer"][0]]) == "openai"
    assert config.executor_family() == "anthropic"


def test_secret_env_names() -> None:
    assert secret_env_names(parse_config("")) == ["GITHUB_TOKEN", "LANGFUSE_SECRET_KEY"]


def test_reviewers_per_base_branch_reach_the_project_sources() -> None:
    from dogg.config import project_sources

    config = parse_config(
        '[[project]]\nid = "p"\npath = "."\nthreads = "recorded"\n'
        '[project.reviewers]\nmain = ["coderabbitai[bot]"]\ntest = ["copilot"]\n'
    )
    sources = project_sources(config.projects[0])
    assert sources.threads == "recorded"
    assert sources.reviewers == {"main": ["coderabbitai[bot]"], "test": ["copilot"]}


def test_extra_doc_branches_are_read_from_the_project() -> None:
    config = parse_config('[[project]]\nid = "p"\npath = "."\nbranches = ["release-notes"]\n')
    assert config.projects[0].branches == ["release-notes"]


def test_replay_and_ui_defaults() -> None:
    from dogg.config import parse_config

    config = parse_config("")
    assert (config.replay.pace, config.replay.agent_call) == (0.0, 2.0)
    assert (config.replay.tool_call, config.replay.max_wait) == (0.4, 8.0)
    assert config.ui.activity_linger == 20.0


def test_pacing_values_come_from_the_file() -> None:
    from dogg.config import parse_config

    config = parse_config("[replay]\npace = 1.5\ntool_call = 0.2\n[ui]\nactivity_linger = 5\n")
    assert (config.replay.pace, config.replay.tool_call) == (1.5, 0.2)
    assert config.ui.activity_linger == 5.0


def test_negative_pace_is_refused() -> None:
    from dogg.config import ConfigError, parse_config

    with pytest.raises(ConfigError):
        parse_config("[replay]\npace = -1\n")


def test_effort_is_read_for_both_cli_backends() -> None:
    text = (
        '[backends.claude]\nkind = "claude_cli"\neffort = "medium"\n'
        '[backends.codex]\nkind = "codex_cli"\neffort = "high"\n'
    )
    backends = parse_config(text).backends
    assert backends["claude"].effort == "medium"  # type: ignore[union-attr]
    assert backends["codex"].effort == "high"  # type: ignore[union-attr]


def test_an_unknown_effort_is_refused() -> None:
    with pytest.raises(ConfigError, match="effort"):
        parse_config('[backends.claude]\nkind = "claude_cli"\neffort = "extreme"\n')
