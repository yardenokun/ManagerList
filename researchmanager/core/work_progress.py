"""Progress caches of tasks and projects: orchestration around the pure engine in ``core/progress.py``.

The engine computes; this module loads the engine's inputs from the database, writes the cache columns and appends
the history. Nothing here re-implements a progress rule.

What is stored, and why it is never typed in
    ``task`` and ``project`` carry cache columns (``progress_pct`` / ``progress_num`` / ``progress_den`` /
    ``progress_basis_txt``, plus ``progress_partial`` on tasks). They are written ONLY by ``refresh_*`` (and
    ``recompute_all``) from the engine's result and are never user-editable; the one number a user types is the
    explicit manual mode (``task.manual_percent`` + ``progress_mode = 'manual'``), which is an *input* of the engine.

    * task cache: ``num`` / ``den`` are the step counts (equal) or weight sums (weighted), ``NULL`` for every other
      basis (binary, manual, completed, cancelled); ``basis_txt`` is ``progress.Basis`` (``progress.basis_label``
      gives the Hebrew label; ``progress_partial`` selects the "includes partial completion" wording).
    * project cache: ``num`` / ``den`` are "tasks used" over "eligible tasks" (the "based on 7 of 9" of the UI) for the
      task basis, completed over counted stages for the stage basis; ``basis_txt`` as above. The full picture (what
      was excluded and why, remaining effort, issues) comes fresh from ``project_progress``.

History
    ``progress_history`` gets a row only when the cached figure really changed (percent, numerator, denominator,
    basis or partial flag) - that is what makes it a scope/progress timeline (adding steps to a half-done task
    changes the denominator even when the percentage happens to stay). ``note`` names the cause (``step_added``,
    ``state``, ``transfer``, ``recompute``...; ``history.note.<note>`` has the Hebrew text). Creating an item
    initialises its cache WITHOUT a history row, so that an item that was only ever created can still be deleted
    (the database refuses to delete an item that has history rows).

Stage-based projects
    The runtime that writes ``workflow_instance`` / ``stage_instance`` is another module; this one only READS them.
    A project without an instance (or whose instance was cancelled) has no stage figure: N/A, never 0. Whoever writes
    stage instances must call ``refresh_project_chain`` afterwards.

Everything that writes runs inside the caller's transaction (a nested savepoint when there is one, its own otherwise)
and refuses a read-only session.
"""

# ruff: noqa: S608  (SQL text is built from fixed identifiers and "?" lists only; every value is a parameter)
from __future__ import annotations

import math
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from researchmanager.core import progress
from researchmanager.core.progress import (
    ProjectNode,
    ProjectProgress,
    StageInput,
    StepInput,
    TaskInput,
    TaskProgress,
)
from researchmanager.core.work_common import DB_INT_MAX, DB_INT_MIN, NUMBER_LIMIT, ident, require_row
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.core import store

__all__ = [
    "Cache",
    "CacheMismatch",
    "RecomputeReport",
    "check_caches",
    "load_project_node",
    "load_stage_inputs",
    "load_task_input",
    "load_task_inputs",
    "project_progress",
    "recompute_all",
    "refresh_project_chain",
    "refresh_projects",
    "refresh_task",
    "refresh_tasks",
    "task_progress_of",
]

_CHUNK = 400  # ids per ``IN (...)`` query (SQLite's variable limit is far higher; this keeps statements small)
_SUBTREE_CTE = (
    "WITH RECURSIVE sub(id) AS (SELECT id FROM project WHERE id IN ({roots}) UNION SELECT p.id FROM project p "
    "JOIN sub ON p.parent_id = sub.id) "
)
_ALL_SUBTREES_CTE = (
    "WITH RECURSIVE sub(id) AS (SELECT id FROM project WHERE parent_id IS NULL UNION SELECT p.id FROM project p "
    "JOIN sub ON p.parent_id = sub.id) "
)
_PROJECT_COLUMNS = (
    "p.id, p.parent_id, p.state, p.archived_at, p.progress_basis, p.progress_weighting, p.progress_pct, "
    "p.progress_num, p.progress_den, p.progress_basis_txt"
)


# ------------------------------------------------------------------------------------------------ values


@dataclass(frozen=True)
class Cache:
    """The cached figure of one task / project (what the cache columns hold)."""

    pct: float | None
    num: float | None
    den: float | None
    basis: str
    partial: bool = False


@dataclass(frozen=True)
class CacheMismatch:
    """A stored cache that differs from a fresh computation (``recompute_all`` repairs it)."""

    kind: str  # "task" | "project"
    entity_id: int
    stored: Cache
    fresh: Cache


