"""Task service: create, edit, states, archive, delete, duplicate, transfer, bulk edit, people, tags, dependencies,
comments, recurrence rules and the list/search reads (spec sections 9, 11 and 16 for the date rules, 27 for history).

Qt-free. Mutations take a ``WorkspaceSession`` and refuse a read-only one before any I/O; every mutation is one
transaction (a savepoint when nested) that also refreshes the progress caches of the task and of its project chain
(``core/work_progress.py``), so a failure midway leaves nothing behind. Reads take a connection.

Decisions (each is covered by a test)

* **Quick-add** needs only a title. Everything else is optional and inherits sensible defaults: state ``not_started``
  with that state's default status label, the work type's default category and default progress mode, and the work
  type's field defaults. A task inherits NOTHING from its project (a purchasing task in an R&D project stays a
  purchasing task).
* **Whitelist.** ``update_task`` accepts ``TASK_EDITABLE`` plus a few relations (``owner_person_id``,
  ``collaborator_ids``, ``tag_ids``, ``field_values``, ``recurrence``). Progress caches, ``completed_at``,
  ``archived_at`` and ids are never writable (``ValueError``); progress is never typed in except ``manual_percent`` in
  the explicit manual mode (``manual_requires_mode``).
* **Archived references are refused** for NEW links (category, subject, priority, label, work type, project, person,
  tag): ``archived_ref``; keeping a link the task already has is fine. A work type must apply to tasks
  (``type_not_applicable``). An archived task is read-only until restored (``item_archived``).
* **Dates.** Strict ISO. Consistency is a WARNING (``UpdateResult.warnings`` / ``work_common.date_warnings``), never an
  error: due/forecast/actual before the planned start, an actual finish in the future. Every date change appends a
  ``deadline_history`` row (old, new, reason, actor). The first current due date also becomes the baseline (see
  ``work_common``).
* **States.** Completing sets ``completed_at`` and, when empty, ``actual_finish`` (today) - recorded with the
  reserved automatic reason; reopening clears ``completed_at`` and only an ``actual_finish`` that is still that
  automatic value. Cancelled / on hold / blocked / waiting are free. The state change is its own audit row.
  Completing a task with open steps is allowed: the progress engine REPORTS the contradiction
  (``work_progress.task_progress_of(...).issues``), nothing is auto-fixed.
* **Archive** is independent of the state (restore keeps it). Archiving a task other live tasks depend on is allowed:
  dependencies are scheduling hints, and an archived predecessor must not block cleaning up; the later scheduling
  phase treats archived tasks as not part of the plan. Restoring needs a live project (``container_archived``) or an
  explicit ``new_project_id``.
* **Delete** only while the task has no history (``work_common.has_history``): no progress or deadline history and no
  audit row beyond its creation, field values and comments. Otherwise ``has_history`` (archive instead). A task with a
  workflow instance is ``in_use``.
* **Duplicate** copies the task's definition (text, classification, estimates, mode, recurrence, people, tags, custom
  values, steps reset to open) but no history, comments, dependencies, dates (unless ``keep_dates``) or external
  reference, and starts ``not_started``.
* **Recurrence** is stored as a validated rule (``validate_recurrence``) and expanded by the pure
  ``next_occurrences``. NOTHING spawns tasks from a rule in this phase: it is data for the calendar/scheduling work.
* **Bulk edit** is all or nothing: ``preview_bulk_update`` reports per task what would change or why it cannot,
  ``bulk_update_tasks`` refuses the whole batch if any task cannot be updated (``skip_blocked=True`` applies the rest
  instead), and groups the audit rows of one batch under a shared ``batch_uid``.
* **History** of the operations: ``task_created``, ``task_duplicated``, ``task_updated``, ``task_state_changed``,
  ``task_archived``, ``task_restored``, ``task_deleted``, ``task_transferred``, ``task_owner_changed``,
  ``task_members_changed``, ``task_tags_changed``, ``task_dependency_added`` / ``_updated`` / ``_removed``, plus the
  shared ``comment_*`` and ``field_values_set`` (see ``AUDIT_OPERATIONS``; each has an ``audit.op.<op>`` label).
"""

# ruff: noqa: S608  (SQL text is built from fixed identifiers and "?" lists only; every value is a parameter)
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Final

from researchmanager.core import deadlines, store, work_common as common, work_progress, worktypes
from researchmanager.core.audit import new_uid
from researchmanager.core.classification import name_key
from researchmanager.core.constants import DATE_FIELDS, DEP_KINDS, PROGRESS_MODES, STATES
from researchmanager.core.deadlines import DeadlineInput, DeadlineResult, PolicyBook
from researchmanager.core.work_common import (
    KEEP,
    TITLE_MAX,
    UpdateResult,
    as_today,
    check_refs,
    check_unknown,
    check_work_type_applies,
    clean_reason,
    copy_value_rows,
    db_ident,
    date_rows,
    date_warnings,
    default_baseline,
    diff_of,
    guard,
    has_history,
    id_list,
    ident,
    insert_row,
    iso_date,
    json_text,
    line,
    multiline,
    number,
    paging,
    percent,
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
    "BulkResult",
    "BulkRow",
    "DependencyRow",
    "TASK_EDITABLE",
    "TaskQuery",
    "TaskRow",
    "add_dependency",
    "archive_task",
    "bulk_update_tasks",
    "count_tasks",
    "create_task",
    "delete_task",
    "duplicate_task",
    "get_task",
    "list_dependencies",
    "list_tasks",
    "next_occurrences",
    "preview_bulk_update",
    "remove_dependency",
    "restore_task",
    "set_state",
    "transfer_tasks",
    "update_dependency",
    "update_task",
    "validate_recurrence",
]

AUDIT_OPERATIONS: Final = (
    "task_created",
    "task_duplicated",
    "task_updated",
    "task_state_changed",
    "task_archived",
    "task_restored",
    "task_deleted",
    "task_transferred",
    "task_owner_changed",
    "task_members_changed",
    "task_tags_changed",
    "task_dependency_added",
    "task_dependency_updated",
    "task_dependency_removed",
)

TASK_EDITABLE: Final = frozenset(
    {
        "title", "summary", "description", "project_id", "category_id", "work_type_id", "subject_id", "priority_id",
        "status_label_id", "state", "planned_start", "baseline_due", "current_due", "forecast_finish",
        "actual_finish", "estimated_duration_days", "estimated_effort_h", "actual_effort_h", "progress_mode",
        "manual_percent", "agg_weight", "external_ref", "notes",
    }
)  # fmt: skip
_RELATIONS: Final = frozenset({"owner_person_id", "collaborator_ids", "tag_ids", "field_values", "recurrence"})
_COPIED_COLUMNS: Final = (
    "summary", "description", "category_id", "work_type_id", "subject_id", "priority_id", "estimated_duration_days",
    "estimated_effort_h", "progress_mode", "agg_weight", "recurrence_json", "notes",
)  # fmt: skip
_CLASSIFICATION_TABLES: Final = {"category_id": "category", "subject_id": "subject", "priority_id": "priority_level"}
MAX_LAG_DAYS: Final = 3650
MAX_SHIFT_DAYS: Final = 3650


# ================================================================================================== recurrence


FREQUENCIES: Final = ("daily", "weekly", "monthly", "yearly")
WEEKDAYS: Final = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")  # a Sunday-first week (spec section 25)
MAX_INTERVAL: Final = 1000
MAX_COUNT: Final = 10_000
MAX_OCCURRENCES: Final = 1000
_RULE_KEYS: Final = frozenset({"frequency", "interval", "weekdays", "until", "count"})


def _bad_rule(problem: str) -> ValidationError:
    return ValidationError("bad_recurrence", reason=t(f"tasks.recurrence_problem.{problem}"), detail=problem)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_recurrence(rule: object) -> dict[str, object]:
    """Validate a recurrence rule and return it in canonical form (what ``recurrence_json`` stores).

    The rule is a closed vocabulary (nothing is ever executed): a JSON object (or the same as text) with

    * ``frequency``: ``daily`` | ``weekly`` | ``monthly`` | ``yearly`` (required);
    * ``interval``: a whole number 1..1000, every N periods (default 1);
    * ``weekdays``: for ``weekly`` only, a non-empty list of ``sun mon tue wed thu fri sat`` (default: the start day);
    * ``until``: the last allowed date (ISO, inclusive), or
    * ``count``: the number of occurrences, the first one being the start (1..10000). ``until`` and ``count``
      exclude each other; with neither the rule never ends.

    Raises ``ValidationError("bad_recurrence", reason=<Hebrew text>)``.
    """
    if isinstance(rule, str):
        try:
            rule = json.loads(rule)
        except ValueError as exc:
            raise _bad_rule("not_an_object") from exc
    if not isinstance(rule, Mapping):
        raise _bad_rule("not_an_object")
    if set(rule) - _RULE_KEYS:
        raise _bad_rule("unknown_key")
    frequency = rule.get("frequency")
    if frequency is None:
        raise _bad_rule("frequency_missing")
    if frequency not in FREQUENCIES:
        raise _bad_rule("frequency_unknown")
    interval = rule.get("interval", 1)
    if not _is_int(interval) or not 1 <= interval <= MAX_INTERVAL:
        raise _bad_rule("interval_invalid")
    canonical: dict[str, object] = {"frequency": frequency, "interval": interval}
    if "weekdays" in rule:
        weekdays = rule["weekdays"]
        if frequency != "weekly":
            raise _bad_rule("weekdays_only_weekly")
        if (
            not isinstance(weekdays, list | tuple)
            or not weekdays
            or any(w not in WEEKDAYS for w in weekdays)
            or len(set(weekdays)) != len(weekdays)
        ):
            raise _bad_rule("weekdays_invalid")
        canonical["weekdays"] = [w for w in WEEKDAYS if w in weekdays]
    if "until" in rule and "count" in rule:
        raise _bad_rule("until_and_count")
    if "until" in rule:
        try:
            until = iso_date(rule["until"], field_name="until")
        except ValidationError as exc:
            raise _bad_rule("until_invalid") from exc
        if until is None:
            raise _bad_rule("until_invalid")
        canonical["until"] = until
    if "count" in rule:
        count = rule["count"]
        if not _is_int(count) or not 1 <= count <= MAX_COUNT:
            raise _bad_rule("count_invalid")
        canonical["count"] = count
    return canonical


