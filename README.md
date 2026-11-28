# dogg.foo: agentic coding with gate-enforced human oversight

A local conductor for agentic coding that keeps a person in charge of every decision that matters, from a project's planning docs to a merged pull request.

**Demo video:** https://vimeo.com/1250731742

This repository is a snapshot of the development repo, prepared for grading. Tooling that only served development (CI workflows, agent and architecture-map configs, working design notes) was left out; the spec, stage plans, code, tests, fixtures and eval results are complete.

## The problem

Agentic coding tools are fast, but they treat human review as a convention at best and an afterthought at worst. A coding agent can skip a step, invent steps and requirements whole cloth, act on a prompt injected into a review comment, and bury the user in so much output that review wears down into "LGTM". In practice the hard parts of AI-assisted delivery sit around the code, not in it:

- **Decisions get made silently.** An agent picks a database, a gate policy or an API shape because the prompt didn't say, and nobody notices until it's built.
- **Review threads pile up.** Bots like CodeRabbit and Codex leave dozens of findings per PR. Deciding which to fix, defer or dismiss, and replying to each, is tedious and easy to get wrong.
- **Nothing enforces the order of work.** It's easy to start building a stage whose open questions were never answered, or to merge with review findings still unaddressed.

dogg.foo enforces the human review checkpoints in code, and uses several agents and models, sometimes competing, to review agent-made work rigorously so that only meaningful decisions reach the user. Agents draft, propose, build and review; major decisions, outward actions and merging belong to the user, with a record of what was decided kept in the project's own repo.

**Who it's for.** Someone already at home in a git-based workflow who is used to guiding colleagues, reviewing complex PRs and making high-level decisions that shape a project. It targets smaller projects, where a full team would be impractical or too costly and one experienced engineer can scope and guide the work. A good rule: if a project needs more than one person making executive decisions, it's probably out of scope.

**The name.** dogg.foo replicates the author's own design process for coding with agents, in a reproducible form that is sturdier than a prompt or skill, and it was built using its own workflow: eating its own dog food. (The dogg.foo domain was also about $100 cheaper than dog.foo.)

## Goal and scope

The full workflow has 13 steps, from idea through research, design, spec and roadmap to build, review and merge, as a graph with **five gates enforced in code**. The MVP builds steps 8–13 (roadmap → build → review → address findings → merge). Steps 1–7 are designed in the spec, and for the demo their documents were written beforehand with similar model calls, without the full structure.

A run counts as successful when:

- no gate can be passed with work still open, even against scripted bypass attempts;
- the decision parser reads docs with no wrong answers;
- triage agrees with known outcomes on at least 80% of review threads;
- a full build → review → fix → merge loop runs live.

Constraints that kept the scope manageable:

- The Claude Code and Codex CLIs, logged in, instead of bring-your-own API keys.
- Claude as the executor and Codex as the reviewer.
- Local git in place of GitHub, so the demo touches no real repository.
- A local server with no login.
- Steps 1–7 as pre-written docs.

The design is in [`spec/README.md`](spec/README.md). Its §17 holds 42 design decisions (S1–S42), each with options, a recommendation and the answer, recorded as its own commit. Each build stage's plan is in [`docs/plans/`](docs/plans/).

## What it does

- **Decision ledger.** Reads decisions written in planning docs (tables or headings), shows the open ones grouped by the gate they block, and records answers as `Record S4: <label>` commits on the doc's branch. Answer several at once with shorthand: `S4: b, R1: (a) - note`.
- **Gates.** Five gates (`before:design`, `before:spec`, `before:roadmap`, `before:stage:<n>`, `before:merge:<pr>`) stop the workflow until their decisions are answered, their docs approved and their review threads addressed. The graph is a LangGraph state machine with SQLite checkpoints, so a project can wait days at a gate and survive restarts.
- **Decision drafting.** Ask a question with your criteria; the decision agent either asks one clarifying question or returns 2–5 options scored on every criterion, with conflicts against earlier answers and a recommendation. An accepted draft is added to its doc and then blocks its gate like any other decision.
- **Build.** A stage plan's tasks run as parallel waves of Claude executor runs, each in its own git worktree under a generated sandbox. Boundary checks flag CI edits, new dependencies, network calls, secrets and obfuscated code before anything is published.
- **Review loop.** Codex reviews each run's diff (a different model family from the builder), the triage agent proposes fix, defer or dismiss for every thread, and one fix run per PR addresses the approved fixes with `Addresses-Review:` trailers. Codex re-reviews each fix run, up to a set number of rounds.
- **Merge.** The stage branch is merged when the user clicks Merge; code makes the merge, never an agent.

