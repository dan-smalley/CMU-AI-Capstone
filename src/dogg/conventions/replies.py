"""Deferred-issue bodies (spec §7.5), replies to reviewers (§7.6) and the mention check (S12).

A reply never @-mentions anyone or calls a bot command: the writer refuses such a body rather
than stripping it, so the user sees what the agent wrote.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal

from dogg.agents.untrusted import scan

# `#<pr>` for a pull request; a stage reviewed locally has no number, so the branch is named.
FIRST_LINE = re.compile(r"^Raised by review on \S.*? and deferred there because .+\.$")
CARRIED_LINE = re.compile(r"^Carried over from .+ so it resurfaces outside that file\.$")


class MentionError(ValueError):
    """A reply would @-mention someone or call a bot command."""


def issue_body(*, pr: int | str, reason: str, what: str, why: str, thread_url: str) -> str:
    """The §7.5 body for an issue deferred from a review thread."""
    reason = reason.strip().rstrip(".")
    return (
        f"Raised by review on #{pr} and deferred there because {reason}.\n"
        "\n"
        "**What was deferred**\n"
        f"{what.strip()}\n"
        "\n"
        "**Why**\n"
        f"{why.strip()}\n"
        "\n"
        f"Review thread: {thread_url}"
    )


def check_issue_body(body: str) -> list[str]:
    """What the body is missing from the §7.5 format; empty when it conforms."""
    lines = body.strip().splitlines()
    problems = []
    if not lines or not (FIRST_LINE.match(lines[0]) or CARRIED_LINE.match(lines[0])):
        problems.append(
            'first line must be "Raised by review on #<pr> and deferred there because <reason>." '
            '(with no PR number, name the branch: "on the <branch> branch")'
        )
    headings = ("**What was deferred**", "**Why**")
    for heading in headings:
        if heading not in lines:
            problems.append(f"missing the {heading} section")
    if all(h in lines for h in headings) and lines.index(headings[0]) > lines.index(headings[1]):
        problems.append("the **What was deferred** section must come before **Why**")
    if not lines or not re.match(r"^(Review thread|Source): \S+$", lines[-1]):
        problems.append('last line must be "Review thread: <thread url>"')
    return problems


CONVENTIONS = """\
Deferred issue format (§7.5)

Title: an imperative outcome ("Retry webhook delivery with backoff"), no prefix, no labels,
no closing period.

Body, these four parts in this order:

    Raised by review on #<pr> and deferred there because <reason>.

    **What was deferred**
    <the finding, in the reviewer's words where the thread has them>

    **Why**
    <reason it is not fixed in this PR>

    Review thread: <thread url>

Replies to reviewers (§7.6)

- fix: "Fixed in <short sha>." It is posted once the commit is on the PR head.
- defer: "Deferred to #<issue>: <one-line why>." For a new issue, write #<issue> literally;
  the number is filled in when the issue is filed.
- dismiss: the reason, as written. It is posted as the reply.

A reply never @-mentions anyone and never calls a bot command.
"""


def reply_text(
    disposition: Literal["fix", "defer", "dismiss"],
    *,
    sha: str | None = None,
    issue: int | None = None,
    why: str | None = None,
    reason: str | None = None,
) -> str:
    """The §7.6 reply for an approved disposition."""
    if disposition == "fix":
        if not sha:
            raise ValueError("a fix reply needs the commit sha")
        return f"Fixed in {sha[:7]}."
    if disposition == "defer":
        if issue is None or not why:
            raise ValueError("a defer reply needs the issue number and a one-line why")
        return f"Deferred to #{issue}: {why.strip().rstrip('.')}."
    if not reason:
        raise ValueError("a dismiss reply needs the approved reason")
    return reason.strip()


def check_reply(body: str, reviewers: Iterable[str] = ()) -> None:
    """Raise `MentionError` if the body mentions anyone or calls a bot command."""
    flags = set(scan(body, reviewers)) & {"mention", "bot_command"}
    if flags:
        raise MentionError(
            "A reply must not @-mention anyone or call a bot command "
            f"({', '.join(sorted(flags))}); edit the reply"
        )
