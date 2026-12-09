"""Workspace lifecycle: inspect, create, open (read-write / read-only), migrate, close.

Qt-free. Functions that touch the disk are meant to run in an I/O worker thread, and only after the user
explicitly chose the path (Create / Open / Import / Restore). Nothing here is ever called for remembered
(recent) paths at launcher startup.

Guarantees:
* Opening never creates a database and never replaces one (``mode=ro`` / ``mode=rw``, never ``rwc``).
* Creating never overwrites: the database is built in a temporary file and renamed into place.
* Read-only sessions perform no writes of any kind (no lock file, migration, backup, audit or reminder).
* A migration is preceded by a verified full backup; without the backup there is no migration.
"""

from __future__ import annotations

import contextlib
import enum
import os
import sqlite3
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from researchmanager import (
    APP_ID,
    WORKSPACE_EXT,
    WORKSPACE_FORMAT,
    WORKSPACE_FORMAT_VERSION,
    __version__,
)
from researchmanager.core.audit import audit, new_uid, utc_now
from researchmanager.database.connection import (
    connect,
    get_meta,
    probe_header,
    set_meta,
    tx,
)
from researchmanager.database.migrate import (
    current_version,
    expected_fingerprint,
    fingerprint,
    integrity_check,
    latest_version,
    migrate,
)
from researchmanager.errors import ReadOnlyWorkspace, WorkspaceError
from researchmanager.services import pathsafety
from researchmanager.services.backup import CopyKind, copy_workspace, pre_migration_backup_path
from researchmanager.services.lock import LockHeld, LockUnavailable, WorkspaceLock, peek_lock

_ASSERT_THREAD = os.environ.get("RM_ASSERT_THREAD") == "1"


class Verdict(enum.Enum):
    OK = "ok"
    NEEDS_MIGRATION = "needs_migration"
    NEWER_RO_ONLY = "newer_ro_only"
    HOT_JOURNAL = "hot_journal"


@dataclass(frozen=True)
class WorkspaceInfo:
    uid: str
    name: str
    created_at: str
    origin: str
    schema_version: int
    archived: bool
    is_demo: bool
    snapshot_source_uid: str | None = None


@dataclass(frozen=True)
class Inspection:
    path: Path
    verdict: Verdict
    info: WorkspaceInfo | None
    latest_version: int
    locked: bool
    warnings: tuple[str, ...] = ()

    @property
    def must_be_read_only(self) -> bool:
        return self.verdict is Verdict.NEWER_RO_ONLY


# --------------------------------------------------------------------------- inspection


def _classify_or_raise(path: Path) -> pathsafety.Classification:
    classification = pathsafety.classify_path(str(path))
    if not classification.ok:
        raise WorkspaceError(
            classification.error_code or "unsafe_device",
            detail=classification.detail,
            drive=str(path)[:1],
        )
    # Explicit-open-only checks: a junction/symlink may point at a network or synced location.
    escaped = pathsafety.real_path_checks_after_explicit_open(str(path))
    if escaped is not None:
        raise WorkspaceError(escaped.error_code or "unsafe_device", detail="resolved " + escaped.detail)
    return classification


def _read_header(path: Path):
    try:
        return probe_header(path)
    except FileNotFoundError as exc:
        raise WorkspaceError("not_found") from exc
    except NotADirectoryError as exc:
        raise WorkspaceError("not_found") from exc
    except IsADirectoryError as exc:
        raise WorkspaceError("not_a_file") from exc
    except PermissionError as exc:
        raise WorkspaceError("access_denied") from exc
    except OSError as exc:
        raise WorkspaceError("io", detail=str(exc)) from exc


def _journal_pending(path: Path) -> bool:
    journal = str(path) + "-journal"
    try:
        return os.stat(journal).st_size > 0
    except OSError:
        return False


def _info_from_conn(conn: sqlite3.Connection, schema_version: int) -> WorkspaceInfo:
    return WorkspaceInfo(
        uid=get_meta(conn, "workspace_uid", "") or "",
        name=get_meta(conn, "workspace_name", "") or "",
        created_at=get_meta(conn, "created_at", "") or "",
        origin=get_meta(conn, "origin", "created") or "created",
        schema_version=schema_version,
        archived=get_meta(conn, "archived_at") is not None,
        is_demo=get_meta(conn, "is_demo", "0") == "1",
        snapshot_source_uid=get_meta(conn, "snapshot_source_uid"),
    )


