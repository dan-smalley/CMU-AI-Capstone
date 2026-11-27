"""The example config file `dogg init` copies (spec §15)."""

from __future__ import annotations

from importlib import resources
from pathlib import Path

EXAMPLE = "dogg.example.toml"


def example_text(name: str = EXAMPLE) -> str:
    """The example's text: packaged in a wheel under dogg/data, else at the repo root."""
    packaged = resources.files("dogg").joinpath("data", name)
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    repo_root = Path(__file__).resolve().parents[2]
    return (repo_root / name).read_text(encoding="utf-8")
