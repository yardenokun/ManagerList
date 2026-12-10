"""Project service: nested projects (sub-projects), editing, states, moving, archive/restore, delete, deep copy,
people, tags, relations and the list / tree reads.

Qt-free. Mutations take a ``WorkspaceSession`` and refuse a read-only one before any I/O; every mutation is one
transaction (a savepoint when nested) that also refreshes the progress caches of the project and of its ancestors
(``core/work_progress.py``). Reads take a connection.

Decisions (each is covered by a test in ``tests/test_projects.py``)

* **Nesting**: any depth up to ``MAX_PROJECT_DEPTH`` (a root project is level 1). A sub-project is simply a project
  with a ``parent_id``; whether a work type fits is decided by its ``applies_project`` / ``applies_subproject`` flags.
  Names are unique among the ACTIVE siblings of one parent (``duplicate_name``), compared with the same Hebrew
  normalisation as everywhere (niqqud, final letters and case ignored).
* **Parents**: an archived parent takes no new sub-projects and no moves into it (``container_archived``); a move
  that would make a project its own ancestor is ``cycle``; one that would exceed the depth limit is ``depth_limit``.
* **States** follow the task rules (completing sets ``completed_at`` and, when empty, ``actual_finish`` with the
  reserved automatic reason). A project's state never changes its tasks' states and vice versa: the progress engine
  reports contradictions (``project_completed_open_tasks``...), nothing is auto-fixed.
* **Archive** is independent of the state. A project that still has active sub-projects or tasks is refused
  (``has_active_items`` with the counts) unless ``include_descendants=True``, which archives every active descendant project and
  task in the same transaction under ONE timestamp. ``restore_project(include_descendants=True)`` brings back exactly the items
  archived with that timestamp, so things archived earlier, on their own, stay archived. Restoring needs a live
  parent (``container_archived``) and a free name (``duplicate_name``).
* **Delete** only an empty project without history: no tasks or sub-projects (``in_use``, archived ones count), no
  progress / deadline history or audit row beyond its creation (``has_history``), no workflow instance (``in_use``).
* **Deep copy** (``duplicate_project``) copies the ACTIVE structure: sub-projects, their tasks (definition, people,
  tags, custom values, steps reset to open) and the dependencies between copied tasks. It copies no history,
  comments, relations, dates (unless ``keep_dates``), workflow instance or deadline-policy override, and everything
  starts ``not_started``.
* **Reclassification** (``set_work_type``): custom-field values of the previous type stay stored (hidden, restored
  when the type comes back); the new type's empty fields get their defaults.
* **Relations** between projects are symmetric, stored once per pair, with an optional note.
"""

# ruff: noqa: S608  (SQL text is built from fixed identifiers and "?" lists only; every value is a parameter)
from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final

from researchmanager.core import deadlines, store, tasks, work_common as common, work_progress, worktypes
from researchmanager.core.audit import new_uid
from researchmanager.core.classification import name_key
from researchmanager.core.constants import DATE_FIELDS, PROJECT_PROGRESS_BASIS, PROJECT_WEIGHTING, STATES
from researchmanager.core.deadlines import DeadlineInput, DeadlineResult, PolicyBook
from researchmanager.core.work_common import (
    KEEP,
    NAME_MAX,
    UpdateResult,
    as_today,
    check_refs,
    check_unknown,
    check_work_type_applies,
    clean_reason,
    date_rows,
    db_ident,
    date_warnings,
    default_baseline,
    diff_of,
    guard,
    has_history,
    id_list,
    ident,
    insert_row,
    iso_date,
    line,
    multiline,
    number,
    optional_ident,
    paging,
    plan_state,
    project_paths,
    record,
    require_live,
    require_row,
    resolve_state_and_label,
    search_pattern,
    search_words,
    shown_changes,
    update_columns,
    write_deadline_rows,
)
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

__all__ = [
    "AUDIT_OPERATIONS",
    "MAX_PROJECT_DEPTH",
    "PROJECT_EDITABLE",
    "ActiveItems",
    "ArchiveResult",
    "ProjectQuery",
    "ProjectRow",
    "ProjectTreeNode",
    "RelationRow",
    "active_items",
    "add_relation",
    "archive_project",
    "count_projects",
    "create_project",
    "delete_project",
    "duplicate_project",
    "get_project",
    "list_projects",
    "list_relations",
    "move_project",
    "project_depth",
    "project_path",
    "project_tree",
    "remove_relation",
    "restore_project",
    "set_leader",
    "set_state",
    "set_work_type",
    "update_project",
]

AUDIT_OPERATIONS: Final = (
    "project_created",
    "project_duplicated",
    "project_updated",
    "project_state_changed",
    "project_moved",
    "project_archived",
    "project_restored",
    "project_deleted",
    "project_leader_changed",
    "project_members_changed",
    "project_tags_changed",
    "project_relation_added",
    "project_relation_removed",
)
MAX_PROJECT_DEPTH: Final = 12

PROJECT_EDITABLE: Final = frozenset(
    {
        "name", "summary", "description", "objectives", "category_id", "work_type_id", "subject_id", "priority_id",
        "status_label_id", "state", "planned_start", "baseline_due", "current_due", "forecast_finish",
        "actual_finish", "budget_planned", "budget_actual", "effort_planned_h", "effort_actual_h",
        "progress_basis", "progress_weighting", "notes",
    }
)  # fmt: skip
_RELATIONS: Final = frozenset({"leader_person_id", "participant_ids", "tag_ids", "field_values"})
_PROGRESS_COLUMNS: Final = frozenset({"state", "progress_basis", "progress_weighting"})


# ================================================================================================== structure helpers


def project_depth(conn: sqlite3.Connection, project_id: int) -> int:
    """The level of a project: 1 for a root project, 2 for its sub-projects... (``entity_not_found`` for an unknown id)."""
    require_row(conn, "project", project_id, "project_id")
    return len(project_paths(conn)[project_id])


def project_path(conn: sqlite3.Connection, project_id: int) -> tuple[str, ...]:
    """The names from the root project down to this one (``entity_not_found`` for an unknown id)."""
    require_row(conn, "project", project_id, "project_id")
    return project_paths(conn)[project_id]


def _height_below(conn: sqlite3.Connection, project_id: int) -> int:
    """How many levels the sub-tree under *project_id* adds (0 when it has no sub-project)."""
    row = conn.execute(
        "WITH RECURSIVE sub(id, d) AS (SELECT id, 1 FROM project WHERE parent_id = ? UNION"
        " SELECT p.id, sub.d + 1 FROM project p JOIN sub ON p.parent_id = sub.id) SELECT COALESCE(MAX(d), 0) FROM sub",
        (project_id,),
    ).fetchone()
    return int(row[0])


def _check_depth(conn: sqlite3.Connection, parent_id: int | None, extra_levels: int = 0) -> None:
    """Placing a sub-tree (itself plus *extra_levels* below it) under *parent_id* must stay within the limit."""
    parent_depth = 0 if parent_id is None else len(project_paths(conn)[parent_id])
    if parent_depth + 1 + extra_levels > MAX_PROJECT_DEPTH:
        raise ValidationError("depth_limit", limit=MAX_PROJECT_DEPTH)


def _check_parent(conn: sqlite3.Connection, parent_id: object) -> int | None:
    """An existing, active parent (or ``None`` for a root project)."""
    if parent_id is None:
        return None
    pid = ident(parent_id, "parent_id")
    parent = require_row(conn, "project", pid, "parent_id")
    if parent["archived_at"] is not None:
        raise ValidationError("container_archived", entity="project", id=pid)
    return pid


def _check_name_free(conn: sqlite3.Connection, parent_id: int | None, name: str, exclude_id: int | None = None) -> None:
    """The name must be unused among the ACTIVE projects of the same parent."""
    row = conn.execute(
        "SELECT 1 FROM project WHERE COALESCE(parent_id, 0) = COALESCE(?, 0) AND name_norm = ? AND archived_at IS NULL"
        " AND id IS NOT ?",
        (parent_id, name_key(name), exclude_id),
    ).fetchone()
    if row is not None:
        raise ValidationError("duplicate_name", entity="project")


def _applies_column(parent_id: int | None) -> str:
    return "applies_project" if parent_id is None else "applies_subproject"


