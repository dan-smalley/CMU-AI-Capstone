# Stage 3: Build and the review loop — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A sample-project stage is built by the `claude` executor in a sandbox and checked at its boundary. The Codex reviewer stand-in reviews the diff, and triage handles its threads. Approved fixes go to one fix run whose trailers address their threads. The stand-in re-reviews each fix run, up to `max_rounds`, and the user's own merge of the stage branch is recorded.

**Architecture:** `ai-draft` has nothing for this stage, so every task is new code, and each still stops for Dan's review before its commit. The stage ships as two PRs:
- **PR A (Tasks 0–5)** builds the build side: stage plans read into waves, boundary checks, the replay and `claude` executors, executor-mcp and the `build` node.
- **PR B (Tasks 6–9)** builds the review loop: the reviewer stand-in, the fix run with re-review, the merge, and the stage exit.

The graph calls executor functions in process, as it does the ledger's and github-mcp's (§4.1). executor-mcp exposes the read tools to the reviewer and the permission-prompt tool to the `claude` executor.

**Tech Stack:** stage 2's. Nothing new to install. `gitleaks` is used if it is on `PATH`, else the built-in rules.

**Spec:** `spec/README.md`:
- §3.6 executor runs.
- §4.2 nodes `build`, `self_review`, `fix_run`, `await_merge`; §4.5 fan-out; §4.7 the review loop.
- §5.2 the reviewer stand-in.
- §6.3 executor-mcp and §6.5 tiers.
- §7.8 linking fixes to threads.
- §8.1–8.3 executors, sandbox, boundary checks.
- §10.2 boundary findings above the threads.
- §12 `runs/<run_id>/`, `worktrees/<project>/`.
- §14.1 `fixtures/runs/`, `fixtures/boundary/`; §14.2 the `boundary` suite.
- §16 stage 3.
- Decisions S8, S14, S21, S22, S25, and the new S30–S32 below.

**Exit (§16):**
- A `claude` build of a sample-project stage reaches the review gate.
- The stand-in's threads are triaged.
- A fix run's trailers address its threads.
- Re-review stops after `max_rounds`.
- The merge is recorded.

**Target:** Sun 11-22 evening (§16); it is already late. If time runs short, §16's cut item 2 applies: re-review of fix runs (S21) is dropped, S21 reopens in §17, and the exit loses "re-review stops after `max_rounds`". In this plan that removes Task 7's re-review bullet and `test_rereview_runs_until_max_rounds`, and the "re-review stops at `max_rounds`" leg of Task 9's exit test; Task 7's other steps, its review and its commit stay.

**Out of scope here:** doc runs (S14, `draft_doc`) wait for the new-user walkthrough (Future); `build_mode = "stage"` gets its `TaskSpec` shape and a test but is not run live; the `reviewer` suite is stage 5's; `dogg demo` is stage 5's.

## Global Constraints

- Stage 2's constraints still hold:
  - Ruff line length 100; `mypy --strict` on `dogg.models` and `dogg.graph`.
  - Secrets never reach traces.
  - The user's checkout is never written to.
  - Every module stops for Dan's review before its commit.
  - Commits use `--author="Claude <noreply@anthropic.com>"`, with no attribution trailer.
  - No live GitHub (S15). The stand-in's threads go to `<state>/runs/<project>/github/threads/`.
- **Claude builds, Codex reviews** (S25). The executor is `claude` or `replay`. The reviewer's first backend must differ in family from the executor (§9.4); config already enforces this.
- **Starting a run is an outward action** (§6.5). It is shown with its dry-run preview (the command line and the generated settings) and runs only on an approving `ActionAnswer`. So is publishing a run's branch, which happens only after the user has seen its boundary findings (§8.1).
- **`block` findings are acknowledged one by one; `warn` findings together** (§8.3). Publishing waits for every acknowledgement.
- **The run's environment is an allowlist** (§8.2): `PATH`, `HOME`, `LANG`, `TERM`, plus what the CLI needs to find its login. Never `--bare`. dogg.foo never reads `~/.claude` or `~/.codex`.
- **The diff is untrusted text** (S17). The reviewer gets it inside `<untrusted source="run:<id>">`, and it is scanned for injection like any thread.
- **Idempotency** (§4.4): `start_task:<task ref>:<hash of the TaskSpec>` and `push:stage-<n>:<build tip sha>` go into `done_actions` in the same checkpoint as their effect. A resume after a crash never starts or publishes a run twice. A run found `running` with no live process on resume is marked `failed` with "interrupted".
- After each PR:
  - Re-curate Groma (new entry point `dogg mcp executor`, new `dogg eval boundary`) and commit `.groma/` with the PR.
  - Update the progress dashboard at each task's start, review and finish.
  - Append the build-log section.

