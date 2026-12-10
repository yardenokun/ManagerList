"""Shared building blocks of the work services (``tasks``, ``steps``, ``projects``, ``work_progress``, ``history``).

Qt-free and without any policy of its own: validation of the values a form can send, the audited write helpers,
the date/deadline rules both tasks and projects follow, and the generic membership / tag / comment operations (a
task and a project have the same shape there, only the table names differ).

Conventions worth knowing (each has a test in ``tests/test_tasks.py`` / ``tests/test_projects.py``)

* **Text is stored clean**: invisible format characters (bidi marks, isolates, zero-width characters) are removed,
  whitespace runs of one-line text are collapsed, control characters and lone surrogates are refused
  (``invalid_value``), over-long text is ``too_long`` and an empty required text is ``required``.
* **Numbers** are finite and below the database bound of 1e15; booleans are never numbers.
* **Dates** are strict ISO ``YYYY-MM-DD`` (``store.check_date``); a ``date`` object is accepted, a ``datetime`` is not.
* **State rules** (``plan_state``): completing sets ``completed_at`` (UTC moment) and, when empty, ``actual_finish``
  to the local day of that moment, recorded in ``deadline_history`` with the reserved reason ``AUTO_FINISH_REASON``.
  Leaving ``completed`` clears ``completed_at``; it clears ``actual_finish`` only when the LAST recorded value of it
  is that automatic one and still stands (a date the user typed, or corrected afterwards, is never touched).
  Every other state is free: cancelled/on hold/blocked/waiting set and clear nothing.
* **Status labels follow states**: a label maps to a stable state. Choosing a label sets that state; choosing a state
  switches the label to the default label of the new state when the current one maps elsewhere.
* **Deadline baseline**: the first time a current due date is given and no baseline exists, the baseline is set to
  the same date (the "original deadline"); later changes of the current date leave the baseline alone, which is
  what makes the deadline engine's ``delayed`` / ``schedule_changed`` flags work.
* **Date consistency is a warning, never a refusal** (``date_warnings``): a due/forecast/actual date before the
  planned start, an actual finish in the future. The user may know better; the UI shows the messages.
* ``guard`` turns the integrity errors that can be predicted (cycles, duplicate names, history) into the shared
  Hebrew-mapped codes after the transaction has rolled back.
"""

# ruff: noqa: S608  (SQL text is built from fixed identifiers and "?" lists only; every value is a parameter)
from __future__ import annotations

import functools
import json
import math
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final

from researchmanager.core import store
from researchmanager.core.audit import audit, new_uid
from researchmanager.core.classification import (
    check_assignment,
    clean_line,
    illegal_character,
    name_key,
    strip_invisible,
)
from researchmanager.core.constants import DATE_FIELDS, STATES
from researchmanager.core.deadlines import local_day_of
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

TITLE_MAX: Final = 300
NAME_MAX: Final = 200
SHORT_MAX: Final = 1000  # summaries
LONG_MAX: Final = 50_000  # descriptions, notes, objectives
REFERENCE_MAX: Final = 200
REASON_MAX: Final = 1000
COMMENT_MAX: Final = 20_000
NUMBER_LIMIT: Final = 1e15  # the database bound of every quantity the progress engine adds up
DB_INT_MIN: Final = -(2**63)
DB_INT_MAX: Final = 2**63 - 1

AUTO_FINISH_REASON: Final = "rm:auto_finish"  # reserved: written by the state rules, never accepted from callers
AUTO_REOPEN_REASON: Final = "rm:auto_finish_cleared"
RESERVED_REASON_PREFIX: Final = "rm:"

# Classification columns of a task / project and the table each one points to.
REF_TABLES: Final = {
    "category_id": "category",
    "subject_id": "subject",
    "priority_id": "priority_level",
    "status_label_id": "status_label",
    "work_type_id": "work_type",
}

# Audit operations that are part of CREATING an item (or free text that goes away with it): they never make an
# item "have history" for the delete rules (``has_history``).
CREATION_OPERATIONS: Final = frozenset(
    {
        "task_created",
        "task_duplicated",
        "project_created",
        "project_duplicated",
        "field_values_set",
        "comment_added",
        "comment_edited",
        "comment_deleted",
    }
)


class _Keep:
    """Sentinel: "leave this as it is" (``None`` means "clear" where clearing makes sense)."""

    _instance: _Keep | None = None

    def __new__(cls) -> _Keep:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "KEEP"

    def __bool__(self) -> bool:
        return False


KEEP: Final = _Keep()


@dataclass(frozen=True)
class UpdateResult:
    """What an update did: ``changed`` maps column -> (old, new) for what really changed (empty = nothing to do);
    ``warnings`` are date-consistency codes (``warning_messages`` gives the Hebrew text)."""

    changed: dict[str, tuple[object, object]] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    @property
    def did_change(self) -> bool:
        return bool(self.changed)


# ------------------------------------------------------------------------------------------------ error mapping


def integrity_error(exc: sqlite3.IntegrityError) -> ValidationError:
    """Map the integrity failures a caller can cause to the shared codes (after the rollback)."""
    text = str(exc)
    if "project_cycle" in text or "dependency_cycle" in text:
        return ValidationError("cycle", detail=text)
    if "has_history" in text:
        return ValidationError("has_history", detail=text)
    if "UNIQUE constraint failed" in text and "project" in text and "name_norm" in text:
        return ValidationError("duplicate_name", entity="project", detail=text)
    if "FOREIGN KEY" in text:
        return ValidationError("in_use", detail=text)
    return ValidationError("invalid_value", detail=text)