@dataclass(frozen=True)
class RecomputeReport:
    tasks_checked: int
    tasks_repaired: int
    projects_checked: int
    projects_repaired: int


def _task_cache(result: TaskProgress) -> Cache:
    return Cache(result.percent, result.numerator, result.denominator, result.basis.value, result.partial)


def _project_cache(result: ProjectProgress) -> Cache:
    if result.aggregate is not None:
        aggregate = result.aggregate
        return Cache(
            aggregate.percent, float(aggregate.denominators.used), float(aggregate.denominators.eligible),
            aggregate.basis.value,
        )
    stage = result.stage
    assert stage is not None  # ProjectProgress guarantees exactly one metric
    return Cache(stage.percent, float(stage.completed), float(stage.counted), stage.basis.value)


def _stored_cache(row: sqlite3.Row, *, partial: bool) -> Cache:
    return Cache(
        row["progress_pct"], row["progress_num"], row["progress_den"], row["progress_basis_txt"] or "",
        bool(row["progress_partial"]) if partial else False,
    )


# ------------------------------------------------------------------------------------------------ loading inputs


def _chunks(ids: Sequence[int]) -> Iterable[Sequence[int]]:
    for start in range(0, len(ids), _CHUNK):
        yield ids[start : start + _CHUNK]


def _marks(count: int) -> str:
    return ", ".join("?" for _ in range(count))


def _clean_ids(values: object, name: str, *, skip_none: bool = False) -> list[int]:
    """Distinct ids in the order given. A value that is not an id (or not a list of them) is ``invalid_value``; an id
    no row can have (beyond SQLite's 64-bit range) is dropped like any other unknown id."""
    if isinstance(values, str | bytes | Mapping) or not isinstance(values, Iterable):
        raise ValidationError("invalid_value", field=name)
    found: dict[int, None] = {}
    for value in values:
        if value is None and skip_none:
            continue
        number = ident(value, name)
        if DB_INT_MIN <= number <= DB_INT_MAX:
            found[number] = None
    return list(found)


def load_task_inputs(conn: sqlite3.Connection, task_ids: Sequence[int] | None = None) -> dict[int, TaskInput]:
    """Engine inputs (task + its steps, removed ones flagged) for the given tasks, or for every task.

    Unknown ids are simply absent from the result. Read-only; works on read-only sessions.
    """
    tasks: list[sqlite3.Row] = []
    steps: list[sqlite3.Row] = []
    task_sql = "SELECT id, state, progress_mode, manual_percent, archived_at, estimated_effort_h, agg_weight FROM task"
    step_sql = "SELECT task_id, state, fraction, weight, removed_at FROM step"
    if task_ids is None:
        tasks = conn.execute(task_sql).fetchall()
        steps = conn.execute(step_sql + " ORDER BY task_id, position, id").fetchall()
    else:
        for chunk in _chunks(_clean_ids(task_ids, "task_ids")):
            marks = _marks(len(chunk))
            tasks += conn.execute(task_sql + " WHERE id IN (" + marks + ")", tuple(chunk)).fetchall()  # noqa: S608
            steps += conn.execute(  # noqa: S608
                step_sql + " WHERE task_id IN (" + marks + ") ORDER BY task_id, position, id", tuple(chunk)
            ).fetchall()
    by_task: dict[int, list[StepInput]] = {}
    for row in steps:
        by_task.setdefault(row["task_id"], []).append(
            StepInput(row["state"], row["fraction"], row["weight"], row["removed_at"] is not None)
        )
    return {
        row["id"]: TaskInput(
            id=row["id"],
            state=row["state"],
            mode=row["progress_mode"],
            steps=tuple(by_task.get(row["id"], ())),
            manual_percent=row["manual_percent"],
            archived=row["archived_at"] is not None,
            estimated_effort_h=row["estimated_effort_h"],
            agg_weight=row["agg_weight"],
        )
        for row in tasks
    }


def load_task_input(conn: sqlite3.Connection, task_id: int) -> TaskInput:
    """One task with its steps as engine input. ``entity_not_found`` for an unknown id."""
    require_row(conn, "task", task_id, "task_id")
    return load_task_inputs(conn, [task_id])[task_id]