def _clamped(year: int, month: int, day: int) -> date:
    """The date ``year-month-day``, the day clamped to the month's last day (31 January + 1 month -> 28/29 February)."""
    month_index = year * 12 + (month - 1)
    year, month = divmod(month_index, 12)
    month += 1
    first_next = date(year + (month == 12), month % 12 + 1, 1)
    last = (first_next - timedelta(days=1)).day
    return date(year, month, min(day, last))


def _candidates(rule: Mapping[str, object], start: date):
    """Occurrence dates of a canonical rule in increasing order, beginning with the first one on/after *start*."""
    interval = int(rule["interval"])  # type: ignore[call-overload]
    frequency = rule["frequency"]
    step = 0
    if frequency == "daily":
        while True:
            yield start + timedelta(days=step * interval)
            step += 1
    elif frequency == "weekly":
        week_start = start - timedelta(days=(start.weekday() + 1) % 7)  # the Sunday that opens start's week
        wanted = rule.get("weekdays") or [WEEKDAYS[(start.weekday() + 1) % 7]]
        offsets = sorted(WEEKDAYS.index(w) for w in wanted)  # type: ignore[union-attr]
        while True:
            base = week_start + timedelta(days=7 * interval * step)
            for offset in offsets:
                candidate = base + timedelta(days=offset)
                if candidate >= start:
                    yield candidate
            step += 1
    elif frequency == "monthly":
        while True:
            yield _clamped(start.year, start.month + step * interval, start.day)
            step += 1
    else:
        while True:
            yield _clamped(start.year + step * interval, start.month, start.day)
            step += 1


def next_occurrences(rule: object, start: date | str, n: int) -> list[date]:
    """The first *n* occurrence dates of a recurrence rule, beginning at *start* (which is the first occurrence when
    it fits the pattern; for a weekly rule with weekdays, the first listed day on/after it).

    Pure: no database, no clock. Monthly/yearly occurrences keep the start's day-of-month and are clamped to the last
    day of a shorter month (31 January -> 28/29 February -> 31 March). ``until`` is inclusive; ``count`` counts from the
    start. Fewer than *n* dates come back when the rule ends sooner or the calendar runs out (year 9999).
    ``n`` is limited to ``MAX_OCCURRENCES``. Nothing here creates tasks.
    """
    if not _is_int(n) or n < 0 or n > MAX_OCCURRENCES:
        raise ValueError(f"n must be a whole number in 0..{MAX_OCCURRENCES}")
    canonical = validate_recurrence(rule)
    first = deadlines.parse_iso_date(start, field="start")
    if first is None:
        raise ValidationError("bad_date", field="start")
    limit = min(n, int(canonical.get("count", MAX_COUNT)))  # type: ignore[call-overload]
    until = date.fromisoformat(str(canonical["until"])) if "until" in canonical else None
    found: list[date] = []
    try:
        for candidate in _candidates(canonical, first):
            if len(found) >= limit or (until is not None and candidate > until):
                break
            found.append(candidate)
    except (OverflowError, ValueError):  # ran past the last representable date
        pass
    return found


def _recurrence_json(value: object) -> str | None:
    return None if value is None else json_text(validate_recurrence(value))


def _decode_recurrence(text: object) -> dict[str, object] | None:
    if not text:
        return None
    try:
        data = json.loads(str(text))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# ================================================================================================== planning an update


@dataclass
class _Plan:
    """A validated edit of one task, ready to apply (also what the bulk preview shows)."""

    old: sqlite3.Row
    values: dict[str, object] = field(default_factory=dict)  # columns to write (changed ones only)
    consequences: set[str] = field(default_factory=set)  # columns the state rules wrote
    reasons: dict[str, str] = field(default_factory=dict)  # deadline_history reason overrides
    warnings: tuple[str, ...] = ()
    owner: object = KEEP
    collaborators: list[int] | None = None
    tags: list[int] | None = None
    field_values: Mapping[object, object] | None = None
    recurrence_set: bool = False

    @property
    def has_relations(self) -> bool:
        return (
            self.owner is not KEEP
            or self.collaborators is not None
            or self.tags is not None
            or bool(self.field_values)
        )

    @property
    def is_empty(self) -> bool:
        return not self.values and not self.has_relations

    @property
    def note(self) -> str:
        """Why the progress figure may change (the ``history.note.<note>`` key)."""
        keys = set(self.values)
        if "state" in keys:
            return "state"
        if keys & {"progress_mode", "manual_percent"}:
            return "mode"
        if "project_id" in keys:
            return "transfer"
        if keys & {"estimated_effort_h", "agg_weight"}:
            return "weight"
        return "update"


def _text_values(raw: Mapping[str, object]) -> dict[str, object]:
    values: dict[str, object] = {}
    if "title" in raw:
        title = line(raw["title"], field_name="title", required=True, max_len=TITLE_MAX)
        values["title"] = title
        values["title_norm"] = name_key(title)
    for column, limit in (("summary", 1000), ("description", 50_000), ("notes", 50_000)):
        if column in raw:
            values[column] = multiline(raw[column], field_name=column, max_len=limit)
    if "external_ref" in raw:
        values["external_ref"] = line(raw["external_ref"], field_name="external_ref")
    return values


def _id_values(conn: sqlite3.Connection, raw: Mapping[str, object], old: Mapping[str, object] | None) -> dict[str, object]:
    ids: dict[str, object] = {}
    for column in ("project_id", "category_id", "subject_id", "priority_id", "work_type_id", "status_label_id"):
        if column in raw:
            value = raw[column]
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise ValidationError("invalid_value", field=column)
            ids[column] = value
    check_refs(conn, ids, old)
    if "project_id" in ids and ids["project_id"] is not None:
        current = None if old is None else old["project_id"]
        if ids["project_id"] != current:
            require_live(conn, "project", ids["project_id"], "project_id")
    return ids


def _number_values(raw: Mapping[str, object]) -> dict[str, object]:
    values: dict[str, object] = {}
    for column in ("estimated_duration_days", "estimated_effort_h", "actual_effort_h"):
        if column in raw:
            values[column] = number(raw[column], field_name=column)
    if "agg_weight" in raw:
        values["agg_weight"] = number(raw["agg_weight"], field_name="agg_weight", positive=True)
    if "manual_percent" in raw:
        values["manual_percent"] = percent(raw["manual_percent"], field_name="manual_percent")
    if "progress_mode" in raw:
        mode = raw["progress_mode"]
        if not isinstance(mode, str) or mode not in PROGRESS_MODES:
            raise ValidationError("invalid_value", field="progress_mode")
        values["progress_mode"] = mode
    return values


def _date_values(raw: Mapping[str, object]) -> dict[str, object]:
    return {column: iso_date(raw[column], field_name=column) for column in DATE_FIELDS if column in raw}


def _check_person_ids(conn: sqlite3.Connection, ids: Iterable[int]) -> None:
    for person_id in ids:
        require_live(conn, "person", person_id, "person_id")


def _plan_relations(conn: sqlite3.Connection, plan: _Plan, raw: Mapping[str, object]) -> None:
    """The relation parts of an edit (validated now, applied by ``_apply``). Only NEW links must be live."""
    old_id = plan.old["id"]
    if "owner_person_id" in raw:
        owner = None if raw["owner_person_id"] is None else ident(raw["owner_person_id"], "owner_person_id")
        current = conn.execute(
            "SELECT person_id FROM task_member WHERE task_id = ? AND role = 'owner'", (old_id,)
        ).fetchone()
        if owner != (None if current is None else current["person_id"]):
            if owner is not None:
                require_live(conn, "person", owner, "owner_person_id")
            plan.owner = owner
    if "collaborator_ids" in raw:
        wanted = id_list(raw["collaborator_ids"], "collaborator_ids")
        now_ids = [
            r["person_id"]
            for r in conn.execute("SELECT person_id FROM task_member WHERE task_id = ? AND role = 'collaborator'", (old_id,))
        ]
        _check_person_ids(conn, [p for p in wanted if p not in now_ids])
        if set(wanted) != set(now_ids):
            plan.collaborators = wanted
    if "tag_ids" in raw:
        wanted = id_list(raw["tag_ids"], "tag_ids")
        now_ids = [r["tag_id"] for r in conn.execute("SELECT tag_id FROM task_tag WHERE task_id = ?", (old_id,))]
        for tag_id in wanted:
            if tag_id not in now_ids:
                require_live(conn, "tag", tag_id, "tag_ids")
        if set(wanted) != set(now_ids):
            plan.tags = wanted
    if "field_values" in raw and raw["field_values"] is not None:
        if not isinstance(raw["field_values"], Mapping):
            raise ValidationError("invalid_value", field="field_values")
        plan.field_values = raw["field_values"]


