"""Adversarial review of the seed, lens 2 of 2: integrity and safety.

Atomicity (a failure injected into every kind of write of the compound operations leaves no partial state, no stray
audit row, no open transaction), read-only refusals (byte for byte), audit-trail completeness and truthfulness, DB-level
bypasses against the seeded tables, foreign keys / triggers, derived columns against recomputation, and the cost of the
restore on a workspace with thousands of rows.

Every test uses synthetic temporary workspaces. Failures are injected with TEMP triggers on the real tables, so the
code under test runs unmodified and the failure strikes inside the database, exactly where a full disk would.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from functools import partial

import pytest

from researchmanager.core import classification as cls
from researchmanager.core import seed, seed_data, store
from researchmanager.core import workflow_defs as wd
from researchmanager.core import worktypes as wt
from researchmanager.core import workspace as ws
from researchmanager.core.constants import STATES
from researchmanager.database.connection import connect, tx
from researchmanager.errors import ReadOnlyWorkspace

# ------------------------------------------------------------------------------------------------ helpers


def snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Every row of every table plus the AUTOINCREMENT counters (a rolled-back insert must not burn an id)."""
    out: dict[str, list[tuple]] = {}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        out[name] = sorted((tuple(r) for r in conn.execute("SELECT * FROM " + name)), key=repr)
    out["sqlite_sequence"] = sorted(tuple(r) for r in conn.execute("SELECT * FROM sqlite_sequence"))
    return out


def count(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]


