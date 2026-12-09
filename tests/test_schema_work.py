"""Adversarial raw-SQL tests of the work-model schema (migration m0002_work).

Every test talks to SQLite directly, through the same connection helpers the application uses
(``memory_connection`` = foreign_keys ON; real ``.rmdb`` workspaces from ``tests/conftest.py`` for the file-level
checks), and tries the illegal statement a buggy service, an import or a user with a SQL console could issue.

Naming convention
* ``test_<invariant>``: the schema guarantees it and the test proves it (it must stay green).
* Tests whose docstring starts with "Regression guard (was <severity>)" were written as failing ``test_BUG_*``
  tests that proved a defect; the foundation work fixed each one (m0002/m0003, ``database/connection.py``), so they
  were renamed and now pin the fix. The docstring keeps the original reproducer.
* Further guarantees of the foundation (pragma on every connection, REPLACE guards, immutability matrix, ...) are
  in ``tests/test_db_foundation.py``.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from collections.abc import Callable

import pytest

from researchmanager.core import constants as C
from researchmanager.database.connection import memory_connection, rm_norm
from researchmanager.database.migrate import integrity_check, migrate

NOW = "2026-03-01T08:00:00.000000Z"

# ============================================================================================ helpers

_COLUMNS: dict[str, frozenset[str]] = {}


def _columns(conn: sqlite3.Connection, table: str) -> frozenset[str]:
    cols = _COLUMNS.get(table)
    if cols is None:
        cols = frozenset(r["name"] for r in conn.execute("SELECT name FROM pragma_table_info(?)", (table,)))
        _COLUMNS[table] = cols
    return cols


def ins(conn: sqlite3.Connection, table: str, **values: object) -> int:
    """Raw parameterized INSERT. Fills uid / timestamps / *_norm when the table has them. Returns lastrowid."""
    cols = _columns(conn, table)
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


def count(conn, table, where="1=1", params=()):
    return conn.execute("SELECT count(*) FROM " + table + " WHERE " + where, params).fetchone()[0]


def accepted_among(conn, attempts):
    """Run each ``(label, callable)`` inside a savepoint, undo it, and return the labels the schema ACCEPTED."""
    accepted = []
    for label, attempt in attempts:
        conn.execute("SAVEPOINT probe")
        try:
            attempt()
        except sqlite3.IntegrityError:
            pass
        else:
            accepted.append(label)
        conn.execute("ROLLBACK TO probe")
        conn.execute("RELEASE probe")
    return accepted


def person(conn, name="דנה כהן", **kw):
    return ins(conn, "person", display_name=name, **kw)


def project(conn, name="פרויקט", parent=None, **kw):
    return ins(conn, "project", name=name, parent_id=parent, **kw)


def task(conn, title="משימה", project_id=None, **kw):
    return ins(conn, "task", title=title, project_id=project_id, **kw)


def step(conn, task_id, name="צעד", **kw):
    return ins(conn, "step", task_id=task_id, name=name, **kw)


def work_type(conn, name=None, **kw):
    return ins(conn, "work_type", name=name or "סוג " + uuid.uuid4().hex[:6], **kw)


def field(conn, wt, key, data_type, **kw):
    return ins(conn, "field_definition", work_type_id=wt, key=key, label="שדה " + key, data_type=data_type, **kw)


def choice(conn, field_id, key="a1", **kw):
    return ins(conn, "field_choice", field_id=field_id, key=key, label="אפשרות " + key, **kw)


def subject(conn, name="נושא", parent=None, **kw):
    return ins(conn, "subject", name=name, parent_id=parent, **kw)


def entity_of(conn, kind):
    """An existing task/project id: comments and histories must point at a real entity (``entity_missing``).
    Any other ``kind`` is a malformed row on purpose; its CHECK refusal comes before the existence trigger."""
    return {"task": task, "project": project}.get(kind, lambda c: 1)(conn)


@pytest.fixture
def db():
    conn = memory_connection()
    migrate(conn)
    yield conn
    conn.close()


def check_values(conn: sqlite3.Connection, table: str, column: str) -> set[str]:
    """The literal values of ``<column> IN ('a','b',...)`` in the table's DDL."""
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
    match = re.search(r"\b" + column + r"\s+IN\s*\(([^)]*)\)", sql)
    assert match, f"{table}.{column}: no IN (...) CHECK found"
    return set(re.findall(r"'([^']*)'", match.group(1)))


# Every table created by m0001/m0002/m0003 (used to scope structural assertions).
WORK_TABLES = (
    "person category subject tag priority_level status_label work_type field_definition field_choice project "
    "project_member project_relation project_tag task task_member task_tag step task_dependency comment "
    "task_field_value project_field_value task_field_choice project_field_choice progress_history "
    "deadline_history deadline_policy"
).split()
WORKFLOW_TABLES = (
    "workflow_definition workflow_version stage_def stage_required_field transition_def gate_def "
    "deliverable_def step_template workflow_instance workflow_migration stage_instance transition_event "
    "gate_decision deliverable_instance"
).split()
CORE_TABLES = ["meta", "schema_migration", "workspace_setting", "audit_log"]
KNOWN_TABLES = set(WORK_TABLES) | set(WORKFLOW_TABLES) | set(CORE_TABLES)

def _tables_with_column(column: str) -> list[str]:
    conn = memory_connection()
    try:
        migrate(conn)
        names = [r["name"] for r in conn.execute("PRAGMA table_list") if not r["name"].startswith("sqlite_")]
        return sorted(n for n in names if column in _columns(conn, n))
    finally:
        conn.close()


UID_TABLES = _tables_with_column("uid")

EXPECTED_WITHOUT_ROWID = {
    "meta", "workspace_setting", "project_member", "project_relation", "project_tag", "task_member", "task_tag",
    "task_dependency", "task_field_value", "project_field_value", "task_field_choice", "project_field_choice",
    "stage_required_field",
}


# ========================================================================================= structure


def _all_tables(conn):
    return [r for r in conn.execute("PRAGMA table_list") if not r["name"].startswith("sqlite_") and r["type"] == "table"]


def test_every_table_is_strict(db):
    tables = _all_tables(db)
    assert KNOWN_TABLES <= {r["name"] for r in tables}
    assert [r["name"] for r in tables if not r["strict"]] == []


def test_without_rowid_tables_are_exactly_the_join_and_key_value_tables(db):
    actual = {r["name"] for r in _all_tables(db) if r["wr"]}
    assert actual & KNOWN_TABLES == EXPECTED_WITHOUT_ROWID


@pytest.mark.parametrize("table", sorted(EXPECTED_WITHOUT_ROWID))
def test_without_rowid_tables_have_no_rowid_column(db, table):
    with pytest.raises(sqlite3.OperationalError, match="no such column: rowid"):
        db.execute("SELECT rowid FROM " + table)


def test_entity_tables_use_autoincrement_so_ids_are_never_reused(db):
    for table in ("person", "category", "subject", "tag", "priority_level", "status_label", "work_type",
                  "field_definition", "field_choice", "project", "task", "step", "comment", "progress_history",
                  "deadline_history", "deadline_policy"):
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
        assert "INTEGER PRIMARY KEY AUTOINCREMENT" in sql, table


@pytest.mark.parametrize(
    "table,make",
    [("person", person), ("category", lambda c: ins(c, "category", name="ק")), ("task", task), ("project", project),
     ("step", lambda c: step(c, task(c)))],
)
def test_deleted_ids_are_never_handed_out_again(db, table, make):
    first = make(db)
    db.execute("DELETE FROM " + table + " WHERE id = ?", (first,))
    assert make(db) > first


def test_every_entity_table_has_a_stable_uid_and_only_join_tables_do_not():
    assert set(UID_TABLES) >= {"person", "category", "subject", "tag", "priority_level", "status_label", "work_type",
                               "field_definition", "field_choice", "project", "task", "step", "comment",
                               "workflow_definition", "workflow_version", "stage_def", "transition_def", "gate_def",
                               "deliverable_def", "step_template", "workflow_instance", "stage_instance",
                               "gate_decision", "deliverable_instance"}
    assert not set(UID_TABLES) & EXPECTED_WITHOUT_ROWID


@pytest.mark.parametrize("table", UID_TABLES)
def test_every_stable_uid_column_is_unique_and_not_null(db, table):
    cols = {r["name"]: r for r in db.execute("SELECT * FROM pragma_table_info(?)", (table,))}
    assert cols["uid"]["notnull"] == 1
    unique_columns = set()
    for index in db.execute("SELECT * FROM pragma_index_list(?)", (table,)):
        if index["unique"] and not index["partial"]:
            names = [r["name"] for r in db.execute("SELECT name FROM pragma_index_info(?)", (index["name"],))]
            if len(names) == 1:
                unique_columns.add(names[0])
    assert "uid" in unique_columns


def test_duplicate_uid_is_refused(db):
    ins(db, "task", uid="same", title="א")
    must_refuse(db, "INSERT INTO task(uid,title,title_norm,created_at,updated_at) VALUES('same','ב','ב',?,?)",
                (NOW, NOW), match="UNIQUE constraint failed: task.uid")


@pytest.mark.parametrize("missing", ["created_at", "updated_at", "uid", "title_norm", "title"])
def test_task_required_columns_cannot_be_omitted(db, missing):
    values = {"uid": "u", "title": "t", "title_norm": "t", "created_at": NOW, "updated_at": NOW}
    del values[missing]
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    must_refuse(db, "INSERT INTO task (" + names + ") VALUES (" + marks + ")", list(values.values()),
                match="NOT NULL constraint failed")


# Expected foreign keys: (table, column) -> (parent, on_delete). Anything else in these tables fails the test.
# The decision (m0002 comments): classification labels (category/subject/priority/status label) are SET NULL, the
# work keeps its own execution state; a WORK TYPE in use is RESTRICTed (it owns fields and a process), as are people
# in a role, tags in use and field definitions/choices with values.
WORK_FKS: dict[tuple[str, str], tuple[str, str]] = {
    ("subject", "parent_id"): ("subject", "RESTRICT"),
    ("work_type", "default_category_id"): ("category", "SET NULL"),
    ("work_type", "default_workflow_id"): ("workflow_definition", "SET NULL"),
    ("field_definition", "work_type_id"): ("work_type", "CASCADE"),
    ("field_choice", "field_id"): ("field_definition", "CASCADE"),
    ("project", "parent_id"): ("project", "RESTRICT"),
    ("project", "category_id"): ("category", "SET NULL"),
    ("project", "work_type_id"): ("work_type", "RESTRICT"),
    ("project", "subject_id"): ("subject", "SET NULL"),
    ("project", "priority_id"): ("priority_level", "SET NULL"),
    ("project", "status_label_id"): ("status_label", "SET NULL"),
    ("project_member", "project_id"): ("project", "CASCADE"),
    ("project_member", "person_id"): ("person", "RESTRICT"),
    ("project_relation", "project_id"): ("project", "CASCADE"),
    ("project_relation", "related_id"): ("project", "CASCADE"),
    ("project_tag", "project_id"): ("project", "CASCADE"),
    ("project_tag", "tag_id"): ("tag", "RESTRICT"),
    ("task", "project_id"): ("project", "RESTRICT"),
    ("task", "category_id"): ("category", "SET NULL"),
    ("task", "work_type_id"): ("work_type", "RESTRICT"),
    ("task", "subject_id"): ("subject", "SET NULL"),
    ("task", "priority_id"): ("priority_level", "SET NULL"),
    ("task", "status_label_id"): ("status_label", "SET NULL"),
    ("task_member", "task_id"): ("task", "CASCADE"),
    ("task_member", "person_id"): ("person", "RESTRICT"),
    ("task_tag", "task_id"): ("task", "CASCADE"),
    ("task_tag", "tag_id"): ("tag", "RESTRICT"),
    ("step", "task_id"): ("task", "CASCADE"),
    ("step", "assignee_id"): ("person", "SET NULL"),
    ("task_dependency", "predecessor_id"): ("task", "CASCADE"),
    ("task_dependency", "successor_id"): ("task", "CASCADE"),
    ("task_field_value", "task_id"): ("task", "CASCADE"),
    ("task_field_value", "field_id"): ("field_definition", "RESTRICT"),
    ("task_field_value", "v_person_id"): ("person", "RESTRICT"),
    ("task_field_value", "v_choice_id"): ("field_choice", "RESTRICT"),
    ("project_field_value", "project_id"): ("project", "CASCADE"),
    ("project_field_value", "field_id"): ("field_definition", "RESTRICT"),
    ("project_field_value", "v_person_id"): ("person", "RESTRICT"),
    ("project_field_value", "v_choice_id"): ("field_choice", "RESTRICT"),
    ("task_field_choice", "task_id"): ("task", "CASCADE"),
    ("task_field_choice", "field_id"): ("field_definition", "RESTRICT"),
    ("task_field_choice", "choice_id"): ("field_choice", "RESTRICT"),
    ("project_field_choice", "project_id"): ("project", "CASCADE"),
    ("project_field_choice", "field_id"): ("field_definition", "RESTRICT"),
    ("project_field_choice", "choice_id"): ("field_choice", "RESTRICT"),
}


def _actual_fks(conn, tables):
    out = {}
    for table in tables:
        for fk in conn.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,)):
            out[(table, fk["from"])] = (fk["table"], fk["on_delete"], fk["on_update"], fk["to"])
    return out


def test_work_model_foreign_keys_are_exactly_the_documented_set(db):
    actual = _actual_fks(db, WORK_TABLES)
    assert set(actual) == set(WORK_FKS), (set(actual) ^ set(WORK_FKS))
    for key, (parent, action) in WORK_FKS.items():
        got_parent, got_action, on_update, target = actual[key]
        assert got_parent == parent, key
        assert re.fullmatch(action, got_action), (key, got_action)
        assert on_update == "NO ACTION", f"{key}: ids must not be updatable while referenced"
        assert target == "id", key


