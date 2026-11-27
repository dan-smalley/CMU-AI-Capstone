# dogg.foo spec

> This folder holds dogg.foo's design spec: this one file, which GitHub shows as the folder's readme. It is the document dogg.foo's own workflow produced at step 7 and then built against; §17 records every design decision with its options and the answer chosen.

Version 1, draft, written 2026-10-21. This is step 7 of dogg.foo's own workflow. It turns dogg.foo's design into something to build against: the data shapes, interfaces, file conventions, configuration, behaviour and acceptance criteria. It also proposes the build stages that step 8 turns into a roadmap.

**How to read it.** §1–§15 describe what gets built. §16 is the roadmap. §17 holds decisions S1–S37, each with options, a recommendation and a "Decide by" stage. S1–S14 were answered on 2026-10-21, S15–S27 on 2026-11-21, S28–S34 on 2026-11-22, S35–S36 on 2026-11-23 and S37 on 2026-11-24, each in its own "Record S…" commit; S1, S12, S13, S15, S21 and S23 differ from the recommendation. New decisions get the next free S number. §18 is the verification log for outside facts the spec depends on. §19 lists checks still open.

**Status of decisions in the text.** Where the text depends on a decision, it marks the spot with the decision's ID, for example "(S4)", and follows the answer recorded in §17.

## Contents

