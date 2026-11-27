"""Stage plans read into tasks and waves (spec §4.5).

A stage plan is a markdown doc whose tasks are `### Task <n> — <title>` headings (`:` or `-` also
separate the title). A task may carry a `**Depends on:** Task 1, Task 2` line, or `none`. Tasks
run in waves: each in the first wave after everything it depends on. A plan in which no task
declares its dependencies runs one task per wave, in order, which is the safe reading of a plan
that is silent on order.
"""

from __future__ import annotations

import re

from pydantic import BaseModel

_TASK = re.compile(r"^###\s+(Task\s+\d+)\s*(?:[—:\u2013]|-)\s*(.+?)\s*$", re.MULTILINE)
_DEPENDS = re.compile(r"^\*\*Depends on:\*\*\s*(.*?)\s*$", re.MULTILINE | re.IGNORECASE)
_REF = re.compile(r"Task\s+\d+", re.IGNORECASE)


class PlanError(Exception):
    pass


class PlanTask(BaseModel):
    ref: str  # "Task 2"
    title: str
    depends_on: list[str] | None  # None: no "Depends on" line; []: "none"
    body: str  # the task's section, verbatim


def _normal_ref(ref: str) -> str:
    return "Task " + ref.split()[-1]


_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _fenced_spans(text: str) -> list[tuple[int, int]]:
    """Character ranges inside fenced code blocks, where a heading is only an example."""
    spans: list[tuple[int, int]] = []
    opened: tuple[str, int] | None = None
    offset = 0
    for line in text.splitlines(keepends=True):
        match = _FENCE.match(line)
        if match:
            fence = match.group(1)
            if opened is None:
                opened = (fence, offset)
            elif (
                fence[0] == opened[0][0]
                and len(fence) >= len(opened[0])
                and not line[match.end() :].strip()  # a closing fence has nothing after it
            ):
                spans.append((opened[1], offset + len(line)))
                opened = None
        offset += len(line)
    if opened is not None:
        spans.append((opened[1], len(text)))
    return spans


def parse_stage_plan(text: str) -> list[PlanTask]:
    """The plan's tasks, in the order they appear. A `### Task` heading inside a fenced code
    block is part of its task's body, not a task."""
    fenced = _fenced_spans(text)
    heads = [m for m in _TASK.finditer(text) if not any(a <= m.start() < b for a, b in fenced)]
    tasks: list[PlanTask] = []
    for index, head in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(text)
        body = text[head.start() : end].rstrip() + "\n"
        depends = next(
            (
                m
                for m in _DEPENDS.finditer(body)
                if not any(a <= head.start() + m.start() < b for a, b in fenced)
            ),
            None,
        )
        depends_on = (
            [_normal_ref(ref) for ref in _REF.findall(depends[1])] if depends is not None else None
        )
        tasks.append(
            PlanTask(ref=_normal_ref(head[1]), title=head[2], depends_on=depends_on, body=body)
        )
    return tasks


def waves(tasks: list[PlanTask]) -> list[list[PlanTask]]:
    """Group tasks into waves (spec §4.5). Raises `PlanError` on an unknown or circular
    dependency, naming the task."""
    seen: set[str] = set()
    for task in tasks:
        if task.ref in seen:
            raise PlanError(f"{task.ref} appears more than once in the plan")
        seen.add(task.ref)
    if all(task.depends_on is None for task in tasks):
        return [[task] for task in tasks]
    known = {task.ref for task in tasks}
    for task in tasks:
        for dep in task.depends_on or []:
            if dep not in known:
                raise PlanError(f"{task.ref} depends on {dep}, which is not in the plan")
    wave_of: dict[str, int] = {}
    visiting: set[str] = set()
    by_ref = {task.ref: task for task in tasks}

    def place(ref: str) -> int:
        if ref in wave_of:
            return wave_of[ref]
        if ref in visiting:
            raise PlanError(f"{ref} is part of a dependency cycle")
        visiting.add(ref)
        deps = by_ref[ref].depends_on or []
        wave_of[ref] = 1 + max((place(dep) for dep in deps), default=-1)
        visiting.discard(ref)
        return wave_of[ref]

    for task in tasks:
        place(task.ref)
    groups: list[list[PlanTask]] = [[] for _ in range(max(wave_of.values(), default=-1) + 1)]
    for task in tasks:
        groups[wave_of[task.ref]].append(task)
    return groups
