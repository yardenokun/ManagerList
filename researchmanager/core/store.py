"""Shared persistence helpers for the Qt-free services.

Every mutation goes through ``insert`` / ``update`` / ``set_archived`` so that it
* requires a writable session (read-only workspaces never write),
* runs in a transaction (nested calls become savepoints),
* sets ``uid`` / ``created_at`` / ``updated_at`` where the table has them,
* writes one audit row with the changed fields (old -> new),
* only ever sends *parameters* to SQL (identifiers come from code and are checked against the real schema).
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping

from researchmanager.core.audit import new_uid, utc_now
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import rm_norm, tx
from researchmanager.errors import ValidationError

_COLUMN_CACHE: dict[str, frozenset[str]] = {}


def now() -> str:
    return utc_now()


def norm(text: str | None) -> str:
    """Search/uniqueness key: trimmed, niqqud stripped, final letters folded, casefolded."""
    return rm_norm((text or "").strip()) or ""


def columns(conn: sqlite3.Connection, table: str) -> frozenset[str]:
    cols = _COLUMN_CACHE.get(table)
    if cols is None:
        rows = conn.execute("SELECT name FROM pragma_table_info(?)", (table,)).fetchall()
        if not rows:
            raise ValueError(f"unknown table {table!r}")
        cols = frozenset(r[0] for r in rows)
        _COLUMN_CACHE[table] = cols
    return cols


def _check_columns(conn: sqlite3.Connection, table: str, names: Iterable[str]) -> None:
    unknown = set(names) - columns(conn, table)
    if unknown:
        raise ValueError(f"unknown column(s) for {table}: {sorted(unknown)}")


def get(conn: sqlite3.Connection, table: str, row_id: int) -> sqlite3.Row | None:
    columns(conn, table)  # validates the table name
    return conn.execute("SELECT * FROM " + table + " WHERE id = ?", (row_id,)).fetchone()


def require(conn: sqlite3.Connection, table: str, row_id: int, code: str = "entity_not_found") -> sqlite3.Row:
    row = get(conn, table, row_id)
    if row is None:
        raise ValidationError(code, entity=table, id=row_id)
    return row


def add_norm(values: Mapping[str, object], source: str = "name", target: str = "name_norm") -> dict[str, object]:
    out = dict(values)
    if source in out:
        out[target] = norm(str(out[source] or ""))
    return out


def insert(
    session: WorkspaceSession,
    table: str,
    values: Mapping[str, object],
    *,
    kind: str,
    reason: str | None = None,
    operation: str = "created",
) -> int:
    """Insert one row (audited). Returns the new id."""
    session.require_writable()
    conn = session.conn
    data = dict(values)
    cols = columns(conn, table)
    stamp = now()
    if "uid" in cols:
        data.setdefault("uid", new_uid())
    if "created_at" in cols:
        data.setdefault("created_at", stamp)
    if "updated_at" in cols:
        data.setdefault("updated_at", stamp)
    _check_columns(conn, table, data)
    names = list(data)
    sql = (
        "INSERT INTO " + table + " (" + ", ".join(names) + ") VALUES (" + ", ".join("?" for _ in names) + ")"
    )
    with tx(conn):
        row_id = int(conn.execute(sql, [data[n] for n in names]).lastrowid or 0)
        shown = {k: (None, v) for k, v in values.items() if v is not None and not k.endswith("_norm")}
        session.record(kind, row_id, operation, shown or None, reason)
    return row_id


def update(
    session: WorkspaceSession,
    table: str,
    row_id: int,
    changes: Mapping[str, object],
    *,
    kind: str,
    reason: str | None = None,
    operation: str = "updated",
    touch: bool = True,
) -> dict[str, tuple[object, object]]:
    """Update columns of one row (audited). Returns ``{column: (old, new)}`` for what actually changed."""
    session.require_writable()
    conn = session.conn
    old = require(conn, table, row_id)
    _check_columns(conn, table, changes)
    diff = {k: (old[k], v) for k, v in changes.items() if old[k] != v}
    if not diff:
        return {}
    data = {k: v[1] for k, v in diff.items()}
    if touch and "updated_at" in columns(conn, table) and "updated_at" not in data:
        data["updated_at"] = now()
    names = list(data)
    sql = "UPDATE " + table + " SET " + ", ".join(n + " = ?" for n in names) + " WHERE id = ?"
    with tx(conn):
        conn.execute(sql, [*(data[n] for n in names), row_id])
        shown = {k: v for k, v in diff.items() if not k.endswith("_norm") and k != "updated_at"}
        session.record(kind, row_id, operation, shown or None, reason)
    return diff


def set_archived(session: WorkspaceSession, table: str, row_id: int, archived: bool, *, kind: str) -> None:
    """Archive/restore (soft delete). Restoring keeps every other field, including the execution state."""
    row = require(session.conn, table, row_id)
    if archived == (row["archived_at"] is not None):
        return
    update(
        session,
        table,
        row_id,
        {"archived_at": now() if archived else None},
        kind=kind,
        operation="archived" if archived else "restored",
    )


def next_position(conn: sqlite3.Connection, table: str, parent_column: str, parent_id: int) -> int:
    _check_columns(conn, table, [parent_column, "position"])
    row = conn.execute(
        "SELECT COALESCE(MAX(position), 0) + 1 FROM " + table + " WHERE " + parent_column + " = ?", (parent_id,)
    ).fetchone()
    return int(row[0])


def clean_text(value: object, *, required: bool = False, field: str = "name", max_len: int = 5000) -> str | None:
    """Trim; empty -> None. Raises ValidationError('required') / ('too_long')."""
    text = None if value is None else str(value).strip()
    if not text:
        if required:
            raise ValidationError("required", field=field)
        return None
    if len(text) > max_len:
        raise ValidationError("too_long", field=field, limit=max_len)
    return text


_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def check_date(value: object, *, field: str) -> str | None:
    """ISO ``YYYY-MM-DD`` or None; anything else raises ValidationError('bad_date').

    The shape is checked with a strict regex first: ``date.fromisoformat`` (Python 3.11+) also accepts ISO *week*
    dates ('2026-W01-1', ten characters like a calendar date) and compact forms, none of which the database CHECK
    (``date(x) IS x``) would store.
    """
    if value in (None, ""):
        return None
    from datetime import date

    text = str(value)
    if not _ISO_DATE.fullmatch(text):
        return _bad(field)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return _bad(field)


def _bad(field: str) -> None:
    raise ValidationError("bad_date", field=field)
