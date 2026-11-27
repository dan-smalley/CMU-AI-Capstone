# Stage 0: Skeleton — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A package that loads `dogg.toml`, holds the MVP's data models, traces to JSONL and Langfuse Cloud, runs a role through the replay backend, and answers `dogg init` and `dogg config check`.

**Architecture:** Ported from the `ai-draft` branch one module at a time (S24): each task copies its modules with `git show origin/ai-draft:<path> > <path>` (run `git fetch origin ai-draft` once first, since a fresh clone has no local `ai-draft` branch), trims them to the MVP (S15, S16) and updates them for S17–S23, then stops for Dan's review before its commit. The only new code is the Langfuse sink (Task 4).

**Tech Stack:** Python 3.12, uv, pydantic 2, typer, platformdirs, langfuse 4 (OpenTelemetry-based SDK), pytest, ruff, mypy.

**Spec:** `spec/README.md` — §3 (models), §5.1 (retry, S18), §9 (backends), §11 (config), §12 (state), §13 (tracing), §15 (commands), §16 stage 0.

## Global Constraints

- `requires-python = ">=3.12,<3.14"`; ruff line length 100; `mypy --strict` on `dogg.models` (and later `dogg.graph`).
- Config lookup: `$DOGG_CONFIG`, then `./dogg.toml`, then `<config dir>/dogg.toml` (§11). Relative paths in the file resolve against the file's directory.
- State dir: `$DOGG_HOME`, then `[state] dir`, then `platformdirs.user_data_dir("dogg")` (S4).
- Secrets are never in `dogg.toml` and never written to traces; the config names environment variables.
- Backends in the MVP: `claude_cli`, `codex_cli`, `replay` (S16). Executors: `claude`, `replay` (S25; Codex is a model backend and the reviewer, never the executor). Roles: `triage`, `decision`, `reviewer`, `guard` (reserved). Anything else is a config error that says it is future work (S16).
- Independence rule (§9.4): the reviewer's and guard's first backend must differ in family from the default executor. `claude` → `anthropic`, `codex` → `openai`, replay → none (exempt).
- Span kinds: `node`, `llm`, `tool`, `guardrail`, `interrupt`, `resume`, `switch`, `discussion` (§13).
- A schema failure gets one retry with the error appended, then a `SchemaError` (S18).
- Tracing never changes the traced call: a failed JSONL write or Langfuse export logs a warning and the call's result or exception goes through unchanged.
- Every module stops for Dan's review before it is committed (S24). Commits use `--author="Claude <noreply@anthropic.com>"`.

## Review Focus

1. **Langfuse down or keys wrong mid-run** — the traced call returns normally, JSONL is still written, one warning is logged. Tested in Task 4.
2. **A secret's value inside a span's input or output** — redacted in both the JSONL line and what is sent to Langfuse. Tested in Task 4.
3. **A config from the old spec** (`openai_compat` backend, `research` role, `[executors.opencode]`, `threads = "github"`) — a one-line `ConfigError` that names the setting and says it is future work (S16), not a pydantic dump. Tested in Task 2.
4. **`LANGFUSE_HOST` set but not `LANGFUSE_BASE_URL`** (the spec's name vs the SDK's) — the host is used. Tested in Task 4.
5. **`dogg init` over an existing, broken `dogg.toml`** — the file is left untouched and the command exits 1 with the config error. Tested in Task 6.

---

### Task 1: Data models

**Files:**
- Create (port): `src/dogg/models/{__init__,common,decisions,review,projects,runs,gates,actions,answers,discussions}.py`
- Create: `tests/test_models.py` (port), `tests/conftest.py` (port, trimmed)
- Modify: `pyproject.toml` (dependencies `pydantic>=2`, `platformdirs`; mypy strict override for `dogg.models`, `dogg.models.*`, `plugins = ["pydantic.mypy"]`)

**Interfaces:**
- Produces: every §3 model under `dogg.models`, as on `ai-draft`, with these changes:
  - `research.py` is not ported; `Collision` is dropped from `common.py` (research is Future, S15).
  - `ExecutorKind = Literal["replay", "claude"]` (S16, S25).
  - `ProjectSources.threads: Literal["standin", "recorded"]` (live GitHub is Future).
  - `TriageProposal` gains `cites: list[str] = []` (each must match `DECISION_ID_RE`) and `input_flags: list[str] = []` (S17).
  - `decisions.py` gains `class Clarification(BaseModel): subject: str; question: str; answer: str | None = None` (S19).