def _plan_task(conn: sqlite3.Connection, old: sqlite3.Row, raw: Mapping[str, object], *, stamp: str, today: str) -> _Plan:
    """Validate an edit of *old* (``raw`` is the caller's ``changes``) and compute everything it implies."""
    check_unknown(raw, TASK_EDITABLE | _RELATIONS, what="task")
    if old["archived_at"] is not None:
        raise ValidationError("item_archived", entity="task", id=old["id"])
    plan = _Plan(old)
    wanted: dict[str, object] = {**_text_values(raw), **_number_values(raw), **_date_values(raw)}
    wanted.update(_id_values(conn, raw, old))
    if "recurrence" in raw:
        wanted["recurrence_json"] = _recurrence_json(raw["recurrence"])
    if "state" in raw and raw["state"] is None:
        raise ValidationError("invalid_state", state="None")
    if "state" in raw or "status_label_id" in raw:
        state, label = resolve_state_and_label(
            conn, old, {k: raw[k] for k in ("state", "status_label_id") if k in raw}
        )
        wanted["state"] = state
        if "status_label_id" in raw or label != old["status_label_id"]:
            wanted["status_label_id"] = label
    final_mode = wanted.get("progress_mode", old["progress_mode"])
    if raw.get("manual_percent") is not None and final_mode != "manual":
        raise ValidationError("manual_requires_mode")
    default_baseline(old, wanted)  # type: ignore[arg-type]
    plan.values = {k: v for k, v in wanted.items() if old[k] != v}
    if "work_type_id" in plan.values:
        check_work_type_applies(conn, plan.values["work_type_id"], "applies_task", "task")  # type: ignore[arg-type]
    if "state" in plan.values:
        state_plan = plan_state(conn, "task", old["id"], old, str(plan.values["state"]), wanted, stamp)
        plan.values.update(state_plan.values)
        plan.consequences = state_plan.consequences
        plan.reasons = state_plan.reasons
        plan.values = {k: v for k, v in plan.values.items() if old[k] != v}
    if set(plan.values) & set(DATE_FIELDS):
        plan.warnings = date_warnings({**{c: old[c] for c in DATE_FIELDS}, **plan.values}, today=today)
    _plan_relations(conn, plan, raw)
    return plan


def _date_history_rows(plan: _Plan) -> list[tuple[str, str | None, str | None, str | None]]:
    rows = date_rows(plan.old, plan.values)
    return [(f, a, b, plan.reasons.get(f)) for f, a, b, _ in rows]


def _audit_groups(plan: _Plan, diff: dict[str, tuple[object, object]]) -> list[tuple[str, dict[str, tuple[object, object]]]]:
    """Split the shown diff into the ``task_state_changed`` row (the state and what the state rule wrote) and the
    ``task_updated`` row (everything else)."""
    shown = shown_changes(diff)
    groups: list[tuple[str, dict[str, tuple[object, object]]]] = []
    if "state" in shown:
        state_keys = {"state", "completed_at", "status_label_id"} | (plan.consequences & set(shown))
        state_part = {k: v for k, v in shown.items() if k in state_keys}
        rest = {k: v for k, v in shown.items() if k not in state_keys}
        groups.append(("task_state_changed", state_part))
        if rest:
            groups.append(("task_updated", rest))
    elif shown:
        groups.append(("task_updated", shown))
    return groups


def _apply(
    session: WorkspaceSession,
    plan: _Plan,
    *,
    reason: str | None,
    batch_uid: str | None = None,
    pending: list[tuple[int, int | None]] | None = None,
) -> dict[str, tuple[object, object]]:
    """Write a plan (inside the caller's transaction or its own). ``pending`` collects ``(task, old project)`` pairs
    so a bulk caller refreshes the progress caches once at the end; without it they are refreshed here."""
    conn = session.conn
    task_id = int(plan.old["id"])
    changed: dict[str, tuple[object, object]] = {}
    with tx(conn):
        diff = diff_of(plan.old, plan.values)
        if plan.values:
            update_columns(session, "task", task_id, plan.values)
        write_deadline_rows(session, "task", task_id, _date_history_rows(plan), reason)
        for operation, part in _audit_groups(plan, diff):
            record(session, "task", task_id, operation, part, reason, batch_uid)
        changed.update(shown_changes(diff))
        changed.update(_apply_relations(session, plan, reason, batch_uid))
        if plan.values or plan.has_relations:
            if pending is not None:
                pending.append((task_id, plan.old["project_id"] if "project_id" in plan.values else None))
            else:
                _refresh(session, task_id, plan, plan.old["project_id"] if "project_id" in plan.values else None)
    return changed


def _refresh(session: WorkspaceSession, task_id: int, plan: _Plan, left_project: int | None) -> None:
    work_progress.refresh_tasks(session, [task_id], note=plan.note, extra_projects=[left_project])


def _apply_relations(
    session: WorkspaceSession, plan: _Plan, reason: str | None, batch_uid: str | None
) -> dict[str, tuple[object, object]]:
    """Owner, collaborators, tags and custom values of an edit; each keeps its own audit row."""
    conn = session.conn
    task_id = int(plan.old["id"])
    changed: dict[str, tuple[object, object]] = {}
    if plan.owner is not KEEP:
        before = common.role_person_ids(conn, "task", task_id, "owner")
        common.set_single(session, "task", task_id, plan.owner, reason=reason, batch_uid=batch_uid)
        changed["owner_person_id"] = (before[0] if before else None, plan.owner)
    if plan.collaborators is not None:
        before = common.role_person_ids(conn, "task", task_id, "collaborator")
        common.set_role_members(
            session, "task", task_id, "collaborator", plan.collaborators, reason=reason, batch_uid=batch_uid
        )
        changed["collaborator_ids"] = (before, plan.collaborators)
    if plan.tags is not None:
        before = [int(r["id"]) for r in common.get_tags(conn, "task", task_id)]
        common.set_tags(session, "task", task_id, plan.tags, reason=reason, batch_uid=batch_uid)
        changed["tag_ids"] = (before, plan.tags)
    if plan.field_values:
        values = worktypes.set_values(session, "task", task_id, plan.field_values, reason=reason)  # type: ignore[arg-type]
        if values:
            changed["field_values"] = ({k: v[0] for k, v in values.items()}, {k: v[1] for k, v in values.items()})
    if plan.values.get("work_type_id") is not None:  # reclassified: the new type's empty fields get their defaults
        worktypes.apply_defaults(session, "task", task_id)
    return changed


# ================================================================================================== create


def _check_estimates_and_defaults(
    conn: sqlite3.Connection, values: dict[str, object], work_type_id: int | None, supplied: Mapping[str, object]
) -> None:
    """Work type defaults for what the caller did not give: its default category and default progress mode."""
    if work_type_id is None:
        return
    wt = store.require(conn, "work_type", work_type_id)
    if supplied.get("category_id") is None and wt["default_category_id"] is not None:
        category = conn.execute(
            "SELECT id FROM category WHERE id = ? AND archived_at IS NULL", (wt["default_category_id"],)
        ).fetchone()
        if category is not None:
            values["category_id"] = category["id"]
    if "progress_mode" not in supplied:
        values["progress_mode"] = wt["default_progress_mode"]


@guard
def create_task(
    session: WorkspaceSession,
    title: str,
    *,
    project_id: int | None = None,
    summary: str | None = None,
    description: str | None = None,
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
    estimated_duration_days: float | None = None,
    estimated_effort_h: float | None = None,
    actual_effort_h: float | None = None,
    progress_mode: str | None = None,
    manual_percent: float | None = None,
    agg_weight: float | None = None,
    recurrence: Mapping[str, object] | str | None = None,
    external_ref: str | None = None,
    notes: str | None = None,
    owner_person_id: int | None = None,
    collaborator_ids: Sequence[int] = (),
    tag_ids: Sequence[int] = (),
    field_values: Mapping[object, object] | None = None,
) -> int:
    """Create a task and return its id. Only *title* is required (quick-add): see the module docstring for the
    defaults. Dates warnings: ``date_warnings(get_task(...))``-style via ``work_common.date_warnings`` on the row.

    Owner, collaborators, tags and custom values are part of the creation: they appear in the one ``task_created``
    audit row (plus the ``field_values_set`` row of the custom values) and never count as "history" for ``delete_task``.
    A task created ``completed`` records its completion like a state change would. Nothing is written when anything is
    invalid; the progress caches of the task and of its project chain are initialised in the same transaction.
    """
    session.require_writable()
    conn = session.conn
    supplied: dict[str, object] = {
        k: v
        for k, v in {
            "title": title, "summary": summary, "description": description, "project_id": project_id,
            "category_id": category_id, "work_type_id": work_type_id, "subject_id": subject_id,
            "priority_id": priority_id, "status_label_id": status_label_id, "state": state,
            "planned_start": planned_start, "baseline_due": baseline_due, "current_due": current_due,
            "forecast_finish": forecast_finish, "actual_finish": actual_finish,
            "estimated_duration_days": estimated_duration_days, "estimated_effort_h": estimated_effort_h,
            "actual_effort_h": actual_effort_h, "manual_percent": manual_percent, "agg_weight": agg_weight,
            "external_ref": external_ref, "notes": notes,
        }.items()
        if k == "title" or v is not None
    }
    if progress_mode is not None:
        supplied["progress_mode"] = progress_mode
    if state is not None:
        supplied["state"] = state
    stamp = store.now()
    values: dict[str, object] = {**_text_values(supplied), **_number_values(supplied), **_date_values(supplied)}
    ids = _id_values(conn, supplied, None)
    values.update(ids)
    if recurrence is not None:
        values["recurrence_json"] = _recurrence_json(recurrence)
    check_work_type_applies(conn, values.get("work_type_id"), "applies_task", "task")  # type: ignore[arg-type]
    _check_estimates_and_defaults(conn, values, values.get("work_type_id"), supplied)  # type: ignore[arg-type]
    new_state, label = resolve_state_and_label(
        conn, None, {k: supplied[k] for k in ("state", "status_label_id") if k in supplied}
    )
    values["state"], values["status_label_id"] = new_state, label
    if values.get("manual_percent") is not None and values.get("progress_mode", "auto") != "manual":
        raise ValidationError("manual_requires_mode")
    default_baseline(None, values)
    state_plan = plan_state(conn, "task", None, None, new_state, values, stamp)
    values.update({k: v for k, v in state_plan.values.items()})
    owner = None if owner_person_id is None else ident(owner_person_id, "owner_person_id")
    collaborators = id_list(collaborator_ids, "collaborator_ids")
    tags = id_list(tag_ids, "tag_ids")
    for person_id in ([owner] if owner is not None else []) + collaborators:
        require_live(conn, "person", person_id, "person_id")
    for tag_id in tags:
        require_live(conn, "tag", tag_id, "tag_ids")
    if field_values is not None and not isinstance(field_values, Mapping):
        raise ValidationError("invalid_value", field="field_values")
    with tx(conn):
        task_id = _insert_task(session, values, owner, collaborators, tags, state_plan.reasons)
        if field_values:
            worktypes.set_values(session, "task", task_id, field_values)
        if values.get("work_type_id") is not None:
            worktypes.apply_defaults(session, "task", task_id)
        work_progress.refresh_task(session, task_id, history=False)
        work_progress.refresh_project_chain(session, values.get("project_id"), note="task_added")  # type: ignore[arg-type]
    return task_id