def file_hash(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def arm_failure(conn: sqlite3.Connection, table: str, when: str) -> None:
    """A TEMP trigger that makes the matching INSERT/UPDATE of ``table`` fail inside the database."""
    disarm(conn)
    conn.execute(f"CREATE TEMP TRIGGER adv_boom BEFORE {when} BEGIN SELECT RAISE(ABORT, 'adv_boom'); END")


def disarm(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TRIGGER IF EXISTS temp.adv_boom")


def partial_state(conn: sqlite3.Connection, *kinds: str) -> None:
    """Build part of the seed through its own internals: a workspace that has some built-ins but not others."""
    helper = seed.SeedSession(conn)
    with tx(conn):
        if "classification" in kinds:
            seed._ensure_classification(helper)
        if "experiments_type" in kinds:
            spec = seed_data.WORK_TYPES[0]
            seed._ensure(helper, "work_type", spec.key, spec.name, partial(seed._create_work_type, helper, spec))


# ================================================================================================ atomicity: restore

# A bare workspace gains about 234 audit rows when everything is restored; the failure strikes at the k-th of them,
# i.e. in the middle of a category, a field, a stage, a gate, ... or in the final "defaults_restored" row.
_FAIL_AT_AUDIT_ROW = [1, 2, 13, 14, 17, 25, 26, 48, 60, 100, 123, 126, 150, 200, 233, 234]


@pytest.mark.parametrize("k", _FAIL_AT_AUDIT_ROW)
def test_a_restore_that_fails_at_any_audit_row_leaves_no_trace(bare_session, k):
    conn = bare_session.conn
    before = snapshot(conn)
    base = count(conn, "audit_log")
    arm_failure(conn, "audit_log", f"INSERT ON main.audit_log WHEN (SELECT COUNT(*) FROM main.audit_log) = {base + k - 1}")
    with pytest.raises(Exception, match="adv_boom"):
        seed.restore_builtin_templates(bare_session)
    disarm(conn)
    assert not conn.in_transaction
    assert snapshot(conn) == before  # not a category, not an audit row, not an AUTOINCREMENT step
    assert seed.stored_seed_version(conn) == 0
    report = seed.restore_builtin_templates(bare_session)  # and the very same call works afterwards
    assert len(report.added) == 28 and not report.skipped


def test_a_restore_that_fails_while_stamping_identity_rolls_everything_back(bare_session):
    conn = bare_session.conn
    before = snapshot(conn)
    arm_failure(conn, "work_type", "UPDATE OF uid ON main.work_type")  # the stamp of the built-in work type
    with pytest.raises(Exception, match="adv_boom"):
        seed.restore_builtin_templates(bare_session)
    disarm(conn)
    assert not conn.in_transaction and snapshot(conn) == before


def test_a_restore_that_fails_storing_the_version_guard_rolls_everything_back(bare_session):
    conn = bare_session.conn
    before = snapshot(conn)
    arm_failure(conn, "workspace_setting", "INSERT ON main.workspace_setting WHEN NEW.key = 'seed.version'")
    with pytest.raises(Exception, match="adv_boom"):
        seed.restore_builtin_templates(bare_session)
    disarm(conn)
    assert not conn.in_transaction and snapshot(conn) == before


def test_a_failure_after_a_skipped_item_does_not_resurrect_the_skipped_items_rows(bare_session):
    """The category 'ניסויים' is the user's (the built-in is skipped as name_taken, its savepoint rolled back); a
    later failure must roll back the items that DID succeed and leave exactly the user's row."""
    conn = bare_session.conn
    cls.create_category(bare_session, "ניסויים")
    before = snapshot(conn)
    base = count(conn, "audit_log")
    arm_failure(conn, "audit_log", f"INSERT ON main.audit_log WHEN (SELECT COUNT(*) FROM main.audit_log) = {base + 150}")
    with pytest.raises(Exception, match="adv_boom"):
        seed.restore_builtin_templates(bare_session)
    disarm(conn)
    assert not conn.in_transaction and snapshot(conn) == before


@pytest.mark.parametrize("outer", [True, False])
@pytest.mark.parametrize(
    "table, when",
    [
        ("workspace_setting", "INSERT ON main.workspace_setting WHEN NEW.key = 'seed.version'"),
        ("audit_log", "INSERT ON main.audit_log WHEN NEW.operation = 'defaults_seeded'"),
        ("workflow_version", "UPDATE ON main.workflow_version WHEN NEW.status = 'published' AND OLD.definition_id = 2"),
    ],
)
def test_apply_defaults_failing_at_its_last_writes_leaves_nothing_and_can_be_retried(bare_session, outer, table, when):
    conn = bare_session.conn
    before = snapshot(conn)
    arm_failure(conn, table, when)
    if outer:
        with tx(conn):
            with pytest.raises(Exception, match="adv_boom"):
                seed.apply_defaults(conn)
            assert snapshot(conn) == before  # the caller's transaction is alive and clean
    else:
        with pytest.raises(Exception, match="adv_boom"):
            seed.apply_defaults(conn)
    disarm(conn)
    assert not conn.in_transaction and snapshot(conn) == before
    assert seed.stored_seed_version(conn) == 0
    seed.apply_defaults(conn)
    assert count(conn, "category") == 13 and seed.stored_seed_version(conn) == seed.SEED_VERSION


# The seed writes no per-row audit rows, so the failure is aimed at the n-th row INSERTed into each table it fills.
_FAIL_AT_ROW = [
    ("category", 7), ("priority_level", 3), ("status_label", 5), ("work_type", 2), ("field_definition", 10),
    ("field_choice", 3), ("workflow_definition", 2), ("workflow_version", 2), ("stage_def", 9), ("stage_required_field", 5),
    ("transition_def", 20), ("gate_def", 4), ("deliverable_def", 30), ("step_template", 50),
]


@pytest.mark.parametrize("outer", [True, False])
@pytest.mark.parametrize("table, n", _FAIL_AT_ROW)
def test_apply_defaults_failing_at_the_nth_row_of_any_table_leaves_nothing(bare_session, table, n, outer):
    conn = bare_session.conn
    before = snapshot(conn)
    arm_failure(conn, table, f"INSERT ON main.{table} WHEN (SELECT COUNT(*) FROM main.{table}) = {n - 1}")
    if outer:
        with tx(conn):
            with pytest.raises(Exception, match="adv_boom"):
                seed.apply_defaults(conn)
            assert snapshot(conn) == before
    else:
        with pytest.raises(Exception, match="adv_boom"):
            seed.apply_defaults(conn)
    disarm(conn)
    assert not conn.in_transaction and snapshot(conn) == before and seed.stored_seed_version(conn) == 0
    seed.apply_defaults(conn)
    assert count(conn, table) > 0 and conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_crash_in_the_new_workspace_seed_leaves_neither_database_nor_temp_file(monkeypatch, ws_dir):
    """The database is created in a temp file; a failure inside the seed removes it and never creates the target."""
    real = seed.apply_defaults

    def crash_after_seeding(conn):
        real(conn)
        raise RuntimeError("crash after the seed")

    monkeypatch.setattr(seed, "apply_defaults", crash_after_seeding)
    with pytest.raises(RuntimeError, match="crash after the seed"):
        ws.create_workspace(ws_dir / "never.rmdb", "x", actor="t")
    assert list(ws_dir.iterdir()) == []


# ================================================================================================ read-only


def test_a_read_only_restore_refuses_and_leaves_the_file_byte_for_byte(ro_session):
    path = ro_session.path
    before_bytes, before_listing = file_hash(path), sorted(p.name for p in path.parent.iterdir())
    with pytest.raises(ReadOnlyWorkspace):
        seed.restore_builtin_templates(ro_session)
    assert file_hash(path) == before_bytes
    assert sorted(p.name for p in path.parent.iterdir()) == before_listing  # no journal, no lock, no temp file


def test_the_pure_readers_work_in_a_read_only_session(ro_session):
    conn = ro_session.conn
    assert seed.stored_seed_version(conn) == seed.SEED_VERSION
    assert seed.builtin_row(conn, "category", "meetings")["name"] == "פגישות"
    assert seed.load_template("experiments")["name"] == "ניהול ניסויים"
    assert seed.RestoreReport().lines()


def test_applying_the_defaults_on_a_read_only_connection_writes_nothing(make_workspace):
    path = make_workspace(seed=None)
    before = file_hash(path)
    conn = connect(path, "ro")
    try:
        with pytest.raises(sqlite3.Error):
            seed.apply_defaults(conn)
    finally:
        conn.close()
    assert file_hash(path) == before
    assert not any(p.name.endswith("-journal") for p in path.parent.iterdir())


def test_a_restore_that_has_nothing_to_add_does_not_touch_the_file(session):
    before = file_hash(session.path)
    assert not seed.restore_builtin_templates(session).changed
    assert file_hash(session.path) == before


def test_a_restore_that_only_skips_does_not_touch_the_file(session):
    """A built-in that looks like the user's row (uid changed by a tool) is reported, and the rolled-back attempt
    must not leave even a changed page behind."""
    conn = session.conn
    conn.execute("UPDATE category SET uid = ? WHERE uid = ?", ("f" * 32, seed.builtin_uid("category", "meetings")))
    conn.execute("UPDATE priority_level SET uid = ? WHERE uid = ?", ("e" * 32, seed.builtin_uid("priority", "urgent")))
    before = file_hash(session.path)
    report = seed.restore_builtin_templates(session)
    assert not report.added and {i.reason for i in report.skipped} == {"name_taken"}
    assert file_hash(session.path) == before


# ================================================================================================ audit trail

_ENTITY_TABLES = {
    "category": "category", "priority_level": "priority_level", "status_label": "status_label",
    "work_type": "work_type", "field_definition": "field_definition", "field_choice": "field_choice",
    "workflow_definition": "workflow_definition", "workflow_version": "workflow_version", "stage_def": "stage_def",
    "transition_def": "transition_def", "gate_def": "gate_def", "deliverable_def": "deliverable_def",
    "step_template": "step_template",
}


def test_every_audit_row_of_a_restore_points_at_a_row_that_exists(bare_session):
    conn = bare_session.conn
    seed.restore_builtin_templates(bare_session)
    stray = []
    for row in conn.execute("SELECT id, entity_kind, entity_id, operation FROM audit_log WHERE entity_id IS NOT NULL"):
        table = _ENTITY_TABLES.get(row["entity_kind"])
        if table and conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (row["entity_id"],)).fetchone() is None:
            stray.append(tuple(row))
    assert stray == []


def test_a_restore_with_taken_names_leaves_no_audit_row_for_the_items_it_skipped(bare_session):
    conn = bare_session.conn
    cls.create_category(bare_session, "ניסויים")
    cls.create_priority(bare_session, "דחוף")
    wd.create_definition(bare_session, "מחזור חיי פרויקט")
    report = seed.restore_builtin_templates(bare_session)
    assert {i.key for i in report.skipped} >= {"experiments", "urgent", "lifecycle7"}
    created = [json.loads(r[0])["name"][1] for r in conn.execute(
        "SELECT changes_json FROM audit_log WHERE operation IN ('category_created', 'priority_created', 'workflow_created')"
    )]
    # the user's rows are audited once each; the skipped built-ins never reached the log
    assert created.count("ניסויים") == 1 and created.count("דחוף") == 1 and created.count("מחזור חיי פרויקט") == 1
    for kind, table in (("category", "category"), ("priority_level", "priority_level")):
        ids = {r[0] for r in conn.execute(f"SELECT id FROM {table}")}
        logged = {r[0] for r in conn.execute("SELECT entity_id FROM audit_log WHERE entity_kind = ?", (kind,))}
        assert logged <= ids and ids <= logged


def test_every_row_a_restore_creates_has_exactly_one_creating_audit_row(bare_session):
    conn = bare_session.conn
    seed.restore_builtin_templates(bare_session)
    creating = {
        "category": "category_created", "priority_level": "priority_created", "status_label": "status_label_created",
        "work_type": "work_type_created", "field_definition": "field_created", "field_choice": "choice_added",
        "workflow_definition": "workflow_created", "stage_def": "workflow_stage_added",
        "transition_def": "workflow_transition_added", "gate_def": "workflow_gate_added",
        "deliverable_def": "workflow_deliverable_added", "step_template": "workflow_step_added",
    }
    for table, operation in creating.items():
        for (row_id,) in conn.execute(f"SELECT id FROM {table}").fetchall():
            n = conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE entity_kind = ? AND entity_id = ? AND operation = ?",
                (table, row_id, operation),
            ).fetchone()[0]
            assert n == 1, (table, row_id, operation, n)


