"""Migration runner, schema fingerprinting and integrity checks."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from types import ModuleType

from researchmanager import __version__
from researchmanager.database.connection import memory_connection
from researchmanager.database.migrations import MIGRATIONS
from researchmanager.errors import RMError


def latest_version(migrations: list[ModuleType] | None = None) -> int:
    ms = MIGRATIONS if migrations is None else migrations
    return max((m.VERSION for m in ms), default=0)


def checksum(module: ModuleType) -> str:
    return hashlib.sha256(f"{module.VERSION}:{module.NAME}:{module.SQL}".encode()).hexdigest()


def current_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def migrate(
    conn: sqlite3.Connection,
    *,
    target: int | None = None,
    migrations: list[ModuleType] | None = None,
    app_version: str = __version__,
    finalize: Callable[[sqlite3.Connection, list[int]], None] | None = None,
) -> list[int]:
    """Apply pending migrations in ONE transaction. Returns the applied versions.

    Either all pending migrations apply or none do (DDL is transactional in SQLite).
    Foreign keys are disabled during the migration and verified before commit.

    *finalize* (``finalize(conn, applied_versions)``) runs inside the same transaction after the last migration and
    before the foreign-key check and the COMMIT, and only when something is pending. The caller uses it for work
    that must succeed or fail together with the schema change (seeding the default configuration, the audit row):
    if it raises, the whole upgrade rolls back, the file stays at its old version and the next open retries it. It
    must not begin or commit a transaction of its own.
    """
    ms = sorted(MIGRATIONS if migrations is None else migrations, key=lambda m: m.VERSION)
    versions = [m.VERSION for m in ms]
    if versions != list(range(1, len(ms) + 1)):
        raise RMError("migration_failed", detail=f"non-contiguous migration versions {versions}")
    current = current_version(conn)
    pending = [m for m in ms if m.VERSION > current and (target is None or m.VERSION <= target)]
    if not pending:
        return []
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for module in pending:
                conn.executescript(module.SQL)
                upgrade = getattr(module, "upgrade", None)
                if upgrade is not None:
                    upgrade(conn)
                conn.execute(
                    "INSERT INTO schema_migration(version, name, checksum, applied_at, app_version) VALUES (?,?,?,?,?)",
                    (module.VERSION, module.NAME, checksum(module), _now(), app_version),
                )
            if finalize is not None:
                finalize(conn, [m.VERSION for m in pending])
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RMError("migration_failed", detail=f"foreign key violations: {len(violations)}")
            conn.execute(f"PRAGMA user_version={int(pending[-1].VERSION)}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")
    return [m.VERSION for m in pending]


def fingerprint(conn: sqlite3.Connection) -> str:
    """Structural hash of the schema (tables, indexes, triggers, views) independent of data."""
    rows = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY type, name"
    ).fetchall()
    digest = hashlib.sha256()
    for type_, name, tbl, sql in rows:
        normalized = " ".join(sql.split())
        digest.update(f"{type_}|{name}|{tbl}|{normalized}\n".encode())
    return digest.hexdigest()


@cache
def expected_fingerprint(version: int) -> str:
    """Fingerprint of a pristine schema at *version*, built by migrating an in-memory database."""
    conn = memory_connection()
    try:
        migrate(conn, target=version)
        return fingerprint(conn)
    finally:
        conn.close()


def integrity_check(conn: sqlite3.Connection, *, quick: bool = False) -> bool:
    pragma = "quick_check" if quick else "integrity_check"
    rows = conn.execute(f"PRAGMA {pragma}").fetchall()
    return len(rows) == 1 and rows[0][0] == "ok"
