# Model benchmark

Which models dogg.foo's roles should use, measured on 2026-11-27. Script: `eval/bench.py`. Raw
results: `eval/bench/2026-11-27/` (`r1/`, `r2/` and `summary.md`).

## Method

- **Models:**
  - Claude Opus 5.5, Sonnet 5.5 and Haiku 5.5, through the Claude CLI.
  - `gpt-6.1-sol`, `gpt-6.1-terra` and `gpt-6-luna`, through the Codex CLI. `gpt-6.2-sol` was
    planned but dropped: the Codex CLI refuses it on a ChatGPT login ("not supported when using
    Codex with a ChatGPT account").
  - All at **medium** effort (S42).
- **Suites:**
  - `triage`: 13 review threads, each labelled fix, defer or dismiss.
  - `decisions-draft`: 31 scored decisions from this project's own spec, each labelled with the
    answer Dan chose.
  - The prompts, tools and fixtures are the same for every model; only the backend changes.
- **Repeats:** two runs per model and suite, so 24 runs and 540 agent calls in all. None errored.
  Every Claude call reported the model it was asked for. Codex's JSON names no model, so the
  Codex rows record the configured model rather than one the CLI reported.
- **Cost:** tokens priced at each provider's list API rate (table in `eval/cost.md`), not what
  the subscriptions charge.
- **Noise rule:** one triage thread is 7.7 points of agreement, and one decision is 3.2. A gap of
  one item, or a gap inside the range between the two runs, is counted as a tie.

## Results

| Suite | Model | Agreement (mean) | Range | Needs you | Seconds/call | Cost/call | Cost/run |
|---|---|---|---|---|---|---|---|
| triage | Opus 5.5 | 84.6% | 84.6–84.6% | 4% | 9.1 | $0.0745 | $0.969 |
| triage | Sonnet 5.5 | 84.6% | 84.6–84.6% | 0% | 7.7 | $0.0279 | $0.362 |
| triage | gpt-6.1-sol | 84.6% | 84.6–84.6% | 0% | 14.1 | $0.0579 | $0.753 |
| triage | gpt-6-luna | 80.8% | 76.9–84.6% | 0% | 12.5 | $0.0021 | $0.027 |
| triage | gpt-6.1-terra | 80.8% | 76.9–84.6% | 0% | 12.1 | $0.0182 | $0.236 |
| triage | Haiku 5.5 | 76.9% | 76.9–76.9% | 0% | 8.6 | $0.0020 | $0.026 |
| decisions-draft | gpt-6.1-sol | 90.3% | 87.1–93.5% | – | 16.2 | $0.0300 | $0.961 |
| decisions-draft | gpt-6.1-terra | 90.3% | 90.3–90.3% | – | 12.8 | $0.0082 | $0.261 |
| decisions-draft | Opus 5.5 | 87.1% | 87.1–87.1% | – | 8.6 | $0.0385 | $1.231 |
| decisions-draft | Haiku 5.5 | 87.1% | 87.1–87.1% | – | 9.5 | $0.0014 | $0.045 |
| decisions-draft | gpt-6-luna | 87.1% | 87.1–87.1% | – | 9.3 | $0.0011 | $0.037 |
| decisions-draft | Sonnet 5.5 | 85.5% | 83.9–87.1% | – | 5.2 | $0.0166 | $0.532 |

Format conformance was 100% for every model, and the error rate was 0%. The full table, with
tokens per call, is in `eval/bench/2026-11-27/summary.md`.

## What the numbers say

- **Agreement barely separates the models.** On triage, the top three got 11 of 13 on both runs,
  and the bottom model got 10. On decisions-draft, single runs range from 26 to 29 of 31. By the noise
  rule, nearly every gap is a tie.
- **The misses are mostly shared, so they say more about the labels than the models.**
  - Every model missed S12 and S13 on every run. Both are decisions where Dan overrode the spec's
    own recommendation, so they are ceilings for any model, not model errors.
  - Triage thread `8_03` was missed in 9 of 12 runs, and `8_14` in 8.
- **The two families lean differently, though not cleanly.** Only the Codex models proposed
  `fix` for threads `8_07` and `8_11`, which are labelled defer and dismiss. On `8_14`, labelled
  dismiss, every Claude model and `gpt-6-luna` proposed `fix`, while Sol and Terra dismissed it.
  This supports the spec's independence rule (§9.4), which keeps the reviewer in a different
  family from the executor so that the second opinion leans differently.
- **Cost is what really separates them.**
  - At the same triage score, Sonnet costs 37% of Opus per call, and it is the fastest.
  - On decisions, Terra matches Sol's top score at 27% of Sol's cost.
  - Haiku and Luna cost about 3% of Opus, and lose at most one item on decisions and one to two
    threads on triage.
- **Codex reads 2–3.5× as many input tokens per call on triage, and 3–6× on decisions-draft** (mostly cached system prompt and tool list),
  but writes about half the output. That is why its cost is close to Claude's at similar list
  prices.

## Effort sweep (Sonnet 5.5 and gpt-6.1-terra)

The two proposed defaults at low, medium and high effort, on both suites, two runs each (16 more
runs, 360 calls, no errors). Summaries: `eval/bench/2026-11-27/summary-low.md`, `summary.md`
(medium) and `summary-high.md`. Each cell gives the mean agreement (the range across the two
runs, where they differed), then the cost per call and the seconds per call.

| Model, suite | Low | Medium | High |
|---|---|---|---|
| Sonnet 5.5, triage | 84.6%, $0.026, 7.1s | 84.6%, $0.028, 7.7s | 84.6%, $0.038, 9.3s |
| Sonnet 5.5, decisions-draft | 83.9%, $0.016, 5.1s | 85.5% (83.9–87.1), $0.017, 5.2s | 85.5% (80.6–90.3), $0.019, 7.3s |
| gpt-6.1-terra, triage | 88.5% (84.6–92.3), $0.019, 10.9s | 80.8% (76.9–84.6), $0.018, 12.1s | 84.6%, $0.021, 12.5s |
| gpt-6.1-terra, decisions-draft | 88.7% (87.1–90.3), $0.0082, 12.2s | 90.3%, $0.0082, 12.8s | 83.9%, $0.0093, 14.1s |

- **Effort buys no accuracy on these suites.**
  - Sonnet gave identical triage answers in all six runs (three levels, two runs each): the same 11 of 13 threads, with
    the same two misses (`8_03`, `8_14`).
  - Every other difference is one or two items, inside the range between runs.
- **Higher effort costs more and runs slower.**
  - Sonnet at high costs 46% more per triage call than at low, and takes 2 seconds longer.
  - Terra at high scored lowest on decisions, two items below medium, and cost the most.
- **The same items are missed at every effort.** S12 and S13 were missed by every cell, and S8
  and S15 by most. Triage threads `8_07` and `8_11` were missed only by the Terra cells. So
  effort doesn't change which way a model leans.

## Chosen defaults

Dan took these on 2026-11-27; they are set in `dogg.example.toml` and spec §11.

| Role | Model | Fallback | Why |
|---|---|---|---|
| triage | Sonnet 5.5, low | gpt-6.1-terra, low | Ties Opus and Sol for the top score. Low gives the same answers as medium and high, for less cost and time |
| decision | gpt-6.1-terra, medium | Sonnet 5.5, medium | Joint top score with Sol at about a quarter of the cost. Medium was its best level, and high its worst |
| reviewer | gpt-6.1-sol (unchanged) | – | No reviewer suite exists, so it isn't measured here; it stays the strongest Codex model on hand |

**If cost matters most** (e.g. a future OpenRouter backend): Haiku 5.5 or `gpt-6-luna` at medium
are about 30× cheaper than Opus, and within one or two items of the top on both suites. They
suit high-volume triage, where the human gate catches the occasional miss.

**Not covered:**
- effort levels other than medium, except for Sonnet and Terra
- `xhigh` and `max` effort
- the reviewer role
- `gpt-6.2-sol`
- runs at scale: these are small suites, so a model's real error rate could sit a few points
  either side of these figures
