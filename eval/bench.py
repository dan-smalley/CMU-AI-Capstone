"""Throwaway model benchmark: run eval suites across a grid of models and summarise them.

Not part of dogg; see docs/superpowers/specs/2026-11-27-model-benchmark-design.md. Each
(cell, suite, repeat) runs `dogg eval <suite> --backend <cell>` in its own process, with
$DOGG_CONFIG pointing at a grid config that has one backend per cell.

    uv run python eval/bench.py                       # the whole grid, 2 repeats
    uv run python eval/bench.py --suites triage --repeats 1 --cells opus,terra61
    uv run python eval/bench.py --summary-only --date 2026-11-27
    uv run python eval/bench.py --effort high --cells sonnet,terra61  # sonnet-high, terra61-high
"""

# ruff: noqa: RUF001  (the en dashes are table text)

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SUITES = ("triage", "decisions-draft")
EFFORT = "medium"  # the default; other efforts name their cells <cell>-<effort>
EFFORTS = ("low", "medium", "high", "xhigh", "max")

# cell name -> (backend kind, model id)
CELLS: dict[str, tuple[str, str]] = {
    "opus": ("claude_cli", "claude-opus-5-5"),
    "sonnet": ("claude_cli", "claude-sonnet-5-5"),
    "haiku": ("claude_cli", "claude-haiku-5-5"),
    # gpt-6.2-sol is refused on a ChatGPT login through the Codex CLI ("not supported when
    # using Codex with a ChatGPT account"), so gpt-6-luna takes its place (Dan, 2026-11-27).
    "luna6": ("codex_cli", "gpt-6-luna"),
    "sol61": ("codex_cli", "gpt-6.1-sol"),
    "terra61": ("codex_cli", "gpt-6.1-terra"),
}


def grid_config(cells: list[str], effort: str) -> str:
    """The example config, with its relative paths made absolute and one backend per cell."""
    text = (REPO / "dogg.example.toml").read_text(encoding="utf-8")
    text = re.sub(
        r'^(path|fixtures) = "(?!/)([^"]+)"',
        lambda m: f'{m.group(1)} = "{REPO / m.group(2)}"',
        text,
        flags=re.MULTILINE,
    )
    for cell in cells:  # the example may already declare a backend with a cell's name
        text = re.sub(
            rf"^\[backends\.{re.escape(cell)}\][^\n]*\n(?:(?!\[)[^\n]*\n)*",
            "",
            text,
            flags=re.MULTILINE,
        )
    blocks = [
        f'\n[backends.{cell}]\nkind = "{CELLS[cell][0]}"\nmodel = "{CELLS[cell][1]}"\n'
        f'effort = "{effort}"\n'
        for cell in cells
    ]
    # `[backends.<cell>]` tables appended at the end are still valid TOML.
    return text + "".join(blocks)


def result_path(root: Path, repeat: int, suite: str, cell: str, on: str) -> Path:
    return root / f"r{repeat}" / on / f"{suite}-{cell}.json"


def run_one(root: Path, config: Path, cell: str, suite: str, repeat: int, on: str) -> str:
    out = root / f"r{repeat}"
    target = result_path(root, repeat, suite, cell, on)
    log = root / "logs" / f"{suite}-{cell}-r{repeat}.log"
    env = {**os.environ, "DOGG_CONFIG": str(config)}
    for attempt in (1, 2):
        if target.exists():
            return f"skip {suite} {cell} r{repeat} (done)"
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"--- attempt {attempt}\n")
            handle.flush()
            started = time.time()
            subprocess.run(
                ["uv", "run", "dogg", "eval", suite, "--backend", cell, "--out", str(out)],
                cwd=REPO, env=env, stdout=handle, stderr=subprocess.STDOUT, check=False,
            )  # fmt: skip
        # `dogg eval` writes under its own today's date, which differs from `on` when the run
        # crosses midnight or --date names another day: move what this attempt wrote.
        written = [
            p for p in out.glob(f"*/{suite}-{cell}.json")
            if p != target and p.stat().st_mtime >= started
        ]  # fmt: skip
        if written and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            max(written, key=lambda p: p.stat().st_mtime).replace(target)
        if target.exists():
            return f"done {suite} {cell} r{repeat}"
    return f"FAILED {suite} {cell} r{repeat} (see {log})"


def _error_rate(result: dict) -> float:
    metrics = result["metrics"]
    if "error_rate" in metrics:
        return float(metrics["error_rate"])
    cases = result.get("cases") or []
    return sum(1 for c in cases if c.get("error")) / len(cases) if cases else 0.0


def _format(metrics: dict) -> float | None:
    for key in ("format_conformance", "issue_format_conformance"):
        if key in metrics:
            return float(metrics[key])
    return None


