"""Build the made-up sample project as a git bundle (stage 1, Task 1).

Run `uv run python fixtures/build_sample.py` to rewrite `fixtures/repos/sample.bundle`. Add
`--checkout` to also clone it to `fixtures/repos/sample/`, the path `dogg.example.toml` names; that
checkout is git-ignored and is never overwritten. The ground
truth in `fixtures/decisions/sample.json` is written by hand, not generated, so a mistake in this
script or in the parser cannot quietly agree with itself.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUNDLE = HERE / "repos" / "sample.bundle"
CHECKOUT = HERE / "repos" / "sample"
PLANNING_BRANCH = "docs/planning-2026-10"

IDEA = """\
# Trailpost

A shared noticeboard for hiking clubs: trail closures, meet-ups and lost gear in one place.
"""

PRIOR_ART = """\
# Prior art

Club mailing lists and group chats are what people use today. Neither keeps a closure notice
findable after a week.
"""

FEASIBILITY = """\
# Feasibility

One small web app and one database. We need to decide whether notices expire on their own or
whether a club officer has to remove them.

Open question: should a club be able to import its old mailing list archive?
"""

NAMING = """\
# Naming

### N1 — Product name

**Decided by:** Sam, before design

| Option | Ramifications |
|---|---|
| (a) Trailpost | The .com is registered; the .app is free |
| (b) Cairn | Short, but collides with an existing package |

**Recommended: (a).**
"""

DESIGN_REFERENCE = """\
# Trailpost design reference

### A1 — Hosting

**Decided by:** Sam, before the spec

| Option | Ramifications |
|---|---|
| (a) One small VM | Cheap and simple |
| (b) A managed platform | Less to run, costs more |

**Recommended: (b).**

### A2 — Map tiles

| Key | Label | Ramifications |
|---|---|---|
| a | A hosted tile service | Pay per view |
| b | Self-hosted tiles | Free to serve, large to store |

**decided 2026-10-05, (a) A hosted tile service**

**Decided by:** before the design reference
"""

PLAN = """\
# Trailpost implementation plan

**P1.** How do clubs sign up?

**Decided by:** Sam, before the spec

| Option | Label | Ramifications |
|---|---|---|
| Option a | Invite only | Slow start, no spam |
| Option b | Open sign-up | Fast start, needs moderation |

**Recommended: (a).**

**P2.** Which roles exist at launch?

**Decided by:** before the roadmap

| Option | Ramifications |
|---|---|
| (a) Member and officer | Covers every flow we know of |
| (b) Member, officer and admin | One more role to test |

### Review log

P2: a — two roles are enough, 2026-10-09
"""

SPEC = """\
# Trailpost spec

## Decisions

| ID | Decision | Recommended | Decide by | Decided |
|---|---|---|---|---|
| S1 | Database | (a) SQLite | Before planning | |
| S2 | Notice expiry | (b) Expire after 30 days | Before Stage 1 | (b) Expire after 30 days |
| S3 | Search | (a) Postgres full text | Phase 2 | |
| S4 | Photo storage | (a) Local disk | Before phase 3 | |
| S5 | Moderation queue | (b) Officers only | Before merge | (a) Everyone |
| S6 | Email digests | (a) Weekly | Stage 2 | |
| S7 | Digest schedule | (a) Monday morning | Once S6 is answered | |
| S8 | Digest template | (a) Plain text | After S7 | |
| S9 | Analytics | (a) None | When the budget allows | |
| S10 | Dark mode | (a) Follow the system | | |
| S11 | Release checklist | (a) A checklist in the PR | Before the PR merges | |
| S12 | Doc style | (a) Plain markdown | Before the design reference | |
| S13 | Spec review | (a) One reader | Before spec | |
| S14 | Planning cadence | (a) Per stage | Before the roadmap | |

### S1 — Database

| Option | Ramifications |
|---|---|
| (a) SQLite | One file, enough for one club at a time |
| (b) Postgres | More to run, more room to grow |

**Recommended: (a).**

### S2 — Notice expiry

**decided 2026-10-07, (b) Expire after 30 days**

| Option | Ramifications |
|---|---|
| (a) Never expire | The board fills up |
| (b) Expire after 30 days | Officers can renew a notice that still matters |

### S5 — Moderation queue

**decided 2026-10-08, (b) Officers only**