def guard[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """Translate a predictable database refusal into a ``ValidationError``.

    ``OverflowError`` / ``UnicodeEncodeError`` are the driver refusing a value it cannot store (an integer beyond
    64 bits, a lone surrogate); the validators catch those first, this is the last line of defence.
    """

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return func(*args, **kwargs)
        except sqlite3.IntegrityError as exc:
            raise integrity_error(exc) from exc
        except (OverflowError, UnicodeEncodeError) as exc:
            raise ValidationError("invalid_value", detail=f"{type(exc).__name__}: {exc}") from exc

    return wrapper


# ------------------------------------------------------------------------------------------------ validators


def ident(value: object, field_name: str) -> int:
    """An id: a real ``int`` (not a bool, not a string). Anything else is ``invalid_value``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError("invalid_value", field=field_name)
    return value


def optional_ident(value: object, field_name: str) -> int | None:
    return None if value is None else ident(value, field_name)


def db_ident(value: object, field_name: str) -> int:
    """An id used as a QUERY value: a real ``int`` that SQLite can bind (one beyond 64 bits is ``invalid_value``)."""
    number = ident(value, field_name)
    if not DB_INT_MIN <= number <= DB_INT_MAX:
        raise ValidationError("invalid_value", field=field_name)
    return number


def paging(limit: object, offset: object) -> tuple[int | None, int]:
    """Validated ``(limit, offset)`` of a list query: whole numbers in ``0..2**63-1``; an offset needs a limit."""
    for value in (limit, offset):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= DB_INT_MAX):
            raise ValidationError("invalid_value", field="limit" if value is limit else "offset")
    if limit is None and offset:
        raise ValidationError("invalid_value", field="offset")
    return limit, int(offset or 0)  # type: ignore[call-overload]


def require_row(conn: sqlite3.Connection, table: str, row_id: object, field_name: str = "id") -> sqlite3.Row:
    """The row, or ``entity_not_found`` (also for an id no row can have: beyond SQLite's 64-bit range)."""
    number = ident(row_id, field_name)
    if not DB_INT_MIN <= number <= DB_INT_MAX:
        raise ValidationError("entity_not_found", entity=table, id=field_name)
    return store.require(conn, table, number)


def require_live(conn: sqlite3.Connection, table: str, row_id: object, field_name: str = "id") -> sqlite3.Row:
    """The row of a NEW reference: ``entity_not_found`` or ``archived_ref`` (archived items take no new links)."""
    row = require_row(conn, table, row_id, field_name)
    if row["archived_at"] is not None:
        raise ValidationError("archived_ref", entity=table, id=row["id"])
    return row


def id_list(value: object, field_name: str) -> list[int]:
    """A list of distinct ids in the order given (a string, a mapping or a non-iterable is ``invalid_value``)."""
    if value is None:
        return []
    if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, Iterable):
        raise ValidationError("invalid_value", field=field_name)
    out: list[int] = []
    for item in value:
        number = ident(item, field_name)
        if number not in out:
            out.append(number)
    return out


def multiline(value: object, *, field_name: str, required: bool = False, max_len: int = LONG_MAX) -> str | None:
    """Free text: invisible characters removed, line breaks normalised, trimmed; empty -> ``None``."""
    if value is not None and not isinstance(value, str):
        raise ValidationError("invalid_value", field=field_name)
    clean = strip_invisible(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if illegal_character(clean, multiline=True):
        raise ValidationError("invalid_value", field=field_name)
    if not name_key(clean):
        if required:
            raise ValidationError("required", field=field_name)
        return None
    if len(clean) > max_len:
        raise ValidationError("too_long", field=field_name, limit=max_len)
    return clean


def line(value: object, *, field_name: str, required: bool = False, max_len: int = REFERENCE_MAX) -> str | None:
    """One line of text (see ``classification.clean_line``)."""
    return clean_line(value, field=field_name, required=required, max_len=max_len)


def number(value: object, *, field_name: str, positive: bool = False) -> float | None:
    """A finite quantity in ``[0, 1e15)`` (``(0, 1e15)`` when *positive*); ``None`` stays ``None``."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValidationError("invalid_value", field=field_name)
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValidationError("invalid_value", field=field_name) from exc
    if not math.isfinite(result) or result >= NUMBER_LIMIT or result < 0 or (positive and result <= 0):
        raise ValidationError("invalid_value", field=field_name)
    return result + 0.0  # -0.0 -> 0.0


def percent(value: object, *, field_name: str) -> float | None:
    """A percentage in ``[0, 100]``."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValidationError("invalid_value", field=field_name)
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValidationError("invalid_value", field=field_name) from exc
    if not math.isfinite(result) or not 0.0 <= result <= 100.0:
        raise ValidationError("invalid_value", field=field_name)
    return result + 0.0


def iso_date(value: object, *, field_name: str) -> str | None:
    """Strict ISO date text, a ``date`` object, or ``None`` / ``""`` for "no date"."""
    if isinstance(value, date) and not hasattr(value, "hour"):
        return value.isoformat()
    if value is not None and not isinstance(value, str):
        raise ValidationError("bad_date", field=field_name)
    return store.check_date(value, field=field_name)


def clean_reason(reason: object) -> str | None:
    """The reason of a change: one line of up to ``REASON_MAX`` characters; the reserved prefix is refused."""
    text = multiline(reason, field_name="reason", max_len=REASON_MAX)
    if text is not None and text.startswith(RESERVED_REASON_PREFIX):
        raise ValidationError("invalid_value", field="reason")
    return text


def check_unknown(changes: Mapping[str, object], allowed: Iterable[str], *, what: str) -> None:
    """A key outside the whitelist is a caller bug (``ValueError``), never silently ignored."""
    if not isinstance(changes, Mapping):
        raise TypeError("changes must be a mapping")
    unknown = sorted(set(changes) - set(allowed))
    if unknown:
        raise ValueError(f"not editable on a {what}: {unknown}")


def check_refs(conn: sqlite3.Connection, values: Mapping[str, object], current: Mapping[str, object] | None) -> None:
    """Classification references of *values*: existing, and live unless the record already carries them."""
    for column, table in REF_TABLES.items():
        if column in values:
            new_id = optional_ident(values[column], column)
            old = None if current is None else current[column]
            check_assignment(conn, table, new_id, old)


def check_work_type_applies(conn: sqlite3.Connection, work_type_id: int | None, applies_column: str, entity: str) -> None:
    """A NEW work type must apply to the entity (``applies_task`` / ``applies_project`` / ``applies_subproject``)."""
    if work_type_id is None:
        return
    row = require_row(conn, "work_type", work_type_id, "work_type_id")
    if not row[applies_column]:
        raise ValidationError("type_not_applicable", entity=entity)


# ------------------------------------------------------------------------------------------------ audited writes


def actor_label(session: WorkspaceSession) -> str:
    """The actor of a history row (the column refuses a blank one)."""
    return (session.actor or "").strip() or t("work.actor_unknown")


def record(
    session: WorkspaceSession,
    kind: str,
    entity_id: int | None,
    operation: str,
    changes: dict[str, tuple[object, object]] | None = None,
    reason: str | None = None,
    batch_uid: str | None = None,
) -> None:
    """One audit row (like ``session.record`` but with a batch id so a bulk edit can be grouped)."""
    session.require_writable()
    audit(
        session.conn,
        actor=session.actor,
        entity_kind=kind,
        entity_id=entity_id,
        operation=operation,
        changes=changes or None,
        reason=reason,
        batch_uid=batch_uid,
    )


def insert_row(
    session: WorkspaceSession,
    table: str,
    values: Mapping[str, object],
    *,
    kind: str,
    operation: str,
    extra: Mapping[str, tuple[object, object]] | None = None,
    reason: str | None = None,
    batch_uid: str | None = None,
) -> int:
    """Insert one row and its audit row (the audit row also carries ``extra``: members, tags... of the creation)."""
    session.require_writable()
    conn = session.conn
    data = dict(values)
    columns = store.columns(conn, table)
    stamp = store.now()
    if "uid" in columns:
        data.setdefault("uid", new_uid())
    if "created_at" in columns:
        data.setdefault("created_at", stamp)
    if "updated_at" in columns:
        data.setdefault("updated_at", stamp)
    unknown = set(data) - columns
    if unknown:
        raise ValueError(f"unknown column(s) for {table}: {sorted(unknown)}")
    names = list(data)
    sql = "INSERT INTO " + table + " (" + ", ".join(names) + ") VALUES (" + ", ".join("?" for _ in names) + ")"
    with tx(conn):
        row_id = int(conn.execute(sql, [data[n] for n in names]).lastrowid or 0)
        shown: dict[str, tuple[object, object]] = {
            k: (None, v) for k, v in values.items() if v is not None and not k.endswith("_norm")
        }
        shown.update(extra or {})
        record(session, kind, row_id, operation, shown or None, reason, batch_uid)
    return row_id


def update_columns(
    session: WorkspaceSession, table: str, row_id: int, new_values: Mapping[str, object], *, touch: bool = True
) -> None:
    """``UPDATE`` the given columns of one row (no audit; the caller records what it did)."""
    if not new_values:
        return
    conn = session.conn
    data = dict(new_values)
    if touch and "updated_at" in store.columns(conn, table) and "updated_at" not in data:
        data["updated_at"] = store.now()
    names = list(data)
    sql = "UPDATE " + table + " SET " + ", ".join(n + " = ?" for n in names) + " WHERE id = ?"
    conn.execute(sql, [*(data[n] for n in names), row_id])


def diff_of(old: Mapping[str, object] | sqlite3.Row, values: Mapping[str, object]) -> dict[str, tuple[object, object]]:
    """``{column: (old, new)}`` for the columns of *values* that differ from *old*."""
    return {k: (old[k], v) for k, v in values.items() if old[k] != v}


def shown_changes(diff: Mapping[str, tuple[object, object]]) -> dict[str, tuple[object, object]]:
    """The audit view of a diff: no derived ``*_norm`` columns and no bookkeeping timestamp."""
    return {k: v for k, v in diff.items() if not k.endswith("_norm") and k != "updated_at"}


# ------------------------------------------------------------------------------------------------ dates and states


def date_warnings(values: Mapping[str, object], *, today: str | date | None = None) -> tuple[str, ...]:
    """Consistency warnings (codes ``work.warning.<code>``) of a record's dates; they never refuse a save.

    ``due_before_start`` (current due), ``baseline_before_start``, ``forecast_before_start``,
    ``actual_before_start`` when that date lies before ``planned_start``; ``actual_in_future`` when the actual
    finish is after *today* (only checked when *today* is given). *values* is a row or a mapping of ISO dates.
    """
    start = values.get("planned_start") if isinstance(values, Mapping) else values["planned_start"]
    found: list[str] = []
    if start:
        for column, code in (
            ("baseline_due", "baseline_before_start"),
            ("current_due", "due_before_start"),
            ("forecast_finish", "forecast_before_start"),
            ("actual_finish", "actual_before_start"),
        ):
            value = values.get(column) if isinstance(values, Mapping) else values[column]
            if value and value < start:
                found.append(code)
    actual = values.get("actual_finish") if isinstance(values, Mapping) else values["actual_finish"]
    if today is not None and actual:
        limit = today.isoformat() if isinstance(today, date) else str(today)
        if actual > limit:
            found.append("actual_in_future")
    return tuple(found)


def warning_messages(codes: Iterable[str]) -> list[str]:
    """Hebrew texts of warning codes."""
    return [t(f"work.warning.{code}") for code in codes]


def local_today() -> date:
    """The user's calendar day (the only place the services read the clock; callers may inject ``today``)."""
    return date.today()


def as_today(today: str | date | None) -> str:
    """``today`` as an ISO date string; ``None`` means the local calendar day."""
    if today is None:
        return local_today().isoformat()
    return iso_date(today, field_name="today") or local_today().isoformat()


DateRow = tuple[str, str | None, str | None, str | None]  # (field, old, new, reason override)


def date_rows(old: Mapping[str, object] | sqlite3.Row | None, values: Mapping[str, object]) -> list[DateRow]:
    """The ``deadline_history`` rows a set of new column values implies (one per changed date column)."""
    rows: list[DateRow] = []
    for column in DATE_FIELDS:
        if column in values:
            before = None if old is None else old[column]
            if before != values[column]:
                rows.append((column, before, values[column], None))  # type: ignore[arg-type]
    return rows


def write_deadline_rows(
    session: WorkspaceSession, kind: str, entity_id: int, rows: Sequence[DateRow], reason: str | None
) -> None:
    """Append the rows to ``deadline_history`` (append-only; the actor is the session's)."""
    if not rows:
        return
    stamp_actor = actor_label(session)
    for column, old, new, override in rows:
        session.conn.execute(
            "INSERT INTO deadline_history (entity_kind, entity_id, occurred_at, field, old_value, new_value, reason,"
            " actor_label) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, entity_id, store.now(), column, old, new, override or reason, stamp_actor),
        )


def default_baseline(old: Mapping[str, object] | sqlite3.Row | None, values: dict[str, object]) -> None:
    """The first current due date becomes the baseline too (see the module docstring). Mutates *values*."""
    current = values.get("current_due")
    if current is None or "baseline_due" in values:
        return
    if old is None or (old["current_due"] is None and old["baseline_due"] is None):
        values["baseline_due"] = current


def _auto_finish_stands(conn: sqlite3.Connection, kind: str, entity_id: int, actual: str | None) -> bool:
    """True when the last recorded ``actual_finish`` value is the automatic one and is still the stored value."""
    if actual is None:
        return False
    row = conn.execute(
        "SELECT reason, new_value FROM deadline_history WHERE entity_kind = ? AND entity_id = ?"
        " AND field = 'actual_finish' ORDER BY id DESC LIMIT 1",
        (kind, entity_id),
    ).fetchone()
    return row is not None and row["reason"] == AUTO_FINISH_REASON and row["new_value"] == actual


def check_state(state: object) -> str:
    if not isinstance(state, str) or state not in STATES:
        raise ValidationError("invalid_state", state=str(state))
    return state


def resolve_state_and_label(
    conn: sqlite3.Connection, old: Mapping[str, object] | sqlite3.Row | None, values: Mapping[str, object]
) -> tuple[str, int | None]:
    """The new ``(state, status_label_id)`` of a record from the caller's ``state`` / ``status_label_id``.

    A label determines the state (it maps to one); a state alone switches the label to the default of that state when
    the current label maps elsewhere. Both given must agree (``status_label_mismatch``). With neither, an existing
    record keeps both and a new one starts ``not_started`` with that state's default label (if any).
    """
    old_state = "not_started" if old is None else old["state"]
    old_label = None if old is None else old["status_label_id"]
    state = check_state(values["state"]) if values.get("state") is not None else None
    label_id = values["status_label_id"] if "status_label_id" in values else KEEP
    label = None
    if label_id is not KEEP and label_id is not None:
        label = store.require(conn, "status_label", label_id)
        if state is not None and label["semantic"] != state:
            raise ValidationError("status_label_mismatch")
        state = label["semantic"]
    final_state = state or old_state
    if label_id is None:
        return final_state, None
    if label_id is KEEP and old is not None and final_state == old_state:
        return old_state, old_label  # same state, no label asked for: nothing to switch
    if label is not None:
        return final_state, label["id"]
    if old_label is not None:
        current = store.get(conn, "status_label", old_label)
        if current is not None and current["semantic"] == final_state:
            return final_state, old_label
    return final_state, default_label_id(conn, final_state)


def default_label_id(conn: sqlite3.Connection, state: str) -> int | None:
    """The active default status label of a state, if the workspace has one."""
    row = conn.execute(
        "SELECT id FROM status_label WHERE semantic = ? AND is_default = 1 AND archived_at IS NULL", (state,)
    ).fetchone()
    return None if row is None else int(row["id"])


@dataclass
class StatePlan:
    """Column values and ``deadline_history`` reasons a state change implies (see ``plan_state``)."""

    values: dict[str, object] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    consequences: set[str] = field(default_factory=set)  # columns written by the rule, not asked for by the caller


def plan_state(
    conn: sqlite3.Connection,
    kind: str,
    entity_id: int | None,
    old: Mapping[str, object] | sqlite3.Row | None,
    new_state: str,
    explicit: Mapping[str, object],
    stamp: str,
) -> StatePlan:
    """The columns a transition to *new_state* writes (``completed_at``, the automatic ``actual_finish``).

    *explicit* are the columns the caller sets in the same operation: an ``actual_finish`` given there always wins.
    Nothing is written when the state does not change (the creation of a record counts as a change from "nothing").
    """
    plan = StatePlan()
    old_state = None if old is None else old["state"]
    if new_state == old_state:
        return plan
    if new_state == "completed":
        plan.values["completed_at"] = stamp
        plan.consequences.add("completed_at")
        old_actual = None if old is None else old["actual_finish"]
        if "actual_finish" not in explicit and old_actual is None:
            day = local_day_of(stamp)
            plan.values["actual_finish"] = day.isoformat() if day else None
            plan.reasons["actual_finish"] = AUTO_FINISH_REASON
            plan.consequences.add("actual_finish")
    elif old_state == "completed":
        plan.values["completed_at"] = None
        plan.consequences.add("completed_at")
        old_actual = None if old is None else old["actual_finish"]
        if (
            "actual_finish" not in explicit
            and entity_id is not None
            and _auto_finish_stands(conn, kind, entity_id, old_actual)
        ):
            plan.values["actual_finish"] = None
            plan.reasons["actual_finish"] = AUTO_REOPEN_REASON
            plan.consequences.add("actual_finish")
    return plan


# ------------------------------------------------------------------------------------------------ people, tags, comments


@dataclass(frozen=True)
class _Kind:
    kind: str
    table: str
    fk: str
    member_table: str
    tag_table: str
    single_role: str
    roles: tuple[str, ...]
    members_operation: str
    single_operation: str
    tags_operation: str


KINDS: Final = {
    "task": _Kind(
        "task", "task", "task_id", "task_member", "task_tag", "owner",
        ("owner", "collaborator", "reviewer", "observer"), "task_members_changed", "task_owner_changed",
        "task_tags_changed",
    ),
    "project": _Kind(
        "project", "project", "project_id", "project_member", "project_tag", "leader",
        ("leader", "participant", "reviewer", "observer"), "project_members_changed", "project_leader_changed",
        "project_tags_changed",
    ),
}


def _kind(kind: str) -> _Kind:
    try:
        return KINDS[kind]
    except KeyError:
        raise ValidationError("invalid_value", field="entity_kind") from None


def _person_name(conn: sqlite3.Connection, person_id: int | None) -> str | None:
    if person_id is None:
        return None
    row = conn.execute("SELECT display_name FROM person WHERE id = ?", (person_id,)).fetchone()
    return None if row is None else row["display_name"]


def _live_entity(conn: sqlite3.Connection, k: _Kind, entity_id: object) -> sqlite3.Row:
    """The task / project of an edit: existing and not archived (``item_archived`` otherwise)."""
    row = require_row(conn, k.table, entity_id)
    if row["archived_at"] is not None:
        raise ValidationError("item_archived", entity=k.table, id=row["id"])
    return row


def _touch(session: WorkspaceSession, k: _Kind, entity_id: int) -> None:
    """Editing members / tags is modifying the item: its ``updated_at`` moves."""
    session.conn.execute("UPDATE " + k.table + " SET updated_at = ? WHERE id = ?", (store.now(), entity_id))  # noqa: S608


def role_person_ids(conn: sqlite3.Connection, kind: str, entity_id: int, role: str) -> list[int]:
    k = _kind(kind)
    sql = "SELECT person_id FROM " + k.member_table + " WHERE " + k.fk + " = ? AND role = ? ORDER BY created_at, person_id"
    return [int(r["person_id"]) for r in conn.execute(sql, (entity_id, role))]


def set_single(
    session: WorkspaceSession,
    kind: str,
    entity_id: object,
    person_id: object,
    *,
    reason: str | None = None,
    batch_uid: str | None = None,
) -> bool:
    """Set (or clear, with ``None``) the single owner / leader: an atomic swap. Returns False when nothing changed.

    The new person must be active (``archived_ref``); keeping the current one is always fine. The old holder is
    removed in the same transaction (the database allows exactly one row of that role).
    """
    session.require_writable()
    k = _kind(kind)
    conn = session.conn
    pid = optional_ident(person_id, "person_id")
    clean = clean_reason(reason)
    entity = _live_entity(conn, k, entity_id)
    current = role_person_ids(conn, kind, entity["id"], k.single_role)
    old_id = current[0] if current else None
    if old_id == pid:
        return False
    if pid is not None:
        require_live(conn, "person", pid, "person_id")
    with tx(conn):
        conn.execute(
            "DELETE FROM " + k.member_table + " WHERE " + k.fk + " = ? AND role = ?",  # noqa: S608
            (entity["id"], k.single_role),
        )
        if pid is not None:
            conn.execute(
                "INSERT INTO " + k.member_table + " (" + k.fk + ", person_id, role, created_at) VALUES (?, ?, ?, ?)",  # noqa: S608
                (entity["id"], pid, k.single_role, store.now()),
            )
        _touch(session, k, entity["id"])
        record(
            session, kind, entity["id"], k.single_operation,
            {k.single_role: (_person_name(conn, old_id), _person_name(conn, pid))}, clean, batch_uid,
        )
    return True


def add_member(
    session: WorkspaceSession, kind: str, entity_id: object, person_id: object, role: object, *, reason: str | None = None
) -> bool:
    """Add a person in a role (idempotent: ``False`` when they already hold it). The single role (owner / leader)
    is a swap, see ``set_single``. A person may hold several roles; membership is not an access permission."""
    session.require_writable()
    k = _kind(kind)
    if not isinstance(role, str) or role not in k.roles:
        raise ValidationError("invalid_value", field="role")
    if role == k.single_role:
        return set_single(session, kind, entity_id, person_id, reason=reason)
    conn = session.conn
    pid = ident(person_id, "person_id")
    clean = clean_reason(reason)
    entity = _live_entity(conn, k, entity_id)
    if pid in role_person_ids(conn, kind, entity["id"], role):
        return False
    require_live(conn, "person", pid, "person_id")
    with tx(conn):
        conn.execute(
            "INSERT INTO " + k.member_table + " (" + k.fk + ", person_id, role, created_at) VALUES (?, ?, ?, ?)",  # noqa: S608
            (entity["id"], pid, role, store.now()),
        )
        _touch(session, k, entity["id"])
        record(session, kind, entity["id"], k.members_operation, {role: (None, _person_name(conn, pid))}, clean)
    return True


def remove_member(
    session: WorkspaceSession, kind: str, entity_id: object, person_id: object, role: object, *, reason: str | None = None
) -> bool:
    """Remove a person from a role. ``False`` when they did not hold it. Removing the owner / leader leaves the
    item without one."""
    session.require_writable()
    k = _kind(kind)
    if not isinstance(role, str) or role not in k.roles:
        raise ValidationError("invalid_value", field="role")
    conn = session.conn
    pid = ident(person_id, "person_id")
    clean = clean_reason(reason)
    entity = _live_entity(conn, k, entity_id)
    if pid not in role_person_ids(conn, kind, entity["id"], role):
        return False
    with tx(conn):
        conn.execute(
            "DELETE FROM " + k.member_table + " WHERE " + k.fk + " = ? AND person_id = ? AND role = ?",  # noqa: S608
            (entity["id"], pid, role),
        )
        _touch(session, k, entity["id"])
        operation = k.single_operation if role == k.single_role else k.members_operation
        record(session, kind, entity["id"], operation, {role: (_person_name(conn, pid), None)}, clean)
    return True


def set_role_members(
    session: WorkspaceSession,
    kind: str,
    entity_id: object,
    role: str,
    person_ids: object,
    *,
    reason: str | None = None,
    batch_uid: str | None = None,
) -> bool:
    """Replace the set of people holding a (non-single) role; only NEW people must be active. One audit row."""
    session.require_writable()
    k = _kind(kind)
    if role not in k.roles or role == k.single_role:
        raise ValidationError("invalid_value", field="role")
    conn = session.conn
    wanted = id_list(person_ids, role)
    clean = clean_reason(reason)
    entity = _live_entity(conn, k, entity_id)
    current = role_person_ids(conn, kind, entity["id"], role)
    added = [p for p in wanted if p not in current]
    removed = [p for p in current if p not in wanted]
    if not added and not removed:
        return False
    for pid in added:
        require_live(conn, "person", pid, "person_id")
    with tx(conn):
        for pid in removed:
            conn.execute(
                "DELETE FROM " + k.member_table + " WHERE " + k.fk + " = ? AND person_id = ? AND role = ?",  # noqa: S608
                (entity["id"], pid, role),
            )
        for pid in added:
            conn.execute(
                "INSERT INTO " + k.member_table + " (" + k.fk + ", person_id, role, created_at) VALUES (?, ?, ?, ?)",  # noqa: S608
                (entity["id"], pid, role, store.now()),
            )
        _touch(session, k, entity["id"])
        after = [p for p in current if p not in removed] + added
        record(
            session, kind, entity["id"], k.members_operation,
            {role: ([_person_name(conn, p) for p in current], [_person_name(conn, p) for p in after])}, clean,
            batch_uid,
        )
    return True


@dataclass(frozen=True)
class MemberRow:
    """One person in one role of a task / project."""

    person_id: int
    display_name: str
    role: str
    archived: bool  # the person is inactive (still listed: history keeps them)


def list_members(conn: sqlite3.Connection, kind: str, entity_id: int) -> list[MemberRow]:
    """Members in role order (owner/leader first, then the others), then by name. Works on read-only sessions."""
    k = _kind(kind)
    require_row(conn, k.table, entity_id)
    sql = (
        "SELECT m.person_id, m.role, p.display_name, p.archived_at IS NOT NULL AS archived FROM " + k.member_table
        + " m JOIN person p ON p.id = m.person_id WHERE m." + k.fk + " = ?"
    )
    order = {role: index for index, role in enumerate(k.roles)}
    rows = sorted(
        conn.execute(sql, (entity_id,)).fetchall(),
        key=lambda r: (order.get(r["role"], 99), name_key(r["display_name"]), r["person_id"]),
    )
    return [MemberRow(r["person_id"], r["display_name"], r["role"], bool(r["archived"])) for r in rows]


def get_tags(conn: sqlite3.Connection, kind: str, entity_id: int) -> list[sqlite3.Row]:
    """The tags of a task / project (``id``, ``name``, ``color``, ``archived_at``), by name."""
    k = _kind(kind)
    require_row(conn, k.table, entity_id)
    sql = (
        "SELECT g.id, g.name, g.color, g.archived_at FROM " + k.tag_table + " x JOIN tag g ON g.id = x.tag_id WHERE x."
        + k.fk + " = ? ORDER BY g.name_norm, g.id"
    )
    return conn.execute(sql, (entity_id,)).fetchall()


def set_tags(
    session: WorkspaceSession,
    kind: str,
    entity_id: object,
    tag_ids: object,
    *,
    reason: str | None = None,
    batch_uid: str | None = None,
) -> bool:
    """Replace the tag set. Only NEW tags must be active (a tag the item already carries may be archived)."""
    session.require_writable()
    k = _kind(kind)
    conn = session.conn
    wanted = id_list(tag_ids, "tag_ids")
    clean = clean_reason(reason)
    entity = _live_entity(conn, k, entity_id)
    current = [int(r["id"]) for r in get_tags(conn, kind, entity["id"])]
    added = [g for g in wanted if g not in current]
    removed = [g for g in current if g not in wanted]
    if not added and not removed:
        return False
    for tag_id in added:
        require_live(conn, "tag", tag_id, "tag_ids")
    names = {int(r["id"]): r["name"] for r in conn.execute("SELECT id, name FROM tag")}
    with tx(conn):
        for tag_id in removed:
            conn.execute(
                "DELETE FROM " + k.tag_table + " WHERE " + k.fk + " = ? AND tag_id = ?",  # noqa: S608
                (entity["id"], tag_id),
            )
        for tag_id in added:
            conn.execute(
                "INSERT INTO " + k.tag_table + " (" + k.fk + ", tag_id) VALUES (?, ?)",  # noqa: S608
                (entity["id"], tag_id),
            )
        _touch(session, k, entity["id"])
        after = [g for g in current if g not in removed] + added
        record(
            session, kind, entity["id"], k.tags_operation,
            {"tags": ([names.get(g) for g in current], [names.get(g) for g in after])}, clean, batch_uid,
        )
    return True


def add_tag(session: WorkspaceSession, kind: str, entity_id: object, tag_id: object) -> bool:
    """Add one tag (``False`` when the item already has it)."""
    session.require_writable()
    k = _kind(kind)
    conn = session.conn
    entity = _live_entity(conn, k, entity_id)
    current = [int(r["id"]) for r in get_tags(conn, kind, entity["id"])]
    tid = ident(tag_id, "tag_id")
    if tid in current:
        return False
    return set_tags(session, kind, entity["id"], [*current, tid])


def remove_tag(session: WorkspaceSession, kind: str, entity_id: object, tag_id: object) -> bool:
    """Remove one tag (``False`` when the item did not have it)."""
    session.require_writable()
    k = _kind(kind)
    conn = session.conn
    entity = _live_entity(conn, k, entity_id)
    current = [int(r["id"]) for r in get_tags(conn, kind, entity["id"])]
    tid = ident(tag_id, "tag_id")
    if tid not in current:
        return False
    return set_tags(session, kind, entity["id"], [g for g in current if g != tid])


# ------------------------------------------------------------------------------------------------ comments


@dataclass(frozen=True)
class CommentRow:
    id: int
    uid: str
    entity_kind: str
    entity_id: int
    author: str
    body: str
    created_at: str
    edited_at: str | None


def _comment_row(row: sqlite3.Row) -> CommentRow:
    return CommentRow(
        row["id"], row["uid"], row["entity_kind"], row["entity_id"], row["author_label"], row["body"],
        row["created_at"], row["edited_at"],
    )


def add_comment(session: WorkspaceSession, kind: str, entity_id: object, body: object) -> int:
    """Add a comment (author = the session's actor label). Returns its id. Archived items take no comments."""
    session.require_writable()
    k = _kind(kind)
    conn = session.conn
    text = multiline(body, field_name="body", required=True, max_len=COMMENT_MAX)
    entity = _live_entity(conn, k, entity_id)
    with tx(conn):
        comment_id = int(
            conn.execute(
                "INSERT INTO comment (uid, entity_kind, entity_id, author_label, body, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (new_uid(), kind, entity["id"], actor_label(session), text, store.now()),
            ).lastrowid
            or 0
        )
        record(session, kind, entity["id"], "comment_added", {"comment_id": (None, comment_id)})
    return comment_id


def list_comments(conn: sqlite3.Connection, kind: str, entity_id: int, *, newest_first: bool = False) -> list[CommentRow]:
    """Comments of a task / project in the order written (oldest first unless *newest_first*)."""
    k = _kind(kind)
    require_row(conn, k.table, entity_id)
    order = "DESC" if newest_first else "ASC"
    sql = "SELECT * FROM comment WHERE entity_kind = ? AND entity_id = ? ORDER BY created_at " + order + ", id " + order
    return [_comment_row(r) for r in conn.execute(sql, (kind, entity_id))]


def _require_comment(conn: sqlite3.Connection, comment_id: object) -> sqlite3.Row:
    return require_row(conn, "comment", comment_id, "comment_id")


def edit_comment(session: WorkspaceSession, comment_id: object, body: object) -> bool:
    """Replace a comment's text (``edited_at`` is set). ``False`` when the text is unchanged."""
    session.require_writable()
    conn = session.conn
    text = multiline(body, field_name="body", required=True, max_len=COMMENT_MAX)
    row = _require_comment(conn, comment_id)
    _live_entity(conn, _kind(row["entity_kind"]), row["entity_id"])
    if row["body"] == text:
        return False
    with tx(conn):
        conn.execute("UPDATE comment SET body = ?, edited_at = ? WHERE id = ?", (text, store.now(), row["id"]))
        record(session, row["entity_kind"], row["entity_id"], "comment_edited", {"comment_id": (row["id"], row["id"])})
    return True


def delete_comment(session: WorkspaceSession, comment_id: object) -> None:
    """Delete a comment for good (free text has no history of its own). The audit row records only that it happened."""
    session.require_writable()
    conn = session.conn
    row = _require_comment(conn, comment_id)
    _live_entity(conn, _kind(row["entity_kind"]), row["entity_id"])
    with tx(conn):
        conn.execute("DELETE FROM comment WHERE id = ?", (row["id"],))
        record(session, row["entity_kind"], row["entity_id"], "comment_deleted", {"comment_id": (row["id"], None)})


# ------------------------------------------------------------------------------------------------ history guard


def has_history(conn: sqlite3.Connection, kind: str, entity_id: int) -> bool:
    """True when a task / project has a history worth keeping: progress or deadline history rows, or any audit row
    other than its creation (``CREATION_OPERATIONS``: creation itself, custom-field values, comments)."""
    for table in ("progress_history", "deadline_history"):
        sql = "SELECT 1 FROM " + table + " WHERE entity_kind = ? AND entity_id = ? LIMIT 1"
        if conn.execute(sql, (kind, entity_id)).fetchone() is not None:
            return True
    marks = ", ".join("?" for _ in CREATION_OPERATIONS)
    row = conn.execute(
        "SELECT 1 FROM audit_log WHERE entity_kind = ? AND entity_id = ? AND operation NOT IN (" + marks + ") LIMIT 1",  # noqa: S608
        (kind, entity_id, *sorted(CREATION_OPERATIONS)),
    ).fetchone()
    return row is not None


def copy_value_rows(conn: sqlite3.Connection, kind: str, source_id: int, target_id: int) -> None:
    """Copy every stored custom-field value of one task / project to another (hidden other-type values too).

    The rows come from valid rows, and the database triggers re-check types and choices, so the copy cannot store
    anything the originals could not.
    """
    k = _kind(kind)
    columns = "v_text, v_num, v_date, v_bool, v_person_id, v_choice_id, v_resource_id"
    conn.execute(
        "INSERT INTO " + k.table + "_field_value (" + k.fk + ", field_id, " + columns + ") SELECT ?, field_id, " + columns  # noqa: S608
        + " FROM " + k.table + "_field_value WHERE " + k.fk + " = ?",
        (target_id, source_id),
    )
    conn.execute(
        "INSERT INTO " + k.table + "_field_choice (" + k.fk + ", field_id, choice_id) SELECT ?, field_id, choice_id FROM "  # noqa: S608
        + k.table + "_field_choice WHERE " + k.fk + " = ?",
        (target_id, source_id),
    )


def search_words(text: object) -> list[str]:
    """The words of a search text. Invisible format characters go (see ``strip_invisible``); a lone surrogate, which
    no stored text can contain and SQLite cannot bind, counts as a blank. ``None`` is no search; any other value that
    is not text is ``invalid_value``."""
    if text is None:
        return []
    if not isinstance(text, str):
        raise ValidationError("invalid_value", field="text")
    clean = strip_invisible(text)
    return "".join(" " if unicodedata.category(ch) == "Cs" else ch for ch in clean).split()


def search_pattern(text: str) -> str:
    """A ``LIKE`` pattern (``ESCAPE '\\'``) that finds *text* anywhere."""
    return "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"


def json_text(value: object) -> str:
    """Canonical JSON text (sorted keys, Hebrew kept readable)."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def project_paths(conn: sqlite3.Connection) -> dict[int, tuple[str, ...]]:
    """Every project's path of names, root first (``(grand-parent, parent, itself)``), in one query.

    A damaged parent ring cannot loop: a walk that meets a project twice stops there."""
    rows = {r["id"]: (r["parent_id"], r["name"]) for r in conn.execute("SELECT id, parent_id, name FROM project")}
    paths: dict[int, tuple[str, ...]] = {}
    for start in rows:
        chain: list[str] = []
        seen: set[int] = set()
        current: int | None = start
        while current is not None and current in rows and current not in seen:
            seen.add(current)
            parent, name = rows[current]
            chain.append(name)
            current = parent
        paths[start] = tuple(reversed(chain))
    return paths


def child_ids(conn: sqlite3.Connection, project_id: int, *, include_self: bool = False) -> list[int]:
    """The ids of every project below *project_id* (all depths), ``include_self`` adds the project itself."""
    sql = (
        "WITH RECURSIVE sub(id) AS (SELECT id FROM project WHERE parent_id = ? UNION"
        " SELECT p.id FROM project p JOIN sub ON p.parent_id = sub.id) SELECT id FROM sub ORDER BY id"
    )
    found = [int(r["id"]) for r in conn.execute(sql, (project_id,))]
    return [project_id, *found] if include_self else found