def test_no_foreign_key_cascades_into_or_nulls_an_append_only_table(db):
    append_only = ("audit_log", "progress_history", "deadline_history", "transition_event", "gate_decision",
                   "workflow_migration")
    for table in append_only:
        for fk in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,)):
            assert fk["on_delete"] in ("RESTRICT", "NO ACTION"), (table, fk["from"])
    for table in KNOWN_TABLES:
        for fk in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,)):
            if fk["table"] in append_only:
                assert fk["on_delete"] in ("RESTRICT", "NO ACTION"), (table, fk["from"])


def test_fresh_schema_passes_every_sqlite_self_check(db):
    assert integrity_check(db)
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1


# --------------------------------------------------------- constants and schema must describe the same sets

CONSTANT_COLUMNS = [
    ("STATES", C.STATES, "task", "state"),
    ("STATES", C.STATES, "project", "state"),
    ("STATES", C.STATES, "status_label", "semantic"),
    ("PROGRESS_MODES", C.PROGRESS_MODES, "task", "progress_mode"),
    ("PROGRESS_MODES", C.PROGRESS_MODES, "work_type", "default_progress_mode"),
    ("PROJECT_PROGRESS_BASIS", C.PROJECT_PROGRESS_BASIS, "project", "progress_basis"),
    ("PROJECT_WEIGHTING", C.PROJECT_WEIGHTING, "project", "progress_weighting"),
    ("STEP_STATES", C.STEP_STATES, "step", "state"),
    ("PROJECT_ROLES", C.PROJECT_ROLES, "project_member", "role"),
    ("TASK_ROLES", C.TASK_ROLES, "task_member", "role"),
    ("DEP_KINDS", C.DEP_KINDS, "task_dependency", "kind"),
    ("FIELD_TYPES", C.FIELD_TYPES, "field_definition", "data_type"),
    ("DATE_FIELDS", C.DATE_FIELDS, "deadline_history", "field"),
    ("STAGE_STATUSES", C.STAGE_STATUSES, "stage_instance", "status"),
    ("TRANSITION_KINDS", C.TRANSITION_KINDS, "transition_def", "kind"),
    ("GATE_KINDS", C.GATE_KINDS, "gate_def", "kind"),
    ("VERSION_STATUSES", C.VERSION_STATUSES, "workflow_version", "status"),
]


@pytest.mark.parametrize("name,values,table,column", CONSTANT_COLUMNS, ids=lambda v: v if isinstance(v, str) else "")
def test_constants_match_the_schema_check_constraints_exactly(db, name, values, table, column):
    assert check_values(db, table, column) == set(values), f"core/constants.py {name} drifted from {table}.{column}"


def test_state_groups_partition_the_states():
    assert set(C.OPEN_STATES) | set(C.DONE_STATES) | set(C.INACTIVE_STATES) == set(C.STATES)
    assert not set(C.OPEN_STATES) & set(C.DONE_STATES)
    assert not set(C.INACTIVE_STATES) & set(C.DONE_STATES)
    assert "archived" not in C.STATES  # archived_at is independent of the execution state


def test_date_field_constant_names_real_date_columns_on_task_and_project(db):
    for table in ("task", "project"):
        assert set(C.DATE_FIELDS) <= _columns(db, table)


def test_field_value_columns_constant_matches_the_value_tables(db):
    for table in ("task_field_value", "project_field_value"):
        assert set(C.FIELD_VALUE_COLUMN.values()) <= _columns(db, table)
    assert "multichoice" not in C.FIELD_VALUE_COLUMN  # multichoice lives in *_field_choice
    assert set(C.FIELD_VALUE_COLUMN) | {"multichoice"} == set(C.FIELD_TYPES)


def test_single_role_constant_has_a_unique_partial_index(db):
    assert C.SINGLE_ROLE == {"project": "leader", "task": "owner"}
    for kind, index in (("project", "ux_project_leader"), ("task", "ux_task_owner")):
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (index,)).fetchone()[0]
        assert "UNIQUE" in sql and "'" + C.SINGLE_ROLE[kind] + "'" in sql


# =============================================================================================== dates

VALID_DATES = ["1970-01-01", "2026-01-01", "2026-12-31", "2024-02-29", "2000-02-29", "2028-02-29", "9999-12-31"]
INVALID_DATES = [
    "2026-02-30", "2026-02-29", "2025-02-29", "1900-02-29", "2100-02-29", "2026-04-31", "2026-06-31",
    "2026-13-01", "2026-00-10", "2026-01-00", "2026-01-32", "26-01-01", "2026-1-1", "2026/01/01", "01/02/2026",
    "2026-01-01T10:00:00", "2026-01-01 10:00", "2026-01-01 ", " 2026-01-01", "2026-01-01\n", "", "tomorrow",
    "2026-W01-1", "20260101", "2026-01", "2026", "10000-01-01", "+2026-01-01", "2026-01-01Z",
]


def _entity_date(table):
    return lambda col: (lambda c, v: ins(c, table, **{("name" if table == "project" else "title"): "x", col: v}))


def _step_date(col):
    return lambda c, v: step(c, task(c), **{col: v})


def _value_date(owner):
    def make(c, v):
        wt = work_type(c)
        fid = field(c, wt, "dt", "date")
        entity = project(c) if owner == "project" else task(c)
        ins(c, owner + "_field_value", **{owner + "_id": entity, "field_id": fid, "v_date": v})

    return make


DATE_TARGETS: dict[str, Callable] = {
    **{"task." + col: _entity_date("task")(col) for col in C.DATE_FIELDS},
    **{"project." + col: _entity_date("project")(col) for col in C.DATE_FIELDS},
    "step.start_date": _step_date("start_date"),
    "step.due_date": _step_date("due_date"),
    "task_field_value.v_date": _value_date("task"),
    "project_field_value.v_date": _value_date("project"),
}


@pytest.mark.parametrize("target", DATE_TARGETS)
@pytest.mark.parametrize("value", VALID_DATES)
def test_real_calendar_dates_are_accepted(db, target, value):
    DATE_TARGETS[target](db, value)


@pytest.mark.parametrize("target", DATE_TARGETS)
@pytest.mark.parametrize("value", INVALID_DATES)
def test_impossible_or_non_iso_dates_are_refused(db, target, value):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        DATE_TARGETS[target](db, value)


@pytest.mark.parametrize("target", ["task.current_due", "project.planned_start", "step.due_date",
                                    "task_field_value.v_date"])
def test_the_literal_now_is_refused_without_an_integrity_error(db, target):
    """``date('now')`` is non-deterministic, which SQLite forbids inside a CHECK: the statement fails with an
    OperationalError (not an IntegrityError), so services must validate dates before writing (store.check_date)."""
    with pytest.raises(sqlite3.OperationalError, match="non-deterministic use of date"):
        DATE_TARGETS[target](db, "now")


@pytest.mark.parametrize("value", [20260101, 2026.0101, b"2026-01-01"], ids=["int", "real", "blob"])
def test_non_text_dates_are_refused(db, value):
    with pytest.raises(sqlite3.IntegrityError):
        DATE_TARGETS["task.current_due"](db, value)


@pytest.mark.parametrize("column", C.DATE_FIELDS)
def test_dates_can_be_null_and_cleared(db, column):
    tid = task(db, **{column: "2026-05-05"})
    db.execute("UPDATE task SET " + column + " = NULL WHERE id = ?", (tid,))
    assert db.execute("SELECT " + column + " FROM task WHERE id=?", (tid,)).fetchone()[0] is None


def test_update_to_an_impossible_date_is_refused_and_leaves_the_row(db):
    tid = task(db, current_due="2026-05-05")
    must_refuse(db, "UPDATE task SET current_due = '2026-02-30' WHERE id = ?", (tid,), match="CHECK constraint")
    assert db.execute("SELECT current_due FROM task WHERE id=?", (tid,)).fetchone()[0] == "2026-05-05"


# ============================================================================================== enums


def _fresh_project_person(c):
    return project(c, "p" + uuid.uuid4().hex[:6]), person(c, "x" + uuid.uuid4().hex[:6])


def _member(table, entity):
    def make(c, value):
        e = (project if entity == "project" else task)(c, "e" + uuid.uuid4().hex[:6])
        ins(c, table, **{entity + "_id": e, "person_id": person(c), "role": value, "created_at": NOW})

    return make


def _dependency(c, value):
    ins(c, "task_dependency", predecessor_id=task(c), successor_id=task(c), kind=value)


def _policy(c, value):
    ins(c, "deadline_policy", scope=value, scope_id=None if value == "workspace" else 7)


def _field_type(c, value):
    field(c, work_type(c), "k_" + uuid.uuid4().hex[:6], value)


def _step_state(c, value):
    step(c, task(c), state=value, fraction=1 if value == "done" else 0)


ENUM_FACTORIES: dict[tuple[str, str], Callable] = {
    ("task", "state"): lambda c, v: task(c, state=v),
    ("project", "state"): lambda c, v: project(c, state=v),
    ("status_label", "semantic"): lambda c, v: ins(c, "status_label", name="s" + uuid.uuid4().hex[:6], semantic=v),
    ("task", "progress_mode"): lambda c, v: task(c, progress_mode=v),
    ("work_type", "default_progress_mode"): lambda c, v: work_type(c, default_progress_mode=v),
    ("project", "progress_basis"): lambda c, v: project(c, progress_basis=v),
    ("project", "progress_weighting"): lambda c, v: project(c, progress_weighting=v),
    ("step", "state"): _step_state,
    ("project_member", "role"): _member("project_member", "project"),
    ("task_member", "role"): _member("task_member", "task"),
    ("task_dependency", "kind"): _dependency,
    ("field_definition", "data_type"): _field_type,
    ("deadline_policy", "scope"): _policy,
    ("deadline_history", "field"): lambda c, v: ins(
        c, "deadline_history", entity_kind="task", entity_id=task(c), occurred_at=NOW, field=v, actor_label="x"),
    ("comment", "entity_kind"): lambda c, v: ins(
        c, "comment", entity_kind=v, entity_id=entity_of(c, v), author_label="x", body="b"),
    ("progress_history", "entity_kind"): lambda c, v: ins(
        c, "progress_history", entity_kind=v, entity_id=entity_of(c, v), occurred_at=NOW),
    ("deadline_history", "entity_kind"): lambda c, v: ins(
        c, "deadline_history", entity_kind=v, entity_id=entity_of(c, v), occurred_at=NOW, field="current_due",
        actor_label="x"),
}
ENUM_VALUES: dict[tuple[str, str], tuple[str, ...]] = {
    ("task", "state"): C.STATES,
    ("project", "state"): C.STATES,
    ("status_label", "semantic"): C.STATES,
    ("task", "progress_mode"): C.PROGRESS_MODES,
    ("work_type", "default_progress_mode"): C.PROGRESS_MODES,
    ("project", "progress_basis"): C.PROJECT_PROGRESS_BASIS,
    ("project", "progress_weighting"): C.PROJECT_WEIGHTING,
    ("step", "state"): C.STEP_STATES,
    ("project_member", "role"): C.PROJECT_ROLES,
    ("task_member", "role"): C.TASK_ROLES,
    ("task_dependency", "kind"): C.DEP_KINDS,
    ("field_definition", "data_type"): C.FIELD_TYPES,
    ("deadline_policy", "scope"): ("workspace", "project", "work_type", "task"),
    ("deadline_history", "field"): C.DATE_FIELDS,
    ("comment", "entity_kind"): ("task", "project"),
    ("progress_history", "entity_kind"): ("task", "project"),
    ("deadline_history", "entity_kind"): ("task", "project"),
}
WRONG_ENUM = ["archived", "done", "Not_Started", "NOT_STARTED", "", " ", "in progress", "owner ", "x", "0", "FS "]
_ENUM_CASES = [(t, c, v) for (t, c), values in ENUM_VALUES.items() for v in values]
_ENUM_BAD = [(t, c, v) for (t, c) in ENUM_VALUES for v in WRONG_ENUM if v not in ENUM_VALUES[(t, c)]]


@pytest.mark.parametrize("table,column,value", _ENUM_CASES, ids=lambda v: str(v))
def test_every_legal_enum_value_is_accepted(db, table, column, value):
    ENUM_FACTORIES[(table, column)](db, value)


@pytest.mark.parametrize("table,column,value", _ENUM_BAD, ids=lambda v: repr(v))
def test_every_illegal_enum_value_is_refused(db, table, column, value):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        ENUM_FACTORIES[(table, column)](db, value)


def test_task_role_cannot_be_used_on_a_project_and_vice_versa(db):
    for table, entity, foreign_role in (("project_member", "project", "owner"), ("task_member", "task", "leader")):
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            _member(table, entity)(db, foreign_role)


FLAG_COLUMNS = [
    ("work_type", "applies_task", lambda c, v: work_type(c, applies_task=v, applies_project=1)),
    ("work_type", "applies_project", lambda c, v: work_type(c, applies_project=v)),
    ("work_type", "applies_subproject", lambda c, v: work_type(c, applies_subproject=v)),
    ("work_type", "is_builtin", lambda c, v: work_type(c, is_builtin=v)),
    ("status_label", "is_default", lambda c, v: ins(c, "status_label", name="n" + uuid.uuid4().hex[:5],
                                                      semantic="blocked", is_default=v)),
    ("field_definition", "required", lambda c, v: field(c, work_type(c), "kk", "text", required=v)),
    ("task", "progress_partial", lambda c, v: task(c, progress_partial=v)),
    ("deadline_policy", "suppress_alerts", lambda c, v: ins(c, "deadline_policy", scope="workspace",
                                                             suppress_alerts=v)),
]


@pytest.mark.parametrize("table,column,make", FLAG_COLUMNS, ids=lambda v: v if isinstance(v, str) else "")
@pytest.mark.parametrize("value", [2, -1, 10])
def test_boolean_flag_columns_accept_only_zero_or_one(db, table, column, make, value):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        make(db, value)


