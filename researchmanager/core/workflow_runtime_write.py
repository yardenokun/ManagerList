"""Workflow runtime - low-level row writers shared by the operations (``workflow_runtime``) and the migration.

Each function does ONE kind of write on the caller's connection, inside the caller's transaction, with parameterised
static SQL. They do no validation of the business rules (the callers do) and write no audit rows (the callers write
one audit row per operation). Operation modules call them as ``w.<name>`` so that tests can patch a single writer
to force a failure midway and prove the rollback.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

from researchmanager.core.audit import new_uid
from researchmanager.core.workflow_defs_model import StageInfo
from researchmanager.core.workflow_runtime_model import Visit

VISIT_DETAIL_COLUMNS = frozenset({"owner_person_id", "notes", "planned_start", "planned_due"})

_SET_STATUS = (
    "UPDATE stage_instance SET status = ?, updated_at = ?, started_at = COALESCE(?, started_at), "
    "completed_at = COALESCE(?, completed_at) WHERE id = ?"
)


def set_visit_status(
    conn: sqlite3.Connection,
    visit_id: int,
    status: str,
    stamp: str,
    *,
    started_at: str | None = None,
    completed_at: str | None = None,
) -> None:
    """Change the status of one visit. ``started_at`` / ``completed_at`` are only ever set, never cleared."""
    conn.execute(_SET_STATUS, (status, stamp, started_at, completed_at, visit_id))


def insert_instance(conn: sqlite3.Connection, kind: str, entity_id: int, version_id: int, stamp: str) -> int:
    """The ``workflow_instance`` row of a task / project, ``active`` and pinned to ``version_id``."""
    column = "task_id" if kind == "task" else "project_id"
    cur = conn.execute(
        "INSERT INTO workflow_instance (uid, " + column + ", version_id, status, started_at, created_at, updated_at) "  # noqa: S608
        "VALUES (?,?,?,?,?,?,?)",
        (new_uid(), entity_id, version_id, "active", stamp, stamp, stamp),
    )
    return int(cur.lastrowid or 0)


def insert_visit(
    conn: sqlite3.Connection,
    instance_id: int,
    stage: StageInfo,
    visit_no: int,
    status: str,
    stamp: str,
    *,
    planned_start: str | None = None,
    planned_due: str | None = None,
) -> int:
    """Create a ``stage_instance`` row for ``stage`` (a stage of the instance's pinned version)."""
    cur = conn.execute(
        "INSERT INTO stage_instance (uid, instance_id, stage_def_id, stage_key, visit_no, status, planned_start, "
        "planned_due, started_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            new_uid(), instance_id, stage.id, stage.stage_key, visit_no, status, planned_start, planned_due,
            stamp if status == "active" else None, stamp, stamp,
        ),
    )
    return int(cur.lastrowid or 0)


def insert_deliverable(
    conn: sqlite3.Connection, visit_id: int, deliverable_def_id: int, stamp: str, owner_person_id: int | None = None
) -> int:
    """One ``missing`` deliverable instance of a visit."""
    cur = conn.execute(
        "INSERT INTO deliverable_instance (uid, stage_instance_id, deliverable_def_id, status, owner_person_id, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (new_uid(), visit_id, deliverable_def_id, "missing", owner_person_id, stamp, stamp),
    )
    return int(cur.lastrowid or 0)


def insert_deliverables(
    conn: sqlite3.Connection,
    visit_id: int,
    stage: StageInfo,
    stamp: str,
    owners: Mapping[str, int | None] | None = None,
) -> int:
    """One ``missing`` deliverable instance per deliverable definition of ``stage``. ``owners`` (lineage -> person)
    carries the owner of a deliverable over from an earlier visit. Returns how many were created."""
    for deliverable in stage.deliverables:
        insert_deliverable(conn, visit_id, deliverable.id, stamp, (owners or {}).get(deliverable.lineage))
    return len(stage.deliverables)


def latest_visit_row(conn: sqlite3.Connection, instance_id: int, stage_key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, visit_no, status FROM stage_instance WHERE instance_id = ? AND stage_key = ? "
        "ORDER BY visit_no DESC LIMIT 1",
        (instance_id, stage_key),
    ).fetchone()


