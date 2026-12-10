"""History of a task or a project: one merged, time-ordered list for the History tab, plus raw readers for charts.

Qt-free and read only (every function takes a connection, so it works on read-only sessions).

Where the facts come from (spec section 27: creation/edit, assignment, status/progress/scope, deadlines)
    * ``audit_log`` rows of the item itself. The steps, members, tags, comments, dependencies and custom values of a
      task are audited under the task (``step_added``, ``task_members_changed``...), so they appear here without any
      join; the audit rows of the item's workflow instance (``instance_transition``...) are merged in too.
    * ``deadline_history``: one row per changed date (old, new, reason, actor).
    * ``progress_history``: the timeline of the cached progress figure (written only when it really changed).

``entity_history`` turns them into ``HistoryEvent`` values: a Hebrew one-line ``summary`` built from catalog keys
(``audit.op.<operation>``, ``history.*``), the raw old/new value when the event is about exactly one value, and for
audit rows the per-field ``changes`` with display texts (ids resolved to names, dates formatted, states in Hebrew).
Nothing here interprets free text: names and titles are shown as stored.

Ordering
    Events are ordered by their moment (parsed, not compared as text: a timestamp without fractional seconds would
    otherwise sort after one with them), then audit before deadline before progress rows, then by row id. That is the
    order the services write them in. ``newest_first=True`` is exactly the reverse.

Reasons
    The deadline rows written by the state rules carry the reserved reasons ``rm:auto_finish`` /
    ``rm:auto_finish_cleared`` (see ``work_common``); they are shown as Hebrew sentences, never as the raw token.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from researchmanager.core import progress
from researchmanager.core.constants import DATE_FIELDS, STATES
from researchmanager.core.work_common import (
    AUTO_FINISH_REASON,
    AUTO_REOPEN_REASON,
    ident,
    require_row,
)
from researchmanager.errors import ValidationError
from researchmanager.i18n import fmt_iso_date, fmt_iso_datetime, fmt_num, fmt_pct, has_key, t

__all__ = [
    "SOURCES",
    "DeadlineChange",
    "HistoryChange",
    "HistoryEvent",
    "ProgressPoint",
    "deadline_history",
    "entity_history",
    "progress_history",
]

SOURCES: Final = ("audit", "deadline", "progress")
_RANK: Final = {source: index for index, source in enumerate(SOURCES)}
_KINDS: Final = ("task", "project")
_TEXT_LIMIT: Final = 100  # a displayed text value is cut here (the raw value stays in ``old`` / ``new``)

# audit column -> table whose ``name`` (or ``display_name``) the stored id refers to
_REFERENCES: Final = {
    "category_id": ("category", "name"),
    "work_type_id": ("work_type", "name"),
    "subject_id": ("subject", "name"),
    "priority_id": ("priority_level", "name"),
    "status_label_id": ("status_label", "name"),
    "project_id": ("project", "name"),
    "parent_id": ("project", "name"),
    "assignee_id": ("person", "display_name"),
    "owner_person_id": ("person", "display_name"),
    "source_task_id": ("task", "title"),
    "source_project_id": ("project", "name"),
}
# audit columns that only repeat what another column of the same row says (or only carry an internal id)
_HIDDEN: Final = {
    "task_transferred": frozenset({"title", "project_id"}),
    "project_moved": frozenset({"parent_id"}),
    "comment_added": frozenset({"comment_id"}),
    "comment_edited": frozenset({"comment_id"}),
    "comment_deleted": frozenset({"comment_id"}),
}
_DATE_COLUMNS: Final = frozenset({*DATE_FIELDS, "start_date", "due_date", "until"})
# columns with a small closed vocabulary -> catalog key prefix of their values
_ENUM_COLUMNS: Final = {
    "progress_mode": "history.value.progress_mode",
    "progress_basis": "history.value.progress_basis",
    "progress_weighting": "history.value.progress_weighting",
    "step_state": "history.value.step_state",
    "kind": "history.value.dependency_kind",
}
_REASON_TEXTS: Final = {
    AUTO_FINISH_REASON: "history.reason.auto_finish",
    AUTO_REOPEN_REASON: "history.reason.auto_finish_cleared",
}


# ------------------------------------------------------------------------------------------------ result values


@dataclass(frozen=True)
class HistoryChange:
    """One changed value of an audit row: the stored name, its Hebrew label, the raw values and display texts
    (``None`` text = the value was absent)."""

    field: str
    label: str
    old: object
    new: object
    old_text: str | None
    new_text: str | None

    @property
    def text(self) -> str:
        """The change as one Hebrew line: ``label: old ← new`` (``label: value`` when both sides are the same: the
        row only names the item it is about, such as the step of a step audit row)."""
        if self.old_text is not None and self.old_text == self.new_text:
            return t("history.change_same", label=self.label, value=self.old_text)
        return t(
            "history.change",
            label=self.label,
            old=self.old_text if self.old_text is not None else t("history.value.none"),
            new=self.new_text if self.new_text is not None else t("history.value.none"),
        )


@dataclass(frozen=True)
class HistoryEvent:
    """One entry of an item's history.

    ``source``: ``audit`` | ``deadline`` | ``progress``. ``kind``: the audit operation (``task_state_changed``...),
    ``deadline_changed`` or ``progress_changed``. ``when`` is the stored UTC timestamp (``fmt_iso_datetime`` shows
    it). ``actor`` is the local actor label (``None`` for progress rows: the figure is computed, nobody typed it).
    ``summary`` is one Hebrew line. ``old`` / ``new`` are the raw values when the event is about exactly one value (a
    date, a percentage, the single changed field of an audit row), otherwise ``None``; ``changes`` has every field of
    an audit row with display texts. ``detail`` is an optional second Hebrew line (what a progress figure is based on
    and why it moved). ``reason`` is the typed reason (Hebrew text for the automatic ones). ``batch_uid`` groups the
    rows of one bulk edit. ``row_id`` is the id in the source table.
    """

    source: str
    kind: str
    when: str
    actor: str | None
    summary: str
    old: object = None
    new: object = None
    reason: str | None = None
    batch_uid: str | None = None
    detail: str | None = None
    changes: tuple[HistoryChange, ...] = ()
    field: str | None = None
    row_id: int = 0

    @property
    def moment(self) -> datetime:
        return _moment(self.when)

    @property
    def when_text(self) -> str:
        """The moment in the local zone, ``dd/MM/yyyy HH:mm``."""
        return fmt_iso_datetime(self.when)


@dataclass(frozen=True)
class DeadlineChange:
    """A raw ``deadline_history`` row (for charts and reports)."""

    id: int
    when: str
    field: str
    old: str | None
    new: str | None
    reason: str | None
    actor: str


@dataclass(frozen=True)
class ProgressPoint:
    """A raw ``progress_history`` row: the cached progress figure after a change (``percent=None``: not applicable)."""

    id: int
    when: str
    percent: float | None
    numerator: float | None
    denominator: float | None
    basis: str | None
    note: str | None


# ------------------------------------------------------------------------------------------------ raw readers


def _entity(conn: sqlite3.Connection, kind: object, entity_id: object) -> tuple[str, int]:
    """Validate ``(kind, id)``: a task or project that exists (``entity_not_found`` otherwise)."""
    if not isinstance(kind, str) or kind not in _KINDS:
        raise ValidationError("invalid_value", field="entity_kind")
    number = ident(entity_id, "entity_id")
    return kind, int(require_row(conn, kind, number, "entity_id")["id"])


def deadline_history(
    conn: sqlite3.Connection, kind: str, entity_id: int, *, field_name: str | None = None
) -> list[DeadlineChange]:
    """Every recorded change of the dates of a task / project, oldest first (``field_name`` limits it to one of
    ``constants.DATE_FIELDS``). ``entity_not_found`` for an unknown item."""
    kind, number = _entity(conn, kind, entity_id)
    if field_name is not None and field_name not in DATE_FIELDS:
        raise ValidationError("invalid_value", field="field")
    sql = (
        "SELECT id, occurred_at, field, old_value, new_value, reason, actor_label FROM deadline_history"
        " WHERE entity_kind = ? AND entity_id = ?"
    )
    params: list[object] = [kind, number]
    if field_name is not None:
        sql += " AND field = ?"
        params.append(field_name)
    rows = conn.execute(sql, params).fetchall()
    rows.sort(key=lambda r: (_moment(r["occurred_at"]), r["id"]))
    return [
        DeadlineChange(r["id"], r["occurred_at"], r["field"], r["old_value"], r["new_value"], r["reason"], r["actor_label"])
        for r in rows
    ]


def progress_history(conn: sqlite3.Connection, kind: str, entity_id: int) -> list[ProgressPoint]:
    """The timeline of the cached progress figure of a task / project, oldest first: one point per real change
    (percentage, denominator, basis), the unit of a progress chart. ``entity_not_found`` for an unknown item."""
    kind, number = _entity(conn, kind, entity_id)
    rows = conn.execute(
        "SELECT id, occurred_at, percent, numerator, denominator, basis, note FROM progress_history"
        " WHERE entity_kind = ? AND entity_id = ?",
        (kind, number),
    ).fetchall()
    rows.sort(key=lambda r: (_moment(r["occurred_at"]), r["id"]))
    return [
        ProgressPoint(r["id"], r["occurred_at"], r["percent"], r["numerator"], r["denominator"], r["basis"], r["note"])
        for r in rows
    ]


# ------------------------------------------------------------------------------------------------ formatting


def _moment(text: str) -> datetime:
    """A stored UTC timestamp as an aware datetime (unparseable text sorts first rather than crashing a view)."""
    try:
        value = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=UTC)
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _number(value: float) -> str:
    if not math.isfinite(value):
        return t("common.not_applicable")
    if math.isclose(value, round(value), abs_tol=1e-9):
        return fmt_num(round(value))
    return fmt_num(value, 2).rstrip("0").rstrip(".")


def _percent(value: float | None) -> str:
    if value is None:
        return t("common.not_applicable")
    return fmt_pct(value, 0 if math.isclose(value, round(value), abs_tol=1e-9) else 1)


def _clip(text: str) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= _TEXT_LIMIT else one_line[: _TEXT_LIMIT - 1] + "…"


def _reason_text(reason: str | None) -> str | None:
    if reason is None or not reason.strip():
        return None
    if reason in _REASON_TEXTS:
        return t(_REASON_TEXTS[reason])
    return reason


class _Names:
    """Resolves the ids an audit row stored to the names they have now (cached for the length of one call)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._cache: dict[tuple[str, int], str | None] = {}

    def name(self, table: str, column: str, row_id: int) -> str | None:
        key = (table, row_id)
        if key not in self._cache:
            sql = "SELECT " + column + " FROM " + table + " WHERE id = ?"  # noqa: S608  (fixed identifiers)
            row = self._conn.execute(sql, (row_id,)).fetchone()
            self._cache[key] = None if row is None else row[0]
        return self._cache[key]


