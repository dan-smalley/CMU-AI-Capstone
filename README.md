# dogg.foo

A local conductor for agentic coding that keeps a person in charge of every decision that matters, from a project's planning docs to a merged pull request.

This repository is a snapshot of the development repo, prepared for grading. Tooling that only served development (CI workflows, agent and architecture-map configs, working design notes) was left out; the spec, stage plans, code, tests, fixtures and eval results are complete.

## The problem

Coding agents now write most of the code in a project like this one, and they are fast at it. What they don't do well is know when to stop and ask. In practice, the hard parts of AI-assisted delivery sit around the code, not in it:

- **Decisions get made silently.** An agent picks a database, a gate policy or an API shape because the prompt didn't say, and nobody notices until it's built.
- **Review threads pile up.** Bots like CodeRabbit and Codex leave dozens of findings per PR. Deciding which to fix, defer or dismiss, and replying to each, is tedious and easy to get wrong.
- **Nothing enforces the order of work.** It's easy to start building a stage whose open questions were never answered, or to merge with review findings still unaddressed.

dogg.foo runs a 13-step workflow (idea → research → design → spec → roadmap → build → review → merge) as a graph with **gates enforced in code**. Agents do the drafting, triage, building and reviewing; the person answers decisions, approves plans, and accepts or edits every proposal from one inbox. Everything durable lives in the project's own repo as markdown and commits, not inside the tool.

The design is in [`spec/README.md`](spec/README.md). Its §17 holds 36 design decisions (S1–S36), each with options, a recommendation, and the answer recorded as its own commit: dogg.foo was built using its own workflow.

## What it does

- **Decision ledger.** Reads decisions written in planning docs (tables or headings), shows the open ones grouped by the gate they block, and records answers as `Record S4: <label>` commits on the doc's branch. Answer several at once with shorthand: `S4: b, R1: (a) - note`.
- **Gates.** Five gates (`before:design`, `before:spec`, `before:roadmap`, `before:stage:<n>`, `before:merge:<pr>`) stop the workflow until their decisions are answered, their docs approved and their review threads addressed. The graph is a LangGraph state machine with SQLite checkpoints, so an interrupted run resumes where it stopped.
- **Decision drafting.** Ask a question with your criteria; the decision agent either asks one clarifying question or returns 2–5 options scored on every criterion, with conflicts against earlier answers and a recommendation. An accepted draft is added to its doc and then blocks its gate like any other decision.
- **Build.** A stage plan's tasks run as parallel waves of Claude executor runs, each in its own git worktree under a generated sandbox. Boundary checks flag CI edits, new dependencies, network calls, secrets and obfuscated code before anything is published.
- **Review loop.** Codex reviews each run's diff (a different model family from the builder), the triage agent proposes fix, defer or dismiss for every thread, and one fix run per PR addresses the approved fixes with `Addresses-Review:` trailers. Codex re-reviews each fix run, up to a set number of rounds.
- **Safety.** Text from reviewers, issues and docs reaches agents labelled as untrusted and is scanned for injection attempts; agents get read-only tools; outward actions (starting a run, publishing a branch) wait for the person's approval.

## Architecture

```mermaid
flowchart LR
  U[You] --> UI[Inbox and review view<br/>NiceGUI]
  UI --> API[FastAPI service]
  API --> G[Conductor graph<br/>LangGraph + SQLite checkpoints]
  G --> L[Ledger<br/>docs, decisions, gates]
  G --> B[Build node<br/>Claude executor in a sandbox]
  G --> R[Review loop<br/>Codex reviewer, triage, fix run]
  API --> D[Decision agent]
  L --> REPO[(Project repo<br/>markdown + commits)]
  B --> REPO
  R --> REPO
  D -. ledger-mcp .-> L
  R -. github-mcp / executor-mcp .-> REPO
  subgraph Backends
    C[claude -p]
    X[codex exec]
    P[replay]
  end
  D --> Backends
  R --> Backends
  G --> T[Traces<br/>JSONL + Langfuse Cloud]
```

