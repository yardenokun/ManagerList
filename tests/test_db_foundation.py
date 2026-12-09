"""Foundation guarantees of the database layer (connection pragmas + migrations m0002/m0003 + migration plumbing).

The three ``tests/test_schema_*.py`` files attack individual tables; this file proves the cross-cutting rules the
rest of the application stands on:

* ``PRAGMA recursive_triggers=ON`` on EVERY connection path the application can open, and a static allowlist of the
  few raw ``sqlite3.connect`` sites (so a new path cannot silently skip it).
* ``INSERT OR REPLACE`` cannot rewrite an append-only / immutable row, proved for BOTH independent defences: with the
  pragma OFF the BEFORE INSERT guards refuse it, with the guards removed the pragma lets the DELETE triggers refuse it.
  Id, uid and composite-key conflicts are all covered, for every table that carries such a guard.
* The version-lock matrix of the workflow definition children (insert / update / delete / move in / move out x draft,
  published, retired x every child table) and the same-version rule that stops a child from being attached to a stage
  of another version (and therefore to a published one through a draft ``version_id``).
* Delete guards, the machine-key alphabet agreeing with the service layer, the migration ``finalize`` hook, the
  never-overwriting pre-migration backup name, strict ISO dates in the service layer.
"""

from __future__ import annotations

import ast
import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from researchmanager import BACKUP_EXT
from researchmanager.core import workspace as ws
from researchmanager.core.store import check_date
from researchmanager.core.worktypes import CHOICE_KEY_RE, KEY_RE
from researchmanager.database.connection import connect, memory_connection, rm_norm
from researchmanager.database.migrate import current_version, latest_version, migrate
from researchmanager.errors import RMError, ValidationError
from researchmanager.services import backup as backup_service

NOW = "2026-03-01T08:00:00.000000Z"
ROOT = Path(__file__).resolve().parent.parent

# ============================================================================================ helpers

_COLUMNS: dict[str, tuple[str, ...]] = {}