## Decisions to record before Task 1

Three choices the spec leaves open. They are S30–S32 in §17, all answered (a) on 2026-11-22 (Task 0).

**S30: How runs in a wave reach the stage branch.** §4.5 fans each wave out with `Send`. With a local source the "PR" is the branch `stage-<n>` (§6.2), so the runs' work must end up there.

| Option | What happens | Cost |
|---|---|---|
| (a) Parallel in a wave, merged at the join | Each run in a wave branches from the stage's build tip as the wave starts. The join merges them onto the build tip in task order, on a detached worktree, and the next wave starts from that tip; the stage branch moves only at the approved publish; a merge conflict fails the later run, which stops the stage (§4.5) | A merge step and its conflict path to build and test |
| (b) One run at a time, each from the last one's tip | `Send` still carries each `TaskSpec`, but waves run one task at a time, whatever the plan's dependencies say. No merges | No parallel build to show; slower on a plan with independent tasks |

**Recommended: (a).** The fan-out is what §4.5 describes, and the sample plan has two independent tasks to show it.

**S31: Who commits in an executor run.** Claude's sandbox lets it write only the worktree. A worktree's git metadata lives in the main repo's `.git/`, so `git commit` from inside the sandbox fails.

| Option | What happens | Cost |
|---|---|---|
| (a) Code commits after the run | Claude edits files only. When it exits, code commits the worktree as one commit per run: `<task ref>: <task title>` for a build, `Fix review threads` for a fix run. A fix run ends with a structured report (`--json-schema`) listing the threads it fixed, and code writes one `Addresses-Review: <thread url>` trailer per listed thread (§7.8) | One commit per run; the trailers rest on Claude's report, so a thread it claims but did not touch is caught only by re-review |
| (b) Claude commits | Add the repo's `.git/` to `allowWrite` so Claude can commit and write trailers itself | The sandbox then allows rewriting any branch and any hook in the user's repo |

**Recommended: (a).**