- `conftest.py` keeps the environment isolation (config, data and XDG dirs) and drops the tracing reset, which Task 3 adds back once `dogg.tracing` exists, and the git-variable isolation, which comes back with gitops in stage 1.

- [ ] **Step 1: Port the tests.** Copy `tests/test_models.py` from `ai-draft`, delete the research-model cases, and add:

```python
def test_triage_proposal_cites_and_flags_round_trip():
    p = TriageProposal(thread_id="t1", disposition="dismiss", reason="Conflicts with S4",
                       reply_draft="Dismissed: S4 chose the platform data dir.",
                       cites=["S4"], input_flags=["instruction addressed to an agent"])
    assert TriageProposal.model_validate_json(p.model_dump_json()) == p

def test_triage_proposal_rejects_bad_cite():
    with pytest.raises(ValidationError):
        TriageProposal(thread_id="t1", disposition="dismiss", reason="r", reply_draft="r", cites=["s4"])

def test_clarification_round_trip():
    c = Clarification(subject="Which database?", question="What load do you expect?")
    assert Clarification.model_validate_json(c.model_dump_json()) == c

def test_out_of_scope_literals_rejected():
    with pytest.raises(ValidationError):
        ProjectSources(threads="github")
    # ExecutorRun with executor="opencode" or "codex" also fails; build one from the ported fixture helper.
```

- [ ] **Step 2: Run `uv run pytest tests/test_models.py -q`** — expected: import errors (no `dogg.models` yet).
- [ ] **Step 3: Port the models** with the changes listed under Interfaces. Add the deps and mypy override to `pyproject.toml`, then `uv lock`.
- [ ] **Step 4: Run `uv run pytest tests/test_models.py -q && uv run mypy`** — expected: all pass, mypy clean.
- [ ] **Step 5: Review with Dan** — show `git diff --no-index <(git show origin/ai-draft:…) …` per changed module and the new tests; apply his changes.
- [ ] **Step 6: Commit** `Add the MVP data models`.

### Task 2: Config, example config and state dir

**Files:**
- Create (port): `src/dogg/config.py`, `src/dogg/state.py`, `src/dogg/examples.py`, `dogg.example.toml`, `tests/test_config.py`, `tests/test_state_and_init.py` (state half only; the `init` half moves in Task 6)
- Modify: `pyproject.toml` (`[tool.hatch.build.targets.wheel.force-include] "dogg.example.toml" = "dogg/data/dogg.example.toml"`), `spec/README.md` §11 example (drop `github` and `[project.reviewers]`, add `[review]`)

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces: `Config`, `ConfigError`, `parse_config(text, source=None) -> Config`, `load_config(path=None, cwd=None) -> Config`, `load_optional_config() -> Config | None`, `find_config(cwd=None) -> Path`, `model_family(backend) -> str | None`, `secret_env_names(config) -> list[str]`, `Config.resolve_path(value) -> Path`, `Config.executor_family() -> str | None`; `resolve_state_dir(config=None) -> Path`, `ensure_state_dir(config=None) -> Path`; `example_text(name=EXAMPLE) -> str`.
- Changes from `ai-draft`:
  - Remove `OpenAICompatBackend`, `PRESETS`, `OpencodeExecutor`; `BackendConfig` is `ClaudeCliBackend | CodexCliBackend | ReplayBackend`; `ExecutorName = Literal["replay", "claude"]`; `ExecutorsConfig` drops its `codex` field (S25).
  - `ROLES = ("triage", "decision", "reviewer", "guard")`.
  - New `class ReviewConfig(_Strict): max_rounds: int = Field(default=2, ge=1)` at `Config.review` (S21).
  - `ProjectConfig`: drop `github` and `reviewers`; `threads: Literal["standin", "recorded"] = "standin"`.
  - `secret_env_names` returns `["GITHUB_TOKEN", "LANGFUSE_SECRET_KEY"]` sorted.
  - Before validation, `parse_config` checks for the S16 future settings and raises a one-line `ConfigError` for each: a backend with `kind = "openai_compat"`, a `research` role, an `[executors.opencode]` table, `threads = "github"`; and, citing S25, `executors.default = "codex"` or an `[executors.codex]` table. Message form: `backends.openrouter: kind "openai_compat" is future work in this version (spec S16); use claude_cli, codex_cli or replay`.
  - `examples.py` keeps only `EXAMPLE`.
