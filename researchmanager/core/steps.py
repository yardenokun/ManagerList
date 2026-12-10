"""Task steps (the checklist of a task): add, edit, states, soft removal, restore and ordering.

Qt-free; mutations take a ``WorkspaceSession`` and refuse a read-only one before any I/O, reads take a connection.
Every mutation is one transaction that also refreshes the progress cache of the task and of its project chain
(``core/work_progress.py``), so a failure midway leaves nothing behind.

Decisions (each is covered by a test in ``tests/test_steps.py``)

* **Removal is soft.** A removed step keeps its row (``removed_at``) so the scope history stays explainable; it no
  longer counts for progress and no longer appears in ``list_steps`` unless asked. ``restore_step`` brings it back at
  its old position. Steps are never hard-deleted by this module (they go away only with their task, which needs a task
  without history).
* **States.** ``open`` / ``done`` / ``na`` (not applicable: leaves the denominator). ``done`` sets ``fraction`` 1 and
  ``completed_at``; leaving ``done`` clears both. A partial completion ``fraction`` (0 < f < 1) is only meaningful for
  the ``weighted_steps`` progress mode (the engine ignores it, with a reported issue, in ``equal_steps``): setting one
  on a task in another mode is refused (``fraction_not_allowed``) instead of being silently stored. ``na`` clears the
  fraction.
* **Scope changes are audited as such**: adding, removing or restoring a step, and moving a step into or out of ``na``,
  change what "100 %" means. They get their own audit operations (``step_added`` / ``step_removed`` /
  ``step_restored`` / ``step_scope_changed``) and the progress history row they cause carries the matching note, so the
  history can explain a percentage that dropped although nothing was un-done.
* **A removed step is read-only** (``step_removed``) until it is restored.
* **Archived tasks are read-only** (``item_archived``): restore the task first. A completed task may still get steps;
  the progress engine REPORTS that contradiction (``completed_open_steps``), nothing is auto-fixed.
* **Positions** are kept dense (1..n) among the live steps after every structural change; a removed step keeps the
  position it had.
* The schema has no step-to-step dependency table, so there are no step dependencies (a task-level dependency is
  ``tasks.add_dependency``).
"""

# ruff: noqa: S608  (SQL text is built from fixed identifiers and "?" lists only; every value is a parameter)
from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from researchmanager.core import store, work_progress
from researchmanager.core.audit import new_uid
from researchmanager.core.constants import STEP_STATES
from researchmanager.core.work_common import (
    TITLE_MAX,
    UpdateResult,
    check_unknown,
    clean_reason,
    guard,
    ident,
    iso_date,
    line,
    multiline,
    number,
    record,
    require_live,
    require_row,
)
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError

__all__ = [
    "AUDIT_OPERATIONS",
    "STEP_EDITABLE",
    "StepRow",
    "add_step",
    "add_steps",
    "get_step",
    "list_steps",
    "move_step",
    "remove_step",
    "reorder_steps",
    "restore_step",
    "set_step_state",
    "update_step",
]

AUDIT_OPERATIONS: Final = (
    "step_added",
    "step_updated",
    "step_state_changed",
    "step_scope_changed",
    "step_removed",
    "step_restored",
    "steps_reordered",
)
STEP_EDITABLE: Final = frozenset(
    {"name", "description", "weight", "assignee_id", "start_date", "due_date", "notes", "stage_key"}
)
_STAGE_KEY = re.compile(r"[a-z][a-z0-9_]{1,63}")
MAX_STEPS_PER_CALL: Final = 500


@dataclass(frozen=True)
class StepRow:
    """One step as the UI shows it."""

    id: int
    uid: str
    task_id: int
    name: str
    description: str | None
    position: int
    state: str  # open | done | na
    fraction: float
    weight: float | None
    assignee_id: int | None
    assignee_name: str | None
    start_date: str | None
    due_date: str | None
    notes: str | None
    stage_key: str | None
    completed_at: str | None
    removed_at: str | None
    created_at: str
    updated_at: str

    @property
    def removed(self) -> bool:
        return self.removed_at is not None

    @property
    def counts(self) -> bool:
        """True when the step counts for progress (not removed, not not-applicable)."""
        return self.removed_at is None and self.state != "na"