def load_stage_inputs(conn: sqlite3.Connection, project_id: int) -> list[StageInput]:
    """The stage visits of a project's workflow instance (read only). A project without an instance, or with a
    cancelled one, has none."""
    known = _clean_ids([project_id], "project_id")
    rows = (
        conn.execute(
            "SELECT si.stage_key, si.status, si.visit_no, sd.is_optional FROM workflow_instance wi"
            " JOIN stage_instance si ON si.instance_id = wi.id JOIN stage_def sd ON sd.id = si.stage_def_id"
            " WHERE wi.project_id = ? AND wi.status <> 'cancelled' ORDER BY si.stage_key, si.visit_no",
            (known[0],),
        ).fetchall()
        if known
        else []
    )
    return [StageInput(r["stage_key"], r["status"], bool(r["is_optional"]), r["visit_no"]) for r in rows]


@dataclass
class _Forest:
    """Projects, their direct tasks and the engine inputs of those tasks, for one or several project trees."""

    rows: dict[int, sqlite3.Row]
    children: dict[int, list[int]]
    task_ids: dict[int, list[int]]
    inputs: dict[int, TaskInput]


def _load_forest(conn: sqlite3.Connection, roots: Sequence[int] | None) -> _Forest:
    """Load the subtrees of *roots* (every project when ``None``)."""
    if roots is None:
        cte, params = _ALL_SUBTREES_CTE, ()
    else:
        cte, params = _SUBTREE_CTE.format(roots=_marks(len(roots))), tuple(roots)
    rows = {
        r["id"]: r
        for r in conn.execute(
            cte + "SELECT " + _PROJECT_COLUMNS + " FROM project p WHERE p.id IN (SELECT id FROM sub) ORDER BY p.id",  # noqa: S608
            params,
        )
    }
    children: dict[int, list[int]] = {pid: [] for pid in rows}
    for pid, row in rows.items():
        if row["parent_id"] in children:
            children[row["parent_id"]].append(pid)
    task_ids: dict[int, list[int]] = {pid: [] for pid in rows}
    task_rows = conn.execute(
        cte + "SELECT t.id, t.project_id FROM task t WHERE t.project_id IN (SELECT id FROM sub) ORDER BY t.id",  # noqa: S608
        params,
    ).fetchall()
    for r in task_rows:
        task_ids[r["project_id"]].append(r["id"])
    inputs = load_task_inputs(conn, [r["id"] for r in task_rows]) if roots is not None else load_task_inputs(conn)
    return _Forest(rows, children, task_ids, inputs)


def _build_nodes(forest: _Forest) -> dict[int, ProjectNode]:
    """A ``ProjectNode`` for every project of the forest, built bottom-up without recursion."""
    order: list[int] = [pid for pid, row in forest.rows.items() if row["parent_id"] not in forest.rows]
    for pid in order:  # breadth-first: the list grows while it is walked
        order.extend(forest.children[pid])
    nodes: dict[int, ProjectNode] = {}
    for pid in reversed(order):
        row = forest.rows[pid]
        nodes[pid] = ProjectNode(
            id=pid,
            tasks=tuple(forest.inputs[tid] for tid in forest.task_ids[pid] if tid in forest.inputs),
            children=tuple(nodes[child] for child in forest.children[pid]),
            state=row["state"],
            archived=row["archived_at"] is not None,
        )
    return nodes


def _compute_project(conn: sqlite3.Connection, forest: _Forest, nodes: dict[int, ProjectNode], pid: int) -> ProjectProgress:
    row = forest.rows[pid]
    if row["progress_basis"] == "stages":
        return progress.project_progress("stages", stages=load_stage_inputs(conn, pid))
    return progress.project_progress("tasks", tree=nodes[pid], weighting=row["progress_weighting"])


def load_project_node(conn: sqlite3.Connection, project_id: int) -> ProjectNode:
    """The subtree of a project (nested sub-projects, their tasks and steps) as engine input."""
    require_row(conn, "project", project_id, "project_id")
    forest = _load_forest(conn, [project_id])
    return _build_nodes(forest)[project_id]


def task_progress_of(conn: sqlite3.Connection, task_id: int) -> TaskProgress:
    """A task's progress computed fresh from its data (including ``issues``: a completed task with open steps
    is REPORTED here as ``completed_open_steps``, never corrected)."""
    return progress.task_progress(load_task_input(conn, task_id))


def project_progress(conn: sqlite3.Connection, project_id: int) -> ProjectProgress:
    """A project's headline progress computed fresh (not from the cache), with every denominator for the UI
    ("based on 7 of 9": ``result.aggregate.denominators``; ``progress.aggregate_detail_lines`` words them).

    Respects the project's ``progress_basis`` (tasks | stages) and ``progress_weighting``. Read only.
    """
    require_row(conn, "project", project_id, "project_id")
    forest = _load_forest(conn, [project_id])
    return _compute_project(conn, forest, _build_nodes(forest), project_id)


