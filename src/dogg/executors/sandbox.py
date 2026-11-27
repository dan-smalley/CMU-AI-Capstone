"""The `claude` executor's generated settings (spec §8.2).

Claude Code's sandbox covers shell commands only. File tools, WebFetch and MCP run outside it, so
the same settings file also limits the file tools to the worktree and denies the web tools and the
CLIs' credential dirs with permission rules. Absolute paths in permission rules start with `//`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

# Credential and config dirs no run may touch (spec §6.5, §8.2).
PRIVATE_DIRS = ("~/.claude/**", "~/.codex/**", "~/.ssh/**", "~/.aws/**", "~/.config/gh/**")


def private_dirs(env: dict[str, str]) -> list[str]:
    """Credential dirs to deny: the defaults, plus Claude's own config dir when the run is
    told to use another one (`CLAUDE_CONFIG_DIR` holds its login then)."""
    dirs = list(PRIVATE_DIRS)
    config = env.get("CLAUDE_CONFIG_DIR", "").strip()
    if config:
        dirs.append(f"/{Path(config).expanduser().resolve()}/**")
    return dirs


def generate_settings(
    worktree: Path,
    allowlist: list[str],
    git_dir: Path | None = None,
    private: list[str] | None = None,
) -> dict[str, Any]:
    """Settings for one run: write only the worktree, reach only `allowlist` from the shell.

    `git_dir` is the repo's shared git dir. A linked worktree's sandbox may still write it, and
    with it any branch, so it is denied outright: dogg.foo commits a run's work itself (S31).
    Bash may never retry outside the sandbox (`allowUnsandboxedCommands`), since the `Bash` allow
    rule would approve that retry without a prompt.
    """
    root = f"/{worktree}/**"  # "//abs/path/**": an absolute path in a permission rule
    deny_write = [str(git_dir)] if git_dir is not None else []
    private = list(PRIVATE_DIRS) if private is None else private
    # The sandbox's own form of each dir, so Bash can't read it either ("//x/**" -> "/x").
    deny_read = [p.removeprefix("/").removesuffix("/**") for p in private]
    return {
        # The shell's commands get it too, not only the CLI's own process.
        "env": {"PYTHONDONTWRITEBYTECODE": "1"},
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "filesystem": {
                "allowWrite": [str(worktree)],
                "denyWrite": deny_write,
                "denyRead": deny_read,
            },
            "network": {"allowedDomains": list(allowlist)},
        },
        "permissions": {
            "allow": [f"Read({root})", f"Edit({root})", f"Write({root})", "Bash"],
            "deny": [
                "WebFetch",
                "WebSearch",
                *(f"{tool}({path})" for path in private for tool in ("Read", "Edit")),
                *([f"Edit(/{git_dir}/**)"] if git_dir is not None else []),
            ],
        },
    }
