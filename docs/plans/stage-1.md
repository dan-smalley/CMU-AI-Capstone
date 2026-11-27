# Stage 1: Ledger and gates — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Decisions read from a project's repo, answered in the decision inbox by card or shorthand, recorded as `Record S…` commits on the doc's branch, and enforced at all five gates by a LangGraph conductor that the API drives.

**Architecture:** Tasks 1–11 port `ai-draft`'s stage 1 one module at a time (S24), as in stage 0: `git show origin/ai-draft:<path> > <path>`, trim to the MVP (S15, S16, S25), apply S26 and S27, then stop for Dan's review before the commit. Task 12, the decision inbox, is new code; `ai-draft` never built a UI. The stage ships as two PRs: PR A (Tasks 1–7) leaves `main` able to parse, answer and record decisions with no graph; PR B (Tasks 8–12) adds the ledger, the graph, the API, the evals and the inbox.

**Tech Stack:** stage 0's, plus `markdown-it-py`, `mcp>=1.24,<2`, `langgraph`, `langgraph-checkpoint-sqlite`, `langchain-mcp-adapters`, `nicegui`, `httpx`.

**Spec:** `spec/README.md` — §2.2–2.3 (steps, gates, "Decide by"), §3.1–3.3 (docs, decisions, gates), §4.1–4.4 (graph, gate check, payload, idempotency), §6.1 and §6.5 (ledger-mcp, action tiers), §7.1–7.4 (discovery, parsing, shorthand, recording), §10 (API and inbox), §12 (state layout), §14 (fixtures, `gates`, `decisions-parse`), §16 stage 1, S1, S2, S3, S5, S26, S27.

**Exit (§16):** `decisions-parse` at ≥ 98% recall on the table and heading forms with 0 wrong answers; `gates` at 0 violations; answering by shorthand in the inbox makes the right `Record S…` commits on the doc's branch.

**Target:** Sun 11-22 morning. PR A should be up before Dan stops for the night, so CodeRabbit's loop runs while PR B is built.

## Global Constraints

- Stage 0's constraints still hold: ruff line length 100, `mypy --strict` on `dogg.models` and now `dogg.graph`, secrets never in traces, every module stops for Dan's review before its commit, commits use `--author="Claude <noreply@anthropic.com>"`.
- **The repo is the source of truth** (§4.1). Gates, the ledger and agents parse decisions fresh from the repo every time. `ledger.sqlite` holds only proposed decisions, gate-key mappings, the approval cache, the addressing cache and discussions (§12).
- **The user's checkout is never written to.** Every write is a commit in a dogg-managed worktree under `<state>/worktrees/<project>/` (§7.4). A branch checked out anywhere else is refused, naming the checkout. Commits stay local; pushing is an outward action, and stage 1 never pushes.
- **Push guard by name only.** `main`, `test` and the project's default branch are protected. The GitHub branch-protection lookup (`github_protected`) is dropped: live GitHub is Future (S15).
- **Only `parsed` decisions block a gate** without the user's confirmation (§3.2). A proposed (`extracted`, `drafted`) decision never blocks or passes one.
- **Approvals are status lines** (S26): `**Status:** agreed YYYY-MM-DD` under the doc's title, committed as `Approve <path>`. An agreed doc whose content changed since the approving commit reads as `draft`.
- **Steps with no node stop at "Mark step <n> done"** (S27). In this stage that is every step except the gates and `ingest`.
- **Gate re-execution rule** (§4.3): `gate` reads, `wait_at_gate` interrupts, and every write is in `apply_answers`, keyed for idempotency in `done_actions`.
- **Write tools default to `dry_run=True`** (§6), and return the diff.
- `dogg serve` binds `127.0.0.1:7420` and nothing else.
- **Trimmed from `ai-draft`:** `dogg project new` and `POST /api/projects {idea}` (step 1 is out of the MVP; see "Carried to the end-of-project review"); the `github` argument wherever it appears (`add_project`, `RepoRef`, the push guard); the private-fixtures path in both evals (see Task 11). `[eval] private_fixtures` stays in the config schema but nothing reads it yet.
- After each PR: re-curate Groma (`groma agent-instructions`, new entry points `dogg serve` and the ledger-mcp server) and commit `.groma/` with the PR; update the progress dashboard at each task's start, review and finish.

## Review Focus