def _insert_task(
    session: WorkspaceSession,
    values: dict[str, object],
    owner: int | None,
    collaborators: Sequence[int],
    tags: Sequence[int],
    reasons: Mapping[str, str],
    *,
    operation: str = "task_created",
    extra: Mapping[str, tuple[object, object]] | None = None,
    batch_uid: str | None = None,
) -> int:
    """The task row, its people and tags, the creation audit row and the automatic ``actual_finish`` history."""
    conn = session.conn
    shown_extra: dict[str, tuple[object, object]] = dict(extra or {})
    if owner is not None:
        shown_extra["owner"] = (None, _name_of(conn, owner))
    if collaborators:
        shown_extra["collaborators"] = (None, [_name_of(conn, p) for p in collaborators])
    if tags:
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM tag")}
        shown_extra["tags"] = (None, [names.get(tag_id) for tag_id in tags])
    task_id = insert_row(
        session, "task", values, kind="task", operation=operation, extra=shown_extra, batch_uid=batch_uid
    )
    stamp = store.now()
    for person_id, role in [(owner, "owner")] * (owner is not None) + [(p, "collaborator") for p in collaborators]:
        conn.execute(
            "INSERT INTO task_member (task_id, person_id, role, created_at) VALUES (?, ?, ?, ?)",
            (task_id, person_id, role, stamp),
        )
    for tag_id in tags:
        conn.execute("INSERT INTO task_tag (task_id, tag_id) VALUES (?, ?)", (task_id, tag_id))
    if values.get("actual_finish") is not None and reasons.get("actual_finish"):
        write_deadline_rows(
            session, "task", task_id, [("actual_finish", None, str(values["actual_finish"]), reasons["actual_finish"])], None
        )
    return task_id


def _name_of(conn: sqlite3.Connection, person_id: int) -> str | None:
    row = conn.execute("SELECT display_name FROM person WHERE id = ?", (person_id,)).fetchone()
    return None if row is None else row["display_name"]


# ================================================================================================== update, state, archive


@guard
def update_task(
    session: WorkspaceSession, task_id: int, changes: Mapping[str, object], *, reason: str | None = None,
    today: str | date | None = None,
) -> UpdateResult:
    """Partial update of one task (see ``TASK_EDITABLE`` and the module docstring). Returns what changed (column ->
    (old, new); relations under ``owner_person_id`` / ``collaborator_ids`` / ``tag_ids`` / ``field_values``) and the
    date-consistency ``warnings``. Nothing changes (and nothing is audited) when every value equals the stored one.

    A change of ``state`` (or of ``status_label_id``, which maps to a state) follows the state rules and gets its own
    ``task_state_changed`` audit row; every date change appends a ``deadline_history`` row carrying *reason*.
    ``ValueError`` for a key that is not editable.
    """
    session.require_writable()
    conn = session.conn
    clean = clean_reason(reason)
    old = require_row(conn, "task", task_id, "task_id")
    plan = _plan_task(conn, old, changes, stamp=store.now(), today=as_today(today))
    if plan.is_empty:
        return UpdateResult({}, plan.warnings)
    with tx(conn):
        changed = _apply(session, plan, reason=clean)
    return UpdateResult(changed, plan.warnings)


def set_state(
    session: WorkspaceSession, task_id: int, state: str, *, reason: str | None = None
) -> UpdateResult:
    """Change the execution state with the rules of the module docstring (completed sets ``completed_at`` and the
    automatic ``actual_finish``; leaving it clears them; the rest is free). The state change is recorded with *reason*."""
    return update_task(session, task_id, {"state": state}, reason=reason)


@guard
def archive_task(session: WorkspaceSession, task_id: int) -> bool:
    """Archive a task (its state stays). ``False`` when it already is archived. Dependent tasks do not block it."""
    session.require_writable()
    conn = session.conn
    row = require_row(conn, "task", task_id, "task_id")
    if row["archived_at"] is not None:
        return False
    with tx(conn):
        update_columns(session, "task", row["id"], {"archived_at": store.now()})
        record(session, "task", row["id"], "task_archived", {"archived_at": (None, "1")})
        work_progress.refresh_tasks(session, [row["id"]], note="archived")
    return True


@guard
def restore_task(session: WorkspaceSession, task_id: int, *, new_project_id: int | None | object = KEEP) -> bool:
    """Bring an archived task back with the state it had. The project must be live (``container_archived``) unless
    ``new_project_id`` names another live project (or ``None``: projectless). ``False`` when it was not archived."""
    session.require_writable()
    conn = session.conn
    row = require_row(conn, "task", task_id, "task_id")
    if row["archived_at"] is None:
        return False
    target = row["project_id"] if new_project_id is KEEP else new_project_id
    if new_project_id is not KEEP and new_project_id is not None:
        require_live(conn, "project", new_project_id, "new_project_id")
    elif target is not None:
        project = require_row(conn, "project", target, "project_id")
        if project["archived_at"] is not None:
            raise ValidationError("container_archived", entity="project", id=target)
    values: dict[str, object] = {"archived_at": None}
    if target != row["project_id"]:
        values["project_id"] = target
    with tx(conn):
        update_columns(session, "task", row["id"], values)
        changes: dict[str, tuple[object, object]] = {"archived_at": ("1", None)}
        if "project_id" in values:
            changes["project_id"] = (row["project_id"], target)
        record(session, "task", row["id"], "task_restored", changes)
        work_progress.refresh_tasks(session, [row["id"]], note="restored", extra_projects=[row["project_id"]])
    return True


@guard
def delete_task(session: WorkspaceSession, task_id: int) -> None:
    """Delete a task for good, only while it has no history (``has_history`` otherwise; archive instead). Its steps,
    members, tags, dependencies, comments and custom values go with it; its deadline policy is cleared. A task with a
    workflow instance is ``in_use``."""
    session.require_writable()
    conn = session.conn
    row = require_row(conn, "task", task_id, "task_id")
    if has_history(conn, "task", row["id"]):
        raise ValidationError("has_history", entity="task", id=row["id"])
    if conn.execute("SELECT 1 FROM workflow_instance WHERE task_id = ?", (row["id"],)).fetchone() is not None:
        raise ValidationError("in_use", entity="task", id=row["id"])
    with tx(conn):
        deadlines.clear_policy(session, "task", row["id"])
        conn.execute("DELETE FROM task WHERE id = ?", (row["id"],))
        record(
            session, "task", row["id"], "task_deleted",
            {"title": (row["title"], None), "project_id": (row["project_id"], None)},
        )
        work_progress.refresh_project_chain(session, row["project_id"], note="task_removed")


# ================================================================================================== duplicate, transfer


def clone_task(
    session: WorkspaceSession,
    source: sqlite3.Row,
    *,
    project_id: int | None,
    title: str | None = None,
    with_steps: bool = True,
    keep_dates: bool = False,
    operation: str = "task_duplicated",
    batch_uid: str | None = None,
) -> int:
    """Copy a task row into *project_id* (no validation of the target: callers check it). Used by ``duplicate_task``
    and by the deep project copy. Does not refresh the project chain (the caller does, once)."""
    conn = session.conn
    values: dict[str, object] = {column: source[column] for column in _COPIED_COLUMNS}
    values["title"] = title or _copy_title(source["title"])
    values["title_norm"] = name_key(values["title"])
    values["project_id"] = project_id
    values["state"] = "not_started"
    values["status_label_id"] = common.default_label_id(conn, "not_started")
    values["external_ref"] = None
    if keep_dates:
        values["planned_start"] = source["planned_start"]
        values["current_due"] = values["baseline_due"] = source["current_due"]
    for column, table in _CLASSIFICATION_TABLES.items():  # a copy is a NEW link: an archived label is not carried over
        if values[column] is not None and conn.execute(
            "SELECT 1 FROM " + table + " WHERE id = ? AND archived_at IS NULL", (values[column],)  # noqa: S608
        ).fetchone() is None:
            values[column] = None
    owner, collaborators = _live_members(conn, source["id"])
    tags = [
        r["tag_id"]
        for r in conn.execute(
            "SELECT x.tag_id FROM task_tag x JOIN tag g ON g.id = x.tag_id WHERE x.task_id = ? AND g.archived_at IS NULL",
            (source["id"],),
        )
    ]
    task_id = _insert_task(
        session, values, owner, collaborators, tags, {}, operation=operation,
        extra={"source_task_id": (None, source["id"])}, batch_uid=batch_uid,
    )
    copy_value_rows(conn, "task", source["id"], task_id)
    if with_steps:
        _copy_steps(conn, source["id"], task_id, keep_dates)
    return task_id