@pytest.mark.parametrize("table,column,make", FLAG_COLUMNS, ids=lambda v: v if isinstance(v, str) else "")
@pytest.mark.parametrize("value", [0, 1])
def test_boolean_flag_columns_accept_zero_and_one(db, table, column, make, value):
    make(db, value)


def test_work_type_must_apply_to_at_least_one_entity(db):
    must_refuse(db, "INSERT INTO work_type(uid,name,name_norm,applies_task,applies_project,applies_subproject,"
                    "created_at,updated_at) VALUES('u','n','n',0,0,0,?,?)", (NOW, NOW),
                match="applies_task \\+ applies_project \\+ applies_subproject >= 1")
    for flags in ((1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 1)):
        work_type(db, applies_task=flags[0], applies_project=flags[1], applies_subproject=flags[2])
    wid = work_type(db)
    must_refuse(db, "UPDATE work_type SET applies_task=0 WHERE id=?", (wid,), match="CHECK constraint")


# =============================================================================================== ranges


def _prog_hist(col):
    return lambda c, v: ins(c, "progress_history", entity_kind="task", entity_id=task(c), occurred_at=NOW,
                            **{col: v})


def _policy_days(col):
    return lambda c, v: ins(c, "deadline_policy", scope="workspace", **{col: v})


RANGE_CASES: dict[str, tuple[Callable, list, list]] = {
    "task.estimated_duration_days": (lambda c, v: task(c, estimated_duration_days=v), [0, 0.5, 365], [-0.0001, -1]),
    "task.estimated_effort_h": (lambda c, v: task(c, estimated_effort_h=v), [0, 0.25, 1000], [-0.0001, -5]),
    "task.actual_effort_h": (lambda c, v: task(c, actual_effort_h=v), [0, 12.5], [-0.0001, -5]),
    "task.manual_percent": (lambda c, v: task(c, manual_percent=v), [0, 0.5, 50, 99.99, 100], [-0.01, 100.01, 101, -1]),
    "task.progress_pct": (lambda c, v: task(c, progress_pct=v), [0, 33.3, 100], [-0.01, 100.0001, 250]),
    "task.agg_weight": (lambda c, v: task(c, agg_weight=v), [0.0001, 1, 1000], [0, -0.0001, -1]),
    "project.budget_planned": (lambda c, v: project(c, budget_planned=v), [0, 10.5], [-0.01, -1000]),
    "project.budget_actual": (lambda c, v: project(c, budget_actual=v), [0, 10.5], [-0.01, -1000]),
    "project.effort_planned_h": (lambda c, v: project(c, effort_planned_h=v), [0, 8], [-0.01, -8]),
    "project.effort_actual_h": (lambda c, v: project(c, effort_actual_h=v), [0, 8], [-0.01, -8]),
    "project.progress_pct": (lambda c, v: project(c, progress_pct=v), [0, 50, 100], [-0.01, 100.01]),
    "priority_level.rank": (lambda c, v: ins(c, "priority_level", name="p", rank=v), [1, 2, 99], [0, -1]),
    "step.fraction": (lambda c, v: step(c, task(c), state="na", fraction=v), [0, 0.25, 1], [-0.001, 1.001, 2]),
    "step.weight": (lambda c, v: step(c, task(c), weight=v), [0.001, 1, 5.5], [0, -0.5, -1]),
    "deadline_policy.approaching_days": (_policy_days("approaching_days"), [0, 1, 30], [-1]),
    "deadline_policy.extended_days": (_policy_days("extended_days"), [0, 1, 30], [-1]),
    "progress_history.percent": (_prog_hist("percent"), [0, 12.5, 100], [-0.01, 100.01, 1000]),
}
_RANGE_OK = [(k, v) for k, (_, ok, _) in RANGE_CASES.items() for v in ok]
_RANGE_BAD = [(k, v) for k, (_, _, bad) in RANGE_CASES.items() for v in bad]


@pytest.mark.parametrize("case,value", _RANGE_OK, ids=lambda v: str(v))
def test_range_boundaries_inside_are_accepted(db, case, value):
    RANGE_CASES[case][0](db, value)


@pytest.mark.parametrize("case,value", _RANGE_BAD, ids=lambda v: str(v))
def test_range_boundaries_outside_are_refused(db, case, value):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        RANGE_CASES[case][0](db, value)


NOT_NULL_RANGE_COLUMNS = {"rank", "fraction", "approaching_days", "extended_days"}


@pytest.mark.parametrize("case", sorted(k for k in RANGE_CASES if k.split(".")[1] not in NOT_NULL_RANGE_COLUMNS))
def test_range_columns_allow_null_meaning_unknown(db, case):
    RANGE_CASES[case][0](db, None)


@pytest.mark.parametrize("case", sorted(k for k in RANGE_CASES if k.split(".")[1] in NOT_NULL_RANGE_COLUMNS))
def test_mandatory_range_columns_refuse_null(db, case):
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL constraint failed"):
        RANGE_CASES[case][0](db, None)


@pytest.mark.parametrize(
    "state,fraction,ok",
    [("open", 0, True), ("open", 0.5, True), ("open", 0.999, True), ("open", 1, False), ("done", 1, True),
     ("done", 0.99, False), ("done", 0, False), ("na", 0, True), ("na", 0.5, True), ("na", 1, True)],
)
def test_step_state_and_fraction_must_agree(db, state, fraction, ok):
    tid = task(db)
    if ok:
        step(db, tid, state=state, fraction=fraction)
    else:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            step(db, tid, state=state, fraction=fraction)


def test_step_update_cannot_create_a_contradictory_state(db):
    sid = step(db, task(db))
    must_refuse(db, "UPDATE step SET state='done' WHERE id=?", (sid,), match="CHECK constraint")
    db.execute("UPDATE step SET state='done', fraction=1 WHERE id=?", (sid,))
    must_refuse(db, "UPDATE step SET fraction=0.5 WHERE id=?", (sid,), match="CHECK constraint")
    db.execute("UPDATE step SET state='open', fraction=0.5 WHERE id=?", (sid,))


def test_step_fraction_default_and_state_default_are_open_zero(db):
    row = db.execute("SELECT state, fraction FROM step WHERE id=?", (step(db, task(db)),)).fetchone()
    assert (row["state"], row["fraction"]) == ("open", 0)


# ================================================================================ non-blank names

NAME_TARGETS: dict[str, Callable] = {
    "person.display_name": lambda c, v: ins(c, "person", display_name=v),
    "category.name": lambda c, v: ins(c, "category", name=v),
    "subject.name": lambda c, v: ins(c, "subject", name=v),
    "tag.name": lambda c, v: ins(c, "tag", name=v),
    "priority_level.name": lambda c, v: ins(c, "priority_level", name=v, rank=1),
    "status_label.name": lambda c, v: ins(c, "status_label", name=v, semantic="blocked"),
    "work_type.name": lambda c, v: ins(c, "work_type", name=v),
    "field_definition.label": lambda c, v: ins(c, "field_definition", work_type_id=work_type(c), key="kk",
                                                label=v, data_type="text"),
    "field_choice.label": lambda c, v: ins(c, "field_choice", field_id=field(c, work_type(c), "kk", "choice"),
                                            key="a1", label=v),
    "project.name": lambda c, v: ins(c, "project", name=v),
    "task.title": lambda c, v: ins(c, "task", title=v),
    "step.name": lambda c, v: ins(c, "step", task_id=task(c), name=v),
    "comment.body": lambda c, v: ins(c, "comment", entity_kind="task", entity_id=task(c), author_label="x", body=v),
}


@pytest.mark.parametrize("target", NAME_TARGETS)
@pytest.mark.parametrize("value", ["", " ", "     "])
def test_blank_names_are_refused(db, target, value):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        NAME_TARGETS[target](db, value)


@pytest.mark.parametrize("target", NAME_TARGETS)
@pytest.mark.parametrize("value", ["a", "שם בעברית", "  padded  ", "x" * 5000])
def test_real_names_are_accepted(db, target, value):
    NAME_TARGETS[target](db, value)


@pytest.mark.parametrize("target", NAME_TARGETS)
def test_whitespace_only_names_are_refused(db, target):
    """Regression guard (was LOW). ``length(trim(x)) > 0`` only trims U+0020, so a name made of tab/newline/NBSP is "not blank".

    Repro: ``INSERT INTO category(uid,name,name_norm,created_at,updated_at) VALUES('u',char(9),'x','t','t')``.
    Fix: trim the full whitespace set in every such CHECK, e.g.
    ``length(trim(name, ' '||char(9,10,11,12,13,160,12288))) > 0``.
    """
    values = ["\t", "\n", "\u00a0", "\u3000", " \t\r\n "]
    accepted = accepted_among(db, [(repr(v), lambda v=v: NAME_TARGETS[target](db, v)) for v in values])
    assert not accepted, f"{target} accepted whitespace-only values {accepted}"


# ========================================================================= unique-among-live indexes


def _archive(conn, table, row_id):
    conn.execute("UPDATE " + table + " SET archived_at=? WHERE id=?", (NOW, row_id))


def _restore(conn, table, row_id):
    conn.execute("UPDATE " + table + " SET archived_at=NULL WHERE id=?", (row_id,))


LIVE_NAME_TABLES = {
    "category": lambda c, name, **kw: ins(c, "category", name=name, **kw),
    "tag": lambda c, name, **kw: ins(c, "tag", name=name, **kw),
    "priority_level": lambda c, name, **kw: ins(c, "priority_level", name=name, rank=1, **kw),
    "status_label": lambda c, name, **kw: ins(c, "status_label", name=name, semantic="blocked", **kw),
    "work_type": lambda c, name, **kw: ins(c, "work_type", name=name, **kw),
}


@pytest.mark.parametrize("table", LIVE_NAME_TABLES)
def test_live_names_are_unique_but_archived_names_can_be_reused(db, table):
    make = LIVE_NAME_TABLES[table]
    first = make(db, "מחקר")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed: " + table + ".name_norm"):
        make(db, "מחקר")
    _archive(db, table, first)
    second = make(db, "מחקר")  # the name is free again
    assert second != first
    # restoring the archived one would create two live rows with the same name: refused
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        _restore(db, table, first)
    _archive(db, table, second)
    _restore(db, table, first)  # now it is the only live one


@pytest.mark.parametrize("table", LIVE_NAME_TABLES)
def test_uniqueness_is_on_the_normalized_name_only(db, table):
    """The DB compares ``name_norm``: differently-cased/niqqud names collide only if the service normalized them."""
    make = LIVE_NAME_TABLES[table]
    make(db, "Research")
    make(db, "research", name_norm="research ")  # a service that forgot to normalize slips through: documented
    must_refuse(db, "UPDATE " + table + " SET name_norm='research ' WHERE name='Research'",
                match="UNIQUE constraint failed")


def test_two_different_archived_rows_may_share_a_name(db):
    a, b = ins(db, "category", name="x"), None
    _archive(db, "category", a)
    b = ins(db, "category", name="x")
    _archive(db, "category", b)
    assert count(db, "category", "name_norm = 'x'") == 2


def test_subject_names_are_unique_per_parent_including_roots(db):
    root = subject(db, "פיזיקה")
    must_refuse(db, "INSERT INTO subject(uid,name,name_norm,created_at,updated_at) VALUES('u','פיזיקה',?,?,?)",
                (rm_norm("פיזיקה"), NOW, NOW), match="UNIQUE constraint failed")
    a, b = subject(db, "ענף", parent=root), subject(db, "אחר", parent=root)
    must_refuse(db, "INSERT INTO subject(uid,parent_id,name,name_norm,created_at,updated_at) "
                    "VALUES('u2',?,'ענף',?,?,?)", (root, rm_norm("ענף"), NOW, NOW), match="UNIQUE constraint failed")
    assert subject(db, "ענף", parent=b) > a  # same name under another parent is fine
    assert subject(db, "ענף") > a  # ... and as a root


def test_project_names_are_unique_per_parent_including_roots(db):
    root = project(db, "מחקר")
    must_refuse(db, "INSERT INTO project(uid,name,name_norm,created_at,updated_at) VALUES('u','מחקר','מחקר',?,?)",
                (NOW, NOW), match="UNIQUE constraint failed")
    child = project(db, "שלב א", parent=root)
    must_refuse(db, "INSERT INTO project(uid,parent_id,name,name_norm,created_at,updated_at) "
                    "VALUES('u2',?,'שלב א','שלב א',?,?)", (root, NOW, NOW), match="UNIQUE constraint failed")
    other = project(db, "אחר")
    project(db, "שלב א", parent=other)  # same name under a different parent
    project(db, "שלב א")  # same name as a root
    _archive(db, "project", child)
    project(db, "שלב א", parent=root)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        _restore(db, "project", child)


def test_reparenting_into_a_name_clash_is_refused(db):
    a, b = project(db, "A"), project(db, "B")
    project(db, "זהה", parent=a)
    moving = project(db, "זהה", parent=b)
    must_refuse(db, "UPDATE project SET parent_id=? WHERE id=?", (a, moving), match="UNIQUE constraint failed")


def test_task_and_person_names_are_deliberately_not_unique(db):
    task(db, "דוח")
    task(db, "דוח")
    person(db, "דנה")
    person(db, "דנה")
    assert count(db, "task") == 2 and count(db, "person") == 2


def test_one_default_status_label_per_state_among_live_rows(db):
    def label(name, semantic, **kw):
        return ins(db, "status_label", name=name, semantic=semantic, **kw)

    first = label("ברירת מחדל", "blocked", is_default=1)
    must_refuse(db, "INSERT INTO status_label(uid,name,name_norm,semantic,is_default,created_at,updated_at) "
                    "VALUES('u','אחר','אחר','blocked',1,?,?)", (NOW, NOW),
                match="UNIQUE constraint failed: status_label.semantic")
    label("לא ברירת מחדל", "blocked", is_default=0)  # many non-defaults are fine
    waiting_default = label("ברירת מחדל אחרת", "waiting", is_default=1)  # another state has its own default
    _archive(db, "status_label", first)
    replacement = label("ברירת חדשה", "blocked", is_default=1)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        _restore(db, "status_label", first)
    plain = label("רגיל", "waiting")
    must_refuse(db, "UPDATE status_label SET is_default=1 WHERE id=?", (plain,), match="UNIQUE constraint failed")
    db.execute("UPDATE status_label SET is_default=0 WHERE id=?", (waiting_default,))
    db.execute("UPDATE status_label SET is_default=1 WHERE id=?", (plain,))  # allowed once the default is released
    assert replacement > first


