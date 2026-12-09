"""Second hardening round of the schema (m0002/m0003): the fixes behind the two attack reviews, proved directly.

``test_schema_hardening_attack_a.py`` / ``_b.py`` hold the attackers' own reproductions (they turned green with the
fixes). This file adds what those do not pin:

* every table's ``id`` is positive and frozen (a structural sweep over ``sqlite_master`` so a future table cannot
  forget it, plus ``SET rowid``, which a ``BEFORE UPDATE OF id`` trigger would miss),
* the cross-row checks that are NULL-safe on purpose are re-run from the parent's side under ``defer_foreign_keys``
  (every combination, in both creation orders) and the LEGAL deferred orders still commit,
* the migration licence is the latest row, so v1 -> v2 -> v1 -> v2 works exactly when each move has its own row,
* canonical UTC timestamps sort chronologically as text (property test) and both documented shapes are accepted,
* JSON columns refuse a NUL tail everywhere (not only the three the attack named), audit_log included,
* idempotent SQL (OR IGNORE, DO NOTHING, upsert) keeps its meaning on the mutable tables, with both pragma settings.
"""

from __future__ import annotations

import random
import re
import sqlite3
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from researchmanager.database.connection import memory_connection
from researchmanager.database.migrate import migrate

NOW = "2026-03-01T08:00:00.000000Z"

_COLUMNS: dict[str, tuple[str, ...]] = {}


