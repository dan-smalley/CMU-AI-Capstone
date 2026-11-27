"""The review half of the conductor: triage, review blockers and triage answers (spec §3.4,
§4.3-4.4, §7.6).

The graph calls github-mcp's functions in process (§4.1). Every write here is keyed (§4.4) and
the local source's writes are no-ops for a key already written, so re-running a node after a
crash files no issue and writes no reply twice.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from dogg.agents.triage import TriageContext, triage_thread
from dogg.conventions.replies import MentionError, check_reply, reply_text
from dogg.discussions import proposal_hash
from dogg.gitops import GitError, git, resolve_ref, rev_parse
from dogg.ledger import Ledger
from dogg.models import (
    Addressing,
    Blocker,
    PrRef,
    ReviewThread,
    TriageAnswer,
    TriageProposal,
    action_key,
    discussion_id,
)
from dogg.store import ProjectRecord, Store

TriageFactory = Callable[[ProjectRecord, Ledger], TriageContext]
ISSUE_PLACEHOLDER = "#<issue>"
_TRAILER = re.compile(r"^Addresses-Review:[ \t]*(\S+)[ \t]*$", re.MULTILINE)


class ReviewError(Exception):
    """An answer that can't be applied to its thread. The message is for the user."""


class ThreadRow(BaseModel):
    """One thread as the triage view shows it (spec §10.2)."""

    thread: ReviewThread
    proposal: TriageProposal | None = None
    approved: bool = False  # the proposal is approved and waits for its fix commit
    addressing: Addressing | None = None
    error: str | None = None
    raw: str | None = None
    pending_reply: bool = False  # an approved fix whose reply is not written yet
    fix_lost: bool = False  # a fix whose reply was written but whose commit left the PR head
    followed_up: bool = False  # the reviewer commented after the thread was addressed
    rejected: bool = False
    addressed: bool = False
    flags: list[str] = []  # injection-like text found in what triage read (S17)
    revision: str  # what the user saw: the thread's content and the row's state


def _revision(thread: ReviewThread, marker: str) -> str:
    text = thread.model_dump_json() + "\n" + marker
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _followed_up(thread: ReviewThread, done: Addressing | None) -> bool:
    """A comment newer than the thread's addressing: the reviewer answered the reply, and the
    thread goes back through triage (§7.6)."""
    return done is not None and any(c.created_at > done.recorded_at for c in thread.comments)


def _changed_since(thread: ReviewThread, when: str | None) -> bool:
    """A comment newer than `when` (an ISO time): the thread changed after it was triaged."""
    if not when:
        return False
    at = datetime.fromisoformat(when)
    return any(c.created_at > at for c in thread.comments)


def revised_proposals(
    store: Store,
    project: str,
    proposals: Mapping[str, TriageProposal],
    triaged_at: Mapping[str, str] | None = None,
) -> dict[str, TriageProposal]:
    """The graph's proposals with each discussion's revision laid over the one it replaced
    (§5.2). A revision whose base is gone (a re-triage after a new comment) no longer counts.
    Discussions never resume the graph, so the revision lives in the store, not the state."""
    found = dict(proposals)
    for discussion in store.list_discussions(project):
        if discussion.agent != "triage" or discussion.proposal is None:
            continue
        thread_id = discussion.subject
        made = (triaged_at or {}).get(thread_id)
        if thread_id in found and proposal_hash(found[thread_id], made) == discussion.base:
            found[thread_id] = TriageProposal.model_validate(discussion.proposal)
    return found


def _first_line(text: str, limit: int = 120) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    return line if len(line) <= limit else line[: limit - 1] + "…"


