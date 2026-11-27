"""Executor prompts (spec §8.2, §7.8): `prompts/task.md` for a build task, `prompts/fix.md`
for a fix run. Thread text reaches the fix prompt only inside untrusted labels (S17)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from string import Template
from typing import Any

from dogg.agents.untrusted import label

PROMPTS = Path(__file__).parent / "prompts"


def _template(name: str) -> Template:
    return Template((PROMPTS / f"{name}.md").read_text(encoding="utf-8"))


def render_task_prompt(*, stage: str, task_body: str, plan_text: str) -> str:
    return _template("task").safe_substitute(
        stage=stage, task_body=task_body.strip(), plan_text=plan_text.strip()
    )


def render_fix_prompt(threads: Iterable[Mapping[str, Any]]) -> str:
    """`threads`: dicts with `id`, `path`, `line` and `finding` (the first comment)."""
    blocks = []
    for thread in threads:
        where = f"{thread.get('path') or '(no file)'}" + (
            f":{thread['line']}" if thread.get("line") else ""
        )
        blocks.append(
            f"- ID `{thread['id']}`, {where}\n"
            + label(f"thread:{thread['id']}", str(thread.get("finding", "")))
        )
    return _template("fix").safe_substitute(threads="\n\n".join(blocks))