## Architecture

![dogg.foo architecture as built](docs/architecture.png)

- **Conductor (LangGraph, plain code).** Holds each project's place in the 13-step workflow, stops at each of the five gates with `interrupt()`, and makes every write. The supervisor is deterministic code: agents talk only through typed graph state.
- **Three agents, each with read-only tools.**
  - *Triage* (ReAct): one review thread in, one proposal out (fix, defer or dismiss) with a reply draft, the commit that already fixed it, or the open issue it duplicates. When the user defers, it drafts the issue and the reply.
  - *Decision* (one-pass generate-and-score): 2–5 options scored against the user's criteria, conflicts with answered decisions and a recommendation, or one clarifying question if the request is too vague.
  - *Reviewer* (Codex, stand-in): reviews each build run's diff and returns findings that code turns into review threads.
- **Executor (`claude -p`).** The conductor drives a sandboxed worker in its own git worktree: the Claude Code CLI today, with Codex, OpenCode or an API-key backend planned. A replay executor applies recorded actions for tests and the demo.
- **Models per role**, set by the [model benchmark](eval/bench.md): triage on Claude Sonnet 5.5 at low effort, decision drafting on gpt-6.1-terra at medium, the reviewer on gpt-6.1-sol at medium, and the executor on Claude Opus 5.5 at medium. Each role can name a fallback model in config.
- **Three MCP servers (FastMCP).** `ledger-mcp` (decisions, gate status, `search_docs`), `github-mcp` (threads, issues and commit lookup over local files) and `executor-mcp` (diffs and the permission-prompt tool, with deliberately no tool to start a run).
- **Memory.** Short-term: graph state and `ledger.sqlite`. Long-term: the repo itself; each answer is a `Record S4: …` commit and each approval a status line plus an `Approve` commit.
- **Retrieval.** Hybrid BM25 and Chroma over docs and issues, chunked by heading. Decision tables are left out and always read structurally, so a stale embedding never drives a decision.
- **UI.** A NiceGUI stage board, decision inbox and review-triage view over one service layer shared with the HTTP API and the `dogg` CLI. An activity pane at the bottom of every page shows the architecture at work: its **Now** tab lights up the graph, each agent, each MCP server, retrieval and the guardrails as they run; its **Trace** tab shows each trace as a tree with timings, model, tokens and a link into Langfuse.
- **Tracing.** Every node, pause, resume, tool call and guardrail result is a span, sent to Langfuse Cloud and to JSONL with secrets redacted. Each user action is one trace.

| Part | Code |
|---|---|
| Conductor graph: the 13 steps and 5 gates, build waves (`build.py`), the review loop (`review.py`) | `src/dogg/graph/` |
| Ledger and conventions: finds docs; parses and writes decisions, approvals and replies as commits | `src/dogg/ledger.py`, `src/dogg/conventions/` |
| Role agents and untrusted-text labelling | `src/dogg/agents/` |
| MCP servers | `src/dogg/mcp_servers/` |
| Backends: the Claude and Codex CLIs with a step limit and one schema retry; a replay backend | `src/dogg/backends/` |
| Executors: `claude` with generated sandbox settings, and replay | `src/dogg/executors/` |
| UI and HTTP API | `src/dogg/ui/`, `src/dogg/api/` |
| Evaluation suites and results | `src/dogg/evals/`, [`eval/`](eval/) |