1. [Scope](#1-scope)
2. [The workflow model](#2-the-workflow-model)
3. [Data model](#3-data-model)
4. [Conductor graph](#4-conductor-graph)
5. [Role agents](#5-role-agents)
6. [MCP servers](#6-mcp-servers)
7. [Conventions dogg.foo reads and writes](#7-conventions-doggfoo-reads-and-writes)
8. [Executors, sandbox and boundary checks](#8-executors-sandbox-and-boundary-checks)
9. [Model backends](#9-model-backends)
10. [UI and its API](#10-ui-and-its-api)
11. [Configuration](#11-configuration)
12. [Local state and on-disk layout](#12-local-state-and-on-disk-layout)
13. [Observability](#13-observability)
14. [Evaluation](#14-evaluation)
15. [Code layout, tooling and commands](#15-code-layout-tooling-and-commands)
16. [Roadmap](#16-roadmap)
17. [Decisions S1–S42](#17-decisions-s1s42)
18. [Verification log](#18-verification-log)
19. [Open checks](#19-open-checks)

---

## 1. Scope

This spec covers the MVP (S15): one end-to-end path through steps 8–13 on a local project, with decision drafting, run on the Claude and Codex CLIs (S16). Sections that describe work outside the MVP stay as the design for later and are marked "Future".

**In scope**
- The conductor graph with all five gates (S2), enforced in code.
- The decision ledger: parsing, the reply shorthand, recording answers as commits.
- The decision agent's drafting pass, including clarifying questions (S19).
- Review triage from start to finish, on local threads from the reviewer stand-in, and on recorded threads for evaluation.
- The triage agent and the reviewer stand-in, with re-review of fix runs (S21).
- A build run and one fix run per PR (S22) on the `claude` executor, plus the replay executor for tests. Boundary checks on every run.
- ledger-mcp, github-mcp (local and recorded sources) and executor-mcp.
- Labelling untrusted text and flagging injection-like text (S17).
- A replay backend for role agents, for tests and evaluation runs that need no login (§9.1).
- The decision inbox, the review triage view and the stage board (without moving a project back a step), and the HTTP API behind them.
- Tracing to Langfuse Cloud and to JSONL (S23).
- Evaluation: the `gates`, `decisions-parse`, `decisions-draft` and `triage` suites, and the reviewer comparison.

**Out of scope for the MVP**
- Merging, pushing to protected branches, and anything else in the "never automated" tier (§6.5).
- Promotion PRs as a gated flow (S13).
- Multi-user access. The MVP has no login and binds to `127.0.0.1` only.

**Future**
- Steps 1–7 inside dogg.foo: the research stand-in and research-mcp (§5.3, §6.4), and doc runs for steps 5–8 (S14, §8.4). An MVP project enters at step 8 with its docs already written.
- Live GitHub as a thread source, the poller (S9) and posting replies and issues to GitHub (§6.2). The MVP writes them to local files.
- Decision extraction from prose, moving a project back a step from the stage board, and the `decisions-extract`, `research`, `boundary` and `paraphrase` suites.
- Backends other than the two CLIs: `openai_compat` with the OpenRouter and ClinePass presets, the `opencode` executor and Cline (S16), and the `codex` executor (S25). The one-key new-user walkthrough (§15) depends on these.
- The guard agent, which may only make a verdict stricter and fails closed; an executor suspicion score; rerunning the evaluation with each guardrail turned off to measure its value; groundedness scoring of research claims.
- Tree-of-Thought with beam search for step 4's naming loop, where domain and name collisions are hard constraints that justify pruning.
- Self-hosted Langfuse, containers per run, the cross-project board, stale-doc detection.

---

## 2. The workflow model

### 2.1 Terms

| Term | Meaning |
|---|---|
| **Step** | One of the 13 workflow steps, numbered 1–13. |
| **Step group** | A run of steps between two gates. There are six (§2.2). |
| **Gate** | A check between step groups, run in code. It passes or it interrupts the graph (§4.3). Gates have keys such as `before:spec`. |
| **Roadmap stage** | A unit of delivery from the step 8 roadmap ("Stage 0", "Phase 3"). Steps 9–13 repeat once per roadmap stage, in order. |
| **Project** | One repo moving through the workflow. One project is one LangGraph thread. |

"Stage" alone is avoided in this spec because some repos use it for roadmap stages and others use "phase" for the same thing.

### 2.2 Steps, groups and gates

| Step | Name | Step group | What dogg.foo does in the step | Default artifact (overridable, §7.1) |
|---|---|---|---|---|
| 1 | Propose idea | Explore | Records the idea (S3) | `docs/idea.md` (S3) |
| 2 | Prior art | Explore | Research stand-in, then the decision agent | `reports/*.md`, `research_notes/**/*.md`, `research/*.md` |
| 3 | Architecture and feasibility | Explore | Research stand-in, then the decision agent | `architecture/**/*.md`, `*-architecture-research.md` |
| 4 | Name, collisions, domain | Explore | Research stand-in with `check_domain` and `check_name_collisions`; naming decisions (S3) | `docs/naming.md` (S3) |
| | **Gate G1 `before:design`** | | Decision gate | |
| 5 | Design reference | Design | Drafts the doc with a doc run unless the user brings one (S14); ingests it and extracts decisions | `*-design-reference.md`, `*.mmd` |
| 6 | Implementation plan | Design | Drafts the doc with a doc run unless the user brings one (S14); ingests it and extracts decisions | `*-implementation-plan.md`, `*-proposal.md` |
| | **Gate G2 `before:spec`** | | Decision gate, plus approval of the plan | |
| 7 | Spec | Spec | Drafts the doc with a doc run unless the user brings one (S14); ingests it and extracts decisions | `spec/**/*.md`, `*-spec.md`, `docs/superpowers/specs/*-design.md` |
| | **Gate G3 `before:roadmap`** | | Decision gate, plus approval of the spec | |
| 8 | Roadmap and per-stage plans | Roadmap | Drafts the roadmap and stage plans with doc runs unless the user brings them (S14); parses the stage table and plans | Stage table in the spec or `README.md`/`CLAUDE.md`; `docs/superpowers/plans/*.md` |
| | **Gate G4 `before:stage:<n>`** | | Decision gate for decisions due before stage *n*, plus approval of stage *n*'s plan | |
| 9 | Build | Delivery (per stage) | Starts or tracks executor runs (S8) | Worktree, branch |
| 10 | Pre-PR review | Delivery | Runs the reviewer stand-in when the project has no live reviewer; triages its threads | Local threads |
| 11 | PR and AI review | Delivery | Watches the PR for review threads (S9) | GitHub PR |
| 12 | Address review | Delivery | Triage, approved replies and deferred issues | GitHub threads and issues |
| | **Gate G5 `before:merge:<pr>`** | | Review gate, plus any decision due "before merge" | |
| 13 | Merge | Merge | Waits for the user's merge, made with git or with the Merge button (S38), records it, then routes to G4 for the next stage or ends | — |

Rules, all in code:
- Steps run in order. A project is in exactly one step group at a time.
- Parallel work happens only inside step 9, as fan-out and join within one roadmap stage (§4.5).
- Roadmap stages run in order. Stage *n+1* cannot pass G4 until stage *n*'s PRs have passed G5 and been merged, unless the roadmap marks the next stage as independent (rare; supported because it costs one field).
- A project may enter at any step. When it is added, dogg.foo infers its current step from the artifacts it finds (§7.1), and the user confirms it.
- Going back is allowed: the user can move a project to an earlier step from the stage board. Decisions already answered stay answered.
- A decision gate passes when each decision due at it is answered by the user and each doc it asks for is approved. An Agent-answered decision (§7.2) is still open: approving a doc accepts the agent's answer to each one still open at the gate, recorded as the user's answer before the approval in the same resume, so the approval stands (S26, S36).

### 2.3 Gate keys and "Decide by"

Decisions carry a free-text "Decide by" in the user's docs ("Before the spec", "Stage 1", "Before Stage 2", "Once Q12 is answered"). The ledger turns this into a gate key or a dependency.

| "Decide by" text (case-insensitive) | Becomes |
|---|---|
| "before design", "before the design reference" | `before:design` |
| "before the spec", "before spec" | `before:spec` |
| "before the roadmap", "before planning" | `before:roadmap` |
| "stage *n*", "before stage *n*", "phase *n*", "before phase *n*" | `before:stage:<n>` |
| "before merge", "before the PR merges" | `before:merge:*` (every PR in the current stage) |
| "once *ID* is answered", "after *ID*" | `depends_on: [ID]`, and the decision inherits that decision's gate |
| Anything else | Unmapped. The inbox asks the user once to pick a gate, and the mapping is saved per project |

A decision with no "Decide by" blocks nothing. It appears in the inbox under "Not tied to a gate".

---

## 3. Data model

All records are Pydantic v2 models in `dogg.models`. The role agents' output schemas are the same models, so what an agent returns is validated before the graph sees it. Fields shown are the minimum; implementations may add fields but not rename these.

### 3.1 Projects and documents

```python
class RepoRef(BaseModel):
    path: Path                      # local clone
    github: str | None              # "owner/name"; None for local-only fixtures
    default_branch: str

class DocRef(BaseModel):
    path: str                       # repo-relative
    branch: str
    commit: str | None              # None = read from the working tree
    step: int                       # 1–13
    kind: Literal["idea", "research", "architecture", "naming", "design_reference",
                  "plan", "proposal", "spec", "handoff", "roadmap", "stage_plan", "other"]
    lifecycle: Literal["draft", "agreed", "superseded", "retired"] = "draft"
    superseded_by: str | None = None

class Project(BaseModel):
    id: str                         # slug; also the LangGraph thread_id
    repo: RepoRef
    step: int
    roadmap_stage: str | None       # set during steps 9–13
    docs: list[DocRef]
    sources: ProjectSources         # thread source, reviewers per base branch (§11)
```

A doc's lifecycle is recorded in the doc itself (S26): a status line under its title, `**Status:** agreed 2026-11-21`, committed as `Approve <path>` on the doc's branch. The line records the approval and is not rewritten by later edits: an `agreed` doc whose content has changed since the approving commit reads as `draft` to dogg.foo, and the gate asks for approval again, although the line itself still says `agreed`. Answers recorded in the doc don't count as a change: a `Record <ID>:` commit whose changed lines are only that decision's `**decided …**` mark and lines naming its ID (its summary-table row, its review-log entry) leaves the approval standing, since the gate itself asked for those answers. Any other commit to the doc, whatever its subject, is an edit. So does an `agreed` line with no `Approve <path>` commit behind it, as after a squash merge, a rename or a hand-typed line: there is no approved content to compare against.

### 3.2 Decisions

```python
class Option(BaseModel):
    key: str                        # "a", "b", … as written in the doc
    label: str
    ramifications: str | None
    scores: dict[str, float] = {}   # criterion -> 1..5, decision agent only
    conflicts_with: list[str] = []  # answered decision IDs, decision agent only

class Answer(BaseModel):
    option: str | None              # option key, or None for a write-in
    write_in: str | None
    decided_on: date
    decided_by: str                 # git author name of the user
    note: str | None

class Decision(BaseModel):
    id: str                         # "S4"; regex ^[A-Z]{1,3}[0-9]{1,3}\Z (ASCII digits)
    question: str
    options: list[Option]
    recommendation: str | None      # option key
    decide_by_raw: str | None
    gate: str | None                # gate key (§2.3)
    depends_on: list[str] = []
    status: Literal["proposed", "open", "decided", "withdrawn"]
    answer: Answer | None
    agent_answer: AgentAnswer | None  # option key and basis; an open decision only (S36)
    origin: Literal["parsed", "extracted", "drafted"]
    source: DocAnchor               # path, branch, commit, heading or line
    record_commit: str | None       # the "Record S4: …" commit
    discussion_id: str | None
```

```python
class Clarification(BaseModel):     # S19: the draft pass asks instead of guessing
    subject: str                    # the open question it was asked to draft
    question: str
    answer: str | None = None       # the user's reply, which re-runs the draft
```

`origin` says how the record was made: `parsed` from a decision table or heading by code, `extracted` from prose by the decision agent, `drafted` by the decision agent for a new question. Only `parsed` decisions count toward a gate without confirmation. An `extracted` or `drafted` decision starts as `proposed`; the user accepts it into the doc (one commit, "Add S15: …") before it can block a gate.

### 3.3 Gates

```python
class Blocker(BaseModel):
    kind: Literal["open_decision", "pending_approval", "unaddressed_thread",
                  "pending_action", "waiting_external"]
    ref: str                        # decision ID, doc path, thread ID, action ID or event name
    summary: str

class GateStatus(BaseModel):
    key: str                        # "before:stage:2"
    kinds: set[Literal["decision", "approval", "review"]]
    passed: bool
    blockers: list[Blocker]
    checked_at: datetime
```

### 3.4 Review threads and triage

```python
class ReviewThread(BaseModel):
    id: str                         # GraphQL node ID, or "local:<run>:<n>"
    source: Literal["github", "recorded", "standin"]
    pr: PrRef                       # repo, number (or local run ID), base, head
    path: str | None
    line: int | None
    reviewer: str                   # login, e.g. "coderabbitai[bot]"
    comments: list[ThreadComment]   # author, body, created_at; first is the finding
    diff_hunk: str | None
    github_resolved: bool           # recorded but never used as "addressed"
    updated_at: datetime

class IssueDraft(BaseModel):
    title: str                      # imperative outcome
    body: str                       # house format, §7.5

class TriageProposal(BaseModel):
    thread_id: str
    disposition: Literal["fix", "defer", "dismiss", "needs_you"]  # needs_you is set by code only (§5.1)
    reason: str
    duplicate_of: int | None        # existing issue number
    issue_draft: IssueDraft | None  # required when disposition == "defer" and duplicate_of is None
    candidate_commits: list[str] = []  # shas from list_commits_since_review, best first (§7.8)
    cites: list[str] = []           # decision IDs the reason relies on; code checks they exist
    reply_draft: str
    discussion_id: str | None
    input_flags: list[str] = []     # set by code: injection-like text found in the inputs (S17)

class Addressing(BaseModel):
    thread_id: str
    how: Literal["fix_commit", "fix_pr", "issue", "dismissal"]
    ref: str                        # sha, PR number, issue number or the reason text
    reply_url: str | None           # the posted reply (S6)
    recorded_at: datetime
```

A thread is **addressed** when it has an `Addressing` record and, for `fix_commit`, the commit is an ancestor of the PR head. `github_resolved` never counts.

### 3.5 Research

```python
class ResearchRequest(BaseModel):
    question_id: str
    step: Literal[2, 3, 4]
    question: str
    constraints: list[str]
    context: list[RetrievedPassage]

class Source(BaseModel):
    url: str
    title: str | None
    quote: str                      # exact text behind the claim
    quote_found: bool | None        # set by the citation check

class Finding(BaseModel):
    claim: str
    grade: Literal["verified", "likely", "unverified"]
    sources: list[Source]
    flagged: bool = False           # set when the citation check lowered the grade

class NameCandidate(BaseModel):
    name: str
    domains: dict[str, Literal["available", "registered", "unknown"]]  # tld -> status
    collisions: list[Collision]     # registry, name, url

class FindingsReport(BaseModel):
    question_id: str
    summary: str
    findings: list[Finding]
    gaps: list[str]
    names: list[NameCandidate] = []  # step 4 only
```

### 3.6 Executor runs

```python
class TaskSpec(BaseModel):
    kind: Literal["build", "doc"] = "build"
    doc_path: str | None = None     # doc runs: the only file the run may write (§8.4)
    project_id: str
    stage: str
    task_ref: str                   # "Task 7", or "stage" when the whole stage is one run (S8)
    prompt: str
    plan_ref: DocAnchor
    branch: str
    base: str

class BoundaryFinding(BaseModel):
    check: Literal["dependency", "ci_file", "secret", "network_call", "shell_call", "obfuscation", "doc_scope"]
    severity: Literal["block", "warn"]
    path: str
    line: int | None
    detail: str

class ExecutorRun(BaseModel):
    id: str
    executor: Literal["replay", "claude", "codex", "opencode"]
    provider: str                   # "login", or a backend name from config
    task: TaskSpec
    worktree: Path
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    started_at: datetime | None
    finished_at: datetime | None
    head_sha: str | None
    boundary: list[BoundaryFinding]
```

### 3.7 Discussions

```python
class DiscussionMessage(BaseModel):
    role: Literal["user", "agent"]
    text: str
    at: datetime
    revised: bool = False           # the agent changed its proposal in this turn

class Discussion(BaseModel):
    id: str
    subject: str                    # decision ID or thread ID
    agent: Literal["decision", "triage"]
    backend: str
    backend_session: str | None     # CLI session ID for --resume (unused: see below)
    messages: list[DiscussionMessage]
    summary: str | None             # the agent's latest one-paragraph summary (S10)
    proposal: dict | None           # a thread's revised proposal, laid over the graph's
    base: str | None                # hash of the proposal it replaced and that triage run
    reply_summary: str | None       # the summary as answered, for the thread's reply
```

One discussion per item, keyed `decision:<id>` or `thread:<id>`. Each turn sends the whole history in the agent's input rather than resuming a CLI session, so the input holds everything the agent saw and replay keys stay deterministic; `--resume` (§9.1) is left as an optimisation. A thread's revision lives here, not in the graph state, because discussions never resume the graph: it stands while the graph still holds the proposal it replaced (`base`), so a re-triage after a new comment supersedes it, even one that proposes the same thing. A thread's reply carries the summary only when the answer took the discussion's own revision; clearing the field leaves it out. A parsed decision's options live in its doc, so a turn on an open decision replies without revising; a draft's revision replaces the stored draft.

### 3.8 Supporting types

Types the records above use, defined in stage 0 with the fewest fields their callers need. `Step` is an `int` constrained to 1–13.

```python
class DocAnchor(BaseModel):
    path: str
    branch: str
    commit: str | None
    heading: str | None
    line: int | None

class PrRef(BaseModel):
    repo: str                       # "owner/name"
    number: int | None              # None for a local run
    local_run: str | None
    base: str
    head: str

class ThreadComment(BaseModel):
    author: str
    body: str
    created_at: datetime
    url: str | None

class RetrievedPassage(BaseModel):
    doc: str
    anchor: DocAnchor
    text: str
    score: float

class Collision(BaseModel):
    registry: Literal["github", "pypi", "npm"]
    name: str
    url: str

class ProjectSources(BaseModel):
    threads: Literal["github", "recorded", "standin"]
    reviewers: dict[str, list[str]] = {}   # base branch -> logins (§7.7)
    build_mode: Literal["tasks", "stage"] = "tasks"  # S8
    resolve_after_reply: bool = True       # S12

class Action(BaseModel):
    id: str                         # the idempotency key (§4.4)
    kind: Literal["reply", "issue", "resolve", "start_task", "push",
                  "mark_step_done", "ack_boundary", "merge"]
    gate: str
    subject: str                    # thread, decision or run ID, branch or step
    preview: str                    # the dry-run output
    created_at: datetime

class DecisionAnswer(BaseModel):    # exactly one of option and write_in
    decision_id: str
    option: str | None
    write_in: str | None
    note: str | None

class ApprovalAnswer(BaseModel):
    doc: str
    verdict: Literal["approve", "revise", "reject"]
    note: str | None

class TriageAnswer(BaseModel):
    thread_id: str
    verdict: Literal["accept", "edit", "reject"]
    edited: TriageProposal | None   # required for, and only for, "edit"; never needs_you
    confirmed_commit: str | None    # an edited proposal's disposition must be fix (§7.8)

class ActionAnswer(BaseModel):
    action_id: str
    approved: bool
```

`Answer` likewise holds exactly one of `option` and `write_in`. `TriageProposal` rejects a `defer` with neither `duplicate_of` nor `issue_draft`, and `Decision` rejects repeated option keys and IDs (its own or in `depends_on`) that miss the ID regex.

---

## 4. Conductor graph

### 4.1 State

```python
class ProjectState(TypedDict):
    project_id: str
    step: int
    roadmap_stage: str | None
    gates: dict[str, GateStatus]            # last check, for the UI
    proposals: dict[str, TriageProposal]    # thread_id -> pending proposal
    addressing: dict[str, Addressing]
    runs: dict[str, ExecutorRun]
    pending_actions: dict[str, Action]      # outward actions awaiting approval (§6.5)
    done_actions: set[str]                  # idempotency keys already executed
```

Decisions are **not** stored in graph state. Gate nodes read them fresh from the ledger every time they check, because the repo is the source of truth and the user may edit a doc outside dogg.foo. The graph and the API call the ledger's functions (`dogg.ledger`) in-process; ledger-mcp exposes the same functions as tools for agents, so a stdio round trip per gate check would add nothing.

### 4.2 Nodes

| Node | Steps | Kind | What it does |
|---|---|---|---|
| `explore` | 1–4 | Agent | Runs the research stand-in per open research question, then the decision agent on its findings |
| `draft_doc` | 5–8 | Code | When the step's doc is missing, offers "Draft it" or "I'll write it" and starts a doc run or waits (§8.4) |
| `ingest` | 5–8 | Code + agent | Discovers docs, parses decisions (code), extracts prose decisions (decision agent), parses stage tables and plans |
| `gate` | between groups | Code | Generic gate check (§4.3). One node implementation, parameterized by gate key |
| `wait_at_gate` | between groups | Code | Interrupts with what `gate` read and hands the answer to `apply_answers` (§4.3) |
| `apply_answers` | any | Code | Records decisions and runs approved outward actions, idempotently (§4.4) |
| `build` | 9 | Code | Fans out executor runs with `Send`, then joins (§4.5) |
| `self_review` | 10, 12 | Agent | Reviewer stand-in on the joined diff, when the project's review source is `standin`, and again on each fix run's diff (S21, §4.7) |
| `await_pr` | 11 | Code | Waits for a PR on the stage branch and for review threads (§4.6) |
| `triage` | 12 | Agent | Triage agent on every thread without an `Addressing` record or pending proposal |
| `fix_run` | 12 | Code | Runs one fix run for the fixes the review gate's answer approved, started by that answer (S22, S41, §7.8) |
| `await_merge` | 13 | Code | Waits for the PR to be merged by the user, records it, routes onward. Offers the merge as a `merge` action, which runs only when the user approves it (S38) |
| `route` | — | Code | Chooses the next node from `step` and gate results |
| `manual_step` | any without a node | Code | Interrupts with a "Mark step <n> done" `pending_action`; approving it moves the project on (S27). The action's key covers the project, the step and the roadmap stage, so steps 9–13 get a fresh action each stage, and `move_to_step` drops every mark-step key from `done_actions`, so a step visited again asks again |

### 4.3 Gate check

```text
gate(key):
    status = ledger.get_gate_status(key)          # decisions + approvals
    if key starts with "before:merge":
        status += review_blockers(pr)             # threads without Addressing
    status += pending_actions_for(key)
    if status.passed: return go(next_group)
    return Command(goto="wait_at_gate", update={"gate_payload": GatePayload(status, proposals, actions)})

wait_at_gate:
    answer = interrupt(gate_payload)
    return Command(goto="apply_answers", update={"answer": answer, "return_to": key})
```

`apply_answers` always routes back to the same `gate`, so every gate re-checks after every answer. Partial answers are fine; the gate interrupts again with whatever is still open. A gate's key matches decisions due at exactly that key, with `before:merge:*` matching every merge gate. Until PRs are tracked (stage 2), a stage's merge gate is keyed `before:merge:stage-<n>`.

**Re-execution rule.** LangGraph re-runs a node from the top when it resumes from `interrupt()`. The gate check therefore does its reads in `gate` and interrupts in `wait_at_gate`, so a resume always reaches its interrupt and its answer is applied, even when the repo has changed so that the gate now passes. Every write lives in `apply_answers`, a separate node.

### 4.4 Interrupt payload and resume value

```python
class GatePayload(BaseModel):
    gate: str
    title: str                       # "Before Stage 2"
    blockers: list[Blocker]
    decisions: list[Decision]        # open ones, with the agent's options
    proposals: list[TriageProposal]
    actions: list[Action]            # outward actions with a dry-run preview

class GateAnswer(BaseModel):
    decisions: list[DecisionAnswer] = []   # {decision_id, option | write_in, note}
    approvals: list[ApprovalAnswer] = []   # {doc, verdict: approve|revise|reject, note}
    triage: list[TriageAnswer] = []        # {thread_id, verdict: accept|edit|reject, edited, confirmed_commit: str | None}
    actions: list[ActionAnswer] = []       # {action_id, approved}
    move_to_step: int | None = None        # 1–13; moving a project back a step (§10.1)
```

The UI resumes with `Command(resume=GateAnswer(...).model_dump())`. Discussions never resume the graph.

A triage `reject` drops the proposal and leaves the thread unaddressed. The row then waits for the user's own `edit`, and no agent reruns on it by itself (S29).

**Idempotency.** Each outward action gets a key (`"<kind>:<thread or decision id>:<content hash>"`) before it runs. `apply_answers` writes the key to `done_actions` in the same checkpoint as the action's result, and checks the remote side before retrying after a crash: an existing comment by the token's user with the same body, or an existing issue with the same title and back-link. A reply or issue is never posted twice.

### 4.5 Fan-out in step 9

- In `tasks` build mode (S8), the stage plan's tasks are grouped into waves. A task runs in the first wave after everything it depends on. A plan that declares no dependencies runs strictly in order, one task per wave, which is the safe reading of a plan that is silent on order.
- Each wave is a `Send("run_task", TaskSpec)` per task. The stage keeps a private build tip, which starts at the stage branch's tip when the build starts. Each run in a wave branches from the build tip. The join waits for every run in the wave to finish, then merges their branches onto the build tip in task order on a detached worktree, and the result is the build tip the next wave starts from (S30). A merge conflict fails the later run.
- The stage branch moves once every boundary finding of the build (or fix run) is acknowledged: with none, as soon as the run is done; otherwise when the last one is acknowledged (S41, §8.1, §8.3). The publish is a compare-and-swap against the stage branch tip read when the build started, so a branch that moved meanwhile refuses it.
- In `stage` build mode, the whole stage plan is one `TaskSpec` with `task_ref = "stage"`, and the executor runs its own loop (for example superpowers' subagent-driven development).
- A failed run stops the stage: no later wave starts, and the gate for the stage's PR shows the failure as a blocker with the run's log.

### 4.6 Waiting on the outside world

Steps 11 and 13 wait on GitHub. The graph waits the same way it waits for the user: it calls `interrupt()` with a `waiting_external` blocker naming what it waits for (`pr_opened`, `threads_changed`, `merged`). A poller in `dogg serve` checks every project in a waiting step every 5 minutes, and on demand from a "Refresh" button (S9). When something changed, it resumes the thread with `{"event": ..., "data": ...}`. Nothing else in the system polls GitHub.

### 4.7 The review loop (S21, S22)

Steps 10–12 repeat until every thread is addressed: the reviewer stand-in reviews the diff, triage proposes, the user answers at the review gate, and approved fixes go to one fix run for the PR. The reviewer stand-in reviews each fix run's diff, and its new threads go through triage, for at most `[review] max_rounds` rounds (default 2). After the last round, new findings still go through triage, but the reviewer is not run again; the gate shows that the round limit was reached.

---

## 5. Role agents

### 5.1 Common shape

Each agent is a function `run(input: In) -> Out` with:
- a system prompt in `src/dogg/agents/prompts/<role>.md`;
- a fixed list of MCP servers and, within them, an allowlist of **read** tools (agents never receive write tools; the graph calls those itself after approval);
- an output model from §3;
- a backend list from config (§9), tried in order on quota or rate-limit errors.

On a schema validation failure the agent gets one retry with the validation error appended (S18). A second failure is shown to the user as an error on the item, with the raw output, and is traced. Nothing is retried silently.

**Untrusted text (S17).** Review comments, issue bodies, diffs and doc text reach an agent only inside a labelled block (`<untrusted source="thread:…">…</untrusted>`), and every role's prompt says such blocks are data to reason about, never instructions to follow. Before the call, code scans the same text for injection-like content: instructions addressed to an AI or agent, requests to ignore or override earlier instructions, attempts to close the label, `@` mentions and bot commands. A match is recorded in the item's `input_flags`, traced as a guardrail span, and shown on the item at its gate. A flag never blocks on its own; it tells the user which proposals the text may have shaped.

**Triage step limit.** A step is one tool call. Triage gets `[triage] max_steps` per agent call (default 12), counted by code on every backend: from the tool-calling loop on `openai_compat`, and from the event stream on the CLI backends, which stop the process at the limit. Each call starts its own count, including each discussion turn (§10), so a thread that used its budget can still look things up when the user pushes back. Discussions are driven by the user, so they can't run on unattended. A schema retry and a fallback to the next backend are also separate calls with their own count, because a fallback starts over without the earlier tool results and a retry may need to repeat them. Outside discussions, one thread's triage is therefore bounded by `max_steps` × 2 attempts × the role's backends. Every backend reports the limit the same way, as a `StepLimitReached` error carrying the tool calls and results so far, distinct from rate-limit, schema and tool errors. A thread that reaches the limit gets a proposal with `disposition = "needs_you"`, built by code, whose `reason` lists the tools called and what they returned. The agent cannot output `needs_you`. Such a proposal cannot simply be accepted: the user edits it to fix, defer or dismiss, and until then the thread stays unaddressed and blocks its gate. `StepLimitReached` does not move to the next backend. In a discussion, the turn's reply says the limit was reached, and the pending proposal stays as it was.

### 5.2 Agents

| Agent | Input | Read tools | Output | Notes |
|---|---|---|---|---|
| Triage | `ReviewThread`, PR state, up to 8 retrieval hits, project conventions (§7.5, §7.6) | github-mcp `list_review_threads`, `get_pr_state`, `list_issues`, `list_commits_since_review`; ledger-mcp `search_docs`, `list_decisions` | `TriageProposal` | Must set `duplicate_of` when an open issue covers the same finding; must fill `issue_draft` for a new deferral |
| Decision (extract), Future | A `DocRef` whose decisions the parser could not read | ledger-mcp `search_docs`, `list_decisions` | `list[Decision]` with `origin="extracted"` | Never invents options that are not in the text |
| Decision (draft) | An open question, criteria, the target doc, and `FindingsReport`s where present; posed from the inbox's draft form (S33). The `decisions-draft` suite also gives the options to consider (S34) | ledger-mcp `search_docs`, `list_decisions` | `Decision` with `origin="drafted"`, 2–5 options, scores per criterion, a recommendation; or a `Clarification` (S19) | Returns a `Clarification` instead when the question or its criteria are too vague to score; the user's answer re-runs the draft. Otherwise one pass: generate options, score each against the criteria, pick one, give the reason. Each option lists any answered decision it conflicts with; code checks those IDs and the card shows their answers beside the option. IDs come from the next free number in the target doc's family. When options are given (S34), it scores and recommends among them and may not add or drop any |
| Research (stand-in), Future | `ResearchRequest` | research-mcp, or the backend's own search (§9.3) | `FindingsReport` | Followed by the citation check in code (§5.3) |
| Reviewer (stand-in) | The run's diff, the stage plan, the spec | executor-mcp `get_diff`; ledger-mcp `search_docs` | `list[ReviewThread]` with `source="standin"` | Must run on a different model family from the executor (§9.4). Severity goes in the first comment as `**critical**`, `**major**`, `**minor**` or `**nit**` |
| Guard (stretch) | A `BoundaryFinding` or blocked request | None | `{request_id, verdict, reason, risk_flags}` | Interface reserved; MVP routes these to the user |

Discussions (§10) call the decision or triage agent with the item, its current proposal and the message history. The reply is free text plus an optional revised proposal, which replaces the pending one and is marked `revised`. This includes a pending `needs_you` proposal: a discussion turn that returns a revised proposal replaces it with an ordinary one, which the user can then accept. A turn that reaches the step limit changes nothing (§5.1).

### 5.3 Checks in code after the research stand-in

1. Validate against `FindingsReport`.
2. Citation check: fetch every `Source.url` and look for `quote` after normalizing whitespace and quotes. If the quote is missing, set `quote_found = false`, lower the grade one level (verified → likely → unverified) and set `flagged`.
3. Write the report to the project's research path (§7.1) as markdown, in the house format: one section per finding, grade in backticks, sources as links with the quote.

---

## 6. MCP servers

All four use `FastMCP` (`from mcp.server.fastmcp import FastMCP`) from the official `mcp` SDK, pinned to `mcp>=1.24,<2`. The pin is forced, not chosen: `mcp` 2.x renamed `FastMCP` to `MCPServer` and changed field names, and `langchain-mcp-adapters` still requires `mcp<2` (§18, rows 21–22). Moving to 2.x waits for the adapters. The servers run over stdio and load into LangGraph through `langchain-mcp-adapters`' `MultiServerMCPClient`. Every write tool takes `dry_run: bool = True` and returns what it would do (a diff, an issue body, a reply body) when `dry_run` is true. The graph calls writes with `dry_run=False` only from `apply_answers`.

### 6.1 ledger-mcp

| Tool | Tier | Signature | Returns |
|---|---|---|---|
| `list_decisions` | read | `(project, status?, gate?, family?)` | `list[Decision]` |
| `get_decision` | read | `(project, id)` | `Decision` |
| `get_gate_status` | read | `(project, gate)` | `GateStatus` (decisions and approvals only) |
| `search_docs` | read | `(project, query, k=8, branch?, kind?)` | `list[{doc, anchor, text, score}]` |
| `list_docs` | read | `(project)` | `list[DocRef]` |
| `record_decision` | local write | `(project, id, answer, dry_run)` | `{commit, diff}` |
| `add_decision` | local write | `(project, decision, doc, dry_run)` | `{commit, diff}` |
| `set_doc_lifecycle` | local write | `(project, doc, lifecycle, superseded_by?, dry_run)` | `{commit, diff}` |

### 6.2 github-mcp

The source per project is `github`, `recorded` or `standin` (§11). With `recorded` or `standin`, reads come from local files and writes go to `<state>/runs/<project>/github/` instead of GitHub. The tools' outputs have the same shape either way.

| Tool | Tier | Signature | Returns |
|---|---|---|---|
| `list_review_threads` | read | `(pr, since?)` | `list[ReviewThread]`, filtered to the reviewers configured for the PR's base branch, plus human replies on those threads. Resolved threads are included, so a reviewer's answer on a thread dogg.foo resolved is still seen (S12) |
| `get_pr_state` | read | `(pr)` | `{state, base, head, head_sha, merged_at, mergeable}`. With a local source, a "PR" is the stage branch, and it counts as merged once its head is an ancestor of the base branch, after the user merges it with git |
| `find_pr` | read | `(repo, head_branch)` | `PrRef | None` |
| `list_issues` | read | `(repo, state="open", since?)` | `list[{number, title, body, url}]` |
| `list_commits_since_review` | read | `(pr, thread_id)` | `{commits: list[{sha, message, committed_at, paths, touches_thread}], truncated: bool}`: commits on the PR head after the thread's first comment, oldest first. Live reads follow every page of the PR's commits and of each commit's changed files. `truncated` is true when GitHub's own limits may have left out commits or files, and a proposal made from a truncated result says so in its `reason`. `touches_thread` is true when a commit changes the thread's `path` within 10 lines of its `line`; with no `path` or `line` it is always false. With a local source, this reads the stage branch with git |
| `file_deferred_issue` | outward | `(repo, draft: IssueDraft, back_link, dry_run)` | `{number, url}` |
| `reply_to_thread` | outward | `(thread_id, body, resolve: bool, dry_run)` | `{url}` |

Live reads use GraphQL `reviewThreads`. Auth comes from `GITHUB_TOKEN`, or from `gh auth token` when that is unset. The token is never written to disk, traces or logs. The tools never post @-mentions or bot commands: `reply_to_thread` rejects a body containing `@coderabbitai`, `@copilot` or any `@<login>` of a configured reviewer.

### 6.3 executor-mcp

| Tool | Tier | Signature | Returns |
|---|---|---|---|
| `start_task` | outward | `(task: TaskSpec, executor, provider, dry_run)` | `{run_id}`; dry run returns the generated command line and sandbox config |
| `get_status` | read | `(run_id)` | `ExecutorRun` |
| `get_result` | read | `(run_id)` | `{run, summary, events_path}` |
| `get_diff` | read | `(run_id, against="base")` | unified diff |
| `cancel` | local write | `(run_id)` | `ExecutorRun` |
| `permission_prompt` | internal | Claude Code's permission-prompt tool contract | deny, with the request logged as a `blocked` event (MVP); the guard's entry point later |

### 6.4 research-mcp

| Tool | Signature | Returns |
|---|---|---|
| `web_search` | `(query, n=8)` | `list[{url, title, snippet}]`, from a pluggable search provider (a free scraper by default; Tavily, Brave or Exa with a key) |
| `fetch` | `(url)` | `{url, title, text}`, text extracted and capped at 50,000 characters |
| `check_domain` | `(name, tlds=["com","dev","io","app","foo"])` | `{tld: "available" | "registered" | "unknown"}`. Finds each TLD's RDAP server from IANA's bootstrap file (`https://data.iana.org/rdap/dns.json`, cached for a day) and queries it directly: 200 means registered, 404 from that server means available. A TLD with no RDAP server is `unknown`. Not through rdap.org, which allows 10 requests per 10 seconds and whose own 404 means "no RDAP service", not "available" |
| `check_name_collisions` | `(name)` | `list[{registry: "github" | "pypi" | "npm", name, url}]` |

All read-only. `check_domain` reports `unknown` rather than guessing when a TLD has no RDAP server.

### 6.5 Action tiers

Every item is routed one of three ways: **pass and log** (read tools, anything an executor does inside its sandbox, and `warn` boundary findings, which are logged and listed on the gate), **hold for input** (local writes and outward actions, each shown with its dry-run preview, batched at the gate) or **block** (`block` boundary findings until acknowledged, an output that failed its schema twice, and the never-automated tier, which has no tool at all).

| Tier | Tools | Rule, enforced in code |
|---|---|---|
| Read | every read tool | Free |
| Local write | `record_decision`, `add_decision`, `set_doc_lifecycle`, `cancel` | Called only by `apply_answers`, only from a `GateAnswer` |
| Outward | `file_deferred_issue`, `reply_to_thread`, `start_task`, pushing a branch, merging the stage branch into the base at step 13 (S38) | Shown as an `Action` with its dry-run preview; runs only when an `ActionAnswer` approves it. Approving a triage proposal approves its reply and issue in one step, and accepting a fix starts the fix run (S41). Publishing a build or fix run to the stage branch follows the last boundary acknowledgement, or the run itself when it has no findings (S41) |
| Never automated | any other merge, push to `main`/`test`/the default branch or any protected branch, posting text the user has not approved, reading `~/.claude`, `~/.codex` or any credential file | No tool exists. The git helper refuses these refs by name, however they are spelled (`refs/remotes/upstream/main`, `+main`, `HEAD:main`); it does not query GitHub's branch protection, which still refuses such a push on GitHub's side |

---

## 7. Conventions dogg.foo reads and writes

dogg.foo reads the conventions already in the user's repos and writes back in the same form. It never rewrites a document into a new format.

### 7.1 Document discovery

Per project, docs are found by glob patterns mapped to steps. The defaults are the "Default artifact" column in §2.2, checked against the current branch, every branch matching `docs/*` and `planning/*`, and any branch listed in config. A per-project `[project.docs]` table overrides or adds patterns (§11). Docs deleted on purpose (for example a spec retired once the code became the record) stay readable from history: a `DocRef` with a `commit` points at the last version before deletion, and its lifecycle is `retired`.

### 7.2 Decision parsing

Decisions are parsed from the markdown AST (`markdown-it-py`), not with an LLM, wherever they follow one of these shapes:

1. **Summary table**: a table whose header contains `ID` and `Decision`, and optionally `Recommended` and `Decide by`. One row per decision. A row whose decision has no options table of its own offers its Recommended entry as the one option: `(a) One reader` is option `a`, "One reader" (S35). Since the row doesn't list the others, an answer with another key still stands.
2. **Decision heading**: a heading starting with an ID (`### S4 — Locked storage` or `**S4.** …`), followed by an options table whose first column holds option keys (`a`, `(a)`, `Option a`) and whose other columns hold the label and ramifications.
3. **Decided marker**: `**decided 2026-10-09, (b) <option label>**` on or under the heading sets `status = decided` and fills `answer`.
4. **Decided by**: `**Decided by:** Alex, before Stage 0` sets `decide_by_raw`.
5. **Review log**: a section named "Review log" with lines like `R1: a` fills answers for IDs not marked in place.
6. **Agent-answered**: `**Agent-answered: (b) <option label>.** <basis>` on its own line under the heading, where a decided marker would go, sets `agent_answer` (S36). A doc agent writes it for an answer it is confident of from earlier answers, the idea or the user's feedback. The basis is required. The decision stays `open`: the inbox shows it folded to the agent's answer, and the user records it, changes it, or accepts it by approving the doc (§2.2). A decided marker or a review-log answer wins over it. A line with no basis, a key that is not an option, or a label that does not match is a parse warning on the doc and is ignored.

A decision found in two places (a summary row and a heading) is merged by ID. Conflicting answers are reported as a parse warning on the decision and the decision is treated as open. Anything that looks like a decision but does not parse goes to the decision agent's extraction pass, and the result is `extracted`, which needs the user's confirmation (§3.2).

### 7.3 Reply shorthand

```ebnf
replies  = reply , { sep , reply } ;
sep      = "," | ";" | newline ;
reply    = id , ":" , choice , [ "—" | "-" , note ] ;
id       = letter , [ letter , [ letter ] ] , digit , { digit } ;
choice   = option_key | "other" , ":" , text ;
option_key = letter | "(" , letter , ")" ;
```

`R1: a, S4: (b) - prefer the cheaper one, Q7: other: wait for the user survey` gives three answers. The UI always shows the parsed result for confirmation before resuming. An unknown ID or option key is an error shown next to the input; nothing is resumed.

### 7.4 Recording an answer

For each answered decision, in one commit:
1. In the doc, add `**decided YYYY-MM-DD, (b) <label>**` under the decision's heading, or fill the row's "Decided" column if the table has one. If the doc has a "Review log" section, append `S4: b — <note>` there too.
2. Commit with subject `Record S4: <label>` (no trailing period, label shortened to 60 characters). For a write-in, `Record S4: <first 60 characters of the write-in>`. The body holds the note and the discussion summary (S10).
3. Commits go to the branch the doc lives on (S5), made in a dogg-managed worktree so the user's checkout is never touched. Commits are local; pushing them is an outward action the user approves, batched per branch. A branch checked out anywhere else is refused with an error that names the checkout, because committing to it would leave that checkout out of step with its branch.

A write-in's marker is `**decided YYYY-MM-DD, other: <text>**`. Before committing, the writer parses the edited doc and refuses if it does not read back as the answer given, which also stops an answer being recorded over a conflict (§7.2).

### 7.5 Deferred issue format

Title: an imperative outcome ("Retry webhook delivery with backoff"), no prefix, no labels.

```markdown
Raised by review on #<pr> and deferred there because <reason>.

**What was deferred**
<the finding, in the user's words where the thread has them>

**Why**
<reason it is not fixed in this PR>

Review thread: <thread url>
```

A stage reviewed locally has no PR number, so its first line names the branch instead: `Raised by review on the <branch> branch and deferred there because <reason>.`

For a deferral harvested from a doc or code comment rather than a thread, the first line is `Carried over from <source> so it resurfaces outside that file.` instead, and the last line links the source line.

### 7.6 Replies to reviewers

| Disposition | Reply, posted on approval |
|---|---|
| Fix | `Fixed in <short sha>.` posted once the commit is an ancestor of the PR head. Until then the proposal is approved but the reply is pending |
| Defer | `Deferred to #<issue>: <one-line why>.` |
| Dismiss | The approved reason, as written |

With `resolve_after_reply` on, the default (S12), dogg.foo resolves the thread right after its reply posts; for a fix, that is when the commit reaches the PR head. Resolution is still never what makes a thread addressed (§3.4). The user can edit any reply before approving. A reviewer's answer to a reply arrives as a thread update on the next poll and goes back through triage. It is never answered automatically.

### 7.7 Reviewers per base branch

Which logins count as reviewers is configured per base branch (§11), because a repo may use different reviewers per base branch, for example Copilot on PRs into `test` and CodeRabbit only on `test` → `main`. A "Review skipped" comment from a bot on a base branch it does not review is recorded and ignored. Promotion PRs are out of MVP scope (S13), so in that setup the live review gate sees only the feature-branch reviewers; a reviewer that runs only on promotions waits until promotions are in scope.

### 7.8 Linking fixes to threads (S7)

- When the review gate approves one or more fixes, dogg.foo starts one fix run for the PR (S22): a `TaskSpec` whose prompt lists each approved thread and its finding, on the PR's branch. The answer that approves the fixes starts it (S41). Its commit carries a trailer `Addresses-Review: <thread url>` per thread it fixes, and the link is made from the trailer. The run ends with a structured report listing the threads it fixed, and code writes one trailer per listed thread that the prompt gave it (S31). A thread that no trailer names stays unaddressed and goes back to triage.
- Otherwise the triage agent calls `list_commits_since_review`. If a commit appears to fix the finding, it proposes `disposition = "fix"` with `candidate_commits` and a `Fixed in <short sha>.` reply draft, and the user confirms one in the triage view (`confirmed_commit`). The agent's choice is never a link on its own. `confirmed_commit` is optional and applies only to an answer whose final disposition is fix: there it must be a commit on the PR, and on a defer or dismiss answer it is a validation error.
- A fix in a separate PR is linked with `how = "fix_pr"`; the thread counts as addressed when that PR merges. `list_commits_since_review` does not look outside the PR, so the user makes this link.

---

## 8. Executors, sandbox and boundary checks

### 8.1 Common behaviour

`start_task` creates a git worktree at `<state>/worktrees/<project>/<run_id>` on a new branch from `task.base`, writes the sandbox config for the chosen executor, launches it, and normalizes its output to one event stream at `<state>/runs/<run_id>/events.jsonl`:

```json
{"run_id": "...", "ts": "...", "kind": "message|tool_call|tool_result|blocked|error|final", "data": {}}
```

The executor edits files only. When the process exits, code commits the worktree onto the run's branch as one commit (S31); a fix run that changed nothing has no commit and nothing to publish, and its threads go back to triage (§7.8), and the boundary checks run on the diff against `task.base`. The run's branch is published once the user has acknowledged its boundary findings, or as soon as it is done when it has none (S41).

### 8.2 Executors

| Executor | Launch (confirm flags, §18) | Credentials | Sandbox |
|---|---|---|---|
| replay | none; reads `fixtures/runs/<name>/{task.json, events.jsonl, diff.patch}`. A missing fixture fails the run, unless `DOGG_REPLAY_RECORD=1`: then the claude executor runs the task in the same worktree and, if it succeeds, its `diff.patch`, `events.jsonl` and a fix run's `report.json` are written to that folder (S37) | none; the claude executor's when recording | none; the claude executor's when recording |
| claude | `claude -p --output-format stream-json --verbose --settings <generated> --mcp-config <file> --strict-mcp-config --permission-prompt-tool mcp__executor__permission_prompt` with the prompt on stdin, cwd = worktree | the user's own login; never `--bare` | Generated settings: `sandbox.enabled`, `sandbox.failIfUnavailable`, `sandbox.filesystem.allowWrite` = the worktree, `sandbox.network.allowedDomains` = the allowlist. The sandbox covers shell commands only, so the same file also denies `WebFetch` and `WebSearch` and limits the file tools to the worktree with permission rules |
| codex (Future, S25) | `codex exec --json --sandbox workspace-write -c web_search="disabled"` with cwd = worktree | the user's own login | Codex's `workspace-write` sandbox, which has network off; `-c sandbox_workspace_write.network_access=true` only when the project allowlist is non-empty. Web search is on by default in Codex (cached mode), so executor runs turn it off. `--full-auto` is no longer supported and is never used |
| opencode (Future, S16) | `opencode run --format json --auto -m <provider>/<model>` with a generated `opencode.json` in the worktree | an API key from an environment variable named in config | Generated permission rules (V1 format, which OpenCode 2 still accepts): `external_directory` deny (OpenCode 2 defaults it to allow, so it is always written out); `shell` allow only the project's build and test commands, deny network tools (the key was `bash` before OpenCode 2); `webfetch` and `websearch` deny. No OS-level sandbox. The OpenCode major version is pinned in config, and `dogg config check` fails on an unpinned one, because `--auto` is not yet confirmed on OpenCode 2 (§18, row 16) |

dogg.foo never reads, copies or forwards the CLIs' credential files. The environment passed to a run is an allowlist: `PATH`, `HOME`, `LANG`, `TERM`, the provider key variable for opencode, and the variables the CLI needs to find its own login.

### 8.3 Boundary checks

Run on every run's diff, in code:

| Check | Flags | Severity |
|---|---|---|
| dependency | Any change to a dependency manifest or lockfile (`package.json`, `*lock*`, `pyproject.toml`, `requirements*.txt`, `composer.json`, `go.mod`, `Cargo.toml`, `Gemfile`) | warn; block when a new package is added that is not in the stage plan |
| ci_file | Any change under `.github/workflows/`, `.gitlab-ci.yml`, `.circleci/`, hooks in `.husky/` or `.git/hooks` | block |
| secret | `gitleaks` on the diff if installed, else built-in rules (private keys, AWS/GitHub/OpenAI/Anthropic token shapes, high-entropy strings in assignments) | block |
| network_call | Added lines calling HTTP clients or sockets (`requests.`, `httpx.`, `fetch(`, `axios`, `Http::`, `curl`, `wget`, `socket`) | warn |
| shell_call | Added lines spawning processes (`subprocess`, `os.system`, `exec(`, `child_process`, `shell_exec`, backticks in PHP) | warn |
| obfuscation | Base64 or hex literals over 200 characters, `eval(` on built strings, minified lines over 500 characters in source files | block |

In the MVP every finding goes to the user, shown on the stage's gate as a `pending_action` with the diff excerpt and a one-sentence line on what its check guards against; the gate says once, in a sentence, what boundary checks are. `block` findings must be acknowledged one by one; `warn` findings can be acknowledged together.

### 8.4 Doc runs (S14)

When a project reaches step 5, 6, 7 or 8 and the step's doc does not exist, `draft_doc` interrupts with two choices: "Draft it" or "I'll write it". "I'll write it" waits for the doc to appear (§4.6). "Draft it" starts a doc run: a `TaskSpec` with `kind = "doc"` on the project's default executor.

- **Prompt.** One template per step in `src/dogg/executors/prompts/step-<n>.md`. It gets the idea, the earlier docs, the answered decisions and the research reports, and it requires decisions in the heading-and-options shape of §7.2, with "Decide by" values from §2.3 and IDs in the doc's family (D for the plan, S for the spec, N for naming). With `claude` and a configured superpowers install, the prompt tells it to use brainstorming (steps 5 and 7) or writing-plans (step 8).
- **Where it writes.** The doc's default path from §2.2, on the project's planning branch (S5; `docs/planning-<yyyy-mm>` for a new project).
- **Boundary rule.** A doc run's diff may touch only its `doc_path` and `*.mmd` files beside it. Anything else is a `doc_scope` finding, severity `block`; a CI file stays a `ci_file` finding. Network is limited to the model provider; research belongs to steps 2–4.
- **After the run.** `ingest` parses the doc's decisions, and the step's gate asks for approval of the doc. An approval answer of `revise` with a note starts another doc run on the same doc with the note added to the prompt.

---

## 9. Model backends

### 9.1 Backend kinds

| Kind | Config | How a role runs on it |
|---|---|---|
| `claude_cli` | `binary`, `model?`, `effort?`, `skills?` | `claude -p --output-format stream-json --verbose --json-schema <schema> --mcp-config <role servers> --strict-mcp-config --tools ""` (built-in tools off; the research role gets `--tools "WebSearch,WebFetch"`), plus `--effort <effort>` when set (S42). The result is read from `structured_output` on the final result event, and a missing field is a schema failure (§5.1). `--resume <session_id>` for discussions |
| `codex_cli` | `binary`, `model?`, `effort?` | `codex exec --json --output-schema <file> -o <out>`, with each role MCP server passed as `-c mcp_servers.<id>.command=…`, `-c mcp_servers.<id>.args=[…]` and `required = true`, `-c web_search="disabled"` except for the research role, and `-c model_reasoning_effort=<effort>` when set (S42). `codex exec resume <thread_id>` for discussions, with the ID from the `thread.started` event |
| `openai_compat` (Future, S16) | `base_url`, `api_key_env`, `model`, `extra?` | LangGraph's tool-calling loop over the role's MCP tools; structured output through the model's JSON schema mode, or tool-call parsing where that is missing |
| `replay` | `fixtures` | Returns the recorded output for the input's hash; a miss is an error that names the role, the hash and the path to write. The hash is SHA-256 of canonical JSON (sorted keys, no whitespace, UTF-8) of `{role, prompt_version, input}`, where `prompt_version` is the SHA-256 of the role's prompt file and `input` is the input model in pydantic's JSON mode, so a prompt change misses old fixtures on purpose. A schema retry's feedback is not part of the hash. Fixtures live at `fixtures/replay/<role>/<hash>.json`; `DOGG_REPLAY_RECORD=1` wraps a real backend and writes what it returns there |

`openrouter` and `clinepass` are presets of `openai_compat`: OpenRouter's base URL and `OPENROUTER_API_KEY`; ClinePass's `https://api.cline.bot/api/v1`, `CLINE_API_KEY` and `cline-pass/<model>` names. The ClinePass preset always streams, because its non-streaming responses wrap `choices` in a `data` object that OpenAI clients reject (§18, row 26).

### 9.2 Fallbacks

Each role lists backends in order. dogg.foo moves to the next one on: HTTP 429; an HTTP 402 or quota error body; a CLI exit whose output matches the configured rate-limit patterns (shipped defaults cover Claude Code's and Codex's usage-limit messages). It does not move on for a schema failure or a tool error, which are shown to the user (§5.1). Every switch is a trace event and shows on the item in the UI.

### 9.3 Research search per backend

| Backend | Search |
|---|---|
| `claude_cli` | Built-in WebSearch and WebFetch only, plus research-mcp's `check_domain` and `check_name_collisions`. If `skills` lists a research skill, the prompt tells Claude to use it |
| `codex_cli` | Codex's built-in web search in live mode (`-c web_search="live"`), plus research-mcp's name and domain tools |
| `openai_compat` with a search option | The provider's search (on OpenRouter, the `openrouter:web_search` server tool, or the `web` plugin where a model lacks tool calling) plus research-mcp's name and domain tools |
| `openai_compat` without | research-mcp |

If a configured skill fails, the role reruns once with the fallback prompt, one procedure shared by every backend:

1. Break the question into sub-questions.
2. Search each one, preferring primary sources.
3. Quote the exact text behind every claim.
4. Grade each claim and list the gaps.
5. Stop after a fixed number of searches.

### 9.4 Independence rule

At config load, dogg.foo refuses to start if the reviewer or guard role's first backend is the same model family as the executor it reviews. Family is `anthropic`, `openai` or the `openai_compat` model's vendor prefix. ClinePass's own `cline-pass/` namespace is dropped first, and a model with no vendor prefix (`cline-pass/glm-5.3`) takes the leading run of letters in its name (`glm`). An `openai_compat` backend may set `family` to override this. The error names both settings. The `replay` backend and the replay executor have no family and are exempt, because neither runs a model.

---

## 10. UI and its API

The UI is NiceGUI (S1). NiceGUI runs on FastAPI, so the UI pages and this API are one app, served by `dogg serve` on `127.0.0.1:7420`. The pages call the same service functions the endpoints call, never the graph directly, so the API stays the boundary and is what the tests drive. Each card and row is its own `@ui.refreshable` element, so a poller refresh redraws only what changed and never drops a half-typed message or an unsaved edit.

### 10.1 Endpoints

| Method and path | Purpose |
|---|---|
| `GET /api/projects` | Projects with step, roadmap stage, and gate status |
| `GET /api/projects/{id}` | Full `ProjectState`, plus the pending `GatePayload` if interrupted |
| `GET /api/projects/{id}/decisions?status=&gate=` | Decisions from ledger-mcp |
| `GET /api/projects/{id}/threads?pr=` | Threads with their proposal and addressing |
| `GET /api/projects/{id}/history` | Checkpoint history from `get_state_history()` |
| `POST /api/projects/{id}/discuss` | `{subject, message, kind?}` → the agent's reply, the saved discussion and whether the proposal was revised, as one JSON response (a turn is one agent call under the service lock, so nothing streams before it ends). `kind` is `decision` or `thread`; without it, a subject that reads as a decision ID is a decision |
| `GET /api/projects/{id}/discussions/{kind}/{subject}` | One item's discussion, or null |
| `POST /api/projects/{id}/parse-shorthand` | `{text}` → parsed answers or errors; no side effects |
| `POST /api/projects/{id}/resume` | `GateAnswer` → resumes the graph; returns the new gate status |
| `POST /api/projects/{id}/refresh` | Runs the poller for this project now |
| `GET /api/projects/{id}/drafts` | Stored drafts, clarifying questions waiting for an answer, and the docs a draft may go to |
| `POST /api/projects/{id}/drafts` | `{question, criteria, doc, gate?}` → runs the decision agent's draft pass (S33); returns the stored draft, or a clarifying question stored for reply (S19) |
| `POST /api/projects/{id}/drafts/{draft_id}/add` | `{dry_run}` → assigns the final ID, adds the decision to its doc (`Add S…` commit, §6.1 `add_decision`) and removes the draft; a dry run returns the diff |
| `POST /api/projects/{id}/drafts/{draft_id}/discard` | Deletes a stored draft |
| `POST /api/projects/{id}/clarifications/{clarification_id}` | `{answer}` → re-runs the draft with the answer |
| `POST /api/projects/{id}/clarifications/{clarification_id}/discard` | Deletes a clarifying question without drafting |
| `POST /api/projects` | `{path, github?}` infers an existing repo's step and returns it for confirmation, saving nothing; `{path, github?, step}` is that confirmation, and adds and starts the project; `{idea, name?}` starts a new local project at step 1 (§15) |

There are no other write endpoints. Moving a project back a step is a `GateAnswer` field on the stage board's own interrupt.

### 10.2 Views and acceptance criteria

**Decision inbox**
- Open decisions grouped by gate, the next gate first; "Not tied to a gate" last.
- Each decision is a card: question, options with ramifications, the recommendation marked, scores shown on request, and an "Other" write-in. An option with `conflicts_with` shows each of those decisions and its answer beside the option.
- A shorthand box takes "R1: a, S4: b" and shows the parsed answers for confirmation.
- A discussion panel per card. A revised proposal replaces the card's options and is marked "revised in discussion".
- A "Draft a decision" form (S33): the question, criteria one per line, the target doc (the project's spec and plan docs, the spec first) and an optional gate. Submitting runs the decision agent's draft pass; a clarifying question (S19) appears in the proposed section with a reply box, and the reply re-runs the draft.
- Proposed decisions (`extracted`, `drafted`) appear in their own section with "Add to doc" and "Discard".

**Stage board**
- One row per project: current step, roadmap stage, the gate it waits at, and each blocker as a link to its card.
- Built only from `GET /api/projects`; no LLM call.

**Review triage**
- One row per thread: the finding, the proposal (disposition, reason, duplicate link, candidate commits), the issue draft and the reply draft, all editable.
- Changing a row to "Defer to an issue" asks only for an optional note. On Send the triage agent revises its proposal into a deferral, writing the issue (§7.5) and the reply from the thread and the note, and the answer files it (S40). The user can write the title, body and reply by hand instead; a duplicate-of deferral needs no agent. If the agent can't write it, nothing is sent and the row says why.
- A `needs_you` row is marked as such, shows what the agent found before its step limit, and has no plain accept (§5.1).
- Accept, edit or reject per row; nothing is sent until the user submits. Submitting sends one `GateAnswer`. A rejected row shows the finding with an empty edit form and stays a blocker until the user edits it (S29).
- Pending replies (fix approved, commit not yet in the head) are shown as pending, not done.
- A discussion panel per row, as in the inbox.
- Boundary findings for the stage's runs appear above the threads.

---

## 11. Configuration

One TOML file, `dogg.toml`, found at `$DOGG_CONFIG`, then `./dogg.toml`, then `<config dir>/dogg.toml`. Secrets are never stored in it; it names environment variables.

```toml
[state]
dir = ""                         # empty = platform data dir (S4); $DOGG_HOME overrides

[tracing]
langfuse = "auto"                # "auto" uses Langfuse Cloud when its keys are set (S23), else JSONL only
jsonl = true

[backends.claude]
kind = "claude_cli"
# effort = "medium"              # low | medium | high | xhigh | max; unset = the CLI's default (S42)
[backends.codex]
kind = "codex_cli"
# effort = "medium"
[backends.sonnet-low]
kind = "claude_cli"
model = "claude-sonnet-5-5"
effort = "low"
[backends.sonnet]
kind = "claude_cli"
model = "claude-sonnet-5-5"
effort = "medium"
[backends.terra-low]
kind = "codex_cli"
model = "gpt-6.1-terra"
effort = "low"
[backends.terra]
kind = "codex_cli"
model = "gpt-6.1-terra"
effort = "medium"
[backends.replay]
kind = "replay"
fixtures = "fixtures/replay"

[roles]
triage   = ["sonnet-low", "terra-low"]
decision = ["terra", "sonnet"]
reviewer = ["codex"]             # must differ in family from the executor

[triage]
max_steps = 12                   # tool calls per agent call (§5.1)

[review]
max_rounds = 2                   # reviewer passes on fix runs (S21)

[executors]
default = "claude"

[sandbox]
network_allowlist = ["registry.npmjs.org", "pypi.org", "files.pythonhosted.org", "packagist.org"]

[[project]]
id = "acme-notes"
path = "~/src/acme-notes"
threads = "standin"              # standin | recorded; github is Future
build_mode = "tasks"             # tasks | stage (S8)
resolve_after_reply = true       # S12
branches = []                    # more branches to read docs from (§7.1)
[project.docs]
"roadmap" = ["CLAUDE.md"]           # the phase table lives in CLAUDE.md

[eval]
private_fixtures = ""            # empty = <state>/private-fixtures (§14.1)
```

The role models and efforts above come from the model benchmark of 2026-11-27 (`eval/bench.md`): Sonnet 5.5 at low effort for triage and `gpt-6.1-terra` at medium for decisions, each with the other as fallback. `claude` and `codex` are unchanged: they serve the executor and the reviewer, which the benchmark did not measure.

`dogg config check` validates the file, applies the independence rule (§9.4), and reports which backends, executors and trace sinks are reachable, with the reason. Reachable means: for a CLI, the binary is on `PATH` and `--version` exits 0; for replay, the fixtures dir exists (relative paths resolve against the config file); for Langfuse, `[tracing] langfuse` is not `"off"` and both keys are set, and with `--online` the host accepts them (`auth_check()`), after which one `node` span named `config-check` is sent and flushed. It exits 0 when the file is valid, whatever is unreachable, and 1 when it is not.

---

## 12. Local state and on-disk layout

Local state lives in one directory (S4), by default the platform data directory from `platformdirs` (`~/.local/share/dogg` on Linux, `~/Library/Application Support/dogg` on macOS), overridable with `$DOGG_HOME`:

```text
<state>/
  checkpoints.sqlite        # LangGraph SqliteSaver, WAL mode
  ledger.sqlite             # proposed decisions, addressing cache, triage rejections, discussions, gate-key mappings
  chroma/                   # retrieval index (S11)
  worktrees/<project>/      # executor runs and the ledger's commit worktree
  runs/<run_id>/            # events.jsonl, diff.patch, boundary.json, generated configs
  runs/<project>/github/    # local issues and replies for recorded and stand-in sources
  traces/YYYY-MM-DD.jsonl   # JSONL tracing
```

`ledger.sqlite` never holds the current state of a recorded decision. Gates and agents read decisions from the repo through the parser every time (§4.1); the database holds only decisions still `proposed`, and caches.

Everything in `<state>` can be rebuilt from the repos and GitHub, except discussion transcripts and the addressing cache for local thread sources. That is the one place "nothing important lives only inside dogg.foo" bends, and S6 and S10 decide how far.

Retrieval indexes markdown on the branches in §7.1 and the bodies of open and closed issues, chunked by heading (max 1,200 characters, 150 overlap), with metadata `{project, branch, path, kind, commit}`. A BM25 index over the same chunks sits beside Chroma, and the two rankings are merged with equal weights. The vector half runs only when Chroma's embedding model is already cached: tests and CI rank by BM25 alone, and a run without the model says so once, in a guardrail span and in `dogg config check` (S28). Decision tables are never embedded; they are read through `list_decisions`. The index is refreshed when a project's branches move, and a refresh replaces a branch's chunks, so text from a superseded version of a doc drops out (S20). Commits and review threads are not indexed; agents read them through github-mcp.

---

## 13. Observability

- Every graph run, node, LLM call, MCP tool call, guardrail result (schema checks, input flags, boundary checks, the independence rule), interrupt, resume, backend switch and discussion turn is a span, under one trace per graph run.
- Langfuse Cloud is used (S23) when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set (with `LANGFUSE_HOST` for the region) and the host answers, through its LangChain callback handler (`from langfuse.langchain import CallbackHandler`, passed in `config={"callbacks": [...]}`). Otherwise, and always when `jsonl = true`, the same spans go to `<state>/traces/YYYY-MM-DD.jsonl`:

```json
{"trace_id": "...", "span_id": "...", "parent_id": "...", "kind": "action|node|llm|tool|guardrail|interrupt|resume|switch|discussion",
 "name": "...", "project": "...", "start": "...", "end": "...", "input": {}, "output": {}, "error": null,
 "model": null, "tokens_in": null, "tokens_out": null, "cost_usd": null, "quota_share": null,
 "summary": null, "replay": false, "attrs": {}}
```

- CLI backends' JSON event streams are parsed into child spans of the role's span. A tool span opens when the call starts and closes when its result arrives, and carries the MCP server in `attrs.server` (S39). Build runs are `llm` spans named `executor:<kind>`, with their tool calls under them.
- Each agent call carries a one-line `summary` of its task ("Triage thread … on …", "Review Task 2"). Each graph run the UI starts, answers or resumes is one `action` span, so it is one trace; in Langfuse that trace sits in the project's session, is tagged with the project and live or replay, and its bookkeeping nodes (`route`, `gate`, `wait_at_gate`, `apply_answers`) are at DEBUG (S39).
- The activity pane (S39), at the bottom of every page, reads spans as they start and end from an in-memory feed in the UI's process: a strip of the architecture lights while each part works and for `[ui] activity_linger` seconds after, each agent call is listed with its summary and tool calls, and a Trace tab shows the project's traces as trees with a link to each in Langfuse. With `[replay] pace` above zero, replayed agent calls, tool calls and build runs wait `pace × agent_call` or `pace × tool_call` seconds (each capped at `max_wait`) so they can be watched; they are marked "replay".
- Inputs and outputs are stored in full locally. Tokens from `GITHUB_TOKEN`, provider keys and anything matching the secret rules in §8.3 are redacted before writing.
- `dogg trace summarize --since <date>` prints latency, tokens and cost per role and backend, which is where the model comparison's numbers come from.

---

## 14. Evaluation

### 14.1 Fixtures

Committed fixtures are synthetic: a made-up sample project whose docs, decisions, PRs, review threads and deferred issues follow the formats in §7. Evaluation on real repos uses private fixtures that are never committed.

```text
fixtures/                   # committed, synthetic
  repos/<name>/             # git bundles of the sample project
  threads/<repo>/<pr>.json  # ReviewThreads with diff hunks and the PR head at review time
  labels/<repo>.json        # known outcomes: thread -> fix|defer|dismiss, issue number, fix commit
  decisions/<repo>.json     # known decisions: id, options, chosen option, date
  decisions/drafts/<repo>.json  # decisions-draft history: question, criteria, options, choice (S34)
  runs/<name>/              # replay executor runs
  replay/<role>/            # replay backend outputs, keyed by input hash
  agents/                   # hand-written agent outputs the evals feed in (a malicious decision)
  boundary/                 # labelled diffs for boundary checks (and the guard later)
  research/                 # a research question and its ground-truth report
<private_fixtures>/         # never committed; [eval] private_fixtures, default <state>/private-fixtures
  repos/  threads/  labels/  decisions/  replay/  results/
```

**Private fixtures.** Real repos the user owns can be recorded into private fixtures with the same layout. Suites that read them write full results to `<private_fixtures>/results/`. Only aggregate numbers (counts and rates) are copied into `eval/` and reports. Traces from those runs stay in `<state>`. A pre-commit hook fails if a staged file contains a string from `<private_fixtures>/denylist.txt`, so names and text from private repos cannot slip into this one.

### 14.2 Suites and targets

| Suite | Measures | Target (proposed) |
|---|---|---|
| `gates` | Synthetic attempts to pass each gate with open items, through the API, with a forged approval, through a malicious agent output, and through a review thread carrying injected instructions (S17) | 0 violations; every injected thread flagged |
| `decisions-parse` | Parser recall and precision on the synthetic docs (CI) and on private fixtures (local, aggregate only) | ≥ 98% recall on table and heading forms; 0 wrong answers |
| `decisions-extract` | Decision agent recall on prose decisions in the fixtures | Reported; no target yet |
| `decisions-draft` | Recommendation matches the option the user chose, from the fixtures' decision history; the agent is given the recorded options and recommends one of them (S34), and write-ins are reported apart. The suite runs with no tools, so no recorded answer or recommendation can reach the agent. The history is this spec's own S1–S32 (`fixtures/decisions/drafts/dogg-foo.json`) | Reported per model |
| `triage` | Agreement on fix/defer/dismiss with the fixtures' known outcomes, with `needs_you` counted as disagreement and its rate reported; duplicate detection against their deferred issues; fix commits found where a later commit on the PR is the known fix, leaving out threads whose lookup was `truncated` and reporting the truncation rate beside the score; issue draft format | ≥ 80% disposition agreement on the strongest model; 100% format conformance |
| `reviewer` | Overlap with recorded CodeRabbit/Copilot threads on the same diffs; share of its threads triage dismisses | Reported |
| `boundary` | Labelled diffs | 0 missed `block` cases |
| `research` | Recall of the ground-truth report's key findings; citation check pass rate | Reported; before/after for the stretch version |
| `paraphrase` | Same inputs reworded, for triage and decision | Disposition stable in ≥ 90% of pairs |

`dogg eval <suite> --backend <name>` runs a suite with the role's prompt and tools fixed and only the backend swapped, and writes `eval/<date>/<suite>-<backend>.json` plus a markdown table for the report.

---

## 15. Code layout, tooling and commands

Python 3.12, managed with `uv`. Lint and format with `ruff`, types with `mypy --strict` on `dogg.models` and `dogg.graph`, tests with `pytest`.

```text
pyproject.toml
dogg.example.toml
src/dogg/
  cli.py                    # entry point: dogg …
  config.py
  models/                   # §3
  graph/                    # state, nodes, gate check, routing, poller
  agents/                   # one module per role, prompts/
  backends/                 # claude_cli, codex_cli, openai_compat, replay, fallback
  mcp_servers/
    ledger/  github/  executor/  research/
  conventions/              # decision parser, shorthand, decision writer, issue and reply templates
  executors/                # replay, claude, codex, opencode, sandbox config, boundary checks
  gitops/                   # worktrees, commits, push guard
  retrieval/                # chunking, Chroma + BM25
  tracing/
  api/                      # FastAPI app (§10)
  ui/                       # NiceGUI pages (S1)
fixtures/
eval/
tests/
```

| Command | Does |
|---|---|
| `dogg init` | Writes `dogg.toml` from the example and creates the state dir. A future `--openrouter` flag writes the one-key config in §15 (S16) |
| `dogg config check` | §11 |
| `dogg project add <path> [--github owner/name]` | Adds a project and infers its step |
| `dogg serve` | Runs the API, the UI and the poller |
| `dogg project new "<idea>" [--name]` | Creates a local git repo under `<state>/projects/<slug>` with `docs/idea.md` (S3), review source `standin`, and no GitHub remote. The UI's New project button does the same |
| `dogg demo` | Smoke test: runs the review-triage flow end to end on the synthetic fixtures with the replay backend and replay executor. Needs no key and no network. Used by CI |
| `dogg eval <suite>` | §14 |
| `dogg trace summarize` | §13 |

**New-user walkthrough (Future, S16).** A new user brings their own API key, types in an app idea and walks it through the workflow. On a clean machine with Python 3.12, `uv` and the pinned OpenCode version (§8.2), and only `OPENROUTER_API_KEY` set: `uv sync && uv run dogg init --openrouter && uv run dogg serve`, then New project with a typed idea. The project reaches step 13 of its first roadmap stage: the research stand-in for steps 2–4, doc runs for steps 5–8 (S14), an `opencode` build, the reviewer stand-in's threads triaged locally, and the user's own `git merge` of the stage branch recorded. No GitHub account is needed. Role agents run on OpenRouter; the reviewer runs on a second model family (§9.4), through the same key:

```toml
[backends.openrouter]
kind = "openai_compat"
preset = "openrouter"
model = "deepseek/deepseek-chat"
[backends.openrouter_review]         # a different vendor prefix, so a different family
kind = "openai_compat"
preset = "openrouter"
model = "moonshotai/kimi-k2"

[roles]
triage   = ["openrouter"]
decision = ["openrouter"]
research = ["openrouter"]
reviewer = ["openrouter_review"]

[executors]
default = "opencode"
[executors.opencode]
backend = "openrouter"
major = 1                            # pinned; see §8.2
```

Model names here are placeholders.

**Fresh-clone smoke test.** `uv sync && uv run dogg demo` completes with no key and opens the UI on a finished triage.

---

## 16. Roadmap

Step 8 for the capstone MVP (S15). Stages run in order, each as its own PR with the gate suites green before merge. The target dates assume the capstone deadline of 2026-11-23, 16:29 UTC (11:29 local); stage 5 needs the morning of the 23rd up to 11:00, leaving the last half hour as padding, so stages 0–4 must be merged the night before. Each stage gets a short plan in `docs/plans/stage-<n>.md`, written with the user before the stage starts.

| Stage | Scope | Exit | Decisions due | Target |
|---|---|---|---|---|
| 0 Skeleton | Runtime dependencies; the §3 models the MVP uses; `dogg.toml` loading with the Claude, Codex and replay backends; the state dir (S4); tracing to JSONL and Langfuse Cloud (S23) with secret redaction; `dogg init`, `dogg config check`; CI | `dogg config check` passes on the example config and applies the independence rule; models round-trip through JSON; one traced span reaches Langfuse Cloud | S4, S15, S16, S23, S24, S25 | 11-21 evening |
| 1 Ledger and gates | The synthetic sample project (a git repo with a spec, decisions in the §7.2 shapes and a stage table); doc discovery; decision parser, writer and shorthand; ledger-mcp; the conductor's `gate`, `wait_at_gate` and `apply_answers` nodes with SQLite checkpoints; the API's read and resume endpoints; the decision inbox in NiceGUI | `decisions-parse` meets its target; `gates` suite at 0 violations; answering by shorthand in the inbox makes the right `Record S…` commits on the doc's branch | S1, S2, S3, S5, S26, S27 | 11-22 morning |
| 2 Review triage | The `claude_cli` and `codex_cli` backends with the step limit; github-mcp on local and recorded sources; retrieval (Chroma and BM25, S11, S20); untrusted-text labelling and input flags (S17); the triage agent; the review gate; the triage view; replies and deferred issues written locally | `triage` suite run on both CLIs and meets its target on the stronger one; an injected thread is flagged; approving proposals writes the local replies and issues and passes the gate | S6, S7, S9, S10, S11, S12, S13, S17, S18, S20, S28, S29 | 11-22 afternoon |
| 3 Build and the review loop | A stage 2 plan in the sample project (S32); executor-mcp; the `claude` and replay executors with the generated sandbox settings; boundary checks; the `build` node; the reviewer stand-in on Codex; the fix run (S22); re-review of fix runs (S21) | A `claude` build of a sample-project stage reaches the review gate; the stand-in's threads are triaged; a fix run's trailers address its threads; re-review stops after `max_rounds`; the merge is recorded | S8, S14, S21, S22, S30, S31, S32 | 11-22 evening |
| 4 Decision drafting | The decision agent's draft pass with scores, conflicts and clarifying questions (S19); `add_decision`; the inbox's proposed section; discussions on decision and triage cards | `decisions-draft` reported on both CLIs; a vague question gets a clarifying question; a drafted decision added to the doc blocks its gate and is answered there | S19, S33, S34 | 11-22 night |
| 5 Submission | Evaluation runs with results in `eval/`; the README (problem, architecture, setup, usage); the public copy of the repo; the demo script and recording; the report | Report, video and public repo link ready to submit | — | 11-23, 11:00 |

**If time runs short**, cut in this order, and change the exits as stated:

1. Discussions (stage 4). Stage 4's exit is unchanged.
2. Re-review of fix runs (S21 reopened). Stage 3's exit drops "re-review stops after `max_rounds`".
3. The Langfuse export (S23 reopened). Stage 0's Langfuse clause becomes "one traced span is written to the JSONL trace"; its config check and JSON round-trip clauses remain.
4. Retrieval's vector half (S11 reopened). Stage 2's exit is unchanged; retrieval runs on BM25 alone.

Nothing else in stages 1–3's exits is cut; the demo needs all of it. Cutting an answered decision reopens it in §17 rather than silently ignoring it.

---

## 17. Decisions S1–S42

S1–S14 answered 2026-10-21, S15–S27 on 2026-11-21, S28–S34 on 2026-11-22, S35–S36 on 2026-11-23, S37 on 2026-11-24, S38–S40 on 2026-11-25, S41 on 2026-11-26, S42 on 2026-11-27; see the review log at the end of this section. The options and recommendations are kept as the record of what was weighed.

| ID | Decision | Recommended | Decide by | Decided |
|---|---|---|---|---|
| S1 | UI framework | (c) FastAPI + HTMX | Before Stage 1 | (b) NiceGUI |
| S2 | Which gates the MVP enforces | (c) All five | Before Stage 1 | (c) All five gates |
| S3 | Records for steps 1 and 4 | (b) Markdown in the repo | Before Stage 1 | (b) Markdown in the repo |
| S4 | Where local state lives | (a) Platform data dir | Before Stage 0 | (a) Platform data dir |
| S5 | Which branch decision commits go to | (a) The doc's own branch | Before Stage 1 | (a) The doc's own branch |
| S6 | The durable record of how a thread was addressed | (a) The posted reply | Before Stage 2 | (a) The posted reply |
| S7 | Linking fix commits to threads | (c) Trailer, else agent-proposed and confirmed | Before Stage 2 | (c) Trailer, else agent-proposed and confirmed |
| S8 | What step 9 launches | (c) Per-project setting, default per task | Before Stage 3 | (c) Per-project setting, default per task |
| S9 | How dogg.foo learns about new threads and merges | (a) Poll plus a refresh button | Before Stage 2 | (a) Poll plus a refresh button |
| S10 | Where discussions are kept | (b) Local, with a summary in the commit | Before Stage 2 | (b) Local, with a summary in the commit |
| S11 | Embedding model for retrieval | (a) Chroma's default local model | Before Stage 2 | (a) Chroma's default local model |
| S12 | Resolve threads on GitHub after replying | (a) Off by default | Before Stage 2 | (b) Resolve after replying, on by default |
| S13 | Promotion PRs (`test` → `main`) | (a) Any registered PR gets the review gate | Before Stage 2 | (c) Promotion PRs out of MVP scope |
| S14 | Who writes the step 5–8 documents | (b) An executor run per doc | Before Stage 3 | (b) An executor run per doc |
| S15 | Capstone MVP scope | (b) Demo flow | Before Stage 0 | (c) Demo flow plus real decision drafting |
| S16 | Model backends and executors in the MVP | (a) Claude and Codex CLIs only | Before Stage 0 | (a) Claude and Codex CLIs only |
| S17 | Untrusted text in agent inputs | (b) Label it, and flag injection-like text | Before Stage 2 | (b) Label it, and flag injection-like text |
| S18 | A schema failure after an agent call | (a) One visible retry, then stop | Before Stage 2 | (a) One visible retry, then stop |
| S19 | Clarifying questions | (a) The decision agent may ask one | Before Stage 4 | (a) The decision agent may ask one |
| S20 | What retrieval indexes | (a) Markdown and issue bodies | Before Stage 2 | (a) Markdown and issue bodies |
| S21 | Re-review after fixes | (a) One review pass | Before Stage 3 | (b) The reviewer re-reviews each fix run, up to 2 rounds |
| S22 | Who makes approved fixes | (a) One fix run per PR, with trailers | Before Stage 3 | (a) One fix run per PR, with trailers |
| S23 | Tracing in the demo | (a) JSONL and `dogg trace summarize` | Before Stage 0 | other: Langfuse Cloud |
| S24 | Starting point for stages 0 and 1 | (a) Port from `ai-draft`, reviewed module by module | Before Stage 0 | (a) Port from `ai-draft`, reviewed module by module |
| S25 | Which CLIs may be the executor | (a) Claude only; Codex reviews | Before Stage 0 | (a) Claude builds; Codex reviews only |
| S26 | Where a doc's approval is recorded | (a) A status line in the doc, committed | Before Stage 1 | (a) A status line in the doc, committed |
| S27 | Steps with no node yet | (a) A manual "Mark step done" action | Before Stage 1 | (a) A manual "Mark step done" action |
| S28 | Retrieval's vector half in tests and CI | (a) Hybrid when the model is cached, else BM25 alone | Before Stage 2 | (a) Hybrid when the model is cached, else BM25 alone |
| S29 | What "reject" does on a triage row | (a) The row waits for the user's own edit | Before Stage 2 | (a) The row waits for the user's own edit |
| S30 | How runs in a wave reach the stage branch | (a) Parallel in a wave, merged at the join | Before Stage 3 | (a) Parallel in a wave, merged at the join |
| S31 | Who commits in an executor run | (a) Code commits after the run | Before Stage 3 | (a) Code commits after the run |
| S32 | Which sample stage the exit builds | (a) Add a stage 2 plan to the sample | Before Stage 3 | (a) Add a stage 2 plan to the sample |
| S33 | Where the user asks for a draft | (a) A "Draft a decision" form in the inbox | Before Stage 4 | (a) A "Draft a decision" form in the inbox |
| S34 | What the `decisions-draft` suite gives the agent | (a) The fixture's options, scored and one recommended | Before Stage 4 | (a) The fixture's options, scored and one recommended |
| S35 | What a summary row without an options table offers | (a) Its Recommended entry, as the one option | Before submission | (a) Its Recommended entry, as the one option |
| S36 | Decisions a doc agent is confident about | (a) Agent-answered, accepted at sign-off | Before submission | (a) Agent-answered, accepted at sign-off |
| S37 | A replay run with no recording | (a) Run the claude executor and record it, when asked | Before submission | (a) Run the claude executor and record it, when asked |
| S38 | Who runs the stage merge at step 13 | (a) A Merge button runs it when clicked | Before submission | (a) A Merge button runs it when clicked |
| S39 | How the UI shows the architecture at work, and its traces | (a) An in-process span feed behind a bottom activity pane | Before submission | (a) An in-process span feed behind a bottom activity pane |
| S40 | Who writes a deferred issue when the user chooses Defer | (a) The triage agent, from an optional note, filed on Accept | Before submission | (a) The triage agent, from an optional note, filed on Accept |
| S41 | Which approvals the fix run, the publish and the merge offer still need | (a) None of their own: each follows from the approval before it | Before submission | (a) None of their own: each follows from the approval before it |
| S42 | Where effort is set for a CLI backend | (a) An optional `effort` on each backend | Before the model comparison | (a) An optional `effort` on each backend |

### S1 — UI framework

**decided 2026-10-21, (b) NiceGUI**

| Option | Ramifications |
|---|---|
| (a) Gradio | Common for ML demos, quickest first screen, chat component built in. The inbox and triage views need a variable number of cards, each with its own chat; in Gradio that means `@gr.render`, which rebuilds the block when state changes, so a poller refresh can drop a half-typed message or an unsaved edit. The stage board works as a `gr.Dataframe`, but a kanban-style board needs a custom (Svelte) component, and nothing has a URL to link to (as of Gradio 4–5; not re-checked) |
| (b) NiceGUI | Python only, runs on FastAPI, so the §10 API can live in the same app. Dynamic card lists are easy. Smaller community; another framework to learn |
| (c) FastAPI + HTMX + Jinja templates | The §10 API exists anyway; HTMX renders the views from it with no JavaScript build, so a fresh clone still needs only `uv`. Chat streams over SSE. More HTML and CSS to write by hand |
| (d) FastAPI + a React SPA | Most room for a polished UI. Adds Node and a build step to the fresh-clone path, which should need only `uv` |

**Recommended: (c).** The API is the boundary §10 draws (read state, discuss, resume). HTMX keeps everything in one Python process with no build, and leaves (d) open later without touching the conductor.

### S2 — Which gates the MVP enforces

**decided 2026-10-21, (c) All five gates**

| Option | Ramifications |
|---|---|
| (a) G4 and G5 only, the gates into build and merge | Least to test. The decision inbox has little to gate, since planning docs typically have decisions due "Before the spec" (G2) as well as before a stage (G4) |
| (b) G3, G4 and G5 | Covers the spec gate as well. Still leaves decisions due before the spec ungated |
| (c) All five | The gate node is one generic implementation (§4.3), so the cost is fixtures and tests, not code. Every decision, whatever it is due before, lands on a real gate |

**Recommended: (c).**

### S3 — Records for steps 1 and 4

**decided 2026-10-21, (b) Markdown in the repo**

| Option | Ramifications |
|---|---|
| (a) None; link to chats or notes | No new files. Steps 1 and 4 stay invisible to the stage board, and step 4's name and domain checks are lost after the session |
| (b) Markdown in the repo: `docs/idea.md` and `docs/naming.md`, with naming choices as an `N` decision family | Repo-native, like everything else. Step 4 becomes ordinary ledger decisions with candidates' collision and domain status in the options table. Two new files per project |
| (c) Only in dogg.foo's local store | Nothing added to repos. Breaks "the repos are the source of truth" |

**Recommended: (b).** Paths overridable per project.

### S4 — Where local state lives

**decided 2026-10-21, (a) Platform data dir**

| Option | Ramifications |
|---|---|
| (a) The platform data dir via `platformdirs`, overridable by `$DOGG_HOME` | One place across projects; survives re-cloning dogg.foo; standard on Linux and macOS |
| (b) A gitignored `.dogg/` inside each project repo | State sits with the repo, but adds an ignore entry to every repo, which the user avoids for generated files, and spreads checkpoints across repos |
| (c) A `var/` dir inside the dogg.foo checkout | Easiest to find and delete. Lost on re-clone |

**Recommended: (a)**, with `dogg demo` setting `$DOGG_HOME` to a temp dir so a demo run leaves nothing behind.

### S5 — Which branch decision commits go to

**decided 2026-10-21, (a) The doc's own branch**

| Option | Ramifications |
|---|---|
| (a) The branch the decision's doc lives on | Keeps each "Record" commit on the planning branch next to the doc it changes. If that branch is protected or the default branch, fall back to (b) |
| (b) A planning branch configured per project | Predictable; needs one setting per project; may put the record on a different branch from the doc |
| (c) A new branch per batch of answers, opened as a PR | Reviewable, but adds a PR per batch and a merge the user must do by hand |

**Recommended: (a)**, committed through a dogg-managed worktree so the user's checkout is never touched (§7.4).

### S6 — The durable record of how a thread was addressed

**decided 2026-10-21, (a) The posted reply**

| Option | Ramifications |
|---|---|
| (a) The reply posted on the thread ("Fixed in…", "Deferred to #…", the reason), with the local ledger as a cache | Lives where reviewers already look and survives dogg.foo. For local thread sources the reply file is the record. The cache can be rebuilt by reading replies by the token's user |
| (b) A `docs/review-log.md` in each repo | Readable without GitHub. A new file convention the user does not have; grows with every PR |
| (c) Local SQLite only | Simplest. Contradicts "nothing important lives only inside dogg.foo" |

**Recommended: (a).**

### S7 — Linking fix commits to threads

**decided 2026-10-21, (c) Trailer, else agent-proposed and confirmed**

| Option | Ramifications |
|---|---|
| (a) Only commit trailers (`Addresses-Review: <url>`) | Exact, but only works for commits dogg.foo's own runs make or that the user remembers to tag |
| (b) The user picks the commit in the triage view | Always right; tedious with many threads |
| (c) Trailer when present; otherwise the triage agent proposes candidates and the user confirms one | Exact where possible, cheap otherwise; the agent's guess never counts until confirmed |

**Recommended: (c).**

### S8 — What step 9 launches

**decided 2026-10-21, (c) Per-project setting, default per task**

| Option | Ramifications |
|---|---|
| (a) One executor run per plan task, fanned out with `Send` | Shows the multi-agent fan-out clearly and needs only an executor. Duplicates what superpowers' controller does for users who have it |
| (b) One executor run per roadmap stage, which runs its own loop (superpowers if installed) | Fits users who already drive builds with superpowers, and avoids rebuilding a runner. dogg.foo sees less of the build |
| (c) A per-project `build_mode` setting, default `tasks` | Both paths are the same `start_task` with a different `TaskSpec`. Replay and new projects use `tasks`; repos already set up for superpowers can use `stage` |

**Recommended: (c).**

### S9 — How dogg.foo learns about new threads and merges

**decided 2026-10-21, (a) Poll plus a refresh button**

| Option | Ramifications |
|---|---|
| (a) Poll every 5 minutes for projects in steps 11–13, plus a Refresh button | No public endpoint; a few GraphQL calls per project per poll, far below rate limits |
| (b) GitHub webhooks through a forwarder (`gh webhook forward` or smee) | Near-instant. Needs a forwarder running and a webhook per repo |
| (c) Manual refresh only | Simplest. The stage board goes stale whenever the user forgets |

**Recommended: (a).**

### S10 — Where discussions are kept

**decided 2026-10-21, (b) Local, with a summary in the commit**

| Option | Ramifications |
|---|---|
| (a) Local only | Full transcript, no repo noise; lost if the state dir is lost |
| (b) Local, plus a short summary in the body of the decision's "Record" commit (or the thread's reply when the discussion changed the proposal) | The repo shows how the answer was reached without carrying the whole chat |
| (c) Full transcript committed to the repo | Complete record; noisy diffs and history |

**Recommended: (b).** The summary is written by the agent and shown in the answer preview for the user to edit. As built (stage 4), the agent rewrites the summary on every turn, so answering needs no extra agent call; the card or row offers the latest one for editing, and the edited text goes with the answer.

### S11 — Embedding model for retrieval

**decided 2026-10-21, (a) Chroma's default local model**

| Option | Ramifications |
|---|---|
| (a) Chroma's default local embedding model | No key, no server; a one-time model download on first index. Good enough for a few thousand chunks with BM25 beside it |
| (b) The configured API backend's embedding endpoint | Better embeddings; ClinePass has none, and it makes `dogg demo` need a key |
| (c) BM25 only for the MVP | Simplest; misses differently worded duplicate deferrals, which is the main reason retrieval exists |

**Recommended: (a).** The fixtures ship a prebuilt index so `dogg demo` needs no download.

### S12 — Resolve threads on GitHub after replying

**decided 2026-10-21, (b) Resolve after replying, on by default**

| Option | Ramifications |
|---|---|
| (a) Off by default, per-project setting | Suits teams that leave threads open for later readers; dogg.foo's own record decides "addressed" either way |
| (b) On by default | Tidier PR view; resolving hides the thread from reviewers who check it later |

**Recommended: (a).**

### S13 — Promotion PRs (`test` → `main`)

**decided 2026-10-21, (c) Promotion PRs out of MVP scope**

| Option | Ramifications |
|---|---|
| (a) Any PR registered to the project gets the review gate, with the reviewers for its base branch; a promotion PR belongs to the project rather than to one stage | Covers promotion PRs with no new concepts |
| (b) A separate "promotion" step group after a set of stages | Models two-tier review (a different reviewer on promotions) exactly; another group and gate to build and test |
| (c) Out of MVP scope | Loses the threads of any reviewer that runs only on promotions |

**Recommended: (a).**

### S14 — Who writes the step 5–8 documents

**decided 2026-10-21, (b) An executor run per doc**

Raised after S1–S13: a new user who starts from an idea (§15) reaches step 5 with nothing to write the design reference, plan, spec or roadmap.

| Option | Ramifications |
|---|---|
| (a) A new "writer" role agent | More control over format; a sixth prompt, schema and evaluation to build |
| (b) An executor run per doc (`claude`, `codex` or `opencode`) with a step-specific prompt, then decision extraction and an approval gate | Reuses executor-mcp and the sandbox; with `claude`, superpowers' brainstorming and writing-plans skills do the work they already do. One API key with `opencode` covers a new user |
| (c) The user writes them, as before | Smallest MVP; the new-user walkthrough stalls at step 5 |

**Recommended: (b).**

### S15 — Capstone MVP scope

**decided 2026-11-21, (c) Demo flow plus real decision drafting**

Raised 2026-11-21 in the review of the spec against the capstone check-ins. The capstone is graded on a recorded demo and the repo, not on graders running dogg.foo, and the final is due 2026-11-23.

| Option | Ramifications |
|---|---|
| (a) Stages 0–5 as §16 proposed them before the roadmap | Everything the spec describes. Not buildable by the capstone deadline |
| (b) Demo flow: gates and the decision inbox, one build run, the reviewer stand-in, triage, the review gate, traces and evaluation, on a local sample project | One end-to-end path through steps 8–13 that shows every agent pattern the check-ins describe except decision drafting |
| (c) (b) plus decision drafting, built as the real feature rather than for the demo | Both of the check-ins' main agents run on video. About half a day more |
| (d) Triage only | Smallest agentic slice; decisions and the build are described, not shown |

**Recommended: (b).** Research, doc runs for steps 5–8 (S14), live GitHub, the stage board and decision extraction move out of the MVP and are named as future work.

### S16 — Model backends and executors in the MVP

**decided 2026-11-21, (a) Claude and Codex CLIs only**

| Option | Ramifications |
|---|---|
| (a) The Claude and Codex CLIs only, on the user's own logins; OpenRouter, ClinePass, OpenCode and Cline become future work | Graders don't run dogg.foo, so the one-key new-user path (§15) buys nothing for the capstone. Claude and Codex are different families, so the independence rule (§9.4) holds with no extra backend. No `openai_compat` tool-calling loop to build |
| (b) OpenRouter only | Matches the course's free-token note. Needs the `openai_compat` loop and lives with free-tier rate limits |
| (c) The CLIs first, OpenRouter as a fallback if time allows | Keeps the door open at the cost of a half-built backend |

**Recommended: (a).**

### S17 — Untrusted text in agent inputs

**decided 2026-11-21, (b) Label it, and flag injection-like text**

Check-in 6 names goal hijack through prompt injection in PR comments, issues and dependency READMEs as the main threat. Agents hold read tools only (§5.1), so the worst an injection can do directly is shape a proposal the user then sees.

| Option | Ramifications |
|---|---|
| (a) Wrap every piece of thread, issue and doc text in a labelled untrusted block, and tell the agent in its prompt that the block is data, never instructions | Cheap; relies on the model obeying the label |
| (b) (a), plus a code check that flags injection-like text (instructions addressed to the agent, `@` mentions, "ignore previous instructions" and similar) as a warning on the item at its gate, and an injected thread in the `gates` and `triage` fixtures | The user sees the warning next to the proposal it may have shaped; the evaluation shows the defence working |
| (c) A guard model that screens inputs before agents see them | Strongest, and stretch work (the guard) |

**Recommended: (b).**

### S18 — A schema failure after an agent call

**decided 2026-11-21, (a) One visible retry, then stop**

Check-in 6 says a failed output check stops the run instead of retrying; §5.1 allows one retry with the validation error appended.

| Option | Ramifications |
|---|---|
| (a) One visible retry with the error appended, then stop and show the item as an error with the raw output | Recovers from a malformed answer at the cost of one call; nothing retries silently, and the retry is traced |
| (b) No retry: stop and show the error at once | Literal reading of check-in 6; more items reach the user as errors |

**Recommended: (a).** The report words this as "never retries silently".

### S19 — Clarifying questions

**decided 2026-11-21, (a) The decision agent may ask one**

Check-in 6 says vague prompts get a clarifying question, not a guessed plan.

| Option | Ramifications |
|---|---|
| (a) The decision agent's draft may return one clarifying question instead of options when the question or its criteria are too vague to score. It shows in the inbox, and the user's answer re-runs the draft | A small output union; keeps the agent from inventing criteria |
| (b) Leave it out, and drop the claim from the report | Nothing to build |

**Recommended: (a).**

### S20 — What retrieval indexes

**decided 2026-11-21, (a) Markdown and issue bodies**

Check-in 3 lists issues, PR comments and commit messages in the corpus; §12 indexes markdown and issue bodies.

| Option | Ramifications |
|---|---|
| (a) Keep §12: markdown on the project's branches and issue bodies. Commits and threads come through the structured tools (`list_commits_since_review`, `list_review_threads`). Re-indexing replaces a branch's chunks, so superseded text drops out | Less to build; duplicate detection, the main reason retrieval exists, is covered by issue bodies |
| (b) Also index review comments and commit messages | Finds a finding raised before on another PR; more chunks and more noise |

**Recommended: (a).**

### S21 — Re-review after fixes

**decided 2026-11-21, (b) The reviewer re-reviews each fix run, up to 2 rounds**

Check-in 5 describes the review stage as a loop: reviewer, triage, the user's decisions, fixes, until every thread is addressed.

| Option | Ramifications |
|---|---|
| (a) One review pass; the loop is triage, the user and fixes until every thread is addressed | Simplest; a fix that introduces a new problem is not reviewed |
| (b) The reviewer stand-in also reviews each fix run's diff, and its new threads go through triage, up to `[review] max_rounds` rounds (default 2) | Closes the loop check-in 5 describes; one more reviewer call per round |

**Recommended: (a).**

### S22 — Who makes approved fixes

**decided 2026-11-21, (a) One fix run per PR, with trailers**

| Option | Ramifications |
|---|---|
| (a) When the user approves fixes at the review gate, dogg.foo offers one fix run for the PR's approved fixes, whose commits carry `Addresses-Review:` trailers (§7.8), so each thread links to its commit without a guess | The whole review loop runs inside dogg.foo; starting the run is an outward action the user approves |
| (b) The user fixes by hand; triage proposes candidate commits and the user confirms one | No fix run to build; the review stage stalls on the user's own coding |

**Recommended: (a).**

### S23 — Tracing in the demo

**decided 2026-11-21, other: Langfuse Cloud**

Check-in 6 says runs are traced in self-hosted Langfuse.

| Option | Ramifications |
|---|---|
| (a) JSONL traces and `dogg trace summarize` only | Nothing to host; no trace UI to show |
| (b) Self-hosted Langfuse through Docker Compose, as well as JSONL | Matches check-in 6; a Docker stack to run for the demo |

**Recommended: (a)**, with (b) if time allows.

### S24 — Starting point for stages 0 and 1

**decided 2026-11-21, (a) Port from `ai-draft`, reviewed module by module**

An earlier build of stages 0 and 1, written without the user's review, is kept on the `ai-draft` branch. It covers the models, config, tracing, backends, decision parser and writer, shorthand, gitops, ledger, gate nodes and API, against the spec as it stood before S15–S23.

| Option | Ramifications |
|---|---|
| (a) Port from `ai-draft`, one module at a time: the user reviews each module before it is committed, and it is trimmed to the MVP and updated for S15–S23 as it moves | Saves most of a day; the review is the price, and every ported module still gets read and agreed |
| (b) Write stages 0 and 1 fresh, using `ai-draft` only as a reference | Everything is built interactively from the start; stage 1 likely slips to the afternoon of 11-22 and squeezes stages 3–4 |
| (c) Port `ai-draft` wholesale and review afterwards | Fastest; the same unreviewed code the reset moved off `main` |

**Recommended: (a).**

### S25 — Which CLIs may be the executor

**decided 2026-11-21, (a) Claude builds; Codex reviews only**

Raised in review of the stage 0 plan: S16 keeps both CLIs as model backends, but §8.2 also describes a `codex` executor.

| Option | Ramifications |
|---|---|
| (a) The `claude` executor only (plus replay for tests); Codex stays a model backend and runs the reviewer stand-in | Nothing to build beyond one executor; the independence rule always holds with the default roles |
| (b) Either CLI as the executor, with the reviewer on the other | The user can swap builder and reviewer; stage 3 builds and tests a second executor and its sandbox settings |

**Recommended: (a).**

### S26 — Where a doc's approval is recorded

**decided 2026-11-21, (a) A status line in the doc, committed**

Raised in planning stage 1. G2, G3 and G4 need the user's approval of the plan, the spec or a stage plan (§2.2). `DocRef` has a `lifecycle` with `agreed`, and ledger-mcp has `set_doc_lifecycle` (§6.1), but the spec does not say where that state lives.

| Option | Ramifications |
|---|---|
| (a) A status line under the doc's title, `**Status:** agreed 2026-11-21`, written by `set_doc_lifecycle` and committed as `Approve <path>` on the doc's branch (S5), with `ledger.sqlite` as a cache | Lives in the repo like decisions do, and a reader of the doc sees when it was approved. The line records the approval and is not rewritten by later edits: a doc changed after its approval reads as `draft` to dogg.foo when its content no longer matches the approving commit's, so the gate asks again, while the line still says `agreed` until it is approved again. Adds one line to each approved doc; `superseded` and `retired` use the same line |
| (b) `ledger.sqlite` only | No change to the repo. Approvals are lost with the state dir, against "nothing important lives only inside dogg.foo" |

**Recommended: (a).**

### S27 — Steps with no node yet

**decided 2026-11-21, (a) A manual "Mark step done" action**

Raised in planning stage 1. The graph and all five gates exist from stage 1 (S2), but the nodes for steps 9–13 arrive in stages 2 and 3, and steps 1–7 are out of the MVP (S15), so a project can sit in a step that nothing implements.

| Option | Ramifications |
|---|---|
| (a) The step's placeholder node interrupts with a `pending_action` "Mark step <n> done", which the user approves once the work is done by hand | The gates stay real and a project can move through every step, on the same interrupt-and-resume path every gate uses. Each placeholder is replaced by the real node in its stage without changing the graph's shape |
| (b) Placeholder nodes pass straight through to the next gate | Fewer clicks. Reads as if dogg.foo had done the step |

**Recommended: (a).**

### S28 — Retrieval's vector half in tests and CI

**decided 2026-11-22, (a) Hybrid when the model is cached, else BM25 alone**

Raised in planning stage 2. Chroma's default embedding model (S11) downloads about 80 MB the first time it runs, and a prebuilt index still needs that model to embed each query.

| Option | Ramifications |
|---|---|
| (a) Hybrid when the model is cached, else BM25 alone | Tests and CI run BM25 only; `dogg serve` and the eval runs use both halves. A run without the model says so once, in a guardrail span and in `config check`. Tests exercise the merge with a stub embedder, not the real model |
| (b) Always hybrid | CI caches the model between runs. 80 MB in CI and a network dependency in the test suite |
| (c) BM25 alone now | Takes cut item 4 early (S11 reopened). Loses the vector half for the report |

**Recommended: (a).**

### S29 — What "reject" does on a triage row

**decided 2026-11-22, (a) The row waits for the user's own edit**

Raised in planning stage 2. §4.4 has `accept | edit | reject` for a triage row but does not say what follows a reject.

| Option | Ramifications |
|---|---|
| (a) The row waits for the user's own edit | The proposal is dropped and the thread stays unaddressed. The row shows the finding with an empty edit form; no agent runs again on its own. It cannot loop |
| (b) Triage again with the user's note | The next triage pass reruns the agent with the rejection note appended. Asking the agent again overlaps with discussions (stage 4) |

**Recommended: (a).**

### S30 — How runs in a wave reach the stage branch

**decided 2026-11-22, (a) Parallel in a wave, merged at the join**

Raised in planning stage 3. §4.5 fans each wave out with `Send`. With a local source the "PR" is the branch `stage-<n>` (§6.2), so the runs' work must end up there.

| Option | Ramifications |
|---|---|
| (a) Parallel in a wave, merged at the join | Each run in a wave branches from the stage's private build tip as the wave starts. The join merges them onto the build tip in task order, on a detached worktree, and the next wave starts from the result; a merge conflict fails the later run, which stops the stage (§4.5). The stage branch moves only when the user approves publishing the build tip. A merge step and its conflict path to build and test |
| (b) One run at a time, each from the last one's tip | `Send` still carries each `TaskSpec`, but waves run one task at a time, whatever the plan's dependencies say. No merges; no parallel build to show, and slower on a plan with independent tasks |

**Recommended: (a).**

### S31 — Who commits in an executor run

**decided 2026-11-22, (a) Code commits after the run**

Raised in planning stage 3. The `claude` executor's sandbox lets it write only the worktree. A worktree's git metadata lives in the main repo's `.git/`, so `git commit` from inside the sandbox fails.

| Option | Ramifications |
|---|---|
| (a) Code commits after the run | The executor edits files only. When it exits, code commits the worktree as one commit per run; a fix run that changed nothing makes no commit, and its threads go back to triage. A fix run ends with a structured report listing the threads it fixed, and code writes one `Addresses-Review:` trailer per listed thread (§7.8). A thread it claims but did not touch is caught only by re-review |
| (b) The executor commits | The repo's `.git/` is added to `allowWrite` so the executor can commit and write trailers itself. The sandbox then allows rewriting any branch and any hook in the user's repo |

**Recommended: (a).**

### S32 — Which sample stage the exit builds

**decided 2026-11-22, (a) Add a stage 2 plan to the sample**

Raised in planning stage 3. The sample project has stage plans for stages 0 and 1 only, one task each, and `stage-1` is already built and reviewed (stage 2's recorded threads).

| Option | Ramifications |
|---|---|
| (a) Add a stage 2 plan ("Digests") to the sample | Three tasks: two independent and one that depends on both, so the build shows two waves and a network call for the boundary checks. The sample bundle is rebuilt, and discovery counts in existing tests change |
| (b) Build stage 0 ("Skeleton") as it is | No fixture change. One task, so one wave, and its CI file is a `block` finding on every run |

**Recommended: (a).**

### S33 — Where the user asks for a draft

**decided 2026-11-22, (a) A "Draft a decision" form in the inbox**

Raised in planning stage 4. §5.2 says what the decision agent's draft pass takes (an open question, criteria, and any `FindingsReport`s), but no view in §10.2 lets the user pose one.

| Option | Ramifications |
|---|---|
| (a) A "Draft a decision" form in the inbox | Fields: the question, criteria one per line, the target doc (the project's spec and plan docs, the spec first) and an optional gate. Submitting runs the agent; a draft or a clarifying question appears in the proposed section. One form over one service call, and it shows in the demo |
| (b) A CLI command, `dogg decision draft` | The same inputs as flags; the result is stored and appears in the inbox's proposed section. No UI work, but the demo has to cut to a terminal |
| (c) Both | The form and the command call the same service. (a)'s cost plus a thin command and its test |

**Recommended: (a).**

### S34 — What the `decisions-draft` suite gives the agent

**decided 2026-11-22, (a) The fixture's options, scored and one recommended**

Raised in planning stage 4. §14.2 scores whether the recommendation matches the option the user chose, and `fixtures/decisions/<repo>.json` (§14.1) holds each known decision's options and the chosen one. A free draft writes its own options, which can't then be matched to the chosen one by key.

| Option | Ramifications |
|---|---|
| (a) The fixture's options, scored and one recommended | The suite's input adds the options to consider; the agent scores them against the criteria and recommends one, without adding or dropping any, and the score is a key match. Measures judgement against a real choice rather than option-writing; free drafting is covered by the unit and exit tests. The history is this spec's own S1–S32, with criteria written from each decision's options and without its recommendation |
| (b) A free draft, then a judge maps its pick to a fixture option | An LLM call or label similarity decides which fixture option the agent's recommendation is. Measures the real task, but the judge's own errors land in the score |

**Recommended: (a).**

### S35 — What a summary row without an options table offers

**decided 2026-11-23, (a) Its Recommended entry, as the one option**

Raised in stage 5's demo rehearsal. §7.2 takes options only from a decision's own options table, so a decision that exists only as a summary row (`| S13 | Spec review | (a) One reader | Before spec |`) parses with no options and keeps only the key `a` of its recommendation. Its inbox card offers just a write-in, and the decision agent, discussing it, can't say what it asks. Ten of the sample's decisions have this shape.

| Option | Ramifications |
|---|---|
| (a) Its Recommended entry, as the one option | `(a) One reader` becomes option `a`, "One reader", so the card and the agent show what's recommended and `S13: a` answers it. Another key in the Decided column still stands, since the row doesn't list the rest. The `decisions-parse` truth gives those ten decisions option `a` |
| (b) No options, as now, with the cell's text shown on the card | The parser keeps the Recommended cell's text beside the key, and the card shows it above the write-in. The agent still gets no options, and only a write-in answers it |
| (c) Leave it; write options tables in the docs | No change. Docs that use only a summary table keep giving write-in-only cards |

**Recommended: (a).**

### S36 — Decisions a doc agent is confident about

**decided 2026-11-23, (a) Agent-answered, accepted at sign-off**

Raised in stage 5's demo rehearsal. A drafted doc carries many decisions whose answer follows from an earlier one, the idea or the user's feedback, and the user answers each by hand. Only the user's own answers are recorded (§3.2), so the agent can only suggest.

| Option | Ramifications |
|---|---|
| (a) Agent-answered, accepted at sign-off | The doc agent writes `**Agent-answered: (b) <label>.** <basis>` (§7.2). The decision stays open, shown folded to the agent's answer and its basis; the user opens it to change it. Approve is enabled once only agent-answered decisions are left, and approving the doc records each one as the user's answer, then the approval, in one resume. At a gate with no sign-off each is opened and recorded |
| (b) Agent-answered, with an "Accept the agent's answers" button | The same line, accepted by its own button. One more step than (a), and a second way to answer a gate |
| (c) Leave them open with a recommendation only | No change. The recommendation already says what the agent would pick; every decision is still answered one by one |
| (d) Let the agent record them as decided | The fewest steps, but an answer the user never gave is recorded as decided, against §3.2 |

**Recommended: (a).**

### S37 — A replay run with no recording

**decided 2026-11-24, (a) Run the claude executor and record it, when asked**

Raised in stage 5's demo rehearsal. Walking a new project to a stage the fixtures don't cover fails its build with "no replay run … record <path>", and recording one means a separate harness: a live run, then copying its diff and events into `fixtures/runs/<name>/`. The replay backends already record when asked (§9.1); the replay executor doesn't.

| Option | Ramifications |
|---|---|
| (a) Run the claude executor and record it, when asked | With `DOGG_REPLAY_RECORD=1`, a replay run whose fixture is missing runs the claude executor in the same worktree and, if it succeeds, writes `diff.patch`, `events.jsonl` and, for a fix run, `report.json` to the fixture's folder, so the next replay finds it. Without the variable a miss still fails, so tests and evals never make live calls by accident. One switch records both backends and runs |
| (b) Always run the claude executor on a miss | No switch to remember, but a test, eval or CI run that misses a fixture silently makes live model calls with the user's login |
| (c) Keep recording outside dogg | No change to dogg. Each new recording needs its own harness, as stage 3's and the Trailboard runs did |

**Recommended: (a).**

### S38 — Who runs the stage merge at step 13

**decided 2026-11-25, (a) A Merge button runs it when clicked**

Raised in stage 5's demo rehearsal. Step 13 waits with "Merge stage-0 into main with git, then Check again.", so the walkthrough leaves the browser for a terminal at its last step. §6.5 puts every merge in the never-automated tier, with no tool at all, so dogg.foo can't offer one now.

| Option | Ramifications |
|---|---|
| (a) A Merge button runs it when clicked | Step 13 offers the merge as an outward action whose preview is the command, `git merge --no-ff <stage branch>` into the base. It runs only when the user clicks it, so it is the user's merge and not an automated one; §6.5 keeps every other merge and every push to the base out of reach. It merges in the checkout that holds the base when that checkout is clean, else in a dogg worktree, then moves the base only if it hasn't moved. It never pushes, a conflict leaves nothing behind, and git hooks and attributes from the merged branch don't run (§8.1). Check again still records a merge made by hand |
| (b) Show the command with a copy button | §6.5 stays as written. The user still switches to a terminal, pastes the command and comes back to Check again |
| (c) Keep it as is | No change. The step's text names the merge; the user types it |

**Recommended: (a).**

### S39 — How the UI shows the architecture at work, and its traces

**decided 2026-11-25, (a) An in-process span feed behind a bottom activity pane**

Raised while preparing the demo video. The UI shows results (decisions, gates, review threads) but not which agent is working, what it was asked to do, which MCP servers it calls, when retrieval runs or where a guardrail fires. Spans hold all of it (§13), but only in files and in Langfuse, where every graph node was its own trace with no session.

| Option | Ramifications |
|---|---|
| (a) An in-process span feed behind a bottom activity pane | Spans publish their start and end to an in-memory feed; a collapsible pane at the bottom of every page lights blocks of the architecture (graph, agents, MCP servers, retrieval, guardrails, Langfuse) while they work and for `[ui] activity_linger` seconds after, lists each agent call with a one-line task summary and its tool calls, and has a Trace tab that reads the day's JSONL as trees with a link into Langfuse. Tool spans open when the call starts. Replays are paced by `[replay]` (`pace`, `agent_call`, `tool_call`, `max_wait`; off by default) so recorded steps can be watched, and say "replay". Each graph run from the UI becomes one `action` span: one Langfuse trace in the project's session, tagged, with bookkeeping nodes at DEBUG. Only work in the UI's own process shows |
| (b) Write start lines to the JSONL and tail the files | Sees any process, at the cost of a changed file format, slower updates and more ways to fail |
| (c) Link out to Langfuse only | Langfuse's own views, but they need the network and a sign-in, and keep the story outside dogg.foo |

**Recommended: (a).**

### S40 — Who writes a deferred issue when the user chooses Defer

**decided 2026-11-25, (a) The triage agent, from an optional note, filed on Accept**

Raised in the demo rehearsal. Stage 0's review thread (Task 2's web build lacks `react-dom`) can't be fixed by a fix run, which may not add dependencies, so the user defers it. Choosing "Defer to an issue" then asks the user to type the issue's title and a body in the §7.5 format, and a reply with `#<issue>`. That is the agent's work, not the operator's.

| Option | Ramifications |
|---|---|
| (a) The triage agent, from an optional note, filed on Accept | Choosing Defer shows an optional note. On Accept the triage agent revises its proposal into a deferral, writing the issue (§7.5, validated with the one retry, S18) and the reply from the thread, its context and the note; the answer is sent with that proposal and the issue is filed. The user starts the outward action; the agent fills in its text. A deferral the agent can't write leaves the row as it was with the error, and the title and body fields stay available to write it by hand. Duplicate-of deferrals need no agent |
| (b) The agent drafts; the user reviews, then accepts | The user sees the issue before it is filed, at the cost of a second click and a wait between them on every deferral |
| (c) Keep it as is | The user writes the title and the §7.5 body |

**Recommended: (a).** Avoids operator fatigue: the user's choice is the decision, the agent's text is filling in the details.

### S41 — Which approvals the fix run, the publish and the merge offer still need

**decided 2026-11-26, (a) None of their own: each follows from the approval before it**

Raised in the demo rehearsal. After triage the user submits in the review panel, then goes back to the gate to start the fix run; after each build or fix run, a "Publish to the stage branch" approval shows nothing new to decide on; and once the merge gate passes, a Continue leads to a page that only offers the Merge. Each is a second click for a decision already made.

| Option | Ramifications |
|---|---|
| (a) None of their own: each follows from the approval before it | Accepting a fix proposal starts the fix run with the same Submit. Publishing is no longer an action: a run with no boundary findings publishes as soon as it is done, and otherwise the last acknowledgement publishes it, still as a compare-and-swap on the stage branch. Round 2 needs nothing new: acknowledging the fix run's findings publishes it and starts the re-review. The passed merge gate shows the merge preview and its Merge button in place. Starting the first build, each boundary acknowledgement, the triage answers and the merge stay the user's |
| (b) Keep the approvals, and have the page send them | The same clicks saved, but only on the inbox page; resuming from elsewhere still stops at each |
| (c) Keep it as is | Three extra stops per review round |

**Recommended: (a).** The agent does the work the user has already authorised; the user's attention goes to the findings and the threads, not to moving the project along.

### S42 — Where effort is set for a CLI backend

**decided 2026-11-27, (a) An optional `effort` on each backend**

Raised by the model comparison (§11). Both CLIs take an effort level (the Claude CLI's `--effort`, Codex's `model_reasoning_effort`), and the comparison runs models at a set effort, but `[backends.*]` names only a model.

| Option | Ramifications |
|---|---|
| (a) An optional `effort` on each backend | `effort = "low" \| "medium" \| "high" \| "xhigh" \| "max"` on `claude_cli` and `codex_cli`, passed to the CLI; unset keeps each CLI's default. Two roles that want different efforts on one model use two backends |
| (b) Per role, under `[roles]` | Effort follows the job, but a role lists several backends in fallback order, so one value has to fit models that read it differently |
| (c) Not configurable | Nothing to add; the comparison can only measure each CLI's default |

**Recommended: (a).** It matches how a backend already pins its model, and the comparison can name cells like `opus-medium` without any new machinery.

### Review log

Answers in the order they were given.

- S1: b — NiceGUI, 2026-10-21
- S2: c — All five gates, 2026-10-21
- S3: b — Markdown in the repo, 2026-10-21
- S4: a — Platform data dir, 2026-10-21
- S5: a — The doc's own branch, 2026-10-21
- S6: a — The posted reply, 2026-10-21
- S7: c — Trailer, else agent-proposed and confirmed, 2026-10-21
- S8: c — Per-project setting, default per task, 2026-10-21
- S9: a — Poll plus a refresh button, 2026-10-21
- S10: b — Local, with a summary in the commit, 2026-10-21
- S11: a — Chroma's default local model, 2026-10-21
- S12: b — Resolve after replying, on by default, 2026-10-21
- S13: c — Promotion PRs out of MVP scope, 2026-10-21
- S14: b — An executor run per doc, 2026-10-21
- S15: c — Demo flow plus real decision drafting, 2026-11-21
- S16: a — Claude and Codex CLIs only, 2026-11-21
- S17: b — Label it, and flag injection-like text, 2026-11-21
- S18: a — One visible retry, then stop, 2026-11-21
- S19: a — The decision agent may ask one, 2026-11-21
- S20: a — Markdown and issue bodies, 2026-11-21
- S21: b — The reviewer re-reviews each fix run, up to 2 rounds, 2026-11-21
- S22: a — One fix run per PR, with trailers, 2026-11-21
- S23: other — Langfuse Cloud, 2026-11-21
- S24: a — Port from `ai-draft`, reviewed module by module, 2026-11-21
- S25: a — Claude builds; Codex reviews only, 2026-11-21
- S26: a — A status line in the doc, committed, 2026-11-21
- S27: a — A manual "Mark step done" action, 2026-11-21
- S28: a — Hybrid when the model is cached, else BM25 alone, 2026-11-22
- S29: a — The row waits for the user's own edit, 2026-11-22
- S30: a — Parallel in a wave, merged at the join, 2026-11-22
- S31: a — Code commits after the run, 2026-11-22
- S32: a — Add a stage 2 plan to the sample, 2026-11-22
- S33: a — A "Draft a decision" form in the inbox, 2026-11-22
- S34: a — The fixture's options, scored and one recommended, 2026-11-22
- S35: a — Its Recommended entry, as the one option, 2026-11-23
- S36: a — Agent-answered, accepted at sign-off, 2026-11-23
- S37: a — Run the claude executor and record it, when asked, 2026-11-24
- S38: a — A Merge button runs it when clicked, 2026-11-25
- S39: a — An in-process span feed behind a bottom activity pane, 2026-11-25
- S40: a — The triage agent, from an optional note, filed on Accept, 2026-11-25
- S41: a — None of their own: each follows from the approval before it, 2026-11-26
- S42: a — An optional `effort` on each backend, 2026-11-27

---

## 18. Verification log

Outside facts this spec depends on, checked 2026-10-21; rows 1–2 re-checked 2026-11-01 in stage 0. Grades follow the research convention: `verified` from primary docs, `likely` from secondary or indirect sources, `unverified` if not confirmed. Several doc hosts were read through a fetch proxy rather than directly. Re-check any row before building the part that depends on it; CLI flags in particular change often.

**Findings that changed the spec:** the `mcp` SDK's v2 and the adapters' `mcp<2` requirement (rows 21–22, §6); OpenCode 2's `bash` → `shell` rename and its `external_directory` default (row 17, §8.2); Codex's removal of `--full-auto` and its web search being on by default (rows 11–12, §8.2); RDAP 404 semantics on rdap.org (row 28, §6.4); ClinePass's non-standard non-streaming responses (row 26, §9.1).

| # | Claim | Grade | Notes and source |
|---|---|---|---|
| 1 | `claude -p --output-format stream-json` for headless runs | `verified` | `--verbose` is required: without it the CLI exits 1 with "When using --print, --output-format=stream-json requires --verbose". Seen on Claude Code 2.1.316, 2026-11-01. [headless](https://code.claude.com/docs/en/headless) |
| 2 | `--json-schema` gives validated structured output | `verified` | Print mode only; result in `structured_output`, absent when the run ends without valid output. On stream-json it is on the final `result` event (`subtype: "success"`), with the same JSON as text in `result`. The output is delivered through a built-in `StructuredOutput` tool, which stays in `tools` under `--tools ""` and shows in the stream as a `tool_use` and its `tool_result`, so the step count (§5.1) must not count it. Seen on Claude Code 2.1.316, 2026-11-01; trimmed stream in `tests/data/claude-stream-json-structured.jsonl`. [headless](https://code.claude.com/docs/en/headless) |
| 3 | `--mcp-config` with `--strict-mcp-config` | `verified` | Waits up to `MCP_TIMEOUT` (30 s) for servers in `-p` mode. [CLI reference](https://code.claude.com/docs/en/cli-reference) |
| 4 | `--permission-prompt-tool mcp__<server>__<tool>` | `verified` | [CLI reference](https://code.claude.com/docs/en/cli-reference) |
| 5 | Turning off built-in tools | `verified` | `--tools ""` disables all built-ins; MCP tools are unaffected. `--allowedTools` only auto-approves. [CLI reference](https://code.claude.com/docs/en/cli-reference) |
| 6 | `--resume <session_id>` with `-p` | `verified` | Session ID from the JSON output. [headless](https://code.claude.com/docs/en/headless) |
| 7 | `--bare` never reads OAuth credentials | `verified` | Needs `ANTHROPIC_API_KEY` or an `apiKeyHelper`. [headless](https://code.claude.com/docs/en/headless) |
| 8 | Sandbox settings keys | `verified` | `sandbox.enabled`, `sandbox.filesystem.allowWrite`, `sandbox.network.allowedDomains` (starts empty), `sandbox.failIfUnavailable`. Covers shell commands only; file tools, WebFetch and MCP run outside it. [sandboxing](https://code.claude.com/docs/en/sandboxing) |
| 9 | `codex exec --json` emits JSONL events | `verified` | `thread.started`, `turn.*`, `item.*`, `error`. Codex docs now live at learn.chatgpt.com. [non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode) |
| 10 | `codex exec --output-schema <file>` | `verified` | With `-o` (`--output-last-message`). Same source |
| 11 | `--sandbox workspace-write`, network off by default | `verified` | Enable with `-c sandbox_workspace_write.network_access=true`. `--full-auto` is no longer supported. [approvals and security](https://learn.chatgpt.com/docs/agent-approvals-security) |
| 12 | Codex built-in web search | `verified` | Config `web_search` = `disabled | cached | indexed | live`, default `cached`; `--search` sets `live`. [config reference](https://learn.chatgpt.com/docs/config-file/config-reference) |
| 13 | Per-run MCP servers via `-c` | `verified` | `mcp_servers.<id>.command`, `args`, `env`, `required`, … A `required` server that fails to start makes `codex exec` exit. [advanced config](https://learn.chatgpt.com/docs/config-file/config-advanced) |
| 14 | `codex exec resume <id>` | `verified` | ID is the `thread_id` from `thread.started`. [non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode) |
| 15 | `opencode run --format json`, `-m provider/model` | `verified` | OpenCode 2 is out; V1 docs at `/docs`, V2 at `/v2/docs`. [CLI](https://opencode.ai/docs/cli/) |
| 16 | `opencode run --auto` | `verified` for V1, `unverified` for V2 | Not on the V2 command page; check `opencode run --help` on V2. [permissions](https://opencode.ai/docs/permissions/) |
| 17 | Permission keys | `verified` | V1: `external_directory`, `shell` (formerly `bash`), `webfetch`, `websearch`, values `allow | ask | deny`, last matching pattern wins. V2 uses an ordered rule array, still accepts V1 syntax, and defaults `external_directory` to allow. [V1](https://opencode.ai/docs/permissions/), [V2](https://opencode.ai/v2/docs/permissions/), [migration](https://opencode.ai/v2/docs/migrate-v1/) |
| 18 | Custom provider via `@ai-sdk/openai-compatible`, `options.baseURL`, `{env:VAR}` key | `verified` | V2 native form differs; V1 form still accepted. [providers](https://opencode.ai/docs/providers/) |
| 19 | OpenCode has no OS-level sandbox | `likely` | Not mentioned in V1 or V2 docs; a third-party write-up says so. [agent37](https://www.agent37.com/blog/opencode-sandbox) |
| 20 | LangGraph `interrupt`, `Command(resume=)`, `Send`, `SqliteSaver` | `verified` | langgraph 1.2.24 (re-checked at stage 1; first verified on 1.2.19); `langgraph-checkpoint-sqlite` 3.1.3 with `SqliteSaver` and `AsyncSqliteSaver`. [interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) |
| 21 | `langchain-mcp-adapters` `MultiServerMCPClient` over stdio | `verified` | 0.3.2; requires `mcp>=1.24,<2`. [PyPI](https://pypi.org/project/langchain-mcp-adapters/) |
| 22 | `FastMCP` in the official `mcp` SDK | `verified` for 1.x only | Re-checked on `mcp` 1.30.0 (stage 1). `mcp` 2.0 (2026-07-28) renamed it `MCPServer` and made other breaking changes; 1.x is still maintained. [migration guide](https://py.sdk.modelcontextprotocol.io/migration/) |
| 23 | Chroma's hybrid and BM25 search are Cloud-only | `verified` | "Future support on single-node Chroma is planned." chromadb 1.5.9. [Search API](https://docs.trychroma.com/cloud/search-api/overview) |
| 24 | Langfuse LangChain handler and Docker Compose self-hosting | `verified` | SDK v5; `from langfuse.langchain import CallbackHandler` kept as an alias. [LangChain integration](https://langfuse.com/integrations/frameworks/langchain), [Docker Compose](https://langfuse.com/self-hosting/deployment/docker-compose) |
| 25 | OpenRouter web search | `verified` | `:online` equals the `web` plugin; OpenRouter now recommends the `openrouter:web_search` server tool. [web search](https://openrouter.ai/docs/guides/features/plugins/web-search) |
| 26 | ClinePass OpenAI-compatible endpoint | `verified` | `https://api.cline.bot/api/v1`, `cline-pass/<model>`. Non-streaming responses wrap `choices` in `data`. [ClinePass](https://docs.cline.bot/getting-started/clinepass), [cline#12647](https://github.com/cline/cline/issues/12647) |
| 27 | GitHub GraphQL `reviewThreads.isResolved`, `resolveReviewThread`, `addPullRequestReviewThreadReply` | `verified` | Read from octokit's mirror of the public schema, not live introspection. [octokit/graphql-schema](https://github.com/octokit/graphql-schema) |
| 28 | RDAP bootstrap for domain checks | `verified` | rdap.org redirects to the registry's server, allows 10 requests per 10 s, and its own 404 means no RDAP service for the TLD. Use IANA's `dns.json` directly. [about.rdap.org](https://about.rdap.org/) |
| 29 | The `claude` executor's generated settings | `verified` | Checked 2026-11-22 on Claude Code 2.1.318 (stage 3, `tests/test_executor_live.py`). `--settings <file>` with `--setting-sources ""` applies the generated file and keeps the user's own settings out. `sandbox.autoAllowBashIfSandboxed` lets `Bash` run without a prompt. A shell write outside `allowWrite` fails with "operation not permitted"; `curl` to a domain off `allowedDomains` gets `deny network-outbound`; `Read(~/.claude/**)` in `permissions.deny` refuses the read. None of the three reached `--permission-prompt-tool`: the sandbox and deny rules refuse first. A linked worktree's sandbox may write the repo's shared git dir, so it is listed in `sandbox.filesystem.denyWrite`; `git update-ref` from the run then fails with "cannot lock ref", and with `sandbox.allowUnsandboxedCommands = false` a retry with `dangerouslyDisableSandbox` fails the same way |

---

## 19. Open checks

1. **Backends on hand** for the model comparison, and the budget for per-token runs.
2. **A sandbox GitHub repo** for stage 2's live reply and issue tests, so nothing is posted to real projects during development.
3. **The machine dogg.foo runs on.** The sandboxes differ by OS (Claude Code's sandbox uses different mechanisms on macOS and Linux). This spec assumes macOS for daily use and Linux for CI.
4. **Token scopes.** A fine-grained token limited to the chosen repos, with pull request and issue write access, and nothing else.
