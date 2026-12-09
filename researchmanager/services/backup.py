"""Workspace copies via the SQLite online-backup API: backup, restore, duplicate, snapshot import.

Rules:
* The source is read through a fresh read-only connection (never a raw copy of a live file).
* The destination never pre-exists and is never overwritten: data is written to
  ``<dest>.partial-<id>`` in the destination folder, verified, then renamed into place
  (``os.rename`` fails if the target exists on Windows).
* Any failure removes only our own partial file.
* Functions are Qt-free and safe to run in a worker thread. They never touch the session connection.
"""

from __future__ import annotations

import contextlib
import enum
import os
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from researchmanager import BACKUP_EXT
from researchmanager.core.audit import audit, utc_now
from researchmanager.core.audit import new_uid as make_uid
from researchmanager.database.connection import (
    connect,
    delete_meta,
    get_meta,
    is_our_application,
    probe_header,
    set_meta,
    tx,
)
from researchmanager.database.migrate import current_version, integrity_check
from researchmanager.errors import Cancelled, RMError, WorkspaceError
from researchmanager.services import pathsafety

ProgressFn = Callable[[int, int], None]  # (pages_done, pages_total)
CancelFn = Callable[[], bool]

_BACKUP_MARKERS = ("backup_of_uid", "backup_created_at", "backup_source_name")


class CopyKind(enum.Enum):
    BACKUP = "backup"
    PRE_MIGRATION = "pre_migration"
    RESTORE = "restore"
    DUPLICATE = "duplicate"
    IMPORT_SNAPSHOT = "import_snapshot"

    @property
    def produces_live_workspace(self) -> bool:
        return self in (CopyKind.RESTORE, CopyKind.DUPLICATE, CopyKind.IMPORT_SNAPSHOT)


@dataclass(frozen=True)
class Summary:
    path: str
    name: str
    uid: str
    created_at: str
    schema_version: int
    size: int
    is_backup: bool
    origin: str


@dataclass(frozen=True)
class CopyResult:
    path: Path
    uid: str
    name: str
    size: int
    schema_version: int