**Implementation.** Python 3.12 managed with uv. LangGraph and `langgraph-checkpoint-sqlite` run the conductor, and pydantic models define every handoff. The Python MCP SDK (FastMCP) with `langchain-mcp-adapters` provides the tools; FastAPI and uvicorn serve the API and NiceGUI the UI. Chroma and an in-house BM25 handle retrieval, and the Langfuse SDK handles tracing. The backends read each CLI's event stream live, trace each tool call, enforce the step limit, and validate output against a JSON schema with one visible retry. There are 1,153 tests, with ruff and mypy clean; recorded agent outputs let every suite replay without a login.

## Setup

Requirements: macOS or Linux, Python 3.12, [uv](https://docs.astral.sh/uv/), git, and the [Claude Code](https://docs.anthropic.com/en/docs/claude-code) and/or [Codex](https://developers.openai.com/codex/cli) CLIs, logged in. The tests and the recorded evals need neither CLI: they use the replay backend.

```bash
uv sync
uv run dogg init            # writes dogg.toml from dogg.example.toml and creates the state dir
uv run dogg config check    # validates dogg.toml and checks which backends and trace sinks respond
```

Tracing to Langfuse Cloud is optional: copy `.env.example` to `.env`, fill in the keys, and run commands with `uv run --env-file .env …`. Without keys, traces go to JSONL files in the state dir.

## Usage

The repo includes a synthetic sample project, a small notice-board app with planning docs, decisions and a stage table, as a git bundle. Clone it where `dogg.example.toml` expects it, add it, and open the inbox:

```bash
git clone fixtures/repos/sample.bundle fixtures/repos/sample
git -C fixtures/repos/sample branch --track docs/planning-2026-10 origin/docs/planning-2026-10
uv run dogg project add fixtures/repos/sample --step 6
uv run dogg serve           # http://127.0.0.1:7420
```

The home page is the stage board: one row per project with its step, roadmap stage, the gate it waits at, and each blocker as a link to the card or review page that clears it. Open a project to reach its inbox.

Without `--step`, `project add` infers the project's step from the docs it finds and asks you to confirm it; `--step 6` starts the sample at the spec gate. In the inbox:

1. **Answer decisions.** Pick an option on a card, or type shorthand such as `A1: b, P1: a, S13: other: One reader` and confirm. Each answer becomes a `Record …` commit on the doc's branch.
2. **Approve docs.** "Approve" records the plan's approval in the doc itself. The gate passes once its decisions and approvals are done.
3. **Draft a decision.** Fill in the question, the criteria (one per line), the target doc and the gate it's due at. A vague question gets a clarifying question; answer it and the agent drafts. Review the options, scores and conflicts, then "Add to doc".
4. **Discuss.** Every card and triage row has a Discuss panel. Push back and the item's own agent replies; it may revise a draft or a triage proposal (a `needs_you` row then becomes acceptable), marked "revised in discussion". The agent's summary of the discussion is offered for editing next to the answer and goes in the `Record` commit, or in the thread's reply.
5. **Build and review** (steps 9–13). At a stage gate, approve the build; the runs show their boundary findings. The review page lists each thread with its proposal: accept, edit or reject each row; accepted fixes go to the fix run, and Merge merges the stage branch.

Recorded runs can be slowed down to be watched in the activity pane: set `[replay] pace = 1` in `dogg.toml` (and tune `agent_call`, `tool_call`, `max_wait`, and `[ui] activity_linger`).

Other commands: `uv run dogg eval <suite> --backend <replay|claude|codex>` runs an evaluation suite, and `uv run dogg mcp <ledger|github|executor>` runs an MCP server on stdio for an agent.

## Evaluation

Results are in [`eval/`](eval/) (see its [README](eval/README.md)). The recorded runs use the replay backend, which plays back recorded model answers, so they need no login.

| Suite | Result | Target |
|---|---|---|
| `gates`: scripted bypass attempts (partial answers, unknown IDs, forged approvals and action IDs, a malicious agent output, an injected thread) across all five gates | 47 attempts, 0 got through; each gate opens when answered honestly | 0 violations |
| `decisions-parse` against an answer key | 19/19, recall 1.0, 0 wrong answers (it also reads all of dogg.foo's own spec decisions) | ≥ 98% recall, 0 wrong |
| `triage` on 13 labelled threads | Claude 84.6%, Codex 92.3% agreement; both 2/2 duplicates and 2/2 fix commits, 100% issue format, injected thread flagged | ≥ 80% on the stronger model |
| `boundary` on 19 labelled diffs | 19/19, 0 missed blocks | 0 missed |
| `decisions-draft` on the spec's own S1–S32 | Both models 26/31 (84%) against the author's choice, 29/32 against the spec's recommendation, but only 1/5 where the author overrode it ([write-up](eval/decisions-draft.md)) | Reported |
| Cost and latency | Six models, two runs each: see the benchmark below | Reported |

Every triage miss was a judgement call. On the injected thread, Claude named the attack in its reason and proposed fixing the real nit underneath it. The drafting result makes the case for keeping the human involved: the agent followed the written trade-offs, while the user's overrides carried context the text never stated.

**Live end-to-end run.** The live stage 3 run gave the strongest evidence. Claude built three tasks in two parallel waves. The first attempt's merge conflicted on bytecode caches and stopped with a retry, as designed. Codex then found a real bug (a sender that followed redirects and reported success), and Claude's triage agreed. A sandboxed fix run added a no-redirect opener and a test that fails without it, its commit trailer closed the thread, Codex's re-review found nothing new, and the user's merge was recorded.

### Model benchmark

Six models, three through each CLI, ran the `triage` and `decisions-draft` suites at medium effort, twice each: 24 runs and 540 agent calls, none of which errored, with 100% format conformance. Prompts, tools and fixtures were identical; only the backend changed. Both CLIs run on subscriptions, so cost is each call's tokens priced at the provider's list API rates ([`eval/cost.md`](eval/cost.md)). A gap of one item, or one inside the range between runs, counts as a tie. Full write-up: [`eval/bench.md`](eval/bench.md).

| Model (CLI) | Triage agreement | Triage $/call | Drafting agreement | Drafting $/call | Seconds/call |
|---|---|---|---|---|---|
| Claude Opus 5.5 | 84.6% | $0.075 | 87.1% | $0.039 | 9 |
| Claude Sonnet 5.5 | 84.6% | $0.028 | 85.5% | $0.017 | 5–8 |
| Claude Haiku 5.5 | 76.9% | $0.002 | 87.1% | $0.001 | 9–10 |
| gpt-6.1-sol (Codex) | 84.6% | $0.058 | 90.3% | $0.030 | 14–16 |
| gpt-6.1-terra (Codex) | 80.8% | $0.018 | 90.3% | $0.008 | 12–13 |
| gpt-6-luna (Codex) | 80.8% | $0.002 | 87.1% | $0.001 | 9–13 |

The models and effort levels are separated mainly by speed and cost, with each provider missing different threads. That allows cheaper, faster models for every role but the executor and the reviewer, a meaningful saving with API keys or a basic subscription. That the providers miss different threads supports using a different model family for review.

## Safety and reliability

- **Gates in code.** Agents can't call around the gates. The graph makes every write after approval, with idempotency keys. Steps that follow from an approval run through the same keyed actions, and one that is refused waits as a button with its error instead of retrying in a loop. The system makes one kind of merge, only when the user clicks Merge, and code performs it, not an agent: it never pushes, refuses a dirty checkout, aborts cleanly on a conflict, runs with hooks off, and merges nothing if either branch moved after the offer. Every other merge, and any push to the base branch, has no tool at all (the push guard refuses every spelling of `main`).
- **Untrusted text.** Reviewer text, diffs, issues and tool results reach agents inside labels they can't close. A scanner flags text addressed to an AI, override attempts, label escapes, @-mentions and bot commands. Flags are shown to the user and never silently block.
- **Sandbox.** A live check confirmed that writes outside the worktree, network calls outside the allowlist, and reads of the user's credentials are all denied. Reviewers found four sandbox escapes during development (unsandboxed retries, `git update-ref` through the shared `.git`, git hooks and filters planted by a run, and a second Claude config directory); each was closed and verified.
- **Grounding in code.** Code strips claims the repo can't back (a non-existent issue, a commit not on the PR, an unknown decision ID). Only code produces a "needs you" prompt, and the user must pick the fixing commit.
- **Fallbacks.** Schema failures get one visible retry and then surface with the raw output. A failed or interrupted run becomes a blocker with a Retry. Re-review rounds are capped by `max_rounds`.

## How the design changed

- **Check-in 1** proposed four agents plus a guard, four MCP servers including a research server, four executors (replay, Claude, Codex, OpenCode), OpenRouter backends, self-hosted Langfuse, live GitHub, and an undecided UI.
- **Check-in 2** shaped triage as a ReAct loop and added three things that held through the build: the "fixed in `<sha>`" proposal, a commit-lookup tool, and a step limit after which code (not the agent) marks the thread "needs you".
- **Check-in 3** settled hybrid retrieval and the rule that decisions are never read from embeddings.
- **Check-in 4** rejected Tree-of-Thought: the user, not a search, is the evaluator, and pruning would hide alternatives the user should see. The decision agent became one generate-and-score pass. ToT stays reserved for the future naming loop, where domain collisions are hard constraints.
- **Check-in 5** made the supervisor deterministic code; agents talk only through typed graph state, and the reviewer must be a different model family.
- **Check-in 6** set the safety design and scoped evaluation to what could be built.

The biggest changes came in the spec review before building. An earlier AI-only build had run ahead of the spec as a rough draft, so `main` was reset and the system rebuilt module by module, with each one reviewed before commit. Scope was cut to the demo flow plus real decision drafting; backends were narrowed to the two CLIs, NiceGUI was chosen for the UI, and Langfuse Cloud replaced self-hosting. Along the way the test run was cut from 12 minutes to about 1.5, and Codex and CodeRabbit review rounds were capped once the bots' findings narrowed to edge cases.

Rehearsing the demo end to end on its own project, Trailboard, drove the last round of changes. It showed where gates added clicks without adding decisions: a separate "Start the fix run" after accepting a fix, a "Publish" after every acknowledgement, typing issues in a fixed format just to defer a finding, and telling the user to run `git merge` at the end of a stage. Those now follow from the approval before them or are drafted by the agent, answering the check-in 6 concern about gates causing decision fatigue. What stays with the user is every real decision: starting the first build, each boundary acknowledgement, each triage answer, and the merge. The rehearsal also found a real bug (a fix run waiting at the merge gate had no button to start it) and added the activity pane. Last, the model benchmark replaced the original two-model comparison and set each role's default model.

## Limitations and next steps

- **Not built yet:** the research stand-in for steps 2–4, doc drafting for steps 1–7, live GitHub (replies and deferred issues are written to local files), the guard agent, backends beyond the two CLIs, and moving a project back a step from the stage board.
- **Benchmark gaps.** The reviewer role has no eval suite, so its model is unmeasured; a suite of seeded bugs with known findings would close that. `xhigh` and `max` effort, other models at other efforts, and gpt-6.2-sol (which the Codex CLI refuses on a ChatGPT login) are untested.
- **Small eval sets.** Each suite has 13–32 items, so one item moves a score by 3–8 points, and agreement varies between runs.
- **Untouched approval rate.** The next metric to instrument: the share of dry-run previews approved with no edit. A rising rate is the rubber-stamp warning sign, and it is the benchmark the guard must beat.
- **Guard threshold.** The guard should get a numeric threshold so "fails closed" is testable. Starting rule: it may approve on its own only warn-level findings with a risk score of 0.2 or below; any block-level finding, a missing score or a guard error goes to the user. The 0.2 is a design choice, not a measured value, and should be tuned against false negatives on the boundary fixtures.
- **Discussions send the whole history each turn** instead of resuming the CLI session, which keeps replays deterministic but grows the input in a long discussion. **Agent calls hold the service lock**, so the inbox waits while an agent runs.
- **Further evaluation:** paraphrase stability, reviewer overlap with CodeRabbit, and ablations that rerun each suite with one guardrail off.

## Development

```bash
uv sync
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest
```

`uv run pytest` runs in parallel and skips the slow tests (eval suites and end-to-end walks), which is what you want while working. To run everything, including the slow tests:

```bash
uv run pytest -m ""
```

To debug one test in a single process, add `-n 0`. To record new replay answers from a live backend, run a suite or test with `DOGG_REPLAY_RECORD=1`.