| Option | Ramifications |
|---|---|
| (a) Everyone | Quick, and open to abuse |
| (b) Officers only | Slower, and accountable |

### S6 — Email digests

| Option | Ramifications |
|---|---|
| (a) Weekly | Low noise |
| (b) Daily | Closures reach people sooner |

### Review log

S2: b — expiry keeps the board honest, 2026-10-07
"""

README_MAIN = """\
# Trailpost

A noticeboard for hiking clubs.
"""

README_PLANNING = """\
# Trailpost

A noticeboard for hiking clubs.

## Roadmap

| Stage | Scope | Exit |
|---|---|---|
| 0 Skeleton | Package and CI | CI is green |
| 1 Notices | Post and read notices | A notice can be posted |
| 2 Digests | Weekly email | A digest is sent |
| 3 Photos | Photo uploads | A photo is shown |
"""

STAGE_0 = """\
# Stage 0 — Skeleton

### Task 1 — Package

**Depends on:** none
"""

STAGE_1 = """\
# Stage 1 — Notices

### Task 1 — Post a notice

**Depends on:** none
"""

# Stage 2 stands on its own: `stage-1` is not merged into main in the sample, so these tasks
# don't use its notice model. Two independent tasks, then one that needs both (spec §4.5, S32).
STAGE_2 = """\
# Stage 2 — Digests

A weekly email digest of each club's notices.

### Task 1 — Build the digest

**Depends on:** none

Add `trailpost/digest.py` with `build_digest(club: str, notices: list[dict]) -> str`. Each
notice is a dict with `kind`, `title` and `posted_at` (ISO date). The digest is plain text: a
heading with the club name, then one line per notice, newest first, grouped by kind. An empty
list gives "No new notices this week." Add tests in `tests/test_digest.py`.

### Task 2 — Weekly schedule

**Depends on:** none

Add `trailpost/schedule.py` with `next_send(now: datetime) -> datetime`: the next Monday at
07:00 in `now`'s timezone, strictly after `now`. Add tests in `tests/test_schedule.py`.

### Task 3 — Send the digest

**Depends on:** Task 1, Task 2

Add `trailpost/send.py` with `send_digest(club: str, notices: list[dict], relay_url: str,
now: datetime) -> bool`. It builds the digest with `build_digest`, and posts it as JSON
(`{"club", "body", "send_at"}`, `send_at` from `next_send`) to the club's mail relay with
`urllib.request`. It returns whether the relay answered 2xx. Add tests that stub the relay.
"""

PROPOSAL = """\
# Trailpost proposal

An early pitch, replaced by the implementation plan.
"""

STAGE_1_BRANCH = "stage-1"

NOTICES_V1 = """\
\"\"\"Notices: what a club posts on its board.\"\"\"

from dataclasses import dataclass
from datetime import datetime

KINDS = ("closure", "meetup", "lost-gear")


@dataclass
class Notice:
    id: int
    club: str
    kind: str
    title: str
    body: str
    posted_at: datetime


def make_notice(id: int, club: str, kind: str, title: str, body: str, now: datetime) -> Notice:
    if kind not in KINDS:
        raise ValueError(f"unknown kind: {kind}")
    return Notice(id, club, kind, title.strip(), body, now)
"""

NOTICES_V2 = (
    NOTICES_V1.replace(
        "from datetime import datetime\n", "from datetime import datetime, timedelta\n"
    )
    + """\


EXPIRY = timedelta(days=30)


def is_expired(notice: Notice, now: datetime) -> bool:
    return now - notice.posted_at > EXPIRY
"""
)

NOTICES_V3 = NOTICES_V2.replace(
    "    return Notice(id, club, kind, title.strip(), body, now)\n",
    "    title = title.strip()\n"
    "    if not title:\n"
    '        raise ValueError("a notice needs a title")\n'
    "    return Notice(id, club, kind, title, body, now)\n",
)

STORE_V1 = """\
\"\"\"Notices are kept in one SQLite file per board (S1).\"\"\"

import sqlite3
from datetime import datetime

from trailpost.notices import Notice

SCHEMA = \"\"\"
create table if not exists notices (
    id integer primary key,
    club text not null,
    kind text not null,
    title text not null,
    body text not null,
    posted_at text not null
)
\"\"\"


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.execute(SCHEMA)
    return db