# ------------------------------------------------------------------------------------------------ writing the caches


def _hist_number(value: float | None) -> float | None:
    """History columns are bounded (finite, below 1e15); a larger or non-finite sum is stored as unknown."""
    if value is None or not math.isfinite(value) or value >= NUMBER_LIMIT or value < 0:
        return None
    return value


def _append_history(
    session: WorkspaceSession, kind: str, entity_id: int, value: Cache, note: str | None
) -> None:
    session.conn.execute(
        "INSERT INTO progress_history (entity_kind, entity_id, occurred_at, percent, numerator, denominator, basis, note)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, entity_id, store.now(), value.pct, _hist_number(value.num), _hist_number(value.den), value.basis, note),
    )


def _write_task(session: WorkspaceSession, row: sqlite3.Row, fresh: Cache, note: str | None, history: bool) -> bool:
    if _stored_cache(row, partial=True) == fresh:
        return False
    session.conn.execute(
        "UPDATE task SET progress_pct = ?, progress_num = ?, progress_den = ?, progress_basis_txt = ?,"
        " progress_partial = ? WHERE id = ?",
        (fresh.pct, fresh.num, fresh.den, fresh.basis, int(fresh.partial), row["id"]),
    )
    if history:
        _append_history(session, "task", row["id"], fresh, note)
    return True


def _write_project(session: WorkspaceSession, row: sqlite3.Row, fresh: Cache, note: str | None, history: bool) -> bool:
    if _stored_cache(row, partial=False) == fresh:
        return False
    session.conn.execute(
        "UPDATE project SET progress_pct = ?, progress_num = ?, progress_den = ?, progress_basis_txt = ? WHERE id = ?",
        (fresh.pct, fresh.num, fresh.den, fresh.basis, row["id"]),
    )
    if history:
        _append_history(session, "project", row["id"], fresh, note)
    return True


_TASK_CACHE_SQL = (
    "SELECT id, progress_pct, progress_num, progress_den, progress_basis_txt, progress_partial FROM task"
)


def refresh_task(session: WorkspaceSession, task_id: int, *, note: str | None = None, history: bool = True) -> bool:
    """Recompute one task's cache from its data. Appends a ``progress_history`` row only when the figure changed
    (and *history* is true: a freshly created task initialises its cache without one). Returns True when the cache
    changed. Does NOT touch the project chain (``refresh_tasks`` does)."""
    session.require_writable()
    conn = session.conn
    wanted = _clean_ids([task_id], "task_id")
    row = conn.execute(_TASK_CACHE_SQL + " WHERE id = ?", (wanted[0],)).fetchone() if wanted else None
    if row is None:
        return False
    fresh = _task_cache(progress.task_progress(load_task_inputs(conn, [row["id"]])[row["id"]]))
    with tx(conn):
        return _write_task(session, row, fresh, note, history)


def _chain_ids(conn: sqlite3.Connection, project_ids: Sequence[int]) -> list[int]:
    """The given projects and all their ancestors (each once)."""
    if not project_ids:
        return []
    found: dict[int, None] = {}
    for chunk in _chunks(list(dict.fromkeys(project_ids))):
        sql = (
            "WITH RECURSIVE up(id, parent_id) AS (SELECT id, parent_id FROM project WHERE id IN (" + _marks(len(chunk))
            + ") UNION SELECT p.id, p.parent_id FROM project p JOIN up ON p.id = up.parent_id) SELECT id FROM up"
        )
        found.update((r["id"], None) for r in conn.execute(sql, tuple(chunk)))
    return list(found)


def _roots_of(conn: sqlite3.Connection, chain: Sequence[int]) -> list[int]:
    roots: list[int] = []
    for chunk in _chunks(list(chain)):
        sql = "SELECT id FROM project WHERE parent_id IS NULL AND id IN (" + _marks(len(chunk)) + ")"  # noqa: S608
        roots += [r["id"] for r in conn.execute(sql, tuple(chunk))]
    return roots


def refresh_projects(
    session: WorkspaceSession, project_ids: Iterable[int | None], *, note: str | None = None, history: bool = True
) -> list[int]:
    """Recompute the cache of every given project and of all its ancestors (each once). Returns the ids whose
    cache changed. Unknown / ``None`` ids are skipped. The figures come from the raw task data, so the order does
    not matter and nothing is counted twice across nested projects."""
    session.require_writable()
    conn = session.conn
    wanted = _clean_ids(project_ids, "project_ids", skip_none=True)
    changed: list[int] = []
    with tx(conn):
        chain = _chain_ids(conn, wanted)
        if not chain:
            return changed
        roots = _roots_of(conn, chain)
        forest = _load_forest(conn, roots)
        nodes = _build_nodes(forest)
        for pid in chain:
            if pid not in forest.rows:  # damaged parent ring: unreachable from any root
                continue
            fresh = _project_cache(_compute_project(conn, forest, nodes, pid))
            if _write_project(session, forest.rows[pid], fresh, note, history):
                changed.append(pid)
    return changed


