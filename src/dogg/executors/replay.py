"""The replay executor (spec §8.2): a recorded run, applied without a model.

A run is read from `<fixtures>/runs/<project>-stage-<stage>-<task>/`, where `<task>` is the task
ref in lower case with spaces as dashes (`Task 1` -> `task-1`, `fix-1`): `diff.patch` is applied to
the worktree, `events.jsonl` is copied into the run's events, and `report.json`, when present, is
a fix run's report. A missing fixture fails the run and names the path to record, unless
`DOGG_REPLAY_RECORD=1`: then the claude executor runs the task in the same worktree and, if it
succeeds, what it did is written there as the fixture, so the next replay finds it (S37).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from dogg.backends.pacing import current_pacing
from dogg.backends.replay import RECORD_ENV
from dogg.executors.base import EVENT_KINDS, ExecContext, RunResult, RunStore
from dogg.gitops import git
from dogg.models import TaskSpec
from dogg.secrets import Redactor, find_secrets


def fixture_name(task: TaskSpec) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", task.task_ref.lower()).strip("-")
    return f"{task.project_id}-stage-{task.stage}-{slug}"


class ReplayExecutor:
    def __init__(self, ctx: ExecContext) -> None:
        self.ctx = ctx

    def _dir(self, task: TaskSpec) -> Path:
        return self.ctx.fixtures / "runs" / fixture_name(task)

    def _recording(self, task: TaskSpec) -> bool:
        return os.environ.get(RECORD_ENV) == "1" and not (self._dir(task) / "diff.patch").is_file()

    def records(self, task: TaskSpec) -> bool:
        """Whether running `task` will record a live run instead of replaying one."""
        return self._recording(task)

    def preview(self, task: TaskSpec, run_id: str, worktree: Path) -> str:
        if self._recording(task):
            return f"run claude into {worktree} and record it to {self._dir(task)} (no replay yet)"
        return f"replay {self._dir(task)} into {worktree}"

    def run(
        self, task: TaskSpec, run_id: str, worktree: Path, store: RunStore, prompt: str
    ) -> RunResult:
        source = self._dir(task)
        if self._recording(task):
            return self._record(task, run_id, worktree, store, prompt)
        if not (source / "diff.patch").is_file():
            return RunResult(
                status="failed", error=f"no replay run for {task.task_ref}: record {source}"
            )
        patch = source / "diff.patch"
        if patch.read_bytes().strip():
            applied = subprocess.run(
                ["git", "-C", str(worktree), "apply", "--whitespace=nowarn", str(patch.resolve())],
                capture_output=True,
                text=True,
            )
            if applied.returncode != 0:
                return RunResult(status="failed", error=f"the recorded diff did not apply: "
                                 f"{applied.stderr.strip()[:300]}")  # fmt: skip
        summary = ""
        events = source / "events.jsonl"
        if events.is_file():
            for line in events.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                event = json.loads(line)
                kind, data = event.get("kind"), event.get("data") or {}
                if kind in EVENT_KINDS:
                    store.append_event(run_id, kind, data)
                    if kind == "tool_call":
                        pacing = current_pacing()
                        pacing.wait(pacing.tool_wait())
                    if kind == "message" and isinstance(data.get("text"), str):
                        summary = data["text"]
        report_file = source / "report.json"
        report = json.loads(report_file.read_text("utf-8")) if report_file.is_file() else None
        return RunResult(status="succeeded", summary=summary, report=report)

    def _record(
        self, task: TaskSpec, run_id: str, worktree: Path, store: RunStore, prompt: str
    ) -> RunResult:
        """Run the task for real with the claude executor, then save it as this task's fixture.
        A failed run saves nothing, so the next try runs it again."""
        from dogg.executors.claude import ClaudeExecutor

        result = ClaudeExecutor(self.ctx).run(task, run_id, worktree, store, prompt)
        if result.status != "succeeded":
            return result
        # Staged, so new files are in the diff; the run's commit adds everything anyway.
        git(worktree, "add", "--all", hooks=False)
        # As bytes: a file in another encoding must replay byte for byte.
        diff = subprocess.run(
            ["git", "-C", str(worktree), "diff", "--cached", "--binary", "--no-ext-diff",
             "--no-textconv"],
            capture_output=True, check=True,
        ).stdout  # fmt: skip
        if not diff.strip() and result.report is None:
            # A build with no changes fails its run ("no changes"): saving it would replay that
            # failure forever. A fix run that changed nothing is a real outcome (its report).
            return result
        # Fixtures are committed, and the diff can't be redacted without changing the code it
        # replays: a run whose diff holds a secret is not saved. The run itself goes on, and its
        # boundary check shows the secret at the gate as always.
        # The whole patch, context and removed lines too, not just what the run added. A binary
        # change is encoded in the patch, where no secret check can read it: not recorded either.
        if b"\nGIT binary patch\n" in diff or find_secrets(diff.decode("utf-8", errors="replace")):
            store.append_event(
                run_id,
                "error",
                {"error": "not recorded: the diff holds a secret or a binary change"},
            )
            return result
        target = self._dir(task)
        target.mkdir(parents=True, exist_ok=True)
        # Redact what the run said and read, as recorded backend answers are.
        redact = Redactor()
        events = [
            {"kind": e["kind"], "data": redact(e.get("data") or {})}
            for e in store.events(run_id)
            if e.get("kind") in EVENT_KINDS
        ]
        (target / "events.jsonl").write_text(
            "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8"
        )
        if result.report is not None:
            (target / "report.json").write_text(
                json.dumps(redact(result.report), indent=2), encoding="utf-8"
            )
        (target / "task.json").write_text(
            json.dumps(redact(task.model_dump(mode="json")), indent=2), encoding="utf-8"
        )
        # Last, and whole or not at all: diff.patch marks the fixture as recorded.
        partial = target / "diff.patch.partial"
        partial.write_bytes(diff)
        partial.replace(target / "diff.patch")
        return result
