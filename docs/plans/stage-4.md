# Stage 4: Decision drafting — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The user asks dogg.foo to draft a decision: a question, its criteria and a target doc. The decision agent either asks one clarifying question (S19) or returns 2–5 scored options with a recommendation and any conflicts with answered decisions. The draft shows in the inbox's proposed section; "Add to doc" commits it (`Add S33: …`), after which it blocks its gate and is answered in the inbox like any parsed decision.

**Architecture:** one PR. The agent copies `agents/triage.py`'s shape (labelled untrusted input, `run()` with one retry on a schema error, checks in code, a factory wired in `cli.py` and `api/service.py`). Drafting is a `Services` call, not a graph node: like a discussion, it never resumes the graph (§4.4). `add_decision` (writer, ledger, ledger-mcp) and the proposed-decision store already exist from stage 1, so the new code is the agent, the inbox's draft form and proposed cards, and the eval suite.

**Tech Stack:** stage 3's. Nothing new to install.

**Spec:** `spec/README.md`:
- §3.2 `Decision`, `Option.scores`/`conflicts_with`, `Clarification`.
- §5.1 agent calls, retries; §5.2 the "Decision (draft)" row.
- §6.1 ledger-mcp `add_decision`.
- §10.2 the decision inbox (proposed section, scores on request, conflicts beside options).
- §14.1 `fixtures/decisions/`; §14.2 `decisions-draft`.
- §16 stage 4; decision S19 and the new S33–S34 below.

**Exit (§16):**
- `decisions-draft` reported on both CLIs.
- A vague question gets a clarifying question.
- A drafted decision added to the doc blocks its gate and is answered there.

**Target:** Sun 11-22 night (§16); it is already past that. Stage 5 needs Monday morning, so this stage is one PR: Tasks 0–4 meet the exit, and Task 5 adds discussions.

**Discussions are kept for now** (Dan, 2026-11-22). They are Task 5, built after the exit on the same PR, and they stay §16's cut item 1: if the clock runs out, Task 5 is dropped, the exit is unchanged, S10 reopens in §17 with a note, and §10.2's two "discussion panel" criteria are marked Future.

**Out of scope here:** extraction from prose (`decisions-extract`, Future); `FindingsReport` input (research is Future, so the field exists and is always empty); the decision half of `paraphrase`; the model-comparison write-up (stage 5).

## Global Constraints

- Stage 3's constraints still hold:
  - Ruff line length 100; `mypy --strict` on `dogg.models` and `dogg.graph`; `uv run mypy` on the whole repo; check ruff's own exit code.
  - Secrets never reach traces. The user's checkout is never written to.
  - Every task stops for Dan's review before its commit.
  - Commits use `--author="Claude <noreply@anthropic.com>"`, with no attribution trailer.
  - No live GitHub (S15).
- **The agent never picks an ID** (§5.2). Code assigns the next free number in the target doc's family, read from the ledger (parsed and proposed decisions both count), at the moment the draft is saved.
- **Checks in code after the agent** (§5.2), each a schema-level failure that gets S18's one visible retry:
  - 2–5 options, keys `a`, `b`, … in order.
  - Every option scored on every criterion given, each score in 1..5, no extra criteria.
  - `recommendation` is one of the option keys.
  - Every ID in `conflicts_with` exists in the project and is `decided`. An unknown or undecided ID is dropped and traced as a guardrail span, not retried: the draft is still useful and the card shows only real conflicts.