def summarise(root: Path, cells: list[str], suites: list[str], on: str, effort: str) -> str:
    rows = []
    for suite in suites:
        for cell in cells:
            runs = [
                json.loads(p.read_text(encoding="utf-8"))
                for p in sorted(root.glob(f"r*/{on}/{suite}-{cell}.json"))
            ]
            if not runs:
                rows.append((suite, -1.0, f"| {suite} | {cell} | {CELLS[cell][1]} | no results |"))
                continue
            metrics = [r["metrics"] for r in runs]
            agreement = [float(m.get("agreement", 0.0)) for m in metrics]
            calls = sum(int(m.get("llm_calls", 0)) for m in metrics)
            tokens_in = sum(int(m.get("tokens_in", 0)) for m in metrics)
            tokens_out = sum(int(m.get("tokens_out", 0)) for m in metrics)
            costs = [m.get("cost_usd_at_api_rates") for m in metrics]
            cost = sum(costs) if all(c is not None for c in costs) else None
            models = sorted(
                {
                    x.strip()
                    for m in metrics
                    for x in str(m.get("models", "")).split(",")
                    if x.strip()
                }
            )
            flag = "" if models == [CELLS[cell][1]] else " ⚠"
            fmt = [_format(m) for m in metrics]
            fmt_text = "–" if None in fmt else f"{statistics.mean(fmt):.0%}"  # type: ignore[arg-type]
            needs_you = [m.get("needs_you_rate") for m in metrics]
            needs_text = "–" if None in needs_you else f"{statistics.mean(needs_you):.0%}"  # type: ignore[arg-type]
            per_call = f"${cost / calls:.4f}" if cost is not None and calls else "–"
            per_run = f"${cost / len(runs):.3f}" if cost is not None else "–"
            mean = statistics.mean(agreement)
            errors = statistics.mean(_error_rate(r) for r in runs)
            line = (
                f"| {suite} | {cell} | {', '.join(models) or '?'}{flag} | {len(runs)} "
                f"| {mean:.1%} | {min(agreement):.1%}–{max(agreement):.1%} "
                f"| {fmt_text} | {needs_text} | {errors:.0%} "
                f"| {statistics.mean(float(m.get('seconds_mean', 0.0)) for m in metrics):.1f} "
                f"| {tokens_in // max(calls, 1):,} | {tokens_out // max(calls, 1):,} "
                f"| {per_call} | {per_run} |"
            )
            rows.append((suite, mean, line))
    rows.sort(key=lambda r: (suites.index(r[0]), -r[1]))
    head = [
        f"# Model benchmark, {on} (effort {effort})",
        "",
        "| Suite | Cell | Model reported | Runs | Agreement (mean) | Range | Format ok "
        "| Needs you | Errors | Seconds/call | Tokens in/call | Tokens out/call | Cost/call "
        "| Cost/run |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    return "\n".join(head + [r[2] for r in rows]) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--cells", default=",".join(CELLS))
    parser.add_argument("--suites", default=",".join(SUITES))
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--out", type=Path, default=REPO / "eval" / "bench")
    parser.add_argument("--summary-only", action="store_true")
    parser.add_argument("--effort", default=EFFORT, choices=EFFORTS)
    args = parser.parse_args()

    cells = [c for c in args.cells.split(",") if c]
    suites = [s for s in args.suites.split(",") if s]
    unknown = [c for c in cells if c not in CELLS] + [s for s in suites if s not in SUITES]
    if unknown:
        print(f"unknown cells or suites: {unknown}", file=sys.stderr)
        return 2
    if args.effort != EFFORT:
        for cell in list(cells):
            CELLS[f"{cell}-{args.effort}"] = CELLS[cell]
        cells = [f"{cell}-{args.effort}" for cell in cells]
    suffix = "" if args.effort == EFFORT else f"-{args.effort}"
    root = args.out / args.date
    root.mkdir(parents=True, exist_ok=True)
    failed = 0
    if not args.summary_only:
        (root / "logs").mkdir(exist_ok=True)
        config = root / f"grid{suffix}.toml"
        config.write_text(grid_config(cells, args.effort), encoding="utf-8")
        jobs = [(c, s, r) for r in range(1, args.repeats + 1) for s in suites for c in cells]
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(run_one, root, config, c, s, r, args.date) for c, s, r in jobs]
            outcomes = [future.result() for future in futures]
            for outcome in outcomes:
                print(outcome, flush=True)
            failed = sum(1 for o in outcomes if o.startswith("FAILED"))
    summary = summarise(root, cells, suites, args.date, args.effort)
    (root / f"summary{suffix}.md").write_text(summary, encoding="utf-8")
    print(summary)
    if failed:
        print(f"{failed} job(s) produced no result", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