def _subtree_ids(conn: sqlite3.Connection, project_id: int) -> list[int]:
    return common.child_ids(conn, project_id, include_self=True)


def _marks(count: int) -> str:
    return ", ".join("?" for _ in range(count))


# ================================================================================================== create


@guard
def create_project(
    session: WorkspaceSession,
    name: str,
    *,
    parent_id: int | None = None,
    summary: str | None = None,
    description: str | None = None,
    objectives: str | None = None,
    category_id: int | None = None,
    work_type_id: int | None = None,
    subject_id: int | None = None,
    priority_id: int | None = None,
    status_label_id: int | None = None,
    state: str | None = None,
    planned_start: str | date | None = None,
    baseline_due: str | date | None = None,
    current_due: str | date | None = None,
    forecast_finish: str | date | None = None,
    actual_finish: str | date | None = None,
    budget_planned: float | None = None,
    budget_actual: float | None = None,
    effort_planned_h: float | None = None,
    effort_actual_h: float | None = None,
    progress_basis: str = "tasks",
    progress_weighting: str = "equal_tasks",
    notes: str | None = None,
    leader_person_id: int | None = None,
    participant_ids: Sequence[int] = (),
    tag_ids: Sequence[int] = (),
    field_values: Mapping[object, object] | None = None,
) -> int:
    """Create a project (a sub-project when *parent_id* is given) and return its id. Only *name* is required.

    Unspecified classification stays empty except what the work type brings: its default category and its
    custom-field defaults. The leader, participants, tags and custom values are part of the creation (one
    ``project_created`` audit row, plus ``field_values_set``) and never count as "history" for ``delete_project``.
    The progress cache starts initialised without a history row; the parent's chain is refreshed (that IS a change
    of the parent's progress).
    """
    session.require_writable()
    conn = session.conn
    parent = _check_parent(conn, parent_id)
    supplied: dict[str, object] = {
        k: v
        for k, v in {
            "summary": summary, "description": description, "objectives": objectives, "category_id": category_id,
            "work_type_id": work_type_id, "subject_id": subject_id, "priority_id": priority_id,
            "status_label_id": status_label_id, "planned_start": planned_start, "baseline_due": baseline_due,
            "current_due": current_due, "forecast_finish": forecast_finish, "actual_finish": actual_finish,
            "budget_planned": budget_planned, "budget_actual": budget_actual, "effort_planned_h": effort_planned_h,
            "effort_actual_h": effort_actual_h, "notes": notes,
        }.items()
        if v is not None
    }
    supplied["name"] = name
    supplied["progress_basis"] = progress_basis
    supplied["progress_weighting"] = progress_weighting
    if state is not None:
        supplied["state"] = state
    values = _clean_values(supplied)
    values.update(_ref_values(conn, supplied, None))
    _check_name_free(conn, parent, str(values["name"]))
    _check_depth(conn, parent)
    check_work_type_applies(conn, values.get("work_type_id"), _applies_column(parent), "project")  # type: ignore[arg-type]
    if values.get("work_type_id") is not None and supplied.get("category_id") is None:
        wt = store.require(conn, "work_type", values["work_type_id"])  # type: ignore[arg-type]
        if wt["default_category_id"] is not None and conn.execute(
            "SELECT 1 FROM category WHERE id = ? AND archived_at IS NULL", (wt["default_category_id"],)
        ).fetchone():
            values["category_id"] = wt["default_category_id"]
    new_state, label = resolve_state_and_label(
        conn, None, {k: supplied[k] for k in ("state", "status_label_id") if k in supplied}
    )
    values["state"], values["status_label_id"] = new_state, label
    values["parent_id"] = parent
    default_baseline(None, values)
    stamp = store.now()
    state_plan = plan_state(conn, "project", None, None, new_state, values, stamp)
    values.update(state_plan.values)
    leader = optional_ident(leader_person_id, "leader_person_id")
    participants = id_list(participant_ids, "participant_ids")
    tags = id_list(tag_ids, "tag_ids")
    for person_id in ([leader] if leader is not None else []) + participants:
        require_live(conn, "person", person_id, "person_id")
    for tag_id in tags:
        require_live(conn, "tag", tag_id, "tag_id")
    if field_values is not None and not isinstance(field_values, Mapping):
        raise ValidationError("invalid_value", field="field_values")
    with tx(conn):
        project_id = _insert_project(session, values, leader, participants, tags, state_plan.reasons)
        if field_values:
            worktypes.set_values(session, "project", project_id, field_values)
        if values.get("work_type_id") is not None:
            worktypes.apply_defaults(session, "project", project_id)
        _init_cache(session, [project_id], parent)
    return project_id


def _init_cache(session: WorkspaceSession, new_ids: Sequence[int], parent_id: int | None) -> None:
    """Caches of freshly created projects (no history row) and of the existing parent chain (a real change)."""
    work_progress.refresh_project_chain(session, parent_id, note="subproject_added")
    work_progress.refresh_projects(session, new_ids, history=False)


def _insert_project(
    session: WorkspaceSession,
    values: dict[str, object],
    leader: int | None,
    participants: Sequence[int],
    tags: Sequence[int],
    reasons: Mapping[str, str],
    *,
    operation: str = "project_created",
    extra: Mapping[str, tuple[object, object]] | None = None,
    batch_uid: str | None = None,
) -> int:
    conn = session.conn
    shown: dict[str, tuple[object, object]] = dict(extra or {})
    names = {r["id"]: r["display_name"] for r in conn.execute("SELECT id, display_name FROM person")}
    if leader is not None:
        shown["leader"] = (None, names.get(leader))
    if participants:
        shown["participants"] = (None, [names.get(p) for p in participants])
    if tags:
        tag_names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM tag")}
        shown["tags"] = (None, [tag_names.get(g) for g in tags])
    project_id = insert_row(
        session, "project", values, kind="project", operation=operation, extra=shown, batch_uid=batch_uid
    )
    stamp = store.now()
    members = ([(leader, "leader")] if leader is not None else []) + [(p, "participant") for p in participants]
    for person_id, role in members:
        conn.execute(
            "INSERT INTO project_member (project_id, person_id, role, created_at) VALUES (?, ?, ?, ?)",
            (project_id, person_id, role, stamp),
        )
    for tag_id in tags:
        conn.execute("INSERT INTO project_tag (project_id, tag_id) VALUES (?, ?)", (project_id, tag_id))
    if values.get("actual_finish") is not None and reasons.get("actual_finish"):
        write_deadline_rows(
            session, "project", project_id,
            [("actual_finish", None, str(values["actual_finish"]), reasons["actual_finish"])], None,
        )
    return project_id


def _clean_values(raw: Mapping[str, object]) -> dict[str, object]:
    """Validated column values of the text / number / date / enum fields present in *raw*."""
    values: dict[str, object] = {}
    if "name" in raw:
        name = line(raw["name"], field_name="name", required=True, max_len=NAME_MAX)
        values["name"] = name
        values["name_norm"] = name_key(name)
    for column in ("summary", "description", "objectives", "notes"):
        if column in raw:
            values[column] = multiline(raw[column], field_name=column, max_len=1000 if column == "summary" else 50_000)
    for column in ("budget_planned", "budget_actual", "effort_planned_h", "effort_actual_h"):
        if column in raw:
            values[column] = number(raw[column], field_name=column)
    if "progress_basis" in raw:
        if raw["progress_basis"] not in PROJECT_PROGRESS_BASIS:
            raise ValidationError("invalid_value", field="progress_basis")
        values["progress_basis"] = raw["progress_basis"]
    if "progress_weighting" in raw:
        if raw["progress_weighting"] not in PROJECT_WEIGHTING:
            raise ValidationError("invalid_value", field="progress_weighting")
        values["progress_weighting"] = raw["progress_weighting"]
    for column in ("planned_start", "baseline_due", "current_due", "forecast_finish", "actual_finish"):
        if column in raw:
            values[column] = iso_date(raw[column], field_name=column)
    return values


def _ref_values(
    conn: sqlite3.Connection, raw: Mapping[str, object], current: Mapping[str, object] | None
) -> dict[str, object]:
    """Validated classification ids present in *raw* (new links must be live)."""
    ids: dict[str, object] = {}
    for column in ("category_id", "work_type_id", "subject_id", "priority_id", "status_label_id"):
        if column in raw:
            ids[column] = optional_ident(raw[column], column)
    check_refs(conn, ids, current)
    return ids