def refresh_project_chain(
    session: WorkspaceSession, project_id: int | None, *, note: str | None = None, history: bool = True
) -> list[int]:
    """Recompute a project and every ancestor (respecting each one's ``progress_basis`` and ``progress_weighting``).
    Returns the ids whose cache changed."""
    return refresh_projects(session, [project_id], note=note, history=history)


def refresh_tasks(
    session: WorkspaceSession,
    task_ids: Iterable[int],
    *,
    note: str | None = None,
    history: bool = True,
    extra_projects: Iterable[int | None] = (),
    project_history: bool | None = None,
) -> None:
    """Refresh the caches of several tasks and then, once, the chains of their projects plus *extra_projects*
    (typically the project a task just left). One call after a bulk edit costs one chain load per project tree."""
    session.require_writable()
    conn = session.conn
    ids = _clean_ids(task_ids, "task_ids")
    with tx(conn):
        inputs = load_task_inputs(conn, ids)
        rows = {}
        for chunk in _chunks(ids):
            sql = _TASK_CACHE_SQL + " WHERE id IN (" + _marks(len(chunk)) + ")"  # noqa: S608
            rows.update({r["id"]: r for r in conn.execute(sql, tuple(chunk))})
        for task_id in ids:
            if task_id in rows and task_id in inputs:
                fresh = _task_cache(progress.task_progress(inputs[task_id]))
                _write_task(session, rows[task_id], fresh, note, history)
        projects: list[int | None] = list(extra_projects)
        for chunk in _chunks(ids):
            sql = "SELECT DISTINCT project_id FROM task WHERE project_id IS NOT NULL AND id IN (" + _marks(len(chunk)) + ")"  # noqa: S608
            projects += [r["project_id"] for r in conn.execute(sql, tuple(chunk))]
        refresh_projects(
            session, projects, note=note, history=history if project_history is None else project_history
        )


# ------------------------------------------------------------------------------------------------ repair and audit


def check_caches(conn: sqlite3.Connection) -> list[CacheMismatch]:
    """Every task / project whose stored cache differs from a fresh computation. Read only (nothing is repaired).

    An empty list is the invariant the services maintain: *cache == fresh computation* after every operation.
    """
    mismatches: list[CacheMismatch] = []
    inputs = load_task_inputs(conn)
    for row in conn.execute(_TASK_CACHE_SQL + " ORDER BY id"):
        fresh = _task_cache(progress.task_progress(inputs[row["id"]]))
        stored = _stored_cache(row, partial=True)
        if stored != fresh:
            mismatches.append(CacheMismatch("task", row["id"], stored, fresh))
    forest = _load_forest(conn, None)
    nodes = _build_nodes(forest)
    for pid in sorted(forest.rows):
        fresh = _project_cache(_compute_project(conn, forest, nodes, pid))
        stored = _stored_cache(forest.rows[pid], partial=False)
        if stored != fresh:
            mismatches.append(CacheMismatch("project", pid, stored, fresh))
    return mismatches


def recompute_all(session: WorkspaceSession) -> RecomputeReport:
    """Repair: recompute every task and project cache. A cache that was wrong is corrected and gets a
    ``progress_history`` row with the note ``recompute``; correct caches are left alone (no history noise)."""
    session.require_writable()
    conn = session.conn
    repaired_tasks = repaired_projects = 0
    with tx(conn):
        inputs = load_task_inputs(conn)
        task_rows = conn.execute(_TASK_CACHE_SQL + " ORDER BY id").fetchall()
        for row in task_rows:
            fresh = _task_cache(progress.task_progress(inputs[row["id"]]))
            repaired_tasks += _write_task(session, row, fresh, "recompute", True)
        forest = _load_forest(conn, None)
        nodes = _build_nodes(forest)
        for pid in sorted(forest.rows):
            fresh = _project_cache(_compute_project(conn, forest, nodes, pid))
            repaired_projects += _write_project(session, forest.rows[pid], fresh, "recompute", True)
    return RecomputeReport(len(task_rows), repaired_tasks, len(forest.rows), repaired_projects)
