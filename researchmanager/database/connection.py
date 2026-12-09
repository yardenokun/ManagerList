"""SQLite connection helpers.

* Connections always use ``autocommit=True`` (Python 3.12) with explicit transactions via ``tx()``.
* Paths are converted to proper ``file:`` URIs (percent-encoded), because Hebrew, ``#``, ``?`` and ``%``
  would otherwise break SQLite URI parsing.
* Read-only connections use ``mode=ro`` plus ``query_only``. They never create, migrate or write.
* Read-write connections use ``mode=rw``: opening never creates a missing database.
  ``mode=rwc`` is used only by the workspace creator on a fresh temporary file.
* **Every** application connection (``connect`` in every mode, ``memory_connection``) sets
  ``PRAGMA recursive_triggers=ON``. SQLite fires the DELETE triggers of rows removed by an ``INSERT OR REPLACE`` /
  ``REPLACE`` conflict only when that pragma is on; with the default (OFF) a REPLACE silently rewrites rows that the
  append-only history tables, the workflow-version lock and the field-definition immutability protect with
  BEFORE DELETE / BEFORE UPDATE triggers. The schema does not rely on the pragma alone: the append-only and locked
  tables (audit_log, histories, published versions and their children) also carry a BEFORE INSERT trigger that
  refuses an insert whose id/uid already exists (see m0002/m0003), so a connection opened by another tool with the
  default pragma cannot rewrite them either. MUTABLE rows (task, project, field_definition, field_choice,
  workflow_instance) keep only an explicit-id guard, because a trigger cannot tell REPLACE from the idempotent
  ``INSERT OR IGNORE`` / upsert; for them the pragma (and ``foreign_keys=ON``) is the defence, which is one more
  reason every application connection that can write turns both on (``tests/test_schema_hardening_limits.py``).
  ``tests/test_db_foundation.py`` proves that every connection path sets the pragma.
"""

from __future__ import annotations

import contextlib
import itertools
import sqlite3
import struct
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from researchmanager import APP_ID

SQLITE_MAGIC = b"SQLite format 3\x00"
_savepoint_counter = itertools.count(1)

_FINAL_LETTERS = str.maketrans({"ך": "כ", "ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ"})


def rm_norm(value: str | None) -> str | None:
    """Normalize text for searching: strip niqqud/diacritics, fold Hebrew final letters, casefold."""
    if value is None:
        return None
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.translate(_FINAL_LETTERS).casefold()


def file_uri(path: str | Path, mode: str) -> str:
    if mode not in ("ro", "rw", "rwc"):
        raise ValueError(mode)
    return Path(path).absolute().as_uri() + f"?mode={mode}"


def connect(path: str | Path, mode: str = "rw", *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open a workspace database. ``mode='ro'`` never writes; ``'rw'`` never creates."""
    conn = sqlite3.connect(
        file_uri(path, mode),
        uri=True,
        autocommit=True,
        check_same_thread=check_same_thread,
        timeout=3.0,
    )
    conn.row_factory = sqlite3.Row
    conn.create_function("rm_norm", 1, rm_norm, deterministic=True)
    conn.execute("PRAGMA trusted_schema=OFF")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA recursive_triggers=ON")  # DELETE triggers must fire for rows removed by REPLACE
    if mode == "ro":
        conn.execute("PRAGMA query_only=ON")
    else:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("PRAGMA synchronous=FULL")
    return conn


def memory_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", autocommit=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA recursive_triggers=ON")
    conn.create_function("rm_norm", 1, rm_norm, deterministic=True)
    return conn


@contextlib.contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Transaction scope: BEGIN IMMEDIATE at top level, SAVEPOINT when nested."""
    if conn.in_transaction:
        name = f"sp{next(_savepoint_counter)}"
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield conn
        except BaseException:
            conn.execute(f"ROLLBACK TO {name}")
            conn.execute(f"RELEASE {name}")
            raise
        conn.execute(f"RELEASE {name}")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


@dataclass(frozen=True)
class HeaderInfo:
    size: int
    is_sqlite: bool
    page_size: int = 0
    wal: bool = False
    user_version: int = 0
    application_id: int = 0


def probe_header(path: str | Path) -> HeaderInfo:
    """Read the first 100 bytes of an explicitly selected file (no SQLite involved).

    Raises FileNotFoundError / PermissionError / IsADirectoryError as the OS reports them.
    """
    with open(path, "rb") as fh:
        head = fh.read(100)
        fh.seek(0, 2)
        size = fh.tell()
    if len(head) < 100 or not head.startswith(SQLITE_MAGIC):
        return HeaderInfo(size=size, is_sqlite=False)
    page_size = struct.unpack(">H", head[16:18])[0]
    if page_size == 1:
        page_size = 65536
    wal = head[18] == 2 or head[19] == 2
    user_version = struct.unpack(">I", head[60:64])[0]
    application_id = struct.unpack(">I", head[68:72])[0]
    return HeaderInfo(
        size=size,
        is_sqlite=True,
        page_size=page_size,
        wal=wal,
        user_version=user_version,
        application_id=application_id,
    )


def is_our_application(header: HeaderInfo) -> bool:
    return header.is_sqlite and header.application_id == APP_ID


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def delete_meta(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM meta WHERE key = ?", (key,))