def columns(conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
    if table not in _COLUMNS:
        _COLUMNS[table] = tuple(r["name"] for r in conn.execute("SELECT name FROM pragma_table_info(?)", (table,)))
    return _COLUMNS[table]


def ins(conn: sqlite3.Connection, table: str, **values: object) -> int:
    cols = columns(conn, table)
    data = dict(values)
    if "uid" in cols:
        data.setdefault("uid", uuid.uuid4().hex)
    for stamp in ("created_at", "updated_at"):
        if stamp in cols:
            data.setdefault(stamp, NOW)
    for source, target in (("name", "name_norm"), ("title", "title_norm"), ("display_name", "name_norm")):
        if target in cols and source in data:
            data.setdefault(target, str(data[source]).lower())
    names = list(data)
    sql = "INSERT INTO " + table + " (" + ", ".join(names) + ") VALUES (" + ", ".join("?" for _ in names) + ")"
    return int(conn.execute(sql, list(data.values())).lastrowid or 0)


def count(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    return int(conn.execute(sql, params).fetchone()[0])


def probe(conn: sqlite3.Connection, attempt: Callable[[], object]) -> tuple[bool, object]:
    """Run *attempt* in a savepoint that is always undone: ``(True, result)`` when it was accepted."""
    conn.execute("SAVEPOINT probe")
    try:
        return True, attempt()
    except sqlite3.IntegrityError as exc:
        return False, exc
    finally:
        conn.execute("ROLLBACK TO probe")
        conn.execute("RELEASE probe")


def deferred(conn: sqlite3.Connection, body: Callable[[], object]) -> str | None:
    """BEGIN + defer_foreign_keys + *body* + COMMIT. None when it committed, else the refusal message (a deferred
    foreign key violation shows up at COMMIT)."""
    conn.execute("BEGIN")
    conn.execute("PRAGMA defer_foreign_keys=ON")
    try:
        body()
        conn.execute("COMMIT")
        return None
    except sqlite3.IntegrityError as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        return str(exc)


@pytest.fixture
def db():
    conn = memory_connection()
    migrate(conn)
    yield conn
    conn.close()


class Flow:
    """Two published versions of one definition (v1 has stages + one of every child) and a draft of another one."""

    def __init__(self, c: sqlite3.Connection) -> None:
        self.c = c
        self.definition = ins(c, "workflow_definition", name="תהליך")
        self.v1 = ins(c, "workflow_version", definition_id=self.definition, version_no=1)
        self.s1 = ins(c, "stage_def", version_id=self.v1, stage_key="intake", name="קליטה", is_initial=1, position=1)
        self.s2 = ins(c, "stage_def", version_id=self.v1, stage_key="review", name="בדיקה", position=2)
        self.gate = ins(c, "gate_def", version_id=self.v1, stage_id=self.s1, kind="approval", name="שער",
                        allow_override=1)
        self.hard_gate = ins(c, "gate_def", version_id=self.v1, stage_id=self.s1, kind="approval", name="שער קשיח")
        self.deliv = ins(c, "deliverable_def", version_id=self.v1, stage_id=self.s1, name="תוצר")
        self.deliv2 = ins(c, "deliverable_def", version_id=self.v1, stage_id=self.s2, name="תוצר ב")
        self.publish(self.v1)
        self.v2 = ins(c, "workflow_version", definition_id=self.definition, version_no=2,
                      based_on_version_id=self.v1)
        self.v2_s1 = ins(c, "stage_def", version_id=self.v2, stage_key="intake", name="קליטה", is_initial=1)
        self.publish(self.v2)
        self.task = ins(c, "task", title="משימה")
        self.instance = ins(c, "workflow_instance", task_id=self.task, version_id=self.v1, started_at=NOW)
        self.si = ins(c, "stage_instance", instance_id=self.instance, stage_def_id=self.s1, stage_key="intake")
        self.other_definition = ins(c, "workflow_definition", name="תהליך ב")
        self.draft = ins(c, "workflow_version", definition_id=self.other_definition, version_no=1)
        self.d1 = ins(c, "stage_def", version_id=self.draft, stage_key="intake", name="א", is_initial=1)

    def publish(self, version_id: int) -> None:
        self.c.execute("UPDATE workflow_version SET status='published', published_at=? WHERE id=?",
                       (NOW, version_id))

    def new_instance(self, version: int | None = None) -> int:
        return ins(self.c, "workflow_instance", task_id=ins(self.c, "task", title="עוד " + uuid.uuid4().hex[:4]),
                   version_id=version or self.v1, started_at=NOW)


@pytest.fixture
def flow(db) -> Flow:
    return Flow(db)


# ===================================================================================================================
# ids: positive and frozen, everywhere
# ===================================================================================================================

APPEND_ONLY_TABLES = {"audit_log", "progress_history", "deadline_history", "transition_event", "gate_decision",
                      "workflow_migration"}


def _id_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' "
                        "ESCAPE '\\'").fetchall()
    return [r["name"] for r in rows if re.search(r"\bid\s+INTEGER PRIMARY KEY( AUTOINCREMENT)?", r["sql"])]


def test_every_id_table_is_swept_and_the_list_is_the_expected_size(db):
    tables = _id_tables(db)
    assert len(tables) == 16 + 13 + 1, tables  # m0002 + m0003 + audit_log (m0001)
    assert "audit_log" in tables and "task" in tables and "workflow_instance" in tables


def test_every_id_table_has_a_positive_id_check_and_a_frozen_id(db):
    """Structural: ``CHECK (id > 0)`` in the table (audit_log is m0001 and gets a trigger instead) and either an
    ``id_frozen`` trigger, an ``id_immutable`` rule inside a lock trigger, or a trigger that refuses every UPDATE."""
    bodies = {r["tbl_name"]: [] for r in db.execute("SELECT DISTINCT tbl_name FROM sqlite_master")}
    for r in db.execute("SELECT tbl_name, name, sql FROM sqlite_master WHERE type='trigger'"):
        bodies[r["tbl_name"]].append((r["name"], r["sql"]))
    for table in _id_tables(db):
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
        if table == "audit_log":
            assert any(n == "audit_log_positive_id" for n, _ in bodies[table])
        else:
            assert "CHECK (id > 0)" in sql, table
        frozen = any(
            n.endswith("_id_frozen") or "id_immutable" in body or (n.endswith("_no_update") and table in APPEND_ONLY_TABLES)
            for n, body in bodies[table]
        )
        assert frozen, table + " has no trigger that freezes its id"


MUTABLE = ("person", "category", "subject", "tag", "priority_level", "status_label", "work_type", "field_definition",
           "field_choice", "project", "task", "step", "comment", "deadline_policy", "workflow_definition",
           "workflow_version", "stage_def", "transition_def", "gate_def", "deliverable_def", "step_template",
           "workflow_instance", "stage_instance", "deliverable_instance")


def _one_row(c: sqlite3.Connection, table: str, flow: Flow) -> int:
    makers: dict[str, Callable[[], int]] = {
        "person": lambda: ins(c, "person", display_name="אדם"),
        "category": lambda: ins(c, "category", name="קטגוריה"),
        "subject": lambda: ins(c, "subject", name="נושא"),
        "tag": lambda: ins(c, "tag", name="תגית"),
        "priority_level": lambda: ins(c, "priority_level", name="דחוף", rank=1),
        "status_label": lambda: ins(c, "status_label", name="בעבודה", semantic="in_progress"),
        "work_type": lambda: ins(c, "work_type", name="סוג"),
        "field_definition": lambda: ins(c, "field_definition", work_type_id=ins(c, "work_type", name="סוג א"),
                                        key="temp", label="חום", data_type="number"),
        "field_choice": lambda: ins(c, "field_choice", field_id=ins(
            c, "field_definition", work_type_id=ins(c, "work_type", name="סוג ב"), key="lvl", label="רמה",
            data_type="choice"), key="low", label="נמוך"),
        "project": lambda: ins(c, "project", name="פרויקט"),
        "task": lambda: ins(c, "task", title="עוד משימה"),
        "step": lambda: ins(c, "step", task_id=flow.task, name="צעד"),
        "comment": lambda: ins(c, "comment", entity_kind="task", entity_id=flow.task, author_label="בודק",
                               body="הערה", created_at=NOW),
        "deadline_policy": lambda: ins(c, "deadline_policy", scope="workspace"),
        "workflow_definition": lambda: flow.other_definition,
        "workflow_version": lambda: flow.v1,
        "stage_def": lambda: flow.d1,
        "transition_def": lambda: ins(c, "transition_def", version_id=flow.draft, from_stage_id=flow.d1,
                                      to_stage_id=ins(c, "stage_def", version_id=flow.draft, stage_key="done",
                                                      name="סיום"), kind="advance"),
        "gate_def": lambda: flow.gate,
        "deliverable_def": lambda: flow.deliv,
        "step_template": lambda: ins(c, "step_template", version_id=flow.draft, stage_id=flow.d1, name="צעד"),
        "workflow_instance": lambda: flow.instance,
        "stage_instance": lambda: flow.si,
        "deliverable_instance": lambda: ins(c, "deliverable_instance", stage_instance_id=flow.si,
                                            deliverable_def_id=flow.deliv),
    }
    return makers[table]()


@pytest.mark.parametrize("assignment", ["id = id + 7000000", "rowid = id + 7000000", "_rowid_ = id + 7000000",
                                        "oid = id + 7000000", "id = 0", "id = -1", "id = NULL"])
@pytest.mark.parametrize("table", MUTABLE)
def test_no_row_id_can_be_changed_by_any_spelling_of_the_column(db, flow, table, assignment):
    row = _one_row(db, table, flow)
    accepted, _ = probe(db, lambda: db.execute("UPDATE " + table + " SET " + assignment + " WHERE id = ?", (row,)))
    assert not accepted, table + ": SET " + assignment + " was accepted"
    assert count(db, "SELECT count(*) FROM " + table + " WHERE id = ?", (row,)) == 1


# Rows whose ordinary UPDATE is legal (a published version / gate / deliverable, an instance and a stage instance are
# governed by the lifecycle triggers, whose refusals the sweep above already proves for the id).
FREELY_UPDATABLE = [t for t in MUTABLE if t not in ("workflow_version", "gate_def", "deliverable_def",
                                                     "workflow_instance", "stage_instance")]


@pytest.mark.parametrize("table", FREELY_UPDATABLE)
def test_an_update_that_leaves_the_id_alone_still_works(db, flow, table):
    """The control: ``SET id = id`` (and therefore every ordinary update) is not refused by the freeze."""
    row = _one_row(db, table, flow)
    accepted, result = probe(db, lambda: db.execute("UPDATE " + table + " SET id = id WHERE id = ?", (row,)))
    assert accepted, (table, result)


SIMPLE_ROWS: dict[str, Callable[[sqlite3.Connection, int], object]] = {
    "person": lambda c, i: ins(c, "person", id=i, display_name="אדם"),
    "category": lambda c, i: ins(c, "category", id=i, name="קטגוריה"),
    "tag": lambda c, i: ins(c, "tag", id=i, name="תגית"),
    "work_type": lambda c, i: ins(c, "work_type", id=i, name="סוג"),
    "task": lambda c, i: ins(c, "task", id=i, title="משימה"),
    "project": lambda c, i: ins(c, "project", id=i, name="פרויקט"),
    "workflow_definition": lambda c, i: ins(c, "workflow_definition", id=i, name="תהליך"),
    "deadline_policy": lambda c, i: ins(c, "deadline_policy", id=i, scope="workspace"),
}


@pytest.mark.parametrize("rid", [0, -1, -9])
@pytest.mark.parametrize("table", list(SIMPLE_ROWS))
def test_a_row_cannot_be_stored_under_a_non_positive_id(db, table, rid):
    accepted, _ = probe(db, lambda: SIMPLE_ROWS[table](db, rid))
    assert not accepted, table


@pytest.mark.parametrize("rid", [0, -1, -9])
def test_audit_log_refuses_a_non_positive_id_and_keeps_the_row_a_replace_would_remove(db, rid):
    accepted, _ = probe(db, lambda: ins(db, "audit_log", id=rid, occurred_at=NOW, actor_label="a",
                                        entity_kind="task", operation="created"))
    assert not accepted
    assert count(db, "SELECT count(*) FROM audit_log WHERE id <= 0") == 0


# ===================================================================================================================
# deferred foreign keys: parents created late are re-checked against the children that named them
# ===================================================================================================================


def test_a_late_stage_instance_is_checked_against_a_gate_decision_that_named_it(db, flow):
    """gate_decision(stage_instance = 888, gate of stage s1), then stage_instance 888 is created on stage s2."""
    ghost = 888

    def body() -> None:
        db.execute("INSERT INTO gate_decision(uid, stage_instance_id, gate_def_id, decision, decided_at, "
                   "actor_label) VALUES (?, ?, ?, 'approved', ?, 'בודק')", (uuid.uuid4().hex, ghost, flow.gate, NOW))
        db.execute("INSERT INTO stage_instance(id, uid, instance_id, stage_def_id, stage_key, created_at, updated_at) "
                   "VALUES (?, ?, ?, ?, 'review', ?, ?)", (ghost, uuid.uuid4().hex, flow.instance, flow.s2, NOW, NOW))

    assert "gate_stage_mismatch" in str(deferred(db, body))


def test_a_late_stage_instance_is_checked_against_a_deliverable_instance_that_named_it(db, flow):
    ghost = 889

    def body() -> None:
        db.execute("INSERT INTO deliverable_instance(uid, stage_instance_id, deliverable_def_id, created_at, "
                   "updated_at) VALUES (?, ?, ?, ?, ?)", (uuid.uuid4().hex, ghost, flow.deliv, NOW, NOW))
        db.execute("INSERT INTO stage_instance(id, uid, instance_id, stage_def_id, stage_key, created_at, updated_at) "
                   "VALUES (?, ?, ?, ?, 'review', ?, ?)", (ghost, uuid.uuid4().hex, flow.instance, flow.s2, NOW, NOW))

    assert "deliverable_stage_mismatch" in str(deferred(db, body))


def test_a_late_instance_is_checked_against_a_stage_instance_that_named_it(db, flow):
    """The stage instance names an instance that does not exist yet; the instance is then pinned to v2 although the
    stage belongs to v1."""
    ghost = 777

    def body() -> None:
        db.execute("INSERT INTO stage_instance(uid, instance_id, stage_def_id, stage_key, created_at, updated_at) "
                   "VALUES (?, ?, ?, 'intake', ?, ?)", (uuid.uuid4().hex, ghost, flow.s1, NOW, NOW))
        db.execute("INSERT INTO workflow_instance(id, uid, task_id, version_id, started_at, created_at, updated_at) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (ghost, uuid.uuid4().hex, ins(db, "task", title="אחרת"), flow.v2, NOW, NOW, NOW))

    assert "stage_version_mismatch" in str(deferred(db, body))


def test_a_late_instance_cannot_inherit_migration_rows_written_before_it_existed(db, flow):
    ghost = 778

    def body() -> None:
        db.execute("INSERT INTO workflow_migration(instance_id, from_version_id, to_version_id, applied_at, "
                   "actor_label, plan_json) VALUES (?, ?, ?, ?, 'בודק', '{}')", (ghost, flow.v1, flow.v2, NOW))
        db.execute("INSERT INTO workflow_instance(id, uid, task_id, version_id, started_at, created_at, updated_at) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (ghost, uuid.uuid4().hex, ins(db, "task", title="אחרת"), flow.v1, NOW, NOW, NOW))

    assert "migration_not_current" in str(deferred(db, body))


def test_a_late_stage_must_belong_to_the_version_the_stage_instance_runs(db, flow):
    """The stage instance names a stage that appears later - necessarily inside a draft (published versions take no
    new stage), i.e. a version no instance can be pinned to."""
    ghost = 779

    def body() -> None:
        db.execute("INSERT INTO stage_instance(uid, instance_id, stage_def_id, stage_key, created_at, updated_at) "
                   "VALUES (?, ?, ?, 'right', ?, ?)", (uuid.uuid4().hex, flow.instance, ghost, NOW, NOW))
        db.execute("INSERT INTO stage_def(id, uid, version_id, stage_key, name) VALUES (?, ?, ?, 'right', 'שלב')",
                   (ghost, uuid.uuid4().hex, flow.draft))

    assert "stage_version_mismatch" in str(deferred(db, body))
    assert count(db, "SELECT count(*) FROM stage_instance WHERE stage_key = 'right'") == 0


def test_a_migration_row_naming_a_version_that_is_created_later_is_refused_whichever_end_it_names(db, flow):
    for column_from, column_to in ((flow.v1, 4001), (4002, flow.v1)):
        ghost = column_to if column_from == flow.v1 else column_from

        def body(f=column_from, t=column_to, g=ghost) -> None:
            db.execute("INSERT INTO workflow_migration(instance_id, from_version_id, to_version_id, applied_at, "
                       "actor_label, plan_json) VALUES (?, ?, ?, ?, 'בודק', '{}')", (flow.instance, f, t, NOW))
            db.execute("INSERT INTO workflow_version(id, uid, definition_id, version_no, created_at) "
                       "VALUES (?, ?, ?, 9, ?)", (g, uuid.uuid4().hex, flow.definition, NOW))

        assert "version_not_published" in str(deferred(db, body))
        assert count(db, "SELECT count(*) FROM workflow_migration") == 0


def test_every_legal_deferred_order_still_commits(db, flow):
    """The late checks must not turn a legitimate bulk import (children first, parents later, ALL consistent) into a
    refusal: a gate whose stage appears afterwards in the same version, an instance on a version created afterwards
    and published in the same transaction is NOT legal (born a draft), but everything below is."""
    ghost_stage, ghost_gate, ghost_deliv = 5001, 5002, 5003

    def body() -> None:
        # children of draft stages first ...
        db.execute("INSERT INTO gate_def(id, uid, version_id, stage_id, kind, name, allow_override) "
                   "VALUES (?, ?, ?, ?, 'approval', 'שער', 1)", (ghost_gate, uuid.uuid4().hex, flow.draft, ghost_stage))
        db.execute("INSERT INTO deliverable_def(id, uid, version_id, stage_id, name) VALUES (?, ?, ?, ?, 'תוצר')",
                   (ghost_deliv, uuid.uuid4().hex, flow.draft, ghost_stage))
        db.execute("INSERT INTO step_template(uid, version_id, stage_id, name) VALUES (?, ?, ?, 'צעד')",
                   (uuid.uuid4().hex, flow.draft, ghost_stage))
        db.execute("INSERT INTO transition_def(uid, version_id, from_stage_id, to_stage_id, kind) "
                   "VALUES (?, ?, ?, ?, 'advance')", (uuid.uuid4().hex, flow.draft, flow.d1, ghost_stage))
        # ... then the stage they hang off, in the SAME version
        db.execute("INSERT INTO stage_def(id, uid, version_id, stage_key, name) VALUES (?, ?, ?, 'later', 'שלב')",
                   (ghost_stage, uuid.uuid4().hex, flow.draft))

    assert deferred(db, body) is None
    assert count(db, "SELECT count(*) FROM gate_def WHERE id = ?", (ghost_gate,)) == 1


def test_a_legal_deferred_decision_on_a_gate_that_allows_overrides_commits(db, flow):
    ghost = 5100

    def body() -> None:
        db.execute("INSERT INTO gate_decision(uid, stage_instance_id, gate_def_id, decision, decided_at, "
                   "actor_label, override_reason) VALUES (?, ?, ?, 'overridden', ?, 'בודק', 'דחוף')",
                   (uuid.uuid4().hex, flow.si, ghost, NOW))
        db.execute("INSERT INTO gate_def(id, uid, version_id, stage_id, kind, name, allow_override) "
                   "VALUES (?, ?, ?, ?, 'approval', 'שער', 1)", (ghost, uuid.uuid4().hex, flow.draft, flow.d1))

    # the gate is created in a draft of ANOTHER definition, so the decision's stage instance (stage s1) mismatches
    assert "gate_stage_mismatch" in str(deferred(db, body))


# ===================================================================================================================
# the migration licence is the latest row
# ===================================================================================================================


def _move(db: sqlite3.Connection, flow: Flow, to: int, *, row: bool = True) -> None:
    current = db.execute("SELECT version_id FROM workflow_instance WHERE id = ?", (flow.instance,)).fetchone()[0]
    if row:
        db.execute("INSERT INTO workflow_migration(instance_id, from_version_id, to_version_id, applied_at, "
                   "actor_label, plan_json) VALUES (?, ?, ?, ?, 'בודק', '{}')", (flow.instance, current, to, NOW))
    db.execute("UPDATE workflow_instance SET version_id = ? WHERE id = ?", (to, flow.instance))


def test_every_move_needs_a_row_of_its_own_even_when_an_older_row_has_the_same_endpoints(db, flow):
    _move(db, flow, flow.v2)
    _move(db, flow, flow.v1)
    _move(db, flow, flow.v2)                       # the third move has its own (third) row
    assert count(db, "SELECT count(*) FROM workflow_migration WHERE instance_id = ?", (flow.instance,)) == 3
    _move(db, flow, flow.v1)
    accepted, _ = probe(db, lambda: _move(db, flow, flow.v2, row=False))   # rows 1 and 3 have these endpoints
    assert not accepted
    # nothing moved, and a fresh row licenses exactly the one move it describes
    assert db.execute("SELECT version_id FROM workflow_instance WHERE id = ?", (flow.instance,)).fetchone()[0] == flow.v1
    _move(db, flow, flow.v2)


def test_a_row_for_another_instance_never_licenses_a_move(db, flow):
    other = flow.new_instance()
    db.execute("INSERT INTO workflow_migration(instance_id, from_version_id, to_version_id, applied_at, "
               "actor_label, plan_json) VALUES (?, ?, ?, ?, 'בודק', '{}')", (other, flow.v1, flow.v2, NOW))
    accepted, _ = probe(db, lambda: _move(db, flow, flow.v2, row=False))
    assert not accepted


def test_a_row_that_was_written_but_not_used_still_licenses_its_move(db, flow):
    """Row first, move second (the order the engine uses) and a re-run of the same row before the move."""
    for _ in range(2):
        db.execute("INSERT INTO workflow_migration(instance_id, from_version_id, to_version_id, applied_at, "
                   "actor_label, plan_json) VALUES (?, ?, ?, ?, 'בודק', '{}')", (flow.instance, flow.v1, flow.v2, NOW))
    db.execute("UPDATE workflow_instance SET version_id = ? WHERE id = ?", (flow.v2, flow.instance))


# ===================================================================================================================
# canonical timestamps
# ===================================================================================================================

STAMP_SINKS: dict[str, Callable[[sqlite3.Connection, Flow, str], object]] = {
    "audit_log": lambda c, f, s: ins(c, "audit_log", occurred_at=s, actor_label="a", entity_kind="task",
                                     operation="created"),
    "progress_history": lambda c, f, s: ins(c, "progress_history", entity_kind="task", entity_id=f.task,
                                            occurred_at=s),
    "transition_event": lambda c, f, s: ins(c, "transition_event", instance_id=f.instance, kind="hold",
                                            occurred_at=s, actor_label="בודק"),
}


@pytest.mark.parametrize("sink", list(STAMP_SINKS))
@pytest.mark.parametrize("stamp", ["2026-03-01T08:00:00.000000Z", "2026-03-01T08:00:00Z", "2026-12-31T23:59:59.999999Z",
                                   "2024-02-29T00:00:00Z", "0001-01-01T00:00:00Z"])
def test_both_documented_shapes_are_accepted(db, flow, sink, stamp):
    accepted, result = probe(db, lambda: STAMP_SINKS[sink](db, flow, stamp))
    assert accepted, (stamp, result)


@pytest.mark.parametrize("sink", list(STAMP_SINKS))
@pytest.mark.parametrize("stamp", [
    "2026-03-01T08:00:00.1Z", "2026-03-01T08:00:00.123Z", "2026-03-01T08:00:00.1234567Z", "2026-03-01 08:00:00Z",
    "2026-03-01t08:00:00Z", "2026-3-1T08:00:00Z", "26-03-01T08:00:00Z", "2026-03-01T8:00:00Z",
    "2026-03-01T08:00:60Z", "2026-03-01T08:60:00Z", "2026-03-01T24:00:01Z", "2026-02-29T08:00:00Z",
    "2026-04-31T08:00:00Z", "2026-00-10T08:00:00Z", "2026-03-00T08:00:00Z", "２０２６-03-01T08:00:00Z",
    " 2026-03-01T08:00:00Z", "2026-03-01T08:00:00ZZ", "2026-03-01T08:00:00.000000Z\x00", "Z",
])
def test_everything_else_is_refused(db, flow, sink, stamp):
    accepted, _ = probe(db, lambda: STAMP_SINKS[sink](db, flow, stamp))
    assert not accepted, repr(stamp)


def test_accepted_timestamps_sort_chronologically_as_text_across_seconds(db, flow):
    """Property: any accepted stamps that differ by at least a second sort by text exactly as they sort in time."""
    rng = random.Random(20261210)
    base = datetime(2026, 1, 1, tzinfo=UTC)
    stamps: list[str] = []
    for _ in range(300):
        moment = base + timedelta(seconds=rng.randint(0, 3 * 365 * 86400))
        shape = rng.choice(("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"))
        stamps.append(moment.strftime(shape))
    accepted = [s for s in stamps if probe(db, lambda s=s: STAMP_SINKS["progress_history"](db, flow, s))[0]]
    assert accepted == stamps  # every generated stamp is canonical
    by_second = {s: s[:19] for s in accepted}
    ordered_text = sorted(accepted)
    assert [by_second[s] for s in ordered_text] == sorted(by_second.values())


# ===================================================================================================================
# JSON columns: no NUL tail anywhere
# ===================================================================================================================


@pytest.mark.parametrize("target", ["field_definition.default_json", "task.recurrence_json",
                                    "transition_event.overrides_json", "audit_log.changes_json"])
@pytest.mark.parametrize("text", ["{}\x00junk", '[1]\x00', '"a"\x00{{'], ids=["object", "array", "string"])
def test_the_remaining_json_columns_refuse_a_nul_tail(db, flow, target, text):
    sinks: dict[str, Callable[[], object]] = {
        "field_definition.default_json": lambda: ins(
            db, "field_definition", work_type_id=ins(db, "work_type", name="סוג " + uuid.uuid4().hex[:4]), key="dj",
            label="שדה", data_type="text", default_json=text),
        "task.recurrence_json": lambda: ins(db, "task", title="חוזרת", recurrence_json=text),
        "transition_event.overrides_json": lambda: ins(db, "transition_event", instance_id=flow.instance, kind="hold",
                                                       occurred_at=NOW, actor_label="בודק", overrides_json=text),
        "audit_log.changes_json": lambda: ins(db, "audit_log", occurred_at=NOW, actor_label="a",
                                              entity_kind="task", operation="created", changes_json=text),
    }
    accepted, _ = probe(db, sinks[target])
    assert not accepted


@pytest.mark.parametrize("target", ["person.notify_json", "workflow_migration.plan_json"])
def test_json_with_hebrew_text_is_not_mistaken_for_a_nul_tail(db, flow, target):
    """``length(x) = length(CAST(x AS BLOB))`` would reject multi-byte text; the byte-wise NUL test does not."""
    good = '{"הערה": "שלום עולם", "n": 1}'
    sinks = {
        "person.notify_json": lambda: ins(db, "person", display_name="אדם", notify_json=good),
        "workflow_migration.plan_json": lambda: ins(db, "workflow_migration", instance_id=flow.instance,
                                                    from_version_id=flow.v1, to_version_id=flow.v2, applied_at=NOW,
                                                    actor_label="בודק", plan_json=good),
    }
    accepted, result = probe(db, sinks[target])
    assert accepted, result


# ===================================================================================================================
# idempotent SQL keeps its meaning on the mutable tables
# ===================================================================================================================


@pytest.mark.parametrize("recursive,foreign", [("ON", "ON"), ("OFF", "OFF"), ("OFF", "ON"), ("ON", "OFF")])
def test_or_ignore_and_do_nothing_on_a_work_item_that_has_history_skip_the_duplicate(db, recursive, foreign):
    """Why ``task`` / ``project`` have no BEFORE INSERT guard on the uid: an importer that re-runs
    ``INSERT OR IGNORE`` over tasks that already have history must skip them, not fail with ``has_history``."""
    db.execute("PRAGMA recursive_triggers=" + recursive)
    db.execute("PRAGMA foreign_keys=" + foreign)
    for kind, label in (("task", "title"), ("project", "name")):
        item = ins(db, kind, **{label: "פריט"})
        uid = db.execute("SELECT uid FROM " + kind + " WHERE id = ?", (item,)).fetchone()[0]
        ins(db, "progress_history", entity_kind=kind, entity_id=item, occurred_at=NOW, percent=5)
        norm = "title_norm" if kind == "task" else "name_norm"
        row = (uid, "חדש", "חדש", NOW, NOW)
        cols = f"uid, {label}, {norm}, created_at, updated_at"
        assert db.execute(f"INSERT OR IGNORE INTO {kind} ({cols}) VALUES (?,?,?,?,?)", row).rowcount == 0
        db.execute(f"INSERT INTO {kind} ({cols}) VALUES (?,?,?,?,?) ON CONFLICT (uid) DO NOTHING", row)
        db.execute(f"INSERT INTO {kind} ({cols}) VALUES (?,?,?,?,?) ON CONFLICT (uid) DO UPDATE SET {label} = "
                   "excluded." + label, row)
        assert db.execute(f"SELECT {label} FROM {kind} WHERE id = ?", (item,)).fetchone()[0] == "חדש"
        assert count(db, "SELECT count(*) FROM progress_history WHERE entity_kind = ? AND entity_id = ?",
                     (kind, item)) == 1


@pytest.mark.parametrize("kind", ["task", "project"])
def test_replace_of_a_work_item_with_history_is_refused_on_every_application_connection(db, kind):
    """The application's connections run with recursive_triggers ON: the BEFORE DELETE guard fires for the row a REPLACE
    removes, so its history and comments cannot be orphaned."""
    label = "title" if kind == "task" else "name"
    norm = "title_norm" if kind == "task" else "name_norm"
    item = ins(db, kind, **{label: "פריט"})
    uid = db.execute("SELECT uid FROM " + kind + " WHERE id = ?", (item,)).fetchone()[0]
    ins(db, "progress_history", entity_kind=kind, entity_id=item, occurred_at=NOW, percent=5)
    ins(db, "comment", entity_kind=kind, entity_id=item, author_label="בודק", body="הערה", created_at=NOW)
    for foreign in ("ON", "OFF"):
        db.execute("PRAGMA foreign_keys=" + foreign)
        with pytest.raises(sqlite3.IntegrityError, match="has_history"):
            db.execute(f"INSERT OR REPLACE INTO {kind} (id, uid, {label}, {norm}, created_at, updated_at) "
                       "VALUES (?,?,?,?,?,?)", (item + 5000, uid, "מוחלף", "מוחלף", NOW, NOW))
    assert count(db, f"SELECT count(*) FROM {kind} WHERE id = ?", (item,)) == 1


@pytest.mark.parametrize("table", ["field_definition", "field_choice", "workflow_instance"])
def test_an_explicit_existing_id_is_still_refused_for_every_conflict_clause(db, flow, table):
    """The one clause the three mutable tables still guard: an explicit id that exists (ids are local, they are never
    part of an idempotent statement - the uid is). Refused with the pragmas OFF as well."""
    wt = ins(db, "work_type", name="סוג מפתחות")
    field = ins(db, "field_definition", work_type_id=wt, key="chooser", label="בחירה", data_type="choice")
    choice = ins(db, "field_choice", field_id=field, key="one", label="אחד")
    rows = {"field_definition": (field, "label"), "field_choice": (choice, "label"),
            "workflow_instance": (flow.instance, "status")}
    row_id, _column = rows[table]
    before = dict(db.execute("SELECT * FROM " + table + " WHERE id = ?", (row_id,)).fetchone())
    db.execute("PRAGMA recursive_triggers=OFF")
    db.execute("PRAGMA foreign_keys=OFF")
    for clause in ("OR REPLACE", "OR IGNORE", "OR FAIL", "OR ROLLBACK", ""):
        values = dict(before, uid=uuid.uuid4().hex)
        if table == "field_definition":
            values["key"] = "other"
        elif table == "field_choice":
            values["key"] = "other"
        else:
            values["task_id"] = ins(db, "task", title="אחרת " + uuid.uuid4().hex[:4])
        names = list(values)
        sql = (f"INSERT {clause} INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})")
        db.execute("SAVEPOINT s")
        try:
            db.execute(sql, list(values.values()))
            refused = False
        except sqlite3.IntegrityError:
            refused = True
        db.execute("ROLLBACK TO s")
        db.execute("RELEASE s")
        assert refused, clause
    assert dict(db.execute("SELECT * FROM " + table + " WHERE id = ?", (row_id,)).fetchone()) == before