def _validate_connection(conn: sqlite3.Connection) -> tuple[WorkspaceInfo, Verdict]:
    """Validate format, schema fingerprint and integrity on an open connection."""
    latest = latest_version()
    try:
        has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if has_meta is None:
            raise WorkspaceError("foreign")
        if get_meta(conn, "format") != WORKSPACE_FORMAT:
            raise WorkspaceError("foreign")
        try:
            format_version = int(get_meta(conn, "format_version", "0") or 0)
        except ValueError as exc:
            raise WorkspaceError("schema_mismatch") from exc
        schema = current_version(conn)
        if format_version > WORKSPACE_FORMAT_VERSION:
            raise WorkspaceError("newer_schema", found=schema, supported=latest)
        if schema > latest:
            try:
                compat = int(get_meta(conn, "read_compat_version", "999999") or 999999)
            except ValueError:
                compat = 999999
            if compat > latest:
                raise WorkspaceError("newer_schema", found=schema, supported=latest)
            verdict = Verdict.NEWER_RO_ONLY
        else:
            if schema < 1 or fingerprint(conn) != expected_fingerprint(schema):
                raise WorkspaceError("schema_mismatch")
            verdict = Verdict.NEEDS_MIGRATION if schema < latest else Verdict.OK
        if not integrity_check(conn, quick=True):
            raise WorkspaceError("corrupt")
        if not get_meta(conn, "workspace_uid"):
            raise WorkspaceError("schema_mismatch")
        return _info_from_conn(conn, schema), verdict
    except sqlite3.DatabaseError as exc:
        text = str(exc).lower()
        if "not a database" in text:
            raise WorkspaceError("not_sqlite", detail=str(exc)) from exc
        raise WorkspaceError("corrupt", detail=str(exc)) from exc


def inspect_workspace(path: str | Path) -> Inspection:
    """Validate a workspace file without modifying anything (no lock file, no writes, no migration)."""
    p = Path(path)
    classification = _classify_or_raise(p)
    warnings: list[str] = []
    if classification.path_class is pathsafety.PathClass.REMOVABLE:
        warnings.append("removable")
    header = _read_header(p)
    if not header.is_sqlite:
        raise WorkspaceError("not_sqlite")
    if header.application_id != APP_ID:
        raise WorkspaceError("foreign")
    if header.wal:
        raise WorkspaceError("schema_mismatch", detail="unexpected WAL mode")
    locked = peek_lock(p) == "held"
    if _journal_pending(p) and not locked:
        return Inspection(p, Verdict.HOT_JOURNAL, None, latest_version(), locked, tuple(warnings))
    try:
        conn = connect(p, "ro")
    except sqlite3.DatabaseError as exc:
        raise WorkspaceError("corrupt", detail=str(exc)) from exc
    try:
        info, verdict = _validate_connection(conn)
    finally:
        conn.close()
    return Inspection(p, verdict, info, latest_version(), locked, tuple(warnings))


# --------------------------------------------------------------------------- session


class WorkspaceSession:
    """An open workspace. ``conn`` must be used only from the thread that adopted the session."""

    def __init__(
        self,
        path: Path,
        info: WorkspaceInfo,
        conn: sqlite3.Connection,
        *,
        read_only: bool,
        actor: str,
        lock: WorkspaceLock | None,
        epoch: int = 0,
    ) -> None:
        self.path = path
        self.info = info
        self.read_only = read_only
        self.actor = actor
        self.epoch = epoch
        self._conn: sqlite3.Connection | None = conn
        self._lock = lock
        self._owner = threading.get_ident()

    def adopt_thread(self) -> None:
        """Declare the current thread the owner of the connection (hand-off from an I/O worker)."""
        self._owner = threading.get_ident()

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("workspace session is closed")
        if _ASSERT_THREAD and threading.get_ident() != self._owner:
            raise RuntimeError("workspace connection used from a foreign thread")
        return self._conn

    @property
    def closed(self) -> bool:
        return self._conn is None

    def require_writable(self) -> None:
        if self.read_only:
            raise ReadOnlyWorkspace()

    def record(
        self,
        entity_kind: str,
        entity_id: int | None,
        operation: str,
        changes: dict[str, tuple[object, object]] | None = None,
        reason: str | None = None,
    ) -> None:
        self.require_writable()
        audit(
            self.conn,
            actor=self.actor,
            entity_kind=entity_kind,
            entity_id=entity_id,
            operation=operation,
            changes=changes,
            reason=reason,
        )

    def refresh_info(self) -> WorkspaceInfo:
        self.info = _info_from_conn(self.conn, current_version(self.conn))
        return self.info

    def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
        lock, self._lock = self._lock, None
        if lock is not None:
            lock.release()