def _enum_text(prefix: str, value: object) -> str:
    key = f"{prefix}.{value}"
    return t(key) if isinstance(value, str) and has_key(key) else str(value)


def _show(names: _Names, column: str, value: object) -> str | None:
    """The display text of one stored audit value (``None``: absent)."""
    if column == "archived_at":
        return t("history.value.archived") if value else t("history.value.active")
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, list):
        parts = [_show(names, column, item) for item in value]
        return ", ".join(p for p in parts if p) or None
    if column == "state":
        return t(f"classification.state.{value}") if value in STATES else str(value)
    if column == "fraction" and isinstance(value, int | float) and not isinstance(value, bool):
        return _percent(float(value) * 100)
    if column == "recurrence_json":
        return t("history.value.recurrence_set")
    if column in _DATE_COLUMNS:
        return fmt_iso_date(str(value))
    if column == "completed_at":
        return fmt_iso_datetime(str(value))
    if column in _REFERENCES and isinstance(value, int) and not isinstance(value, bool):
        table, name_column = _REFERENCES[column]
        return names.name(table, name_column, value) or t("history.value.deleted")
    if column in _ENUM_COLUMNS:
        return _enum_text(_ENUM_COLUMNS[column], value)
    if isinstance(value, bool):
        return t("history.value.yes") if value else t("history.value.no")
    if isinstance(value, int | float):
        return _number(float(value))
    return _clip(str(value))