# ================================================================================================== update


@dataclass
class _Plan:
    old: sqlite3.Row
    values: dict[str, object] = field(default_factory=dict)
    consequences: set[str] = field(default_factory=set)
    reasons: dict[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    leader: object = KEEP
    participants: list[int] | None = None
    tags: list[int] | None = None
    field_values: Mapping[object, object] | None = None

    @property
    def has_relations(self) -> bool:
        return (
            self.leader is not KEEP
            or self.participants is not None
            or self.tags is not None
            or bool(self.field_values)
        )

    @property
    def is_empty(self) -> bool:
        return not self.values and not self.has_relations

    @property
    def note(self) -> str:
        keys = set(self.values)
        if "state" in keys:
            return "state"
        if keys & {"progress_basis", "progress_weighting"}:
            return "mode"
        return "update"


def _plan(conn: sqlite3.Connection, old: sqlite3.Row, raw: Mapping[str, object], stamp: str, today: str) -> _Plan:
    check_unknown(raw, PROJECT_EDITABLE | _RELATIONS, what="project")
    if old["archived_at"] is not None:
        raise ValidationError("item_archived", entity="project", id=old["id"])
    plan = _Plan(old)
    wanted: dict[str, object] = _clean_values(raw)
    wanted.update(_ref_values(conn, raw, old))
    if "state" in raw and raw["state"] is None:
        raise ValidationError("invalid_state", state="None")
    if "state" in raw or "status_label_id" in raw:
        state, label = resolve_state_and_label(
            conn, old, {k: raw[k] for k in ("state", "status_label_id") if k in raw}
        )
        wanted["state"] = state
        if "status_label_id" in raw or label != old["status_label_id"]:
            wanted["status_label_id"] = label
    default_baseline(old, wanted)
    plan.values = {k: v for k, v in wanted.items() if old[k] != v}
    if "name" in plan.values:
        _check_name_free(conn, old["parent_id"], str(plan.values["name"]), old["id"])
    if "work_type_id" in plan.values:
        check_work_type_applies(conn, plan.values["work_type_id"], _applies_column(old["parent_id"]), "project")  # type: ignore[arg-type]
    if "state" in plan.values:
        state_plan = plan_state(conn, "project", old["id"], old, str(plan.values["state"]), wanted, stamp)
        plan.values.update(state_plan.values)
        plan.consequences, plan.reasons = state_plan.consequences, state_plan.reasons
        plan.values = {k: v for k, v in plan.values.items() if old[k] != v}
    if set(plan.values) & set(DATE_FIELDS):
        plan.warnings = date_warnings({**{c: old[c] for c in DATE_FIELDS}, **plan.values}, today=today)
    _plan_relations(conn, plan, raw)
    return plan


def _plan_relations(conn: sqlite3.Connection, plan: _Plan, raw: Mapping[str, object]) -> None:
    project_id = plan.old["id"]
    if "leader_person_id" in raw:
        leader = optional_ident(raw["leader_person_id"], "leader_person_id")
        current = common.role_person_ids(conn, "project", project_id, "leader")
        if leader != (current[0] if current else None):
            if leader is not None:
                require_live(conn, "person", leader, "leader_person_id")
            plan.leader = leader
    if "participant_ids" in raw:
        wanted = id_list(raw["participant_ids"], "participant_ids")
        current_ids = common.role_person_ids(conn, "project", project_id, "participant")
        for person_id in wanted:
            if person_id not in current_ids:
                require_live(conn, "person", person_id, "person_id")
        if set(wanted) != set(current_ids):
            plan.participants = wanted
    if "tag_ids" in raw:
        wanted = id_list(raw["tag_ids"], "tag_ids")
        current_tags = [int(r["id"]) for r in common.get_tags(conn, "project", project_id)]
        for tag_id in wanted:
            if tag_id not in current_tags:
                require_live(conn, "tag", tag_id, "tag_id")
        if set(wanted) != set(current_tags):
            plan.tags = wanted
    if "field_values" in raw and raw["field_values"] is not None:
        if not isinstance(raw["field_values"], Mapping):
            raise ValidationError("invalid_value", field="field_values")
        plan.field_values = raw["field_values"]


def _audit_groups(plan: _Plan, diff: dict[str, tuple[object, object]]) -> list[tuple[str, dict[str, tuple[object, object]]]]:
    shown = shown_changes(diff)
    if "state" not in shown:
        return [("project_updated", shown)] if shown else []
    state_keys = {"state", "completed_at", "status_label_id"} | (plan.consequences & set(shown))
    groups = [("project_state_changed", {k: v for k, v in shown.items() if k in state_keys})]
    rest = {k: v for k, v in shown.items() if k not in state_keys}
    if rest:
        groups.append(("project_updated", rest))
    return groups


def _apply(session: WorkspaceSession, plan: _Plan, reason: str | None) -> dict[str, tuple[object, object]]:
    conn = session.conn
    project_id = int(plan.old["id"])
    changed: dict[str, tuple[object, object]] = {}
    diff = diff_of(plan.old, plan.values)
    update_columns(session, "project", project_id, plan.values)
    rows = date_rows(plan.old, plan.values)
    write_deadline_rows(session, "project", project_id, [(f, a, b, plan.reasons.get(f)) for f, a, b, _ in rows], reason)
    for operation, part in _audit_groups(plan, diff):
        record(session, "project", project_id, operation, part, reason)
    changed.update(shown_changes(diff))
    if plan.leader is not KEEP:
        before = common.role_person_ids(conn, "project", project_id, "leader")
        common.set_single(session, "project", project_id, plan.leader, reason=reason)
        changed["leader_person_id"] = (before[0] if before else None, plan.leader)
    if plan.participants is not None:
        before = common.role_person_ids(conn, "project", project_id, "participant")
        common.set_role_members(session, "project", project_id, "participant", plan.participants, reason=reason)
        changed["participant_ids"] = (before, plan.participants)
    if plan.tags is not None:
        before = [int(r["id"]) for r in common.get_tags(conn, "project", project_id)]
        common.set_tags(session, "project", project_id, plan.tags, reason=reason)
        changed["tag_ids"] = (before, plan.tags)
    if plan.field_values:
        values = worktypes.set_values(session, "project", project_id, plan.field_values, reason=reason)  # type: ignore[arg-type]
        if values:
            changed["field_values"] = ({k: v[0] for k, v in values.items()}, {k: v[1] for k, v in values.items()})
    if plan.values.get("work_type_id") is not None:
        worktypes.apply_defaults(session, "project", project_id)
    if set(plan.values) & _PROGRESS_COLUMNS:
        work_progress.refresh_project_chain(session, project_id, note=plan.note)
    return changed


@guard
def update_project(
    session: WorkspaceSession,
    project_id: int,
    changes: Mapping[str, object],
    *,
    reason: str | None = None,
    today: str | date | None = None,
) -> UpdateResult:
    """Partial update of one project (``PROJECT_EDITABLE`` plus ``leader_person_id``, ``participant_ids``,
    ``tag_ids`` and ``field_values``; the parent has ``move_project``). Returns what changed and the date warnings.
    Nothing is written or audited when every value equals the stored one; an archived project is read-only
    (``item_archived``). ``ValueError`` for a key that is not editable.

    A change of ``state`` / ``status_label_id`` follows the state rules and gets its own ``project_state_changed`` row;
    date changes append ``deadline_history`` rows carrying *reason*; a change of the progress basis or weighting (or of
    the state) recomputes the caches of the project and its ancestors.
    """
    session.require_writable()
    conn = session.conn
    clean = clean_reason(reason)
    old = require_row(conn, "project", project_id, "project_id")
    plan = _plan(conn, old, changes, store.now(), as_today(today))
    if plan.is_empty:
        return UpdateResult({}, plan.warnings)
    with tx(conn):
        changed = _apply(session, plan, clean)
    return UpdateResult(changed, plan.warnings)


def set_state(session: WorkspaceSession, project_id: int, state: str, *, reason: str | None = None) -> UpdateResult:
    """Change the execution state of a project (the task rules; nothing cascades to its tasks)."""
    return update_project(session, project_id, {"state": state}, reason=reason)


def set_work_type(
    session: WorkspaceSession, project_id: int, work_type_id: int | None, *, reason: str | None = None
) -> UpdateResult:
    """Reclassify a project (``None`` clears the type). Stored custom values of the old type stay (hidden) and come back
    with the type; the new type's empty fields get their defaults. The new type must apply to projects (or
    sub-projects for a sub-project)."""
    return update_project(session, project_id, {"work_type_id": work_type_id}, reason=reason)


def set_leader(session: WorkspaceSession, project_id: int, person_id: int | None, *, reason: str | None = None) -> bool:
    """Make a person the single leader (an atomic swap) or clear it with ``None``. The person must be active."""
    return common.set_single(session, "project", project_id, person_id, reason=reason)


def add_member(session: WorkspaceSession, project_id: int, person_id: int, role: str, *, reason: str | None = None) -> bool:
    """Add a person in a role of ``constants.PROJECT_ROLES`` (``leader`` is the single-leader swap). Idempotent."""
    return common.add_member(session, "project", project_id, person_id, role, reason=reason)


def remove_member(session: WorkspaceSession, project_id: int, person_id: int, role: str, *, reason: str | None = None) -> bool:
    return common.remove_member(session, "project", project_id, person_id, role, reason=reason)


def list_members(conn: sqlite3.Connection, project_id: int):
    """The people of a project: leader first, then participants, reviewers, observers (by name)."""
    return common.list_members(conn, "project", project_id)


def set_tags(session: WorkspaceSession, project_id: int, tag_ids: Sequence[int], *, reason: str | None = None) -> bool:
    return common.set_tags(session, "project", project_id, tag_ids, reason=reason)


def add_tag(session: WorkspaceSession, project_id: int, tag_id: int) -> bool:
    return common.add_tag(session, "project", project_id, tag_id)


def remove_tag(session: WorkspaceSession, project_id: int, tag_id: int) -> bool:
    return common.remove_tag(session, "project", project_id, tag_id)


def get_tags(conn: sqlite3.Connection, project_id: int) -> list[sqlite3.Row]:
    return common.get_tags(conn, "project", project_id)


def add_comment(session: WorkspaceSession, project_id: int, body: str) -> int:
    return common.add_comment(session, "project", project_id, body)


def list_comments(conn: sqlite3.Connection, project_id: int, *, newest_first: bool = False):
    return common.list_comments(conn, "project", project_id, newest_first=newest_first)


def edit_comment(session: WorkspaceSession, comment_id: int, body: str) -> bool:
    return common.edit_comment(session, comment_id, body)


def delete_comment(session: WorkspaceSession, comment_id: int) -> None:
    common.delete_comment(session, comment_id)


# ================================================================================================== move


@guard
def move_project(session: WorkspaceSession, project_id: int, new_parent_id: int | None, *, reason: str | None = None) -> bool:
    """Move a project (with everything below it) under another project, or to the top level with ``None``.

    Refused: an archived project (``item_archived``) or parent (``container_archived``), the project itself or one of
    its descendants as the parent (``cycle``), a result deeper than ``MAX_PROJECT_DEPTH`` (``depth_limit``), a name
    already used among the new siblings (``duplicate_name``), a work type that does not apply at the new level
    (``type_not_applicable``). ``False`` when it already is there. The caches of the old and the new ancestors are
    recomputed in the same transaction."""
    session.require_writable()
    conn = session.conn
    clean = clean_reason(reason)
    project = require_row(conn, "project", project_id, "project_id")
    if project["archived_at"] is not None:
        raise ValidationError("item_archived", entity="project", id=project["id"])
    target = _check_parent(conn, new_parent_id)
    if target == project["parent_id"]:
        return False
    if target is not None and target in _subtree_ids(conn, project["id"]):
        raise ValidationError("cycle", entity="project")
    _check_depth(conn, target, _height_below(conn, project["id"]))
    _check_name_free(conn, target, project["name"], project["id"])
    if project["work_type_id"] is not None:
        check_work_type_applies(conn, project["work_type_id"], _applies_column(target), "project")
    paths = project_paths(conn)
    old_path = " / ".join(paths[project["parent_id"]]) if project["parent_id"] is not None else None
    new_path = " / ".join(paths[target]) if target is not None else None
    with tx(conn):
        update_columns(session, "project", project["id"], {"parent_id": target})
        record(
            session, "project", project["id"], "project_moved",
            {"parent_id": (project["parent_id"], target), "parent": (old_path, new_path)}, clean,
        )
        work_progress.refresh_projects(
            session, [project["parent_id"], target, project["id"]], note="project_moved"
        )
    return True


# ================================================================================================== archive, restore, delete


@dataclass(frozen=True)
class ActiveItems:
    """What keeps a project from being archived plainly: its active sub-projects and active tasks (all depths)."""

    subprojects: int
    tasks: int

    @property
    def any(self) -> bool:
        return bool(self.subprojects or self.tasks)


@dataclass(frozen=True)
class ArchiveResult:
    """How many projects (the project itself included) and tasks an archive / restore changed."""

    projects: int
    tasks: int

    @property
    def changed(self) -> bool:
        return bool(self.projects or self.tasks)


def active_items(conn: sqlite3.Connection, project_id: int) -> ActiveItems:
    """Active (not archived) sub-projects at any depth and active tasks of the project and of those sub-projects."""
    require_row(conn, "project", project_id, "project_id")
    below = common.child_ids(conn, project_id)
    live_subs = (
        int(
            conn.execute(
                "SELECT COUNT(*) FROM project WHERE archived_at IS NULL AND id IN (" + _marks(len(below)) + ")", below
            ).fetchone()[0]
        )
        if below
        else 0
    )
    everything = [project_id, *below]
    live_tasks = int(
        conn.execute(
            "SELECT COUNT(*) FROM task WHERE archived_at IS NULL AND project_id IN (" + _marks(len(everything)) + ")",
            everything,
        ).fetchone()[0]
    )
    return ActiveItems(live_subs, live_tasks)


def _in_chunks(ids: Sequence[int], size: int = 400) -> Iterable[Sequence[int]]:
    for start in range(0, len(ids), size):
        yield ids[start : start + size]


@guard
def archive_project(
    session: WorkspaceSession, project_id: int, *, include_descendants: bool = False
) -> ArchiveResult:
    """Archive a project. With active sub-projects or tasks it is refused (``has_active_items``, with the counts)
    unless *include_descendants*, which archives them all under the same timestamp
    (``restore_project(include_descendants=True)`` undoes exactly that). The state is kept. An already archived
    project returns ``ArchiveResult(0, 0)``."""
    session.require_writable()
    conn = session.conn
    project = require_row(conn, "project", project_id, "project_id")
    if project["archived_at"] is not None:
        return ArchiveResult(0, 0)
    items = active_items(conn, project["id"])
    if items.any and not include_descendants:
        raise ValidationError("has_active_items", subprojects=items.subprojects, tasks=items.tasks)
    stamp = store.now()
    batch = new_uid() if items.any else None
    scope = _subtree_ids(conn, project["id"])
    with tx(conn):
        sub_rows = [
            r
            for chunk in _in_chunks(scope)
            for r in conn.execute(
                "SELECT id, name FROM project WHERE archived_at IS NULL AND id IN (" + _marks(len(chunk)) + ") ORDER BY id",
                list(chunk),
            )
        ]
        task_rows = [
            r
            for chunk in _in_chunks(scope)
            for r in conn.execute(
                "SELECT id, title FROM task WHERE archived_at IS NULL AND project_id IN (" + _marks(len(chunk)) + ") ORDER BY id",
                list(chunk),
            )
        ]
        for row in sub_rows:
            update_columns(session, "project", row["id"], {"archived_at": stamp})
            record(session, "project", row["id"], "project_archived", {"archived_at": (None, "1")}, None, batch)
        for row in task_rows:
            update_columns(session, "task", row["id"], {"archived_at": stamp})
            record(session, "task", row["id"], "task_archived", {"archived_at": (None, "1")}, None, batch)
        work_progress.refresh_tasks(
            session, [r["id"] for r in task_rows], note="archived", extra_projects=[project["id"]]
        )
    return ArchiveResult(len(sub_rows), len(task_rows))


def _restore_parent(
    conn: sqlite3.Connection, project: sqlite3.Row, new_parent_id: int | None | object
) -> int | None:
    """The parent a restored project ends up under: its own (which must be active) or an explicit new one (active,
    within the depth limit, accepting the project's work type). The new parent cannot lie inside the project's own
    sub-tree: that sub-tree is archived, and an archived parent is ``container_archived``."""
    if new_parent_id is KEEP:
        return _check_parent(conn, project["parent_id"])
    parent = _check_parent(conn, new_parent_id)
    _check_depth(conn, parent, _height_below(conn, project["id"]))
    if project["work_type_id"] is not None:
        check_work_type_applies(conn, project["work_type_id"], _applies_column(parent), "project")
    return parent


@guard
def restore_project(
    session: WorkspaceSession,
    project_id: int,
    *,
    include_descendants: bool = False,
    new_parent_id: int | None | object = KEEP,
) -> ArchiveResult:
    """Restore an archived project. Its parent must be active (``container_archived``) and its name free among the
    active siblings (``duplicate_name``); *new_parent_id* restores it under another active project instead (``None``:
    top level), the explicit way out of an archived parent. With *include_descendants* the sub-projects and tasks
    archived together with it (the same timestamp) come back too; anything archived separately stays archived.
    ``ArchiveResult(0, 0)`` when the project was not archived."""
    session.require_writable()
    conn = session.conn
    project = require_row(conn, "project", project_id, "project_id")
    stamp = project["archived_at"]
    if stamp is None:
        return ArchiveResult(0, 0)
    parent = _restore_parent(conn, project, new_parent_id)
    _check_name_free(conn, parent, project["name"], project["id"])
    scope = _subtree_ids(conn, project["id"]) if include_descendants else [project["id"]]
    batch = new_uid() if include_descendants else None
    with tx(conn):
        sub_rows = [
            r
            for chunk in _in_chunks(scope)
            for r in conn.execute(
                "SELECT id FROM project WHERE archived_at = ? AND id IN (" + _marks(len(chunk)) + ") ORDER BY id",
                [stamp, *chunk],
            )
        ]
        task_rows = (
            [
                r
                for chunk in _in_chunks(scope)
                for r in conn.execute(
                    "SELECT id FROM task WHERE archived_at = ? AND project_id IN (" + _marks(len(chunk)) + ") ORDER BY id",
                    [stamp, *chunk],
                )
            ]
            if include_descendants
            else []
        )
        for row in sub_rows:
            values: dict[str, object] = {"archived_at": None}
            changes: dict[str, tuple[object, object]] = {"archived_at": ("1", None)}
            if row["id"] == project["id"] and parent != project["parent_id"]:
                values["parent_id"] = parent
                changes["parent_id"] = (project["parent_id"], parent)
            update_columns(session, "project", row["id"], values)
            record(session, "project", row["id"], "project_restored", changes, None, batch)
        for row in task_rows:
            update_columns(session, "task", row["id"], {"archived_at": None})
            record(session, "task", row["id"], "task_restored", {"archived_at": ("1", None)}, None, batch)
        work_progress.refresh_tasks(
            session, [r["id"] for r in task_rows], note="restored",
            extra_projects=[project["id"], project["parent_id"], parent],
        )
    return ArchiveResult(len(sub_rows), len(task_rows))


@guard
def delete_project(session: WorkspaceSession, project_id: int) -> None:
    """Delete an empty project for good. Refused with ``in_use`` while it has tasks or sub-projects (archived ones
    count: archive instead, or delete them first), a workflow instance, and with ``has_history`` once it has history
    (progress or deadline history, any audit row beyond its creation). Its deadline-policy override and comments go
    with it; the parent's progress is recomputed."""
    session.require_writable()
    conn = session.conn
    project = require_row(conn, "project", project_id, "project_id")
    busy = conn.execute(
        "SELECT 1 WHERE EXISTS (SELECT 1 FROM task WHERE project_id = :id) OR EXISTS (SELECT 1 FROM project WHERE"
        " parent_id = :id) OR EXISTS (SELECT 1 FROM workflow_instance WHERE project_id = :id)",
        {"id": project["id"]},
    ).fetchone()
    if busy is not None:  # the plainest reason first: what it holds (a project with tasks always has history too)
        raise ValidationError("in_use", entity="project", id=project["id"])
    if has_history(conn, "project", project["id"]):
        raise ValidationError("has_history", entity="project", id=project["id"])
    with tx(conn):
        deadlines.clear_policy(session, "project", project["id"])
        conn.execute("DELETE FROM project WHERE id = ?", (project["id"],))
        record(
            session, "project", project["id"], "project_deleted",
            {"name": (project["name"], None), "parent_id": (project["parent_id"], None)},
        )
        work_progress.refresh_project_chain(session, project["parent_id"], note="subproject_removed")


# ================================================================================================== deep copy


def _copy_name(conn: sqlite3.Connection, parent_id: int | None, source_name: str) -> str:
    """A free "copy of" name among the active siblings: ``<name> - copy``, then ``<name> - copy 2``..."""
    base = t("projects.copy_name", name=source_name)
    candidate = base[:NAME_MAX]
    number_ = 1
    while conn.execute(
        "SELECT 1 FROM project WHERE COALESCE(parent_id, 0) = COALESCE(?, 0) AND name_norm = ? AND archived_at IS NULL",
        (parent_id, name_key(candidate)),
    ).fetchone():
        number_ += 1
        suffix = t("projects.copy_name_n", name=source_name, n=number_)
        candidate = suffix[:NAME_MAX]
    return candidate


def _live_person_ids(conn: sqlite3.Connection, project_id: int) -> tuple[int | None, list[int]]:
    rows = conn.execute(
        "SELECT m.person_id, m.role FROM project_member m JOIN person p ON p.id = m.person_id"
        " WHERE m.project_id = ? AND p.archived_at IS NULL AND m.role IN ('leader', 'participant')"
        " ORDER BY m.created_at, m.person_id",
        (project_id,),
    ).fetchall()
    leader = next((r["person_id"] for r in rows if r["role"] == "leader"), None)
    return leader, [r["person_id"] for r in rows if r["role"] == "participant"]


_COPIED: Final = (
    "summary", "description", "objectives", "category_id", "work_type_id", "subject_id", "priority_id",
    "budget_planned", "effort_planned_h", "progress_basis", "progress_weighting", "notes",
)  # fmt: skip
_CLASSIFICATION: Final = {"category_id": "category", "subject_id": "subject", "priority_id": "priority_level"}


@guard
def duplicate_project(
    session: WorkspaceSession,
    project_id: int,
    *,
    name: str | None = None,
    deep: bool = False,
    parent_id: int | None | object = KEEP,
    keep_dates: bool = False,
    with_tasks: bool | None = None,
    with_subprojects: bool | None = None,
) -> int:
    """Copy a project and return the new root's id (see the module docstring for what is copied).

    ``deep=False`` copies the project itself (definition, leader, participants, tags, custom values); ``deep=True``
    also copies its active sub-projects, their tasks (steps reset to open) and the dependencies between the copied
    tasks, and never any history. *with_tasks* / *with_subprojects* refine one half of that (default: follow *deep*).
    The copy goes under the same parent unless *parent_id* is given (``None``: top level) and is named
    ``projects.copy_name`` unless *name* is; dates are cleared unless *keep_dates*. Everything is one transaction: a
    failure (``duplicate_name`` of an explicit name, ``depth_limit``, ``container_archived``) copies nothing."""
    with_tasks = deep if with_tasks is None else with_tasks
    with_subprojects = deep if with_subprojects is None else with_subprojects
    session.require_writable()
    conn = session.conn
    source = require_row(conn, "project", project_id, "project_id")
    target = _check_parent(conn, source["parent_id"] if parent_id is KEEP else parent_id)
    scope = _subtree_ids(conn, source["id"]) if with_subprojects else [source["id"]]
    live_rows = {
        r["id"]: r
        for chunk in _in_chunks(scope)
        for r in conn.execute(
            "SELECT * FROM project WHERE (archived_at IS NULL OR id = ?) AND id IN (" + _marks(len(chunk)) + ")",
            [source["id"], *chunk],
        )
    }
    ordered, levels = _copy_order(live_rows, source["id"])
    _check_depth(conn, target, max(levels.values()) - 1)
    clean_name = line(name, field_name="name", required=True, max_len=NAME_MAX) if name is not None else None
    if clean_name is not None:
        _check_name_free(conn, target, clean_name)
    with tx(conn):
        batch = new_uid()
        root_name = clean_name or _copy_name(conn, target, source["name"])
        mapping: dict[int, int] = {}
        task_map: dict[int, int] = {}
        for pid in ordered:
            row = live_rows[pid]
            parent = target if pid == source["id"] else mapping[row["parent_id"]]
            mapping[pid] = _copy_one_project(
                session, row, parent, root_name if pid == source["id"] else row["name"], keep_dates, batch
            )
        if with_tasks:
            task_map = _copy_tasks(session, ordered, mapping, keep_dates, batch)
            _copy_dependencies(conn, task_map)
        new_tasks = list(task_map.values())
        for task_id in new_tasks:
            work_progress.refresh_task(session, task_id, history=False)
        work_progress.refresh_project_chain(session, target, note="subproject_added")
        work_progress.refresh_projects(session, list(mapping.values()), history=False)
    return mapping[source["id"]]


def _copy_order(rows: Mapping[int, sqlite3.Row], root: int) -> tuple[list[int], dict[int, int]]:
    """The projects to copy, parents before children (breadth first from *root* through the ACTIVE rows given), and
    each one's level below the copy root (the root is level 1)."""
    children: dict[int, list[int]] = {}
    for pid, row in rows.items():
        if pid != root and row["parent_id"] in rows:
            children.setdefault(row["parent_id"], []).append(pid)
    order = [root]
    levels = {root: 1}
    for pid in order:  # grows while iterating: a breadth-first walk
        for child in sorted(children.get(pid, ())):
            if child not in levels:
                levels[child] = levels[pid] + 1
                order.append(child)
    return order, levels


def _copy_one_project(
    session: WorkspaceSession,
    source: sqlite3.Row,
    parent_id: int | None,
    name: str,
    keep_dates: bool,
    batch_uid: str,
) -> int:
    conn = session.conn
    values: dict[str, object] = {column: source[column] for column in _COPIED}
    for column, table in _CLASSIFICATION.items():  # a copy is a NEW link: an archived label is not carried over
        if values[column] is not None and not conn.execute(
            "SELECT 1 FROM " + table + " WHERE id = ? AND archived_at IS NULL", (values[column],)
        ).fetchone():
            values[column] = None
    values["name"], values["name_norm"], values["parent_id"] = name, name_key(name), parent_id
    values["state"] = "not_started"
    values["status_label_id"] = common.default_label_id(conn, "not_started")
    if keep_dates:
        values["planned_start"] = source["planned_start"]
        values["current_due"] = values["baseline_due"] = source["current_due"]
    leader, participants = _live_person_ids(conn, source["id"])
    tag_ids = [
        r["tag_id"]
        for r in conn.execute(
            "SELECT x.tag_id FROM project_tag x JOIN tag g ON g.id = x.tag_id WHERE x.project_id = ? AND g.archived_at IS NULL",
            (source["id"],),
        )
    ]
    new_id = _insert_project(
        session, values, leader, participants, tag_ids, {}, operation="project_duplicated",
        extra={"source_project_id": (None, source["id"])}, batch_uid=batch_uid,
    )
    common.copy_value_rows(conn, "project", source["id"], new_id)
    return new_id


def _copy_tasks(
    session: WorkspaceSession, ordered: Sequence[int], mapping: Mapping[int, int], keep_dates: bool, batch_uid: str
) -> dict[int, int]:
    conn = session.conn
    task_map: dict[int, int] = {}
    for pid in ordered:
        rows = conn.execute(
            "SELECT * FROM task WHERE project_id = ? AND archived_at IS NULL ORDER BY id", (pid,)
        ).fetchall()
        for row in rows:
            task_map[row["id"]] = tasks.clone_task(
                session, row, project_id=mapping[pid], title=row["title"], keep_dates=keep_dates, batch_uid=batch_uid
            )
    return task_map


def _copy_dependencies(conn: sqlite3.Connection, task_map: Mapping[int, int]) -> None:
    """The dependencies whose both ends were copied (the graph of the copy mirrors the original)."""
    if not task_map:
        return
    for chunk in _in_chunks(list(task_map)):
        for row in conn.execute(
            "SELECT predecessor_id, successor_id, kind, lag_days FROM task_dependency WHERE predecessor_id IN ("
            + _marks(len(chunk)) + ")",
            list(chunk),
        ).fetchall():
            if row["successor_id"] in task_map:
                conn.execute(
                    "INSERT INTO task_dependency (predecessor_id, successor_id, kind, lag_days) VALUES (?, ?, ?, ?)",
                    (task_map[row["predecessor_id"]], task_map[row["successor_id"]], row["kind"], row["lag_days"]),
                )


# ================================================================================================== relations


@dataclass(frozen=True)
class RelationRow:
    """A related project as seen from one project."""

    project_id: int
    related_id: int
    related_name: str
    related_archived: bool
    note: str | None


@guard
def add_relation(session: WorkspaceSession, project_id: int, related_id: int, note: str | None = None) -> bool:
    """Relate two projects (symmetric, one row per pair; any projects, also in different trees). Re-adding a pair
    only updates the note; ``False`` when nothing changed. A project cannot relate to itself (``self_relation``); both
    must be active (``item_archived`` / ``archived_ref``)."""
    session.require_writable()
    conn = session.conn
    first = ident(project_id, "project_id")
    second = ident(related_id, "related_id")
    text = multiline(note, field_name="note", max_len=1000)
    if first == second:
        raise ValidationError("self_relation")
    owner = require_row(conn, "project", first, "project_id")
    if owner["archived_at"] is not None:
        raise ValidationError("item_archived", entity="project", id=first)
    other = require_row(conn, "project", second, "related_id")
    low, high = sorted((first, second))
    existing = conn.execute(
        "SELECT note FROM project_relation WHERE project_id = ? AND related_id = ?", (low, high)
    ).fetchone()
    if existing is not None and existing["note"] == text:
        return False
    if existing is None:
        require_live(conn, "project", second, "related_id")
    with tx(conn):
        if existing is None:
            conn.execute(
                "INSERT INTO project_relation (project_id, related_id, note) VALUES (?, ?, ?)", (low, high, text)
            )
        else:
            conn.execute(
                "UPDATE project_relation SET note = ? WHERE project_id = ? AND related_id = ?", (text, low, high)
            )
        record(session, "project", first, "project_relation_added", {"related": (None, other["name"]), "note": (None, text)})
        record(session, "project", second, "project_relation_added", {"related": (None, owner["name"]), "note": (None, text)})
    return True


@guard
def remove_relation(session: WorkspaceSession, project_id: int, related_id: int) -> bool:
    """Remove the relation of two projects. ``False`` when they were not related."""
    session.require_writable()
    conn = session.conn
    first = ident(project_id, "project_id")
    second = ident(related_id, "related_id")
    low, high = sorted((first, second))
    row = conn.execute(
        "SELECT r.note, a.name AS low_name, b.name AS high_name FROM project_relation r"
        " JOIN project a ON a.id = r.project_id JOIN project b ON b.id = r.related_id"
        " WHERE r.project_id = ? AND r.related_id = ?",
        (low, high),
    ).fetchone()
    if row is None:
        return False
    names = {low: row["low_name"], high: row["high_name"]}
    with tx(conn):
        conn.execute("DELETE FROM project_relation WHERE project_id = ? AND related_id = ?", (low, high))
        record(session, "project", first, "project_relation_removed", {"related": (names[second], None)})
        record(session, "project", second, "project_relation_removed", {"related": (names[first], None)})
    return True


def list_relations(conn: sqlite3.Connection, project_id: int) -> list[RelationRow]:
    """The projects related to this one (by name)."""
    require_row(conn, "project", project_id, "project_id")
    rows = conn.execute(
        "SELECT CASE WHEN r.project_id = :id THEN r.related_id ELSE r.project_id END AS other_id, r.note,"
        " p.name, p.archived_at IS NOT NULL AS archived FROM project_relation r"
        " JOIN project p ON p.id = CASE WHEN r.project_id = :id THEN r.related_id ELSE r.project_id END"
        " WHERE r.project_id = :id OR r.related_id = :id",
        {"id": project_id},
    ).fetchall()
    rows = sorted(rows, key=lambda r: (name_key(r["name"]), r["other_id"]))
    return [RelationRow(project_id, r["other_id"], r["name"], bool(r["archived"]), r["note"]) for r in rows]


# ================================================================================================== reads


@dataclass(frozen=True)
class ProjectRow:
    """A project as a list / detail shows it: names resolved, the progress cache, counts, deadline derived.

    ``deadline`` is the engine's ``DeadlineResult`` for ``today``. ``task_count`` / ``subproject_count`` count the
    ACTIVE direct tasks / sub-projects. ``progress_*`` is the stored cache (kept equal to a fresh computation by the
    services; ``work_progress.project_progress`` gives the full explanation).
    """

    id: int
    uid: str
    parent_id: int | None
    name: str
    path: tuple[str, ...]
    depth: int
    summary: str | None
    description: str | None
    objectives: str | None
    category_id: int | None
    category_name: str | None
    work_type_id: int | None
    work_type_name: str | None
    subject_id: int | None
    subject_name: str | None
    priority_id: int | None
    priority_name: str | None
    priority_rank: int | None
    status_label_id: int | None
    status_label_name: str | None
    state: str
    planned_start: str | None
    baseline_due: str | None
    current_due: str | None
    forecast_finish: str | None
    actual_finish: str | None
    budget_planned: float | None
    budget_actual: float | None
    effort_planned_h: float | None
    effort_actual_h: float | None
    progress_basis: str
    progress_weighting: str
    progress_pct: float | None
    progress_num: float | None
    progress_den: float | None
    progress_basis_txt: str | None
    notes: str | None
    leader_person_id: int | None
    leader_name: str | None
    participant_names: tuple[str, ...]
    tag_names: tuple[str, ...]
    task_count: int
    subproject_count: int
    completed_at: str | None
    archived_at: str | None
    created_at: str
    updated_at: str
    deadline: DeadlineResult

    @property
    def archived(self) -> bool:
        return self.archived_at is not None


@dataclass(frozen=True)
class ProjectTreeNode:
    """A project and its sub-projects (siblings by name)."""

    project: ProjectRow
    children: tuple[ProjectTreeNode, ...] = ()

    def walk(self) -> Iterable[ProjectRow]:
        """This project then every descendant, depth first, in sibling order."""
        stack = [self]
        while stack:
            node = stack.pop()
            yield node.project
            stack.extend(reversed(node.children))


IdFilter = int | Sequence[int] | None


@dataclass(frozen=True)
class ProjectQuery:
    """Filters of ``list_projects`` / ``count_projects``: AND across fields, OR within a multi-valued one.

    * ``parent_id`` (direct children of that project) or ``roots_only``; ``under_id`` (everything below a project);
    * ``states``, ``leader_person_id``, ``text`` (every word in the name, summary, description, objectives or notes;
      niqqud, final letters, case and bidi marks ignored), ``work_type_id``, ``category_id``, ``priority_id``,
      ``status_label_id``, ``tag_id`` and ``subject_id`` (the subject or any sub-subject), each one id or several;
    * ``due_from`` / ``due_to`` on the current due date, ``only_overdue`` (live work past its current due date);
    * ``include_archived`` (default False) or ``only_archived``;
    * ``order_by`` (``name`` ``due`` ``created`` ``updated`` ``priority`` ``state`` ``progress`` ``id``),
      ``descending``, ``limit`` / ``offset``; ties break by id.
    """

    parent_id: int | None = None
    roots_only: bool = False
    under_id: int | None = None
    states: tuple[str, ...] = ()
    leader_person_id: IdFilter = None
    text: str | None = None
    work_type_id: IdFilter = None
    category_id: IdFilter = None
    priority_id: IdFilter = None
    status_label_id: IdFilter = None
    subject_id: IdFilter = None
    tag_id: IdFilter = None
    due_from: str | date | None = None
    due_to: str | date | None = None
    only_overdue: bool = False
    include_archived: bool = False
    only_archived: bool = False
    today: str | date | None = None
    order_by: str = "name"
    descending: bool = False
    limit: int | None = None
    offset: int = 0


_SELECT = (
    "SELECT p.*, cat.name AS category_name, wt.name AS work_type_name, sub.name AS subject_name,"
    " pri.name AS priority_name, pri.rank AS priority_rank, sl.name AS status_label_name,"
    " ld.person_id AS leader_person_id, lp.display_name AS leader_name,"
    " (SELECT COUNT(*) FROM task t WHERE t.project_id = p.id AND t.archived_at IS NULL) AS task_count,"
    " (SELECT COUNT(*) FROM project c WHERE c.parent_id = p.id AND c.archived_at IS NULL) AS subproject_count"
    " FROM project p LEFT JOIN category cat ON cat.id = p.category_id LEFT JOIN work_type wt ON wt.id = p.work_type_id"
    " LEFT JOIN subject sub ON sub.id = p.subject_id LEFT JOIN priority_level pri ON pri.id = p.priority_id"
    " LEFT JOIN status_label sl ON sl.id = p.status_label_id"
    " LEFT JOIN project_member ld ON ld.project_id = p.id AND ld.role = 'leader'"
    " LEFT JOIN person lp ON lp.id = ld.person_id"
)
_STATE_ORDER = "CASE p.state " + " ".join("WHEN '" + s + "' THEN " + str(i) for i, s in enumerate(STATES)) + " END"
_ORDER: Final = {
    "id": ("p.id", False),
    "name": ("p.name_norm", False),
    "due": ("p.current_due", True),
    "created": ("p.created_at", False),
    "updated": ("p.updated_at", False),
    "priority": ("pri.rank", True),
    "state": (_STATE_ORDER, False),
    "progress": ("p.progress_pct", True),
}


def _ids(value: IdFilter, name: str) -> list[int]:
    if value is None:
        return []
    if isinstance(value, int) and not isinstance(value, bool):
        return [db_ident(value, name)]
    return [db_ident(i, name) for i in id_list(value, name)]


def _where(query: ProjectQuery, today: str) -> tuple[str, str, list[object]]:
    """``(WITH prefix, WHERE clause, parameters)``; identifiers are fixed, every value is a parameter."""
    ctes: list[tuple[str, list[object]]] = []
    clauses: list[str] = []
    params: list[object] = []
    if query.parent_id is not None:
        clauses.append("p.parent_id = ?")
        params.append(db_ident(query.parent_id, "parent_id"))
    if query.roots_only:
        clauses.append("p.parent_id IS NULL")
    if query.under_id is not None:
        ctes.append((
            "below(id) AS (SELECT id FROM project WHERE parent_id = ? UNION SELECT c.id FROM project c JOIN below ON c.parent_id = below.id)",
            [db_ident(query.under_id, "under_id")],
        ))
        clauses.append("p.id IN (SELECT id FROM below)")
    if query.states:
        if any(s not in STATES for s in query.states):
            raise ValidationError("invalid_state", state=str(query.states))
        clauses.append("p.state IN (" + _marks(len(query.states)) + ")")
        params.extend(query.states)
    for column, value, name in (
        ("p.work_type_id", query.work_type_id, "work_type_id"),
        ("p.category_id", query.category_id, "category_id"),
        ("p.priority_id", query.priority_id, "priority_id"),
        ("p.status_label_id", query.status_label_id, "status_label_id"),
    ):
        ids = _ids(value, name)
        if ids:
            clauses.append(column + " IN (" + _marks(len(ids)) + ")")
            params.extend(ids)
    subjects = _ids(query.subject_id, "subject_id")
    if subjects:
        ctes.append((
            "ssub(id) AS (SELECT id FROM subject WHERE id IN (" + _marks(len(subjects))
            + ") UNION SELECT c.id FROM subject c JOIN ssub ON c.parent_id = ssub.id)",
            list(subjects),
        ))
        clauses.append("p.subject_id IN (SELECT id FROM ssub)")
    leaders = _ids(query.leader_person_id, "leader_person_id")
    if leaders:
        clauses.append(
            "EXISTS (SELECT 1 FROM project_member m WHERE m.project_id = p.id AND m.role = 'leader' AND m.person_id IN ("
            + _marks(len(leaders)) + "))"
        )
        params.extend(leaders)
    tags = _ids(query.tag_id, "tag_id")
    if tags:
        clauses.append(
            "EXISTS (SELECT 1 FROM project_tag x WHERE x.project_id = p.id AND x.tag_id IN (" + _marks(len(tags)) + "))"
        )
        params.extend(tags)
    if query.only_archived:
        clauses.append("p.archived_at IS NOT NULL")
    elif not query.include_archived:
        clauses.append("p.archived_at IS NULL")
    due_from = iso_date(query.due_from, field_name="due_from")
    due_to = iso_date(query.due_to, field_name="due_to")
    if due_from:
        clauses.append("p.current_due >= ?")
        params.append(due_from)
    if due_to:
        clauses.append("p.current_due <= ?")
        params.append(due_to)
    if query.only_overdue:
        clauses.append("p.archived_at IS NULL AND p.state NOT IN ('completed', 'cancelled') AND p.current_due < ?")
        params.append(today)
    for word in search_words(query.text):
        key, plain = name_key(word), store.norm(word)
        if not key:
            continue
        clauses.append(
            "(p.name_norm LIKE ? ESCAPE '\\' OR rm_norm(p.summary) LIKE ? ESCAPE '\\' OR rm_norm(p.description) LIKE ?"
            " ESCAPE '\\' OR rm_norm(p.objectives) LIKE ? ESCAPE '\\' OR rm_norm(p.notes) LIKE ? ESCAPE '\\')"
        )
        params.extend([search_pattern(key), *([search_pattern(plain)] * 4)])
    prefix = "WITH RECURSIVE " + ", ".join(sql for sql, _ in ctes) + " " if ctes else ""
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return prefix, where, [p for _, ps in ctes for p in ps] + params


def _order_sql(query: ProjectQuery) -> str:
    if query.order_by not in _ORDER:
        raise ValidationError("invalid_value", field="order_by")
    expression, nulls_last = _ORDER[query.order_by]
    direction = "DESC" if query.descending else "ASC"
    lead = "(" + expression + " IS NULL), " if nulls_last else ""
    return " ORDER BY " + lead + expression + " " + direction + ", p.id " + direction


def _build_rows(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row], today: str) -> list[ProjectRow]:
    if not rows:
        return []
    paths = project_paths(conn)
    projects = conn.execute("SELECT id, parent_id, work_type_id FROM project").fetchall()
    book = PolicyBook(
        deadlines.list_policies(conn),
        {r["id"]: r["parent_id"] for r in projects},
        {r["id"]: r["work_type_id"] for r in projects},
        {},
    )
    people: dict[int, list[str]] = {}
    tag_names: dict[int, list[str]] = {}
    ids = [r["id"] for r in rows]
    for chunk in _in_chunks(ids):
        for r in conn.execute(
            "SELECT m.project_id, p.display_name FROM project_member m JOIN person p ON p.id = m.person_id"
            " WHERE m.role = 'participant' AND m.project_id IN (" + _marks(len(chunk)) + ") ORDER BY p.name_norm, p.id",
            list(chunk),
        ):
            people.setdefault(r["project_id"], []).append(r["display_name"])
        for r in conn.execute(
            "SELECT x.project_id, g.name FROM project_tag x JOIN tag g ON g.id = x.tag_id WHERE x.project_id IN ("
            + _marks(len(chunk)) + ") ORDER BY g.name_norm, g.id",
            list(chunk),
        ):
            tag_names.setdefault(r["project_id"], []).append(r["name"])
    out: list[ProjectRow] = []
    for r in rows:
        path = paths.get(r["id"], (r["name"],))
        policy = book.resolve(project_id=r["id"]).policy
        out.append(
            ProjectRow(
                id=r["id"], uid=r["uid"], parent_id=r["parent_id"], name=r["name"], path=path, depth=len(path),
                summary=r["summary"], description=r["description"], objectives=r["objectives"],
                category_id=r["category_id"], category_name=r["category_name"], work_type_id=r["work_type_id"],
                work_type_name=r["work_type_name"], subject_id=r["subject_id"], subject_name=r["subject_name"],
                priority_id=r["priority_id"], priority_name=r["priority_name"], priority_rank=r["priority_rank"],
                status_label_id=r["status_label_id"], status_label_name=r["status_label_name"], state=r["state"],
                planned_start=r["planned_start"], baseline_due=r["baseline_due"], current_due=r["current_due"],
                forecast_finish=r["forecast_finish"], actual_finish=r["actual_finish"],
                budget_planned=r["budget_planned"], budget_actual=r["budget_actual"],
                effort_planned_h=r["effort_planned_h"], effort_actual_h=r["effort_actual_h"],
                progress_basis=r["progress_basis"], progress_weighting=r["progress_weighting"],
                progress_pct=r["progress_pct"], progress_num=r["progress_num"], progress_den=r["progress_den"],
                progress_basis_txt=r["progress_basis_txt"], notes=r["notes"],
                leader_person_id=r["leader_person_id"], leader_name=r["leader_name"],
                participant_names=tuple(people.get(r["id"], ())), tag_names=tuple(tag_names.get(r["id"], ())),
                task_count=r["task_count"], subproject_count=r["subproject_count"], completed_at=r["completed_at"],
                archived_at=r["archived_at"], created_at=r["created_at"], updated_at=r["updated_at"],
                deadline=deadlines.deadline_status(DeadlineInput.from_row(r), today, policy),
            )
        )
    return out


