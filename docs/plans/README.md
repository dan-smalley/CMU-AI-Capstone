# Stage plans

The implementation plan for each build stage of dogg.foo. The spec's roadmap (§16 of [`spec/README.md`](../../spec/README.md)) splits the MVP into stages; before each one started, its plan was written here and agreed, then carried out task by task and merged as its own pull request.

| Plan | Stage |
|---|---|
| [`stage-0.md`](stage-0.md) | Skeleton: config, data models, tracing, `dogg init` and `dogg config check` |
| [`stage-1.md`](stage-1.md) | Ledger and gates: decision parsing and writing, the five gates, the decision inbox |
| [`stage-2.md`](stage-2.md) | Review triage: the Claude and Codex backends, github-mcp, retrieval, the triage agent and view |
| [`stage-2.5.md`](stage-2.5.md) | Test speedup: a fast default test run, slow tests behind a marker |
| [`stage-3.md`](stage-3.md) | Build and the review loop: the sandboxed executor, boundary checks, the Codex reviewer, fix runs |
| [`stage-4.md`](stage-4.md) | Decision drafting: the decision agent and discussions on cards |

Each plan lists its goal, the spec decisions it depends on (any new ones it raised were recorded in the spec's §17), its tasks as checkbox steps, and its exit check. They are written for a coding agent to follow, so they also mention development tooling (an architecture map, a progress dashboard, CI) that isn't part of this snapshot. Stage 5, the submission itself, had no separate plan.