def columns(conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
    cols = _COLUMNS.get(table)
    if cols is None:
        cols = tuple(r["name"] for r in conn.execute("SELECT name FROM pragma_table_info(?)", (table,)))
        _COLUMNS[table] = cols
    return cols


def ins(conn: sqlite3.Connection, table: str, **values: object) -> int:
    """Raw parameterized INSERT; fills uid / timestamps / *_norm when the table has them."""
    cols = columns(conn, table)
    data = dict(values)
    if "uid" in cols:
        data.setdefault("uid", uuid.uuid4().hex)
    for stamp in ("created_at", "updated_at"):
        if stamp in cols:
            data.setdefault(stamp, NOW)
    for source, target in (("name", "name_norm"), ("title", "title_norm"), ("display_name", "name_norm")):
        if target in cols and source in data:
            data.setdefault(target, rm_norm(str(data[source])))
    names = list(data)
    sql = "INSERT INTO " + table + " (" + ", ".join(names) + ") VALUES (" + ", ".join("?" for _ in names) + ")"
    return int(conn.execute(sql, list(data.values())).lastrowid or 0)


def must_refuse(conn, sql, params=(), *, match=".", why=""):
    """The statement MUST be refused with an IntegrityError whose message matches ``match`` (regex)."""
    try:
        conn.execute(sql, params)
    except sqlite3.IntegrityError as exc:
        assert re.search(match, str(exc)), f"refused with the wrong reason: {exc!r} (wanted /{match}/)"
        return
    pytest.fail(f"SCHEMA ACCEPTED AN ILLEGAL STATEMENT: {why or sql}")


def accepts(conn, attempt) -> bool:
    """Run ``attempt`` inside a savepoint that is always undone; True when the schema accepted it."""
    conn.execute("SAVEPOINT probe")
    try:
        attempt()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.execute("ROLLBACK TO probe")
        conn.execute("RELEASE probe")


def count(conn, table, where="1=1", params=()):
    return conn.execute("SELECT count(*) FROM " + table + " WHERE " + where, params).fetchone()[0]


def row_of(conn, table, row_id) -> dict:
    return dict(conn.execute("SELECT * FROM " + table + " WHERE id = ?", (row_id,)).fetchone())


def replace_into(conn, table, values: dict) -> None:
    names = list(values)
    sql = ("INSERT OR REPLACE INTO " + table + " (" + ", ".join(names) + ") VALUES ("
           + ", ".join("?" for _ in names) + ")")
    conn.execute(sql, list(values.values()))


def _pragma(conn, name):
    return conn.execute("PRAGMA " + name).fetchone()[0]


@pytest.fixture
def db():
    conn = memory_connection()
    migrate(conn)
    yield conn
    conn.close()


class World:
    """One row of every append-only / immutable table, a published flow and a draft flow of another definition."""

    def __init__(self, c: sqlite3.Connection) -> None:
        self.c = c
        self.task = ins(c, "task", title="משימה")
        self.project = ins(c, "project", name="פרויקט")
        self.wt = ins(c, "work_type", name="סוג עבודה")
        self.field = ins(c, "field_definition", work_type_id=self.wt, key="temp", label="חום", data_type="number")
        self.choice_field = ins(c, "field_definition", work_type_id=self.wt, key="level", label="רמה",
                                data_type="choice")
        self.choice = ins(c, "field_choice", field_id=self.choice_field, key="zz9", label="אפשרות")
        self.audit = ins(c, "audit_log", occurred_at=NOW, actor_label="a", entity_kind="task", operation="created")
        self.progress = ins(c, "progress_history", entity_kind="task", entity_id=self.task, occurred_at=NOW,
                            percent=10, numerator=1, denominator=10, basis="steps")
        self.deadline = ins(c, "deadline_history", entity_kind="task", entity_id=self.task, occurred_at=NOW,
                            field="current_due", old_value="2026-01-01", new_value="2026-02-01", reason="עיכוב",
                            actor_label="a")
        # a published flow
        self.definition = ins(c, "workflow_definition", name="תהליך א")
        self.version = ins(c, "workflow_version", definition_id=self.definition, version_no=1)
        self.s1 = self._stage(self.version, "intake", is_initial=1, position=1)
        self.s2 = self._stage(self.version, "review", position=2)
        self.s3 = self._stage(self.version, "done", position=3, is_terminal=1)
        self.trans = ins(c, "transition_def", version_id=self.version, from_stage_id=self.s1, to_stage_id=self.s2,
                         kind="advance")
        self.gate = ins(c, "gate_def", version_id=self.version, stage_id=self.s1, kind="approval", name="שער")
        self.deliv = ins(c, "deliverable_def", version_id=self.version, stage_id=self.s2, name="תוצר")
        self.tpl = ins(c, "step_template", version_id=self.version, stage_id=self.s1, name="צעד", weight=2)
        ins(c, "stage_required_field", stage_id=self.s1, field_id=self.field)
        self.publish(self.version)
        # its second, published version (the migration target)
        self.v2 = ins(c, "workflow_version", definition_id=self.definition, version_no=2,
                      based_on_version_id=self.version)
        for pos, key in enumerate(("intake", "review", "done"), start=1):
            self._stage(self.v2, key, is_initial=1 if key == "intake" else 0, position=pos)
        self.publish(self.v2)
        # a task running the first version
        self.instance = ins(c, "workflow_instance", task_id=self.task, version_id=self.version, started_at=NOW)
        self.stage_instance = ins(c, "stage_instance", instance_id=self.instance, stage_def_id=self.s1,
                                  stage_key="intake")
        self.decision = ins(c, "gate_decision", stage_instance_id=self.stage_instance, gate_def_id=self.gate,
                            decision="approved", decided_at=NOW, actor_label="בודק")
        self.event = ins(c, "transition_event", instance_id=self.instance, kind="start", occurred_at=NOW,
                         actor_label="בודק")
        self.migration = ins(c, "workflow_migration", instance_id=self.instance, from_version_id=self.version,
                             to_version_id=self.v2, applied_at=NOW, actor_label="בודק", plan_json="{}")
        # an unrelated draft flow of ANOTHER definition
        self.other_definition = ins(c, "workflow_definition", name="תהליך ב")
        self.other_version = ins(c, "workflow_version", definition_id=self.other_definition, version_no=1)
        self.o1 = self._stage(self.other_version, "intake", is_initial=1, position=1)
        self.o2 = self._stage(self.other_version, "review", position=2)
        self.o_gate = ins(c, "gate_def", version_id=self.other_version, stage_id=self.o1, kind="approval",
                          name="שער")

    def _stage(self, version_id, key, **kw) -> int:
        return ins(self.c, "stage_def", version_id=version_id, stage_key=key, name="שלב " + key, **kw)

    def publish(self, version_id) -> None:
        self.c.execute("UPDATE workflow_version SET status='published', published_at=? WHERE id=?",
                       (NOW, version_id))


@pytest.fixture
def world(db) -> World:
    return World(db)


# ============================================================ recursive_triggers on every connection path


def test_memory_connection_enables_recursive_triggers():
    conn = memory_connection()
    try:
        assert _pragma(conn, "recursive_triggers") == 1
    finally:
        conn.close()


@pytest.mark.parametrize("mode", ["rw", "ro"])
def test_file_connections_enable_recursive_triggers(workspace_path, mode):
    conn = connect(workspace_path, mode)
    try:
        assert _pragma(conn, "recursive_triggers") == 1
    finally:
        conn.close()


def test_the_creation_connection_enables_recursive_triggers(ws_dir):
    conn = connect(ws_dir / "created.rmdb", "rwc")
    try:
        assert _pragma(conn, "recursive_triggers") == 1
    finally:
        conn.close()


@pytest.mark.parametrize("read_only", [False, True])
def test_sessions_opened_by_the_workspace_service_enable_recursive_triggers(workspace_path, read_only):
    session = ws.open_workspace(workspace_path, read_only=read_only, actor="בודק")
    try:
        assert _pragma(session.conn, "recursive_triggers") == 1
    finally:
        session.close()


def test_raw_sqlite_connect_calls_are_a_known_allowlist():
    """Every application connection must come from ``database.connection`` (which sets the pragma). The raw
    ``sqlite3.connect`` calls that remain are deliberate: the connection factory itself (file + memory), the
    self-test's scratch ``:memory:`` check and the destination of the online backup API (a copy target that is
    closed before the copy is verified through ``connect()``)."""
    found: dict[str, int] = {}
    for path in sorted((ROOT / "researchmanager").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "connect"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "sqlite3"):
                found[rel] = found.get(rel, 0) + 1
    assert found == {
        "researchmanager/database/connection.py": 2,
        "researchmanager/selftest.py": 1,
        "researchmanager/services/backup.py": 1,
    }, found


# ================================================== INSERT OR REPLACE: both defences, every guarded table

# table -> (World attribute holding the row id, column to tamper with, tampered value)
GUARDED = {
    "audit_log": ("audit", "actor_label", "evil"),
    "progress_history": ("progress", "percent", 99),
    "deadline_history": ("deadline", "reason", "evil"),
    "field_definition": ("field", "label", "evil"),
    "field_choice": ("choice", "label", "evil"),
    "workflow_version": ("version", "status", "draft"),
    "stage_def": ("s1", "name", "evil"),
    "transition_def": ("trans", "label", "evil"),
    "gate_def": ("gate", "allow_override", 1),
    "deliverable_def": ("deliv", "required", 0),
    "step_template": ("tpl", "weight", 9),
    "workflow_instance": ("instance", "status", "cancelled"),
    "transition_event": ("event", "actor_label", "evil"),
    "gate_decision": ("decision", "actor_label", "evil"),
    "workflow_migration": ("migration", "actor_label", "evil"),
}
# MUTABLE rows keep only the explicit-id guard: a BEFORE INSERT trigger cannot see the conflict clause, so refusing their
# uid / composite-key clashes would also refuse INSERT OR IGNORE, ON CONFLICT DO NOTHING and upsert (proved in
# test_schema_hardening_limits.py; the idempotent statements are pinned in test_schema_hardening_attack_b.py).
MUTABLE_GUARDED = ("field_definition", "field_choice", "workflow_instance")
# Tables whose rows have a uid column (a REPLACE can also collide on it with a NEW id).
WITH_UID = [t for t in GUARDED if t not in ("audit_log", "progress_history", "deadline_history", "transition_event",
                                            "workflow_migration")]
LOCKED_WITH_UID = [t for t in WITH_UID if t not in MUTABLE_GUARDED]
# Leaf tables: nothing cascades from them, so the "no defence at all" demonstration is exact.
LEAVES = ["audit_log", "progress_history", "deadline_history", "transition_event", "workflow_migration"]
# Tables whose DELETE side is protected by a trigger that does not depend on any INSERT guard.
DELETE_GUARDED = ["audit_log", "progress_history", "deadline_history", "workflow_version", "stage_def",
                  "transition_def", "gate_def", "deliverable_def", "step_template", "transition_event",
                  "gate_decision", "workflow_migration"]


def _unchanged(conn, table, row_id, before):
    assert row_of(conn, table, row_id) == before, f"{table} row {row_id} was rewritten"


@pytest.mark.parametrize("recursive", ["ON", "OFF"])
@pytest.mark.parametrize("table", list(GUARDED))
def test_replace_on_an_existing_id_is_refused_with_the_pragma_on_or_off(db, world, table, recursive):
    """With ``recursive_triggers`` OFF the REPLACE-deleted row fires no DELETE trigger, so the BEFORE INSERT guards
    must refuse the statement by themselves. With it ON the same statement must be refused as well."""
    db.execute("PRAGMA recursive_triggers=" + recursive)
    attr, column, tampered = GUARDED[table]
    row_id = getattr(world, attr)
    before = row_of(db, table, row_id)
    n = count(db, table)
    with pytest.raises(sqlite3.IntegrityError):
        replace_into(db, table, dict(before, **{column: tampered}))
    _unchanged(db, table, row_id, before)
    assert count(db, table) == n


@pytest.mark.parametrize("recursive", ["ON", "OFF"])
@pytest.mark.parametrize("table", LOCKED_WITH_UID)
def test_replace_on_an_existing_uid_with_a_new_id_is_refused(db, world, table, recursive):
    """Locked / append-only rows: refused on every connection, whatever the pragma."""
    db.execute("PRAGMA recursive_triggers=" + recursive)
    attr, column, tampered = GUARDED[table]
    row_id = getattr(world, attr)
    before = row_of(db, table, row_id)
    forged = dict(before, **{column: tampered}, id=row_id + 100_000)
    with pytest.raises(sqlite3.IntegrityError):
        replace_into(db, table, forged)
    _unchanged(db, table, row_id, before)
    assert count(db, table, "id = ?", (row_id + 100_000,)) == 0


@pytest.mark.parametrize("table", MUTABLE_GUARDED)
def test_replace_on_a_mutable_row_by_uid_is_refused_where_something_depends_on_it(db, world, table):
    """field_definition / field_choice / workflow_instance on an application connection (recursive_triggers ON,
    foreign_keys ON): the REPLACE-deleted row is protected by what depends on it (the RESTRICT keys of the stage
    requirement / the instance's events, ``field_choice_no_delete``). With both pragmas OFF the REPLACE is possible:
    the limit is proved and pinned in test_schema_hardening_limits.py."""
    attr, column, tampered = GUARDED[table]
    row_id = getattr(world, attr)
    before = row_of(db, table, row_id)
    forged = dict(before, **{column: tampered}, id=row_id + 100_000)
    with pytest.raises(sqlite3.IntegrityError):
        replace_into(db, table, forged)
    _unchanged(db, table, row_id, before)
    assert count(db, table, "id = ?", (row_id + 100_000,)) == 0


@pytest.mark.parametrize("recursive", ["ON", "OFF"])
def test_replace_on_a_composite_key_with_a_new_id_and_uid_is_refused(db, world, recursive):
    """The other unique keys a REPLACE can collide with on LOCKED rows: (definition_id, version_no), (version_id,
    stage_key)."""
    db.execute("PRAGMA recursive_triggers=" + recursive)
    originals = {"workflow_version": (world.version, {"status": "draft", "published_at": None}),
                 "stage_def": (world.s1, {"name": "evil"})}
    for table, (row_id, changes) in originals.items():
        before = row_of(db, table, row_id)
        forged = dict(before, id=row_id + 100_000, uid=uuid.uuid4().hex, **changes)
        with pytest.raises(sqlite3.IntegrityError):
            replace_into(db, table, forged)
        _unchanged(db, table, row_id, before)
        assert count(db, table, "id = ?", (forged["id"],)) == 0, table


def test_a_plain_duplicate_still_reads_as_a_duplicate(db, world):
    """A plain duplicate insert reads "UNIQUE constraint failed" (SQLite's own message for the mutable tables, the
    guards' copy of it for the locked ones), so services that map it to a duplicate error keep working."""
    same_uid = {k: v for k, v in row_of(db, "field_definition", world.field).items() if k != "id"}
    same_uid["key"] = "other"
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        ins(db, "field_definition", **same_uid)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        ins(db, "field_definition", work_type_id=world.wt, key="temp", label="x", data_type="number")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        ins(db, "field_choice", field_id=world.choice_field, key="zz9", label="x")


def _drop_insert_guards(conn):
    names = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND (name LIKE '%\\_no\\_replace' ESCAPE '\\' "
        "OR name LIKE '%\\_version\\_locked\\_ins' ESCAPE '\\' OR name = 'workflow_version_insert_guard')"
    ).fetchall()
    assert len(names) >= 10
    for row in names:
        conn.execute("DROP TRIGGER " + row["name"])


@pytest.mark.parametrize("table", DELETE_GUARDED)
def test_the_pragma_alone_stops_replace_when_the_insert_guards_are_removed(db, world, table):
    """Defence one: ``recursive_triggers=ON`` makes the existing BEFORE DELETE triggers fire for the row a REPLACE
    removes. Proved with the BEFORE INSERT guards dropped (they are the second, independent defence)."""
    _drop_insert_guards(db)
    db.execute("PRAGMA recursive_triggers=ON")
    attr, column, tampered = GUARDED[table]
    row_id = getattr(world, attr)
    before = row_of(db, table, row_id)
    with pytest.raises(sqlite3.IntegrityError):
        replace_into(db, table, dict(before, **{column: tampered}))
    _unchanged(db, table, row_id, before)


@pytest.mark.parametrize("table", LEAVES)
def test_without_either_defence_replace_rewrites_history(db, world, table):
    """The control: the proofs above are not vacuous (this is the defect as it was reported)."""
    _drop_insert_guards(db)
    db.execute("PRAGMA recursive_triggers=OFF")
    attr, column, tampered = GUARDED[table]
    row_id = getattr(world, attr)
    replace_into(db, table, dict(row_of(db, table, row_id), **{column: tampered}))
    assert row_of(db, table, row_id)[column] == tampered


def test_replace_cannot_bypass_the_guards_on_the_applications_own_connection(bare_session):
    conn = bare_session.conn
    assert _pragma(conn, "recursive_triggers") == 1
    entry = conn.execute("SELECT id FROM audit_log ORDER BY id LIMIT 1").fetchone()
    assert entry is not None  # creating the workspace wrote an audit row
    before = row_of(conn, "audit_log", entry["id"])
    for recursive in ("ON", "OFF"):
        conn.execute("PRAGMA recursive_triggers=" + recursive)
        with pytest.raises(sqlite3.IntegrityError, match="audit_append_only"):
            replace_into(conn, "audit_log", dict(before, actor_label="evil"))
    conn.execute("PRAGMA recursive_triggers=ON")
    assert row_of(conn, "audit_log", entry["id"]) == before


# ======================================================================== child tables vs version status

CHILDREN = ["stage_def", "transition_def", "gate_def", "deliverable_def", "step_template"]


def _child_statements(w: World, table: str):
    """insert / update / delete / move statements touching the (first) published version."""
    v = w.version
    insert = {
        "stage_def": ("INSERT INTO stage_def(uid,version_id,stage_key,name) VALUES(?,?,'extra','שלב')",
                      (uuid.uuid4().hex, v)),
        "transition_def": ("INSERT INTO transition_def(uid,version_id,from_stage_id,to_stage_id,kind) "
                           "VALUES(?,?,?,?,'skip')", (uuid.uuid4().hex, v, w.s1, w.s3)),
        "gate_def": ("INSERT INTO gate_def(uid,version_id,stage_id,kind,name) VALUES(?,?,?,'approval','שער')",
                     (uuid.uuid4().hex, v, w.s3)),
        "deliverable_def": ("INSERT INTO deliverable_def(uid,version_id,stage_id,name) VALUES(?,?,?,'תוצר')",
                            (uuid.uuid4().hex, v, w.s3)),
        "step_template": ("INSERT INTO step_template(uid,version_id,stage_id,name) VALUES(?,?,?,'צעד')",
                          (uuid.uuid4().hex, v, w.s3)),
    }[table]
    row = {"stage_def": w.s3, "transition_def": w.trans, "gate_def": w.gate, "deliverable_def": w.deliv,
           "step_template": w.tpl}[table]
    column = "label" if table == "transition_def" else "name"
    return {
        "insert": insert,
        "update": ("UPDATE " + table + " SET " + column + " = 'שונה' WHERE id = ?", (row,)),
        "delete": ("DELETE FROM " + table + " WHERE id = ?", (row,)),
        "move_out": ("UPDATE " + table + " SET version_id = ? WHERE id = ?", (w.other_version, row)),
    }


@pytest.mark.parametrize("state", ["published", "retired"])
@pytest.mark.parametrize("op", ["insert", "update", "delete", "move_out"])
@pytest.mark.parametrize("table", CHILDREN)
def test_locked_versions_refuse_every_change_of_every_child_table(db, world, table, op, state):
    if state == "retired":
        db.execute("UPDATE workflow_version SET status='retired' WHERE id=?", (world.version,))
    sql, params = _child_statements(world, table)[op]
    n = count(db, table)
    must_refuse(db, sql, params, match="^version_immutable$")
    assert count(db, table) == n


def _draft_child(db, w: World, table: str) -> int:
    """A row of the DRAFT version of the other definition."""
    v, s1, s2 = w.other_version, w.o1, w.o2
    if table == "stage_def":
        return ins(db, "stage_def", version_id=v, stage_key="third", name="שלב")
    if table == "transition_def":
        return ins(db, "transition_def", version_id=v, from_stage_id=s1, to_stage_id=s2, kind="advance")
    if table == "gate_def":
        return ins(db, "gate_def", version_id=v, stage_id=s2, kind="approval", name="שער")
    if table == "deliverable_def":
        return ins(db, "deliverable_def", version_id=v, stage_id=s1, name="תוצר")
    return ins(db, "step_template", version_id=v, stage_id=s1, name="צעד")


@pytest.mark.parametrize("state", ["published", "retired"])
@pytest.mark.parametrize("table", CHILDREN)
def test_a_draft_row_cannot_be_moved_into_a_locked_version(db, world, table, state):
    if state == "retired":
        db.execute("UPDATE workflow_version SET status='retired' WHERE id=?", (world.version,))
    row = _draft_child(db, world, table)
    must_refuse(db, "UPDATE " + table + " SET version_id = ? WHERE id = ?", (world.version, row),
                match="^version_immutable$")


@pytest.mark.parametrize("table", CHILDREN)
def test_a_draft_version_stays_fully_editable_for_every_child_table(db, world, table):
    """The control group of the matrix: the draft of the other definition accepts insert, update and delete."""
    row = _draft_child(db, world, table)
    column = "label" if table == "transition_def" else "name"
    db.execute("UPDATE " + table + " SET " + column + " = 'שונה' WHERE id = ?", (row,))
    db.execute("DELETE FROM " + table + " WHERE id = ?", (row,))
    assert count(db, table, "id = ?", (row,)) == 0


def test_stage_required_field_follows_the_version_lock(db, world):
    must_refuse(db, "INSERT INTO stage_required_field(stage_id, field_id) VALUES (?, ?)",
                (world.s3, world.field), match="^version_immutable$")
    must_refuse(db, "DELETE FROM stage_required_field WHERE stage_id = ?", (world.s1,), match="^version_immutable$")
    must_refuse(db, "UPDATE stage_required_field SET stage_id = ? WHERE stage_id = ?", (world.s2, world.s1),
                match="^version_immutable$")


# -------------------- HIGH 2: a child row may only point at a stage of ITS OWN version (draft or not)

CROSS = ["gate_def", "deliverable_def", "step_template"]


def _cross_insert(table, version_id, stage_id):
    return {
        "gate_def": ("INSERT INTO gate_def(uid,version_id,stage_id,kind,name) VALUES(?,?,?,'approval','שער')",
                     (uuid.uuid4().hex, version_id, stage_id)),
        "deliverable_def": ("INSERT INTO deliverable_def(uid,version_id,stage_id,name) VALUES(?,?,?,'תוצר')",
                            (uuid.uuid4().hex, version_id, stage_id)),
        "step_template": ("INSERT INTO step_template(uid,version_id,stage_id,name) VALUES(?,?,?,'צעד')",
                          (uuid.uuid4().hex, version_id, stage_id)),
    }[table]


def _draft_stage_of_third_definition(db) -> int:
    definition = ins(db, "workflow_definition", name="תהליך ג " + uuid.uuid4().hex[:4])
    version = ins(db, "workflow_version", definition_id=definition, version_no=1)
    return ins(db, "stage_def", version_id=version, stage_key="intake", name="שלב")


@pytest.mark.parametrize("table", CROSS)
def test_a_child_cannot_be_inserted_with_a_version_id_different_from_its_stages_version(db, world, table):
    """Both versions are drafts of different definitions: only the same-version rule can refuse this."""
    sql, params = _cross_insert(table, world.other_version, world.o1)
    db.execute(sql, params)  # control: matching version and stage is fine
    sql, params = _cross_insert(table, world.other_version, _draft_stage_of_third_definition(db))
    n = count(db, table)
    must_refuse(db, sql, params, match="^child_version_mismatch$")
    assert count(db, table) == n


@pytest.mark.parametrize("table", CROSS)
def test_a_child_cannot_be_attached_to_a_published_stage_through_a_draft_version_id(db, world, table):
    """The exploit: version_id = a draft (so the version lock passes) but stage_id = a stage of the published
    version. The row would then belong to the locked flow."""
    sql, params = _cross_insert(table, world.other_version, world.s3)
    n = count(db, table)
    must_refuse(db, sql, params, match="^child_version_mismatch$")
    assert count(db, table) == n


@pytest.mark.parametrize("table", CROSS)
def test_a_child_cannot_be_moved_to_another_versions_stage_or_version_by_update(db, world, table):
    sql, params = _cross_insert(table, world.other_version, world.o1)
    db.execute(sql, params)
    row = db.execute("SELECT max(id) FROM " + table).fetchone()[0]
    foreign_stage = _draft_stage_of_third_definition(db)
    for column, value in (("stage_id", foreign_stage), ("stage_id", world.s3), ("version_id", world.version)):
        before = row_of(db, table, row)
        must_refuse(db, "UPDATE " + table + " SET " + column + " = ? WHERE id = ?", (value, row),
                    match="^(child_version_mismatch|version_immutable)$")
        assert row_of(db, table, row) == before


def test_a_transition_cannot_join_stages_of_another_version(db, world):
    must_refuse(db, "INSERT INTO transition_def(uid,version_id,from_stage_id,to_stage_id,kind) VALUES(?,?,?,?,'skip')",
                (uuid.uuid4().hex, world.other_version, world.o1, world.s2), match="^transition_version_mismatch$")


def test_a_stage_keeps_its_version(db, world):
    third = db.execute("SELECT version_id FROM stage_def WHERE id = ?",
                       (_draft_stage_of_third_definition(db),)).fetchone()[0]
    must_refuse(db, "UPDATE stage_def SET version_id = ? WHERE id = ?", (third, world.o2),
                match="^stage_version_immutable$")


def test_a_non_existing_stage_is_a_foreign_key_error_not_a_trigger_error(db, world):
    for table in CROSS:
        sql, params = _cross_insert(table, world.other_version, 9_999_999)
        must_refuse(db, sql, params, match="FOREIGN KEY")


# ===================================================================== delete guards, existence, RESTRICT


def test_hard_deleting_a_task_or_project_with_history_is_refused_and_without_history_it_cleans_its_comments(db):
    with_progress, with_deadline = ins(db, "task", title="א"), ins(db, "task", title="ב")
    ins(db, "progress_history", entity_kind="task", entity_id=with_progress, occurred_at=NOW, percent=5,
        basis="steps")
    ins(db, "deadline_history", entity_kind="task", entity_id=with_deadline, occurred_at=NOW, field="current_due",
        old_value=None, new_value="2026-02-01", reason="x", actor_label="a")
    ins(db, "comment", entity_kind="task", entity_id=with_progress, body="הערה", author_label="בודק")
    must_refuse(db, "DELETE FROM task WHERE id = ?", (with_progress,), match="^has_history$")
    must_refuse(db, "DELETE FROM task WHERE id = ?", (with_deadline,), match="^has_history$")
    assert count(db, "comment", "entity_id = ?", (with_progress,)) == 1
    free = ins(db, "project", name="פ")
    ins(db, "comment", entity_kind="project", entity_id=free, body="הערה", author_label="בודק")
    db.execute("DELETE FROM project WHERE id = ?", (free,))
    assert count(db, "comment", "entity_kind = 'project' AND entity_id = ?", (free,)) == 0
    with_history = ins(db, "project", name="פ2")
    ins(db, "progress_history", entity_kind="project", entity_id=with_history, occurred_at=NOW, percent=5,
        basis="steps")
    must_refuse(db, "DELETE FROM project WHERE id = ?", (with_history,), match="^has_history$")


def test_history_and_comments_must_name_an_existing_entity(db):
    must_refuse(db, "INSERT INTO progress_history(entity_kind,entity_id,occurred_at,percent,basis) "
                    "VALUES('task',4242,?,5,'steps')", (NOW,), match="^entity_missing$")
    task_id = ins(db, "task", title="משימה")
    comment_id = ins(db, "comment", entity_kind="task", entity_id=task_id, body="הערה", author_label="בודק")
    must_refuse(db, "UPDATE comment SET entity_id = 4242 WHERE id = ?", (comment_id,), match="^entity_missing$")
    with pytest.raises(sqlite3.IntegrityError, match="^entity_missing$"):
        ins(db, "comment", entity_kind="project", entity_id=4242, body="x", author_label="בודק")


@pytest.mark.parametrize("foreign_keys", ["ON", "OFF"])
def test_a_choice_cannot_be_deleted_even_when_foreign_keys_are_off(db, world, foreign_keys):
    unused = ins(db, "field_choice", field_id=world.choice_field, key="b2", label="אחר")
    db.execute("INSERT INTO task_field_value(task_id, field_id, v_choice_id) VALUES (?, ?, ?)",
               (world.task, world.choice_field, world.choice))
    db.execute("PRAGMA foreign_keys=" + foreign_keys)
    must_refuse(db, "DELETE FROM field_choice WHERE id = ?", (unused,), match="choice_archive_only")
    must_refuse(db, "DELETE FROM field_choice WHERE id = ?", (world.choice,), match="FOREIGN KEY|choice_in_use")
    assert count(db, "field_choice", "id IN (?, ?)", (unused, world.choice)) == 2


def test_deleting_a_whole_work_type_still_removes_its_fields_and_choices_by_cascade(db):
    wt = ins(db, "work_type", name="עם שדות")
    f = ins(db, "field_definition", work_type_id=wt, key="k1", label="שדה", data_type="choice")
    ins(db, "field_choice", field_id=f, key="c1", label="ערך")
    db.execute("DELETE FROM work_type WHERE id = ?", (wt,))
    assert count(db, "field_definition", "id = ?", (f,)) == 0 and count(db, "field_choice", "field_id = ?", (f,)) == 0


def test_a_work_type_in_use_by_a_task_or_project_cannot_be_deleted(db, world):
    ins(db, "task", title="משימה בסוג", work_type_id=world.wt)
    must_refuse(db, "DELETE FROM work_type WHERE id = ?", (world.wt,), match="FOREIGN KEY")
    other = ins(db, "work_type", name="סוג פרויקט")
    ins(db, "project", name="פרויקט בסוג", work_type_id=other)
    must_refuse(db, "DELETE FROM work_type WHERE id = ?", (other,), match="FOREIGN KEY")


# ============================================================================ key alphabet vs services

KEY_SAMPLES = ["ab", "a1", "temp_c", "f12", "x_y_z", "a" * 64, "a", "9", "9x", "ab_", "0_a", "", "A", "aB", "1a",
               "_a", "a-b", "a b", "a.b", "א", "aא", "a\n", "a\x00b", " a", "a "]


@pytest.mark.parametrize("key", KEY_SAMPLES)
def test_the_field_key_check_is_at_least_as_permissive_as_the_service_and_exactly_the_documented_alphabet(
        db, world, key):
    db_ok = accepts(db, lambda: ins(db, "field_definition", work_type_id=world.wt, key=key, label="שדה",
                                    data_type="text"))
    if KEY_RE.fullmatch(key):
        assert db_ok, f"the service accepts {key!r} but the database refuses it"
    assert db_ok == bool(re.fullmatch(r"[a-z][a-z0-9_]*", key)), key


@pytest.mark.parametrize("key", KEY_SAMPLES)
def test_the_choice_key_check_uses_the_letter_or_digit_alphabet(db, world, key):
    db_ok = accepts(db, lambda: ins(db, "field_choice", field_id=world.choice_field, key=key, label="ערך"))
    if CHOICE_KEY_RE.fullmatch(key):
        assert db_ok, f"the service accepts {key!r} but the database refuses it"
    assert db_ok == bool(re.fullmatch(r"[a-z0-9][a-z0-9_]*", key)), key


# ============================================================ CHECK families (one representative of each)

BLANKS = ["", " ", "\t", "\n", " ", "　", "   "]


@pytest.mark.parametrize("blank", BLANKS)
def test_names_labels_and_bodies_refuse_every_kind_of_blank(db, world, blank):
    attempts = {
        "person.display_name": lambda: ins(db, "person", display_name=blank),
        "task.title": lambda: ins(db, "task", title=blank),
        "project.name": lambda: ins(db, "project", name=blank),
        "work_type.name": lambda: ins(db, "work_type", name=blank),
        "field_definition.label": lambda: ins(db, "field_definition", work_type_id=world.wt, key="zz", label=blank,
                                              data_type="text"),
        "comment.body": lambda: ins(db, "comment", entity_kind="task", entity_id=world.task, body=blank,
                                     author_label="בודק"),
        "workflow_definition.name": lambda: ins(db, "workflow_definition", name=blank),
        "stage_def.name": lambda: ins(db, "stage_def", version_id=world.other_version, stage_key="zz", name=blank),
    }
    accepted = [label for label, attempt in attempts.items() if accepts(db, attempt)]
    assert accepted == [], f"blank {blank!r} was accepted by {accepted}"


@pytest.mark.parametrize("value", [float("inf"), -float("inf"), 1e16, 1e300])
def test_efforts_weights_and_step_weights_refuse_non_finite_and_absurd_numbers(db, world, value):
    attempts = {
        "task.estimated_effort_h": lambda: ins(db, "task", title="א", estimated_effort_h=value),
        "task.agg_weight": lambda: ins(db, "task", title="ב", agg_weight=value),
        "step.weight": lambda: ins(db, "step", task_id=world.task, name="צעד", weight=value),
    }
    accepted = [label for label, attempt in attempts.items() if accepts(db, attempt)]
    assert accepted == [], f"{value!r} was accepted by {accepted}"


@pytest.mark.parametrize("value", [float("inf"), -float("inf"), 0, -1, 0.0])
def test_a_step_template_weight_is_positive_and_finite(db, world, value):
    assert not accepts(db, lambda: ins(db, "step_template", version_id=world.other_version, stage_id=world.o1,
                                       name="צעד", weight=value))


@pytest.mark.parametrize("value", [5e-324, 1e-300, 1.0, 1e16, 1e300, 1.7976931348623157e308])
def test_a_step_template_weight_keeps_the_whole_finite_range_the_definition_service_accepts(db, world, value):
    """The step weight of a RUNNING step is bounded (1e15, above); the template weight is not, because the definition
    service and the workflow import/export accept every finite positive float and their tests pin it."""
    assert accepts(db, lambda: ins(db, "step_template", version_id=world.other_version, stage_id=world.o1,
                                   name="צעד", weight=value))


@pytest.mark.parametrize("stamp", ["", "garbage", "2026-02-30T08:00:00Z", "08:00:00", "2026-03-01",
                                   "2026-13-01T00:00:00Z"])
def test_history_timestamps_must_be_real_moments(db, world, stamp):
    must_refuse(db, "INSERT INTO progress_history(entity_kind,entity_id,occurred_at,percent,basis) "
                    "VALUES('task',?,?,5,'steps')", (world.task, stamp), match="CHECK")


@pytest.mark.parametrize("actor", ["", " ", "\t", "　"])
def test_history_tables_refuse_a_blank_actor(db, world, actor):
    must_refuse(db, "INSERT INTO deadline_history(entity_kind,entity_id,occurred_at,field,old_value,new_value,reason,"
                    "actor_label) VALUES('task',?,?,'current_due',NULL,'2026-02-01','x',?)",
                (world.task, NOW, actor), match="CHECK")
    must_refuse(db, "INSERT INTO transition_event(instance_id,kind,occurred_at,actor_label) VALUES(?,'hold',?,?)",
                (world.instance, NOW, actor), match="CHECK")


@pytest.mark.parametrize("rules", ["[]", "5", '"x"', "null", "{", "", "true"])
def test_field_rules_must_be_a_json_object(db, world, rules):
    must_refuse(db, "INSERT INTO field_definition(uid,work_type_id,key,label,data_type,rules_json,created_at,"
                    "updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, world.wt, "rk", "שדה", "number", rules, NOW, NOW), match="CHECK")
    ins(db, "field_definition", work_type_id=world.wt, key="rk", label="שדה", data_type="number",
        rules_json='{"min": 0}')


@pytest.mark.parametrize("status", ["published", "retired"])
def test_a_workflow_version_cannot_be_inserted_directly_in_a_locked_state(db, world, status):
    must_refuse(db, "INSERT INTO workflow_version(uid,definition_id,version_no,status,published_at,created_at) "
                    "VALUES(?,?,7,?,?,?)", (uuid.uuid4().hex, world.other_definition, status, NOW, NOW),
                match="^version_bad_transition$")


def test_a_migration_row_must_describe_a_real_move(db, world):
    other_task = ins(db, "task", title="משימה נוספת")
    instance = ins(db, "workflow_instance", task_id=other_task, version_id=world.version, started_at=NOW)
    db.execute("UPDATE workflow_version SET status='published', published_at=? WHERE id=?", (NOW,
               world.other_version))
    insert = ("INSERT INTO workflow_migration(instance_id,from_version_id,to_version_id,applied_at,actor_label,"
              "plan_json) VALUES (?,?,?,?,'בודק','{}')")
    must_refuse(db, insert, (instance, world.version, world.version, NOW), match="^migration_noop$")
    must_refuse(db, insert, (instance, world.version, world.other_version, NOW),
                match="^migration_definition_mismatch$")
    must_refuse(db, insert, (instance, world.v2, world.version, NOW), match="^migration_not_current$")
    db.execute("UPDATE workflow_version SET status='retired' WHERE id=?", (world.v2,))
    must_refuse(db, insert, (instance, world.version, world.v2, NOW), match="^version_not_published$")


# =================================================================================== migration plumbing


def test_finalize_runs_inside_the_migration_transaction_and_only_when_something_is_pending():
    conn = memory_connection()
    calls: list[tuple[bool, list[int]]] = []

    def finalize(c, applied):
        calls.append((c.in_transaction, list(applied)))
        c.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('seeded', 'true')")

    try:
        applied = migrate(conn, finalize=finalize)
        assert applied == list(range(1, latest_version() + 1))
        assert calls == [(True, applied)]
        assert conn.execute("SELECT value_json FROM workspace_setting WHERE key='seeded'").fetchone()[0] == "true"
        assert migrate(conn, finalize=finalize) == [] and len(calls) == 1  # nothing pending: no hook call
    finally:
        conn.close()


def test_a_failing_finalize_hook_rolls_back_the_whole_upgrade():
    conn = memory_connection()

    def finalize(c, applied):
        c.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('seeded', 'true')")
        raise RuntimeError("seed exploded")

    try:
        with pytest.raises(RuntimeError, match="seed exploded"):
            migrate(conn, finalize=finalize)
        assert current_version(conn) == 0 and not conn.in_transaction
        assert conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == 0
        assert _pragma(conn, "foreign_keys") == 1  # restored after the failure
        migrate(conn)  # and the next attempt works
        assert current_version(conn) == latest_version()
    finally:
        conn.close()


def test_a_foreign_key_violation_left_by_the_finalize_hook_blocks_the_commit():
    conn = memory_connection()

    def finalize(c, applied):
        ins(c, "task", title="יתומה", project_id=9999)

    try:
        with pytest.raises(RMError):
            migrate(conn, finalize=finalize)
        assert current_version(conn) == 0
    finally:
        conn.close()


def test_the_pre_migration_backup_name_never_collides(tmp_path):
    database = tmp_path / "work.rmdb"
    stamp = datetime(2026, 3, 1, 12, 0, 0)
    first = backup_service.pre_migration_backup_path(database, 1, stamp)
    assert first.parent == tmp_path and ".pre-v1-20260301-120000" in first.name
    assert not first.exists()  # planning never creates it
    first.write_bytes(b"first")
    second = backup_service.pre_migration_backup_path(database, 1, stamp)
    assert second != first and second.name.endswith("-2" + BACKUP_EXT)
    second.write_bytes(b"second")
    third = backup_service.pre_migration_backup_path(database, 1, stamp)
    assert third.name.endswith("-3" + BACKUP_EXT)
    assert first.read_bytes() == b"first" and second.read_bytes() == b"second"
    assert backup_service.pre_migration_backup_path(database, 2, stamp) not in (first, second, third)


# ================================================================================ strict dates in services

NOT_DATES = ["2026-W01-1", "2026W011", "20260301", "2026-03-1", "2026-3-01", " 2026-03-01", "2026-03-01 ",
             "2026-03-01T00:00:00", "١٤٤٧-٠١-٠١", "2026-02-30", "0000-01-01",
             "2026-03-01\n", "2026-13-01", "abc"]


@pytest.mark.parametrize("value", NOT_DATES)
def test_check_date_rejects_everything_but_a_plain_iso_calendar_date(value):
    with pytest.raises(ValidationError) as err:
        check_date(value, field="due")
    assert err.value.code == "bad_date"


@pytest.mark.parametrize("value,expected", [("2026-03-01", "2026-03-01"), ("2024-02-29", "2024-02-29"),
                                            ("0001-01-01", "0001-01-01"), (None, None), ("", None)])
def test_check_date_accepts_calendar_dates_and_blank(value, expected):
    assert check_date(value, field="due") == expected


@pytest.mark.parametrize("value", ["2026-03-01", "2024-02-29", "2026-02-29", "2026-W01-1", "20260301", "2026-3-1",
                                   "2026-03-01 ", "0001-01-01", "9999-12-31", "2026-04-31"])
def test_the_service_and_the_database_agree_on_what_a_date_is(db, value):
    try:
        check_date(value, field="due")
        service_ok = True
    except ValidationError:
        service_ok = False
    assert accepts(db, lambda: ins(db, "task", title="תאריך", current_due=value)) == service_ok