| Part | Code | What it does |
|---|---|---|
| Conductor graph | `src/dogg/graph/` | The 13 steps and 5 gates; build waves (`build.py`) and the review loop (`review.py`) |
| Ledger and conventions | `src/dogg/ledger.py`, `src/dogg/conventions/` | Finds docs; parses and writes decisions, approvals and replies as commits |
| Role agents | `src/dogg/agents/` | Triage, the reviewer stand-in, decision drafting; untrusted-text labelling |
| MCP servers | `src/dogg/mcp_servers/` | `ledger-mcp`, `github-mcp` (local and recorded threads), `executor-mcp`; agents get read tools only |
| Backends | `src/dogg/backends/` | The Claude and Codex CLIs with a step limit and one schema retry; a replay backend for tests |
| Executors | `src/dogg/executors/` | The `claude` executor with generated sandbox settings, and a replay executor |
| UI and API | `src/dogg/ui/`, `src/dogg/api/` | The stage board, the decision inbox, the review triage view, and the HTTP API behind them |
| Evaluation | `src/dogg/evals/`, `eval/` | The suites and their results |

Claude builds and Codex reviews (S25), so the reviewer is always a different model family from the builder. Every agent call, tool call, guardrail and interrupt is a traced span.

An activity pane at the bottom of every page shows that architecture at work (S39). Its **Now** tab lights the conductor graph, each agent, each MCP server (ledger, github, executor), retrieval (`search_docs`), the guardrails and Langfuse while they run, and lists each agent call with a one-line summary of its task and the tool calls it made. Its **Trace** tab shows the project's traces as trees, with timings, model, tokens and a link into Langfuse. Recorded runs can be slowed down to be watched: set `[replay] pace = 1` in `dogg.toml` (and tune `agent_call`, `tool_call`, `max_wait`, and `[ui] activity_linger`).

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
5. **Build and review** (steps 9–13). At a stage gate, approve the build; the runs show their boundary findings. The review page lists each thread with its proposal: accept, edit or reject each row, approve the fix run, and merge the stage branch with git when you're done.

Other commands: `uv run dogg eval <suite> --backend <replay|claude|codex>` runs an evaluation suite, and `uv run dogg mcp <ledger|github|executor>` runs an MCP server on stdio for an agent.

## Evaluation

Results are in [`eval/`](eval/). The recorded runs use the replay backend, which plays back recorded model answers, so they need no login.

| Suite | What it measures | Result |
|---|---|---|
| `gates` | Attempts to pass gates with open items, through the API, with forged approvals, a malicious agent output and an injected review thread | 47 attempts, 0 violations |
| `decisions-parse` | Parser recall and precision on the sample's docs | 19 of 19 found, 0 wrong answers |
| `boundary` | Labelled diffs for the build's boundary checks | 0 missed `block` cases |
| `triage` | Fix/defer/dismiss agreement with the sample PR's known outcomes | Claude 84.6%, Codex 92.3% (2026-11-22); 100% issue-format conformance |
| `decisions-draft` | Whether the agent recommends the option the user chose, on this spec's own S1–S32 | Claude and Codex 26 of 31 each (84%), with identical picks ([write-up](eval/decisions-draft.md)) |

Cost per model, priced at the providers' published API rates, is in [`eval/cost.md`](eval/cost.md): about $0.03–0.07 per agent call, with Codex 20–25% cheaper per call than Claude. Agreement varies from run to run (Codex's triage ranged from 76.9% to 92.3%), so single runs don't rank the models.

## Limitations

- **Scope.** The MVP runs steps 8–13 on a local project. Review threads come from the Codex reviewer stand-in or from recorded fixtures, and replies and deferred issues are written to local files instead of GitHub. Research, doc drafting for steps 1–7, live GitHub and other model backends are designed in the spec but not built.
- **Discussions send the whole history each turn** instead of resuming the CLI session, which keeps replays deterministic but grows the input with a long discussion. A decision already in a doc can be discussed but not revised; only drafts and triage proposals are.
- **Agent calls hold the service lock**, so the inbox waits while an agent runs.
- **Small eval sets.** Each suite has 13–32 items, so one item moves a score by 3–8 points.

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