- `dogg.example.toml` is §11's example as amended by PR #9, with `[project]` set to `id = "sample"`, `path = "fixtures/repos/sample"`, `threads = "standin"`.

- [ ] **Step 1: Port the tests** from `ai-draft`, delete the OpenRouter, ClinePass, OpenCode and vendor-prefix family cases, and add:

```python
@pytest.mark.parametrize("snippet, where", [
    ('[backends.openrouter]\nkind = "openai_compat"\nmodel = "x/y"\n', "backends.openrouter"),
    ('[backends.claude]\nkind = "claude_cli"\n[roles]\nresearch = ["claude"]\n', "roles.research"),
    ('[executors.opencode]\nbackend = "x"\n', "executors.opencode"),
    ('[[project]]\nid = "p"\npath = "."\nthreads = "github"\n', "project.threads"),
    ('[executors]\ndefault = "codex"\n', "executors.default"),
])
def test_future_settings_are_named(snippet, where):
    with pytest.raises(ConfigError) as err:
        parse_config(snippet)
    assert where in str(err.value) and ("S16" in str(err.value) or "S25" in str(err.value))
    assert "\n" not in str(err.value)

def test_review_max_rounds_default_and_floor():
    assert parse_config("").review.max_rounds == 2
    with pytest.raises(ConfigError):
        parse_config("[review]\nmax_rounds = 0\n")

def test_example_config_parses_and_is_independent():
    config = parse_config(example_text())
    assert model_family(config.backends[config.roles["reviewer"][0]]) == "openai"
    assert config.executor_family() == "anthropic"
```

- [ ] **Step 2: Run `uv run pytest tests/test_config.py tests/test_state_and_init.py -q`** — expected: fail on imports.
- [ ] **Step 3: Port and trim** `config.py`, `state.py`, `examples.py`, `dogg.example.toml` as listed; update §11's example to match.
- [ ] **Step 4: Run the same tests plus `uv run mypy`** — expected: pass.
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Load dogg.toml and the state dir, trimmed to the MVP backends`.

### Task 3: Redaction and JSONL tracing

**Files:**
- Create (port): `src/dogg/secrets.py`, `src/dogg/tracing/{__init__,spans,setup}.py`, `tests/test_tracing.py`

**Interfaces:**
- Consumes: `Config`, `secret_env_names` (Task 2).
- Produces: `Redactor` (`Redactor.from_env(names) -> Redactor`, callable on a JSON value), `SpanKind`, `SPAN_KINDS`, `Span`, `JsonlWriter(traces_dir: Path, redactor: Redactor | None = None)` (None means a `Redactor()` with the built-in rules only), `configure(writer)`, `current_span()`, `span(kind, name, project=None, input=None)` context manager, `setup_tracing(config, state_dir) -> JsonlWriter | None`.
- Changes from `ai-draft`: `SpanKind` gains `"guardrail"`; `tests/conftest.py` gets back its `tracing.configure(None)` before and after each test.

- [ ] **Step 1: Port `tests/test_tracing.py`** and add:

```python
def test_guardrail_span_kind(tmp_path):
    writer = JsonlWriter(tmp_path)
    configure(writer)
    with span("guardrail", "input_flags", project="sample", input={"thread": "t1"}) as s:
        s.output = {"flags": ["instruction addressed to an agent"]}
    line = json.loads(next(tmp_path.glob("*.jsonl")).read_text().splitlines()[0])
    assert line["kind"] == "guardrail" and line["output"]["flags"]
```

- [ ] **Step 2: Run `uv run pytest tests/test_tracing.py -q`** — expected: fail on imports.
- [ ] **Step 3: Port the modules**, adding `"guardrail"` to `SpanKind`, and restore the tracing reset in `tests/conftest.py`.
- [ ] **Step 4: Run the tests** — expected: pass.
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Trace spans to JSONL with secrets redacted`.

### Task 4: Langfuse Cloud sink (new code, S23)

**Files:**
- Create: `src/dogg/tracing/langfuse_sink.py`, `tests/test_langfuse_sink.py`
- Modify: `src/dogg/tracing/spans.py` (call the sink), `src/dogg/tracing/setup.py`, `pyproject.toml` (`langfuse>=4,<5`)