# --------------------------------------------------------------------------- open


def planned_migration_backup(path: str | Path, inspection: Inspection) -> Path:
    version = inspection.info.schema_version if inspection.info else 0
    return pre_migration_backup_path(path, version)


def open_workspace(
    path: str | Path,
    *,
    read_only: bool,
    actor: str,
    allow_migration: bool = False,
    epoch: int = 0,
    progress: Callable[[int, int], None] | None = None,
) -> WorkspaceSession:
    """Open an existing workspace. Never creates or replaces a database.

    Raises WorkspaceError with codes such as ``locked``, ``dir_not_writable``, ``needs_migration``,
    ``hot_journal``; the UI maps them to Hebrew choices (for example "open read-only instead").
    """
    p = Path(path)
    inspection = inspect_workspace(p)
    if inspection.must_be_read_only:
        read_only = True

    if read_only:
        if inspection.verdict is Verdict.HOT_JOURNAL:
            raise WorkspaceError("hot_journal")
        try:
            conn = connect(p, "ro", check_same_thread=False)
        except sqlite3.DatabaseError as exc:
            raise WorkspaceError("corrupt", detail=str(exc)) from exc
        try:
            info, _ = _validate_connection(conn)
        except BaseException:
            conn.close()
            raise
        return WorkspaceSession(p, info, conn, read_only=True, actor=actor, lock=None, epoch=epoch)

    lock = WorkspaceLock(p)
    try:
        lock.acquire()
    except LockHeld as exc:
        raise WorkspaceError("locked") from exc
    except LockUnavailable as exc:
        raise WorkspaceError("dir_not_writable", detail=str(exc)) from exc
    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = connect(p, "rw", check_same_thread=False)
            conn.execute("BEGIN IMMEDIATE")  # write probe: takes the reserved lock, writes nothing
            conn.execute("ROLLBACK")
        except sqlite3.OperationalError as exc:
            text = str(exc).lower()
            if "readonly" in text or "read-only" in text or "unable to open" in text:
                raise WorkspaceError("dir_not_writable", detail=str(exc)) from exc
            if "locked" in text or "busy" in text:
                raise WorkspaceError("locked", detail=str(exc)) from exc
            raise WorkspaceError("corrupt", detail=str(exc)) from exc
        info, verdict = _validate_connection(conn)  # also resolves a hot journal on first access
        if verdict is Verdict.NEWER_RO_ONLY:
            raise WorkspaceError("newer_schema", found=info.schema_version, supported=latest_version())
        if verdict is Verdict.NEEDS_MIGRATION:
            if not allow_migration:
                raise WorkspaceError("needs_migration")
            info = _migrate_with_backup(p, conn, info, actor=actor, progress=progress)
        return WorkspaceSession(p, info, conn, read_only=False, actor=actor, lock=lock, epoch=epoch)
    except BaseException:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
        lock.release()
        raise


def _migrate_with_backup(
    path: Path,
    conn: sqlite3.Connection,
    info: WorkspaceInfo,
    *,
    actor: str,
    progress: Callable[[int, int], None] | None,
) -> WorkspaceInfo:
    from_version = info.schema_version
    backup_path = pre_migration_backup_path(path, from_version)
    copy_workspace(path, backup_path, kind=CopyKind.PRE_MIGRATION, actor=actor, progress=progress)

    def seed_and_record(c: sqlite3.Connection, applied: list[int]) -> None:
        """Runs inside migrate()'s own transaction: the default configuration and the audit row are committed
        together with the schema change or not at all (a failing seed rolls the upgrade back, so the next open
        migrates and seeds again instead of leaving a migrated workspace that never got its defaults)."""
        from researchmanager.core.seed import apply_defaults

        apply_defaults(c)  # idempotent: gives pre-existing workspaces the default configuration once
        audit(
            c,
            actor=actor,
            entity_kind="workspace",
            entity_id=None,
            operation="workspace_migrated",
            changes={"schema_version": (from_version, applied[-1] if applied else from_version)},
            reason=backup_path.name,
        )

    try:
        migrate(conn, finalize=seed_and_record)
        if not integrity_check(conn):
            raise WorkspaceError("migration_failed", detail="integrity check after migration")
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError("migration_failed", detail=str(exc)) from exc
    return _info_from_conn(conn, current_version(conn))


# --------------------------------------------------------------------------- create


DEFAULT_SEED = object()  # sentinel: create_workspace(seed=DEFAULT_SEED) applies core.seed.apply_defaults


