"""Migration runner proofs on real files: v1 workspace -> latest, rollback on failure, tamper detection.

The v1 workspaces are built exactly like ``tests/test_workspace_create_open.py::test_read_only_open_does_not_migrate_old_schema``
(monkeypatching ``database.migrate.MIGRATIONS`` to ``[m0001_core]`` while creating) and then filled with data, so every
test starts from "an older application's workspace that already contains user data".

Tests whose docstring starts with "Regression guard (was ...)" were failing ``test_BUG_*`` tests that proved a defect
(severity / reproducer in the docstring); the fix is in place and they now pin it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import types
import uuid
from pathlib import Path

import pytest

from researchmanager import APP_ID, __version__
from researchmanager.core import seed as seed_module
from researchmanager.core import workspace as ws
from researchmanager.database import migrate as mig
from researchmanager.database.connection import connect, get_meta, memory_connection, probe_header, set_meta, tx
from researchmanager.database.migrations import m0001_core, m0002_work, m0003_workflow
from researchmanager.errors import RMError, WorkspaceError
from researchmanager.services import backup as backup_service
from researchmanager.services.lock import peek_lock

REAL = list(mig.MIGRATIONS)  # [m0001_core, m0002_work, m0003_workflow]
NOW = "2026-03-01T08:00:00.000000Z"

# SQL that creates objects, fills one, and then fails: nothing of it may survive.
BAD_SQL = (
    "CREATE TABLE half_a (a INTEGER PRIMARY KEY, b TEXT) STRICT;\n"
    "CREATE TABLE half_b (a INTEGER PRIMARY KEY) STRICT;\n"
    "INSERT INTO half_a(a, b) VALUES (1, 'x');\n"
    "INSERT INTO table_that_does_not_exist VALUES (1);\n"
)


def fake(version: int, sql: str, name: str | None = None, upgrade=None):
    module = types.SimpleNamespace(VERSION=version, NAME=name or f"fake{version}", SQL=sql)
    if upgrade is not None:
        module.upgrade = upgrade
    return module


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def listing(folder: Path) -> list[str]:
    return sorted(os.listdir(folder))


def tables(conn) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name")]


def snapshot(source) -> dict[str, list[tuple]]:
    """Every row of every table (order independent). ``source`` is a path or an open connection."""
    owns = not isinstance(source, sqlite3.Connection)
    conn = connect(source, "ro") if owns else source
    try:
        return {t: sorted((tuple(r) for r in conn.execute("SELECT * FROM " + t)), key=repr) for t in tables(conn)}
    finally:
        if owns:
            conn.close()


@pytest.fixture(autouse=True)
def _fingerprint_cache():
    """``expected_fingerprint`` is cached per version: never let a monkeypatched migration list poison other tests."""
    mig.expected_fingerprint.cache_clear()
    yield
    mig.expected_fingerprint.cache_clear()


def _swap_migrations(monkeypatch, modules):
    monkeypatch.setattr(mig, "MIGRATIONS", list(modules))
    mig.expected_fingerprint.cache_clear()


def add_v1_user_data(path: Path) -> None:
    """Settings, meta and an audit trail: everything v1 can hold."""
    conn = connect(path, "rw")
    try:
        with tx(conn):
            set_meta(conn, "custom.note", "הערה בעברית")
            conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('ui.theme', '\"dark\"')")
            conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('ui.columns', ?)",
                         (json.dumps({"tasks": ["כותרת", "יעד"]}, ensure_ascii=False),))
            for i in range(60):
                conn.execute(
                    "INSERT INTO audit_log(occurred_at, actor_label, entity_kind, entity_id, operation, changes_json, reason)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (f"2026-02-{i % 27 + 1:02d}T10:00:00.000000Z", "בודק", "workspace", i, "edited",
                     json.dumps({"name": ["א", f"ב{i}"]}, ensure_ascii=False), "סיבה " + "x" * 200))
    finally:
        conn.close()


@pytest.fixture
def v1(ws_dir, monkeypatch):
    """A populated schema-v1 workspace (application of the past) and the current application restored afterwards."""
    path = ws_dir / "old.rmdb"
    _swap_migrations(monkeypatch, [m0001_core])
    ws.create_workspace(path, "סביבה ישנה", actor="t", seed=None)
    _swap_migrations(monkeypatch, REAL)
    add_v1_user_data(path)
    return types.SimpleNamespace(path=path, dir=ws_dir, sha=sha(path), files=listing(ws_dir), rows=snapshot(path))


def backups_of(folder: Path, version: int) -> list[Path]:
    return sorted(folder.glob(f"*.pre-v{version}-*.rmbak"))


def _one_backup_name_per_second(monkeypatch) -> None:
    """The real name has a one-second resolution; give every attempt its own second so that a retry is not an
    accidental name collision (that collision is its own test: ``test_a_retry_within_one_second_...``)."""
    import itertools
    from datetime import datetime, timedelta

    seconds = itertools.count()
    start = datetime(2026, 3, 1, 12, 0, 0)
    monkeypatch.setattr(
        ws, "pre_migration_backup_path",
        lambda path, version: backup_service.pre_migration_backup_path(
            path, version, now=start + timedelta(seconds=next(seconds))))


# ===================================================================== the v1 fixture is what it claims


def test_the_v1_fixture_is_a_real_populated_v1_workspace(v1):
    assert v1.files == ["old.rmdb"]
    conn = connect(v1.path, "ro")
    try:
        assert mig.current_version(conn) == 1
        assert tables(conn) == ["audit_log", "meta", "schema_migration", "workspace_setting"]
        assert mig.fingerprint(conn) == mig.expected_fingerprint(1)
        assert conn.execute("SELECT count(*) FROM audit_log").fetchone()[0] == 61  # creation entry + 60
    finally:
        conn.close()
    insp = ws.inspect_workspace(v1.path)
    assert insp.verdict is ws.Verdict.NEEDS_MIGRATION and insp.info.schema_version == 1
    assert insp.latest_version == mig.latest_version() >= 3
    assert listing(v1.dir) == v1.files and sha(v1.path) == v1.sha  # inspecting is free of side effects


def test_planned_backup_name_is_beside_the_workspace_and_not_created_by_planning(v1):
    insp = ws.inspect_workspace(v1.path)
    planned = ws.planned_migration_backup(v1.path, insp)
    assert planned.parent == v1.dir and ".pre-v1-" in planned.name and planned.suffix == ".rmbak"
    assert not planned.exists()


# ===================================================================== read-only means zero writes


def test_read_only_open_of_a_v1_workspace_changes_nothing(v1):
    session = ws.open_workspace(v1.path, read_only=True, actor="t")
    try:
        assert session.read_only and session.info.schema_version == 1
        assert session.conn.execute("PRAGMA user_version").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError, match="readonly|read-only"):
            session.conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('x', '1')")
        assert session.conn.execute("SELECT count(*) FROM schema_migration").fetchone()[0] == 1
    finally:
        session.close()
    assert sha(v1.path) == v1.sha
    assert listing(v1.dir) == v1.files  # no backup, no lock file, no journal
    assert backups_of(v1.dir, 1) == []


def test_read_only_session_never_runs_the_migration_even_when_migration_is_requested(v1):
    session = ws.open_workspace(v1.path, read_only=True, actor="t", allow_migration=True)
    session.close()
    assert sha(v1.path) == v1.sha and listing(v1.dir) == v1.files


def test_read_write_open_without_permission_to_migrate_is_refused_and_changes_nothing(v1):
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(v1.path, read_only=False, actor="t")
    assert err.value.code == "needs_migration"
    assert sha(v1.path) == v1.sha
    assert listing(v1.dir) == v1.files
    assert peek_lock(v1.path) == "free"


# ===================================================================== v1 -> latest with a verified backup


@pytest.fixture
def migrated(v1):
    session = ws.open_workspace(v1.path, read_only=False, actor="בודק מערכת", allow_migration=True)
    yield types.SimpleNamespace(session=session, v1=v1)
    session.close()


def test_migration_reaches_the_latest_schema_exactly(migrated):
    conn, latest = migrated.session.conn, mig.latest_version()
    assert migrated.session.info.schema_version == latest
    assert mig.current_version(conn) == latest >= 3
    assert mig.fingerprint(conn) == mig.expected_fingerprint(latest)
    assert mig.integrity_check(conn) and mig.integrity_check(conn, quick=True)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA application_id").fetchone()[0] == APP_ID
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_migration_keeps_every_v1_row(migrated):
    after = snapshot(migrated.session.conn)
    before = migrated.v1.rows
    assert after["meta"] == before["meta"]
    assert after["workspace_setting"] == before["workspace_setting"]
    old_audit = set(before["audit_log"])
    assert old_audit <= set(after["audit_log"]), "an audit row of the v1 workspace was lost or changed"
    assert set(before["schema_migration"]) <= set(after["schema_migration"])


def test_migration_is_audited_and_ledgered(migrated):
    conn, latest = migrated.session.conn, mig.latest_version()
    last = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    assert (last["operation"], last["entity_kind"], last["actor_label"]) == ("workspace_migrated", "workspace", "בודק מערכת")
    assert json.loads(last["changes_json"]) == {"schema_version": [1, latest]}
    backup = backups_of(migrated.v1.dir, 1)[0]
    assert last["reason"] == backup.name
    ledger = conn.execute("SELECT version, name, checksum, app_version FROM schema_migration ORDER BY version").fetchall()
    assert [r["version"] for r in ledger] == list(range(1, latest + 1))
    for row, module in zip(ledger, REAL, strict=True):
        assert (row["name"], row["checksum"]) == (module.NAME, mig.checksum(module))
    assert ledger[-1]["app_version"] == __version__


def test_migrated_workspace_has_the_new_tables_empty_and_enforces_their_constraints(migrated):
    conn = migrated.session.conn
    for table in ("person", "task", "project", "field_definition", "workflow_definition", "stage_instance"):
        assert conn.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        conn.execute("INSERT INTO task(uid,title,title_norm,planned_start,created_at,updated_at) "
                     "VALUES('u','t','t','2026-02-30',?,?)", (NOW, NOW))
    with pytest.raises(sqlite3.IntegrityError, match="audit_append_only"):  # v1 trigger survived the migration
        conn.execute("DELETE FROM audit_log")
    project = conn.execute("INSERT INTO project(uid,name,name_norm,created_at,updated_at) VALUES('p','א','א',?,?)",
                           (NOW, NOW)).lastrowid
    with pytest.raises(sqlite3.IntegrityError, match="project_cycle"):
        conn.execute("UPDATE project SET parent_id = id WHERE id = ?", (project,))


def test_pre_migration_backup_is_complete_verified_and_still_version_1(migrated):
    v1 = migrated.v1
    (backup,) = backups_of(v1.dir, 1)
    summary = backup_service.read_summary(backup)
    assert summary.schema_version == 1 and summary.is_backup
    assert summary.uid == get_meta(migrated.session.conn, "workspace_uid")
    conn = connect(backup, "ro")
    try:
        assert mig.integrity_check(conn)
        assert mig.fingerprint(conn) == mig.expected_fingerprint(1)
        rows = snapshot(conn)
        meta = {k: v for k, v in rows["meta"] if not k.startswith("backup_")}
        assert {"backup_of_uid", "backup_created_at", "backup_source_name"} <= {k for k, _ in rows["meta"]}
    finally:
        conn.close()
    assert sorted(meta.items()) == sorted(v1.rows["meta"])
    assert rows["audit_log"] == v1.rows["audit_log"]  # the backup holds the data exactly as it was before migrating
    assert rows["workspace_setting"] == v1.rows["workspace_setting"]
    assert probe_header(backup).application_id == APP_ID


def test_migration_leaves_exactly_the_database_and_one_backup(migrated):
    migrated.session.close()
    names = listing(migrated.v1.dir)
    assert len(names) == 2 and "old.rmdb" in names, names  # no lock file, partial copy or journal
    assert not [n for n in names if "partial" in n or n.endswith("-journal") or n.endswith("-lock")]


def test_migrated_workspace_equals_a_freshly_created_one(migrated, ws_dir):
    fresh = ws_dir / "fresh.rmdb"
    ws.create_workspace(fresh, "טרי", actor="t", seed=None)
    conn = connect(fresh, "ro")
    try:
        assert mig.fingerprint(conn) == mig.fingerprint(migrated.session.conn)
        for pragma in ("table_list", "foreign_key_list(work_type)", "foreign_key_list(task)", "index_list(task)",
                       "table_xinfo(project)"):
            a = [tuple(r)[1:] if pragma == "table_list" else tuple(r) for r in conn.execute("PRAGMA " + pragma)]
            b = [tuple(r)[1:] if pragma == "table_list" else tuple(r) for r in
                 migrated.session.conn.execute("PRAGMA " + pragma)]
            assert a == b, pragma
    finally:
        conn.close()


def test_a_migrated_workspace_reopens_normally_without_another_backup(v1):
    ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True).close()
    after_first = listing(v1.dir)
    for read_only in (False, True):
        ws.open_workspace(v1.path, read_only=read_only, actor="t").close()
    ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True).close()  # nothing left to migrate
    assert listing(v1.dir) == after_first and len(backups_of(v1.dir, 1)) == 1
    conn = connect(v1.path, "ro")
    try:
        assert conn.execute("SELECT count(*) FROM audit_log WHERE operation='workspace_migrated'").fetchone()[0] == 1
    finally:
        conn.close()


def test_an_up_to_date_workspace_is_not_backed_up_when_migration_is_allowed(ws_dir):
    path = ws_dir / "new.rmdb"
    ws.create_workspace(path, "חדש", actor="t", seed=None)
    before = listing(ws_dir)
    ws.open_workspace(path, read_only=False, actor="t", allow_migration=True).close()
    assert listing(ws_dir) == before


# ===================================================================== no backup, no migration


def test_unverifiable_backup_aborts_the_migration_before_any_change(v1, monkeypatch):
    monkeypatch.setattr(backup_service, "integrity_check", lambda conn, **kw: False)
    with pytest.raises(RMError) as err:
        ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    assert err.value.code == "backup_verify_failed"
    assert sha(v1.path) == v1.sha
    assert listing(v1.dir) == v1.files  # the partial copy is removed, the lock released


def test_existing_backup_name_aborts_the_migration_without_touching_either_file(v1, monkeypatch):
    taken = v1.dir / "taken.rmbak"
    taken.write_bytes(b"precious")
    monkeypatch.setattr(ws, "pre_migration_backup_path", lambda path, version: taken)
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    assert err.value.code == "exists"
    assert sha(v1.path) == v1.sha and taken.read_bytes() == b"precious"
    assert listing(v1.dir) == sorted([*v1.files, "taken.rmbak"])


def test_unwritable_backup_destination_aborts_the_migration(v1, monkeypatch):
    def boom(*args, **kwargs):
        raise RMError("backup_failed", detail="disk full")

    monkeypatch.setattr(ws, "copy_workspace", boom)
    with pytest.raises(RMError) as err:
        ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    assert err.value.code == "backup_failed"
    assert sha(v1.path) == v1.sha and listing(v1.dir) == v1.files


# ===================================================================== failing migrations roll back completely


def _v3_memory_db_with_data():
    conn = memory_connection()
    mig.migrate(conn)
    conn.execute("INSERT INTO person(uid,display_name,name_norm,created_at,updated_at) VALUES('p','דנה','דנה',?,?)",
                 (NOW, NOW))
    conn.execute("INSERT INTO task(uid,title,title_norm,created_at,updated_at) VALUES('t','משימה','משימה',?,?)",
                 (NOW, NOW))
    conn.execute("INSERT INTO audit_log(occurred_at,actor_label,entity_kind,operation) VALUES(?,'a','task','created')",
                 (NOW,))
    return conn


def _assert_untouched(conn, before, version=3):
    assert not conn.in_transaction
    assert mig.current_version(conn) == version
    assert mig.fingerprint(conn) == mig.expected_fingerprint(version)
    assert snapshot(conn) == before
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1  # re-enabled after the attempt
    assert "half_a" not in tables(conn) and "half_b" not in tables(conn)


def test_failing_migration_script_rolls_back_every_statement_before_the_failure():
    conn = _v3_memory_db_with_data()
    before = snapshot(conn)
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        mig.migrate(conn, migrations=[*REAL, fake(4, BAD_SQL)])
    _assert_untouched(conn, before)


def test_a_later_failing_migration_also_undoes_the_earlier_ones_of_the_same_run():
    conn = _v3_memory_db_with_data()
    before = snapshot(conn)
    good4 = fake(4, "CREATE TABLE good_four (a INTEGER) STRICT; INSERT INTO good_four VALUES (4);")
    with pytest.raises(sqlite3.OperationalError):
        mig.migrate(conn, migrations=[*REAL, good4, fake(5, BAD_SQL)])
    _assert_untouched(conn, before)
    assert "good_four" not in tables(conn)
    assert conn.execute("SELECT count(*) FROM schema_migration").fetchone()[0] == 3  # no ledger row for 4 either


def test_failing_upgrade_hook_after_successful_sql_rolls_back_too():
    conn = _v3_memory_db_with_data()
    before = snapshot(conn)

    def hook(c):
        c.execute("INSERT INTO task(uid,title,title_norm,created_at,updated_at) VALUES('hook','h','h',?,?)",
                  (NOW, NOW))
        raise RuntimeError("data migration exploded")

    with pytest.raises(RuntimeError, match="exploded"):
        mig.migrate(conn, migrations=[*REAL, fake(4, "CREATE TABLE half_a (a INTEGER) STRICT;", upgrade=hook)])
    _assert_untouched(conn, before)


def test_destructive_statements_before_a_failure_are_undone():
    conn = _v3_memory_db_with_data()
    before = snapshot(conn)
    sql = ("DELETE FROM task; DROP TABLE comment; ALTER TABLE person ADD COLUMN extra TEXT;"
           "UPDATE person SET display_name = 'נמחק'; INSERT INTO nowhere VALUES (1);")
    with pytest.raises(sqlite3.OperationalError):
        mig.migrate(conn, migrations=[*REAL, fake(4, sql)])
    _assert_untouched(conn, before)
    assert "extra" not in {r["name"] for r in conn.execute("PRAGMA table_info(person)")}


def test_foreign_key_violation_created_by_a_migration_blocks_the_commit():
    conn = _v3_memory_db_with_data()
    before = snapshot(conn)
    sql = ("CREATE TABLE half_a (a INTEGER PRIMARY KEY) STRICT;"
           "CREATE TABLE half_b (pid INTEGER REFERENCES half_a(a)) STRICT; INSERT INTO half_b VALUES (99);")
    with pytest.raises(RMError) as err:
        mig.migrate(conn, migrations=[*REAL, fake(4, sql)])
    assert err.value.code == "migration_failed" and "foreign key" in err.value.detail
    _assert_untouched(conn, before)


def test_existing_foreign_key_damage_blocks_a_migration_and_leaves_the_file_as_it_was():
    conn = memory_connection()
    mig.migrate(conn, target=2)
    conn.execute("PRAGMA foreign_keys=OFF")  # what a buggy import with FKs off could leave behind
    conn.execute("INSERT INTO task(uid,project_id,title,title_norm,created_at,updated_at) VALUES('t',999,'x','x',?,?)",
                 (NOW, NOW))
    conn.execute("PRAGMA foreign_keys=ON")
    before = snapshot(conn)
    with pytest.raises(RMError) as err:
        mig.migrate(conn)
    assert err.value.code == "migration_failed"
    assert mig.current_version(conn) == 2 and snapshot(conn) == before
    assert "workflow_definition" not in tables(conn)


def test_non_contiguous_migration_lists_are_rejected_before_touching_the_database():
    conn = memory_connection()
    with pytest.raises(RMError) as err:
        mig.migrate(conn, migrations=[m0001_core, m0002_work, fake(4, "CREATE TABLE x (a INTEGER) STRICT;")])
    assert err.value.code == "migration_failed"
    assert mig.current_version(conn) == 0 and tables(conn) == []


def test_a_failed_run_leaves_the_connection_usable_for_the_next_attempt():
    conn = _v3_memory_db_with_data()
    with pytest.raises(sqlite3.OperationalError):
        mig.migrate(conn, migrations=[*REAL, fake(4, BAD_SQL)])
    applied = mig.migrate(conn, migrations=[*REAL, fake(4, "CREATE TABLE good_four (a INTEGER) STRICT;")])
    assert applied == [4] and "good_four" in tables(conn) and mig.current_version(conn) == 4


def test_failure_in_the_middle_of_a_real_upgrade_chain_keeps_the_old_version():
    """v1 database, pending m0002 + m0003 + a failing m0004: all three roll back and v1 is bit-for-bit intact."""
    conn = memory_connection()
    mig.migrate(conn, target=1)
    conn.execute("INSERT INTO audit_log(occurred_at,actor_label,entity_kind,operation) VALUES(?,'a','x','y')", (NOW,))
    before = snapshot(conn)
    with pytest.raises(sqlite3.OperationalError):
        mig.migrate(conn, migrations=[*REAL, fake(4, BAD_SQL)])
    assert mig.current_version(conn) == 1 and snapshot(conn) == before
    assert tables(conn) == ["audit_log", "meta", "schema_migration", "workspace_setting"]


def test_a_migration_run_is_atomic_for_the_ledger_and_user_version_together():
    conn = _v3_memory_db_with_data()
    ledger = conn.execute("SELECT * FROM schema_migration ORDER BY version").fetchall()
    with pytest.raises(sqlite3.OperationalError):
        mig.migrate(conn, migrations=[*REAL, fake(4, "PRAGMA user_version = 77;" + BAD_SQL)])
    assert mig.current_version(conn) == 3  # a PRAGMA inside the failed script was rolled back with the rest
    assert conn.execute("SELECT * FROM schema_migration ORDER BY version").fetchall() == ledger


def test_failed_migration_of_a_real_workspace_is_rolled_back_and_recoverable(v1, monkeypatch):
    _one_backup_name_per_second(monkeypatch)
    _swap_migrations(monkeypatch, [*REAL, fake(4, BAD_SQL)])
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    assert err.value.code == "migration_failed"
    # the live file is the v1 database it was before: schema, version, rows
    conn = connect(v1.path, "ro")
    try:
        assert mig.current_version(conn) == 1
        assert mig.fingerprint(conn) == mig.expected_fingerprint(1)
        assert mig.integrity_check(conn)
        assert snapshot(conn) == v1.rows
    finally:
        conn.close()
    assert peek_lock(v1.path) == "free" and not (v1.dir / "old.rmdb-journal").exists()
    (backup,) = backups_of(v1.dir, 1)  # the verified backup taken before the attempt stays
    assert backup_service.read_summary(backup).schema_version == 1
    assert [n for n in listing(v1.dir) if "partial" in n or n.endswith("-lock")] == []
    # fix the "bug" in the new migration: the same workspace now migrates
    _swap_migrations(monkeypatch, REAL)
    session = ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    try:
        assert session.info.schema_version == mig.latest_version()
        assert snapshot(session.conn)["workspace_setting"] == v1.rows["workspace_setting"]
    finally:
        session.close()


def test_read_only_open_after_a_failed_migration_still_sees_v1(v1, monkeypatch):
    _swap_migrations(monkeypatch, [*REAL, fake(4, BAD_SQL)])
    with pytest.raises(WorkspaceError):
        ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    before = sha(v1.path)
    session = ws.open_workspace(v1.path, read_only=True, actor="t")
    try:
        assert session.info.schema_version == 1
    finally:
        session.close()
    assert sha(v1.path) == before


def test_a_retry_within_one_second_of_a_failed_migration_gets_its_own_backup_name(v1, monkeypatch):
    """Regression guard (was LOW (``services/backup.py::pre_migration_backup_path``)). The backup name is ``<stem>.pre-v<N>-<yyyymmdd-hhmmss>``:
    a second migration attempt in the same wall-clock second (an automatic or double-clicked retry after a failed
    migration) computes the SAME name, ``copy_workspace`` refuses with ``exists`` and the user can never get past the
    first attempt's already-useless backup until the clock ticks.

    Repro: freeze ``datetime.now``; open with allow_migration=True (fails: bad migration); open again.
    Fix: on a name collision append ``-2``, ``-3`` ... (or include microseconds) instead of refusing.
    """
    from datetime import datetime

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 3, 1, 12, 0, 0)

    monkeypatch.setattr(backup_service, "datetime", Frozen)
    _swap_migrations(monkeypatch, [*REAL, fake(4, BAD_SQL)])
    with pytest.raises(WorkspaceError) as first:
        ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    assert first.value.code == "migration_failed"
    with pytest.raises(WorkspaceError) as second:
        ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    assert second.value.code == "migration_failed", f"the retry was refused before it started: {second.value.code}"


def test_a_failing_seed_rolls_the_migration_back_and_the_next_open_retries_both(v1, monkeypatch):
    """Regression guard (was MEDIUM (``core/workspace.py``)). ``_migrate_with_backup`` commits the schema migration (``migrate()``), THEN seeds
    the defaults in a second transaction. If seeding raises, the error says ``migration_failed`` but the file is
    already at the latest schema, so the next open sees verdict OK, never migrates again and never retries the seed:
    the workspace stays permanently without its default configuration.

    Repro: make ``core.seed.apply_defaults`` raise once; open with allow_migration=True (WorkspaceError); fix the
    seed; open again -> ``apply_defaults`` is never called.
    Fix: run the seed in the same transaction as the schema migration (e.g. an ``after`` hook executed inside
    ``migrate()`` before COMMIT), or make ``open_workspace`` apply the idempotent seed whenever the ``seed.version``
    setting is missing/older, not only right after a migration.
    """
    def exploding(conn):
        raise RuntimeError("seed exploded")

    monkeypatch.setattr(seed_module, "apply_defaults", exploding)
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    assert err.value.code == "migration_failed"
    calls: list[int] = []
    monkeypatch.setattr(seed_module, "apply_defaults", lambda conn: calls.append(1))
    ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True).close()
    assert calls, "the default configuration was never applied again: the workspace is migrated but unseeded"


# ===================================================================== crash in the middle of a migration


def test_a_crash_in_the_middle_of_a_migration_is_recovered_and_the_workspace_still_migrates(v1, ws_dir):
    """Simulate the power cut: a migration transaction that already spilled pages into the database file is frozen
    (file + hot rollback journal copied while the writer is mid-transaction, then the writer is discarded)."""
    live = v1.path
    writer = connect(live, "rw")
    crash = ws_dir / "crashed.rmdb"
    try:
        writer.execute("PRAGMA cache_size=5")  # force dirty pages out to the main file before COMMIT
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("PRAGMA foreign_keys=OFF")
        writer.executescript(m0002_work.SQL)
        writer.executescript(m0003_workflow.SQL)
        assert os.path.exists(str(live) + "-journal")
        assert sha(live) != v1.sha, "the half-applied migration did not reach the database file"
        shutil.copy(live, crash)
        shutil.copy(str(live) + "-journal", str(crash) + "-journal")
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert snapshot(live) == v1.rows  # the original rolled back cleanly; the copy is the crash image
    insp = ws.inspect_workspace(crash)
    assert insp.verdict is ws.Verdict.HOT_JOURNAL
    with pytest.raises(WorkspaceError) as err:  # read-only open must not "repair" (that would be a write)
        ws.open_workspace(crash, read_only=True, actor="t")
    assert err.value.code == "hot_journal"
    assert (ws_dir / "crashed.rmdb-journal").exists()
    session = ws.open_workspace(crash, read_only=False, actor="t", allow_migration=True)
    try:
        assert session.info.schema_version == mig.latest_version()
        rows = snapshot(session.conn)
        assert set(v1.rows["audit_log"]) <= set(rows["audit_log"])
        assert rows["workspace_setting"] == v1.rows["workspace_setting"]
        assert mig.fingerprint(session.conn) == mig.expected_fingerprint(mig.latest_version())
        assert session.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        session.close()
    (backup,) = ws_dir.glob("crashed.pre-v1-*.rmbak")
    conn = connect(backup, "ro")
    try:  # the backup of the recovered file is the clean v1, not the half-migrated image
        assert mig.current_version(conn) == 1 and mig.fingerprint(conn) == mig.expected_fingerprint(1)
        assert snapshot(conn)["audit_log"] == v1.rows["audit_log"]
    finally:
        conn.close()


# ===================================================================== tampered / damaged schemas are refused


def _tamper_drop_trigger(c):
    c.execute("DROP TRIGGER project_no_cycle")


def _tamper_drop_index(c):
    c.execute("DROP INDEX ux_project_leader")


def _tamper_extra_trigger(c):
    c.execute("CREATE TRIGGER sneaky AFTER INSERT ON person BEGIN SELECT 1; END")


def _tamper_extra_view(c):
    c.execute("CREATE VIEW sneaky AS SELECT 1 AS one")


def _tamper_extra_index(c):
    c.execute("CREATE INDEX sneaky ON task (notes)")


def _tamper_extra_column(c):
    c.execute("ALTER TABLE task ADD COLUMN sneaky TEXT")


def _tamper_drop_table(c):
    c.execute("DROP TABLE comment")


def _tamper_weaken_check(c):
    c.execute("PRAGMA writable_schema=ON")
    c.execute("UPDATE sqlite_master SET sql = replace(sql, 'agg_weight > 0', 'agg_weight >= 0') WHERE name='task'")
    c.execute("PRAGMA writable_schema=OFF")


def _tamper_weaken_trigger(c):
    c.execute("PRAGMA writable_schema=ON")
    c.execute("UPDATE sqlite_master SET sql = replace(sql, 'audit_append_only', 'ok') WHERE name='audit_log_no_delete'")
    c.execute("PRAGMA writable_schema=OFF")


def _tamper_user_version_down(c):
    c.execute("PRAGMA user_version=2")


def _tamper_user_version_zero(c):
    c.execute("PRAGMA user_version=0")


TAMPERINGS = [_tamper_drop_trigger, _tamper_drop_index, _tamper_extra_trigger, _tamper_extra_view,
              _tamper_extra_index, _tamper_extra_column, _tamper_drop_table, _tamper_weaken_check,
              _tamper_weaken_trigger, _tamper_user_version_down, _tamper_user_version_zero]


@pytest.mark.parametrize("tamper", TAMPERINGS, ids=lambda f: f.__name__.removeprefix("_tamper_"))
def test_a_workspace_whose_schema_was_altered_is_refused_in_every_mode(ws_dir, tamper):
    path = ws_dir / "latest.rmdb"
    ws.create_workspace(path, "מושחת", actor="t", seed=None)
    raw = sqlite3.connect(str(path))
    try:
        tamper(raw)
        raw.commit()
    finally:
        raw.close()
    before = sha(path)
    with pytest.raises(WorkspaceError) as err:
        ws.inspect_workspace(path)
    assert err.value.code == "schema_mismatch"
    for read_only in (True, False):
        with pytest.raises(WorkspaceError) as err:
            ws.open_workspace(path, read_only=read_only, actor="t", allow_migration=True)
        assert err.value.code == "schema_mismatch"
    assert sha(path) == before and listing(ws_dir) == ["latest.rmdb"]  # refusal wrote nothing and left no lock


@pytest.mark.parametrize("tamper", [_tamper_extra_column, _tamper_extra_trigger, _tamper_user_version_zero],
                         ids=lambda f: f.__name__.removeprefix("_tamper_"))
def test_a_tampered_v1_workspace_is_not_migrated(v1, tamper):
    raw = sqlite3.connect(str(v1.path))
    try:
        if tamper is _tamper_extra_column:
            raw.execute("ALTER TABLE meta ADD COLUMN sneaky TEXT")
        elif tamper is _tamper_extra_trigger:
            raw.execute("CREATE TRIGGER sneaky AFTER INSERT ON meta BEGIN SELECT 1; END")
        else:
            raw.execute("PRAGMA user_version=0")
        raw.commit()
    finally:
        raw.close()
    before = sha(v1.path)
    with pytest.raises(WorkspaceError) as err:
        ws.open_workspace(v1.path, read_only=False, actor="t", allow_migration=True)
    assert err.value.code == "schema_mismatch"
    assert sha(v1.path) == before and listing(v1.dir) == v1.files and backups_of(v1.dir, 1) == []


# ===================================================================== runner, fingerprint, ledger semantics


def test_fingerprints_distinguish_every_schema_version_and_are_stable():
    prints = [mig.expected_fingerprint(v) for v in (1, 2, 3)]
    assert len(set(prints)) == 3
    conn = memory_connection()
    mig.migrate(conn)
    assert mig.fingerprint(conn) == mig.expected_fingerprint(mig.latest_version())
    other = memory_connection()
    mig.migrate(other)
    assert mig.fingerprint(other) == mig.fingerprint(conn)


def test_fingerprint_ignores_data_but_sees_structure():
    conn = _v3_memory_db_with_data()
    assert mig.fingerprint(conn) == mig.expected_fingerprint(3)
    conn.execute("CREATE INDEX extra_idx ON person (email)")
    assert mig.fingerprint(conn) != mig.expected_fingerprint(3)
    conn.execute("DROP INDEX extra_idx")
    assert mig.fingerprint(conn) == mig.expected_fingerprint(3)


def test_stepwise_migration_equals_a_single_run():
    stepwise = memory_connection()
    assert mig.migrate(stepwise, target=1) == [1]
    assert mig.migrate(stepwise, target=2) == [2]
    assert mig.migrate(stepwise) == [3]
    oneshot = memory_connection()
    assert mig.migrate(oneshot) == [1, 2, 3]
    assert mig.fingerprint(stepwise) == mig.fingerprint(oneshot)
    ddl = "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY type, name"
    assert [tuple(r) for r in stepwise.execute(ddl)] == [tuple(r) for r in oneshot.execute(ddl)]


def test_migrate_is_idempotent_and_respects_the_target():
    conn = memory_connection()
    assert mig.migrate(conn, target=0) == [] and mig.current_version(conn) == 0
    assert mig.migrate(conn, target=2) == [1, 2] and mig.current_version(conn) == 2
    assert mig.migrate(conn, target=2) == [] and mig.migrate(conn, target=1) == []
    assert mig.migrate(conn, target=99) == [3]
    assert mig.migrate(conn) == [] and mig.current_version(conn) == mig.latest_version()


def test_ledger_rows_match_the_migration_modules():
    conn = memory_connection()
    mig.migrate(conn)
    rows = conn.execute("SELECT version, name, checksum, applied_at, app_version FROM schema_migration ORDER BY version").fetchall()
    assert [(r["version"], r["name"]) for r in rows] == [(m.VERSION, m.NAME) for m in REAL]
    for row, module in zip(rows, REAL, strict=True):
        assert row["checksum"] == mig.checksum(module) and re.fullmatch(r"[0-9a-f]{64}", row["checksum"])
        assert row["app_version"] == __version__
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", row["applied_at"])


def test_checksum_depends_on_version_name_and_sql():
    base = fake(5, "CREATE TABLE a (x INTEGER) STRICT;")
    assert mig.checksum(base) == mig.checksum(fake(5, "CREATE TABLE a (x INTEGER) STRICT;"))
    assert len({mig.checksum(base), mig.checksum(fake(6, base.SQL)), mig.checksum(fake(5, base.SQL, name="other")),
                mig.checksum(fake(5, base.SQL + " "))}) == 4


def test_released_migration_one_is_never_edited():
    """m0001 shipped with phase 1: its checksum is recorded in every existing workspace's ledger. Add a new
    migration instead of editing it."""
    assert mig.checksum(m0001_core) == "702637c625185661d44a3541c53f25e14dabb17f23cbe9cf9b373e7f66d3c201"


@pytest.mark.parametrize("module", REAL, ids=lambda m: m.NAME)
def test_migration_sql_has_no_transaction_control_or_pragmas(module):
    """The runner wraps the whole run in one transaction and relies on the script not ending it: a stray COMMIT /
    BEGIN / SAVEPOINT / PRAGMA inside a migration would silently make a half-applied schema permanent."""
    statements = [s.split(None, 1) for s in re.sub(r"--[^\n]*", "", module.SQL).upper().split(";")]
    forbidden = {"BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE", "PRAGMA", "ATTACH", "DETACH", "VACUUM"}
    offenders = [parts[0] for parts in statements if parts and parts[0] in forbidden]  # first word of each statement
    assert not offenders, offenders


def test_migrations_are_contiguous_and_named_uniquely():
    assert [m.VERSION for m in REAL] == list(range(1, len(REAL) + 1))
    assert len({m.NAME for m in REAL}) == len(REAL)
    assert mig.latest_version() == len(REAL)


# ===================================================================== v2 -> v3 with user data (in memory)


def test_upgrading_a_populated_v2_database_keeps_every_row_and_adds_the_workflow_schema():
    conn = memory_connection()
    mig.migrate(conn, target=2)

    def uid():
        return uuid.uuid4().hex

    wt = conn.execute("INSERT INTO work_type(uid,name,name_norm,created_at,updated_at) VALUES(?,?,?,?,?)",
                      (uid(), "ניסוי", "ניסוי", NOW, NOW)).lastrowid
    fid = conn.execute("INSERT INTO field_definition(uid,work_type_id,key,label,data_type,created_at,updated_at) "
                       "VALUES(?,?,?,?,?,?,?)", (uid(), wt, "temp", "טמפרטורה", "number", NOW, NOW)).lastrowid
    proj = conn.execute("INSERT INTO project(uid,name,name_norm,work_type_id,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                        (uid(), "מחקר", "מחקר", wt, NOW, NOW)).lastrowid
    tid = conn.execute("INSERT INTO task(uid,project_id,title,title_norm,work_type_id,created_at,updated_at) "
                       "VALUES(?,?,?,?,?,?,?)", (uid(), proj, "מדידה", "מדידה", wt, NOW, NOW)).lastrowid
    conn.execute("INSERT INTO task_field_value(task_id,field_id,v_num) VALUES(?,?,36.6)", (tid, fid))
    conn.execute("INSERT INTO progress_history(entity_kind,entity_id,occurred_at,percent) VALUES('task',?,?,40)", (tid, NOW))
    conn.execute("INSERT INTO deadline_history(entity_kind,entity_id,occurred_at,field,new_value,actor_label) "
                 "VALUES('task',?,?,'current_due','2026-05-05','בודק')", (tid, NOW))
    before = snapshot(conn)
    assert mig.migrate(conn) == [3]
    after = snapshot(conn)
    for table, rows in before.items():
        if table == "work_type":
            assert [r + (None,) for r in rows] == after[table]  # the only change: default_workflow_id = NULL
        elif table in ("audit_log", "schema_migration"):
            assert set(rows) <= set(after[table])
        else:
            assert rows == after[table], table
    assert after["workflow_definition"] == [] and after["workflow_instance"] == []
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == [] and mig.integrity_check(conn)
    assert mig.fingerprint(conn) == mig.expected_fingerprint(3)
    # v2 rules still bite after the upgrade, v3 rules are live
    with pytest.raises(sqlite3.IntegrityError, match="field_type_mismatch"):
        conn.execute("INSERT INTO task_field_value(task_id,field_id,v_text) VALUES(?,?,'x')", (tid, fid))
    with pytest.raises(sqlite3.IntegrityError, match="history_append_only"):
        conn.execute("DELETE FROM progress_history")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute("INSERT INTO task_field_value(task_id,field_id,v_num) VALUES(999,?,1)", (fid,))
    d = conn.execute("INSERT INTO workflow_definition(uid,name,name_norm,created_at,updated_at) VALUES('d','ת','ת',?,?)",
                     (NOW, NOW)).lastrowid
    conn.execute("UPDATE work_type SET default_workflow_id=? WHERE id=?", (d, wt))
    conn.execute("DELETE FROM workflow_definition WHERE id=?", (d,))
    assert conn.execute("SELECT default_workflow_id FROM work_type WHERE id=?", (wt,)).fetchone()[0] is None


def test_work_type_foreign_keys_after_upgrade_include_the_workflow_default():
    conn = memory_connection()
    mig.migrate(conn, target=2)
    assert [r["from"] for r in conn.execute("PRAGMA foreign_key_list(work_type)")] == ["default_category_id"]
    mig.migrate(conn)
    actions = {r["from"]: (r["table"], r["on_delete"]) for r in conn.execute("PRAGMA foreign_key_list(work_type)")}
    assert actions == {"default_category_id": ("category", "SET NULL"),
                       "default_workflow_id": ("workflow_definition", "SET NULL")}


# ===================================================================== created workspaces start at the latest


def test_created_workspaces_start_at_the_latest_schema_with_the_ledger_complete(ws_dir):
    path = ws_dir / "fresh.rmdb"
    info = ws.create_workspace(path, "חדש", actor="t", seed=None)
    assert info.schema_version == mig.latest_version()
    conn = connect(path, "ro")
    try:
        assert [r[0] for r in conn.execute("SELECT version FROM schema_migration ORDER BY version")] == [1, 2, 3]
        assert mig.fingerprint(conn) == mig.expected_fingerprint(mig.latest_version())
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()
    assert listing(ws_dir) == ["fresh.rmdb"]