def _label(column: str) -> str:
    key = f"history.field.{column}"
    return t(key) if has_key(key) else column


def _parse_changes(text: str | None) -> dict[str, tuple[object, object]]:
    """``changes_json`` as ``{field: (old, new)}``; anything that is not that shape reads as no details."""
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, tuple[object, object]] = {}
    for key, pair in data.items():
        if isinstance(pair, list) and len(pair) == 2:  # noqa: PLR2004
            out[str(key)] = (pair[0], pair[1])
    return out


def _change(names: _Names, operation: str, column: str, old: object, new: object) -> HistoryChange:
    if operation == "field_values_set":  # the keys are the (user written) labels of custom fields: never look them up
        return HistoryChange(column, column, old, new, _show(names, "", old), _show(names, "", new))
    shown = "step_state" if column == "state" and operation.startswith("step") else column
    return HistoryChange(column, _label(shown), old, new, _show(names, shown, old), _show(names, shown, new))


# ------------------------------------------------------------------------------------------------ the three sources


def _instance_ids(conn: sqlite3.Connection, kind: str, entity_id: int) -> list[int]:
    column = "task_id" if kind == "task" else "project_id"
    sql = "SELECT id FROM workflow_instance WHERE " + column + " = ?"  # noqa: S608  (fixed identifier)
    return [int(r["id"]) for r in conn.execute(sql, (entity_id,))]