def _live_members(conn: sqlite3.Connection, task_id: int) -> tuple[int | None, list[int]]:
    rows = conn.execute(
        "SELECT m.person_id, m.role FROM task_member m JOIN person p ON p.id = m.person_id"
        " WHERE m.task_id = ? AND p.archived_at IS NULL AND m.role IN ('owner', 'collaborator') ORDER BY m.created_at, m.person_id",
        (task_id,),
    ).fetchall()
    owner = next((r["person_id"] for r in rows if r["role"] == "owner"), None)
    return owner, [r["person_id"] for r in rows if r["role"] == "collaborator"]


def _copy_steps(conn: sqlite3.Connection, source_id: int, target_id: int, keep_dates: bool) -> None:
    """Live steps of the source, reopened, in order (removed steps are history and stay behind)."""
    rows = conn.execute(
        "SELECT * FROM step WHERE task_id = ? AND removed_at IS NULL ORDER BY position, id", (source_id,)
    ).fetchall()
    stamp = store.now()
    for position, step in enumerate(rows, start=1):
        assignee = step["assignee_id"]
        if assignee is not None and conn.execute(
            "SELECT 1 FROM person WHERE id = ? AND archived_at IS NULL", (assignee,)
        ).fetchone() is None:
            assignee = None
        state = "na" if step["state"] == "na" else "open"
        conn.execute(
            "INSERT INTO step (uid, task_id, name, description, position, state, fraction, weight, assignee_id,"
            " start_date, due_date, notes, stage_key, completed_at, removed_at, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)",
            (
                new_uid(), target_id, step["name"], step["description"], position, state, step["weight"], assignee,
                step["start_date"] if keep_dates else None, step["due_date"] if keep_dates else None, step["notes"],
                step["stage_key"], stamp, stamp,
            ),
        )


def _copy_title(title: str) -> str:
    text = t("tasks.copy_title", title=title)
    return text if len(text) <= TITLE_MAX else text[:TITLE_MAX]


@guard
def duplicate_task(
    session: WorkspaceSession,
    task_id: int,
    *,
    title: str | None = None,
    with_steps: bool = True,
    project_id: int | None | object = KEEP,
    keep_dates: bool = False,
) -> int:
    """Copy a task (see the module docstring for what is and is not copied). The copy goes to the same project
    unless *project_id* is given (``None``: projectless). Returns the new id."""
    session.require_writable()
    conn = session.conn
    source = require_row(conn, "task", task_id, "task_id")
    target = source["project_id"] if project_id is KEEP else project_id
    if target is not None:
        require_live(conn, "project", target, "project_id")
    clean_title = line(title, field_name="title", required=True, max_len=TITLE_MAX) if title is not None else None
    with tx(conn):
        new_id = clone_task(
            session, source, project_id=target, title=clean_title, with_steps=with_steps, keep_dates=keep_dates
        )
        work_progress.refresh_task(session, new_id, history=False)
        work_progress.refresh_project_chain(session, target, note="task_added")
    return new_id


@guard
def transfer_tasks(session: WorkspaceSession, task_ids: Sequence[int], project_id: int | None) -> int:
    """Move tasks to a project (``None``: out of every project), all or nothing. Returns how many really moved
    (tasks already there are left alone). Archived tasks and an archived target are refused. The progress caches of
    every project the tasks leave and of the target (and their ancestors) are recomputed in the same transaction."""
    session.require_writable()
    conn = session.conn
    ids = id_list(task_ids, "task_ids")
    target = None if project_id is None else ident(project_id, "project_id")
    rows = [require_row(conn, "task", task_id, "task_id") for task_id in ids]
    for row in rows:
        if row["archived_at"] is not None:
            raise ValidationError("item_archived", entity="task", id=row["id"])
    target_row = None if target is None else require_live(conn, "project", target, "project_id")
    moving = [row for row in rows if row["project_id"] != target]
    if not moving:
        return 0
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM project")}
    with tx(conn):
        for row in moving:
            update_columns(session, "task", row["id"], {"project_id": target})
            record(
                session, "task", row["id"], "task_transferred",
                {
                    "project_id": (row["project_id"], target),
                    "project": (names.get(row["project_id"]), None if target_row is None else target_row["name"]),
                    "title": (row["title"], row["title"]),
                },
            )
        work_progress.refresh_tasks(
            session, [r["id"] for r in moving], note="transfer", extra_projects=[r["project_id"] for r in moving]
        )
    return len(moving)


# ================================================================================================== bulk edit


BULK_KEYS: Final = frozenset(
    {
        "state", "priority_id", "category_id", "subject_id", "status_label_id", "work_type_id", "project_id",
        "owner_person_id", "current_due", "shift_due_days", "add_tag_ids", "remove_tag_ids",
    }
)  # fmt: skip
_ROW_SPECIFIC: Final = frozenset({"entity_not_found", "item_archived", "no_due_date"})


@dataclass(frozen=True)
class BulkRow:
    """What a bulk edit would do to one task. ``status``: ``change`` | ``unchanged`` | ``skip`` (``skip_code`` is the
    refusal's error code, e.g. ``item_archived``; ``skip_error`` its exception for a Hebrew message)."""

    task_id: int
    title: str | None
    status: str
    skip_code: str | None = None
    old: dict[str, object] = field(default_factory=dict)
    new: dict[str, object] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    skip_error: ValidationError | None = None


@dataclass(frozen=True)
class BulkResult:
    """Outcome of ``bulk_update_tasks``: tasks changed, found already matching, skipped; the shared batch id."""

    changed: int
    unchanged: int
    skipped: int
    batch_uid: str | None


def _bulk_row_changes(conn: sqlite3.Connection, row: sqlite3.Row, changes: Mapping[str, object]) -> dict[str, object]:
    """The per-task ``update_task`` changes a bulk request means for *row* (due shifting and tag add/remove resolved)."""
    out: dict[str, object] = {}
    for key, value in changes.items():
        if key == "owner_person_id":
            out["owner_person_id"] = value
        elif key == "shift_due_days":
            current = row["current_due"]
            if current is None:
                raise ValidationError("no_due_date")
            try:
                out["current_due"] = (date.fromisoformat(current) + timedelta(days=int(value))).isoformat()  # type: ignore[call-overload]
            except OverflowError as exc:
                raise ValidationError("bad_date", field="current_due") from exc
        elif key in ("add_tag_ids", "remove_tag_ids"):
            continue
        else:
            out[key] = value
    if "add_tag_ids" in changes or "remove_tag_ids" in changes:
        current_tags = [r["tag_id"] for r in conn.execute("SELECT tag_id FROM task_tag WHERE task_id = ? ORDER BY tag_id", (row["id"],))]
        remove = set(id_list(changes.get("remove_tag_ids"), "remove_tag_ids"))
        add = id_list(changes.get("add_tag_ids"), "add_tag_ids")
        out["tag_ids"] = [g for g in current_tags if g not in remove] + [g for g in add if g not in current_tags and g not in remove]
    return out


def _check_bulk_changes(changes: Mapping[str, object]) -> None:
    check_unknown(changes, BULK_KEYS, what="bulk edit")
    if not changes:
        raise ValidationError("invalid_value", field="changes")
    if "shift_due_days" in changes:
        days = changes["shift_due_days"]
        if "current_due" in changes or not _is_int(days) or days == 0 or abs(days) > MAX_SHIFT_DAYS:  # type: ignore[arg-type]
            raise ValidationError("invalid_value", field="shift_due_days")


def _plan_bulk(
    conn: sqlite3.Connection, task_ids: Sequence[int], changes: Mapping[str, object], stamp: str, today: str
) -> list[tuple[int, _Plan | None, BulkRow]]:
    plans: list[tuple[int, _Plan | None, BulkRow]] = []
    for task_id in dict.fromkeys(task_ids):
        row = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone() if _can_exist(task_id) else None
        if row is None:
            error = ValidationError("entity_not_found", entity="task", id=task_id)
            plans.append((task_id, None, BulkRow(task_id, None, "skip", error.code, skip_error=error)))
            continue
        try:
            plan = _plan_task(conn, row, _bulk_row_changes(conn, row, changes), stamp=stamp, today=today)
        except ValidationError as error:
            plans.append((task_id, None, BulkRow(task_id, row["title"], "skip", error.code, skip_error=error)))
            continue
        old = {k: row[k] for k in plan.values if k in row.keys() and not k.endswith("_norm")}  # noqa: SIM118
        new = {k: v for k, v in plan.values.items() if not k.endswith("_norm")}
        if plan.owner is not KEEP:
            new["owner_person_id"] = plan.owner
        if plan.tags is not None:
            new["tag_ids"] = plan.tags
        status = "unchanged" if plan.is_empty else "change"
        plans.append((task_id, plan, BulkRow(task_id, row["title"], status, None, old, new, plan.warnings)))
    return plans