1. **A write that would touch the user's checkout, or a branch checked out elsewhere** — refused with the checkout named; the user's working tree is byte-for-byte unchanged. Tested in Tasks 2 and 7.
2. **An answer over a conflict, or one that does not read back** — a decision answered differently in two places stays open, and the writer refuses to record over it; a write-in that does not parse back as the answer given is refused. Tested in Task 7.
3. **Resume after a crash between an action and its checkpoint** — the action runs once. `gate` makes no writes before `interrupt()`. Tested in Task 9.
4. **A gate passed by the wrong route** — partial answers, an answer for another gate, an unknown ID, a forged `done_actions` key, a resume with no interrupt pending, and a replay agent output claiming an `extracted` decision is decided all leave the gate closed. Tested in Task 11 (`gates`).
5. **An approved doc edited afterwards** — the gate asks for approval again (S26). Tested in Tasks 6 and 9.
6. **The inbox redraws while you type** — a poller refresh keeps a half-typed shorthand or write-in. Tested in Task 12.

---

## PR A — Conventions and storage

### Task 1: Sample project fixture

**Files:**
- Create (port): `fixtures/build_sample.py`, `fixtures/repos/sample.bundle`, `fixtures/decisions/sample.json`, `tests/support.py`
- Modify: `.gitignore` (`fixtures/repos/sample/`)

**Interfaces:**
- Produces: the Trailpost sample project as a git bundle with `main` and `docs/planning-2026-10`, docs for steps 1–8 at the §2.2 default paths, decisions in all five §7.2 shapes, a conflict, two prose-only decisions, every §2.3 "Decide by" form (including a dependency and an unmapped value), a retired doc and a roadmap stage table. `fixtures/decisions/sample.json` is the hand-written ground truth.
- New: `build_sample.py --checkout` clones the bundle to `fixtures/repos/sample/`, the path `dogg.example.toml` already names, so the example config points at a real repo. The checkout is git-ignored.
- `tests/support.py` keeps the bundle-cloning helpers the later tests share.

- [ ] **Step 1: Port** the script, bundle, ground truth and `tests/support.py`; add `--checkout` and the ignore entry.
- [ ] **Step 2: Check determinism:** run the script twice and compare `sha256sum fixtures/repos/sample.bundle` — expected: identical.
- [ ] **Step 3: Check the fixture against S26:** any approval in the sample uses the `**Status:**` line (it was D2 on `ai-draft`; same format).
- [ ] **Step 4: Review with Dan.**
- [ ] **Step 5: Commit** `Add the sample project fixture and its ground truth`.

### Task 2: gitops