@dataclass
class Review:
    """One project's review state: its source, its store and the triage agent."""

    ctx: TriageContext
    store: Store
    record: ProjectRecord
    _read_at: datetime | None = None
    _heads: dict[str, str] = field(default_factory=dict)

    @property
    def project(self) -> str:
        return self.record.project.id

    @property
    def repo(self) -> Path:
        return self.ctx.source.repo

    # --- Reads ---

    def find_pr(self, stage: str | None) -> PrRef | None:
        return self.ctx.source.find_pr(self.project, f"stage-{stage or '1'}")

    def threads(self, pr: PrRef) -> list[ReviewThread]:
        return self.ctx.source.list_review_threads(pr)

    def _on(self, sha: str, ref: str) -> bool:
        result = git(self.repo, "merge-base", "--is-ancestor", sha, ref, check=False)
        return result.returncode == 0

    def _head(self, pr: PrRef) -> str:
        if pr.head not in self._heads:
            self._heads[pr.head] = rev_parse(self.repo, resolve_ref(self.repo, pr.head))
        return self._heads[pr.head]

    def on_head(self, sha: str, pr: PrRef) -> bool:
        try:
            return self._on(sha, self._head(pr))
        except GitError:
            return False

    def rows(
        self, values: Mapping[str, Any], threads: list[ReviewThread] | None = None
    ) -> list[ThreadRow]:
        """The rows for the PR's threads; `threads` is a snapshot to use instead of a re-read."""
        pr: PrRef | None = values.get("pr")
        if pr is None:
            return []
        proposals = revised_proposals(
            self.store, self.project, values.get("proposals") or {}, values.get("triaged_at")
        )
        approved: dict[str, TriageProposal] = values.get("approved") or {}
        errors: dict[str, dict[str, str | None]] = values.get("thread_errors") or {}
        thread_flags: dict[str, list[str]] = values.get("thread_flags") or {}
        rejected = self.store.rejected_threads(self.project)
        addressing = self.store.list_addressing(self.project)
        rows = []
        for thread in threads if threads is not None else self.threads(pr):
            done = addressing.get(thread.id)
            proposal = approved.get(thread.id) or proposals.get(thread.id)
            error = errors.get(thread.id) or {}
            # An approval with an addressing already saved is stale (a crash came after the
            # write, before the checkpoint): the addressing is what counts.
            waiting = thread.id in approved and done is None
            pending = waiting or (
                done is not None and done.how == "fix_commit" and done.reply_url is None
            )
            followed = _followed_up(thread, done)
            addressed = (
                done is not None
                and not pending
                and not followed
                and (done.how != "fix_commit" or self.on_head(done.ref, pr))
            )
            fix_lost = (
                done is not None
                and done.how == "fix_commit"
                and done.reply_url is not None
                and not followed
                and not addressed
            )
            is_rejected = thread.id in rejected and not addressed
            if is_rejected:
                marker = "rejected"
            elif done is not None and not (followed and proposal is not None):
                marker = f"{done.model_dump_json()}|pending={pending}"
            elif proposal is not None:
                marker = f"{proposal.model_dump_json()}|approved={waiting}"
            else:
                marker = f"error:{error.get('error')}" if error else "none"
            rows.append(
                ThreadRow(
                    thread=thread,
                    proposal=None
                    if is_rejected or (done and not waiting and not followed)
                    else proposal,
                    approved=waiting,
                    addressing=done,
                    error=error.get("error"),
                    raw=error.get("raw"),
                    pending_reply=pending,
                    fix_lost=fix_lost,
                    followed_up=followed,
                    rejected=is_rejected,
                    addressed=addressed,
                    flags=thread_flags.get(thread.id) or (proposal.input_flags if proposal else []),
                    revision=_revision(thread, marker),
                )
            )
        return rows

    def blockers(self, rows: Iterable[ThreadRow]) -> list[Blocker]:
        """Each thread that is not addressed (§3.4). Every kind blocks with the thread's ID."""
        blockers = []
        for row in rows:
            if row.addressed:
                continue
            thread = row.thread
            where = f"{thread.path}:{thread.line}" if thread.path else thread.reviewer
            done = row.addressing
            if row.rejected:
                why = "proposal rejected; waits for your edit"
            elif row.approved:
                why = "approved fix; waits for a fix run or the commit that fixes it"
            elif row.followed_up and row.proposal is None:
                why = "the reviewer replied after the reply; triage it again"
            elif row.fix_lost and done is not None:
                why = f"fix {done.ref[:7]} is no longer on the PR head; edit or reject it"
            elif done is not None and done.how == "fix_commit" and row.proposal is None:
                why = f"approved fix {done.ref[:7]}; the reply waits until it is on the PR head"
            elif row.error is not None:
                why = f"triage failed: {_first_line(row.error)}"
            elif row.proposal is not None and row.proposal.disposition == "needs_you":
                why = "needs you: edit it to fix, defer or dismiss"
            elif row.proposal is not None:
                why = f"proposed {row.proposal.disposition}"
            else:
                why = "not triaged yet"
            blockers.append(
                Blocker(kind="unaddressed_thread", ref=thread.id, summary=f"{where}: {why}")
            )
        return blockers

    # --- Step 12: triage ---

    def _settled(self, values: Mapping[str, Any]) -> set[str]:
        """Threads triage leaves alone: addressed, proposed, approved or rejected (S29)."""
        proposals = values.get("proposals") or {}
        approved = values.get("approved") or {}
        rejected = self.store.rejected_threads(self.project)
        addressing = self.store.list_addressing(self.project)
        pr: PrRef | None = values.get("pr")
        threads = {t.id: t for t in self.threads(pr)} if pr is not None else {}
        # An addressed thread the reviewer has answered since goes back through triage. An
        # addressing for a thread not on this PR (an earlier stage's) stays as it is.
        current = {
            t
            for t, done in addressing.items()
            if t not in threads or not _followed_up(threads[t], done)
        }
        # A proposal made before the thread's newest comment covers text the reviewer has
        # since added to: triage it again.
        triaged_at: dict[str, str] = values.get("triaged_at") or {}
        fresh = {
            t
            for t in proposals
            if t not in threads or not _changed_since(threads[t], triaged_at.get(t))
        }
        return fresh | set(approved) | rejected | current

    def needs_triage(self, values: Mapping[str, Any]) -> bool:
        """A thread that arrived since the last triage: not settled and not failed before."""
        pr: PrRef | None = values.get("pr")
        if pr is None:
            return False
        known = self._settled(values) | set(values.get("thread_errors") or {})
        return any(t.id not in known for t in self.threads(pr))

    def triage(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Triage every thread that is not settled. A thread whose last triage failed is tried
        again; one that arrived since is triaged for the first time."""
        pr: PrRef = values["pr"]
        proposals = dict(values.get("proposals") or {})
        flags = dict(values.get("thread_flags") or {})
        triaged_at = dict(values.get("triaged_at") or {})
        settled = self._settled(values)
        errors: dict[str, dict[str, str | None]] = {}
        for thread in self.threads(pr):
            if thread.id in settled:
                continue
            started = datetime.now(UTC).isoformat()  # the thread as read for this triage
            outcome = triage_thread(self.ctx, thread)
            # The stand-in's flags on the diff it reviewed go with the thread (S17).
            flags[thread.id] = sorted(set(outcome.flags) | set(thread.input_flags))
            triaged_at[thread.id] = started
            proposals.pop(thread.id, None)  # a stale proposal gives way to the new outcome
            if outcome.proposal is not None:
                proposals[thread.id] = outcome.proposal
            else:
                errors[thread.id] = {"error": outcome.error, "raw": outcome.raw}
        return {
            "proposals": proposals,
            "thread_errors": errors,
            "thread_flags": flags,
            "triaged_at": triaged_at,
        }

    # --- Writes ---

    def _discussed(self, thread_id: str) -> str | None:
        """The summary saved with this thread's last answer, when that answer took a proposal a
        discussion revised (S10). Kept for a fix whose reply waits for its commit."""
        found = self.store.get_discussion(self.project, discussion_id("thread", thread_id))
        return found.reply_summary if found is not None else None

    def _keep_summary(
        self, thread: ReviewThread, chosen: TriageProposal, summary: str | None
    ) -> None:
        """Save the summary as the user left it, before any reply is written, so a replay
        after a crash writes the same reply. Only an answer that took the discussion's own
        revision carries one; any other answer clears it, so an older summary never reaches a
        later reply. Checked like a reply (no mentions)."""
        found = self.store.get_discussion(self.project, discussion_id("thread", thread.id))
        if found is None:
            return
        text = " ".join((summary or "").split())
        if not (chosen.revised and chosen.discussion_id == found.id):
            text = ""
        if text:
            check_reply(text, self.ctx.reviewers(thread))
        kept = found.model_copy(update={"reply_summary": text or None})
        self.store.save_discussion(self.project, kept)

    def _reply(self, thread: ReviewThread, body: str, done: set[str]) -> str:
        summary = self._discussed(thread.id)
        if summary:
            body = f"{body}\n\nFrom the discussion: {summary}"
        resolve = self.record.project.sources.resolve_after_reply  # S12
        # Keyed to the comment it answers as well as its text: after a follow-up the same text
        # is a new reply, while a replay of the same answer is still the same one.
        after = max((c.created_at for c in thread.comments), default=None)
        stamp = after.isoformat() if after else None
        result = self.ctx.source.reply_to_thread(
            thread.id, body, resolve=resolve, dry_run=False, after=stamp
        )
        done.add(action_key("reply", thread.id, f"{stamp}\n{body}"))
        return str(result["url"])

    def _address(
        self,
        thread: ReviewThread,
        how: Literal["fix_commit", "fix_pr", "issue", "dismissal"],
        ref: str,
        reply_url: str | None,
    ) -> Addressing:
        addressing = Addressing(
            thread_id=thread.id,
            how=how,
            ref=ref,
            reply_url=reply_url,
            # When the answer read the thread, not when the write finished: a comment that
            # arrives during the write is newer and reopens the thread.
            recorded_at=self._read_at or datetime.now(UTC),
        )
        self.store.save_addressing(self.project, addressing)
        return addressing

    def _commit_on_pr(self, commit: str, pr: PrRef) -> str:
        """The full sha of a commit that belongs to the PR: it exists and is not already on the
        base. It need not be on the head yet; its reply waits for that (§7.6)."""
        try:
            sha = rev_parse(self.repo, commit.strip())
        except GitError:
            raise ReviewError(f"{commit} is not a commit on the PR: no such commit") from None
        base = resolve_ref(self.repo, pr.base)
        if self._on(sha, base):
            raise ReviewError(f"{commit} is not a commit on the PR: it is already on {pr.base}")
        return sha

    def _defer_reply(self, proposal: TriageProposal, number: int) -> str:
        draft = proposal.reply_draft.strip().replace(ISSUE_PLACEHOLDER, f"#{number}")
        if draft and re.search(rf"#{number}(?!\d)", draft):
            return draft
        why = _first_line(proposal.reason).split(". ")[0]
        return reply_text("defer", issue=number, why=why)

    def _apply(
        self,
        thread: ReviewThread,
        proposal: TriageProposal,
        confirmed_commit: str | None,
        pr: PrRef,
        done: set[str],
    ) -> Literal["addressed", "waiting"]:
        if proposal.disposition == "dismiss":
            body = reply_text("dismiss", reason=proposal.reply_draft.strip() or proposal.reason)
            self._address(thread, "dismissal", body, self._reply(thread, body, done))
            return "addressed"
        if proposal.disposition == "defer":
            if proposal.duplicate_of is not None:
                number = proposal.duplicate_of
                open_issues = {i.number for i in self.ctx.source.list_issues(pr.repo)}
                if number not in open_issues:
                    raise ReviewError(f"#{number} is not an open issue")
            else:
                assert proposal.issue_draft is not None  # TriageProposal's own check
                draft = proposal.issue_draft
                # Check the reply and the issue before filing, so a refused reply can't leave
                # an issue nothing points to.
                reviewers = self.ctx.reviewers(thread)
                # The reply as it will be posted, fallback included; the number doesn't change
                # what the mention check finds, so a provisional one does.
                check_reply(proposal.reply_draft, reviewers)  # chosen when it names the issue
                check_reply(self._defer_reply(proposal, 0), reviewers)  # the fallback
                check_reply(f"{draft.title}\n{draft.body}", reviewers)
                back_link = thread.comments[0].url if thread.comments else None
                issue = self.ctx.source.file_deferred_issue(
                    pr.repo, draft, back_link or f"thread:{thread.id}", dry_run=False
                )
                done.add(action_key("issue", thread.id, f"{draft.title}\n{draft.body}"))
                number = int(issue["number"])
            body = self._defer_reply(proposal, number)
            self._address(thread, "issue", str(number), self._reply(thread, body, done))
            return "addressed"
        if confirmed_commit is None:  # S7: the agent's candidate is never the link on its own
            return "waiting"
        sha = self._commit_on_pr(confirmed_commit, pr)
        self._address(thread, "fix_commit", sha, None)
        self.post_fix_replies(pr, done, only={thread.id})
        return "addressed"

    def link_trailers(
        self,
        pr: PrRef,
        done: set[str],
        since: str | None = None,
        only: Iterable[str] | None = None,
        read_at: datetime | None = None,
    ) -> tuple[list[str], list[str]]:
        """Record a `fix_commit` addressing for each thread an `Addresses-Review: <url>` trailer
        names, and write its `Fixed in` reply (§7.6, §7.8). Only commits after `since` (default:
        the base) are read, and only threads in `only` linked, so an older fix's trailer can't
        answer a newer approval. `read_at` is when the fix run read its threads: a comment newer
        than that is a follow-up it never saw. Returns the threads linked now and the reply
        errors."""
        # The fix run's read time, else now (before the snapshot): a comment after it stays
        # newer than the addressing, so the thread goes back through triage (§7.6).
        self._read_at = read_at or datetime.now(UTC)
        wanted = set(only) if only is not None else None
        threads = {
            t.comments[0].url: t
            for t in self.threads(pr)
            if t.comments and (wanted is None or t.id in wanted)
        }
        known = self.store.list_addressing(self.project)
        start = since or resolve_ref(self.repo, pr.base)
        head = resolve_ref(self.repo, pr.head)
        log = git(self.repo, "log", "--reverse", "--format=%H%n%B%x00", f"{start}..{head}")
        linked: list[str] = []
        for entry in log.stdout.split("\0"):
            sha, _, body = entry.strip().partition("\n")
            for url in _TRAILER.findall(body):
                thread = threads.get(url.strip())
                if thread is None or thread.id in known or thread.id in linked:
                    continue
                self._address(thread, "fix_commit", sha, None)
                linked.append(thread.id)
        errors, _ = self.post_fix_replies(pr, done, only=set(linked))
        return linked, errors

    def postable(self, pr: PrRef, skip: Iterable[str] = ()) -> list[str]:
        """Threads whose approved fix is now on the head and whose reply is not written. A
        thread the reviewer commented on since the fix was approved gets no automatic reply:
        it goes back through triage (§7.6)."""
        skipped = set(skip)
        threads = {t.id: t for t in self.threads(pr) if t.id not in skipped}
        return [
            a.thread_id
            for a in self.store.list_addressing(self.project).values()
            if a.thread_id in threads
            and a.how == "fix_commit"
            and a.reply_url is None
            and not _followed_up(threads[a.thread_id], a)
            and self.on_head(a.ref, pr)
        ]

    def post_fix_replies(
        self, pr: PrRef, done: set[str], only: set[str] | None = None
    ) -> tuple[list[str], set[str]]:
        """Write `Fixed in <sha>.` for each approved fix now on the head (§7.6). Returns the
        errors and the threads that failed."""
        threads = {t.id: t for t in self.threads(pr)}
        errors, failed = [], set()
        for thread_id in self.postable(pr):
            if only is not None and thread_id not in only:
                continue
            addressing = self.store.get_addressing(self.project, thread_id)
            assert addressing is not None
            body = reply_text("fix", sha=addressing.ref)
            try:
                url = self._reply(threads[thread_id], body, done)
            except (MentionError, OSError) as exc:
                errors.append(f"{thread_id}: the reply was not written: {exc}")
                failed.add(thread_id)
                continue
            self.store.save_addressing(
                self.project, addressing.model_copy(update={"reply_url": url})
            )
        return errors, failed

    def _same_fix(self, done: Addressing | None, item: TriageAnswer) -> bool:
        """`done` records the fix commit this answer confirms (a write from before a crash)."""
        if done is None or done.how != "fix_commit" or not item.confirmed_commit:
            return False
        try:
            return rev_parse(self.repo, item.confirmed_commit.strip()) == done.ref
        except GitError:
            return False

    def answer(
        self,
        values: Mapping[str, Any],
        answers: list[TriageAnswer],
        done: set[str],
        seen: Mapping[str, str] | None = None,
    ) -> tuple[dict[str, Any], list[str]]:
        """Apply the user's triage answers (§4.4). Returns the state update and the errors.

        `seen` maps a thread to the revision the user answered; a thread that has changed
        since is not applied. It is checked here, not only before the answer is saved, so a
        crash replay can't apply an answer to something the user never saw."""
        pr: PrRef = values["pr"]
        self._read_at = datetime.now(UTC)
        snapshot = self.threads(pr)  # one read: the check and the writes see the same threads
        revisions = {r.thread.id: r.revision for r in self.rows(values, snapshot)} if seen else {}
        rejected_before = self.store.rejected_threads(self.project)
        triaged_at: dict[str, str] = values.get("triaged_at") or {}
        proposals = dict(values.get("proposals") or {})
        effective = revised_proposals(self.store, self.project, proposals, values.get("triaged_at"))
        approved = dict(values.get("approved") or {})
        thread_errors = dict(values.get("thread_errors") or {})
        threads = {t.id: t for t in snapshot}
        errors: list[str] = []
        for item in answers:
            thread_id = item.thread_id
            thread = threads.get(thread_id)
            if thread is None:
                errors.append(f"{thread_id} is not a review thread on this PR.")
                continue
            current = approved.get(thread_id) or effective.get(thread_id)
            done_before = self.store.get_addressing(self.project, thread_id)
            # A fix can be replaced while its reply is not written (a wrong commit), or once its
            # commit has left the PR head (a rebase dropped it); any other addressing stands.
            replaceable = done_before is not None and (
                _followed_up(thread, done_before)  # the reviewer answered the reply
                or (
                    done_before.how == "fix_commit"
                    and (done_before.reply_url is None or not self.on_head(done_before.ref, pr))
                )
            )
            if done_before is not None and not replaceable:
                # Whatever the state still holds for it is stale: a crash came after the write.
                stale = thread_id in proposals or thread_id in approved
                proposals.pop(thread_id, None)
                approved.pop(thread_id, None)
                thread_errors.pop(thread_id, None)
                if not stale:
                    errors.append(f"{thread_id} is already addressed; its reply has been written.")
                continue
            followed = _followed_up(thread, done_before)
            if not followed and self._same_fix(done_before, item) and current is not None:
                # This answer's own fix, recorded before a crash: its write is done, and only
                # the state still holds the proposal. (Its revision moved because of our write.)
                proposals.pop(thread_id, None)
                approved.pop(thread_id, None)
                thread_errors.pop(thread_id, None)
                continue
            if item.verdict == "reject" and thread_id in rejected_before:
                # Already rejected: this answer's own rejection, saved before a crash (the
                # checkpoint may still hold the proposal). Re-applying it changes nothing, and
                # a new comment doesn't clear a rejection anyway (S29).
                proposals.pop(thread_id, None)
                approved.pop(thread_id, None)
                thread_errors.pop(thread_id, None)
                continue
            # Checked after the cases above, which are this answer's own completed writes:
            # only a change from elsewhere (a new comment, a new proposal) stops it here.
            shown = (seen or {}).get(thread_id)
            if shown is not None and revisions.get(thread_id) != shown:
                errors.append(f"{thread_id} changed after it was shown; look at it again.")
                continue
            if replaceable and item.verdict == "accept" and not (followed and current is not None):
                # An old fix with nothing new to accept; a follow-up's fresh proposal can be.
                errors.append(f"{thread_id} has a fix to replace; edit or reject it.")
                continue
            if item.verdict == "reject":
                if replaceable:
                    self.store.delete_addressing(self.project, thread_id)
                # S29 (a): the proposal is dropped and the row waits for the user's own edit.
                self.store.save_rejection(self.project, thread_id)
                proposals.pop(thread_id, None)
                approved.pop(thread_id, None)
                thread_errors.pop(thread_id, None)
                continue
            if item.verdict == "edit":
                assert item.edited is not None
                known = (values.get("thread_flags") or {}).get(thread_id)
                flags = known or (current.input_flags if current is not None else [])
                # The user's own proposal, never the discussion's revision (S10).
                chosen = item.edited.model_copy(
                    update={"input_flags": flags, "revised": False, "discussion_id": None}
                )
            elif current is None:
                errors.append(f"{thread_id} has no proposal to accept; edit it instead.")
                continue
            elif thread_id not in approved and _changed_since(thread, triaged_at.get(thread_id)):
                errors.append(
                    f"{thread_id} has a comment newer than its proposal; check the gate again "
                    "to triage it, or edit it."
                )
                continue
            elif current.disposition == "needs_you":
                errors.append(
                    f"{thread_id} needs you: edit it to fix, defer or dismiss. "
                    "It can't be accepted as it is."
                )
                continue
            else:
                chosen = current
            kept = self.store.get_discussion(self.project, discussion_id("thread", thread_id))
            try:
                if chosen.disposition == "fix" and item.confirmed_commit:
                    self._commit_on_pr(item.confirmed_commit, pr)  # before the summary changes
                self._keep_summary(thread, chosen, item.summary)
                outcome = self._apply(thread, chosen, item.confirmed_commit, pr, done)
            except (ReviewError, MentionError, GitError, ValueError, OSError) as exc:
                if kept is not None:  # a refused answer leaves the saved summary as it was
                    self.store.save_discussion(self.project, kept)
                # An error on one thread, never a crash: a saved answer that raised here would
                # raise again on every resume, and the project could not move on.
                errors.append(f"{thread_id}: {exc}")
                continue
            self.store.clear_rejection(self.project, thread_id)
            proposals.pop(thread_id, None)
            thread_errors.pop(thread_id, None)
            if outcome == "waiting":
                if replaceable:  # the edit replaced a fix with one that has no commit yet
                    self.store.delete_addressing(self.project, thread_id)
                approved[thread_id] = chosen
            else:
                approved.pop(thread_id, None)
        update = {"proposals": proposals, "approved": approved, "thread_errors": thread_errors}
        return update, errors
