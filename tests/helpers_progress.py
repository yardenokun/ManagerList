"""Builders for the pure progress engine tests (no database, no Qt)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from researchmanager.core.progress import ProjectNode, StepInput, TaskInput

# One letter per step: d = done, o = open, n = not applicable, x = removed (open), y = removed (done).
_STEP_LETTERS = {
    "d": dict(state="done"),
    "o": dict(state="open"),
    "n": dict(state="na"),
    "x": dict(state="open", removed=True),
    "y": dict(state="done", removed=True),
}


def step(
    state: str = "open", fraction: float | None = None, weight: float | None = None, removed: bool = False
):
    """A StepInput; ``fraction=None`` lets the engine imply it from the state."""
    return StepInput(state=state, fraction=fraction, weight=weight, removed=removed)


def steps_from(spec: str) -> tuple[StepInput, ...]:
    """``steps_from("dddoo")`` -> 3 done + 2 open steps (see the letters above)."""
    return tuple(StepInput(**_STEP_LETTERS[letter]) for letter in spec)


def task(
    task_id: int,
    state: str = "not_started",
    mode: str = "auto",
    steps: str | Sequence[StepInput] = "",
    **fields: object,
) -> TaskInput:
    """A TaskInput; *steps* may be a letter spec or StepInput items; other fields are passed through."""
    built = steps_from(steps) if isinstance(steps, str) else tuple(steps)
    return TaskInput(id=task_id, state=state, mode=mode, steps=built, **fields)  # type: ignore[arg-type]


def manual_task(
    task_id: int, percent: float | None, state: str = "in_progress", **fields: object
) -> TaskInput:
    """A manual-mode task with the given percentage."""
    return task(task_id, state=state, mode="manual", manual_percent=percent, **fields)


def done_task(task_id: int, **fields: object) -> TaskInput:
    """A completed binary task (100%)."""
    return task(task_id, state="completed", mode="binary", **fields)


def open_task(task_id: int, **fields: object) -> TaskInput:
    """An in-progress binary task (0%)."""
    return task(task_id, state="in_progress", mode="binary", **fields)


def node(
    node_id: int,
    tasks: Iterable[TaskInput] = (),
    children: Iterable[ProjectNode] = (),
    **fields: object,
) -> ProjectNode:
    """A ProjectNode; ``state=`` / ``archived=`` describe the container and are passed through."""
    return ProjectNode(id=node_id, tasks=tuple(tasks), children=tuple(children), **fields)  # type: ignore[arg-type]