def add(db: sqlite3.Connection, club: str, kind: str, title: str, body: str, now: datetime) -> int:
    cur = db.execute(
        "insert into notices (club, kind, title, body, posted_at) values (?, ?, ?, ?, ?)",
        (club, kind, title, body, now.isoformat()),
    )
    db.commit()
    return cur.lastrowid


def for_club(db: sqlite3.Connection, club: str) -> list[Notice]:
    rows = db.execute(f"select * from notices where club = '{club}'").fetchall()
    return [Notice(r[0], r[1], r[2], r[3], r[4], datetime.fromisoformat(r[5])) for r in rows]
"""

STORE_V2 = STORE_V1.replace(
    "db.execute(f\"select * from notices where club = '{club}'\")",
    'db.execute("select * from notices where club = ?", (club,))',
)

APP = """\
\"\"\"Handlers for posting and reading a club's notices.\"\"\"

from datetime import datetime, timezone

from trailpost import store
from trailpost.notices import is_expired, make_notice

DB_PATH = "trailpost.db"


def post_notice(club: str, form: dict[str, str]) -> dict[str, int]:
    db = store.connect(DB_PATH)
    now = datetime.now(timezone.utc)
    notice = make_notice(0, club, form["kind"], form["title"], form.get("body", ""), now)
    notice_id = store.add(db, club, notice.kind, notice.title, notice.body, now)
    return {"id": notice_id}


def list_notices(club: str) -> list[dict[str, object]]:
    db = store.connect(DB_PATH)
    now = datetime.now(timezone.utc)
    notices = store.for_club(db, club)
    return [
        {"id": n.id, "kind": n.kind, "title": n.title, "body": n.body}
        for n in notices
        if not is_expired(n, now)
    ]
"""

TESTS_V1 = """\
from datetime import datetime, timedelta, timezone

import pytest

from trailpost.notices import is_expired, make_notice

NOW = datetime(2026, 10, 13, tzinfo=timezone.utc)


def test_make_notice_strips_the_title():
    notice = make_notice(1, "peaks", "closure", "  Ridge trail shut  ", "", NOW)
    assert notice.title == "Ridge trail shut"


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        make_notice(1, "peaks", "party", "Bring snacks", "", NOW)


def test_a_notice_expires_after_30_days():
    notice = make_notice(1, "peaks", "meetup", "Saturday hike", "", NOW)
    assert not is_expired(notice, NOW + timedelta(days=30))
    assert is_expired(notice, NOW + timedelta(days=31))
"""

TESTS_V2 = (
    TESTS_V1
    + """\


def test_a_blank_title_is_refused():
    with pytest.raises(ValueError):
        make_notice(1, "peaks", "closure", "   ", "", NOW)