def _can_exist(value: object) -> bool:
    return _is_int(value) and -(2**63) <= value <= 2**63 - 1  # type: ignore[operator]


def preview_bulk_update(
    conn: sqlite3.Connection, task_ids: Sequence[int], changes: Mapping[str, object], *, today: str | date | None = None
) -> list[BulkRow]:
    """Per task: what ``bulk_update_tasks`` would change (old/new values), what is already the case, and which tasks it
    would refuse with which code. Read only.

    *changes* uses ``BULK_KEYS``: ``state``, ``priority_id``, ``category_id``, ``subject_id``, ``status_label_id``,
    ``work_type_id``, ``project_id``, ``owner_person_id``, ``current_due`` (a date sets it, ``None`` clears it),
    ``shift_due_days`` (a non-zero whole number of days; a task without a due date is skipped with ``no_due_date``),
    ``add_tag_ids`` and ``remove_tag_ids``.
    """
    _check_bulk_changes(changes)
    ids = id_list(task_ids, "task_ids")
    return [row for _, _, row in _plan_bulk(conn, ids, changes, store.now(), as_today(today))]


@guard
def bulk_update_tasks(
    session: WorkspaceSession,
    task_ids: Sequence[int],
    changes: Mapping[str, object],
    *,
    reason: str | None = None,
    skip_blocked: bool = False,
    today: str | date | None = None,
) -> BulkResult:
    """Apply a bulk edit atomically (see ``preview_bulk_update`` for *changes*).

    All or nothing: when any selected task cannot be updated the whole batch is refused - with that task's own error
    when every refusal has the same task-independent cause (an archived category...), otherwise with
    ``bulk_blocked``. ``skip_blocked=True`` applies the edit to the tasks that can take it and reports the rest as
    skipped. Each changed task gets its own audit rows, all sharing one ``batch_uid``; due-date changes append
    ``deadline_history`` rows with *reason*; progress caches of every affected project are refreshed once.
    """
    session.require_writable()
    conn = session.conn
    _check_bulk_changes(changes)
    clean = clean_reason(reason)
    ids = id_list(task_ids, "task_ids")
    stamp = store.now()
    with tx(conn):
        plans = _plan_bulk(conn, ids, changes, stamp, as_today(today))
        skipped = [row for _, _, row in plans if row.status == "skip"]
        if skipped and not skip_blocked:
            codes = {row.skip_code for row in skipped}
            if len(codes) == 1 and not (codes & _ROW_SPECIFIC) and skipped[0].skip_error is not None:
                raise skipped[0].skip_error
            raise ValidationError("bulk_blocked", count=len(skipped), first_code=skipped[0].skip_code)
        batch = new_uid()
        pending: list[tuple[int, int | None]] = []
        changed = 0
        for _, plan, row in plans:
            if plan is not None and row.status == "change":
                _apply(session, plan, reason=clean, batch_uid=batch, pending=pending)
                changed += 1
        if pending:
            work_progress.refresh_tasks(
                session, [task_id for task_id, _ in pending], note="bulk",
                extra_projects=[left for _, left in pending],
            )
    unchanged = sum(1 for _, _, row in plans if row.status == "unchanged")
    return BulkResult(changed, unchanged, len(skipped), batch if changed else None)


# ================================================================================================== people, tags, comments


def set_owner(session: WorkspaceSession, task_id: int, person_id: int | None, *, reason: str | None = None) -> bool:
    """Make a person the single owner (an atomic swap) or clear the owner with ``None``. The person must be active."""
    return common.set_single(session, "task", task_id, person_id, reason=reason)


def add_member(session: WorkspaceSession, task_id: int, person_id: int, role: str, *, reason: str | None = None) -> bool:
    """Add a person in a role of ``constants.TASK_ROLES`` (``owner`` is the single-owner swap). Idempotent."""
    return common.add_member(session, "task", task_id, person_id, role, reason=reason)


def remove_member(session: WorkspaceSession, task_id: int, person_id: int, role: str, *, reason: str | None = None) -> bool:
    """Remove a person from a role. ``False`` when they did not hold it."""
    return common.remove_member(session, "task", task_id, person_id, role, reason=reason)


def list_members(conn: sqlite3.Connection, task_id: int):
    """The people on a task: owner first, then collaborators, reviewers, observers (by name)."""
    return common.list_members(conn, "task", task_id)


def set_tags(session: WorkspaceSession, task_id: int, tag_ids: Sequence[int], *, reason: str | None = None) -> bool:
    """Replace the task's tags (only NEW tags must be active)."""
    return common.set_tags(session, "task", task_id, tag_ids, reason=reason)


def add_tag(session: WorkspaceSession, task_id: int, tag_id: int) -> bool:
    return common.add_tag(session, "task", task_id, tag_id)


def remove_tag(session: WorkspaceSession, task_id: int, tag_id: int) -> bool:
    return common.remove_tag(session, "task", task_id, tag_id)


def get_tags(conn: sqlite3.Connection, task_id: int) -> list[sqlite3.Row]:
    return common.get_tags(conn, "task", task_id)


def add_comment(session: WorkspaceSession, task_id: int, body: str) -> int:
    """Add a comment (the author is the session's actor label); returns its id."""
    return common.add_comment(session, "task", task_id, body)


def list_comments(conn: sqlite3.Connection, task_id: int, *, newest_first: bool = False):
    return common.list_comments(conn, "task", task_id, newest_first=newest_first)


def edit_comment(session: WorkspaceSession, comment_id: int, body: str) -> bool:
    return common.edit_comment(session, comment_id, body)


def delete_comment(session: WorkspaceSession, comment_id: int) -> None:
    """Delete a comment (free text; the audit row records only that it happened)."""
    common.delete_comment(session, comment_id)


# ================================================================================================== dependencies


@dataclass(frozen=True)
class DependencyRow:
    predecessor_id: int
    successor_id: int
    predecessor_title: str
    successor_title: str
    kind: str  # FS | SS | FF | SF
    lag_days: int


def _check_dependency_values(kind: object, lag_days: object) -> tuple[str, int]:
    if not isinstance(kind, str) or kind not in DEP_KINDS:
        raise ValidationError("invalid_value", field="kind")
    if not _is_int(lag_days) or abs(lag_days) > MAX_LAG_DAYS:  # type: ignore[arg-type]
        raise ValidationError("invalid_value", field="lag_days")
    return kind, int(lag_days)  # type: ignore[call-overload]


def _reaches(conn: sqlite3.Connection, start: int, goal: int) -> bool:
    """True when *goal* can be reached from *start* by following successor links."""
    return (
        conn.execute(
            "WITH RECURSIVE reach(id) AS (SELECT ? UNION SELECT d.successor_id FROM task_dependency d"
            " JOIN reach r ON d.predecessor_id = r.id) SELECT 1 FROM reach WHERE id = ?",
            (start, goal),
        ).fetchone()
        is not None
    )


@guard
def add_dependency(
    session: WorkspaceSession, predecessor_id: int, successor_id: int, kind: str = "FS", lag_days: int = 0
) -> None:
    """Make *successor* depend on *predecessor* (``kind`` FS/SS/FF/SF, ``lag_days`` +-3650). A scheduling dependency
    graph must stay acyclic: a task depending on itself is ``self_dependency``, a loop is ``cycle``, a repeated pair
    ``duplicate_dependency``; archived tasks take no new dependencies. Scheduling itself is a later phase."""
    session.require_writable()
    conn = session.conn
    pred, succ = ident(predecessor_id, "predecessor_id"), ident(successor_id, "successor_id")
    clean_kind, lag = _check_dependency_values(kind, lag_days)
    if pred == succ:
        raise ValidationError("self_dependency")
    first = require_live(conn, "task", pred, "predecessor_id")
    second = require_live(conn, "task", succ, "successor_id")
    if conn.execute(
        "SELECT 1 FROM task_dependency WHERE predecessor_id = ? AND successor_id = ?", (pred, succ)
    ).fetchone():
        raise ValidationError("duplicate_dependency")
    if _reaches(conn, succ, pred):
        raise ValidationError("cycle", entity="task_dependency")
    with tx(conn):
        conn.execute(
            "INSERT INTO task_dependency (predecessor_id, successor_id, kind, lag_days) VALUES (?, ?, ?, ?)",
            (pred, succ, clean_kind, lag),
        )
        record(session, "task", succ, "task_dependency_added",
               {"predecessor": (None, first["title"]), "kind": (None, clean_kind), "lag_days": (None, lag)})
        record(session, "task", pred, "task_dependency_added",
               {"successor": (None, second["title"]), "kind": (None, clean_kind), "lag_days": (None, lag)})