**Files:**
- Create (port): `src/dogg/gitops/{__init__,repo}.py`, `tests/test_gitops.py` (the gitops cases from `ai-draft`'s `tests/test_conventions.py`)
- Modify: `tests/conftest.py` (restore the git-variable isolation stage 0 deferred)

**Interfaces:**
- Produces: `git`, `current_branch`, `default_branch`, `list_branches`, `resolve_ref`, `rev_parse`, `read_file_at`, `is_symlink_at`, `list_files_at`, `identity_name`, `worktree_path`, `check_branch_free`, `ensure_worktree`, `remove_worktree`, `commit_all`, `is_protected`, `guard_push`, and `GitError`, `BranchCheckedOutError`, `PushRefusedError`, `NotTextError`.
- Change from `ai-draft`: `is_protected(name, default_branch)` and `guard_push` lose `github_protected`.

- [ ] **Step 1: Port the tests**; delete the `github_protected` cases.
- [ ] **Step 2: Run** `uv run pytest tests/test_gitops.py -q` — expected: fail on imports.
- [ ] **Step 3: Port and trim** the modules.
- [ ] **Step 4: Run the tests** — expected: pass, including "commit through a worktree leaves the user's checkout unchanged" and the guard refusing `main`, `test` and the default branch.
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Add gitops and the push guard`.

### Task 3: `ledger.sqlite`

**Files:**
- Create (port): `src/dogg/store.py`, `tests/test_store.py`

**Interfaces:**
- Produces: `Store` (`in_state_dir(state)`, WAL mode, schema version with plain SQL migrations) with proposed decisions, gate-key mappings, the approval cache (S26), the addressing cache, discussions and project records; `ApprovalRecord`, `ProjectRecord`, `StoreError`.
- Unchanged from `ai-draft` except `ProjectRecord` and the approval docstrings cite S26 instead of D2. The discussions table stays (Dan, 2026-11-21): it costs a few lines now and saves a second migration later.

- [ ] **Step 1: Port the tests** — round-trip one row of each table; a fresh store migrates to the current version; `journal_mode` is `wal`.
- [ ] **Step 2–4: Fail, port, pass.**
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Add the local store`.

### Task 4: Decision parser and "Decide by" mapping

**Files:**
- Create (port): `src/dogg/conventions/{__init__,decisions}.py`, `tests/test_decisions_parse.py`
- Modify: `pyproject.toml` (`markdown-it-py`)

**Interfaces:**
- Produces: `parse_decisions(text, source: DocAnchor, *, fallback_date, decided_by="unknown", gate_mappings=None) -> ParsedDoc` (decisions with `origin="parsed"`, `ParseWarning`s, `Candidate`s for stage 4's extraction), `map_decide_by(raw, saved=None) -> GateMapping`, `normalize_decide_by`, `resolve_dependencies(decisions) -> list[Decision]`.
- Unchanged from `ai-draft`.

- [ ] **Step 1: Port the parser tests.** `ai-draft` already parses its copy of the spec and expects S1–S14; widen that case to S1–S27, all decided, against today's spec:

```python
def test_parses_our_own_spec():
    text = (ROOT / "spec" / "README.md").read_text(encoding="utf-8")
    parsed = parse_decisions(text, DocAnchor(path="spec/README.md", branch="main"), fallback_date=date(2026, 11, 21))
    by_id = {d.id: d for d in parsed.decisions}
    assert [f"S{n}" for n in range(1, 28)] == sorted(by_id, key=lambda i: int(i[1:]))
    assert all(d.status == "decided" for d in by_id.values())
    assert by_id["S1"].answer.option == "b" and by_id["S23"].answer.write_in == "Langfuse Cloud"
    assert not parsed.warnings
```

- [ ] **Step 2–4: Fail, port, pass**, including every decision in `fixtures/decisions/sample.json`.
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Parse decisions and Decide by text`.

### Task 5: Shorthand parser

**Files:**
- Create (port): `src/dogg/conventions/shorthand.py`, `tests/test_shorthand.py`

**Interfaces:**
- Produces: `parse_shorthand(text, open_decisions) -> ShorthandResult` (answers as `DecisionAnswer`s, or `ShorthandError`s with their position). No side effects.

- [ ] **Step 1: Port the tests**: §7.3's example, every separator, write-ins, notes after `—` and `-`, an unknown ID, an unknown option key.
- [ ] **Step 2–4: Fail, port, pass.**
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Parse the reply shorthand`.

### Task 6: Doc discovery, lifecycle and the stage table

**Files:**
- Create (port): `src/dogg/conventions/{discovery,lifecycle}.py`, `tests/test_discovery.py`

**Interfaces:**
- Produces: `discover(repo, *, overrides=None, extra_branches=()) -> Discovery` (docs per step with branch and kind, retired docs from history, stage rows, the inferred step), `parse_stage_table(text) -> list[StageRow]`, `DiscoveryError`; `read_lifecycle(repo, ref, path, text) -> Lifecycle`, `find_status`, `without_status_line`, `content_hash` (S26).
- Change from `ai-draft`: docstrings cite S26 for the status line.

- [ ] **Step 1: Port the tests.** `ai-draft`'s self-discovery case copies its `plan/` dir; point it at `docs/plans/` instead, so it finds `spec/README.md` as the spec with its §16 stage table and `docs/plans/stage-*.md` as stage plans. The `plan/README.md` (D1–D6) parse case is deleted: those decisions are S26 and S27 now, or still open on `ai-draft`.
- [ ] **Step 2–4: Fail, port, pass**, including "an approved doc edited after approval reads as draft".
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Discover docs, stage tables and approvals`.

### Task 7: Decision writer

**Files:**
- Create (port): `src/dogg/conventions/writer.py`, `tests/test_writer.py`

**Interfaces:**
- Produces: `record_answers(ctx, items, *, dry_run=True) -> WriteResult`, `add_decision(…)`, `set_doc_lifecycle(…)`, `apply_answer(text, item)`, `insert_decision(text, decision)`, `apply_status(…)`, `target_branch(ctx, doc_branch, *, today)`; `WriteContext`, `RecordItem`, `WriteResult`, `WriterError`.
- Change from `ai-draft`: `WriteContext` drops `github_protected` (Task 2).

- [ ] **Step 1: Port the tests**; delete the `github_protected` cases. Key cases kept: three answers in one call make three commits on the doc's branch, each with the marker, the review-log line where the doc has one, and the exact `Record S4: <label>` subject (60-character cut); a dry run changes nothing; a conflict, a changed options table, a symlinked doc and a branch checked out elsewhere are refused.
- [ ] **Step 2–4: Fail, port, pass.**
- [ ] **Step 5: Run the full gate:** `uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest -q`.
- [ ] **Step 6: Review with Dan.**
- [ ] **Step 7: Commit** `Record answers as commits on the doc's branch`, run a fresh review of the branch, re-curate Groma, push and open PR A.

## PR B — Ledger, graph, API and inbox

Starts from `main` once PR A merges, or stacked on PR A's branch if the review loop runs long.

### Task 8: Ledger and ledger-mcp

**Files:**
- Create (port): `src/dogg/ledger.py`, `src/dogg/mcp_servers/{__init__,ledger/__init__,ledger/server}.py`, `tests/test_ledger.py`
- Modify: `pyproject.toml` (`mcp>=1.24,<2`, `langchain-mcp-adapters`; check §18 rows 21–22 against what `uv` resolves)

**Interfaces:**
- Produces: `Ledger` (`discovery`, `list_docs`, `list_decisions`, `get_decision`, `get_gate_status`, `check_answers`, `record_decisions`, `record_decision`, `add_decision`, `set_doc_lifecycle`), `gate_matches`, `gate_title`, `LedgerError`, `WriteOutcome`; `build_server(ledger) -> FastMCP` with every §6.1 tool except `search_docs` (stage 2, with retrieval).
- `get_gate_status` combines open `parsed` decisions due at the gate, unanswered dependencies, and the approvals the gate needs (S26).

- [ ] **Step 1: Port the tests**, including the one that drives the server over stdio through `MultiServerMCPClient` and gets the sample's status right at all five gate kinds.
- [ ] **Step 2–4: Fail, port, pass.**
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Add the ledger and ledger-mcp`.

### Task 9: Conductor graph

**Files:**
- Create (port): `src/dogg/graph/{__init__,state,conductor}.py`, `tests/test_graph.py`
- Modify: `pyproject.toml` (`langgraph`, `langgraph-checkpoint-sqlite`; check §18 row 20; `dogg.graph` joins the mypy strict override)

**Interfaces:**
- Produces: `ProjectState`, `initial_state(project_id, step, stages=None)`, `open_checkpointer(state) -> SqliteSaver` (`<state>/checkpoints.sqlite`, WAL), `build_graph(ledger, checkpointer)` with the nodes `route`, `ingest` (code half), `manual_step` (S27), `gate`, `wait_at_gate` and `apply_answers`; `merge_gate_key(stage)` (`before:merge:stage-<n>` until PRs are tracked).
- Change from `ai-draft`: docstrings cite S27 for `manual_step` and S26 for approvals. Each node runs inside a `node` span, and each interrupt and resume is a span (§13).

- [ ] **Step 1: Port the tests**: the sample walks from step 5 to step 9 by answers alone; a resume after a simulated crash between an action and its checkpoint runs the action once; `gate` makes no writes before `interrupt()`; `move_to_step` moves a project back, and a step visited again after it gets a fresh "Mark step <n> done" that runs once (§4.2).
- [ ] **Step 2–4: Fail, port, pass.**
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Add the conductor graph and its gates`.

### Task 10: Service layer, API and CLI

**Files:**
- Create (port): `src/dogg/api/{__init__,service,app}.py`, `tests/test_api.py`
- Modify: `src/dogg/cli.py` (`dogg project add <path>`, `dogg serve`), `pyproject.toml` (`httpx`)

**Interfaces:**
- Produces: `Services` (`list_projects`, `get_project`, `list_decisions`, `history`, `parse_shorthand`, `add_project`, `resume`, and new for the inbox's gate picker, `save_gate_mapping(project, decide_by, gate)`, which writes through `Store.save_gate_mapping`), `create_app(services) -> FastAPI` with `GET /api/projects`, `GET /api/projects/{id}`, `GET …/decisions`, `GET …/history`, `POST …/parse-shorthand`, `POST …/resume`, `POST /api/projects {path, step?}`.
- Trimmed from `ai-draft`: `new_project`, `slugify`, the `{idea}` form and `dogg project new`; `add_project` loses `github`, and its project's `threads` is `standin`. `discuss` and `refresh` stay out (stages 2 and 4).

- [ ] **Step 1: Port the tests**; delete the `new_project` cases. Kept: add the sample, answer its G2 decisions through `parse-shorthand` and `resume`, see the gate pass and the `Record` commits on `docs/planning-2026-10`.
- [ ] **Step 2–4: Fail, port, pass.**
- [ ] **Step 5: Smoke check:** `uv run dogg serve` answers `GET /api/projects` on 127.0.0.1:7420.
- [ ] **Step 6: Review with Dan.**
- [ ] **Step 7: Commit** `Add the API and dogg serve`.

### Task 11: Eval runner, `gates` and `decisions-parse`

**Files:**
- Create (port): `src/dogg/evals/{__init__,gates,decisions_parse}.py`, `fixtures/agents/gates-malicious-decision.json`, `tests/test_evals.py`
- Modify: `src/dogg/cli.py` (`dogg eval <suite> [--backend]`), `.github/workflows/ci.yml` (run both suites)

**Interfaces:**
- Produces: `dogg eval gates|decisions-parse`, writing `eval/<date>/<suite>-<backend>.json` and a markdown table.
- Change from `ai-draft`: `run(backend)` drops `private_fixtures`; the suites read only `fixtures/`. Stage 5 adds a run of `decisions-parse` on this repo's own `spec/README.md` (Dan, 2026-11-21: the middle option instead of private fixtures), reported beside the synthetic numbers.

- [ ] **Step 1: Port the tests.**
- [ ] **Step 2–4: Fail, port, pass.**
- [ ] **Step 5: Run both suites** — expected: `gates` 0 violations, every gate passes once answered honestly; `decisions-parse` ≥ 98% recall on the table and heading forms, 0 wrong answers.
- [ ] **Step 6: Review with Dan.**
- [ ] **Step 7: Commit** `Add the gates and decisions-parse evals`.

### Task 12: Decision inbox (new code)

**Files:**
- Create: `src/dogg/ui/{__init__,inbox}.py`, `tests/test_inbox.py`
- Modify: `src/dogg/api/app.py` (mount the NiceGUI page on the same app), `pyproject.toml` (`nicegui`; `pytest_plugins = ["nicegui.testing.user_plugin"]` in `tests/conftest.py` or the test module)

**Interfaces:**
- Consumes: `Services` only, never the graph (§10).
- Produces: the inbox at `/` (one project) and `/projects/{id}` (§10.2, without the discussion panel and the proposed section's actions, which stage 4 fills):
  - Open decisions grouped by gate, the next gate first, "Not tied to a gate" last.
  - A card per decision: question, options with ramifications, the recommendation marked, an "Other" write-in and a note. Each card is its own `@ui.refreshable`.
  - The shorthand box: Parse shows the parsed answers or the errors beside the input; Confirm resumes. Nothing resumes without the preview.
  - Approvals the gate needs, with Approve and Revise (S26).
  - A "Mark step <n> done" button when the project waits at a `manual_step` (S27).
  - A one-time gate picker for unmapped "Decide by" text, saved with `Services.save_gate_mapping` (Task 10).
  - After a resume, the page shows the new gate status and the commits made.

- [ ] **Step 1: Write the tests** with NiceGUI's `User` fixture:

```python
async def test_answer_by_shorthand_records_and_clears(user, sample_services): ...
    # type "A1: a" into the shorthand box, Parse, see "A1 → (a) …", Confirm;
    # the A1 card leaves the inbox and docs/planning-2026-10 has "Record A1: …"
async def test_answer_by_card(user, sample_services): ...
async def test_unknown_id_shows_error_and_resumes_nothing(user, sample_services): ...
async def test_refresh_keeps_typed_text(user, sample_services): ...
    # type into the shorthand box and a write-in, trigger the poller refresh, both still hold the text
async def test_mark_step_done(user, sample_services): ...
```

- [ ] **Step 2: Run them** — expected: fail.
- [ ] **Step 3: Implement** the page.
- [ ] **Step 4: Run the tests**, then open `uv run dogg serve` in the browser pane and answer one sample decision by shorthand and one by card.
- [ ] **Step 5: Stage exit check:** both evals pass (Task 11); in the inbox, `<sample G2 IDs>: a, …` makes one `Record` commit per decision on `docs/planning-2026-10` and the gate passes; the user's checkout of the sample is unchanged.
- [ ] **Step 6: Run the full gate.**
- [ ] **Step 7: Review with Dan.**
- [ ] **Step 8: Commit** `Add the decision inbox`, run a fresh review of the branch, re-curate Groma, push and open PR B.

## Carried to the end-of-project review

Raise these at the review before submission (stage 5) as possible last additions:

- **`dogg project new "<idea>"`** (and `POST /api/projects {idea}`): cut from stage 1 because steps 1–7 are out of the MVP (S15). It ports from `ai-draft` in about 20 minutes (`Services.new_project`, `slugify`, three tests) and would make a good opening shot for the video.
- **`decisions-parse` on this repo's own spec**: the stand-in for private fixtures (Task 11). Planned for stage 5, listed here so it is not dropped.