def list_projects(conn: sqlite3.Connection, query: ProjectQuery | None = None) -> list[ProjectRow]:
    """Projects matching *query* (default: every active project, by name), with names, progress cache, counts and the
    derived deadline status (against ``query.today``, default the local day). Read only."""
    query = query or ProjectQuery()
    today = as_today(query.today)
    prefix, where, params = _where(query, today)
    sql = prefix + _SELECT + where + _order_sql(query)
    limit, offset = paging(query.limit, query.offset)
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params = [*params, limit, offset]
    return _build_rows(conn, conn.execute(sql, params).fetchall(), today)


def count_projects(conn: sqlite3.Connection, query: ProjectQuery | None = None) -> int:
    """How many projects match *query* (``limit`` / ``offset`` ignored)."""
    query = query or ProjectQuery()
    prefix, where, params = _where(query, as_today(query.today))
    return int(conn.execute(prefix + "SELECT COUNT(*) FROM project p" + where, params).fetchone()[0])


def get_project(conn: sqlite3.Connection, project_id: int, *, today: str | date | None = None) -> ProjectRow:
    """One project (archived ones too). ``entity_not_found`` for an unknown id."""
    require_row(conn, "project", project_id, "project_id")
    return _build_rows(conn, conn.execute(_SELECT + " WHERE p.id = ?", (project_id,)).fetchall(), as_today(today))[0]