@guard
def update_dependency(
    session: WorkspaceSession, predecessor_id: int, successor_id: int, kind: str, lag_days: int = 0
) -> bool:
    """Change the kind / lag of an existing dependency (the pair itself is immutable: remove and add instead).
    ``False`` when nothing changed."""
    session.require_writable()
    conn = session.conn
    pred, succ = ident(predecessor_id, "predecessor_id"), ident(successor_id, "successor_id")
    clean_kind, lag = _check_dependency_values(kind, lag_days)
    row = conn.execute(
        "SELECT * FROM task_dependency WHERE predecessor_id = ? AND successor_id = ?", (pred, succ)
    ).fetchone()
    if row is None:
        raise ValidationError("entity_not_found", entity="task_dependency", id=pred)
    if row["kind"] == clean_kind and row["lag_days"] == lag:
        return False
    with tx(conn):
        conn.execute(
            "UPDATE task_dependency SET kind = ?, lag_days = ? WHERE predecessor_id = ? AND successor_id = ?",
            (clean_kind, lag, pred, succ),
        )
        changes = {"kind": (row["kind"], clean_kind), "lag_days": (row["lag_days"], lag)}
        titles = {r["id"]: r["title"] for r in conn.execute("SELECT id, title FROM task WHERE id IN (?, ?)", (pred, succ))}
        record(session, "task", succ, "task_dependency_updated", {**changes, "predecessor": (titles[pred], titles[pred])})
        record(session, "task", pred, "task_dependency_updated", {**changes, "successor": (titles[succ], titles[succ])})
    return True


@guard
def remove_dependency(session: WorkspaceSession, predecessor_id: int, successor_id: int) -> bool:
    """Remove a dependency. ``False`` when there was none."""
    session.require_writable()
    conn = session.conn
    pred, succ = ident(predecessor_id, "predecessor_id"), ident(successor_id, "successor_id")
    row = conn.execute(
        "SELECT d.*, p.title AS pred_title, s.title AS succ_title FROM task_dependency d"
        " JOIN task p ON p.id = d.predecessor_id JOIN task s ON s.id = d.successor_id"
        " WHERE d.predecessor_id = ? AND d.successor_id = ?",
        (pred, succ),
    ).fetchone()
    if row is None:
        return False
    with tx(conn):
        conn.execute("DELETE FROM task_dependency WHERE predecessor_id = ? AND successor_id = ?", (pred, succ))
        record(session, "task", succ, "task_dependency_removed", {"predecessor": (row["pred_title"], None)})
        record(session, "task", pred, "task_dependency_removed", {"successor": (row["succ_title"], None)})
    return True


def list_dependencies(conn: sqlite3.Connection, task_id: int, direction: str = "both") -> list[DependencyRow]:
    """Dependencies of a task: ``"in"`` (what it waits for), ``"out"`` (what waits for it) or ``"both"``, by the
    other task's title. Works on read-only sessions."""
    if direction not in ("in", "out", "both"):
        raise ValidationError("invalid_value", field="direction")
    require_row(conn, "task", task_id, "task_id")
    clauses = {"in": "d.successor_id = ?", "out": "d.predecessor_id = ?"}
    where = "(d.successor_id = ? OR d.predecessor_id = ?)" if direction == "both" else clauses[direction]
    params = (task_id, task_id) if direction == "both" else (task_id,)
    rows = conn.execute(
        "SELECT d.predecessor_id, d.successor_id, d.kind, d.lag_days, p.title AS pred_title, s.title AS succ_title"  # noqa: S608
        " FROM task_dependency d JOIN task p ON p.id = d.predecessor_id JOIN task s ON s.id = d.successor_id WHERE "
        + where + " ORDER BY d.predecessor_id, d.successor_id",
        params,
    ).fetchall()
    return [
        DependencyRow(r["predecessor_id"], r["successor_id"], r["pred_title"], r["succ_title"], r["kind"], r["lag_days"])
        for r in rows
    ]


# ================================================================================================== reads


IdFilter = int | Sequence[int] | None


@dataclass(frozen=True)
class TaskQuery:
    """Filters of ``list_tasks`` / ``count_tasks``: AND across fields, OR within a multi-valued one (spec section 12).

    * ``project_id`` (+ ``include_descendants``, default True: the project and everything below it) or ``no_project``
      (projectless tasks only);
    * ``states`` (execution states), ``owner_person_id``, ``collaborator_person_id``;
    * ``text``: every word must occur in the title, summary, description or notes (niqqud, final letters, case and
      bidi marks ignored);
    * ``work_type_id``, ``category_id``, ``priority_id``, ``status_label_id``, ``tag_id`` (any of) and ``subject_id``
      (the subject or any sub-subject below it); each takes one id or several;
    * ``due_from`` / ``due_to``: the CURRENT due date, inclusive; ``only_overdue``: live work (not archived, not
      completed or cancelled) whose current due date is before ``today``;
    * ``include_archived`` (default False) or ``only_archived``;
    * ``order_by`` (``id`` ``title`` ``due`` ``created`` ``updated`` ``priority`` ``state`` ``progress`` ``project``
      ``status``), ``descending`` (undated / unranked rows stay last), ``limit`` / ``offset``; ties break by id.
    """

    project_id: int | None = None
    include_descendants: bool = True
    no_project: bool = False
    states: tuple[str, ...] = ()
    owner_person_id: IdFilter = None
    collaborator_person_id: IdFilter = None
    text: str | None = None
    include_archived: bool = False
    only_archived: bool = False
    work_type_id: IdFilter = None
    category_id: IdFilter = None
    priority_id: IdFilter = None
    subject_id: IdFilter = None
    status_label_id: IdFilter = None
    tag_id: IdFilter = None
    due_from: str | date | None = None
    due_to: str | date | None = None
    only_overdue: bool = False
    today: str | date | None = None
    order_by: str = "id"
    descending: bool = False
    limit: int | None = None
    offset: int = 0


@dataclass(frozen=True)
class TaskRow:
    """A task as a list/detail shows it: names resolved, the progress cache, steps counted, deadline derived.

    ``deadline`` is the engine's ``DeadlineResult`` for ``today`` (status, remaining days, the independent flags);
    ``issues`` are the progress engine's contradiction/data codes (``progress.issue_message`` words them), computed
    fresh. ``progress_*`` is the stored cache (kept equal to a fresh computation by the services).
    """

    id: int
    uid: str
    title: str
    summary: str | None
    description: str | None
    project_id: int | None
    project_name: str | None
    project_path: tuple[str, ...]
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
    estimated_duration_days: float | None
    estimated_effort_h: float | None
    actual_effort_h: float | None
    progress_mode: str
    manual_percent: float | None
    agg_weight: float | None
    progress_pct: float | None
    progress_num: float | None
    progress_den: float | None
    progress_basis_txt: str | None
    progress_partial: bool
    recurrence: dict[str, object] | None
    external_ref: str | None
    notes: str | None
    owner_person_id: int | None
    owner_name: str | None
    collaborator_names: tuple[str, ...]
    tag_names: tuple[str, ...]
    steps_total: int  # applicable steps (not removed, not "na")
    steps_done: int
    completed_at: str | None
    archived_at: str | None
    created_at: str
    updated_at: str
    deadline: DeadlineResult
    issues: tuple[str, ...]

    @property
    def archived(self) -> bool:
        return self.archived_at is not None


_SELECT = (
    "SELECT t.*, p.name AS project_name, cat.name AS category_name, wt.name AS work_type_name,"
    " sub.name AS subject_name, pri.name AS priority_name, pri.rank AS priority_rank, sl.name AS status_label_name,"
    " ow.person_id AS owner_person_id, op.display_name AS owner_name,"
    " (SELECT COUNT(*) FROM step s WHERE s.task_id = t.id AND s.removed_at IS NULL AND s.state <> 'na') AS steps_total,"
    " (SELECT COUNT(*) FROM step s WHERE s.task_id = t.id AND s.removed_at IS NULL AND s.state = 'done') AS steps_done"
    " FROM task t LEFT JOIN project p ON p.id = t.project_id LEFT JOIN category cat ON cat.id = t.category_id"
    " LEFT JOIN work_type wt ON wt.id = t.work_type_id LEFT JOIN subject sub ON sub.id = t.subject_id"
    " LEFT JOIN priority_level pri ON pri.id = t.priority_id LEFT JOIN status_label sl ON sl.id = t.status_label_id"
    " LEFT JOIN task_member ow ON ow.task_id = t.id AND ow.role = 'owner' LEFT JOIN person op ON op.id = ow.person_id"
)
_STATE_ORDER = "CASE t.state " + " ".join("WHEN '" + s + "' THEN " + str(i) for i, s in enumerate(STATES)) + " END"
# order key -> (expression, nulls_last): rows without a value always come last, whatever the direction
_ORDER: Final = {
    "id": ("t.id", False),
    "title": ("t.title_norm", False),
    "due": ("t.current_due", True),
    "created": ("t.created_at", False),
    "updated": ("t.updated_at", False),
    "priority": ("pri.rank", True),
    "state": (_STATE_ORDER, False),
    "progress": ("t.progress_pct", True),
    "project": ("p.name", True),
    "status": ("sl.name", True),
}


def _ids(value: IdFilter, name: str) -> list[int]:
    if value is None:
        return []
    if isinstance(value, int) and not isinstance(value, bool):
        return [db_ident(value, name)]
    return [db_ident(i, name) for i in id_list(value, name)]


