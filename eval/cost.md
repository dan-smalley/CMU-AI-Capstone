# Cost per model

Both CLIs run on subscriptions, which say nothing about the models' cost. So each call's tokens
are priced at the provider's published API rate instead (`src/dogg/evals/meter.py`), read
2026-11-23:

| Model | Input | Cache read | Cache write | Output | Source |
|---|---|---|---|---|---|
| `claude-opus-5-5` (Claude CLI) | $4.00 | $0.20 | $5.00 (5-minute) | $20.00 | Anthropic API pricing |
| `gpt-6.1-sol` (Codex CLI) | $2.00 | $0.10 | $2.50 (30-minute) | $10.00 | developers.openai.com/api/docs/pricing, Standard tier, short context |
| `claude-sonnet-5-5` (Claude CLI) | $2.00 | $0.10 | $2.50 (5-minute) | $10.00 | Anthropic API pricing, read 2026-11-27 |
| `claude-haiku-5-5` (Claude CLI) | $0.10 | $0.01 | $0.125 (5-minute) | $0.50 | Anthropic API pricing, prompts up to 100K tokens, read 2026-11-27 |
| `gpt-6.2-sol` (Codex CLI) | $2.00 | $0.10 | $2.50 (30-minute) | $10.00 | OpenAI API pricing, Standard tier, short context, read 2026-11-27 |
| `gpt-6.1-terra` (Codex CLI) | $1.00 | $0.05 | $1.25 (30-minute) | $5.00 | OpenAI API pricing, Standard tier, short context, read 2026-11-27 |
| `gpt-6-luna` (Codex CLI) | $0.10 | $0.01 | $0.125 (30-minute) | $0.50 | OpenAI API pricing, Standard tier, short context, read 2026-11-27 |

USD per 1M tokens. Codex's JSON output names no model, so `dogg.example.toml` now pins
`gpt-6.1-sol`, the Codex default that a ChatGPT login serves.

## Runs of 2026-11-23

Live, not recorded, one run each (`dogg eval <suite> --backend <b> --out eval/cost`); full
tables in `eval/cost/2026-11-23/`.

| Suite | Backend | Calls | Tokens in (cached) | Tokens out | Cost at API rates | Per call | Agreement | Mean seconds |
|---|---|---|---|---|---|---|---|---|
| decisions-draft | Claude | 32 | 194,562 (47,608) | 26,831 | $1.28 | $0.040 | 27/31 = 87.1% | 12.0 |
| decisions-draft | Codex | 32 | 974,679 (588,672) | 14,954 | $0.98 | $0.031 | 28/31 = 90.3% | 14.3 |
| triage | Claude | 13 | 323,134 (171,913) | 8,268 | $0.96 | $0.074 | 11/13 = 84.6% | 13.7 |
| triage | Codex | 13 | 893,265 (555,904) | 3,847 | $0.77 | $0.059 | 10/13 = 76.9% | 14.3 |

- **Codex is about 20–25% cheaper per call at list prices.** It reads 3–5× as many input tokens
  (its CLI sends a large system prompt and tool list, mostly cached) but writes far less output,
  and output is the expensive side for both.
- **The Claude CLI reports its own API-priced cost**, higher than ours: $1.72 for
  decisions-draft and $1.41 for triage. The likely gap is cache writes: the CLI may write
  1-hour cache entries (2× input) where we priced 5-minute ones (1.25×). We report our figure,
  computed the same way for both models, and keep the CLI's beside it in the JSON.
- **Agreement moves between runs.** The recorded decisions-draft runs (`eval/decisions-draft.md`)
  had both models at 26/31; here Claude got 27/31 and Codex 28/31, Codex with Codex's default
  model now pinned. Codex's triage agreement was 92.3% on 2026-11-22 and 76.9% here (it proposed
  `fix` for two threads labelled `dismiss` and one labelled `defer`), so it missed the ≥80%
  target on this run. With 13–31 items, one item moves the score by 3–8 points; a single run is
  not enough to rank the two models on agreement.
- Latency is close: 12–14 seconds a call for both, under the same load (four parallel calls).