def test_one_leader_per_project(db):
    pid, p1, p2 = project(db), person(db, "א"), person(db, "ב")
    ins(db, "project_member", project_id=pid, person_id=p1, role="leader", created_at=NOW)
    must_refuse(db, "INSERT INTO project_member(project_id,person_id,role,created_at) VALUES(?,?, 'leader',?)",
                (pid, p2, NOW), match="UNIQUE constraint failed: project_member.project_id")
    ins(db, "project_member", project_id=pid, person_id=p2, role="participant", created_at=NOW)
    # demoting the participant to a second leader is refused too
    must_refuse(db, "UPDATE project_member SET role='leader' WHERE project_id=? AND person_id=?", (pid, p2),
                match="UNIQUE constraint failed")
    other = project(db, "אחר")
    ins(db, "project_member", project_id=other, person_id=p2, role="leader", created_at=NOW)  # another project
    db.execute("DELETE FROM project_member WHERE project_id=? AND role='leader'", (pid,))
    ins(db, "project_member", project_id=pid, person_id=p2, role="leader", created_at=NOW)  # replaced


def test_one_owner_per_task(db):
    tid, p1, p2 = task(db), person(db, "א"), person(db, "ב")
    ins(db, "task_member", task_id=tid, person_id=p1, role="owner", created_at=NOW)
    must_refuse(db, "INSERT INTO task_member(task_id,person_id,role,created_at) VALUES(?,?, 'owner',?)",
                (tid, p2, NOW), match="UNIQUE constraint failed: task_member.task_id")
    for role in ("collaborator", "reviewer", "observer"):
        ins(db, "task_member", task_id=tid, person_id=person(db, role), role=role, created_at=NOW)
    must_refuse(db, "UPDATE task_member SET role='owner' WHERE task_id=? AND role='observer'", (tid,),
                match="UNIQUE constraint failed")


def test_a_person_cannot_hold_the_same_role_twice(db):
    tid, p1 = task(db), person(db)
    ins(db, "task_member", task_id=tid, person_id=p1, role="collaborator", created_at=NOW)
    must_refuse(db, "INSERT INTO task_member(task_id,person_id,role,created_at) VALUES(?,?, 'collaborator',?)",
                (tid, p1, NOW), match="UNIQUE constraint failed")


def test_deadline_policy_is_unique_per_scope_and_target(db):
    ins(db, "deadline_policy", scope="workspace")
    must_refuse(db, "INSERT INTO deadline_policy(scope,scope_id,created_at,updated_at) VALUES('workspace',NULL,?,?)",
                (NOW, NOW), match="UNIQUE constraint failed")
    ins(db, "deadline_policy", scope="project", scope_id=4)
    ins(db, "deadline_policy", scope="project", scope_id=5)
    ins(db, "deadline_policy", scope="task", scope_id=4)  # same id, other scope
    must_refuse(db, "INSERT INTO deadline_policy(scope,scope_id,created_at,updated_at) VALUES('project',4,?,?)",
                (NOW, NOW), match="UNIQUE constraint failed")


@pytest.mark.parametrize("scope,scope_id,ok", [
    ("workspace", None, True), ("workspace", 1, False), ("project", None, False), ("project", 3, True),
    ("work_type", None, False), ("work_type", 3, True), ("task", None, False), ("task", 3, True)])
def test_deadline_policy_scope_id_is_present_exactly_for_non_workspace_scopes(db, scope, scope_id, ok):
    if ok:
        ins(db, "deadline_policy", scope=scope, scope_id=scope_id)
    else:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            ins(db, "deadline_policy", scope=scope, scope_id=scope_id)


def test_field_key_and_choice_key_are_unique_even_when_archived(db):
    wt = work_type(db)
    fid = field(db, wt, "temp", "number")
    must_refuse(db, "INSERT INTO field_definition(uid,work_type_id,key,label,data_type,created_at,updated_at) "
                    "VALUES('u',?,'temp','x','text',?,?)", (wt, NOW, NOW), match="UNIQUE constraint failed")
    db.execute("UPDATE field_definition SET archived_at=? WHERE id=?", (NOW, fid))
    must_refuse(db, "INSERT INTO field_definition(uid,work_type_id,key,label,data_type,created_at,updated_at) "
                    "VALUES('u',?,'temp','x','text',?,?)", (wt, NOW, NOW), match="UNIQUE constraint failed")
    field(db, work_type(db), "temp", "number")  # another work type may reuse the key
    cid = field(db, wt, "pick", "choice")
    choice(db, cid, "red")
    must_refuse(db, "INSERT INTO field_choice(uid,field_id,key,label,created_at,updated_at) VALUES('u',?,'red','x',?,?)",
                (cid, NOW, NOW), match="UNIQUE constraint failed")
    choice(db, field(db, wt, "pick2", "choice"), "red")


def test_project_relation_is_stored_once_in_canonical_order(db):
    a, b = project(db, "A"), project(db, "B")
    ins(db, "project_relation", project_id=a, related_id=b)
    must_refuse(db, "INSERT INTO project_relation(project_id,related_id) VALUES(?,?)", (b, a),
                match="CHECK constraint failed: project_id < related_id")
    must_refuse(db, "INSERT INTO project_relation(project_id,related_id) VALUES(?,?)", (a, a),
                match="CHECK constraint failed")
    must_refuse(db, "INSERT INTO project_relation(project_id,related_id) VALUES(?,?)", (a, b),
                match="UNIQUE constraint failed")


# ========================================================================================== cycles


def _tree_cases():
    return [
        ("project", project, "project_cycle"),
        ("subject", subject, "subject_cycle"),
    ]


@pytest.mark.parametrize("table,make,message", _tree_cases())
def test_self_parent_update_is_refused(db, table, make, message):
    node = make(db, "א")
    must_refuse(db, "UPDATE " + table + " SET parent_id = id WHERE id=?", (node,), match="^" + message + "$")


@pytest.mark.parametrize("table,make,message", _tree_cases())
def test_two_cycle_is_refused(db, table, make, message):
    a = make(db, "א")
    b = make(db, "ב", parent=a)
    must_refuse(db, "UPDATE " + table + " SET parent_id=? WHERE id=?", (b, a), match="^" + message + "$")
    assert db.execute("SELECT parent_id FROM " + table + " WHERE id=?", (a,)).fetchone()[0] is None