def _audited_value(conn: sqlite3.Connection, kind: str, entity_id: int, key: str, default: object) -> object:
    """Fold the audit trail of one entity into the last value it ever recorded for ``key``."""
    value = default
    for (changes,) in conn.execute(
        "SELECT changes_json FROM audit_log WHERE entity_kind = ? AND entity_id = ? AND changes_json IS NOT NULL ORDER BY id",
        (kind, entity_id),
    ):
        data = json.loads(changes)
        if key in data:
            value = data[key][1]
    return value


@pytest.mark.parametrize("kind, table", [("work_type", "work_type"), ("workflow_definition", "workflow_definition")])
def test_the_audit_trail_of_a_restored_builtin_agrees_with_its_builtin_flag(bare_session, kind, table):
    """The built-in flag is stamped by a direct UPDATE after the service wrote its 'created' row: the trail then says
    is_builtin = 0 (workflow) or nothing (work type) while the row is a built-in - a history that lies."""
    conn = bare_session.conn
    seed.restore_builtin_templates(bare_session)
    for row in conn.execute(f"SELECT id, is_builtin FROM {table}").fetchall():
        assert row["is_builtin"] == 1
        assert _audited_value(conn, kind, row["id"], "is_builtin", 0) == 1, (kind, row["id"])


def test_a_later_seed_version_records_the_version_it_replaced(session, monkeypatch):
    """Version 2 of the seed adds one category to a workspace seeded with version 1: the audit row must say 1 -> 2."""
    monkeypatch.setattr(seed, "SEED_VERSION", 2)
    monkeypatch.setattr(seed_data, "CATEGORIES", (*seed_data.CATEGORIES, ("extra", "קטגוריה חדשה", "#112233")))
    assert seed.stored_seed_version(session.conn) == 1
    seed.apply_defaults(session.conn)
    assert seed.stored_seed_version(session.conn) == 2
    last = session.conn.execute(
        "SELECT changes_json FROM audit_log WHERE operation = 'defaults_seeded' ORDER BY id DESC LIMIT 1"
    ).fetchone()[0]
    assert json.loads(last)["seed_version"] == [1, 2]