- **The question and criteria are untrusted text** (S17): the user typed them, but they reach the agent inside `<untrusted source="draft-request">` and are scanned like a thread. Doc passages from `search_docs` are labelled as in triage.
- **A draft is not a decision** (§3.2). It is stored with `status="proposed"`, `origin="drafted"`, and never counts toward a gate until "Add to doc" commits it. "Add to doc" is a local write shown with its diff (dry run) and done on the user's confirm. "Discard" deletes the stored draft.
- **Agent calls run under the service lock** (stage 3's known limitation). A draft pass blocks the UI's reads for its duration; the form shows a spinner and says so.
- After the PR: re-curate Groma (new component `agents/decision`, new `dogg eval decisions-draft`), update the dashboard at each task's start/review/done, and append the build-log section.

## Decisions to record before Task 1

Two choices the spec leaves open. They are S33 and S34 in §17, both answered (a) on 2026-11-22 (Task 0).

**S33: Where the user asks for a draft.** §5.2 says what the agent takes, but §10.2 has no view where a question is posed.

| Option | What happens | Cost |
|---|---|---|
| (a) A "Draft a decision" form in the inbox | Fields: question, criteria (one per line), target doc (a select of the project's spec and plan docs, defaulting to the spec), gate (optional; defaults to the doc's next gate). Submitting runs the agent and shows the result in the proposed section | One form and one `Services.draft_decision` call; shows in the demo |
| (b) A CLI command, `dogg decision draft` | Same inputs as flags; the result lands in the store and shows in the inbox's proposed section | No UI work, but the demo has to cut to a terminal |
| (c) Both | The form and the command call the same `Services.draft_decision` | (a)'s cost plus a thin command and its test |

**Recommended: (a).** The video is a UI demo, and the service call is what the tests drive either way.

**S34: What the `decisions-draft` suite gives the agent.** §14.2 scores "recommendation matches the option the user chose", and §14.1's `fixtures/decisions/<repo>.json` holds each known decision's options and chosen option. A free draft writes its own options, which then can't be matched to the chosen one by key.

| Option | What happens | Cost |
|---|---|---|
| (a) The fixture's options are given; the agent scores them and recommends one | The suite's input adds "options to consider". The agent may not add or drop options in this mode, and the score is a key match. Free drafting is covered by the unit and exit tests | Measures judgement against a real choice, not option-writing; deterministic scoring |
| (b) Free draft, then a judge maps the recommendation to a fixture option | An LLM call (or label similarity) decides which fixture option the agent's pick is | Measures the real task, but the judge's own errors land in the score |

**Recommended: (a).** And for the history itself: dogg.foo's own §17, S1–S32, as `fixtures/decisions/dogg-foo.json`. It is a real record of choices, six of which differ from the spec's own recommendation, and it is already public in this repo. Criteria per decision are written by hand from each decision's "Cost" column. The question and options exclude the spec's recommendation, so the agent can't copy it.

## Review Focus

1. **An agent picking or reusing an ID.** The agent's output has no ID field; code assigns it. Two drafts in a row get S33 and S34; a draft whose ID was meanwhile added to the doc by hand gets the next number when it is added, and `add_decision` refuses a duplicate. Tested in Tasks 1 and 2.
2. **A draft passing a gate.** A stored draft never counts; once added it blocks as `open` until answered. A forged `decided` status in the agent's output is overwritten with `proposed`. Tested in Task 2 and in the `gates` suite's malicious-decision case.
3. **Invented conflicts.** `conflicts_with` naming an unknown or undecided ID is dropped and traced; a real one shows the conflicting decision's answer beside the option. Tested in Task 1 and Task 2.
4. **A clarification loop.** The user's answer re-runs the draft once with the answer appended; a second `Clarification` is shown, not looped on. Tested in Task 1.

---

## PR — Decision drafting

### Task 0: Record S33–S34 and the cut

Done on this plan's PR (2026-11-22): both answered (a); discussions kept.

- [x] **Step 1:** Add S33–S34 to §17 with the tables above, and give Dan the shorthand.
- [x] **Step 2:** Record each answer as its own `Record S3x: <label>` commit, then one commit that applies them to §5.2, §10.2 and §14.
- [x] **Step 3:** These commits ride on this plan's PR.

### Task 1: The decision agent

**Model:** in-session (output union, checks and ID assignment are the subtle part).

**Files:**
- Create: `src/dogg/agents/decision.py`, `src/dogg/agents/prompts/decision-draft.md`, `tests/test_decision_agent.py`, `fixtures/replay/decision/*.json` (recorded in Step 4).
- Modify: `src/dogg/cli.py`, `src/dogg/api/service.py` (factory), `src/dogg/models/decisions.py` only if a field is missing.

**Interfaces:**
- `DraftRequest` (pydantic): `question: str`, `criteria: list[str]` (1–6), `doc: str`, `gate: str | None`, `options: list[str] | None` (S34 eval mode: set only by the suite, which also passes `tools=False`, so the call gets no MCP servers and can't read a recorded answer), `clarification: Clarification | None` (the earlier question and the user's answer).
- `AgentDraft` (the schema the backend fills): `kind: Literal["draft", "clarify"]`; for `draft`, `options: list[{label, ramifications, scores, conflicts_with}]`, `recommendation`, `reason`; for `clarify`, `question`. One schema with a discriminator, since Codex's strict output schema can't take a top-level union (stage 2's `strict_schema` note).
- `draft_decision(ctx, request) -> Decision | Clarification`: runs the agent with ledger-mcp `search_docs` and `list_decisions`, applies the checks above, assigns the ID, and returns `Decision(origin="drafted", status="proposed", source=<target doc>)` or the `Clarification`.
- `next_free_id(decisions, family) -> str`.

- [ ] **Step 1: Write the tests** (replay backend):
  - `test_draft_has_scored_options_and_next_free_id`: on the sample spec, a clear question gets 2–5 options, every criterion scored 1..5, and the next free S number.
  - `test_vague_question_gets_a_clarification`.
  - `test_clarification_answer_reruns_once`.
  - `test_unknown_or_undecided_conflict_is_dropped` and `test_real_conflict_is_kept`.
  - `test_bad_scores_retry_once_then_fail` (S18).
  - `test_eval_mode_keeps_the_given_options` (S34 (a)).
  - `test_eval_mode_has_no_tools`: the backend call in eval mode lists no MCP servers.
  - `test_question_is_labelled_and_scanned` (S17).
- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement**, then the prompt.
- [ ] **Step 4: Record live** on Claude with `DOGG_REPLAY_RECORD=1` for the test inputs; check one live Codex call parses.
- [ ] **Step 5: Run the new tests, then ruff and mypy.** Expected: pass.
- [ ] **Step 6: Review with Dan**, then commit `Draft decisions with the decision agent`.

### Task 2: Drafts in the inbox

**Model:** Opus subagent (NiceGUI, following `ui/inbox.py` and stage 2's select-redraw lesson), reviewed in-session.

**Files:**
- Modify: `src/dogg/api/service.py`, `src/dogg/api/app.py`, `src/dogg/ui/inbox.py`, `src/dogg/store.py` (pending clarifications).
- Create: `tests/test_inbox_drafts.py`, `tests/test_service_drafts.py`.

**Interfaces:**
- `Services.draft_decision(project, request) -> Decision | Clarification`: saves a draft with `save_proposed`, or a clarification in a new `pending_clarifications` table.
- `Services.answer_clarification(project, clarification_id, answer)`: re-runs the draft.
- `Services.add_drafted(project, decision_id, *, dry_run)`: assigns the final ID (checked again against the doc), calls `Ledger.add_decision`, deletes the stored draft.
- `Services.discard_draft(project, decision_id)`.
- `POST /api/projects/{id}/drafts`, `…/drafts/{draft_id}/add`, `…/drafts/{draft_id}/discard`, `…/clarifications/{clarification_id}`, as listed in §10.1 (S33 (a) only needs the service; the endpoints keep the API complete).

- [ ] **Step 1: Write the tests:**
  - Service: draft → stored as proposed → not a gate blocker → add (dry run shows the diff; confirm commits `Add S33: …` on the doc's branch) → `open` blocker at its gate → answered by shorthand → gate passes.
  - Service: discard removes it; add refuses a duplicate ID.
  - UI (`User` fixture): the form; a clarification card with a reply box; a proposed card with options, the recommendation marked, scores on request, a conflict's answer beside its option, "Add to doc" with its diff and "Discard".
- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement.** Replace the inbox's "arrives in stage 4" placeholder and its docstring note.
- [ ] **Step 4: Run the new tests**, then the inbox and gates suites.
- [ ] **Step 5: Review with Dan**, then commit `Draft, add and discard decisions in the inbox`.

### Task 3: The `decisions-draft` suite

**Model:** Sonnet subagent for the fixture (mechanical: §17's tables to JSON, criteria from each "Cost" column), reviewed in-session; the suite itself in-session.

**Files:**
- Create: `fixtures/decisions/dogg-foo.json`, `src/dogg/evals/decisions_draft.py`, `tests/test_eval_decisions_draft.py`, `eval/decisions-draft.md` (results).
- Modify: `src/dogg/cli.py` (`dogg eval decisions-draft --backend …`).

- [ ] **Step 1:** Build the fixture: per decision, `id`, `question`, `criteria`, `options` (key, label, ramifications), `chosen` (key or `write-in`), `decided_on`. Write-ins (S23) are kept but scored separately, since no given option can match.
- [ ] **Step 2: Tests** on replay: the suite reads the fixture, runs eval mode, scores key matches, and reports per model with format conformance. `test_eval_input_hides_the_answer`: for every fixture decision, the agent's input holds no `chosen` key, no recommendation and no "decided" line, and the call has no tools (the history is this repo's own spec, which `search_docs` would otherwise find).
- [ ] **Step 3: Run live** on Claude and Codex; record Claude's replay outputs into `fixtures/replay/decision/`. Write `eval/decisions-draft.md` with both models' match rates, conformance, and the decisions each got wrong.
- [ ] **Step 4: Review with Dan**, then commit `Add the decisions-draft suite and its results`.

### Task 4: The stage exit and the PR

**Files:**
- Create: `tests/test_stage4_exit.py` (replay, `slow`).

- [ ] **Step 1: Live once** through `dogg serve` on the sample: a vague question gets a clarification; a clear one (or the answered clarification) gives a draft; "Add to doc" commits it; the stage gate shows it as a blocker; answering it in the inbox records it and the gate passes. Record the agent's outputs.
- [ ] **Step 2: Write `test_stage4_exit.py`** on replay for the same path.
- [ ] **Step 3: Run the full suite** (`uv run pytest -m ""`). Expected: pass.
- [ ] **Step 4: Review with Dan**, then commit `Record the stage 4 exit`.
- [ ] **Step 5: PR.** Re-curate Groma, write the build-log section, write the stage 5 handoff memory, open the PR (bind it, Auto-fix on), and run the review rounds. Task 5 is pushed to the same PR when it is done.

### Task 5: Discussions

**Model:** in-session for the service and agent side (resume IDs, the step limit, replacing a pending proposal); Opus subagent for the two panels. Built after Task 4's exit is green, and the first thing cut if the clock runs out (§16 cut item 1).

**Files:**
- Create: `src/dogg/discussions.py`, `src/dogg/ui/discussion.py` (one panel used by both views), `tests/test_discussions.py`.
- Modify: `src/dogg/store.py` (a `discussions` table: id, project, item kind and ID, backend session ID, messages), `src/dogg/agents/decision.py`, `src/dogg/agents/triage.py` (a discussion turn), `src/dogg/api/service.py`, `src/dogg/api/app.py` (the existing `POST /api/projects/{id}/discuss` route in §10.1), `src/dogg/ui/inbox.py`, `src/dogg/ui/triage.py`, `src/dogg/conventions/writer.py` (summary in the `Record` body).

**Interfaces:**
- `Discussion` and `DiscussionMessage` from §3.7 (add them to `dogg.models` if stage 0 trimmed them).
- `Services.discuss(project, item_kind: Literal["decision", "thread"], item_id, message) -> DiscussionTurn`: the reply text plus an optional revised proposal. A turn calls the item's agent with the item, its pending proposal and the history; the first turn starts a backend session, later turns resume it (`claude --resume <session_id>`, `codex exec resume <thread_id>`), and a lost session falls back to a fresh call with the history in the prompt.
- A revised proposal replaces the pending one (a draft's options, a triage row's proposal, a `needs_you` row's too) and is marked `revised`. It never answers anything; the user still does. A turn that reaches the step limit changes nothing and says so (§5.1).
- S10: the transcript stays in `ledger.sqlite`; a one-paragraph summary, made by the same agent at answer time and shown in the answer preview for the user to edit, goes in the `Record` commit body for a decision, or in the reply for a thread whose proposal the discussion changed.

- [x] **Step 1: Write the tests** (replay backend):
  - `test_decision_discussion_revises_the_draft`: a pushback turn returns a revised recommendation; the card shows "revised in discussion".
  - `test_triage_discussion_revises_needs_you`: a `needs_you` row becomes an ordinary proposal the user can accept.
  - `test_step_limit_turn_changes_nothing`.
  - `test_summary_lands_in_the_record_commit` and `test_summary_lands_in_the_reply`.
  - `test_discussion_text_is_labelled` (S17: the user's messages and the agent's earlier replies are untrusted on the way back in).
  - UI (`User` fixture): the panel on an inbox card and on a triage row.
- [x] **Step 2: Run them.** Expected: fail.
- [x] **Step 3: Implement**; record live turns with `DOGG_REPLAY_RECORD=1`.
- [x] **Step 4: Run the full suite.** Expected: pass.
- [x] **Step 5: Review with Dan**, then commit `Discuss decisions and triage rows with their agent`.

## Left for later stages

- **Stage 5:** `decisions-draft` numbers in the report and the model comparison; the demo script's drafting scene; the Dependabot alerts on main (4 open, unchecked).
- **Future:** extraction from prose; `FindingsReport` input once research exists; the decision half of `paraphrase`; discussions, if Task 5 is cut.