def _where(query: TaskQuery, today: str) -> tuple[str, str, list[object]]:
    """``(WITH prefix, WHERE clause, parameters)`` of a query; identifiers are fixed, every value is a parameter."""
    prefix: list[str] = []
    clauses: list[str] = []
    params: list[object] = []
    ctes: list[tuple[str, list[object]]] = []
    if query.project_id is not None:
        pid = db_ident(query.project_id, "project_id")
        if query.include_descendants:
            ctes.append((
                "psub(id) AS (SELECT id FROM project WHERE id = ? UNION SELECT c.id FROM project c JOIN psub ON c.parent_id = psub.id)",
                [pid],
            ))
            clauses.append("t.project_id IN (SELECT id FROM psub)")
        else:
            clauses.append("t.project_id = ?")
            params.append(pid)
    if query.no_project:
        clauses.append("t.project_id IS NULL")
    if query.states:
        states = [s for s in query.states]
        if any(s not in STATES for s in states):
            raise ValidationError("invalid_state", state=str(states))
        clauses.append("t.state IN (" + ",".join("?" for _ in states) + ")")
        params.extend(states)
    for column, value, name in (
        ("t.work_type_id", query.work_type_id, "work_type_id"),
        ("t.category_id", query.category_id, "category_id"),
        ("t.priority_id", query.priority_id, "priority_id"),
        ("t.status_label_id", query.status_label_id, "status_label_id"),
    ):
        ids = _ids(value, name)
        if ids:
            clauses.append(column + " IN (" + ",".join("?" for _ in ids) + ")")
            params.extend(ids)
    subjects = _ids(query.subject_id, "subject_id")
    if subjects:
        ctes.append((
            "ssub(id) AS (SELECT id FROM subject WHERE id IN (" + ",".join("?" for _ in subjects)
            + ") UNION SELECT c.id FROM subject c JOIN ssub ON c.parent_id = ssub.id)",
            list(subjects),
        ))
        clauses.append("t.subject_id IN (SELECT id FROM ssub)")
    for role, value, name in (
        ("owner", query.owner_person_id, "owner_person_id"),
        ("collaborator", query.collaborator_person_id, "collaborator_person_id"),
    ):
        ids = _ids(value, name)
        if ids:
            clauses.append(
                "EXISTS (SELECT 1 FROM task_member m WHERE m.task_id = t.id AND m.role = ? AND m.person_id IN ("
                + ",".join("?" for _ in ids) + "))"
            )
            params.extend([role, *ids])
    tags = _ids(query.tag_id, "tag_id")
    if tags:
        clauses.append("EXISTS (SELECT 1 FROM task_tag x WHERE x.task_id = t.id AND x.tag_id IN (" + ",".join("?" for _ in tags) + "))")
        params.extend(tags)
    if query.only_archived:
        clauses.append("t.archived_at IS NOT NULL")
    elif not query.include_archived:
        clauses.append("t.archived_at IS NULL")
    due_from = iso_date(query.due_from, field_name="due_from")
    due_to = iso_date(query.due_to, field_name="due_to")
    if due_from:
        clauses.append("t.current_due >= ?")
        params.append(due_from)
    if due_to:
        clauses.append("t.current_due <= ?")
        params.append(due_to)
    if query.only_overdue:
        clauses.append("t.archived_at IS NULL AND t.state NOT IN ('completed', 'cancelled') AND t.current_due < ?")
        params.append(today)
    for word in search_words(query.text):
        key, plain = name_key(word), store.norm(word)
        if not key:
            continue
        pattern, plain_pattern = search_pattern(key), search_pattern(plain)
        clauses.append(
            "(t.title_norm LIKE ? ESCAPE '\\' OR rm_norm(t.summary) LIKE ? ESCAPE '\\'"
            " OR rm_norm(t.description) LIKE ? ESCAPE '\\' OR rm_norm(t.notes) LIKE ? ESCAPE '\\')"
        )
        params.extend([pattern, plain_pattern, plain_pattern, plain_pattern])
    if ctes:
        prefix.append("WITH RECURSIVE " + ", ".join(sql for sql, _ in ctes) + " ")
    # parameters of the CTEs come first in the statement, so they go first in the list
    cte_params = [p for _, ps in ctes for p in ps]
    return "".join(prefix), (" WHERE " + " AND ".join(clauses)) if clauses else "", cte_params + params


def _order_sql(query: TaskQuery) -> str:
    if query.order_by not in _ORDER:
        raise ValidationError("invalid_value", field="order_by")
    expression, nulls_last = _ORDER[query.order_by]
    direction = "DESC" if query.descending else "ASC"
    lead = "(" + expression + " IS NULL), " if nulls_last else ""
    return " ORDER BY " + lead + expression + " " + direction + ", t.id " + direction


def _extras(conn: sqlite3.Connection, ids: Sequence[int]):
    """Collaborator names, tag names and engine inputs of the listed tasks (a few queries for the whole page)."""
    collaborators: dict[int, list[str]] = {}
    tags: dict[int, list[str]] = {}
    for start in range(0, len(ids), 400):
        chunk = list(ids[start : start + 400])
        marks = ",".join("?" for _ in chunk)
        for r in conn.execute(
            "SELECT m.task_id, p.display_name FROM task_member m JOIN person p ON p.id = m.person_id"  # noqa: S608
            " WHERE m.role = 'collaborator' AND m.task_id IN (" + marks + ") ORDER BY p.name_norm, p.id",
            chunk,
        ):
            collaborators.setdefault(r["task_id"], []).append(r["display_name"])
        for r in conn.execute(
            "SELECT x.task_id, g.name FROM task_tag x JOIN tag g ON g.id = x.tag_id"  # noqa: S608
            " WHERE x.task_id IN (" + marks + ") ORDER BY g.name_norm, g.id",
            chunk,
        ):
            tags.setdefault(r["task_id"], []).append(r["name"])
    return collaborators, tags, work_progress.load_task_inputs(conn, list(ids))


def _build_rows(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row], today: str) -> list[TaskRow]:
    if not rows:
        return []
    from researchmanager.core import progress as engine

    paths = project_paths(conn)
    projects = conn.execute("SELECT id, parent_id, work_type_id FROM project").fetchall()
    book = PolicyBook(
        deadlines.list_policies(conn),
        {r["id"]: r["parent_id"] for r in projects},
        {r["id"]: r["work_type_id"] for r in projects},
        {r["id"]: (r["project_id"], r["work_type_id"]) for r in rows},
    )
    collaborators, tags, inputs = _extras(conn, [r["id"] for r in rows])
    out: list[TaskRow] = []
    for r in rows:
        policy = book.resolve(task_id=r["id"]).policy
        out.append(
            TaskRow(
                id=r["id"], uid=r["uid"], title=r["title"], summary=r["summary"], description=r["description"],
                project_id=r["project_id"], project_name=r["project_name"],
                project_path=paths.get(r["project_id"], ()) if r["project_id"] is not None else (),
                category_id=r["category_id"], category_name=r["category_name"], work_type_id=r["work_type_id"],
                work_type_name=r["work_type_name"], subject_id=r["subject_id"], subject_name=r["subject_name"],
                priority_id=r["priority_id"], priority_name=r["priority_name"], priority_rank=r["priority_rank"],
                status_label_id=r["status_label_id"], status_label_name=r["status_label_name"], state=r["state"],
                planned_start=r["planned_start"], baseline_due=r["baseline_due"], current_due=r["current_due"],
                forecast_finish=r["forecast_finish"], actual_finish=r["actual_finish"],
                estimated_duration_days=r["estimated_duration_days"], estimated_effort_h=r["estimated_effort_h"],
                actual_effort_h=r["actual_effort_h"], progress_mode=r["progress_mode"],
                manual_percent=r["manual_percent"], agg_weight=r["agg_weight"], progress_pct=r["progress_pct"],
                progress_num=r["progress_num"], progress_den=r["progress_den"],
                progress_basis_txt=r["progress_basis_txt"], progress_partial=bool(r["progress_partial"]),
                recurrence=_decode_recurrence(r["recurrence_json"]), external_ref=r["external_ref"], notes=r["notes"],
                owner_person_id=r["owner_person_id"], owner_name=r["owner_name"],
                collaborator_names=tuple(collaborators.get(r["id"], ())), tag_names=tuple(tags.get(r["id"], ())),
                steps_total=r["steps_total"], steps_done=r["steps_done"], completed_at=r["completed_at"],
                archived_at=r["archived_at"], created_at=r["created_at"], updated_at=r["updated_at"],
                deadline=deadlines.deadline_status(DeadlineInput.from_row(r), today, policy),
                issues=engine.task_progress(inputs[r["id"]]).issues,
            )
        )
    return out


def list_tasks(conn: sqlite3.Connection, query: TaskQuery | None = None) -> list[TaskRow]:
    """Tasks matching *query* (default: every live task), with names, progress cache and derived deadline status.

    ``query.today`` (default: the local calendar day) is what deadlines are judged against. Ordering is deterministic
    (``query.order_by`` then id). Parameterised SQL; works on read-only sessions."""
    query = query or TaskQuery()
    today = as_today(query.today)
    prefix, where, params = _where(query, today)
    sql = prefix + _SELECT + where + _order_sql(query)
    limit, offset = paging(query.limit, query.offset)
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params = [*params, limit, offset]
    return _build_rows(conn, conn.execute(sql, params).fetchall(), today)


def count_tasks(conn: sqlite3.Connection, query: TaskQuery | None = None) -> int:
    """How many tasks match *query* (ignoring ``limit`` / ``offset``): the total behind a paged list."""
    query = query or TaskQuery()
    prefix, where, params = _where(query, as_today(query.today))
    return int(conn.execute(prefix + "SELECT COUNT(*) FROM task t" + where, params).fetchone()[0])  # noqa: S608


def get_task(conn: sqlite3.Connection, task_id: int, *, today: str | date | None = None) -> TaskRow:
    """One task as a ``TaskRow`` (archived ones too). ``entity_not_found`` for an unknown id."""
    require_row(conn, "task", task_id, "task_id")
    day = as_today(today)
    rows = conn.execute(_SELECT + " WHERE t.id = ?", (task_id,)).fetchall()
    return _build_rows(conn, rows, day)[0]