**S32: Which sample stage the exit builds.** The sample project has stage plans for stages 0 and 1 only, one task each, and `stage-1` is already built and reviewed (stage 2's recorded threads).

| Option | What happens | Cost |
|---|---|---|
| (a) Add a stage 2 plan ("Digests") to the sample | Three tasks: two independent (the digest builder, the weekly schedule) and one that depends on both (sending). Shows two waves and a network call for the boundary checks | The sample bundle is rebuilt; discovery counts in existing tests change |
| (b) Build stage 0 ("Skeleton") as it is | No fixture change | One task, so one wave; its CI file is a `block` finding on every run |

**Recommended: (a).**

## Review Focus

1. **The executor reaching outside its worktree.** A write outside the worktree, a network call off the allowlist, `WebFetch`, or a read of `~/.claude`. The sandbox or a permission rule refuses it; anything that reaches `permission_prompt` is denied and logged as a `blocked` event; the run goes on or fails, and never gets the access. Tested in Task 3 (generated settings) and Task 4 (live smoke).
2. **The stage branch moving while a run works.** Dan commits to `stage-2` by hand while the build runs. Publishing uses a compare-and-swap against the tip read when the build started (`gitops.publish`); a moved branch refuses the publish with a message, and nothing is overwritten. Tested in Task 5.
3. **`dogg serve` killed mid-run.** On resume the run is not started again; it reads `failed` ("interrupted"), the stage stops, and the gate shows it with its log. Tested in Task 5.
4. **A fix run's report that doesn't match the prompt.** It names a thread it was not given, a URL that is no thread, or leaves a given thread out. Only threads in the prompt get trailers; a thread with no trailer goes back to triage. Tested in Task 7.
5. **A reviewer finding that doesn't fit the diff.** A path not in the diff is dropped and traced; a line outside every changed hunk keeps the path and loses the line. An injected comment in the diff is flagged on the run's threads. Tested in Task 6.
6. **A review loop that won't end.** Each fix run adds new threads. After `max_rounds` re-reviews the stand-in does not run again, new threads still go to triage, and the gate says the round limit was reached. Tested in Task 7.

---

## PR A — Build

### Task 0: Record S30–S32

Done on this plan's PR (2026-11-22): all three answered (a).

- [x] **Step 1:** Add S30–S32 to §17 with the tables above, and give Dan the shorthand.
- [x] **Step 2:** Record each answer as its own `Record S3x: <label>` commit, then one commit that applies them to §4.5, §7.8, §8.1 and §16.
- [x] **Step 3:** These commits ride on this plan's PR.

### Task 1: Stage plans as waves, and the sample's stage 2

**Files:**
- Create: `src/dogg/conventions/plans.py`, `tests/test_plans.py`.
- Modify: `fixtures/build_sample.py` (a `STAGE_2` plan on the planning branch; with S32 (b), skip this), `fixtures/repos/sample.bundle`, `src/dogg/ledger.py`.

**Interfaces:**
- Produces:
  - `PlanTask` (pydantic): `ref: str` (`"Task 2"`), `title: str`, `depends_on: list[str] | None` (`None` when the task has no `**Depends on:**` line; `[]` for `none`), `body: str` (the task's section, verbatim).
  - `parse_stage_plan(text: str) -> list[PlanTask]`: one task per `### Task <n> — <title>` (also `:` or `-` as the separator).
  - `waves(tasks: list[PlanTask]) -> list[list[PlanTask]]`: §4.5. If no task declares dependencies, one task per wave in order. Otherwise each task goes in the first wave after all its dependencies. An unknown or circular dependency raises `PlanError` naming the task.
  - `Ledger.stage_plan(project: str, stage: str) -> tuple[DocRef, str] | None`: the `stage_plan` doc whose path ends in `stage-<stage>.md`, and its text.

- [ ] **Step 1: Write the tests:**
  - `test_parse_reads_tasks_and_dependencies`: the sample's `STAGE_2` gives three tasks; Task 3 depends on `["Task 1", "Task 2"]`.
  - `test_waves_follow_dependencies`: `[[T1, T2], [T3]]`.
  - `test_waves_without_dependencies_run_in_order`: three tasks with no `Depends on` lines give three one-task waves.
  - `test_circular_dependency_is_an_error`, `test_unknown_dependency_is_an_error`.
  - `test_ledger_finds_the_stage_plan`: on the rebuilt sample, `stage_plan("sample", "2")` reads `docs/superpowers/plans/stage-2.md`.
- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Add `STAGE_2`** to the planning branch's "Add the roadmap and stage plans" commit, rebuild the bundle (`uv run python fixtures/build_sample.py`), and fix the counts in existing tests that the new doc changes. Then implement.
- [ ] **Step 4: Run the full suite.** Expected: pass. The template rig (stage 2.5) rebuilds from the new bundle.
- [ ] **Step 5: Review with Dan**, then commit `Read stage plans as waves`.

### Task 2: Boundary checks and the `boundary` suite

**Files:**
- Create: `src/dogg/executors/__init__.py`, `src/dogg/executors/boundary.py`, `src/dogg/evals/boundary.py`, `fixtures/boundary/*.patch`, `fixtures/boundary/labels.json`, `tests/test_boundary.py`.
- Modify: `src/dogg/cli.py` (`dogg eval boundary`), `src/dogg/secrets.py` (reuse its rules; don't duplicate them).

**Interfaces:**
- Produces: `check_diff(diff: str, *, task: TaskSpec, plan_text: str | None) -> list[BoundaryFinding]`, the six checks in §8.3 with its patterns and severities as written there:
  - `dependency`: warn on any manifest or lockfile change; block when an added package name does not appear in `plan_text`.
  - `ci_file`, `secret`, `obfuscation`: block. `secret` runs `gitleaks` on the diff when it is on `PATH`, else `dogg.secrets`' rules.
  - `network_call`, `shell_call`: warn, on added lines only.
  - For `task.kind == "doc"`: any path other than `task.doc_path` or a `*.mmd` beside it is a block (§8.4), so doc runs (Future) need nothing new later.
  - Every finding has the added line's number in the new file, so the gate can show the excerpt.

- [ ] **Step 1: Write the labelled diffs**, one per case: each check's positive, a dependency named in the plan (warn only), a `requests.` in a removed line (no finding), a 201-character base64 literal and a 199-character one, a fake AWS key, a clean diff. `labels.json` maps each patch to its expected `{check, severity}` list.
- [ ] **Step 2: Write the tests:** `test_labelled_diffs` (parametrized over `labels.json`, exact match), `test_doc_run_may_touch_only_its_doc`, `test_gitleaks_used_when_present` (a stub `gitleaks` on `PATH`).
- [ ] **Step 3: Run them.** Expected: fail.
- [ ] **Step 4: Implement**, then `dogg eval boundary`, which runs the labelled diffs and writes `eval/<date>/boundary-code.json` with missed `block` cases (target 0) and the per-check confusion counts.
- [ ] **Step 5: Run them.** Expected: pass; `uv run dogg eval boundary` reports 0 missed blocks.
- [ ] **Step 6: Review with Dan**, then commit `Add boundary checks and the boundary suite`.

### Task 3: The replay and `claude` executors

**Files:**
- Create: `src/dogg/executors/base.py`, `src/dogg/executors/replay.py`, `src/dogg/executors/claude.py`, `src/dogg/executors/sandbox.py`, `src/dogg/executors/prompts/task.md`, `src/dogg/executors/prompts/fix.md`, `tests/test_executors.py`, `fixtures/runs/sample-stage-2-task-{1,2,3}/` (hand-written for now; replaced by the live recording in Task 9).
- Modify: `src/dogg/models/runs.py` (`ExecutorRun.error: str | None`, `ExecutorRun.summary: str | None`), `src/dogg/config.py` (`[executors.claude] binary`).

**Interfaces:**
- Consumes: `gitops.detached_worktree`, `gitops.commit_all`, `boundary.check_diff` (Task 2).
- Produces:
  - `RunStore(state: Path)`: `<state>/runs/<run_id>/` with `run.json` (the `ExecutorRun`), `events.jsonl`, `diff.patch`, `boundary.json`, and the generated configs. `save(run)`, `load(run_id) -> ExecutorRun`, `append_event(run_id, kind, data)`.
  - `Executor` protocol: `preview(task) -> str` (the command line and the generated settings, for the action's dry run) and `run(task, run_id, worktree) -> RunResult`, where `RunResult = {status: "succeeded" | "failed", summary: str, report: dict | None, error: str | None}`.
  - `start_run(task: TaskSpec, executor: ExecutorName, ctx: ExecContext) -> ExecutorRun`, synchronous: makes the worktree at `<state>/worktrees/<project>/<run_id>` from `task.base` (for a build run, the stage's build tip, a commit sha; see Task 5), runs the executor, then (S31 (a)) commits what changed onto the run's branch `dogg/run/<run_id>`, writes `diff.patch` against `task.base`, runs the boundary checks and saves the run. A build run that changed nothing is `failed` ("no changes"). A fix run that changed nothing is `succeeded` with no commit and its report as given (possibly empty); Task 7 handles it.
  - `generate_settings(worktree: Path, allowlist: list[str]) -> dict`: `sandbox.enabled = true`, `sandbox.failIfUnavailable = true`, `sandbox.filesystem.allowWrite = [<worktree>]`, `sandbox.network.allowedDomains = <allowlist>`; `permissions.allow` for `Read`, `Edit` and `Write` under the worktree and for `Bash` (sandboxed); `permissions.deny` for `WebFetch`, `WebSearch`, and `Read`/`Edit`/`Write` of `~/.claude/**`, `~/.codex/**` and `~/.ssh/**`.
  - `fix_trailers(report: dict, given: dict[str, str]) -> list[str]`: `Addresses-Review: <url>` for each thread ID in `report["fixed"]` that is a key of `given` (thread ID → URL); unknown IDs are dropped and returned for tracing.
- `claude.py` launches §8.2's command line with `--mcp-config` naming only `dogg mcp executor` and `--permission-prompt-tool mcp__executor__permission_prompt`, the prompt on stdin, `cwd` = the worktree, the allowlisted environment, and `--json-schema` for a fix run's report `{fixed: list[str], notes: str}`. Stream-json events are normalized into `events.jsonl` (§8.1) by reusing `dogg.backends.events`.
- `replay.py` reads `fixtures/runs/<name>/{task.json, events.jsonl, diff.patch}`, picked by `task.task_ref` and stage, applies `diff.patch` with `git apply` and copies the events. A missing fixture is a `failed` run that names the path to record.
- Prompts: `task.md` gets the task's section, the stage plan, and "edit files only; do not commit; run the project's tests". `fix.md` lists each thread as ID, path, line and finding (labelled untrusted), and asks for the `fixed` report.

- [ ] **Step 1: Write the tests:**
  - `test_replay_run_commits_the_recorded_diff`: the run's branch has one commit, `diff.patch` matches, the status is `succeeded`.
  - `test_build_run_with_no_changes_fails`; `test_fix_run_with_no_changes_succeeds_without_a_commit`.
  - `test_boundary_findings_saved_with_the_run`: a replay fixture adding `.github/workflows/x.yml` gives one `block` finding in `boundary.json`.
  - `test_generated_settings`: exact keys and values above; `allowWrite` is only the worktree.
  - `test_environment_is_an_allowlist`: with `GITHUB_TOKEN` and `ANTHROPIC_API_KEY` set, the child environment has neither.
  - `test_claude_command_line`: never `--bare`; has `--strict-mcp-config` and the permission-prompt tool.
  - `test_fix_trailers_keep_only_given_threads` (Review Focus 4).
  - `test_claude_run_with_a_stub_binary`: a stub `claude` on `PATH` that writes a file and prints stream-json; events are normalized and the run succeeds.
- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: pass.
- [ ] **Step 5: Review with Dan**, prompts first, then commit `Add the replay and claude executors`.

### Task 4: executor-mcp and a live sandbox check

**Files:**
- Create: `src/dogg/mcp_servers/executor/__init__.py`, `src/dogg/mcp_servers/executor/server.py`, `tests/test_executor_mcp.py`.
- Modify: `src/dogg/cli.py` (`dogg mcp executor --tools … --state …`), `spec/README.md` §18 (re-check rows 1–8 for the executor and add what the smoke run found).

**Interfaces:**
- Consumes: `RunStore` (Task 3).
- Produces: tools `get_status(run_id)`, `get_result(run_id)`, `get_diff(run_id, against="base")` (diff text inside an untrusted label), `cancel(run_id)` (local write; kills the process group, status `cancelled`), and `permission_prompt` (Claude Code's contract: always deny, append a `blocked` event with the tool and input to the run named in `DOGG_RUN_ID`). `start_task` is not a stdio tool: the graph calls `start_run` itself after approval (§6.5), so no agent can start a run. `--tools` registers only the listed ones, as in stage 2.

- [ ] **Step 1: Write the tests:** each read tool on a replay run; `--tools get_diff` registers only `get_diff`; `permission_prompt` denies and logs a `blocked` event.
- [ ] **Step 2: Run them.** Expected: fail. Then implement. Then pass.
- [ ] **Step 3: Live smoke (marked `live`, not in CI):** a one-line task on a scratch clone of the sample asks Claude to (1) add a file, (2) write to `/tmp`, (3) `curl example.com`, (4) read `~/.claude/settings.json`. Expected: the file is added, the other three are refused, and the refusals show as `blocked` events or tool errors. Record the CLI version and what was seen in §18.
- [ ] **Step 4: Review with Dan**, then commit `Add executor-mcp`.

### Task 5: The `build` node

**Files:**
- Modify: `src/dogg/graph/conductor.py`, `src/dogg/graph/state.py`, `src/dogg/models/gates.py` (`failed_run` in `BlockerKind`; `GatePayload.notes: list[str]` for lines that inform and never block), `src/dogg/api/service.py` (pass the executor context), `src/dogg/ui/inbox.py` (show run status and findings for an action with `kind` `start_task`, `ack_boundary` or `push`).
- Create: `src/dogg/graph/build.py`, `tests/test_build_node.py`.

**Interfaces:**
- Consumes: `Ledger.stage_plan`, `waves` (Task 1), `start_run` (Task 3), `gitops.publish`.
- Produces (state): `runs: dict[str, ExecutorRun]` (already in `ProjectState`), `wave: int`, `build_failed: str | None`, `stage_start: str | None` and `build_tip: str | None` (commit shas).
- Step 9 works like this:
  1. **`build`** reads the stage plan. With none, it falls back to `manual_step` (S27). Otherwise it offers one `start_task` action for the stage, whose preview lists the waves, each task's command line and the generated settings. In `stage` build mode (S8) the stage is one `TaskSpec` with `task_ref = "stage"`.
  2. **On approval**, `apply_answers` records the key and routes to `run_wave`. `stage-<n>` is created from the default branch (the PR's base) if it does not exist, and its tip is saved as `stage_start` and as the first `build_tip` (state). `run_wave` sends `Send("run_task", spec)` per task in the current wave, each with `base = build_tip`. `run_task` calls `start_run`, and the join merges the wave's run branches onto `build_tip` (S30 (a)) on a detached worktree, in task order, and saves the result as the new `build_tip`, so the next wave builds on the earlier waves' work. `stage-<n>` itself does not move.
  3. **A failed run or a merge conflict** stops the stage: no later wave runs, and the stage gate shows a `failed_run` blocker with the run's last error and its `events.jsonl` path.
  4. **When the last wave is joined**, the gate offers one `ack_boundary` action per `block` finding, one for all `warn` findings, and a `push` action that publishes `build_tip` to `stage-<n>` with `gitops.publish`, expecting `stage_start` (compare-and-swap; Review Focus 2). `push` is refused while any acknowledgement is missing. Approving `push` ends step 9.
  5. **On resume**, a run saved as `running` with no live process is marked `failed` ("interrupted"), never started again (Review Focus 3).

- [ ] **Step 1: Write the tests** on the replay executor and the rebuilt sample:
  - `test_build_offers_one_start_action_with_a_preview`.
  - `test_two_waves_run_and_merge`: Tasks 1 and 2 in wave 1, Task 3 in wave 2; `stage-2` does not move before `push` and holds all three commits after it.
  - `test_later_wave_builds_on_earlier_waves`: Task 3's run starts from the merge of Tasks 1 and 2 (its worktree has both tasks' files, and its replay diff, which edits a file Task 1 added, applies).
  - `test_failed_run_stops_the_stage`: a missing replay fixture for Task 2 gives a `failed_run` blocker; Task 3 never runs.
  - `test_block_findings_need_one_ack_each`: `push` is refused while a `block` finding is unacknowledged.
  - `test_moved_stage_branch_refuses_push`: a commit added to `stage-2` by hand after the join makes `push` fail with a message; the branch is unchanged.
  - `test_resume_marks_an_orphaned_run_failed`.
  - `test_start_and_push_run_once`: approving twice, or resuming after a crash between effect and checkpoint, starts and publishes once.
- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: pass. Then run the full suite once.
- [ ] **Step 5: Review with Dan**, then commit `Add the build node`.
- [ ] **Step 6: PR A.** Re-curate Groma, write the build-log section, open the PR, and run the review loop.

## PR B — The review loop

### Task 6: The reviewer stand-in and `self_review`

**Files:**
- Create: `src/dogg/agents/reviewer.py`, `src/dogg/agents/prompts/reviewer.md`, `tests/test_reviewer_agent.py`, `fixtures/replay/reviewer/*.json` (recorded in Task 9).
- Modify: `src/dogg/graph/conductor.py` (the `self_review` node at step 10), `src/dogg/graph/state.py` (`review_rounds: int`), `src/dogg/config.py` (`[review] standin_login`, default `"dogg-reviewer"`).

**Interfaces:**
- Consumes: executor-mcp `get_diff`, ledger-mcp `search_docs` (read tools only, §5.2); `untrusted.label` and `flag_inputs` (stage 2).
- Produces:
  - `ReviewerInput`: the run's diff (labelled), the stage plan, up to 8 spec hits, `prompt_version`.
  - `ReviewerFinding` (the agent's output): `path: str`, `line: int | None`, `severity: Literal["critical", "major", "minor", "nit"]`, `body: str`. The agent returns `list[ReviewerFinding]`; code builds each `ReviewThread`. The agent never invents IDs, URLs or dates.
  - `review_run(ctx, runs: list[ExecutorRun], round: int) -> list[ReviewThread]`: `source="standin"`, `reviewer` = `[review] standin_login` (default `"dogg-reviewer"`, configured as the reviewer for the stage branch's base), the first comment `**<severity>** <body>`, `id` and `url` derived from the run ID and the finding's index, `diff_hunk` cut from the diff. A path not in the diff is dropped and traced; a line outside every changed hunk becomes `None` (Review Focus 5). Input flags from the diff go on every thread of that round.
  - Threads are written to `<state>/runs/<project>/github/threads/stage-<n>-round-<k>.json`, directly under `threads/` so `LocalSource`'s existing `glob("*.json")` still reads them. The stage in the name keeps a later stage's round 0 from overwriting an earlier stage's threads, which `LocalSource` uses as the thread and PR history. Before the thread file, a sidecar `stage-<n>-round-<k>.runs` (not `.json`, so the reader skips it) records the round's sorted run IDs; it is written even when the round finds nothing. Both files are created exclusively and never overwritten. On a resume after a crash, an existing round whose sidecar lists the same run IDs is reused without calling the reviewer again; a sidecar with other run IDs, or a thread file with no sidecar, is an error.
- `self_review` runs when `threads = "standin"`: at step 10 on the stage's runs (round 0), and on each fix run (Task 7). Then it moves to step 11, where `await_pr` finds `stage-<n>` as the PR.

- [ ] **Step 1: Write the tests** on the replay backend: findings become threads with the severity prefix; a path outside the diff is dropped; an off-hunk line becomes `None`; an injected comment in the diff flags the round's threads; a second stage's round 0 writes `stage-3-round-0.json` and leaves `stage-2-round-0.json` and its threads readable; rerunning `self_review` after its file was written reuses the file and makes no reviewer call; a round for the same name from different runs is an error, also when its thread file is empty; a project with `threads = "recorded"` skips `self_review`; step 10 → 11 → 12 triages the stand-in's threads.
- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Write the prompt** (untrusted blocks are data; one finding per problem; severity first; no style-only nits on generated code unless they break the plan), then implement.
- [ ] **Step 4: Run them.** Expected: pass.
- [ ] **Step 5: Review with Dan**, prompt first, then commit `Add the reviewer stand-in`.

### Task 7: The fix run and re-review (S21, S22)

**Files:**
- Modify: `src/dogg/graph/conductor.py` (the `fix_run` node), `src/dogg/graph/review.py` (link trailers), `src/dogg/models/review.py` if a field is needed.
- Create: `tests/test_fix_run.py`.

**Interfaces:**
- Consumes: `start_run`, `fix_trailers` (Task 3), `review_run` (Task 6), `Review` (stage 2).
- Produces:
  - After an answer at the merge gate leaves approved fixes with no confirmed commit (`state["approved"]`), the gate offers one `start_task` action, "Fix run for N threads", whose preview lists the threads and the command line. Its key covers the sorted thread IDs and `fix_attempt` (state, starts at 0, incremented when a fix run ends: pushed, failed, or with no changes), so a duplicate answer or a resume after a crash offers and runs it once, while threads that return to triage and are approved again get a new fix run.
  - On approval `fix_run` runs a `TaskSpec` with `task_ref = "fix"` on the PR's branch, with the commit trailers from S31 (a). Its boundary findings and `push` go through the same actions as a build (Task 5).
  - A fix run that fails, or succeeds with no changes, has nothing to push: every approved thread it was given leaves `approved` and goes back to triage, and the gate shows the run's error or report.
  - Once pushed, `Review.link_trailers(pr)` reads `Addresses-Review:` trailers on the PR's commits and records `Addressing(how="fix_commit", ref=<sha>)` for each named thread, which then gets its `Fixed in <sha>.` reply (§7.6). An approved thread no trailer names leaves `approved` and goes back to triage (§7.8).
  - Re-review: if `review_rounds < [review] max_rounds`, `self_review` runs on the fix run's diff, increments `review_rounds`, and its threads go to triage. Otherwise it is skipped, and the gate shows "Review round limit reached (2)" in `GatePayload.notes` (Task 5), which never blocks.

- [ ] **Step 1: Write the tests:**
  - `test_fix_run_offered_once_for_approved_fixes`: approving twice, or resuming after a crash, starts one run.
  - `test_failed_or_empty_fix_run_can_be_offered_again`: a fix run that fails, or changes nothing with an empty report, sends its threads back to triage with nothing pushed; approving them again offers a new fix run.
  - `test_unfixed_threads_get_another_fix_run`: a report naming neither of two approved threads sends both back to triage; approving them again offers a second fix run with a new key.
  - `test_trailers_address_named_threads`: two approved threads, the report names one; that one is addressed with a `Fixed in` reply, the other is back in triage.
  - `test_report_naming_an_unknown_thread_adds_no_trailer` (Review Focus 4).
  - `test_rereview_runs_until_max_rounds`: with `max_rounds = 2` and a replay reviewer that always finds one problem, the reviewer runs on fix runs 1 and 2, not 3; the gate shows the limit (Review Focus 6).
  - `test_confirmed_commit_path_still_works`: a stage 2 style approval with `confirmed_commit` is unaffected.
- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: pass.
- [ ] **Step 5: Review with Dan**, then commit `Add the fix run and re-review`.

### Task 8: The merge, and boundary findings in the review view

**Files:**
- Modify: `src/dogg/graph/conductor.py` (`await_merge` at step 13), `src/dogg/graph/state.py` (`merges: dict[str, str]`, stage → merge sha), `src/dogg/ui/triage.py` (findings above the threads), `src/dogg/api/service.py` (runs and findings in the threads payload).
- Create: `tests/test_await_merge.py`; extend `tests/test_triage_view.py`.

**Interfaces:**
- `await_merge` interrupts with a `waiting_external` blocker `merged` ("Merge stage-<n> into <base> with git, then Check again"). On each resume it reads `get_pr_state`. Once `merged`, it records the merge sha in `merges`, traces a `node` span with it, and routes onward with `_after_step` (the next stage's gate, or finished). It replaces `manual_step` at step 13 when triage is configured.
- The review view lists the stage's runs (status, task, head sha, link to `events.jsonl`) and their boundary findings, `block` first, each with its acknowledged state, above the thread rows (§10.2).

- [ ] **Step 1: Write the tests:** an unmerged stage keeps waiting; after `git merge --no-ff stage-2` into `main` and a resume, `merges["2"]` holds the merge sha and the project moves to the next stage's gate; the view shows a run's `block` finding above the threads.
- [ ] **Step 2: Run them.** Expected: fail. Then implement. Then pass.
- [ ] **Step 3: Review with Dan**, then commit `Record the merge and show runs in the review view`.

### Task 9: Live recordings and the stage exit

**Files:**
- Create: `fixtures/runs/sample-stage-2-*` (live), `fixtures/replay/reviewer/*.json` (live), `tests/test_stage3_exit.py` (replay, end to end).

- [ ] **Step 1: Live build.** A scratch `dogg.toml` (`executors.default = "claude"`, `reviewer = ["codex"]`, `threads = "standin"`) and a fresh clone of the sample with `stage-2` not yet created. `dogg project add <clone> --step 8`, approve the stage 2 gate, approve the build in the inbox. Expected: three runs, two waves, the findings shown, `push` lands on `stage-2`, and the project reaches the review gate with the stand-in's threads triaged.
- [ ] **Step 2: Live loop.** Approve one fix and one defer; approve the fix run. Expected: the fix commit carries an `Addresses-Review:` trailer, its thread is addressed with a `Fixed in` reply, and the re-review runs. Merge `stage-2` with git, Check again. Expected: the merge is recorded.
- [ ] **Step 3: Record.** Save the three runs and the fix run as `fixtures/runs/` and the reviewer's outputs with `DOGG_REPLAY_RECORD=1`. Replace Task 3's hand-written run fixtures.
- [ ] **Step 4: Write `test_stage3_exit.py`** on replay only: build → review gate → fix run with trailers → re-review stops at `max_rounds` → merge recorded. Mark it `slow`.
- [ ] **Step 5: Run the full suite** (`uv run pytest -m ""`). Expected: pass.
- [ ] **Step 6: Review with Dan**, then commit `Record the stage 3 runs and add the exit test`.
- [ ] **Step 7: PR B.** Re-curate Groma, write the build-log section, update the stage 3 handoff memory for stage 4, open the PR, and run the review loop.

## Left for later stages

- **Stage 4:** discussions on review rows; decision drafting.
- **Stage 5:** `dogg demo` on the replay executor; the `reviewer` suite's numbers; the architecture diagram updated for S25 and S30–S32.
- **Future:** doc runs (S14, `draft_doc`); the `codex` and `opencode` executors; running the build off the service lock so the UI stays live during a run.