"""
)

# (branch, date, subject, files to write, files to delete), in order.
Commit = tuple[str, str, str, dict[str, str], list[str]]
COMMITS: list[Commit] = [
    ("main", "2026-10-01", "Add the readme", {"README.md": README_MAIN}, []),
    ("main", "2026-10-01", "Add the idea", {"docs/idea.md": IDEA}, []),
    ("main", "2026-10-02", "Add prior art notes", {"reports/prior-art.md": PRIOR_ART}, []),
    (
        "main",
        "2026-10-02",
        "Add the feasibility notes",
        {"architecture/feasibility.md": FEASIBILITY},
        [],
    ),
    ("main", "2026-10-03", "Add naming candidates", {"docs/naming.md": NAMING}, []),
    ("main", "2026-10-03", "Add the first proposal", {"trailpost-proposal.md": PROPOSAL}, []),
    ("main", "2026-10-04", "Retire the first proposal", {}, ["trailpost-proposal.md"]),
    (
        PLANNING_BRANCH,
        "2026-10-05",
        "Add the design reference",
        {"trailpost-design-reference.md": DESIGN_REFERENCE},
        [],
    ),
    (
        PLANNING_BRANCH,
        "2026-10-06",
        "Add the implementation plan",
        {"trailpost-implementation-plan.md": PLAN},
        [],
    ),
    (PLANNING_BRANCH, "2026-10-07", "Add the spec", {"spec/README.md": SPEC}, []),
    (
        PLANNING_BRANCH,
        "2026-10-09",
        "Add the roadmap and stage plans",
        {
            "README.md": README_PLANNING,
            "docs/superpowers/plans/stage-0.md": STAGE_0,
            "docs/superpowers/plans/stage-1.md": STAGE_1,
            "docs/superpowers/plans/stage-2.md": STAGE_2,
        },
        [],
    ),
    (
        STAGE_1_BRANCH,
        "2026-10-12",
        "Add the notice model",
        {"trailpost/__init__.py": "", "trailpost/notices.py": NOTICES_V1},
        [],
    ),
    (STAGE_1_BRANCH, "2026-10-12", "Store notices in SQLite", {"trailpost/store.py": STORE_V1}, []),
    (
        STAGE_1_BRANCH,
        "2026-10-12",
        "Expire notices after 30 days",
        {"trailpost/notices.py": NOTICES_V2},
        [],
    ),
    (STAGE_1_BRANCH, "2026-10-13", "Add the post and list handlers", {"trailpost/app.py": APP}, []),
    (
        STAGE_1_BRANCH,
        "2026-10-13",
        "Add tests for notices",
        {"tests/test_notices.py": TESTS_V1},
        [],
    ),
    # Review comments arrive on 2026-10-14; these two are the known fixes for two threads.
    (
        STAGE_1_BRANCH,
        "2026-10-15",
        "Use a query parameter for the club name",
        {"trailpost/store.py": STORE_V2},
        [],
    ),
    (
        STAGE_1_BRANCH,
        "2026-10-15",
        "Reject notices with an empty title",
        {"trailpost/notices.py": NOTICES_V3, "tests/test_notices.py": TESTS_V2},
        [],
    ),
]


def _env(date: str) -> dict[str, str]:
    stamp = f"{date}T12:00:00+00:00"
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.devnull,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Sam Rivera",
        "GIT_AUTHOR_EMAIL": "sam@example.com",
        "GIT_COMMITTER_NAME": "Sam Rivera",
        "GIT_COMMITTER_EMAIL": "sam@example.com",
        "GIT_AUTHOR_DATE": stamp,
        "GIT_COMMITTER_DATE": stamp,
    }


def _git(repo: Path, date: str, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, env=_env(date), check=True, capture_output=True)


def build(bundle: Path = BUNDLE) -> Path:
    """Write the bundle. The same input gives the same bytes on the same git."""
    bundle = (
        bundle.resolve()
    )  # git runs inside the temporary repo, so a relative path would land there
    bundle.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "sample"
        repo.mkdir()
        first = COMMITS[0][1]
        _git(repo, first, "init", "--quiet", "--initial-branch=main")
        current, branches = "main", {"main"}
        for branch, date, subject, writes, deletes in COMMITS:
            if branch != current:  # every other branch starts from main's tip
                if branch in branches:
                    _git(repo, date, "switch", "--quiet", branch)
                else:
                    _git(repo, date, "switch", "--quiet", "-c", branch, "main")
                current = branch
                branches.add(branch)
            for path, text in writes.items():
                target = repo / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="\n")
                _git(repo, date, "add", path)
            for path in deletes:
                _git(repo, date, "rm", "--quiet", path)
            _git(repo, date, "commit", "--quiet", "-m", subject)
        _git(repo, first, "switch", "--quiet", "main")
        _git(
            repo, first, "-c", "pack.threads=1", "bundle", "create", "--quiet", str(bundle), "--all"
        )
    return bundle


def checkout(bundle: Path = BUNDLE, path: Path = CHECKOUT) -> Path:
    """Clone the bundle to `path` with every branch local. Refuses an existing path, so a
    checkout someone has been working in is never replaced."""
    bundle, path = bundle.resolve(), path.resolve()
    if path.exists():
        raise SystemExit(f"{path} already exists; delete it first to re-clone")
    path.parent.mkdir(parents=True, exist_ok=True)
    date = COMMITS[0][1]
    _git(path.parent, date, "clone", "--quiet", str(bundle), path.name)
    for branch in (PLANNING_BRANCH, STAGE_1_BRANCH):
        _git(path, date, "branch", "--quiet", "--track", branch, f"origin/{branch}")
    return path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("bundle", nargs="?", type=Path, default=BUNDLE)
    parser.add_argument(
        "--checkout", action="store_true", help=f"also clone the bundle to {CHECKOUT}"
    )
    args = parser.parse_args(argv)
    print(build(args.bundle))
    if args.checkout:
        print(checkout(args.bundle))


if __name__ == "__main__":
    main(sys.argv[1:])
