"""Append-only audit log writer.

The actor label is a local, user-editable label. It is NOT authentication and the log is NOT tamper-proof.
Keep ``changes`` minimal: no more sensitive content than the change itself.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_uid() -> str:
    return uuid.uuid4().hex


def audit(
    conn: sqlite3.Connection,
    *,
    actor: str,
    entity_kind: str,
    entity_id: int | None,
    operation: str,
    changes: dict[str, tuple[object, object]] | None = None,
    reason: str | None = None,
    batch_uid: str | None = None,
) -> int:
    """Insert an audit row. Must be called inside the caller's transaction."""
    payload = None
    if changes:
        payload = json.dumps({k: [v[0], v[1]] for k, v in changes.items()}, ensure_ascii=False)
    cur = conn.execute(
        "INSERT INTO audit_log(occurred_at, actor_label, entity_kind, entity_id, operation, changes_json, reason, batch_uid) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (utc_now(), actor, entity_kind, entity_id, operation, payload, reason, batch_uid),
    )
    return int(cur.lastrowid or 0)
