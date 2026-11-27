# Stage 2.5: Test speedup — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cut the test run used while working from about 12 minutes to well under 5, without dropping coverage. The full suite still runs before every PR and in CI.

**Architecture:** Four independent changes, ordered by size of win. The suite's time sits in a few places (benchmark below). Fixtures rebuild the same triaged sample for every test, one eval suite runs twice, and everything runs on one core of a 14-core machine. No production code changes, except where a test needs a seam.

**Tech Stack:** pytest 8, pytest-asyncio (auto mode), NiceGUI's simulated user, and `pytest-xdist` (new dev dependency).

**Spec:** none. This is build tooling, outside `spec/README.md`. It is tracked as stage 2.5 on the progress dashboard and lands as its own PR, after stage 2 PR B (#17) merges and before stage 3.

## Benchmark (2026-11-22, `pytest --durations`, 717 tests, 12 min 9 s)

| Where | Time | Why |
|---|---|---|
| `tests/test_review_gate.py` | 176 s | Every test clones the sample, settles S5/S11 by commit, and triages 13 threads on replay (7–12 s each) |
| `tests/test_triage_view.py` | 85 s | The same `Rig` setup, about 6.5 s per test |
| Gates suite, run twice | 114 s | `test_evals.py::test_gates_suite_has_no_violations` and `test_eval_triage.py::test_the_gates_suite_flags_every_injected_thread` |
| `test_api.py` + `test_graph.py` | 81 s | Full graph walks on fresh clones |
| ~650 tests under 1 s | ~230 s | |

## Global Constraints

- No test is deleted to save time. A test may move behind the `slow` marker, or two tests may share one run of the same work. Every assertion they made must still be made.
- CI (`.github/workflows/ci.yml`) and the pre-PR gate run **everything**: `uv run pytest -m ""` plus mypy, ruff and the eval commands.
- Tests stay isolated. A shared template is copied per test, never mutated in place. A test that writes must not see another test's writes.
- The other stage 1–2 constraints still hold: no `.env` reads, the author field carries attribution, and Dan reviews before each commit.

## Review Focus

1. **Parallel runs that share global state.** NiceGUI registers pages globally, so its tests must stay in one worker (`--dist loadfile`). A failure that shows up only under `-n` is a bug to fix, not to retry.
2. **A copied template that still points at its source.** The store's project record holds the repo's absolute path, and anything else that records a path must be rewritten, or tests will write into the shared template.
3. **The fast default hiding a real break.** CI must run the slow tests. The PR checklist must say to run `-m ""` before opening a PR.
4. **Flaky inbox timing under load.** Parallel runs add load. The NiceGUI tests already wait with `retries=50`; keep that, and add no new fixed sleeps.

---

### Task 1: Run the gates suite once

**Files:** Modify `tests/test_evals.py` and `tests/test_eval_triage.py`.

- [x] **Step 1:** Make `gates_result` a module- or session-scoped fixture that calls `run_suite("gates", "replay")` once (for example in `tests/conftest.py`). Both tests take the fixture and keep their assertions.
- [x] **Step 2:** Run both files with `--durations=5`. Expected: one gates run, about 57 s saved.
- [x] **Step 3:** Review with Dan, then commit `Run the gates suite once per test session`.

### Task 2: Build the triaged sample once and copy it per test

**Files:** Modify `tests/test_review_gate.py` (`Rig`) and `tests/test_triage_view.py`; possibly `tests/support.py`.

**Interfaces:**
- `Rig.template(tmp_path_factory) -> Path`, session-scoped. It runs the current setup once (clone, settle S5/S11, record the replay outputs, `start()` to the merge gate), closes its store, and returns the folder.
- `Rig.from_template(template: Path, tmp_path: Path) -> Rig`. It copies the folder (`shutil.copytree`, keeping symlinks), opens `Services` on the copy, and saves the project record with the copy's repo path. Fixtures and the replay folder are re-pointed to the copy.

- [x] **Step 1:** Write a test showing that a copy is independent: a reply written in one copy is absent from a second copy and from the template.
- [x] **Step 2:** Move the shared setup into the template and switch the `rig` fixtures to `from_template`. Tests that need a different start, such as no recorded outputs, the stage-2 PR, or one thread without a recording, keep building their own `Rig` the slow way.
- [x] **Step 3:** Check that the checkpoint and the replay keys hold no absolute paths that would point back at the template. The replay input has no paths today, but check it.
- [x] **Step 4:** Run both files. Expected: same pass count, roughly 4 minutes saved.
- [x] **Step 5:** Review with Dan, then commit `Copy one triaged sample into each review test`.

### Task 3: Parallel runs with pytest-xdist

**Files:** Modify `pyproject.toml` (dev dependency, `addopts`).

- [x] **Step 1:** `uv add --dev pytest-xdist`. Set `addopts = "-ra -n auto --dist loadfile"`.
- [x] **Step 2:** Run the full suite three times. Expected: all pass every time, in about 2–3 minutes. Any failure that appears only in parallel gets a root cause and a fix (Review Focus 1, 4).
- [x] **Step 3:** Confirm that `-n 0` still works for debugging a single test. `-p no:xdist` needs `-o addopts=-ra` as well (`uv run pytest -p no:xdist -o addopts=-ra`), because the configured `addopts` carry xdist's own options.
- [x] **Step 4:** Review with Dan, then commit `Run the test suite in parallel`.

### Task 4: A `slow` marker for the default run

**Files:** Modify `pyproject.toml` (marker, `addopts`), the slow tests, `.github/workflows/ci.yml`, and `CONTRIBUTING`/README if either documents running the tests.

- [x] **Step 1:** Register `slow: end-to-end flows and eval suites; skipped by default, run with -m ""`. Mark the eval-suite tests and the full graph and API walks; the benchmark lists them. Add `-m "not slow and not live"` to `addopts`.
- [x] **Step 2:** CI runs `uv run pytest -m "not live"`. Note it in the PR checklist and the build-log convention: the full suite runs before every PR.
- [x] **Step 3:** Time both runs. Expected: the default run is well under 5 minutes, and the full run is unchanged in coverage.
- [x] **Step 4:** Review with Dan, then commit `Skip slow tests by default; CI runs everything`.
- [x] **Step 5:** Open the stage 2.5 PR, with before and after timings in the description.