# ------------------------------------------------------------------------------------------------ reads


_SELECT = (
    "SELECT s.*, p.display_name AS assignee_name FROM step s LEFT JOIN person p ON p.id = s.assignee_id"
)


def _row(r: sqlite3.Row) -> StepRow:
    return StepRow(
        r["id"], r["uid"], r["task_id"], r["name"], r["description"], r["position"], r["state"], r["fraction"],
        r["weight"], r["assignee_id"], r["assignee_name"], r["start_date"], r["due_date"], r["notes"],
        r["stage_key"], r["completed_at"], r["removed_at"], r["created_at"], r["updated_at"],
    )  # fmt: skip


def list_steps(conn: sqlite3.Connection, task_id: int, *, include_removed: bool = False) -> list[StepRow]:
    """The steps of a task in order (removed ones only with ``include_removed``, after the live ones, oldest removal
    first). ``entity_not_found`` for an unknown task. Works on read-only sessions."""
    require_row(conn, "task", task_id, "task_id")
    rows = conn.execute(
        _SELECT + " WHERE s.task_id = ? AND s.removed_at IS NULL ORDER BY s.position, s.id", (task_id,)
    ).fetchall()
    if include_removed:
        rows += conn.execute(
            _SELECT + " WHERE s.task_id = ? AND s.removed_at IS NOT NULL ORDER BY s.removed_at, s.id", (task_id,)
        ).fetchall()
    return [_row(r) for r in rows]


def get_step(conn: sqlite3.Connection, step_id: int) -> StepRow:
    """One step (removed ones too). ``entity_not_found`` for an unknown id."""
    require_row(conn, "step", step_id, "step_id")
    return _row(conn.execute(_SELECT + " WHERE s.id = ?", (step_id,)).fetchone())


# ------------------------------------------------------------------------------------------------ helpers


def _live_task(conn: sqlite3.Connection, task_id: object) -> sqlite3.Row:
    """The task of a step edit: existing and not archived."""
    task = require_row(conn, "task", task_id, "task_id")
    if task["archived_at"] is not None:
        raise ValidationError("item_archived", entity="task", id=task["id"])
    return task


def _step_and_task(conn: sqlite3.Connection, step_id: object) -> tuple[sqlite3.Row, sqlite3.Row]:
    step = require_row(conn, "step", step_id, "step_id")
    return step, _live_task(conn, step["task_id"])


def _clean_values(conn: sqlite3.Connection, raw: Mapping[str, object], current: sqlite3.Row | None) -> dict[str, object]:
    """Validated column values of the editable step fields present in *raw*."""
    values: dict[str, object] = {}
    if "name" in raw:
        values["name"] = line(raw["name"], field_name="name", required=True, max_len=TITLE_MAX)
    if "description" in raw:
        values["description"] = multiline(raw["description"], field_name="description")
    if "notes" in raw:
        values["notes"] = multiline(raw["notes"], field_name="notes")
    if "weight" in raw:
        values["weight"] = number(raw["weight"], field_name="weight", positive=True)
    for column in ("start_date", "due_date"):
        if column in raw:
            values[column] = iso_date(raw[column], field_name=column)
    if "assignee_id" in raw:
        assignee = raw["assignee_id"]
        if assignee is not None:
            assignee = ident(assignee, "assignee_id")
            if current is None or assignee != current["assignee_id"]:
                require_live(conn, "person", assignee, "assignee_id")
        values["assignee_id"] = assignee
    if "stage_key" in raw:
        key = raw["stage_key"]
        if key is not None and (not isinstance(key, str) or _STAGE_KEY.fullmatch(key) is None):
            raise ValidationError("invalid_value", field="stage_key")
        values["stage_key"] = key
    return values


def _renumber(conn: sqlite3.Connection, task_id: int, *, move: int | None = None, to: int | None = None) -> None:
    """Dense positions (1..n) for the live steps of a task; with *move* the step is placed at position *to*
    (1-based, clamped; ``None``: the end)."""
    ids = [
        r["id"]
        for r in conn.execute(
            "SELECT id FROM step WHERE task_id = ? AND removed_at IS NULL ORDER BY position, id", (task_id,)
        )
    ]
    if move is not None:
        ids = [i for i in ids if i != move]
        index = len(ids) if to is None else min(max(to, 1), len(ids) + 1) - 1
        ids.insert(index, move)
    for position, step_id in enumerate(ids, start=1):
        conn.execute("UPDATE step SET position = ? WHERE id = ? AND position <> ?", (position, step_id, position))


