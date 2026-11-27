# decisions-draft results

Run 2026-11-23 with `dogg eval decisions-draft --backend <claude|codex>`. Full tables are in
`eval/2026-11-23/decisions-draft-{claude,codex}.md`; Claude's answers are recorded in
`fixtures/replay/decision/` and replay in the tests.

**What it measures** (spec §14.2, S34): for each decision in this spec's own §17 (S1–S32), the
decision agent gets the question, 2–4 criteria and the recorded options, and recommends one. The
score is whether that matches the option Dan chose. The agent never sees the choice, the spec's
recommendation or the "decided" line, and runs with no tools, since this repo's docs hold the
answers. S23 was answered with a write-in, so no option can match; it is reported apart.

| Backend | Agreement (31 scored) | Where Dan overrode the spec (5) | Agrees with the spec's recommendation (32) | Format conformance | Mean seconds |
|---|---|---|---|---|---|
| Claude (`claude_cli`) | 26 / 31 = 83.9% | 1 / 5 | 29 / 32 = 90.6% | 100% | 9.0 |
| Codex (`codex_cli`) | 26 / 31 = 83.9% | 1 / 5 | 29 / 32 = 90.6% | 100% | 12.2 |

Both models made the same pick on every decision.

## Where the agent differed from Dan

| ID | Decision | Dan chose | Spec recommended | Both models picked |
|---|---|---|---|---|
| S1 | UI framework | (b) NiceGUI | (c) FastAPI + HTMX | (c) |
| S8 | What step 9 launches | (c) per-project setting | (c) | (a) |
| S12 | Resolve threads after replying | (b) on by default | (a) off by default | (a) |
| S13 | Promotion PRs | (c) out of MVP scope | (a) | (a) |
| S15 | Capstone MVP scope | (c) demo flow plus real drafting | (b) demo flow | (b) |
| S23 | Tracing in the demo | write-in: Langfuse Cloud | (a) JSONL | (b) self-hosted Langfuse |

S21 is the one override both models matched: Dan chose re-review of fix runs over the spec's
single pass.

## Reading it

- The agent tracks the spec's own recommendations (29/32) more closely than Dan's choices. Both were
  weighed from the same options and ramifications the agent reads, so agreeing with them is the
  easier half; Dan's overrides
  (S1, S12, S13, S15, S23) are where his own priorities (familiarity with NiceGUI, demo scope,
  hosted tracing) went beyond what the written trade-offs say.
- The criteria were written for this suite by a separate model that saw only the questions and
  options. A few lean towards the trade-offs the options' own text stresses (S27, S29, S31), and
  some options' ramifications were edited after the decision; both could favour the chosen
  option, so 84% may be an optimistic estimate for a fresh decision.
- 31 decisions is a small set: one decision moves agreement by about 3 points.