def project_tree(
    conn: sqlite3.Connection,
    *,
    root_id: int | None = None,
    include_archived: bool = False,
    today: str | date | None = None,
) -> list[ProjectTreeNode]:
    """The project hierarchy as nested nodes (siblings by name): every root project, or just the sub-tree of *root_id*
    (returned as a one-element list). Archived projects, and everything below an archived one, are left out unless
    *include_archived*. Built from one query; a damaged parent ring cannot loop."""
    day = as_today(today)
    if root_id is not None:
        require_row(conn, "project", root_id, "project_id")
    where = "" if include_archived else " WHERE p.archived_at IS NULL"
    rows = _build_rows(conn, conn.execute(_SELECT + where + " ORDER BY p.name_norm, p.id").fetchall(), day)
    by_parent: dict[int | None, list[ProjectRow]] = {}
    for row in rows:
        by_parent.setdefault(row.parent_id, []).append(row)

    def build(row: ProjectRow, seen: frozenset[int]) -> ProjectTreeNode:
        kids = [k for k in by_parent.get(row.id, []) if k.id not in seen]
        return ProjectTreeNode(row, tuple(build(k, seen | {row.id}) for k in kids))

    if root_id is not None:
        top = [row for row in rows if row.id == root_id]
    else:
        top = [row for row in rows if row.parent_id is None]
    return [build(row, frozenset()) for row in top]