def _touch_task(session: WorkspaceSession, task_id: int) -> None:
    session.conn.execute("UPDATE task SET updated_at = ? WHERE id = ?", (store.now(), task_id))


def _position(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 1_000_000:
        raise ValidationError("invalid_value", field="position")
    return value


# ------------------------------------------------------------------------------------------------ add


def _insert(
    session: WorkspaceSession, task: sqlite3.Row, values: Mapping[str, object], position: int | None
) -> int:
    conn = session.conn
    stamp = store.now()
    columns = ["uid", "task_id", "state", "fraction", "position", "created_at", "updated_at", *values]
    params = [new_uid(), task["id"], "open", 0.0, 0, stamp, stamp, *values.values()]
    sql = "INSERT INTO step (" + ", ".join(columns) + ") VALUES (" + ", ".join("?" for _ in columns) + ")"
    step_id = int(conn.execute(sql, params).lastrowid or 0)
    _renumber(conn, task["id"], move=step_id, to=position)
    shown = {k: (None, v) for k, v in values.items() if v is not None}
    shown["step"] = (None, values["name"])
    record(session, "task", task["id"], "step_added", shown)
    return step_id


@guard
def add_step(
    session: WorkspaceSession,
    task_id: int,
    name: str,
    *,
    description: str | None = None,
    weight: float | None = None,
    assignee_id: int | None = None,
    start_date: str | None = None,
    due_date: str | None = None,
    notes: str | None = None,
    stage_key: str | None = None,
    position: int | None = None,
) -> int:
    """Add a step to a task (the end of the list unless *position*, 1-based, is given) and return its id. The task
    must not be archived; the assignee must be an active person. The task's progress (and its project's) is
    recomputed in the same transaction and the audit row marks the scope change."""
    session.require_writable()
    conn = session.conn
    task = _live_task(conn, task_id)
    raw = {
        "name": name, "description": description, "weight": weight, "assignee_id": assignee_id,
        "start_date": start_date, "due_date": due_date, "notes": notes, "stage_key": stage_key,
    }  # fmt: skip
    values = _clean_values(conn, raw, None)
    place = _position(position)
    with tx(conn):
        step_id = _insert(session, task, values, place)
        _touch_task(session, task["id"])
        work_progress.refresh_tasks(session, [task["id"]], note="step_added")
    return step_id


@guard
def add_steps(session: WorkspaceSession, task_id: int, names: Sequence[str]) -> list[int]:
    """Add several steps (one per name, appended in order) in one transaction: all or nothing. The checklist-paste
    entry point (the UI splits the text into lines). At most 500 per call."""
    session.require_writable()
    conn = session.conn
    task = _live_task(conn, task_id)
    if isinstance(names, str | bytes) or not isinstance(names, Sequence):
        raise ValidationError("invalid_value", field="names")
    if not names or len(names) > MAX_STEPS_PER_CALL:
        raise ValidationError("invalid_value", field="names")
    cleaned = [_clean_values(conn, {"name": n}, None) for n in names]
    with tx(conn):
        ids = [_insert(session, task, values, None) for values in cleaned]
        _touch_task(session, task["id"])
        work_progress.refresh_tasks(session, [task["id"]], note="step_added")
    return ids


# ------------------------------------------------------------------------------------------------ edit


@guard
def update_step(
    session: WorkspaceSession, step_id: int, changes: Mapping[str, object], *, reason: str | None = None
) -> UpdateResult:
    """Edit a step's own fields (``STEP_EDITABLE``; the state has ``set_step_state``, the place ``move_step``).
    A change of ``weight`` recomputes progress (weighted mode). Returns what changed; nothing is audited when every
    value equals the stored one. ``ValueError`` for a key that is not editable."""
    session.require_writable()
    conn = session.conn
    check_unknown(changes, STEP_EDITABLE, what="step")
    clean = clean_reason(reason)
    step, task = _step_and_task(conn, step_id)
    if step["removed_at"] is not None:
        raise ValidationError("step_removed", id=step["id"])
    values = {k: v for k, v in _clean_values(conn, changes, step).items() if step[k] != v}
    if not values:
        return UpdateResult()
    diff: dict[str, tuple[object, object]] = {k: (step[k], v) for k, v in values.items()}
    with tx(conn):
        data = {**values, "updated_at": store.now()}
        conn.execute(
            "UPDATE step SET " + ", ".join(k + " = ?" for k in data) + " WHERE id = ?", [*data.values(), step["id"]]
        )
        record(session, "task", task["id"], "step_updated", {"step": (step["name"], values.get("name", step["name"])), **diff}, clean)
        _touch_task(session, task["id"])
        if "weight" in values and step["removed_at"] is None:
            work_progress.refresh_tasks(session, [task["id"]], note="step_weight")
    return UpdateResult(diff)


def _check_fraction(task: sqlite3.Row, state: str, fraction: object) -> float:
    """The fraction to store for a new state, from the caller's *fraction* (``None``: the default of that state)."""
    if fraction is None:
        return 1.0 if state == "done" else 0.0
    value = number(fraction, field_name="fraction")
    assert value is not None
    if state == "done":
        if value != 1.0:
            raise ValidationError("invalid_value", field="fraction")
        return 1.0
    if state == "na":
        if value != 0.0:
            raise ValidationError("invalid_value", field="fraction")
        return 0.0
    if not 0.0 <= value < 1.0:
        raise ValidationError("invalid_value", field="fraction")
    if value > 0.0 and task["progress_mode"] != "weighted_steps":
        raise ValidationError("fraction_not_allowed")
    return value


@guard
def set_step_state(
    session: WorkspaceSession,
    step_id: int,
    state: str,
    *,
    fraction: float | None = None,
    reason: str | None = None,
) -> UpdateResult:
    """Set a step ``open`` / ``done`` / ``na`` (see the module docstring for the fraction rule).

    ``done`` stores fraction 1 and ``completed_at``; ``open`` stores *fraction* (default 0: reopening clears partial
    credit) and clears ``completed_at``; ``na`` stores 0. Setting the state a step already has changes nothing unless
    an ``open`` step gets a different *fraction*. The task's and project's progress are recomputed; moving into or out
    of ``na`` is audited as a scope change.
    """
    session.require_writable()
    conn = session.conn
    clean = clean_reason(reason)
    if not isinstance(state, str) or state not in STEP_STATES:
        raise ValidationError("invalid_value", field="state")
    step, task = _step_and_task(conn, step_id)
    if step["removed_at"] is not None:
        raise ValidationError("step_removed", id=step["id"])
    if state == step["state"] and fraction is None:
        return UpdateResult()
    new_fraction = step["fraction"] if (state == step["state"] == "open" and fraction is None) else _check_fraction(task, state, fraction)
    completed_at = store.now() if state == "done" and step["state"] != "done" else (
        step["completed_at"] if state == "done" else None
    )
    values: dict[str, object] = {
        k: v
        for k, v in {"state": state, "fraction": new_fraction, "completed_at": completed_at}.items()
        if step[k] != v
    }
    if not values:
        return UpdateResult()
    diff: dict[str, tuple[object, object]] = {k: (step[k], v) for k, v in values.items()}
    scope = "na" in (step["state"], state) and step["state"] != state
    with tx(conn):
        data = {**values, "updated_at": store.now()}
        conn.execute(
            "UPDATE step SET " + ", ".join(k + " = ?" for k in data) + " WHERE id = ?", [*data.values(), step["id"]]
        )
        record(
            session, "task", task["id"], "step_scope_changed" if scope else "step_state_changed",
            {"step": (step["name"], step["name"]), **{k: v for k, v in diff.items() if k != "completed_at"}}, clean,
        )
        _touch_task(session, task["id"])
        work_progress.refresh_tasks(session, [task["id"]], note="step_scope" if scope else "step_state")
    return UpdateResult(diff)


# ------------------------------------------------------------------------------------------------ remove, restore, order


@guard
def remove_step(session: WorkspaceSession, step_id: int, *, reason: str | None = None) -> bool:
    """Remove a step softly (it stops counting; ``restore_step`` undoes it). ``False`` when it already was removed."""
    session.require_writable()
    conn = session.conn
    clean = clean_reason(reason)
    step, task = _step_and_task(conn, step_id)
    if step["removed_at"] is not None:
        return False
    with tx(conn):
        stamp = store.now()
        conn.execute("UPDATE step SET removed_at = ?, updated_at = ? WHERE id = ?", (stamp, stamp, step["id"]))
        _renumber(conn, task["id"])
        record(session, "task", task["id"], "step_removed", {"step": (step["name"], None), "state": (step["state"], None)}, clean)
        _touch_task(session, task["id"])
        work_progress.refresh_tasks(session, [task["id"]], note="step_removed")
    return True


@guard
def restore_step(session: WorkspaceSession, step_id: int, *, reason: str | None = None) -> bool:
    """Bring a removed step back at the position it had (clamped to the end). ``False`` when it was not removed."""
    session.require_writable()
    conn = session.conn
    clean = clean_reason(reason)
    step, task = _step_and_task(conn, step_id)
    if step["removed_at"] is None:
        return False
    with tx(conn):
        conn.execute("UPDATE step SET removed_at = NULL, updated_at = ? WHERE id = ?", (store.now(), step["id"]))
        _renumber(conn, task["id"], move=step["id"], to=max(step["position"], 1))
        record(session, "task", task["id"], "step_restored", {"step": (None, step["name"]), "state": (None, step["state"])}, clean)
        _touch_task(session, task["id"])
        work_progress.refresh_tasks(session, [task["id"]], note="step_restored")
    return True


def _names(conn: sqlite3.Connection, task_id: int) -> list[str]:
    return [
        r["name"]
        for r in conn.execute(
            "SELECT name FROM step WHERE task_id = ? AND removed_at IS NULL ORDER BY position, id", (task_id,)
        )
    ]


@guard
def move_step(session: WorkspaceSession, step_id: int, position: int) -> bool:
    """Move a live step to a 1-based position (clamped to the list). ``False`` when it is already there. Removed
    steps cannot be moved (``step_removed``)."""
    session.require_writable()
    conn = session.conn
    step, task = _step_and_task(conn, step_id)
    if step["removed_at"] is not None:
        raise ValidationError("step_removed", id=step["id"])
    target = _position(position)
    if target is None:
        raise ValidationError("invalid_value", field="position")
    before = _names(conn, task["id"])
    with tx(conn):
        _renumber(conn, task["id"], move=step["id"], to=target)
        after = _names(conn, task["id"])
        if after == before:
            return False
        conn.execute("UPDATE step SET updated_at = ? WHERE id = ?", (store.now(), step["id"]))
        record(session, "task", task["id"], "steps_reordered", {"order": (before, after)})
        _touch_task(session, task["id"])
    return True


@guard
def reorder_steps(session: WorkspaceSession, task_id: int, ordered_ids: Sequence[int]) -> bool:
    """Put the live steps in the given order: *ordered_ids* must name every live step of the task exactly once
    (``step_reorder_mismatch`` otherwise). ``False`` when the order already is that."""
    session.require_writable()
    conn = session.conn
    task = _live_task(conn, task_id)
    live = [
        r["id"]
        for r in conn.execute(
            "SELECT id FROM step WHERE task_id = ? AND removed_at IS NULL ORDER BY position, id", (task["id"],)
        )
    ]
    if isinstance(ordered_ids, str | bytes) or not isinstance(ordered_ids, Sequence):
        raise ValidationError("step_reorder_mismatch")
    wanted = list(ordered_ids)
    if (
        any(isinstance(i, bool) or not isinstance(i, int) for i in wanted)
        or len(set(wanted)) != len(wanted)
        or set(wanted) != set(live)
    ):
        raise ValidationError("step_reorder_mismatch")
    if wanted == live:
        return False
    before = _names(conn, task["id"])
    with tx(conn):
        for position, step_id in enumerate(wanted, start=1):
            conn.execute("UPDATE step SET position = ? WHERE id = ?", (position, step_id))
        record(session, "task", task["id"], "steps_reordered", {"order": (before, _names(conn, task["id"]))})
        _touch_task(session, task["id"])
    return True