@pytest.mark.parametrize("table,make,message", _tree_cases())
@pytest.mark.parametrize("depth", [3, 8, 60])
def test_deep_cycle_is_refused_by_the_recursive_trigger(db, table, make, message, depth):
    ids = [make(db, "n0")]
    for i in range(1, depth):
        ids.append(make(db, f"n{i}", parent=ids[-1]))
    must_refuse(db, "UPDATE " + table + " SET parent_id=? WHERE id=?", (ids[-1], ids[0]), match="^" + message + "$")
    must_refuse(db, "UPDATE " + table + " SET parent_id=? WHERE id=?", (ids[-1], ids[depth // 2]),
                match="^" + message + "$")
    assert db.execute("SELECT parent_id FROM " + table + " WHERE id=?", (ids[0],)).fetchone()[0] is None


@pytest.mark.parametrize("table,make,message", _tree_cases())
def test_legal_reparenting_is_allowed(db, table, make, message):
    root = make(db, "שורש")
    left, right = make(db, "שמאל", parent=root), make(db, "ימין", parent=root)
    leaf = make(db, "עלה", parent=left)
    db.execute("UPDATE " + table + " SET parent_id=? WHERE id=?", (right, leaf))  # sibling branch
    db.execute("UPDATE " + table + " SET parent_id=? WHERE id=?", (right, left))  # a subtree moves as a whole
    db.execute("UPDATE " + table + " SET parent_id=NULL WHERE id=?", (left,))  # promote to root
    db.execute("UPDATE " + table + " SET parent_id=? WHERE id=?", (leaf, left))  # under a former descendant
    # ... which is now fine because leaf (child of right) is no longer below left
    assert db.execute("SELECT parent_id FROM " + table + " WHERE id=?", (left,)).fetchone()[0] == leaf


@pytest.mark.parametrize("table,make,message", _tree_cases())
def test_moving_a_node_below_its_own_descendant_is_refused(db, table, make, message):
    top = make(db, "עליון")
    mid = make(db, "אמצע", parent=top)
    low = make(db, "תחתון", parent=mid)
    must_refuse(db, "UPDATE " + table + " SET parent_id=? WHERE id=?", (low, top), match="^" + message + "$")
    must_refuse(db, "UPDATE " + table + " SET parent_id=? WHERE id=?", (low, mid), match="^" + message + "$")
    must_refuse(db, "UPDATE " + table + " SET parent_id=? WHERE id=?", (mid, top), match="^" + message + "$")


@pytest.mark.parametrize("table,make,message", _tree_cases())
def test_upsert_cannot_smuggle_in_a_cycle(db, table, make, message):
    a = make(db, "א")
    b = make(db, "ב", parent=a)
    must_refuse(
        db,
        "INSERT INTO " + table + "(id,uid,parent_id,name,name_norm,created_at,updated_at) VALUES(?,?,?,'א','א',?,?) "
        "ON CONFLICT(id) DO UPDATE SET parent_id = excluded.parent_id",
        (a, "dup", b, NOW, NOW), match="^" + message + "$")


@pytest.mark.parametrize("table,make,message", _tree_cases())
def test_one_statement_that_swaps_two_parents_cannot_form_a_cycle(db, table, make, message):
    a, b = make(db, "א"), make(db, "ב")
    must_refuse(db, "UPDATE " + table + " SET parent_id = CASE id WHEN ? THEN ? ELSE ? END WHERE id IN (?, ?)",
                (a, b, a, a, b), match="^" + message + "$")
    assert db.execute("SELECT count(*) FROM " + table + " WHERE parent_id IS NOT NULL").fetchone()[0] == 0


@pytest.mark.parametrize("table,make", [("project", project), ("subject", subject)])
def test_parent_must_exist_and_cannot_be_deleted_while_it_has_children(db, table, make):
    must_refuse(db, "INSERT INTO " + table + "(uid,parent_id,name,name_norm,created_at,updated_at) "
                    "VALUES('u',999,'x','x',?,?)", (NOW, NOW), match="FOREIGN KEY constraint failed")
    parent = make(db, "אב")
    child = make(db, "בן", parent=parent)
    must_refuse(db, "DELETE FROM " + table + " WHERE id=?", (parent,), match="FOREIGN KEY constraint failed")
    db.execute("DELETE FROM " + table + " WHERE id=?", (child,))
    db.execute("DELETE FROM " + table + " WHERE id=?", (parent,))


def test_project_self_parent_is_refused_on_insert(db):
    """Regression guard (was MEDIUM). The cycle triggers are BEFORE UPDATE only; an INSERT with an explicit id may point at itself.

    Repro: ``INSERT INTO project(id,uid,parent_id,name,name_norm,created_at,updated_at)
              VALUES (50,'u',50,'x','x','t','t');``  (FK is satisfied by the row itself).
    Fix: add ``CREATE TRIGGER project_no_cycle_ins AFTER INSERT ON project WHEN NEW.parent_id IS NOT NULL BEGIN
    <same RAISE(ABORT,'project_cycle') body as the update trigger> END;`` (same for subject).
    """
    must_refuse(
        db,
        "INSERT INTO project(id,uid,parent_id,name,name_norm,created_at,updated_at) VALUES(50,'u',50,'x','x',?,?)",
        (NOW, NOW), match="project_cycle", why="project 50 inserted as its own parent")


def test_subject_self_parent_is_refused_on_insert(db):
    """Regression guard (was MEDIUM). Same as the project case, for ``subject`` (trigger ``subject_no_cycle`` is UPDATE-only)."""
    must_refuse(
        db,
        "INSERT INTO subject(id,uid,parent_id,name,name_norm,created_at,updated_at) VALUES(50,'u',50,'x','x',?,?)",
        (NOW, NOW), match="subject_cycle", why="subject 50 inserted as its own parent")


@pytest.mark.parametrize("table", ["project", "subject"])
def test_cycle_cannot_be_committed_with_deferred_foreign_keys(db, table):
    """Regression guard (was MEDIUM). A batch import using ``PRAGMA defer_foreign_keys=ON`` can insert a ring of rows; no INSERT trigger
    exists, so the FKs are satisfied at COMMIT and a 2-cycle is stored.

    Repro: BEGIN; PRAGMA defer_foreign_keys=ON;
           INSERT INTO project(id,uid,parent_id,...) VALUES (1,'a',2,...); INSERT ... VALUES (2,'b',1,...); COMMIT;
    Fix: AFTER INSERT cycle trigger (see test_project_self_parent_is_refused_on_insert): the second INSERT then
    finds row 2 among its own ancestors and aborts.
    """
    columns = "(id,uid,parent_id,name,name_norm,created_at,updated_at)"
    refused = False
    db.execute("BEGIN")
    try:
        db.execute("PRAGMA defer_foreign_keys=ON")
        db.execute("INSERT INTO " + table + columns + " VALUES (1,'a',2,'א','א',?,?)", (NOW, NOW))
        db.execute("INSERT INTO " + table + columns + " VALUES (2,'b',1,'ב','ב',?,?)", (NOW, NOW))
        db.execute("COMMIT")
    except sqlite3.IntegrityError:
        refused = True
        if db.in_transaction:
            db.execute("ROLLBACK")
    assert refused, "a parent cycle 1 <-> 2 was committed"


@pytest.mark.parametrize("table,make", [("project", project), ("subject", subject)])
def test_cycle_guard_terminates_below_an_existing_cycle(db, table, make):
    """Regression guard (was MEDIUM (availability)). The guard uses ``UNION ALL`` in its ancestor CTE. If a damaged/imported database
    already holds a cycle, reparenting ANY node under a member of that cycle loops forever (the app freezes).

    Repro (damaged file): rows 1<->2 form a ring; ``UPDATE project SET parent_id=1 WHERE id=3`` never returns.
    Fix: use ``UNION`` (dedupes, so the recursion terminates) in ``project_no_cycle`` and ``subject_no_cycle``.
    """
    a = make(db, "א")
    b = make(db, "ב", parent=a)
    outsider = make(db, "ג")
    trigger = table + "_no_cycle"
    original = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (trigger,)).fetchone()[0]
    db.execute("DROP TRIGGER " + trigger)  # simulate the damaged file (what the INSERT holes above produce)
    db.execute("UPDATE " + table + " SET parent_id=? WHERE id=?", (b, a))
    db.execute(original)  # the real guard is back
    steps = [0]

    def watchdog():
        steps[0] += 1
        return 1 if steps[0] > 200 else 0  # abort after ~200k VM instructions

    db.set_progress_handler(watchdog, 1000)
    try:
        db.execute("UPDATE " + table + " SET parent_id=? WHERE id=?", (a, outsider))
    except sqlite3.IntegrityError:
        pass  # refusing is acceptable; hanging is not
    except sqlite3.OperationalError as exc:
        pytest.fail(f"the cycle guard did not terminate on an existing cycle: {exc}")
    finally:
        db.set_progress_handler(None, 0)


# ============================================================================== task dependencies


def _chain(conn, n):
    ids = [task(conn, f"t{i}") for i in range(n)]
    for a, b in zip(ids, ids[1:], strict=False):
        ins(conn, "task_dependency", predecessor_id=a, successor_id=b)
    return ids


def test_dependency_self_loop_is_refused(db):
    """The BEFORE INSERT cycle trigger fires before the CHECK, so the reported reason is the trigger's."""
    t = task(db)
    must_refuse(db, "INSERT INTO task_dependency(predecessor_id,successor_id) VALUES(?,?)", (t, t),
                match="dependency_cycle|CHECK constraint failed: predecessor_id <> successor_id")
    assert count(db, "task_dependency") == 0


def test_dependency_two_cycle_and_three_cycle_are_refused(db):
    a, b, c = task(db, "a"), task(db, "b"), task(db, "c")
    ins(db, "task_dependency", predecessor_id=a, successor_id=b)
    must_refuse(db, "INSERT INTO task_dependency(predecessor_id,successor_id) VALUES(?,?)", (b, a),
                match="^dependency_cycle$")
    ins(db, "task_dependency", predecessor_id=b, successor_id=c)
    must_refuse(db, "INSERT INTO task_dependency(predecessor_id,successor_id) VALUES(?,?)", (c, a),
                match="^dependency_cycle$")
    assert count(db, "task_dependency") == 2


@pytest.mark.parametrize("kind", C.DEP_KINDS)
def test_dependency_cycle_is_refused_for_every_kind(db, kind):
    a, b = task(db, "a"), task(db, "b")
    ins(db, "task_dependency", predecessor_id=a, successor_id=b, kind=kind)
    must_refuse(db, "INSERT INTO task_dependency(predecessor_id,successor_id,kind) VALUES(?,?,?)", (b, a, kind),
                match="^dependency_cycle$")


def test_dependency_long_chain_cycle_is_refused_and_diamond_is_legal(db):
    ids = _chain(db, 150)
    must_refuse(db, "INSERT INTO task_dependency(predecessor_id,successor_id) VALUES(?,?)", (ids[-1], ids[0]),
                match="^dependency_cycle$")
    must_refuse(db, "INSERT INTO task_dependency(predecessor_id,successor_id) VALUES(?,?)", (ids[100], ids[3]),
                match="^dependency_cycle$")
    ins(db, "task_dependency", predecessor_id=ids[0], successor_id=ids[-1])  # shortcut forward: still acyclic
    a, b, c, d = (task(db, x) for x in "abcd")
    for p, s in ((a, b), (a, c), (b, d), (c, d)):  # diamond
        ins(db, "task_dependency", predecessor_id=p, successor_id=s)
    must_refuse(db, "INSERT INTO task_dependency(predecessor_id,successor_id) VALUES(?,?)", (d, a),
                match="^dependency_cycle$")


def test_dependency_duplicate_pair_is_refused_and_attributes_are_editable(db):
    a, b = task(db, "a"), task(db, "b")
    ins(db, "task_dependency", predecessor_id=a, successor_id=b)
    must_refuse(db, "INSERT INTO task_dependency(predecessor_id,successor_id) VALUES(?,?)", (a, b),
                match="UNIQUE constraint failed")
    db.execute("UPDATE task_dependency SET kind='SS', lag_days=-2 WHERE predecessor_id=?", (a,))
    row = db.execute("SELECT kind, lag_days FROM task_dependency").fetchone()
    assert (row["kind"], row["lag_days"]) == ("SS", -2)  # negative lag (lead) is legal


def test_dependency_endpoints_cannot_be_rewired_by_update(db):
    a, b, c = task(db, "a"), task(db, "b"), task(db, "c")
    ins(db, "task_dependency", predecessor_id=a, successor_id=b)
    must_refuse(db, "UPDATE task_dependency SET successor_id=? WHERE predecessor_id=?", (c, a),
                match="^dependency_immutable$")
    must_refuse(db, "UPDATE task_dependency SET predecessor_id=? WHERE predecessor_id=?", (c, a),
                match="^dependency_immutable$")


def test_dependency_rejects_missing_tasks_and_cascades_with_either_end(db):
    a = task(db, "a")
    must_refuse(db, "INSERT INTO task_dependency(predecessor_id,successor_id) VALUES(?,999)", (a,),
                match="FOREIGN KEY constraint failed")
    b, c = task(db, "b"), task(db, "c")
    ins(db, "task_dependency", predecessor_id=a, successor_id=b)
    ins(db, "task_dependency", predecessor_id=b, successor_id=c)
    db.execute("DELETE FROM task WHERE id=?", (b,))
    assert count(db, "task_dependency") == 0


def test_dependency_replace_cannot_rewire_an_edge_into_a_cycle(db):
    a, b = task(db, "a"), task(db, "b")
    ins(db, "task_dependency", predecessor_id=a, successor_id=b)
    must_refuse(db, "INSERT OR REPLACE INTO task_dependency(predecessor_id,successor_id) VALUES(?,?)", (b, a),
                match="^dependency_cycle$")


# ===================================================================== field definition immutability


def test_field_key_data_type_and_work_type_are_immutable(db):
    wt, other = work_type(db), work_type(db)
    fid = field(db, wt, "temp", "number")
    for sql, params in (
        ("UPDATE field_definition SET key='renamed' WHERE id=?", (fid,)),
        ("UPDATE field_definition SET data_type='text' WHERE id=?", (fid,)),
        ("UPDATE field_definition SET work_type_id=? WHERE id=?", (other, fid)),
        ("UPDATE field_definition SET key='renamed', data_type='text', work_type_id=? WHERE id=?", (other, fid)),
    ):
        must_refuse(db, sql, params, match="^field_immutable$")
    row = db.execute("SELECT key, data_type, work_type_id FROM field_definition WHERE id=?", (fid,)).fetchone()
    assert tuple(row) == ("temp", "number", wt)


def test_field_presentation_attributes_stay_editable(db):
    fid = field(db, work_type(db), "temp", "number")
    db.execute("UPDATE field_definition SET label='תווית חדשה', help_text='עזרה', unit='mm', required=1, "
               "default_json='3', rules_json='{\"min\":0}', position=7, archived_at=?, updated_at=? WHERE id=?",
               (NOW, NOW, fid))
    db.execute("UPDATE field_definition SET key=key, data_type=data_type WHERE id=?", (fid,))  # no-op writes pass
    assert db.execute("SELECT label FROM field_definition WHERE id=?", (fid,)).fetchone()[0] == "תווית חדשה"


@pytest.mark.parametrize("column", ["default_json", "rules_json"])
@pytest.mark.parametrize("bad", ["{bad", "", "nan", "{'a':1}", "[1,"])
def test_field_json_columns_must_be_valid_json(db, column, bad):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        field(db, work_type(db), "kk", "number", **{column: bad})


@pytest.mark.parametrize("key,ok", [
    ("temperature", True), ("a1", True), ("snake_case_9", True), ("ab", True),
    ("Temp", False), ("1abc", False), ("_abc", False), ("", False), ("אב", False),
])
def test_field_key_obvious_cases(db, key, ok):
    if ok:
        field(db, work_type(db), key, "text")
    else:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            field(db, work_type(db), key, "text")


GARBAGE_KEYS = ["ab C-D", "ab;DROP TABLE x", "ab\n", "ab-cd", "ab'", "a b", "ab.cd", "ab\u05d0", "ab ", "ab/../c"]


def _key_attempt(db, target, key):
    wt = work_type(db)
    if target == "field_definition.key":
        return lambda: field(db, wt, key, "text")
    fid = field(db, wt, "pick", "choice")
    return lambda: choice(db, fid, key)


@pytest.mark.parametrize("target", ["field_definition.key", "field_choice.key"])
def test_machine_key_refuses_garbage_after_the_second_character(db, target):
    """Regression guard (was MEDIUM). ``GLOB '[a-z][a-z0-9_]*'`` is NOT a regex: ``*`` is a wildcard for ANY characters, so the pattern
    means "letter, one more [a-z0-9_] char, then anything". Spaces, ``;``, newlines and Hebrew all pass.
    The "stable machine name" is used for exports/templates/columns, so it must be a strict identifier.

    Repro: ``INSERT INTO field_definition(...,key,...) VALUES (...,'ab C-D\\n;x',...)`` succeeds.
    Fix: ``CHECK (key GLOB '[a-z]*' AND key NOT GLOB '*[^a-z0-9_]*')`` (choices: ``'[a-z0-9]*'``), likewise
    ``stage_def.stage_key`` in m0003.
    """
    accepted = accepted_among(db, [(repr(k), _key_attempt(db, target, k)) for k in GARBAGE_KEYS])
    assert not accepted, f"{target} accepted malformed machine keys {accepted}"


@pytest.mark.parametrize("target,keys", [("field_definition.key", ["a", "x", "q"]), ("field_choice.key", ["a", "7", "z"])],
                         ids=["field_definition.key", "field_choice.key"])
def test_machine_key_accepts_a_legal_single_character(db, target, keys):
    """Regression guard (was MEDIUM (false refusal)). Same GLOB misuse in the other direction: the pattern needs >= 2 characters, so the
    legal identifier ``a`` (or choice key ``7``) is refused.

    Repro: ``INSERT INTO field_definition(...,key,...) VALUES (...,'a',...)`` -> CHECK constraint failed.
    Fix: see test_machine_key_refuses_garbage_after_the_second_character.
    """
    refused = []
    for key in keys:
        db.execute("SAVEPOINT probe")
        try:
            _key_attempt(db, target, key)()
        except sqlite3.IntegrityError:
            refused.append(key)
        db.execute("ROLLBACK TO probe")
        db.execute("RELEASE probe")
    assert not refused, f"{target} refused the legal single-character keys {refused}"


# =============================================================================== typed custom values

SAMPLE_VALUES = {"v_text": "abc", "v_num": 3.5, "v_date": "2026-05-06", "v_bool": 1, "v_resource_id": 77}
VALUE_COLUMNS = ["v_text", "v_num", "v_date", "v_bool", "v_person_id", "v_choice_id", "v_resource_id"]
OWNERS = ["task", "project"]


class World:
    """A work type with one field per data type, a person, one entity of each owner kind and some choices."""

    def __init__(self, conn):
        self.conn = conn
        self.wt = work_type(conn)
        self.fields = {dt: field(conn, self.wt, "f_" + dt, dt) for dt in C.FIELD_TYPES}
        self.person = person(conn)
        self.entity = {"task": task(conn), "project": project(conn)}
        self.single = choice(conn, self.fields["choice"], "s1")
        self.single_other = choice(conn, self.fields["choice"], "s2")
        self.multi = [choice(conn, self.fields["multichoice"], "m1"), choice(conn, self.fields["multichoice"], "m2")]

    def value(self, column):
        if column == "v_person_id":
            return self.person
        if column == "v_choice_id":
            return self.single
        return SAMPLE_VALUES[column]

    def put(self, owner, data_type, **cols):
        return ins(self.conn, owner + "_field_value", **{owner + "_id": self.entity[owner],
                                                         "field_id": self.fields[data_type], **cols})


@pytest.fixture
def world(db):
    return World(db)


@pytest.mark.parametrize("owner", OWNERS)
@pytest.mark.parametrize("data_type", sorted(C.FIELD_VALUE_COLUMN))
def test_value_is_accepted_only_in_the_column_of_its_data_type(db, world, owner, data_type):
    right = C.FIELD_VALUE_COLUMN[data_type]
    for column in VALUE_COLUMNS:
        if column == right:
            continue
        value = world.value(column)
        must_refuse(db, "INSERT INTO " + owner + "_field_value(" + owner + "_id,field_id," + column + ") VALUES(?,?,?)",
                    (world.entity[owner], world.fields[data_type], value), match="^field_type_mismatch$",
                    why=f"{data_type} field accepted a value in {column}")
    world.put(owner, data_type, **{right: world.value(right)})
    assert count(db, owner + "_field_value") == 1


@pytest.mark.parametrize("owner", OWNERS)
@pytest.mark.parametrize("column", VALUE_COLUMNS)
def test_multichoice_field_never_stores_in_the_single_value_table(db, world, owner, column):
    must_refuse(db, "INSERT INTO " + owner + "_field_value(" + owner + "_id,field_id," + column + ") VALUES(?,?,?)",
                (world.entity[owner], world.fields["multichoice"], world.value(column)),
                match="^field_type_mismatch$")


@pytest.mark.parametrize("owner", OWNERS)
@pytest.mark.parametrize("data_type", sorted(C.FIELD_VALUE_COLUMN))
def test_updating_a_value_into_another_column_is_refused(db, world, owner, data_type):
    right = C.FIELD_VALUE_COLUMN[data_type]
    world.put(owner, data_type, **{right: world.value(right)})
    table, key = owner + "_field_value", owner + "_id"
    for column in VALUE_COLUMNS:
        if column == right:
            continue
        must_refuse(db, "UPDATE " + table + " SET " + right + "=NULL, " + column + "=? WHERE " + key + "=? AND field_id=?",
                    (world.value(column), world.entity[owner], world.fields[data_type]),
                    match="^field_type_mismatch$", why=f"{data_type} value moved into {column}")
    assert db.execute("SELECT " + right + " FROM " + table).fetchone()[0] is not None


@pytest.mark.parametrize("owner", OWNERS)
def test_value_row_cannot_be_retargeted_to_a_field_of_another_type(db, world, owner):
    world.put(owner, "number", v_num=2.0)
    table, key = owner + "_field_value", owner + "_id"
    must_refuse(db, "UPDATE " + table + " SET field_id=? WHERE " + key + "=?",
                (world.fields["text"], world.entity[owner]), match="^field_type_mismatch$")


@pytest.mark.parametrize("owner", OWNERS)
def test_exactly_one_typed_column_must_be_set(db, world, owner):
    key = owner + "_id"
    must_refuse(db, "INSERT INTO " + owner + "_field_value(" + key + ",field_id,v_text,v_num) VALUES(?,?,'a',1)",
                (world.entity[owner], world.fields["text"]), match="CHECK constraint failed")
    must_refuse(db, "INSERT INTO " + owner + "_field_value(" + key + ",field_id,v_text,v_bool) VALUES(?,?,'a',1)",
                (world.entity[owner], world.fields["text"]), match="CHECK constraint failed")
    must_refuse(db, "INSERT INTO " + owner + "_field_value(" + key + ",field_id) VALUES(?,?)",
                (world.entity[owner], world.fields["text"]), match="field_type_mismatch|CHECK constraint failed")
    assert count(db, owner + "_field_value") == 0


@pytest.mark.parametrize("owner", OWNERS)
def test_one_value_per_entity_and_field(db, world, owner):
    world.put(owner, "text", v_text="א")
    must_refuse(db, "INSERT INTO " + owner + "_field_value(" + owner + "_id,field_id,v_text) VALUES(?,?,'ב')",
                (world.entity[owner], world.fields["text"]), match="UNIQUE constraint failed")
    world.put(owner, "longtext", v_text="ב")  # different field: fine


@pytest.mark.parametrize("owner", OWNERS)
def test_missing_field_or_entity_is_refused(db, world, owner):
    key = owner + "_id"
    must_refuse(db, "INSERT INTO " + owner + "_field_value(" + key + ",field_id,v_text) VALUES(?,9999,'x')",
                (world.entity[owner],), match="field_type_mismatch|FOREIGN KEY")
    must_refuse(db, "INSERT INTO " + owner + "_field_value(" + key + ",field_id,v_text) VALUES(9999,?, 'x')",
                (world.fields["text"],), match="FOREIGN KEY constraint failed")


@pytest.mark.parametrize("owner", OWNERS)
def test_choice_must_belong_to_the_field_it_is_stored_under(db, world, owner):
    other_field = field(db, world.wt, "pick_b", "choice")
    foreign = choice(db, other_field, "z9")
    table, key = owner + "_field_value", owner + "_id"
    must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,v_choice_id) VALUES(?,?,?)",
                (world.entity[owner], world.fields["choice"], foreign), match="^field_choice_mismatch$")
    must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,v_choice_id) VALUES(?,?,99999)",
                (world.entity[owner], world.fields["choice"]), match="^field_choice_mismatch$")
    world.put(owner, "choice", v_choice_id=world.single)
    must_refuse(db, "UPDATE " + table + " SET v_choice_id=? WHERE " + key + "=?", (foreign, world.entity[owner]),
                match="^field_choice_mismatch$")
    db.execute("UPDATE " + table + " SET v_choice_id=? WHERE " + key + "=?", (world.single_other, world.entity[owner]))