def test_a_second_seed_version_with_nothing_new_changes_only_the_guard(session, monkeypatch):
    monkeypatch.setattr(seed, "SEED_VERSION", 2)
    before = snapshot(session.conn)
    seed.apply_defaults(session.conn)
    after = snapshot(session.conn)
    assert {t for t in after if after[t] != before[t]} == {"workspace_setting"}
    assert dict(after["workspace_setting"])["seed.version"] == "2"


# ================================================================================================ DB bypasses


def test_the_published_builtin_versions_refuse_every_raw_edit(session):
    conn = session.conn
    before = snapshot(conn)
    for sql in (
        "UPDATE stage_def SET name = 'x' WHERE id = 1",
        "DELETE FROM stage_def WHERE id = 1",
        "INSERT INTO stage_def(uid, version_id, stage_key, name) VALUES ('adv1', 1, 'zzz', 'n')",
        "UPDATE gate_def SET allow_override = 0 WHERE id = 1",
        "DELETE FROM step_template WHERE id = 1",
        "UPDATE deliverable_def SET required = 0 WHERE id = 1",
        "DELETE FROM transition_def WHERE id = 1",
        "DELETE FROM workflow_version WHERE id = 1",
        "DELETE FROM workflow_definition WHERE id = 2",
        "UPDATE workflow_version SET version_no = 9 WHERE id = 1",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
    assert snapshot(conn) == before


def test_the_builtin_work_type_cannot_be_deleted_while_a_published_workflow_requires_its_fields(session):
    conn = session.conn
    before = snapshot(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM work_type WHERE uid = ?", (seed.builtin_uid("work_type", "experiments"),))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM field_definition WHERE key = 'research_question'")
    assert snapshot(conn) == before


@pytest.mark.parametrize("table", ["category", "priority_level", "status_label", "work_type", "workflow_definition"])
def test_a_second_row_with_a_builtin_identity_is_refused(session, table):
    uid = session.conn.execute(f"SELECT uid FROM {table} ORDER BY id LIMIT 1").fetchone()[0]
    sql = {
        "category": "INSERT INTO category(uid, name, name_norm, created_at, updated_at) VALUES (?, 'עותק', 'עותק', 'x', 'x')",
        "priority_level": "INSERT INTO priority_level(uid, name, name_norm, rank, created_at, updated_at) VALUES (?, 'עותק', 'עותק', 9, 'x', 'x')",
        "status_label": "INSERT INTO status_label(uid, name, name_norm, semantic, created_at, updated_at) VALUES (?, 'עותק', 'עותק', 'blocked', 'x', 'x')",
        "work_type": "INSERT INTO work_type(uid, name, name_norm, created_at, updated_at) VALUES (?, 'עותק', 'עותק', 'x', 'x')",
        "workflow_definition": "INSERT INTO workflow_definition(uid, name, name_norm, created_at, updated_at) VALUES (?, 'עותק', 'עותק', 'x', 'x')",
    }[table]
    with pytest.raises(sqlite3.IntegrityError):
        session.conn.execute(sql, (uid,))


def test_the_database_keeps_exactly_one_live_default_label_per_state(session):
    conn = session.conn
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO status_label(uid, name, name_norm, semantic, is_default, created_at, updated_at) "
            "VALUES ('adv2', 'עוד', 'עוד', 'blocked', 1, 'x', 'x')"
        )
    rows = conn.execute(
        "SELECT semantic, COUNT(*) FROM status_label WHERE is_default = 1 AND archived_at IS NULL GROUP BY semantic"
    ).fetchall()
    assert sorted(r[0] for r in rows) == sorted(STATES) and all(r[1] == 1 for r in rows)


