"""Workspace create / open / validation. All tests are real-filesystem (real-windows) tests on temp folders."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
import textwrap

import pytest

from researchmanager import APP_ID
from researchmanager.core import workspace as ws
from researchmanager.database.connection import connect, get_meta
from researchmanager.database.migrate import expected_fingerprint, fingerprint, latest_version
from researchmanager.errors import ReadOnlyWorkspace, WorkspaceError


def sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def listing(folder) -> list[str]:
    return sorted(os.listdir(folder))


# ------------------------------------------------------------------------------------ create


def test_create_stamps_format_and_schema(workspace_path):
    conn = sqlite3.connect(str(workspace_path))
    try:
        assert conn.execute("PRAGMA application_id").fetchone()[0] == APP_ID
        assert conn.execute("PRAGMA user_version").fetchone()[0] == latest_version()
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        conn.close()
    rw = connect(workspace_path, "ro")
    try:
        assert get_meta(rw, "format") == "ResearchManager.Workspace"
        assert get_meta(rw, "workspace_name") == "מחלקת מחקר"
        assert len(get_meta(rw, "workspace_uid")) == 32
        assert fingerprint(rw) == expected_fingerprint(latest_version())
    finally:
        rw.close()


def test_create_leaves_no_temp_files(ws_dir, workspace_path):
    assert listing(ws_dir) == [workspace_path.name]


def test_create_refuses_existing_file_and_leaves_it_untouched(ws_dir, workspace_path):
    before = sha(workspace_path)
    with pytest.raises(WorkspaceError) as err:
        ws.create_workspace(workspace_path, "אחר", actor="t")
    assert err.value.code == "exists"
    assert sha(workspace_path) == before
    assert listing(ws_dir) == [workspace_path.name]


def test_create_refuses_foreign_file_with_same_name(ws_dir):
    target = ws_dir / "mine.rmdb"
    target.write_bytes(b"precious unrelated data")
    with pytest.raises(WorkspaceError) as err:
        ws.create_workspace(target, "x", actor="t")
    assert err.value.code == "exists"
    assert target.read_bytes() == b"precious unrelated data"


def test_create_rejects_bad_names_and_relative_paths(ws_dir):
    for bad in ("CON.rmdb", "a<b.rmdb", "com1.rmdb", "aux.rmdb"):
        with pytest.raises(WorkspaceError):
            ws.create_workspace(ws_dir / bad, "x", actor="t")
    with pytest.raises(WorkspaceError) as err:
        ws.create_workspace(ws_dir / "x.sqlite", "x", actor="t")
    assert err.value.code == "invalid_name"
    with pytest.raises(WorkspaceError) as err:
        ws.create_workspace("relative.rmdb", "x", actor="t")
    assert err.value.code == "relative_path"


def test_create_rejects_unc_and_does_not_touch_it():
    with pytest.raises(WorkspaceError) as err:
        ws.create_workspace(r"\\192.0.2.1\share\ws.rmdb", "x", actor="t")
    assert err.value.code == "unsafe_network"


def test_create_missing_parent_needs_explicit_permission(ws_dir):
    target = ws_dir / "new folder" / "ws.rmdb"
    with pytest.raises(WorkspaceError) as err:
        ws.create_workspace(target, "x", actor="t")
    assert err.value.code == "not_found"
    assert not (ws_dir / "new folder").exists()
    ws.create_workspace(target, "x", actor="t", make_parents=True)
    assert target.exists()


def test_failed_create_cleans_up_only_its_own_temp(ws_dir):
    def boom(conn):
        raise RuntimeError("seed failed")

    with pytest.raises(RuntimeError):
        ws.create_workspace(ws_dir / "x.rmdb", "x", actor="t", seed=boom)
    assert listing(ws_dir) == []


# ------------------------------------------------------------------------------------ inspect / open


def test_open_missing_path_never_creates_it(ws_dir):
    missing = ws_dir / "nope.rmdb"
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(missing, read_only=False, actor="t")
    assert err.value.code == "not_found"
    with pytest.raises(WorkspaceError):
        ws.open_workspace(missing, read_only=True, actor="t")
    assert listing(ws_dir) == []


def test_open_directory_is_rejected(ws_dir):
    with pytest.raises(WorkspaceError) as err:
        ws.inspect_workspace(ws_dir)
    assert err.value.code in ("not_a_file", "access_denied")


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"", "not_sqlite"),
        (b"just some text, not a database at all\n" * 10, "not_sqlite"),
        (b"SQLite format 3\x00" + b"\x00" * 200, "foreign"),
    ],
)
def test_open_rejects_non_workspaces_without_modifying(ws_dir, content, code):
    f = ws_dir / "other.rmdb"
    f.write_bytes(content)
    before = sha(f)
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(f, read_only=False, actor="t")
    assert err.value.code == code
    assert sha(f) == before
    assert listing(ws_dir) == ["other.rmdb"]


def test_open_rejects_foreign_sqlite_database(ws_dir):
    f = ws_dir / "foreign.rmdb"
    c = sqlite3.connect(str(f))
    c.execute("CREATE TABLE t(a)")
    c.commit()
    c.close()
    before = sha(f)
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(f, read_only=False, actor="t")
    assert err.value.code == "foreign"
    assert sha(f) == before


def test_open_rejects_our_app_id_with_foreign_content(ws_dir):
    f = ws_dir / "impostor.rmdb"
    c = sqlite3.connect(str(f))
    c.execute(f"PRAGMA application_id={APP_ID}")
    c.execute("CREATE TABLE t(a)")
    c.commit()
    c.close()
    before = sha(f)
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(f, read_only=False, actor="t")
    assert err.value.code == "foreign"
    assert sha(f) == before


def test_open_rejects_tampered_schema(workspace_path):
    c = sqlite3.connect(str(workspace_path))
    c.execute("CREATE TRIGGER sneaky AFTER INSERT ON meta BEGIN SELECT 1; END")
    c.commit()
    c.close()
    before = sha(workspace_path)
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(workspace_path, read_only=False, actor="t")
    assert err.value.code == "schema_mismatch"
    assert sha(workspace_path) == before


def test_open_rejects_corrupt_pages(workspace_path):
    data = bytearray(workspace_path.read_bytes())
    # Destroy a page after the header page but keep the header intact.
    for i in range(4096 + 100, min(len(data), 4096 * 3)):
        data[i] = 0xFF
    workspace_path.write_bytes(bytes(data))
    before = sha(workspace_path)
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(workspace_path, read_only=True, actor="t")
    assert err.value.code in ("corrupt", "schema_mismatch", "not_sqlite", "foreign")
    assert sha(workspace_path) == before


def test_newer_schema_without_compat_is_refused(workspace_path):
    c = sqlite3.connect(str(workspace_path))
    c.execute(f"PRAGMA user_version={latest_version() + 5}")
    c.execute("UPDATE meta SET value='999' WHERE key='read_compat_version'")
    c.commit()
    c.close()
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(workspace_path, read_only=True, actor="t")
    assert err.value.code == "newer_schema"


def test_newer_schema_with_compat_opens_read_only_only(workspace_path):
    c = sqlite3.connect(str(workspace_path))
    c.execute(f"PRAGMA user_version={latest_version() + 1}")
    c.commit()
    c.close()
    insp = ws.inspect_workspace(workspace_path)
    assert insp.verdict is ws.Verdict.NEWER_RO_ONLY
    session = ws.open_workspace(workspace_path, read_only=False, actor="t")
    try:
        assert session.read_only  # forced read-only
    finally:
        session.close()


def test_hebrew_and_special_char_paths_round_trip(workspace_path):
    session = ws.open_workspace(workspace_path, read_only=False, actor="tester")
    try:
        assert not session.read_only
        assert session.info.name == "מחלקת מחקר"
    finally:
        session.close()


def test_rw_open_and_close_leaves_only_the_database(ws_dir, workspace_path):
    session = ws.open_workspace(workspace_path, read_only=False, actor="t")
    assert (ws_dir / (workspace_path.name + "-lock")).exists()
    session.close()
    assert listing(ws_dir) == [workspace_path.name]


# ------------------------------------------------------------------------------------ read-only guarantees


def test_read_only_session_changes_nothing_on_disk(ws_dir, workspace_path):
    before_hash = sha(workspace_path)
    before_mtime = os.stat(workspace_path).st_mtime_ns
    before_list = listing(ws_dir)
    session = ws.open_workspace(workspace_path, read_only=True, actor="t")
    try:
        assert session.read_only
        assert ws.recent_activity(session)
        with pytest.raises(ReadOnlyWorkspace):
            session.require_writable()
        with pytest.raises(ReadOnlyWorkspace):
            session.record("workspace", None, "update")
        with pytest.raises(ReadOnlyWorkspace):
            ws.set_archived(session, True)
        with pytest.raises(sqlite3.OperationalError):
            session.conn.execute("INSERT INTO meta(key, value) VALUES('x','y')")
        ws.record_backup(session, "ignored")  # silently does nothing when read-only
        session.conn.execute("SELECT * FROM audit_log").fetchall()
    finally:
        session.close()
    assert sha(workspace_path) == before_hash
    assert os.stat(workspace_path).st_mtime_ns == before_mtime
    assert listing(ws_dir) == before_list


def test_read_only_open_does_not_migrate_old_schema(ws_dir, tmp_path, monkeypatch):
    """An older-schema workspace opened read-only must not be migrated or backed up."""
    from researchmanager.database import migrate as mig
    from researchmanager.database.migrations import m0001_core

    fake_v2 = type("M", (), {"VERSION": 2, "NAME": "x", "SQL": "CREATE TABLE extra(a INTEGER) STRICT;"})
    path = ws_dir / "old.rmdb"
    monkeypatch.setattr(mig, "MIGRATIONS", [m0001_core])  # the app "of the past": only m0001 exists
    mig.expected_fingerprint.cache_clear()
    ws.create_workspace(path, "ישן", actor="t", seed=None)  # created at v1
    monkeypatch.setattr(mig, "MIGRATIONS", [m0001_core, fake_v2])
    mig.expected_fingerprint.cache_clear()
    monkeypatch.setattr(ws, "latest_version", lambda: 2)
    before = sha(path)
    session = ws.open_workspace(path, read_only=True, actor="t")
    try:
        assert session.info.schema_version == 1
    finally:
        session.close()
    assert sha(path) == before
    assert listing(ws_dir) == ["old.rmdb"]
    mig.expected_fingerprint.cache_clear()


# ------------------------------------------------------------------------------------ locking


def test_second_writer_in_process_is_refused_but_reader_allowed(workspace_path):
    first = ws.open_workspace(workspace_path, read_only=False, actor="t")
    try:
        insp = ws.inspect_workspace(workspace_path)
        assert insp.locked
        with pytest.raises(WorkspaceError) as err:
            ws.open_workspace(workspace_path, read_only=False, actor="t")
        assert err.value.code == "locked"
        reader = ws.open_workspace(workspace_path, read_only=True, actor="t")
        reader.close()
    finally:
        first.close()
    again = ws.open_workspace(workspace_path, read_only=False, actor="t")
    again.close()


def test_second_writer_in_other_process_is_refused_and_lock_dies_with_it(workspace_path, tmp_path):
    script = tmp_path / "holder.py"
    script.write_text(
        textwrap.dedent(
            """
            import sys, time
            sys.path.insert(0, sys.argv[2])
            from researchmanager.core import workspace as ws
            s = ws.open_workspace(sys.argv[1], read_only=False, actor="holder")
            print("ready", flush=True)
            time.sleep(60)
            """
        ),
        encoding="utf-8",
    )
    root = str(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    proc = subprocess.Popen(
        [sys.executable, "-I", str(script), str(workspace_path), root],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert proc.stdout.readline().strip() == "ready"
        with pytest.raises(WorkspaceError) as err:
            ws.open_workspace(workspace_path, read_only=False, actor="t")
        assert err.value.code == "locked"
    finally:
        proc.kill()
        proc.wait()
    session = ws.open_workspace(workspace_path, read_only=False, actor="t")  # OS freed the lock
    session.close()


def test_hot_journal_is_reported_and_recovered_by_rw_open(ws_dir, workspace_path):
    # Build a genuinely hot journal: start a write, copy db + journal mid-transaction, then crash-copy.
    conn = sqlite3.connect(str(workspace_path), autocommit=True)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE meta SET value='CHANGED' WHERE key='workspace_name'")
    conn.execute("PRAGMA cache_size=1")
    for i in range(3000):
        conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES (?, '1')", (f"k{i}" + "x" * 200,))
    journal = workspace_path.with_name(workspace_path.name + "-journal")
    assert journal.exists() and journal.stat().st_size > 0
    crashed = ws_dir / "crashed.rmdb"
    crashed.write_bytes(workspace_path.read_bytes())
    (ws_dir / "crashed.rmdb-journal").write_bytes(journal.read_bytes())
    conn.execute("ROLLBACK")
    conn.close()

    insp = ws.inspect_workspace(crashed)
    assert insp.verdict is ws.Verdict.HOT_JOURNAL
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(crashed, read_only=True, actor="t")
    assert err.value.code == "hot_journal"
    session = ws.open_workspace(crashed, read_only=False, actor="t")
    try:
        assert session.info.name == "מחלקת מחקר"  # rolled back to the committed state
    finally:
        session.close()


# ------------------------------------------------------------------------------------ archive / audit


def test_archive_flag_and_audit(workspace_path):
    session = ws.open_workspace(workspace_path, read_only=False, actor="tester")
    try:
        ws.set_archived(session, True)
        assert session.info.archived
        ws.set_archived(session, False)
        assert not session.info.archived
        ops = [r["operation"] for r in ws.recent_activity(session, 10)]
        assert ops[:2] == ["workspace_unarchived", "workspace_archived"]
        assert "workspace_created" in ops
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute("UPDATE audit_log SET reason='tamper'")
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute("DELETE FROM audit_log")
    finally:
        session.close()