@pytest.mark.parametrize("owner", OWNERS)
def test_multichoice_selection_rules(db, world, owner):
    table, key = owner + "_field_choice", owner + "_id"
    ent, fid = world.entity[owner], world.fields["multichoice"]
    for chosen in world.multi:  # several selections are the point of multichoice
        db.execute("INSERT INTO " + table + "(" + key + ",field_id,choice_id) VALUES(?,?,?)", (ent, fid, chosen))
    must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,choice_id) VALUES(?,?,?)",
                (ent, fid, world.multi[0]), match="UNIQUE constraint failed")
    must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,choice_id) VALUES(?,?,?)",
                (ent, fid, world.single), match="^field_choice_mismatch$")  # a choice of another field
    for data_type in ("choice", "text", "number", "person"):  # only multichoice fields may use this table
        must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,choice_id) VALUES(?,?,?)",
                    (ent, world.fields[data_type], world.single), match="^field_type_mismatch$")
    must_refuse(db, "UPDATE " + table + " SET choice_id=? WHERE " + key + "=? AND choice_id=?",
                (world.single, ent, world.multi[0]), match="^field_choice_mismatch$")
    must_refuse(db, "UPDATE " + table + " SET field_id=? WHERE " + key + "=?", (world.fields["choice"], ent),
                match="^field_type_mismatch$")
    must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,choice_id) VALUES(?,?,99999)", (ent, fid),
                match="^field_choice_mismatch$")
    assert count(db, table) == 2


@pytest.mark.parametrize("owner", OWNERS)
def test_typed_value_bounds_and_strictness(db, world, owner):
    table, key = owner + "_field_value", owner + "_id"
    must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,v_bool) VALUES(?,?,2)",
                (world.entity[owner], world.fields["bool"]), match="CHECK constraint failed")
    must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,v_num) VALUES(?,?,'abc')",
                (world.entity[owner], world.fields["number"]), match="cannot store TEXT value in REAL column")
    must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,v_person_id) VALUES(?,?,9999)",
                (world.entity[owner], world.fields["person"]), match="FOREIGN KEY constraint failed")
    must_refuse(db, "INSERT INTO " + table + "(" + key + ",field_id,v_date) VALUES(?,?,'2026-02-30')",
                (world.entity[owner], world.fields["date"]), match="CHECK constraint failed")
    world.put(owner, "bool", v_bool=0)  # False is a real value, not "absent"
    assert count(db, table) == 1


def test_typed_values_follow_their_owner_and_protect_their_references(db, world):
    world.put("task", "number", v_num=1.0)
    world.put("task", "person", v_person_id=world.person)
    world.put("task", "choice", v_choice_id=world.single)
    ins(db, "task_field_choice", task_id=world.entity["task"], field_id=world.fields["multichoice"],
        choice_id=world.multi[0])
    must_refuse(db, "DELETE FROM person WHERE id=?", (world.person,), match="FOREIGN KEY constraint failed")
    must_refuse(db, "DELETE FROM field_choice WHERE id=?", (world.single,), match="FOREIGN KEY constraint failed")
    must_refuse(db, "DELETE FROM field_choice WHERE id=?", (world.multi[0],), match="FOREIGN KEY constraint failed")
    must_refuse(db, "DELETE FROM field_definition WHERE id=?", (world.fields["number"],),
                match="FOREIGN KEY constraint failed")
    must_refuse(db, "DELETE FROM work_type WHERE id=?", (world.wt,), match="FOREIGN KEY constraint failed")
    db.execute("DELETE FROM task WHERE id=?", (world.entity["task"],))  # the owner cascades its values
    assert count(db, "task_field_value") == 0 and count(db, "task_field_choice") == 0
    db.execute("DELETE FROM person WHERE id=?", (world.person,))  # now unreferenced


def test_unused_work_type_deletion_cascades_fields_and_choices(db):
    wt = work_type(db)
    fid = field(db, wt, "pick", "choice")
    choice(db, fid, "a1")
    db.execute("DELETE FROM work_type WHERE id=?", (wt,))
    assert count(db, "field_definition") == 0 and count(db, "field_choice") == 0


def test_field_choice_cannot_be_moved_to_a_different_field(db, world):
    """Regression guard (was MEDIUM). ``field_choice.field_id`` has no immutability guard (``field_definition`` has one). Re-parenting a
    choice that is already used leaves values whose choice no longer belongs to their field, i.e. exactly the
    state ``field_choice_mismatch`` exists to prevent.

    Repro: UPDATE field_choice SET field_id = <other choice field> WHERE id = <choice used by a task value>;
    Fix: ``CREATE TRIGGER field_choice_immutable BEFORE UPDATE ON field_choice WHEN NEW.field_id IS NOT
    OLD.field_id OR NEW.key IS NOT OLD.key BEGIN SELECT RAISE(ABORT,'field_immutable'); END;``
    """
    world.put("task", "choice", v_choice_id=world.single)
    other = field(db, world.wt, "pick_b", "choice")
    must_refuse(db, "UPDATE field_choice SET field_id=? WHERE id=?", (other, world.single), match="immutable|mismatch",
                why="a used choice was re-parented to another field")


def test_insert_or_replace_cannot_bypass_field_definition_immutability(db):
    """Regression guard (was MEDIUM). ``field_definition_immutable`` is a BEFORE UPDATE trigger; ``INSERT OR REPLACE`` deletes+inserts and
    never fires it (not even with recursive_triggers ON, there is no DELETE trigger). A field without values can
    thus change its key/data_type, silently CASCADE-deleting its choices.

    Repro: INSERT OR REPLACE INTO field_definition(id,uid,work_type_id,key,label,data_type,created_at,updated_at)
           VALUES (<id of a 'choice' field>, 'u', <wt>, 'renamed', 'l', 'number', 't', 't');
    Fix: ``BEFORE INSERT`` trigger on field_definition aborting 'field_immutable' when a row with NEW.id already
    exists (a plain INSERT never collides on id); same guard idea for other tables guarded only by UPDATE triggers.
    """
    wt = work_type(db)
    fid = field(db, wt, "pick", "choice")
    choice(db, fid, "red")
    must_refuse(
        db,
        "INSERT OR REPLACE INTO field_definition(id,uid,work_type_id,key,label,data_type,created_at,updated_at) "
        "VALUES (?,?,?,'renamed','l','number',?,?)", (fid, "u-new", wt, NOW, NOW),
        match="immutable", why="a field changed key and data_type through REPLACE")
    assert count(db, "field_choice") == 1, "the field's choices were cascade-deleted"


def test_empty_text_value_is_refused_instead_of_stored(db, world):
    """Regression guard (was LOW). The migration states "an empty value is the absence of a row", but ``v_text = ''`` (or blanks) satisfies
    the exactly-one-column CHECK, so a required field can look "filled" with nothing.

    Repro: INSERT INTO task_field_value(task_id,field_id,v_text) VALUES (1, <text field>, '');
    Fix: ``CHECK (v_text IS NULL OR length(trim(v_text, ' '||char(9,10,13))) > 0)`` on both value tables.
    """
    for owner in OWNERS:
        for value in ("", "   "):
            must_refuse(db, "INSERT INTO " + owner + "_field_value(" + owner + "_id,field_id,v_text) VALUES(?,?,?)",
                        (world.entity[owner], world.fields["text"], value), match="CHECK",
                        why=f"{owner} text value {value!r} stored")


# ============================================================================== foreign-key behavior


def _classification_row(conn):
    return {
        "category": ins(conn, "category", name="קטגוריה"),
        "subject": subject(conn, "נושא"),
        "priority": ins(conn, "priority_level", name="גבוהה", rank=1),
        "label": ins(conn, "status_label", name="חסום", semantic="blocked"),
    }


@pytest.mark.parametrize("entity", ["task", "project"])
def test_deleting_classification_nulls_the_reference_but_keeps_the_work(db, entity):
    cls = _classification_row(db)
    make = task if entity == "task" else project
    row = make(db, category_id=cls["category"], subject_id=cls["subject"], priority_id=cls["priority"],
               status_label_id=cls["label"])
    for table, column in (("category", "category_id"), ("subject", "subject_id"), ("priority_level", "priority_id"),
                          ("status_label", "status_label_id")):
        parent = cls[{"category": "category", "subject": "subject", "priority_level": "priority",
                      "status_label": "label"}[table]]
        db.execute("DELETE FROM " + table + " WHERE id=?", (parent,))
        assert db.execute("SELECT " + column + " FROM " + entity + " WHERE id=?", (row,)).fetchone()[0] is None
    assert count(db, entity) == 1


def test_deleting_a_default_category_nulls_the_work_type_default(db):
    cat = ins(db, "category", name="ברירת מחדל")
    wt = work_type(db, default_category_id=cat)
    db.execute("DELETE FROM category WHERE id=?", (cat,))
    assert db.execute("SELECT default_category_id FROM work_type WHERE id=?", (wt,)).fetchone()[0] is None


def test_task_may_be_projectless_but_a_project_with_tasks_cannot_be_deleted(db):
    loose = task(db, "ללא פרויקט")
    assert db.execute("SELECT project_id FROM task WHERE id=?", (loose,)).fetchone()[0] is None
    pid = project(db)
    tid = task(db, project_id=pid)
    must_refuse(db, "DELETE FROM project WHERE id=?", (pid,), match="FOREIGN KEY constraint failed")
    must_refuse(db, "INSERT INTO task(uid,project_id,title,title_norm,created_at,updated_at) VALUES('u',999,'t','t',?,?)",
                (NOW, NOW), match="FOREIGN KEY constraint failed")
    db.execute("DELETE FROM task WHERE id=?", (tid,))
    db.execute("DELETE FROM project WHERE id=?", (pid,))