def test_a_raw_delete_of_a_builtin_category_detaches_and_restore_readds_without_touching_the_type(session):
    """ON DELETE SET NULL is the backstop: the work type keeps living; restore re-adds the label, never relinks."""
    conn = session.conn
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    conn.execute("DELETE FROM category WHERE uid = ?", (seed.builtin_uid("category", "experiments"),))
    assert conn.execute("SELECT default_category_id FROM work_type WHERE id = ?", (experiments["id"],)).fetchone()[0] is None
    report = seed.restore_builtin_templates(session)
    assert [(i.kind, i.key) for i in report.added] == [("category", "experiments")]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_foreign_keys_and_triggers_are_on_in_the_connection_the_seed_runs_in(make_workspace):
    s = ws.open_workspace(make_workspace(), read_only=False, actor="x")
    try:
        assert s.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert s.conn.execute("PRAGMA recursive_triggers").fetchone()[0] == 1
        assert s.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        s.close()


def test_a_poisoned_guard_value_never_crashes_the_seed(bare_session):
    """The guard row is plain data in a user-writable table: any valid JSON reads as a number, never as a crash."""
    conn = bare_session.conn
    for text, expected in (("null", 0), ('"1"', 0), ("true", 0), ("1.5", 0), ("[1]", 0), ("{}", 0), ("-3", -3),
                           ("0", 0), ("1", 1), ("7", 7), ("99999999999999999999999999", 99999999999999999999999999)):
        conn.execute("INSERT OR REPLACE INTO workspace_setting(key, value_json) VALUES ('seed.version', ?)", (text,))
        assert seed.stored_seed_version(conn) == expected, text


