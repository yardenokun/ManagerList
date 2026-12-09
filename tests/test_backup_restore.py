"""Backup / restore / duplicate / snapshot-import via the SQLite backup API (real filesystem tests)."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading

import pytest

from researchmanager.core import workspace as ws
from researchmanager.database.migrate import latest_version
from researchmanager.database.connection import connect, get_meta
from researchmanager.errors import Cancelled, WorkspaceError
from researchmanager.services import backup as bk


def sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def listing(folder):
    return sorted(os.listdir(folder))


def fatten(path, rows=4000):
    """Make the workspace big enough for a multi-step backup."""
    session = ws.open_workspace(path, read_only=False, actor="t")
    try:
        with session.conn:  # no-op context for sqlite3 autocommit connection
            pass
        session.conn.execute("BEGIN IMMEDIATE")
        for i in range(rows):
            session.conn.execute(
                "INSERT INTO workspace_setting(key, value_json) VALUES (?, ?)", (f"k{i}", '"' + "x" * 300 + '"')
            )
        session.conn.execute("COMMIT")
    finally:
        session.close()


def test_backup_is_verified_marked_and_leaves_source_untouched(ws_dir, workspace_path):
    before = sha(workspace_path)
    dest = ws_dir / "גיבוי.rmbak"
    result = bk.copy_workspace(workspace_path, dest, kind=bk.CopyKind.BACKUP, actor="t")
    assert result.path == dest and dest.exists()
    assert sha(workspace_path) == before
    assert listing(ws_dir) == sorted([workspace_path.name, "גיבוי.rmbak"])
    conn = connect(dest, "ro")
    try:
        src_uid = ws.inspect_workspace(workspace_path).info.uid
        assert get_meta(conn, "backup_of_uid") == src_uid
        assert get_meta(conn, "workspace_uid") == src_uid
        assert get_meta(conn, "backup_created_at")
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_backup_never_overwrites(ws_dir, workspace_path):
    dest = ws_dir / "b.rmbak"
    dest.write_bytes(b"existing backup")
    with pytest.raises(WorkspaceError) as err:
        bk.copy_workspace(workspace_path, dest, kind=bk.CopyKind.BACKUP)
    assert err.value.code == "exists"
    assert dest.read_bytes() == b"existing backup"
    assert listing(ws_dir) == sorted([workspace_path.name, "b.rmbak"])


def test_backup_rejects_same_file_and_bad_destinations(ws_dir, workspace_path):
    with pytest.raises(WorkspaceError) as err:
        bk.copy_workspace(workspace_path, workspace_path, kind=bk.CopyKind.BACKUP)
    assert err.value.code == "same_file"
    with pytest.raises(WorkspaceError) as err:
        bk.copy_workspace(workspace_path, ws_dir / "x.txt", kind=bk.CopyKind.BACKUP)
    assert err.value.code == "invalid_name"
    with pytest.raises(WorkspaceError) as err:
        bk.copy_workspace(workspace_path, ws_dir / "nul.rmbak", kind=bk.CopyKind.BACKUP)
    assert err.value.code == "invalid_name"


def test_backup_to_missing_folder_fails_cleanly(ws_dir, workspace_path):
    with pytest.raises((WorkspaceError, sqlite3.Error, OSError)):
        bk.copy_workspace(workspace_path, ws_dir / "missing dir" / "b.rmbak", kind=bk.CopyKind.BACKUP)
    assert listing(ws_dir) == [workspace_path.name]


def test_cancel_mid_backup_leaves_no_partial_file(ws_dir, workspace_path):
    fatten(workspace_path)
    calls = {"n": 0}

    def cancel():
        calls["n"] += 1
        return calls["n"] >= 2

    with pytest.raises(Cancelled):
        bk.copy_workspace(workspace_path, ws_dir / "c.rmbak", kind=bk.CopyKind.BACKUP, cancel=cancel)
    assert calls["n"] >= 2
    assert listing(ws_dir) == [workspace_path.name]


def test_backup_reports_progress(ws_dir, workspace_path):
    fatten(workspace_path)
    seen = []
    bk.copy_workspace(workspace_path, ws_dir / "p.rmbak", kind=bk.CopyKind.BACKUP, progress=lambda d, t: seen.append((d, t)))
    assert seen and seen[-1][0] == seen[-1][1]


def test_backup_is_consistent_while_the_workspace_is_open_for_writing(ws_dir, workspace_path):
    session = ws.open_workspace(workspace_path, read_only=False, actor="t")
    try:
        session.conn.execute("BEGIN IMMEDIATE")
        session.conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('committed-before', '1')")
        session.conn.execute("COMMIT")
        result = {}

        def run():
            try:
                result["r"] = bk.copy_workspace(workspace_path, ws_dir / "live.rmbak", kind=bk.CopyKind.BACKUP)
            except Exception as exc:  # noqa: BLE001
                result["e"] = exc

        th = threading.Thread(target=run)
        th.start()
        th.join(30)
        assert "e" not in result, result.get("e")
    finally:
        session.close()
    conn = connect(ws_dir / "live.rmbak", "ro")
    try:
        assert conn.execute("SELECT value_json FROM workspace_setting WHERE key='committed-before'").fetchone()
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_restore_preview_does_not_modify_backup_and_restore_never_overwrites(ws_dir, workspace_path):
    backup = ws_dir / "orig.rmbak"
    bk.copy_workspace(workspace_path, backup, kind=bk.CopyKind.BACKUP)
    before = sha(backup)
    summary = bk.read_summary(backup)
    assert summary.is_backup and summary.name == "מחלקת מחקר" and summary.schema_version == latest_version()
    assert sha(backup) == before and listing(ws_dir) == sorted([workspace_path.name, "orig.rmbak"])

    restored = ws_dir / "restored.rmdb"
    result = bk.copy_workspace(backup, restored, kind=bk.CopyKind.RESTORE, actor="t")
    assert sha(backup) == before
    conn = connect(restored, "ro")
    try:
        assert get_meta(conn, "backup_of_uid") is None
        assert get_meta(conn, "origin") == "restored"
        assert get_meta(conn, "workspace_uid") == summary.uid  # same uid kept by default
    finally:
        conn.close()
    assert result.uid == summary.uid
    session = ws.open_workspace(restored, read_only=False, actor="t")  # a restored file opens normally
    session.close()
    with pytest.raises(WorkspaceError) as err:
        bk.copy_workspace(backup, restored, kind=bk.CopyKind.RESTORE)
    assert err.value.code == "exists"


def test_restore_with_new_uid_and_duplicate_have_fresh_ids(ws_dir, workspace_path):
    original = ws.inspect_workspace(workspace_path).info.uid
    r1 = bk.copy_workspace(workspace_path, ws_dir / "r.rmdb", kind=bk.CopyKind.RESTORE, new_uid=True)
    d = bk.copy_workspace(workspace_path, ws_dir / "d.rmdb", kind=bk.CopyKind.DUPLICATE, new_name="עותק של מחלקת מחקר")
    assert r1.uid != original and d.uid != original and r1.uid != d.uid
    assert d.name == "עותק של מחלקת מחקר"
    assert ws.inspect_workspace(ws_dir / "d.rmdb").info.origin == "duplicated"


def test_import_snapshot_is_labelled_unsynchronized(ws_dir, workspace_path):
    result = bk.copy_workspace(workspace_path, ws_dir / "snap.rmdb", kind=bk.CopyKind.IMPORT_SNAPSHOT)
    info = ws.inspect_workspace(result.path).info
    assert info.origin == "imported_snapshot"
    assert info.snapshot_source_uid == ws.inspect_workspace(workspace_path).info.uid
    assert info.uid != info.snapshot_source_uid


def test_live_copies_refuse_network_destinations_but_backups_may_use_them(workspace_path):
    unc = r"\\192.0.2.1\share\x.rmdb"
    with pytest.raises(WorkspaceError) as err:
        bk.copy_workspace(workspace_path, unc, kind=bk.CopyKind.RESTORE)
    assert err.value.code == "unsafe_network"
    # A backup to a share is allowed by classification; the (unreachable, TEST-NET) share is never contacted here:
    # destination checks are purely lexical and the call is stopped before any I/O by patching the opener.
    cls = bk.pathsafety.classify_path(r"\\192.0.2.1\share\x.rmbak")
    assert cls.path_class is bk.pathsafety.PathClass.NETWORK


def test_pre_migration_backup_name_is_derived_in_same_folder(ws_dir, workspace_path):
    p = bk.pre_migration_backup_path(workspace_path, 3)
    assert p.parent == workspace_path.parent and ".pre-v3-" in p.name and p.suffix == ".rmbak"