def test_deleting_a_project_cascades_its_satellite_rows_only(db):
    pid, other = project(db, "א"), project(db, "ב")
    p, tag = person(db), ins(db, "tag", name="תגית")
    wt = work_type(db)
    fid = field(db, wt, "note", "text")
    mid = field(db, wt, "multi", "multichoice")
    cid = choice(db, mid, "m1")
    ins(db, "project_member", project_id=pid, person_id=p, role="leader", created_at=NOW)
    ins(db, "project_tag", project_id=pid, tag_id=tag)
    ins(db, "project_relation", project_id=min(pid, other), related_id=max(pid, other))
    ins(db, "project_field_value", project_id=pid, field_id=fid, v_text="x")
    ins(db, "project_field_choice", project_id=pid, field_id=mid, choice_id=cid)
    keep = ins(db, "project_member", project_id=other, person_id=p, role="leader", created_at=NOW)
    db.execute("DELETE FROM project WHERE id=?", (pid,))
    for table in ("project_member", "project_tag", "project_relation", "project_field_value", "project_field_choice"):
        assert count(db, table, "project_id = ?" if table != "project_relation" else "related_id=?", (pid,)) == 0
    assert count(db, "project_member") == 1 and keep is not None
    assert count(db, "person") == 1 and count(db, "tag") == 1  # people and tags themselves survive


def test_deleting_a_task_cascades_steps_members_tags_values_and_both_dependency_ends(db):
    tid, other = task(db, "א"), task(db, "ב")
    p, tag = person(db), ins(db, "tag", name="תגית")
    step(db, tid)
    ins(db, "task_member", task_id=tid, person_id=p, role="owner", created_at=NOW)
    ins(db, "task_tag", task_id=tid, tag_id=tag)
    ins(db, "task_dependency", predecessor_id=tid, successor_id=other)
    ins(db, "task_dependency", predecessor_id=other, successor_id=task(db, "ג"))
    db.execute("DELETE FROM task WHERE id=?", (tid,))
    assert count(db, "step") == 0 and count(db, "task_member") == 0 and count(db, "task_tag") == 0
    assert count(db, "task_dependency") == 1  # only the edge not touching the deleted task survives


def test_people_and_tags_in_use_cannot_be_deleted(db):
    p, tag = person(db), ins(db, "tag", name="תגית")
    pid, tid = project(db), task(db)
    ins(db, "project_member", project_id=pid, person_id=p, role="leader", created_at=NOW)
    ins(db, "task_tag", task_id=tid, tag_id=tag)
    must_refuse(db, "DELETE FROM person WHERE id=?", (p,), match="FOREIGN KEY constraint failed")
    must_refuse(db, "DELETE FROM tag WHERE id=?", (tag,), match="FOREIGN KEY constraint failed")
    ins(db, "project_tag", project_id=pid, tag_id=tag)
    db.execute("DELETE FROM task WHERE id=?", (tid,))
    must_refuse(db, "DELETE FROM tag WHERE id=?", (tag,), match="FOREIGN KEY constraint failed")


def test_step_assignee_is_nulled_when_the_person_is_deleted(db):
    p = person(db)
    sid = step(db, task(db), assignee_id=p)
    db.execute("DELETE FROM person WHERE id=?", (p,))
    assert db.execute("SELECT assignee_id FROM step WHERE id=?", (sid,)).fetchone()[0] is None


def test_row_ids_cannot_be_changed_while_referenced(db):
    """Refused twice over: ``project_id_frozen`` (no id ever changes, whether or not anything references it) and the
    foreign key of the task. Which message wins is up to SQLite (both abort the statement before it ends)."""
    pid = project(db)
    task(db, project_id=pid)
    must_refuse(db, "UPDATE project SET id=500 WHERE id=?", (pid,), match="FOREIGN KEY constraint failed|id_immutable")


@pytest.mark.parametrize("entity,make", [("task", task), ("project", project)])
def test_work_type_in_use_cannot_be_deleted(db, entity, make):
    """Regression guard (was MEDIUM). Spec 10: "Archive referenced definitions, don't delete historical work"; the Phase 2 contract:
    "hard delete only ... when nothing references the row". ``task.work_type_id`` / ``project.work_type_id`` are
    ``ON DELETE SET NULL``, so deleting an in-use type silently strips the type (and its workflow meaning) from
    every task/project that used it, as long as no custom-field value row exists.

    Repro: DELETE FROM work_type WHERE id = <type used by a task>;  -> task.work_type_id becomes NULL.
    Fix: ``ON DELETE RESTRICT`` on both columns (then update WORK_FKS), or a BEFORE DELETE trigger raising
    'in_use' when task/project reference the type.
    """
    wt = work_type(db)
    row = make(db, work_type_id=wt)
    must_refuse(db, "DELETE FROM work_type WHERE id=?", (wt,), why=f"in-use work type deleted ({entity})")
    assert db.execute("SELECT work_type_id FROM " + entity + " WHERE id=?", (row,)).fetchone()[0] == wt


@pytest.mark.parametrize("table", ["comment", "progress_history", "deadline_history"])
@pytest.mark.parametrize("kind", ["task", "project"])
def test_polymorphic_rows_must_reference_existing_entities(db, table, kind):
    """Regression guard (was LOW). ``entity_kind/entity_id`` has no FK, so comments and (append-only!) histories can be written for ids
    that never existed; nothing ever deletes them. Repro: INSERT INTO comment(...,'task',9999,...).
    Fix: BEFORE INSERT triggers asserting ``EXISTS (SELECT 1 FROM <kind> WHERE id = NEW.entity_id)``.
    """
    values = {
        "comment": dict(uid=uuid.uuid4().hex, author_label="x", body="b", created_at=NOW),
        "progress_history": dict(occurred_at=NOW, percent=10),
        "deadline_history": dict(occurred_at=NOW, field="current_due", actor_label="x"),
    }[table]
    cols = dict(values, entity_kind=kind, entity_id=9999)
    names = list(cols)
    must_refuse(
        db, "INSERT INTO " + table + " (" + ", ".join(names) + ") VALUES (" + ", ".join("?" for _ in names) + ")",
        list(cols.values()), why=f"{table} row for a non-existent {kind}")


@pytest.mark.parametrize("kind", ["task", "project"])
def test_comments_go_with_the_hard_delete_of_their_entity(db, kind):
    """Regression guard (was LOW (privacy/cleanliness)). Hard deleting a task/project ("delete metadata with confirmation") leaves its
    free-text comments behind as orphans forever; ``comment`` is not append-only so nothing needs them.

    Repro: DELETE FROM task WHERE id=1;  SELECT count(*) FROM comment WHERE entity_kind='task' AND entity_id=1; -> 1
    Fix: ``AFTER DELETE ON task/project`` triggers deleting the matching comment rows.
    """
    entity = (task if kind == "task" else project)(db)
    ins(db, "comment", entity_kind=kind, entity_id=entity, author_label="x", body="הערה אישית")
    db.execute("DELETE FROM " + kind + " WHERE id=?", (entity,))
    assert count(db, "comment", "entity_kind=? AND entity_id=?", (kind, entity)) == 0, "orphan comment left behind"


# ============================================================================= append-only histories


def _history_rows(conn):
    entity = task(conn)  # histories must name an existing entity
    return {
        "audit_log": ins(conn, "audit_log", occurred_at=NOW, actor_label="a", entity_kind="task", operation="created"),
        "progress_history": ins(conn, "progress_history", entity_kind="task", entity_id=entity, occurred_at=NOW,
                                percent=10, numerator=1, denominator=10, basis="steps"),
        "deadline_history": ins(conn, "deadline_history", entity_kind="task", entity_id=entity, occurred_at=NOW,
                                field="current_due", old_value="2026-01-01", new_value="2026-02-01",
                                reason="עיכוב", actor_label="a"),
    }


APPEND_ONLY = {"audit_log": "audit_append_only", "progress_history": "history_append_only",
               "deadline_history": "history_append_only"}
APPEND_ONLY_UPDATES = {
    "audit_log": "UPDATE audit_log SET operation='forged'",
    "progress_history": "UPDATE progress_history SET percent=99",
    "deadline_history": "UPDATE deadline_history SET new_value='2030-01-01'",
}


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_append_only_tables_refuse_update_and_delete(db, table):
    _history_rows(db)
    before = [tuple(r) for r in db.execute("SELECT * FROM " + table)]
    must_refuse(db, APPEND_ONLY_UPDATES[table], match="^" + APPEND_ONLY[table] + "$")
    must_refuse(db, "UPDATE " + table + " SET id = id", match="^" + APPEND_ONLY[table] + "$")  # even a no-op write
    must_refuse(db, "UPDATE " + table + " SET id = id + 100", match="^" + APPEND_ONLY[table] + "$")
    must_refuse(db, "DELETE FROM " + table + " WHERE id = 1", match="^" + APPEND_ONLY[table] + "$")
    must_refuse(db, "DELETE FROM " + table, match="^" + APPEND_ONLY[table] + "$")
    assert [tuple(r) for r in db.execute("SELECT * FROM " + table)] == before


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_append_only_tables_accept_new_rows_and_keep_ids_increasing(db, table):
    first = _history_rows(db)[table]
    second = _history_rows(db)[table]
    assert second > first


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_append_only_upsert_cannot_edit_a_row(db, table):
    _history_rows(db)
    cols = {"audit_log": "(id,occurred_at,actor_label,entity_kind,operation) VALUES (1,'t','evil','x','forged')",
            "progress_history": "(id,entity_kind,entity_id,occurred_at,percent) VALUES (1,'task',1,'t',99)",
            "deadline_history": "(id,entity_kind,entity_id,occurred_at,field,actor_label) "
                                "VALUES (1,'task',1,'t','current_due','evil')"}[table]
    set_col = {"audit_log": "actor_label", "progress_history": "percent", "deadline_history": "actor_label"}[table]
    must_refuse(db, "INSERT INTO " + table + cols + " ON CONFLICT(id) DO UPDATE SET " + set_col + " = excluded." + set_col,
                match="^" + APPEND_ONLY[table] + "$")


@pytest.mark.parametrize("table", APPEND_ONLY)
@pytest.mark.parametrize("verb", ["INSERT OR REPLACE", "REPLACE"])
def test_insert_or_replace_cannot_rewrite_append_only_rows(db, table, verb):
    """Regression guard (was HIGH). SQLite only fires DELETE triggers for rows removed by a REPLACE conflict when ``recursive_triggers`` is
    ON, and the application connection left it OFF (it is now ON; see tests/test_db_foundation.py). So the append-only guard (audit trail, progress and deadline
    history) can be bypassed with legal-looking SQL, e.g. by an import using ``INSERT OR REPLACE``.

    Repro: INSERT OR REPLACE INTO audit_log(id,occurred_at,actor_label,entity_kind,operation)
           VALUES (1,'t','evil','x','forged');   -> row 1 silently rewritten.
    Fix: ``PRAGMA recursive_triggers=ON`` in ``database.connection.connect()`` and ``memory_connection()`` (verified:
    DELETE triggers then fire on REPLACE and abort); keep a regression test on a real workspace connection.
    """
    _history_rows(db)
    before = [tuple(r) for r in db.execute("SELECT * FROM " + table)]
    forged = {
        "audit_log": "(id,occurred_at,actor_label,entity_kind,operation) VALUES (1,'t','evil','x','forged')",
        "progress_history": "(id,entity_kind,entity_id,occurred_at,percent) VALUES (1,'task',1,'t',99)",
        "deadline_history": "(id,entity_kind,entity_id,occurred_at,field,actor_label) "
                            "VALUES (1,'task',1,'t','current_due','evil')",
    }[table]
    try:
        must_refuse(db, verb + " INTO " + table + forged, match="append_only", why=f"{verb} rewrote {table} row 1")
    finally:
        after = [tuple(r) for r in db.execute("SELECT * FROM " + table)]
    assert after == before, f"{table} history was rewritten"


def test_insert_or_replace_cannot_rewrite_history_on_a_real_workspace(bare_session):
    """Regression guard (was HIGH). Same defect on the real application connection (file workspace opened by ``open_workspace``)."""
    conn = bare_session.conn
    first = conn.execute("SELECT id, actor_label FROM audit_log ORDER BY id LIMIT 1").fetchone()
    must_refuse(
        conn,
        "INSERT OR REPLACE INTO audit_log(id,occurred_at,actor_label,entity_kind,operation) VALUES (?,?,?,?,?)",
        (first["id"], NOW, "evil", "x", "forged"), match="audit_append_only", why="audit row rewritten")
    assert conn.execute("SELECT actor_label FROM audit_log WHERE id=?", (first["id"],)).fetchone()[0] != "evil"


@pytest.mark.parametrize("table,column,bad", [
    ("progress_history", "occurred_at", "garbage"),
    ("deadline_history", "occurred_at", "yesterday"),
    ("deadline_history", "actor_label", ""),
    ("deadline_history", "new_value", "not a date"),
    ("deadline_history", "old_value", "2026-02-30"),
])
def test_append_only_history_refuses_garbage_it_could_never_repair(db, table, column, bad):
    """Regression guard (was LOW). History rows are immutable, so a malformed row is permanent, yet nothing validates timestamps, the
    actor label, or that a deadline change really holds dates.

    Repro: INSERT INTO deadline_history(...,occurred_at,...) VALUES (...,'garbage',...);
    Fix: ``CHECK (julianday(occurred_at) IS NOT NULL)``, ``CHECK (length(trim(actor_label)) > 0)``,
    ``CHECK (new_value IS NULL OR date(new_value) IS new_value)`` (same for old_value).
    """
    entity = task(db)  # a real entity, so that only the garbage can be the reason for the refusal
    row = {
        "progress_history": dict(entity_kind="task", entity_id=entity, occurred_at=NOW, percent=10),
        "deadline_history": dict(entity_kind="task", entity_id=entity, occurred_at=NOW, field="current_due",
                                 old_value="2026-01-01", new_value="2026-02-01", actor_label="a"),
    }[table]
    names = list(row)
    sql = "INSERT INTO " + table + " (" + ", ".join(names) + ") VALUES (" + ", ".join("?" for _ in names) + ")"
    db.execute(sql, list(row.values()))  # the unspoiled row is legal
    row[column] = bad
    must_refuse(db, sql, list(row.values()), match="CHECK constraint failed",
                why=f"{table}.{column} = {bad!r} stored permanently")