# ================================================================================================ derived data


def test_every_derived_column_of_a_seeded_workspace_equals_its_recomputation(session):
    conn = session.conn
    for table in ("category", "priority_level", "status_label", "work_type"):
        for row in conn.execute(f"SELECT id, name, name_norm FROM {table}"):
            assert row["name_norm"] in {cls.name_key(row["name"]), store.norm(row["name"])}, (table, row["id"])
    ranks = [r[0] for r in conn.execute("SELECT rank FROM priority_level WHERE archived_at IS NULL ORDER BY rank")]
    assert ranks == list(range(1, len(ranks) + 1))
    for table, parent in (("field_definition", "work_type_id"), ("stage_def", "version_id")):
        for (group,) in conn.execute(f"SELECT DISTINCT {parent} FROM {table}").fetchall():
            positions = [r[0] for r in conn.execute(f"SELECT position FROM {table} WHERE {parent} = ? ORDER BY position", (group,))]
            assert positions == list(range(1, len(positions) + 1)), (table, group)
    orders = [r[0] for r in conn.execute("SELECT sort_order FROM category ORDER BY sort_order")]
    assert orders == list(range(1, 14))
    for definition in conn.execute("SELECT id FROM workflow_definition"):
        described = wd.get_definition(conn, definition["id"])
        assert described.is_builtin and described.published_version_id is not None and described.draft_version_id is None
        assert wd.validate_draft(conn, described.published_version_id) == []


# ================================================================================================ restore semantics


def test_a_restored_priority_keeps_its_place_in_the_urgency_order(session):
    """Rank 1 is the most urgent (seed_data: 'the list order is the rank order'). A built-in 'דחוף' that is missing
    and restored - after a tool removed it, or as the new row of a later seed version - must be placed before the
    built-ins that follow it in the list, not appended as the LEAST urgent."""
    conn = session.conn
    conn.execute("DELETE FROM priority_level WHERE uid = ?", (seed.builtin_uid("priority", "urgent"),))
    report = seed.restore_builtin_templates(session)
    assert [(i.kind, i.key) for i in report.added] == [("priority", "urgent")]
    assert [r["name"] for r in cls.list_priorities(conn)] == ["דחוף", "גבוהה", "בינונית", "נמוכה"]