def enter_stage(conn: sqlite3.Connection, instance_id: int, stage: StageInfo, stamp: str) -> int:
    """Make ``stage`` the active one and return its visit id.

    The stage's latest visit is activated when it is still ``pending``. Otherwise (it was worked before) a NEW visit
    is created: a ``completed`` or ``skipped`` earlier visit becomes ``superseded`` (replaced), a ``returned`` one
    stays as it is. The caller deactivates the previous active visit first (one active visit per instance)."""
    latest = latest_visit_row(conn, instance_id, stage.stage_key)
    if latest is not None and latest["status"] == "pending":
        set_visit_status(conn, latest["id"], "active", stamp, started_at=stamp)
        return int(latest["id"])
    if latest is not None and latest["status"] in ("completed", "skipped"):
        set_visit_status(conn, latest["id"], "superseded", stamp)
    visit_id = insert_visit(
        conn, instance_id, stage, (latest["visit_no"] + 1) if latest else 1, "active", stamp
    )
    insert_deliverables(conn, visit_id, stage, stamp)
    return visit_id


def new_pending_visit(conn: sqlite3.Connection, instance_id: int, stage: StageInfo, previous: Visit, stamp: str) -> int:
    """The next visit of a stage that is being worked again (rework / reopen): ``pending``, deliverables ``missing``
    but with the same owners as before. The earlier visit is closed by the caller."""
    owners = {
        row["lineage_uid"].split("~", 1)[0]: row["owner_person_id"]
        for row in conn.execute(
            "SELECT dd.uid AS lineage_uid, di.owner_person_id FROM deliverable_instance di "
            "JOIN deliverable_def dd ON dd.id = di.deliverable_def_id WHERE di.stage_instance_id = ?",
            (previous.id,),
        )
    }
    visit_id = insert_visit(conn, instance_id, stage, previous.visit_no + 1, "pending", stamp)
    insert_deliverables(conn, visit_id, stage, stamp, owners)
    return visit_id


def insert_event(
    conn: sqlite3.Connection,
    instance_id: int,
    kind: str,
    stamp: str,
    actor: str,
    *,
    from_key: str | None = None,
    to_key: str | None = None,
    reason: str | None = None,
    overrides: Mapping[str, object] | None = None,
) -> int:
    """Append a ``transition_event`` (start, advance, skip, branch, rework, reopen, hold, resume, complete, cancel)."""
    cur = conn.execute(
        "INSERT INTO transition_event (instance_id, from_stage_key, to_stage_key, kind, occurred_at, actor_label, "
        "reason, overrides_json) VALUES (?,?,?,?,?,?,?,?)",
        (
            instance_id, from_key, to_key, kind, stamp, actor, reason,
            json.dumps(overrides, ensure_ascii=False) if overrides else None,
        ),
    )
    return int(cur.lastrowid or 0)


def insert_decision(
    conn: sqlite3.Connection,
    visit_id: int,
    gate_id: int,
    decision: str,
    stamp: str,
    actor: str,
    *,
    comment: str | None = None,
    override_reason: str | None = None,
) -> int:
    """Append a ``gate_decision``."""
    cur = conn.execute(
        "INSERT INTO gate_decision (uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label, comment, "
        "override_reason) VALUES (?,?,?,?,?,?,?,?)",
        (new_uid(), visit_id, gate_id, decision, stamp, actor, comment, override_reason),
    )
    return int(cur.lastrowid or 0)


def touch_instance(
    conn: sqlite3.Connection, instance_id: int, stamp: str, *, status: str | None = None, ended: str | None = None,
    reopened: bool = False,
) -> None:
    """Set ``updated_at`` and optionally the status / ``ended_at`` (``reopened`` clears ``ended_at``). The task /
    project the instance belongs to is modified as well, so its ``updated_at`` moves too."""
    conn.execute(
        "UPDATE workflow_instance SET updated_at = ?, status = COALESCE(?, status), "
        "ended_at = CASE WHEN ? THEN NULL ELSE COALESCE(?, ended_at) END WHERE id = ?",
        (stamp, status, int(reopened), ended, instance_id),
    )
    row = conn.execute("SELECT task_id, project_id FROM workflow_instance WHERE id = ?", (instance_id,)).fetchone()
    if row is not None:
        touch_entity(conn, "task" if row["task_id"] is not None else "project", row["task_id"] or row["project_id"], stamp)


# ------------------------------------------------------------------------------------------------ steps


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def strictly_after(previous: str | None, stamp: str) -> str:
    """``stamp``, or one microsecond after ``previous`` when the clock has not moved past it (a coarse system clock
    ticks only every few milliseconds, and two modifications inside one tick must still be told apart): the
    ``updated_at`` of a task / project then strictly increases with every modification."""
    if previous is None:
        return stamp
    try:
        later = _moment(previous) + timedelta(microseconds=1)
        return stamp if _moment(stamp) >= later else later.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        return stamp