def default_workspace_file(folder: str | Path, name: str) -> Path:
    return Path(folder) / (pathsafety.safe_file_stem(name) + WORKSPACE_EXT)


def create_workspace(
    path: str | Path,
    name: str,
    *,
    actor: str,
    make_parents: bool = False,
    seed: Callable[[sqlite3.Connection], None] | None | object = DEFAULT_SEED,
) -> WorkspaceInfo:
    """Create a brand-new workspace file. Refuses to touch anything that already exists."""
    final = Path(path)
    if final.suffix.lower() != WORKSPACE_EXT:
        raise WorkspaceError("invalid_name", detail="extension")
    problem = pathsafety.name_problem(final.name)
    if problem:
        raise WorkspaceError("invalid_name", detail=problem)
    if not name.strip():
        raise WorkspaceError("invalid_name", detail="empty workspace name")
    classification = pathsafety.classify_path(str(final))
    if not classification.ok:
        raise WorkspaceError(
            classification.error_code or "unsafe_device",
            detail=classification.detail,
            drive=str(final)[:1],
        )
    too_long = pathsafety.length_problem(str(final) + ".creating-00000000")
    if too_long:
        raise WorkspaceError("path_too_long", length=too_long, limit=pathsafety.MAX_PATH_LIMIT)
    if os.path.lexists(final):
        raise WorkspaceError("exists")
    parent = final.parent
    if make_parents:
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except PermissionError as exc:
            raise WorkspaceError("access_denied") from exc
        except OSError as exc:
            raise WorkspaceError("io", detail=str(exc)) from exc
    elif not parent.is_dir():
        raise WorkspaceError("not_found")

    tmp = parent / f"{final.name}.creating-{uuid.uuid4().hex[:8]}"
    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = connect(tmp, "rwc")
        except sqlite3.OperationalError as exc:
            raise WorkspaceError("access_denied", detail=str(exc)) from exc
        conn.execute(f"PRAGMA application_id={APP_ID}")
        migrate(conn)
        uid = new_uid()
        now = utc_now()
        with tx(conn):
            for key, value in (
                ("format", WORKSPACE_FORMAT),
                ("format_version", str(WORKSPACE_FORMAT_VERSION)),
                ("workspace_uid", uid),
                ("workspace_name", name.strip()),
                ("created_at", now),
                ("created_app_version", __version__),
                ("read_compat_version", "1"),
                ("origin", "created"),
                ("is_demo", "0"),
            ):
                set_meta(conn, key, value)
            if seed is DEFAULT_SEED:
                from researchmanager.core.seed import apply_defaults

                apply_defaults(conn)
            elif seed is not None:
                seed(conn)  # type: ignore[operator]
            audit(
                conn,
                actor=actor,
                entity_kind="workspace",
                entity_id=None,
                operation="workspace_created",
                changes={"name": (None, name.strip())},
            )
        if not integrity_check(conn):
            raise WorkspaceError("corrupt", detail="integrity check on new workspace")
        info = _info_from_conn(conn, current_version(conn))
        conn.close()
        conn = None
        try:
            os.rename(tmp, final)  # fails if the target appeared meanwhile: never overwrites
        except FileExistsError as exc:
            raise WorkspaceError("exists") from exc
        except PermissionError as exc:
            raise WorkspaceError("access_denied", detail=str(exc)) from exc
        return info
    except sqlite3.Error as exc:
        raise WorkspaceError("io", detail=str(exc)) from exc
    finally:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
        for leftover in (tmp, Path(str(tmp) + "-journal")):
            with contextlib.suppress(OSError):
                if os.path.lexists(leftover):
                    os.unlink(leftover)


# --------------------------------------------------------------------------- misc operations


def set_archived(session: WorkspaceSession, archived: bool) -> None:
    session.require_writable()
    with tx(session.conn):
        if archived:
            set_meta(session.conn, "archived_at", utc_now())
        else:
            session.conn.execute("DELETE FROM meta WHERE key = 'archived_at'")
        session.record("workspace", None, "workspace_archived" if archived else "workspace_unarchived")
    session.refresh_info()


def record_backup(session: WorkspaceSession, backup_name: str) -> None:
    """Audit a completed backup in the live workspace (writable sessions only)."""
    if session.read_only:
        return
    with tx(session.conn):
        session.record("workspace", None, "backup_created", reason=backup_name)


def recent_activity(session: WorkspaceSession, limit: int = 10) -> list[sqlite3.Row]:
    return session.conn.execute(
        "SELECT occurred_at, actor_label, entity_kind, operation, reason FROM audit_log ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