def test_restore_readds_a_deleted_builtin_type_and_links_the_workflow_that_survived(session):
    """FK interplay: the lifecycle type (no fields, so deletable) is gone, its workflow lives on."""
    conn = session.conn
    workflow = seed.builtin_row(conn, "workflow", "lifecycle7")
    conn.execute("DELETE FROM work_type WHERE uid = ?", (seed.builtin_uid("work_type", "lifecycle7"),))
    report = seed.restore_builtin_templates(session)
    assert [(i.kind, i.key) for i in report.added] == [("work_type", "lifecycle7")]
    row = seed.builtin_row(conn, "work_type", "lifecycle7")
    assert row["is_builtin"] == 1 and row["default_workflow_id"] == workflow["id"]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert count(conn, "workflow_definition") == 2 and count(conn, "workflow_version") == 2


def test_a_restored_workflow_never_binds_to_a_work_type_found_only_by_its_name(bare_session):
    """The built-in work type is archived and the user built their own type with the shipped name and the same field
    keys. Matching is by key, never by Hebrew name: the built-in workflow must not require the user's fields."""
    conn = bare_session.conn
    partial_state(conn, "classification", "experiments_type")
    builtin = seed.builtin_row(conn, "work_type", "experiments")
    wt.archive_work_type(bare_session, builtin["id"])
    mine = wt.create_work_type(bare_session, "ניהול ניסויים", applies_task=True)
    for spec in seed_data.EXPERIMENT_FIELDS:
        field_id = wt.create_field(bare_session, mine, spec.label, spec.data_type, key=spec.key, rules=spec.rules,
                                   unit=spec.unit)
        for choice in spec.choices:
            wt.add_choice(bare_session, field_id, choice.label, key=choice.key)
    seed.restore_builtin_templates(bare_session)
    definition = seed.builtin_row(conn, "workflow", "experiments")
    if definition is None:  # skipped as dependency_missing: also correct
        return
    owners = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT f.work_type_id FROM stage_required_field r JOIN field_definition f ON f.id = r.field_id "
            "JOIN stage_def s ON s.id = r.stage_id JOIN workflow_version v ON v.id = s.version_id "
            "WHERE v.definition_id = ?",
            (definition["id"],),
        )
    }
    assert mine not in owners


# ================================================================================================ performance


class _Counter:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.statements = 0
        conn.set_trace_callback(self._trace)

    def _trace(self, _sql: str) -> None:
        self.statements += 1


def _fill(conn: sqlite3.Connection, n: int) -> None:
    """n live user categories, n work types and n priorities written straight into the tables."""
    with tx(conn):
        conn.executemany(
            "INSERT INTO category(uid, name, name_norm, sort_order, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            [(f"{i:032x}", f"קטגוריה {i}", f"קטגוריה {i}", 100 + i) for i in range(n)],
        )
        conn.executemany(
            "INSERT INTO work_type(uid, name, name_norm, created_at, updated_at) "
            "VALUES (?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            [(f"{i + 10 ** 6:032x}", f"סוג {i}", f"סוג {i}") for i in range(n)],
        )


@pytest.mark.parametrize("n", [50, 2000])
def test_a_restore_with_nothing_to_do_costs_the_same_however_many_rows_the_user_has(session, n):
    conn = session.conn
    _fill(conn, n)
    counter = _Counter(conn)
    started = time.perf_counter()
    report = seed.restore_builtin_templates(session)
    elapsed = time.perf_counter() - started
    conn.set_trace_callback(None)
    assert not report.changed and elapsed < 1.0
    assert counter.statements < 120  # ~one uid lookup per built-in: no loop over the user's rows


def test_applying_the_defaults_to_a_big_workspace_stays_cheap(bare_session):
    conn = bare_session.conn
    _fill(conn, 2000)
    started = time.perf_counter()
    seed.apply_defaults(conn)
    assert time.perf_counter() - started < 3.0
    assert count(conn, "category") == 2013 and count(conn, "work_type") == 2002
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_guard_makes_a_repeated_apply_one_read(session):
    counter = _Counter(session.conn)
    seed.apply_defaults(session.conn)
    session.conn.set_trace_callback(None)
    assert counter.statements <= 2