def default_backup_name(workspace_name: str, now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    stem = pathsafety.safe_file_stem(workspace_name)
    return f"{stem} - {stamp}{BACKUP_EXT}"


def pre_migration_backup_path(db_path: str | Path, from_version: int, now: datetime | None = None) -> Path:
    """Where the verified pre-migration backup goes: beside the workspace, one name per second.

    The stamp has a one-second resolution, so a retry in the same second (a double click, an automatic retry after
    a failed migration) would compute the name of the backup the first attempt already wrote, and ``copy_workspace``
    refuses to overwrite. On a collision ``-2``, ``-3`` ... is appended: an existing backup is never replaced and a
    retry is never blocked by it.
    """
    p = Path(db_path)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = f"{p.stem}.pre-v{from_version}-{stamp}"
    candidate = p.with_name(base + BACKUP_EXT)
    number = 2
    while os.path.lexists(candidate):
        candidate = p.with_name(f"{base}-{number}{BACKUP_EXT}")
        number += 1
    return candidate


def read_summary(path: str | Path) -> Summary:
    """Open a workspace/backup read-only and summarize it (used for the restore preview)."""
    p = Path(path)
    try:
        header = probe_header(p)
    except FileNotFoundError as exc:
        raise WorkspaceError("not_found") from exc
    except PermissionError as exc:
        raise WorkspaceError("access_denied") from exc
    except IsADirectoryError as exc:
        raise WorkspaceError("not_a_file") from exc
    except OSError as exc:
        raise WorkspaceError("io", detail=str(exc)) from exc
    if not header.is_sqlite:
        raise WorkspaceError("not_backup")
    if not is_our_application(header):
        raise WorkspaceError("foreign")
    conn = connect(p, "ro")
    try:
        uid = get_meta(conn, "workspace_uid")
        if uid is None:
            raise WorkspaceError("not_backup")
        return Summary(
            path=str(p),
            name=get_meta(conn, "workspace_name", "") or "",
            uid=uid,
            created_at=get_meta(conn, "created_at", "") or "",
            schema_version=current_version(conn),
            size=header.size,
            is_backup=get_meta(conn, "backup_of_uid") is not None,
            origin=get_meta(conn, "origin", "created") or "created",
        )
    except sqlite3.DatabaseError as exc:
        raise WorkspaceError("corrupt", detail=str(exc)) from exc
    finally:
        conn.close()


def _remove_quietly(path: Path) -> None:
    for candidate in (path, Path(str(path) + "-journal")):
        with contextlib.suppress(OSError):
            os.unlink(candidate)


def _check_destination(dest: Path, kind: CopyKind) -> None:
    if dest.suffix.lower() not in (".rmdb", BACKUP_EXT):
        raise WorkspaceError("invalid_name", detail="destination extension")
    problem = pathsafety.name_problem(dest.name)
    if problem:
        raise WorkspaceError("invalid_name", detail=problem)
    classification = pathsafety.classify_path(str(dest))
    allowed = classification.ok
    if not allowed and not kind.produces_live_workspace:
        # A backup file is not a live database: approved network/sync destinations are acceptable.
        allowed = classification.path_class in (pathsafety.PathClass.NETWORK, pathsafety.PathClass.SYNC)
    if not allowed:
        code = classification.error_code or "unsafe_device"
        raise WorkspaceError(code, detail=classification.detail, drive=str(dest)[:1])
    too_long = pathsafety.length_problem(str(dest) + ".partial-00000000")
    if too_long:
        raise WorkspaceError("path_too_long", length=too_long, limit=pathsafety.MAX_PATH_LIMIT)
    if os.path.lexists(dest):
        raise WorkspaceError("exists")


def copy_workspace(
    src: str | Path,
    dest: str | Path,
    *,
    kind: CopyKind,
    new_name: str | None = None,
    new_uid: bool = False,
    actor: str = "",
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
) -> CopyResult:
    src_path, dest_path = Path(src), Path(dest)
    if os.path.normcase(str(src_path)) == os.path.normcase(str(dest_path)):
        raise WorkspaceError("same_file")
    _check_destination(dest_path, kind)
    summary = read_summary(src_path)  # validates the source is ours; read-only

    partial = dest_path.with_name(f"{dest_path.name}.partial-{uuid.uuid4().hex[:8]}")
    src_conn = connect(src_path, "ro")
    dst_conn: sqlite3.Connection | None = None
    try:

        def _cb(_status: int, remaining: int, total: int) -> None:
            if cancel is not None and cancel():
                raise Cancelled()
            if progress is not None:
                progress(total - remaining, total)

        dst_conn = sqlite3.connect(str(partial))
        try:
            src_conn.backup(dst_conn, pages=256, progress=_cb)
        except Cancelled:
            raise
        except sqlite3.Error as exc:
            raise RMError("backup_failed", detail=str(exc)) from exc
        dst_conn.close()
        dst_conn = connect(partial, "rw")
        uid, name = _apply_markers(dst_conn, kind, summary, new_name=new_name, new_uid=new_uid, actor=actor)
        if not integrity_check(dst_conn):
            raise RMError("backup_verify_failed")
        version = current_version(dst_conn)
        dst_conn.close()
        dst_conn = None
        try:
            os.rename(partial, dest_path)  # fails if dest exists: never overwrites
        except FileExistsError as exc:
            raise WorkspaceError("exists") from exc
        size = os.path.getsize(dest_path)
        return CopyResult(path=dest_path, uid=uid, name=name, size=size, schema_version=version)
    except BaseException:
        if dst_conn is not None:
            with contextlib.suppress(sqlite3.Error):
                dst_conn.close()
        _remove_quietly(partial)
        raise
    finally:
        with contextlib.suppress(sqlite3.Error):
            src_conn.close()
        if dst_conn is not None:
            with contextlib.suppress(sqlite3.Error):
                dst_conn.close()


def _apply_markers(
    conn: sqlite3.Connection,
    kind: CopyKind,
    summary: Summary,
    *,
    new_name: str | None,
    new_uid: bool,
    actor: str,
) -> tuple[str, str]:
    """Adjust meta in the *copy* according to the kind of copy. Returns (uid, name)."""
    now = utc_now()
    uid = summary.uid
    name = summary.name
    with tx(conn):
        if kind in (CopyKind.BACKUP, CopyKind.PRE_MIGRATION):
            set_meta(conn, "backup_of_uid", summary.uid)
            set_meta(conn, "backup_created_at", now)
            set_meta(conn, "backup_source_name", summary.name)
        else:
            for key in _BACKUP_MARKERS:
                delete_meta(conn, key)
            if new_uid or kind in (CopyKind.DUPLICATE, CopyKind.IMPORT_SNAPSHOT):
                uid = make_uid()
                set_meta(conn, "workspace_uid", uid)
            if new_name:
                name = new_name
                set_meta(conn, "workspace_name", name)
            origin = {
                CopyKind.RESTORE: "restored",
                CopyKind.DUPLICATE: "duplicated",
                CopyKind.IMPORT_SNAPSHOT: "imported_snapshot",
            }[kind]
            set_meta(conn, "origin", origin)
            if kind is CopyKind.IMPORT_SNAPSHOT:
                set_meta(conn, "snapshot_source_uid", summary.uid)
            if kind is CopyKind.DUPLICATE:
                delete_meta(conn, "archived_at")
            audit(
                conn,
                actor=actor or "system",
                entity_kind="workspace",
                entity_id=None,
                operation="workspace_created",
                changes={"origin": (None, origin), "source_uid": (None, summary.uid)},
            )
    return uid, name