def _audit_summary(operation: str, changes: tuple[HistoryChange, ...]) -> str:
    """The operation's label; a step operation names its step, an operation with one changed value shows it."""
    base = t(f"audit.op.{operation}") if has_key(f"audit.op.{operation}") else t("audit.op.unknown")
    if operation.startswith("step"):
        step = next((c for c in changes if c.field == "step"), None)
        name = None if step is None else (step.new_text or step.old_text)
        return t("history.summary_step", summary=base, step=name) if name else base
    if len(changes) == 1:
        return t("history.summary_with_change", summary=base, change=changes[0].text)
    return base


def _audit_events(conn: sqlite3.Connection, kind: str, entity_id: int, names: _Names) -> list[HistoryEvent]:
    clauses = ["(entity_kind = ? AND entity_id = ?)"]
    params: list[object] = [kind, entity_id]
    instances = _instance_ids(conn, kind, entity_id)
    if instances:
        clauses.append("(entity_kind = 'workflow_instance' AND entity_id IN (" + ",".join("?" for _ in instances) + "))")
        params.extend(instances)
    rows = conn.execute(
        "SELECT id, occurred_at, actor_label, operation, changes_json, reason, batch_uid FROM audit_log WHERE "  # noqa: S608
        + " OR ".join(clauses),
        params,
    ).fetchall()
    events: list[HistoryEvent] = []
    for r in rows:
        hidden = _HIDDEN.get(r["operation"], frozenset())
        changes = tuple(
            _change(names, r["operation"], column, old, new)
            for column, (old, new) in _parse_changes(r["changes_json"]).items()
            if column not in hidden
        )
        single = changes[0] if len(changes) == 1 else None
        events.append(
            HistoryEvent(
                source="audit",
                kind=r["operation"],
                when=r["occurred_at"],
                actor=(r["actor_label"] or "").strip() or None,
                summary=_audit_summary(r["operation"], changes),
                old=single.old if single else None,
                new=single.new if single else None,
                reason=_reason_text(r["reason"]),
                batch_uid=r["batch_uid"],
                changes=changes,
                field=single.field if single else None,
                row_id=r["id"],
            )
        )
    return events