def test_progress_history_refuses_a_percentage_with_a_zero_denominator(db):
    """Regression guard (was LOW). Spec 11: "Validate zero denominators"; an empty project is N/A, never a percentage. The append-only
    progress history can however store ``percent = 50`` computed from ``denominator = 0``.

    Repro: INSERT INTO progress_history(entity_kind,entity_id,occurred_at,percent,numerator,denominator)
           VALUES ('task',1,'t',50,1,0);
    Fix: ``CHECK (percent IS NULL OR denominator IS NULL OR denominator > 0)``.
    """
    entity = task(db)
    db.execute("INSERT INTO progress_history(entity_kind,entity_id,occurred_at,percent,numerator,denominator) "
               "VALUES ('task',?,?,50,1,2)", (entity, NOW))
    must_refuse(db, "INSERT INTO progress_history(entity_kind,entity_id,occurred_at,percent,numerator,denominator) "
                    "VALUES ('task',?,?,50,1,0)", (entity, NOW), match="CHECK constraint failed",
                why="percent=50 with denominator=0")


@pytest.mark.parametrize("table,column", [("step", "weight"), ("task", "agg_weight")])
def test_infinite_weight_fails_the_positive_weight_check(db, table, column):
    """Regression guard (was LOW). ``weight > 0`` also accepts +Infinity (``1e999``); weighted progress ``sum(w*c)/sum(w)`` then becomes
    NaN (stored as NULL). Spec 11 requires positive weights.

    Repro: INSERT INTO step(...,weight,...) VALUES (...,1e999,...);
    Fix: ``CHECK (weight IS NULL OR (weight > 0 AND weight < 1e15))`` (and for ``agg_weight``).
    """
    if table == "step":
        tid = task(db)
        must_refuse(db, "INSERT INTO step(uid,task_id,name,weight,created_at,updated_at) VALUES('u',?,'s',1e999,?,?)",
                    (tid, NOW, NOW), why="step weight = +Infinity accepted")
    else:
        must_refuse(db, "INSERT INTO task(uid,title,title_norm,agg_weight,created_at,updated_at) "
                        "VALUES('u','t','t',1e999,?,?)", (NOW, NOW), why="task agg_weight = +Infinity accepted")


@pytest.mark.parametrize("table,column,bad_values", [
    ("person", "notify_json", ["[1]", '"x"', "1", "null", "true"]),
    ("field_definition", "rules_json", ["[1]", '"regex"', "5", "true"]),
], ids=["person.notify_json", "field_definition.rules_json"])
def test_json_settings_columns_must_hold_objects(db, table, column, bad_values):
    """Regression guard (was LOW). ``notify_json`` (default '{}') and ``rules_json`` ("min/max/max_length only") are key/value settings but
    ``json_valid`` also accepts arrays and scalars, which every reader would have to defend against.

    Repro: INSERT INTO person(...,notify_json,...) VALUES (...,'[1]',...);
    Fix: ``CHECK (json_type(notify_json) = 'object')`` / ``CHECK (rules_json IS NULL OR json_type(rules_json) = 'object')``.
    """
    wt = work_type(db)
    if table == "person":
        def attempt(bad):
            return ins(db, "person", display_name="n", notify_json=bad)
    else:
        def attempt(bad):
            return ins(db, "field_definition", work_type_id=wt, key="kk", label="l", data_type="number", rules_json=bad)
    accepted = accepted_among(db, [(b, lambda b=b: attempt(b)) for b in bad_values])
    assert not accepted, f"{table}.{column} accepted non-object JSON {accepted}"


# ================================================================================== STRICT typing

STRICT_CASES = [
    ("task.estimated_effort_h", "INSERT INTO task(uid,title,title_norm,estimated_effort_h,created_at,updated_at) "
     "VALUES('u','t','t',?,?,?)", "abc", "TEXT value in REAL"),
    ("task.sort_order", "INSERT INTO task(uid,title,title_norm,sort_order,created_at,updated_at) "
     "VALUES('u','t','t',?,?,?)", "abc", "TEXT value in INTEGER"),
    ("task.sort_order.fractional", "INSERT INTO task(uid,title,title_norm,sort_order,created_at,updated_at) "
     "VALUES('u','t','t',?,?,?)", 1.5, "REAL value in INTEGER"),
    ("task.title.blob", "INSERT INTO task(uid,title,title_norm,created_at,updated_at) VALUES('u',?,'t',?,?)",
     b"abc", "BLOB value in TEXT"),
    ("project.budget_planned", "INSERT INTO project(uid,name,name_norm,budget_planned,created_at,updated_at) "
     "VALUES('u','p','p',?,?,?)", "ten", "TEXT value in REAL"),
    ("step.position", "INSERT INTO step(uid,task_id,name,position,created_at,updated_at) "
     "VALUES('u',1,'s',?,?,?)", "first", "TEXT value in INTEGER"),
    ("priority_level.rank", "INSERT INTO priority_level(uid,name,name_norm,rank,created_at,updated_at) "
     "VALUES('u','p','p',?,?,?)", "high", "TEXT value in INTEGER"),
    ("deadline_policy.approaching_days", "INSERT INTO deadline_policy(scope,approaching_days,created_at,updated_at) "
     "VALUES('workspace',?,?,?)", "three", "TEXT value in INTEGER"),
    ("progress_history.percent", "INSERT INTO progress_history(entity_kind,entity_id,occurred_at,percent) "
     "VALUES('task',1,?,?)", "half", "TEXT value in REAL"),
    ("task_dependency.lag_days", "INSERT INTO task_dependency(predecessor_id,successor_id,lag_days) "
     "VALUES(1,2,?)", "soon", "TEXT value in INTEGER"),
]


@pytest.mark.parametrize("case,sql,value,message", STRICT_CASES, ids=[c[0] for c in STRICT_CASES])
def test_strict_tables_refuse_values_of_the_wrong_storage_class(db, case, sql, value, message):
    task(db, "a")
    task(db, "b")
    params = [value, NOW, NOW] if sql.count("?") == 3 else (
        [NOW, value] if case.startswith("progress_history") else [value])
    with pytest.raises(sqlite3.IntegrityError, match=message):
        db.execute(sql, params)


def test_nan_is_stored_as_null_never_as_a_number(db):
    """SQLite turns NaN into NULL, so a NaN weight degrades to "no weight" instead of poisoning aggregates."""
    sid = step(db, task(db), weight=float("nan"))
    assert db.execute("SELECT weight FROM step WHERE id=?", (sid,)).fetchone()[0] is None


def test_person_notification_preferences_default_to_an_empty_object(db):
    pid = person(db)
    assert db.execute("SELECT notify_json FROM person WHERE id=?", (pid,)).fetchone()[0] == "{}"


def test_strict_tables_coerce_only_lossless_numeric_text(db):
    """'12' into INTEGER and 12.0 into INTEGER are converted (documented STRICT behavior); 'abc' / 1.5 are not."""
    tid = task(db, sort_order="12")
    assert db.execute("SELECT sort_order, typeof(sort_order) FROM task WHERE id=?", (tid,)).fetchone()[:] == (12, "integer")
    tid = task(db, sort_order=12.0)
    assert db.execute("SELECT typeof(sort_order) FROM task WHERE id=?", (tid,)).fetchone()[0] == "integer"


def test_updates_are_type_checked_too(db):
    tid = task(db)
    must_refuse(db, "UPDATE task SET estimated_effort_h='abc' WHERE id=?", (tid,), match="TEXT value in REAL")
    must_refuse(db, "UPDATE task SET state=5 WHERE id=?", (tid,), match="CHECK constraint failed")


# ============================================================ the same invariants on a real workspace


def scenario(conn) -> int:
    """A compact script of legal statements and refusals; returns how many refusals were proven."""
    proven = 0

    def refuse(sql, params=(), match="."):
        nonlocal proven
        must_refuse(conn, sql, params, match=match)
        proven += 1

    unique = uuid.uuid4().hex[:8]
    root = project(conn, "שורש " + unique)
    child = project(conn, "ילד " + unique, parent=root)
    refuse("UPDATE project SET parent_id=? WHERE id=?", (child, root), "^project_cycle$")
    refuse("UPDATE project SET parent_id = id WHERE id=?", (root,), "^project_cycle$")
    refuse("INSERT INTO project(uid,name,name_norm,planned_start,created_at,updated_at) VALUES('x','a','a','2026-02-30',?,?)",
           (NOW, NOW), "CHECK constraint failed")
    refuse("INSERT INTO project(uid,name,name_norm,state,created_at,updated_at) VALUES('x','a','a','archived',?,?)",
           (NOW, NOW), "CHECK constraint failed")
    p1, p2 = person(conn, "א " + unique), person(conn, "ב " + unique)
    ins(conn, "project_member", project_id=root, person_id=p1, role="leader", created_at=NOW)
    refuse("INSERT INTO project_member(project_id,person_id,role,created_at) VALUES(?,?,'leader',?)",
           (root, p2, NOW), "UNIQUE constraint failed")
    t1, t2, t3 = (task(conn, f"{i} {unique}", project_id=child) for i in range(3))
    ins(conn, "task_dependency", predecessor_id=t1, successor_id=t2)
    ins(conn, "task_dependency", predecessor_id=t2, successor_id=t3)
    refuse("INSERT INTO task_dependency(predecessor_id,successor_id) VALUES(?,?)", (t3, t1), "^dependency_cycle$")
    refuse("UPDATE task_dependency SET successor_id=? WHERE predecessor_id=?", (t3, t1), "^dependency_immutable$")
    refuse("INSERT INTO step(uid,task_id,name,state,fraction,created_at,updated_at) VALUES('x',?,'s','done',0.5,?,?)",
           (t1, NOW, NOW), "CHECK constraint failed")
    refuse("INSERT INTO task(uid,title,title_norm,estimated_effort_h,created_at,updated_at) VALUES('x','t','t','abc',?,?)",
           (NOW, NOW), "TEXT value in REAL")
    wt = work_type(conn, "סוג " + unique)
    fnum = field(conn, wt, "num", "number")
    fchoice = field(conn, wt, "pick", "choice")
    other_choice = choice(conn, field(conn, wt, "pick2", "choice"), "z9")
    refuse("INSERT INTO task_field_value(task_id,field_id,v_text) VALUES(?,?,'x')", (t1, fnum), "^field_type_mismatch$")
    refuse("INSERT INTO task_field_value(task_id,field_id,v_choice_id) VALUES(?,?,?)", (t1, fchoice, other_choice),
           "^field_choice_mismatch$")
    refuse("UPDATE field_definition SET key='renamed' WHERE id=?", (fnum,), "^field_immutable$")
    audit = ins(conn, "audit_log", occurred_at=NOW, actor_label="a", entity_kind="task", operation="created")
    refuse("UPDATE audit_log SET operation='forged' WHERE id=?", (audit,), "^audit_append_only$")
    ins(conn, "progress_history", entity_kind="task", entity_id=t1, occurred_at=NOW, percent=50)
    refuse("DELETE FROM progress_history", match="^history_append_only$")
    refuse("DELETE FROM project WHERE id=?", (root,), "FOREIGN KEY constraint failed")
    cat = ins(conn, "category", name="קטגוריה " + unique)
    refuse("INSERT INTO category(uid,name,name_norm,created_at,updated_at) VALUES('x','x',?,?,?)",
           (rm_norm("קטגוריה " + unique), NOW, NOW), "UNIQUE constraint failed")
    assert cat > 0
    return proven


def test_scenario_on_memory_connection(db):
    assert scenario(db) >= 16


def test_scenario_on_a_real_workspace_with_the_app_connection_settings(bare_session):
    """Real ``.rmdb`` file, ``connect()`` pragmas (foreign_keys ON, trusted_schema OFF, secure_delete ON,
    synchronous FULL): every trigger/CHECK/partial-index expression must still evaluate (``trusted_schema=OFF``
    forbids unsafe functions in schema objects)."""
    conn = bare_session.conn
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA trusted_schema").fetchone()[0] == 0
    conn.execute("BEGIN")
    try:
        assert scenario(conn) >= 16
    finally:
        conn.execute("ROLLBACK")
    assert count(conn, "project") == 0 and count(conn, "task") == 0


def test_real_workspace_schema_is_intact_after_creation(bare_session):
    conn = bare_session.conn
    assert integrity_check(conn)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert {"project_no_cycle", "subject_no_cycle", "task_dependency_no_cycle", "field_definition_immutable",
            "progress_history_no_update", "deadline_history_no_delete", "audit_log_no_update"} <= names


def test_seeded_workspace_satisfies_the_work_model_invariants(session):
    """Holds for whatever configuration the seed task ships (vacuous while the seed is a no-op)."""
    conn = session.conn
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert integrity_check(conn)
    for table in ("category", "subject", "tag", "priority_level", "status_label", "work_type"):
        assert count(conn, table, "name_norm IS NULL OR name_norm = ''") == 0, table
    defaults = conn.execute("SELECT semantic, count(*) n FROM status_label WHERE is_default=1 AND archived_at IS NULL "
                            "GROUP BY semantic").fetchall()
    assert all(r["n"] == 1 for r in defaults)
    for row in conn.execute("SELECT key, data_type FROM field_definition"):
        assert re.fullmatch(r"[a-z][a-z0-9_]*", row["key"]), f"seeded field key {row['key']!r} is not an identifier"
    for row in conn.execute("SELECT key FROM field_choice"):
        assert re.fullmatch(r"[a-z0-9][a-z0-9_]*", row["key"]), f"seeded choice key {row['key']!r}"
    for row in conn.execute("SELECT id FROM project WHERE parent_id = id"):
        pytest.fail(f"self-parented seeded project {row['id']}")