**Interfaces:**
- Consumes: `Span`, `Redactor`, `Config.tracing.langfuse` (`"auto" | "on" | "off"`).
- Produces:
  - `class LangfuseSink` with `__init__(self, client: LangfuseLike, redactor: Redactor)`, `open(self, span: Span) -> object` (enters `client.start_as_current_observation(name=redacted span.name, as_type=AS_TYPE[span.kind], input=redacted input, metadata={"project": span.project, "kind": span.kind})` and returns the context), `close(self, span: Span, handle: object) -> None` (updates the redacted `output`, `model`, `usage_details={"input": tokens_in, "output": tokens_out}` when set, and on error `level="ERROR"` with `status_message` = the redacted `span.error`, then exits the context). Every field sent to Langfuse (name, input, output, status message, metadata) goes through the redactor first, `flush(self) -> None`.
  - `LangfuseLike` is a `Protocol` with `start_as_current_observation(**kwargs)`, `flush()` and `auth_check() -> bool`, so tests pass a fake.
  - `AS_TYPE = {"node": "chain", "llm": "generation", "tool": "tool", "guardrail": "guardrail", "interrupt": "span", "resume": "span", "switch": "span", "discussion": "span"}`.
  - `langfuse_env_ready() -> bool`: true when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set; copies `LANGFUSE_HOST` into `LANGFUSE_BASE_URL` when only the former is set.
  - `spans.configure(writer, sink=None)`; `span()` calls `sink.open` on entry and `sink.close` in its `finally`, each wrapped so an exception is logged as a warning and swallowed.
  - `setup_tracing` decides whether Langfuse is used, once, at startup: `"off"` → no; `"auto"` → yes when `langfuse_env_ready()` and `client.auth_check()` returns true (the host answers and accepts the keys), otherwise no, with one warning naming the reason; `"on"` → yes, and missing keys or a failed `auth_check()` is a `ConfigError` naming which. The JSONL writer is created when `[tracing] jsonl = true` **or** Langfuse is not used (§13), so spans always land somewhere at startup. An outage after startup is not re-checked: export errors are logged and swallowed, and with `jsonl = false` those spans are lost, which is why `jsonl` defaults to true. Returns the writer and the sink; `shutdown_tracing()` flushes the sink, and the CLI calls it on exit.

- [ ] **Step 1: Write the tests** with a `FakeClient` that records every `start_as_current_observation` call and every `update`:

```python
def test_nested_spans_reach_the_client_with_types(fake): ...
    # node "gate" containing llm "triage" → two observations, chain then generation, child opened inside parent
def test_secret_value_redacted_before_export(fake, monkeypatch):
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-abcdef0123456789")
    # the secret in the span's name, input, output and error (a raised exception's message)
    # → none of the exported name, input, output or status_message contains "sk-lf-abcdef0123456789"
def test_client_failure_does_not_change_the_call(fake_raising, tmp_path):
    # client raises on start/update; span body returns 42 and the JSONL line is still written
def test_error_span_sets_level_error(fake): ...
def test_langfuse_host_maps_to_base_url(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk"); monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com"); monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    assert langfuse_env_ready() and os.environ["LANGFUSE_BASE_URL"] == "https://us.cloud.langfuse.com"
def test_on_without_keys_is_a_config_error(monkeypatch, tmp_path): ...
@pytest.mark.parametrize("jsonl, keys, auth_ok, want_writer, want_sink", [
    (True,  True,  True,  True,  True),
    (False, True,  True,  False, True),
    (False, True,  False, True,  False),   # host doesn't answer → JSONL despite jsonl = false
    (False, False, False, True,  False),   # no keys → JSONL despite jsonl = false
])
def test_auto_mode_picks_sinks(jsonl, keys, auth_ok, want_writer, want_sink, monkeypatch, tmp_path): ...
@pytest.mark.live  # runs when DOGG_LIVE_LANGFUSE=1
def test_live_span_reaches_langfuse_cloud(): ...  # auth_check() is True; one span is sent and flushed
```

