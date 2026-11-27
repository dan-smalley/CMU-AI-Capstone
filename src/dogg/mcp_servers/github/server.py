"""github-mcp as stdio tools (spec §6.2).

A server is started with the tools a role may use (`--tools a,b`), and only those are
registered, so a write tool never exists in an agent's process (§5.1, §6.5).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from dogg.agents.untrusted import label
from dogg.mcp_servers import check_tools
from dogg.mcp_servers.github.source import LocalSource
from dogg.models import (
    CommitsSinceReview,
    IssueDraft,
    IssueSummary,
    PrRef,
    PrState,
    ReviewThread,
)

READ_TOOLS = frozenset(
    {"list_review_threads", "get_pr_state", "find_pr", "list_issues", "list_commits_since_review"}
)
WRITE_TOOLS = frozenset({"file_deferred_issue", "reply_to_thread"})
TOOLS = READ_TOOLS | WRITE_TOOLS


def labelled_thread(thread: ReviewThread) -> ReviewThread:
    """The thread with each comment and its diff hunk inside an untrusted label (S17)."""
    comments = [
        c.model_copy(update={"body": label(f"thread:{thread.id}:comment:{i}", c.body)})
        for i, c in enumerate(thread.comments)
    ]
    hunk = label(f"thread:{thread.id}:diff_hunk", thread.diff_hunk) if thread.diff_hunk else None
    # Which model reviewed is for people: an agent's input leaves it out.
    return thread.model_copy(update={"comments": comments, "diff_hunk": hunk, "reviewed_by": None})


def labelled_issue(issue: IssueSummary) -> IssueSummary:
    source = f"issue:{issue.number}"
    return issue.model_copy(
        update={"title": label(f"{source}:title", issue.title), "body": label(source, issue.body)}
    )


def build_server(source: LocalSource, tools: Iterable[str]) -> FastMCP:
    """Tools for agents. Text that came from a reviewer, an issue or a commit is returned inside
    an untrusted label (S17); the in-process `LocalSource` functions return it raw."""
    wanted = check_tools(tools, TOOLS)
    server = FastMCP("github")

    def tool(fn: Callable[..., Any]) -> None:
        if fn.__name__ in wanted:
            server.tool()(fn)

    def list_review_threads(pr: PrRef, since: datetime | None = None) -> list[ReviewThread]:
        """The PR's review threads from the reviewers configured for its base branch."""
        return [labelled_thread(t) for t in source.list_review_threads(pr, since)]

    def get_pr_state(pr: PrRef) -> PrState:
        """Whether the PR is open or merged, and its head commit."""
        return source.get_pr_state(pr)

    def find_pr(repo: str, head_branch: str) -> PrRef | None:
        """The PR for a head branch, or null."""
        return source.find_pr(repo, head_branch)

    def list_issues(
        repo: str,
        state: Literal["open", "closed", "all"] = "open",
        since: datetime | None = None,
    ) -> list[IssueSummary]:
        """The repo's issues, to check a deferral against existing ones."""
        return [labelled_issue(i) for i in source.list_issues(repo, state, since)]

    def list_commits_since_review(pr: PrRef, thread_id: str) -> CommitsSinceReview:
        """Commits on the PR after the thread's first comment, oldest first, with whether each
        changes the thread's file within 10 lines of its line."""
        found = source.list_commits_since_review(pr, thread_id)
        commits = [
            c.model_copy(update={"message": label(f"commit:{c.sha[:12]}", c.message)})
            for c in found.commits
        ]
        return found.model_copy(update={"commits": commits})

    def file_deferred_issue(
        repo: str, draft: IssueDraft, back_link: str, dry_run: bool = True
    ) -> dict[str, Any]:
        """File a deferred issue. A dry run returns what would be filed."""
        return source.file_deferred_issue(repo, draft, back_link, dry_run)

    def reply_to_thread(
        thread_id: str, body: str, resolve: bool, dry_run: bool = True
    ) -> dict[str, Any]:
        """Reply on a review thread. A dry run returns what would be posted."""
        return source.reply_to_thread(thread_id, body, resolve, dry_run)

    for fn in (
        list_review_threads,
        get_pr_state,
        find_pr,
        list_issues,
        list_commits_since_review,
        file_deferred_issue,
        reply_to_thread,
    ):
        tool(fn)
    return server