def touch_entity(conn: sqlite3.Connection, kind: str, entity_id: int, stamp: str) -> None:
    """The task / project was modified by the engine: move its ``updated_at`` (recently-changed lists read it) to
    ``stamp``, or just past its current value if the clock has not advanced."""
    table = "task" if kind == "task" else "project"
    row = conn.execute("SELECT updated_at FROM " + table + " WHERE id = ?", (entity_id,)).fetchone()  # noqa: S608
    if row is not None:
        conn.execute(
            "UPDATE " + table + " SET updated_at = ? WHERE id = ?",  # noqa: S608 - fixed names
            (strictly_after(row[0], stamp), entity_id),
        )


def next_step_position(conn: sqlite3.Connection, task_id: int) -> int:
    """The position after the LIVE steps: the steps service keeps live positions dense (1..n) and a removed step
    keeps the number it had, so the maximum over all rows would leave a gap behind a removed trailing step."""
    row = conn.execute(
        "SELECT COALESCE(MAX(position), 0) FROM step WHERE task_id = ? AND removed_at IS NULL", (task_id,)
    ).fetchone()
    return int(row[0]) + 1


def insert_step(
    conn: sqlite3.Connection, task_id: int, stage_key: str, name: str, description: str | None,
    weight: float | None, position: int, stamp: str,
) -> int:
    """One open task step generated from a step template (it carries the stage key)."""
    cur = conn.execute(
        "INSERT INTO step (uid, task_id, name, description, position, state, fraction, weight, stage_key, "
        "created_at, updated_at) VALUES (?,?,?,?,?,'open',0,?,?,?,?)",
        (new_uid(), task_id, name, description, position, weight, stage_key, stamp, stamp),
    )
    return int(cur.lastrowid or 0)


def _names_of(conn: sqlite3.Connection, task_id: int, stage_key: str, state: str) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM step WHERE task_id = ? AND stage_key = ? AND state = ? AND removed_at IS NULL "
        "ORDER BY position, id",
        (task_id, stage_key, state),
    )
    return [r[0] for r in rows]


def mark_steps_not_applicable(conn: sqlite3.Connection, task_id: int, stage_key: str, stamp: str) -> list[str]:
    """Open steps of a skipped optional stage stop counting (state ``na``, partial credit cleared exactly as the
    steps service does). Returns the names of the steps that changed."""
    names = _names_of(conn, task_id, stage_key, "open")
    conn.execute(
        "UPDATE step SET state = 'na', fraction = 0, updated_at = ? "
        "WHERE task_id = ? AND stage_key = ? AND state = 'open' AND removed_at IS NULL",
        (stamp, task_id, stage_key),
    )
    return names


def reopen_steps(conn: sqlite3.Connection, task_id: int, stage_keys: Sequence[str], stamp: str) -> list[str]:
    """Done steps of the stages being redone become open again (their completion stays in the audit log). Returns
    the names of the steps that changed."""
    names: list[str] = []
    for key in stage_keys:
        names += _names_of(conn, task_id, key, "done")
        conn.execute(
            "UPDATE step SET state = 'open', fraction = 0, completed_at = NULL, updated_at = ? "
            "WHERE task_id = ? AND stage_key = ? AND state = 'done' AND removed_at IS NULL",
            (stamp, task_id, key),
        )
    return names


def update_visit_details(conn: sqlite3.Connection, visit_id: int, values: Mapping[str, object], stamp: str) -> None:
    """Set the person-editable columns of a visit (owner, notes, planned dates); ``values`` keys are fixed names
    chosen by the caller from ``VISIT_DETAIL_COLUMNS``."""
    unknown = set(values) - VISIT_DETAIL_COLUMNS
    if unknown:
        raise ValueError(f"not a visit detail: {sorted(unknown)}")
    data = {**values, "updated_at": stamp}
    sql = "UPDATE stage_instance SET " + ", ".join(k + " = ?" for k in data) + " WHERE id = ?"  # noqa: S608
    conn.execute(sql, [*data.values(), visit_id])


def relink_visit(conn: sqlite3.Connection, visit_id: int, stage: StageInfo, stamp: str | None) -> None:
    """Point a visit at the same stage (same key) of another version of the definition (migration). ``stamp=None``
    leaves ``updated_at`` alone: for a finished visit it is the moment the visit ended."""
    conn.execute(
        "UPDATE stage_instance SET stage_def_id = ?, updated_at = COALESCE(?, updated_at) WHERE id = ?",
        (stage.id, stamp, visit_id),
    )


def relink_deliverable(
    conn: sqlite3.Connection, deliverable_instance_id: int, deliverable_def_id: int, stamp: str | None
) -> None:
    """Point a deliverable instance at the definition of the same lineage in the visit's (new) stage (``stamp=None``
    leaves ``updated_at`` alone)."""
    conn.execute(
        "UPDATE deliverable_instance SET deliverable_def_id = ?, updated_at = COALESCE(?, updated_at) WHERE id = ?",
        (deliverable_def_id, stamp, deliverable_instance_id),
    )