- [ ] **Step 2: Run `uv run pytest tests/test_langfuse_sink.py -q`** — expected: fail.
- [ ] **Step 3: Implement** the sink and the hooks in `spans.py` and `setup.py`.
- [ ] **Step 4: Run the tests, then the live one** with Dan's keys: `DOGG_LIVE_LANGFUSE=1 uv run pytest -m live tests/test_langfuse_sink.py` — expected: pass, and the span appears in Langfuse Cloud.
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Export spans to Langfuse Cloud`.

### Task 5: Backend interface, runner and replay backend

**Files:**
- Create (port): `src/dogg/backends/{__init__,base,errors,runner,replay}.py`, `tests/test_backends.py`, `tests/data/claude-stream-json-structured.jsonl`, `tests/test_claude_stream_fixture.py`

**Interfaces:**
- Consumes: `span` (Task 3), `Config` (Task 2).
- Produces: as `ai-draft`'s `dogg.backends.__all__`: `Backend`, `BackendRequest`, `BackendResponse`, `Prompt`, `ToolCall`, the errors (`BackendError`, `RateLimited`, `SchemaError`, `StepLimitReached`, `ToolError`, `AllBackendsLimited`), `ReplayBackend`, `RecordingBackend`, `ReplayMiss`, `maybe_record`, `run`, `run_on`, `describe_validation_error`.
- Change from `ai-draft`: drop `is_quota_status` from `errors.py` (HTTP backends are Future). The runner's schema retry stays as is (S18); its docstring cites S18.

- [ ] **Step 1: Port the tests**; delete any HTTP-status cases.
- [ ] **Step 2: Run `uv run pytest tests/test_backends.py tests/test_claude_stream_fixture.py -q`** — expected: fail.
- [ ] **Step 3: Port the modules.**
- [ ] **Step 4: Run the tests** — expected: pass, including the one-retry-then-`SchemaError` case.
- [ ] **Step 5: Review with Dan.**
- [ ] **Step 6: Commit** `Run roles through the backend chain, with the replay backend`.

### Task 6: `dogg init`, `dogg config check`, and CI

**Files:**
- Create (port): `src/dogg/cli.py` (only `--version`, `init`, `config check`), `src/dogg/reachability.py`, `tests/test_config_check.py`, `tests/test_init.py` (the `init` half of `ai-draft`'s `test_state_and_init.py`)
- Modify: `pyproject.toml` (`typer>=0.9`; `[project.scripts] dogg = "dogg.cli:app"`), `spec/README.md` §11 (`--online` now checks Langfuse)

**Interfaces:**
- Consumes: Tasks 2–4.
- Produces:
  - `dogg init [--path P]` writes the example config (or validates an existing one) and creates the state dir.
  - `dogg config check [--path P] [--online]` prints `<file>: valid` and one line per backend and executor (`ok  ` or `--  `, name, kind, reason), exits 0 when the file is valid and 1 when it is not.
  - `--online` adds one line for Langfuse: `auth_check()` result, and on success one `node` span named `config-check` is sent and flushed.
  - `reachability.py`: `check_backends(config, online) -> list[Reach]` and `check_executors(config, online) -> list[Reach]`, with the `openai_compat` and `opencode` branches removed; `check_langfuse(online) -> Reach`.

- [ ] **Step 1: Port the tests**, delete the OpenRouter and OpenCode cases, and add:

```python
def test_init_leaves_broken_existing_file(tmp_path):
    target = tmp_path / "dogg.toml"; target.write_text("[roles]\nresearch = []\n")
    result = runner.invoke(app, ["init", "--path", str(target)])
    assert result.exit_code == 1 and target.read_text() == "[roles]\nresearch = []\n"

def test_config_check_passes_on_example(tmp_path): ...
    # dogg init into tmp_path, then `config check --path` exits 0 and prints "valid"

def test_config_check_online_reports_langfuse(monkeypatch, fake_client): ...
    # with a fake client whose auth_check() is True, the output has a "langfuse" line marked ok
```

- [ ] **Step 2: Run `uv run pytest tests/test_config_check.py tests/test_init.py -q`** — expected: fail.
- [ ] **Step 3: Port and trim** `cli.py` and `reachability.py`; add `check_langfuse`.
- [ ] **Step 4: Run the full gate:** `uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest -q` — expected: all green.
- [ ] **Step 5: Stage exit check:** `uv run dogg init --path /tmp/dogg-s0/dogg.toml && uv run dogg config check --path /tmp/dogg-s0/dogg.toml --online` — expected: `valid`; `claude`, `codex` and `replay` lines; a `langfuse` line marked `ok`; the `config-check` span visible in Langfuse Cloud.
- [ ] **Step 6: Review with Dan.**
- [ ] **Step 7: Commit** `Add dogg init and dogg config check`, push, and open the stage 0 PR.