def _deadline_events(conn: sqlite3.Connection, kind: str, entity_id: int) -> list[HistoryEvent]:
    events: list[HistoryEvent] = []
    for row in deadline_history(conn, kind, entity_id):
        label = _label(row.field)
        summary = t(
            "history.deadline_changed",
            label=label,
            old=fmt_iso_date(row.old) if row.old else t("history.value.none"),
            new=fmt_iso_date(row.new) if row.new else t("history.value.none"),
        )
        events.append(
            HistoryEvent(
                source="deadline",
                kind="deadline_changed",
                when=row.when,
                actor=row.actor.strip() or None,
                summary=summary,
                old=row.old,
                new=row.new,
                reason=_reason_text(row.reason),
                field=row.field,
                row_id=row.id,
            )
        )
    return events


def _progress_detail(point: ProgressPoint) -> str | None:
    parts: list[str] = []
    if point.basis:
        try:
            parts.append(progress.basis_label(point.basis))
        except ValueError:
            parts.append(point.basis)
    count = progress.denominator_text(point.numerator, point.denominator)
    if count:
        parts.append(count)
    if point.note:
        key = f"history.note.{point.note}"
        if has_key(key):
            parts.append(t(key))
    return " · ".join(parts) or None


def _progress_events(conn: sqlite3.Connection, kind: str, entity_id: int) -> list[HistoryEvent]:
    events: list[HistoryEvent] = []
    previous: ProgressPoint | None = None
    for point in progress_history(conn, kind, entity_id):
        if previous is None:
            summary = t("history.progress_first", new=_percent(point.percent))
        elif _percent(previous.percent) == _percent(point.percent):  # the basis moved (2 of 3 -> 4 of 6), the figure did not
            summary = t("history.progress_same", value=_percent(point.percent))
        else:
            summary = t("history.progress_changed", old=_percent(previous.percent), new=_percent(point.percent))
        events.append(
            HistoryEvent(
                source="progress",
                kind="progress_changed",
                when=point.when,
                actor=None,
                summary=summary,
                old=None if previous is None else previous.percent,
                new=point.percent,
                detail=_progress_detail(point),
                row_id=point.id,
            )
        )
        previous = point
    return events


# ------------------------------------------------------------------------------------------------ the merged view


def entity_history(
    conn: sqlite3.Connection,
    kind: str,
    entity_id: int,
    *,
    newest_first: bool = False,
    sources: Iterable[str] | None = None,
    limit: int | None = None,
) -> list[HistoryEvent]:
    """The merged history of a task or project: audit rows, date changes and progress changes in one time-ordered
    list (oldest first, or ``newest_first``). *sources* limits it to some of ``SOURCES``; *limit* keeps the first (or,
    with ``newest_first``, the latest) N events. ``entity_not_found`` for an unknown item, ``invalid_value`` for an
    unknown kind / source / limit. Works on read-only sessions."""
    kind, number = _entity(conn, kind, entity_id)
    wanted = tuple(SOURCES if sources is None else dict.fromkeys(sources))
    if any(source not in SOURCES for source in wanted):
        raise ValidationError("invalid_value", field="sources")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
        raise ValidationError("invalid_value", field="limit")
    events: list[HistoryEvent] = []
    if "audit" in wanted:
        events += _audit_events(conn, kind, number, _Names(conn))
    if "deadline" in wanted:
        events += _deadline_events(conn, kind, number)
    if "progress" in wanted:
        events += _progress_events(conn, kind, number)
    events.sort(key=lambda e: (e.moment, _RANK[e.source], e.row_id), reverse=newest_first)
    return events if limit is None else events[:limit]

