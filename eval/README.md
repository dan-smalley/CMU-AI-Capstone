# Evaluation results

Results of the evaluation suites in [`src/dogg/evals/`](../src/dogg/evals/), run with `uv run dogg eval <suite> --backend <replay|claude|codex>`. Each run writes a `.md` summary (with whether it met its target) and a `.json` file with every item. The headline numbers are in the main [README](../README.md#evaluation).

| Path | What it holds |
|---|---|
| [`2026-11-22/`](2026-11-22/) | `gates` (attempts to get past a gate with open items) and `triage` (fix/defer/dismiss agreement with known outcomes) on Claude, Codex and replay |
| [`2026-11-23/`](2026-11-23/) | `boundary` (labelled diffs for the build's boundary checks), `decisions-parse` (parser recall and precision) and `decisions-draft` on Claude and Codex |
| [`decisions-draft.md`](decisions-draft.md) | Write-up of `decisions-draft`: does the agent recommend the option the user actually chose, on this project's own spec decisions |
| [`cost.md`](cost.md), [`cost/`](cost/) | Cost per call and per run for each model, priced at the providers' published API rates |
| [`bench.md`](bench.md), [`bench/`](bench/), [`bench.py`](bench.py) | Model and effort benchmark across six Claude and Codex models, the script that ran it, and its raw results; it set the default model for each role |

`replay` runs play back recorded model answers, so they are deterministic and need no login; `claude` and `codex` runs are live calls through those CLIs.
