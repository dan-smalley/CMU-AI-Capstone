"""Helpers shared by the ledger, graph and API tests."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from dogg import tracing
from dogg.gitops import GIT_LOCATION_VARS, default_branch, git
from dogg.models import Project, ProjectSources, RepoRef
from dogg.store import ProjectRecord, Store

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE = REPO_ROOT / "fixtures" / "repos" / "sample.bundle"
PLANNING = "docs/planning-2026-10"


def clone_sample(path: Path) -> Path:
    """Clone the sample bundle with local branches and an identity to commit as."""
    path.parent.mkdir(parents=True, exist_ok=True)
    git(path.parent, "clone", "--quiet", str(BUNDLE), path.name)
    git(path, "branch", "--quiet", "--track", PLANNING, f"origin/{PLANNING}")
    git(path, "config", "user.name", "Sam Rivera")
    git(path, "config", "user.email", "sam@example.com")
    return path


def register_sample(store: Store, repo: Path, project: str = "sample", step: int = 5) -> None:
    store.save_project(
        ProjectRecord(
            project=Project(
                id=project,
                repo=RepoRef(path=repo, default_branch=default_branch(repo)),
                step=step,
                docs=[],
                sources=ProjectSources(threads="standin"),
            )
        )
    )


LANGFUSE_VARS = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "LANGFUSE_HOST")


@contextmanager
def isolated_env() -> Iterator[None]:
    """The autouse per-test isolation, for session fixtures, which are set up before it: no
    dogg or Langfuse settings, no user git config, and no tracing."""
    with pytest.MonkeyPatch.context() as mp:
        for name in ("DOGG_CONFIG", "DOGG_HOME", "DOGG_REPLAY_RECORD", *LANGFUSE_VARS):
            mp.delenv(name, raising=False)
        for name in GIT_LOCATION_VARS:
            mp.delenv(name, raising=False)
        mp.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
        tracing.configure(None)
        yield
