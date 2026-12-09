"""Skeptic review of the schema hardening, lens A: bypass hunting with legal-looking SQL.

Naming
* ``test_*``       a hole that was proven (the test FAILED against the first hardening because the statement it issues
  was accepted) and is now closed; the test is the permanent regression guard. Each one states the invariant the schema
  claims, issues plain SQL (no PRAGMA writable_schema, no dropped triggers) and asserts the invariant.
* ``test_HOLE_*``  a proven defect that is NOT closed because closing it is impossible without breaking something legal
  (two tests, see ``tests/test_schema_hardening_limits.py`` for the proof): a REPLACE by uid of a task/project with
  history under ``recursive_triggers=OFF``, and a step template weight that the step table refuses.
* ``test_HELD_*``  an attack that was tried and defeated; kept so the defence cannot silently regress.

Attack families that produced holes
1. ``UPDATE <t> SET id = ...``: no table freezes its ``id``. Cycle guards, the has_history guard, the
   "published versions are immutable" triggers and the typed-value triggers all identify rows by id, so renumbering
   a row re-attributes history, re-pins instances without a migration row, retypes stored values and builds parent
   rings (the ``UPDATE OF parent_id`` trigger never fires for an id change). Specs 6 and 10 demand stable IDs.
2. ``PRAGMA defer_foreign_keys=ON``: every cross-row trigger is deliberately NULL-safe ("a missing stage stays a
   FOREIGN KEY error"), but a deferred foreign key lets the missing row be created later in the same transaction,
   after the check already passed.
3. Explicit non-positive ids: the BEFORE INSERT REPLACE guards test ``NEW.id > 0`` (id is -1 in a BEFORE trigger
   when auto-assigned), so a row stored with id <= 0 is not protected on a connection with recursive_triggers OFF.
4. The has_history hard-delete guard is a BEFORE DELETE trigger only; ``task`` / ``project`` have no BEFORE INSERT
   guard, so with recursive_triggers OFF an ``INSERT OR REPLACE`` on the uid deletes a task that has history.
5. CHECKs that are weaker than their documentation: ``timestamp`` accepts offsets, naive times, trailing blanks
   and NUL tails although it is documented as "canonical UTC, sortable as text"; ``json_valid`` columns accept a NUL
   tail that Python's ``json.loads`` rejects; ``comment.author_label``, ``step.stage_key`` and the transition-event
   stage keys were missed by the blank / key hardening; ``audit_log`` takes any text as its timestamp.

What remains possible for a foreign tool (default pragmas: foreign_keys OFF, recursive_triggers OFF), by design and
therefore not reported as defects: cascades and RESTRICT are not applied (orphans), CHECKs can be skipped with
``PRAGMA ignore_check_constraints``, and ``INSERT OR IGNORE`` / ``ON CONFLICT DO NOTHING`` against an existing
id/uid of a guarded table RAISES instead of ignoring (a BEFORE INSERT trigger cannot see the conflict clause).
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections.abc import Callable

import pytest

from researchmanager.database.connection import memory_connection
from researchmanager.database.migrate import migrate

NOW = "2026-03-01T08:00:00.000000Z"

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
            data.setdefault(target, str(data[source]).lower())
    names = list(data)
    sql = "INSERT INTO " + table + " (" + ", ".join(names) + ") VALUES (" + ", ".join("?" for _ in names) + ")"
    return int(conn.execute(sql, list(data.values())).lastrowid or 0)


def row_of(conn: sqlite3.Connection, table: str, row_id: int) -> dict:
    return dict(conn.execute("SELECT * FROM " + table + " WHERE id = ?", (row_id,)).fetchone())


def replace_into(conn: sqlite3.Connection, table: str, values: dict) -> None:
    names = list(values)
    conn.execute(
        "INSERT OR REPLACE INTO " + table + " (" + ", ".join(names) + ") VALUES ("
        + ", ".join("?" for _ in names) + ")",
        list(values.values()),
    )


def count(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    return int(conn.execute(sql, params).fetchone()[0])


def probe(conn: sqlite3.Connection, attempt: Callable[[], object]) -> tuple[bool, object]:
    """Run *attempt* inside a savepoint that is always undone. ``(True, result)`` when it was accepted."""
    conn.execute("SAVEPOINT probe")
    try:
        return True, attempt()
    except sqlite3.IntegrityError as exc:
        return False, exc
    finally:
        conn.execute("ROLLBACK TO probe")
        conn.execute("RELEASE probe")


def deferred(conn: sqlite3.Connection, body: Callable[[], object]) -> bool:
    """BEGIN, PRAGMA defer_foreign_keys=ON, *body*, COMMIT. True when the transaction really committed (the deferred
    foreign key check runs at COMMIT, so a refusal there counts as a refusal)."""
    conn.execute("BEGIN")
    conn.execute("PRAGMA defer_foreign_keys=ON")
    try:
        body()
        conn.execute("COMMIT")
        return True
    except sqlite3.IntegrityError:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        return False


def rings(conn: sqlite3.Connection, table: str) -> int:
    """Rows that are their own ancestor. UNION keeps the walk finite on any data."""
    return count(
        conn,
        "WITH RECURSIVE walk(origin, cur) AS (SELECT id, parent_id FROM " + table + " WHERE parent_id IS NOT NULL "
        "UNION SELECT w.origin, t.parent_id FROM walk w JOIN " + table + " t ON t.id = w.cur "
        "WHERE t.parent_id IS NOT NULL) SELECT count(*) FROM walk WHERE origin = cur",
    )


@pytest.fixture
def db():
    conn = memory_connection()
    migrate(conn)
    yield conn
    conn.close()


class Flow:
    """A published two-stage flow (children included) plus a second published version of the same definition."""

    def __init__(self, c: sqlite3.Connection, name: str = "תהליך") -> None:
        self.c = c
        self.definition = ins(c, "workflow_definition", name=name)
        self.v1 = ins(c, "workflow_version", definition_id=self.definition, version_no=1)
        self.s1 = ins(c, "stage_def", version_id=self.v1, stage_key="intake", name="קליטה", is_initial=1, position=1)
        self.s2 = ins(c, "stage_def", version_id=self.v1, stage_key="review", name="בדיקה", position=2)
        self.trans = ins(c, "transition_def", version_id=self.v1, from_stage_id=self.s1, to_stage_id=self.s2,
                         kind="advance")
        self.gate = ins(c, "gate_def", version_id=self.v1, stage_id=self.s1, kind="approval", name="שער")
        self.deliv = ins(c, "deliverable_def", version_id=self.v1, stage_id=self.s1, name="תוצר")
        self.tpl = ins(c, "step_template", version_id=self.v1, stage_id=self.s1, name="צעד", weight=1)
        self.publish(self.v1)
        self.v2 = ins(c, "workflow_version", definition_id=self.definition, version_no=2,
                      based_on_version_id=self.v1)
        ins(c, "stage_def", version_id=self.v2, stage_key="intake", name="קליטה", is_initial=1, position=1)
        self.publish(self.v2)

    def publish(self, version_id: int) -> None:
        self.c.execute("UPDATE workflow_version SET status='published', published_at=? WHERE id=?",
                       (NOW, version_id))


class World(Flow):
    """Flow + a task running it + one row of every history table + drafts of two other definitions."""

    def __init__(self, c: sqlite3.Connection) -> None:
        super().__init__(c)
        self.task = ins(c, "task", title="משימה")
        self.project = ins(c, "project", name="פרויקט")
        self.instance = ins(c, "workflow_instance", task_id=self.task, version_id=self.v1, started_at=NOW)
        self.si = ins(c, "stage_instance", instance_id=self.instance, stage_def_id=self.s1, stage_key="intake")
        self.other_definition = ins(c, "workflow_definition", name="תהליך ב")
        self.other_version = ins(c, "workflow_version", definition_id=self.other_definition, version_no=1)
        self.o1 = ins(c, "stage_def", version_id=self.other_version, stage_key="intake", name="א", is_initial=1)
        self.o2 = ins(c, "stage_def", version_id=self.other_version, stage_key="review", name="ב")
        self.third_definition = ins(c, "workflow_definition", name="תהליך ג")
        self.third_version = ins(c, "workflow_version", definition_id=self.third_definition, version_no=1)

    def new_instance(self, title: str = "עוד משימה") -> int:
        return ins(self.c, "workflow_instance", task_id=ins(self.c, "task", title=title), version_id=self.v1,
                   started_at=NOW)


@pytest.fixture
def world(db) -> World:
    return World(db)


# ===================================================================================================================
# 1. ids are not frozen: UPDATE <t> SET id = ...
# ===================================================================================================================


@pytest.mark.parametrize("table", ["project", "subject"])
def test_a_parent_ring_can_be_built_by_renumbering_a_row_under_deferred_fk(db, table):
    """The cycle trigger is ``BEFORE UPDATE OF parent_id``: it never fires for ``SET id``. With the foreign key
    deferred, point a row at a parent id that does not exist yet (the walk finds no ancestor), then renumber that row
    to the missing id: the row is now its own parent. (A ring of two is built the same way.)"""
    root = ins(db, table, name="שורש")
    child = ins(db, table, name="ילד", parent_id=root)

    def ring() -> None:
        db.execute("UPDATE " + table + " SET id = 5000 WHERE id = ?", (root,))   # child.parent_id dangles for now
        db.execute("UPDATE " + table + " SET parent_id = ? WHERE id = 5000", (child,))   # walk: child -> root(gone)
        db.execute("UPDATE " + table + " SET id = ? WHERE id = 5000", (root,))   # root.parent = child = ring

    def self_parent() -> None:
        db.execute("UPDATE " + table + " SET parent_id = 6000 WHERE id = ?", (lonely,))
        db.execute("UPDATE " + table + " SET id = 6000 WHERE id = ?", (lonely,))   # a row that is its own parent

    lonely = ins(db, table, name="בודד")
    deferred(db, ring)
    deferred(db, self_parent)
    assert rings(db, table) == 0, "a parent ring exists: " + str(
        [tuple(r) for r in db.execute("SELECT id, parent_id FROM " + table)]
    )


def test_renumbering_a_task_orphans_its_history_and_comments(db):
    """``has_history`` / ``entity_missing`` guard DELETE and INSERT only. Changing the id of a task that has history
    (no foreign key points at a childless task) leaves history and comments naming an entity that no longer exists
    - the exact state the two guards exist to prevent."""
    task = ins(db, "task", title="עם היסטוריה")
    ins(db, "progress_history", entity_kind="task", entity_id=task, occurred_at=NOW, percent=5)
    ins(db, "comment", entity_kind="task", entity_id=task, author_label="בודק", body="הערה", created_at=NOW)
    try:
        db.execute("UPDATE task SET id = ? WHERE id = ?", (task + 5000, task))
    except sqlite3.IntegrityError:
        return
    dangling = count(db, "SELECT count(*) FROM progress_history WHERE entity_kind='task' AND entity_id NOT IN "
                         "(SELECT id FROM task)")
    dangling += count(db, "SELECT count(*) FROM comment WHERE entity_kind='task' AND entity_id NOT IN "
                          "(SELECT id FROM task)")
    assert dangling == 0, "history/comment rows now point at a task id that does not exist"


def test_swapping_two_task_ids_hands_the_history_to_the_other_task(db):
    """History is append-only and keyed by (entity_kind, entity_id) with no foreign key. Three plain UPDATEs swap the
    ids of two tasks that have no children, so 'task A's' progress history now belongs to task B."""
    a = ins(db, "task", title="משימה א")
    b = ins(db, "task", title="משימה ב")
    ins(db, "progress_history", entity_kind="task", entity_id=a, occurred_at=NOW, percent=90, basis="צעדים")
    try:
        db.execute("UPDATE task SET id = 900000 WHERE id = ?", (a,))
        db.execute("UPDATE task SET id = ? WHERE id = ?", (a, b))
        db.execute("UPDATE task SET id = ? WHERE id = 900000", (b,))
    except sqlite3.IntegrityError:
        return
    owner = db.execute("SELECT t.title FROM progress_history h JOIN task t ON t.id = h.entity_id").fetchone()[0]
    assert owner == "משימה א", "the history of 'משימה א' was handed to '" + owner + "'"


def _swap_ids(conn: sqlite3.Connection, table: str, a: int, b: int) -> None:
    conn.execute("UPDATE " + table + " SET id = 900000 WHERE id = ?", (a,))
    conn.execute("UPDATE " + table + " SET id = ? WHERE id = ?", (a, b))
    conn.execute("UPDATE " + table + " SET id = ? WHERE id = 900000", (b,))


def test_swapping_published_version_ids_repins_a_running_instance_without_a_migration(db, world):
    """'An instance pins one published version; changing the pin requires a workflow_migration row.' The lifecycle
    trigger freezes definition_id / version_no / uid ... of a published version but not its id, so exchanging the ids
    of version 1 and 2 (foreign keys deferred, children keep their numeric ids) makes the instance - whose version_id
    column is untouched - run the other version."""
    before = count(db, "SELECT v.version_no FROM workflow_instance i JOIN workflow_version v ON v.id = i.version_id")
    deferred(db, lambda: _swap_ids(db, "workflow_version", world.v1, world.v2))
    after = count(db, "SELECT v.version_no FROM workflow_instance i JOIN workflow_version v ON v.id = i.version_id")
    assert after == before, "the instance silently moved from version " + str(before) + " to " + str(after)


def test_swapping_instance_ids_rewrites_whose_history_a_transition_event_is(db, world):
    """transition_event / workflow_migration are append-only, but they reference their instance by id and the
    instance id can be renumbered (deferred foreign keys): the 'start' event of one task becomes another task's."""
    other = world.new_instance("משימה אחרת")
    event = ins(db, "transition_event", instance_id=world.instance, kind="start", occurred_at=NOW,
                actor_label="בודק")
    deferred(db, lambda: _swap_ids(db, "workflow_instance", world.instance, other))
    task_of_event = count(db, "SELECT i.task_id FROM transition_event e JOIN workflow_instance i "
                              "ON i.id = e.instance_id WHERE e.id = ?", (event,))
    assert task_of_event == world.task, "the event now belongs to the instance of another task"


def test_swapping_field_definition_ids_retypes_stored_values(db):
    """``field_definition_immutable`` freezes key / data_type / work_type_id but not id. Exchanging the ids of a number
    field and a text field (foreign keys deferred) leaves a stored ``v_num`` under a field whose type is now text -
    the state ``field_type_mismatch`` exists to prevent."""
    work_type = ins(db, "work_type", name="סוג")
    number = ins(db, "field_definition", work_type_id=work_type, key="temp", label="חום", data_type="number")
    text = ins(db, "field_definition", work_type_id=work_type, key="note", label="הערה", data_type="text")
    task = ins(db, "task", title="משימה")
    db.execute("INSERT INTO task_field_value(task_id, field_id, v_num) VALUES (?, ?, 36.6)", (task, number))
    deferred(db, lambda: _swap_ids(db, "field_definition", number, text))
    bad = count(db, "SELECT count(*) FROM task_field_value v JOIN field_definition f ON f.id = v.field_id "
                    "WHERE v.v_num IS NOT NULL AND f.data_type <> 'number'")
    assert bad == 0, "a number value is stored under a field that is now of type text"


def test_swapping_field_choice_ids_attaches_values_to_a_choice_of_another_field(db):
    work_type = ins(db, "work_type", name="סוג")
    one = ins(db, "field_definition", work_type_id=work_type, key="color", label="צבע", data_type="choice")
    two = ins(db, "field_definition", work_type_id=work_type, key="size", label="גודל", data_type="choice")
    red = ins(db, "field_choice", field_id=one, key="red", label="אדום")
    big = ins(db, "field_choice", field_id=two, key="big", label="גדול")
    task = ins(db, "task", title="משימה")
    db.execute("INSERT INTO task_field_value(task_id, field_id, v_choice_id) VALUES (?, ?, ?)", (task, one, red))
    deferred(db, lambda: _swap_ids(db, "field_choice", red, big))
    bad = count(db, "SELECT count(*) FROM task_field_value v JOIN field_choice c ON c.id = v.v_choice_id "
                    "WHERE c.field_id <> v.field_id")
    assert bad == 0, "a value of field 'color' now points at a choice of field 'size'"


def test_swapping_definition_ids_moves_published_versions_to_another_definition(db, world):
    """A published version's definition_id is frozen - unless the definitions themselves are renumbered."""
    before = count(db, "SELECT d.id FROM workflow_version v JOIN workflow_definition d ON d.id = v.definition_id "
                       "WHERE v.id = ?", (world.v1,))
    names_before = db.execute("SELECT name FROM workflow_definition WHERE id = ?", (before,)).fetchone()[0]
    deferred(db, lambda: _swap_ids(db, "workflow_definition", world.definition, world.other_definition))
    names_after = db.execute("SELECT d.name FROM workflow_version v JOIN workflow_definition d "
                             "ON d.id = v.definition_id WHERE v.id = ?", (world.v1,)).fetchone()[0]
    assert names_after == names_before, "published version 1 now belongs to definition '" + names_after + "'"


# --- the general statement: no row id can change. One childless row per mutable table (so no foreign key can
# be what refuses it) ------------------------------------------------------------------------------------------


def _fresh_flow_bundle(c: sqlite3.Connection) -> dict:
    flow = Flow(c, "תהליך " + uuid.uuid4().hex[:6])
    task = ins(c, "task", title="משימה " + uuid.uuid4().hex[:6])
    instance = ins(c, "workflow_instance", task_id=task, version_id=flow.v1, started_at=NOW)
    return {"flow": flow, "instance": instance}


MUTABLE_ROWS: dict[str, Callable[[sqlite3.Connection], int]] = {
    "person": lambda c: ins(c, "person", display_name="אדם"),
    "category": lambda c: ins(c, "category", name="קטגוריה"),
    "subject": lambda c: ins(c, "subject", name="נושא"),
    "tag": lambda c: ins(c, "tag", name="תגית"),
    "priority_level": lambda c: ins(c, "priority_level", name="דחוף", rank=1),
    "status_label": lambda c: ins(c, "status_label", name="בעבודה", semantic="in_progress"),
    "work_type": lambda c: ins(c, "work_type", name="סוג"),
    "field_definition": lambda c: ins(c, "field_definition", work_type_id=ins(c, "work_type", name="סוג א"),
                                      key="temp", label="חום", data_type="number"),
    "field_choice": lambda c: ins(c, "field_choice", field_id=ins(
        c, "field_definition", work_type_id=ins(c, "work_type", name="סוג ב"), key="lvl", label="רמה",
        data_type="choice"), key="low", label="נמוך"),
    "project": lambda c: ins(c, "project", name="פרויקט"),
    "task": lambda c: ins(c, "task", title="משימה"),
    "step": lambda c: ins(c, "step", task_id=ins(c, "task", title="משימה עם צעד"), name="צעד"),
    "comment": lambda c: ins(c, "comment", entity_kind="task", entity_id=ins(c, "task", title="משימה עם הערה"),
                             author_label="בודק", body="הערה", created_at=NOW),
    "deadline_policy": lambda c: ins(c, "deadline_policy", scope="workspace"),
    "workflow_definition": lambda c: ins(c, "workflow_definition", name="הגדרה"),
    "workflow_version": lambda c: _published_empty_version(c),
    "workflow_instance": lambda c: _fresh_flow_bundle(c)["instance"],
    "stage_instance": lambda c: _fresh_stage_instance(c),
    "deliverable_instance": lambda c: _fresh_deliverable_instance(c),
}


def _published_empty_version(c: sqlite3.Connection) -> int:
    definition = ins(c, "workflow_definition", name="ריקה " + uuid.uuid4().hex[:6])
    version = ins(c, "workflow_version", definition_id=definition, version_no=1)
    c.execute("UPDATE workflow_version SET status='published', published_at=? WHERE id=?", (NOW, version))
    return version


def _fresh_stage_instance(c: sqlite3.Connection) -> int:
    bundle = _fresh_flow_bundle(c)
    return ins(c, "stage_instance", instance_id=bundle["instance"], stage_def_id=bundle["flow"].s1,
               stage_key="intake")


def _fresh_deliverable_instance(c: sqlite3.Connection) -> int:
    bundle = _fresh_flow_bundle(c)
    stage_instance = ins(c, "stage_instance", instance_id=bundle["instance"], stage_def_id=bundle["flow"].s1,
                         stage_key="intake")
    return ins(c, "deliverable_instance", stage_instance_id=stage_instance,
               deliverable_def_id=bundle["flow"].deliv)


@pytest.mark.parametrize("table", list(MUTABLE_ROWS))
def test_a_row_id_cannot_be_changed(db, table):
    """Specs 6/10: stable IDs. The row has no child, so only a trigger could refuse the renumbering."""
    row_id = MUTABLE_ROWS[table](db)
    accepted, result = probe(db, lambda: db.execute("UPDATE " + table + " SET id = id + 7000000 WHERE id = ?",
                                                    (row_id,)))
    assert not accepted, table + ": UPDATE id was accepted"
    assert result is not None


def test_HELD_ids_of_append_only_and_published_rows_cannot_change(db, world):
    """Control: tables whose every UPDATE is refused by a trigger also refuse an id change."""
    audit = ins(db, "audit_log", occurred_at=NOW, actor_label="a", entity_kind="task", operation="created")
    history = ins(db, "progress_history", entity_kind="task", entity_id=world.task, occurred_at=NOW, percent=1)
    for table, row_id in (("audit_log", audit), ("progress_history", history), ("workflow_version", world.v1),
                          ("stage_def", world.s1), ("gate_def", world.gate), ("transition_def", world.trans),
                          ("deliverable_def", world.deliv), ("step_template", world.tpl)):
        accepted, _ = probe(db, lambda t=table, r=row_id: db.execute(
            "UPDATE " + t + " SET id = id + 7000000 WHERE id = ?", (r,)))
        assert not accepted, table


# ===================================================================================================================
# 2. PRAGMA defer_foreign_keys: the NULL-safe cross-row checks run before the missing row exists
# ===================================================================================================================

STAGE_CHILD_INSERT = {
    "gate_def": "INSERT INTO gate_def(uid, version_id, stage_id, kind, name) VALUES (?, ?, ?, 'approval', 'שער')",
    "deliverable_def": "INSERT INTO deliverable_def(uid, version_id, stage_id, name) VALUES (?, ?, ?, 'תוצר')",
    "step_template": "INSERT INTO step_template(uid, version_id, stage_id, name) VALUES (?, ?, ?, 'צעד')",
}


def _mismatched_children(conn: sqlite3.Connection) -> int:
    total = 0
    for table in STAGE_CHILD_INSERT:
        total += count(conn, "SELECT count(*) FROM " + table + " c JOIN stage_def s ON s.id = c.stage_id "
                             "WHERE s.version_id <> c.version_id")
    total += count(conn, "SELECT count(*) FROM transition_def t WHERE "
                         "(SELECT version_id FROM stage_def WHERE id = t.from_stage_id) <> t.version_id OR "
                         "(SELECT version_id FROM stage_def WHERE id = t.to_stage_id) <> t.version_id")
    return total


@pytest.mark.parametrize("table", ["gate_def", "deliverable_def", "step_template", "transition_def"])
def test_deferred_fk_attaches_a_child_to_a_stage_of_another_version(db, world, table):
    """HIGH 2 ('a child may only point at a stage of ITS OWN version') again. The check is NULL-safe on purpose; with the
    foreign key deferred the child names a stage id that does not exist yet and the stage is then created inside a
    DIFFERENT version. The row that results is a draft-version row hanging off a stage of another (publishable)
    version."""
    ghost = 987_654

    def body() -> None:
        if table == "transition_def":
            db.execute("INSERT INTO transition_def(uid, version_id, from_stage_id, to_stage_id, kind) "
                       "VALUES (?, ?, ?, ?, 'advance')", (uuid.uuid4().hex, world.other_version, world.o1, ghost))
        else:
            db.execute(STAGE_CHILD_INSERT[table], (uuid.uuid4().hex, world.other_version, ghost))
        db.execute("INSERT INTO stage_def(id, uid, version_id, stage_key, name) VALUES (?, ?, ?, 'ghost', 'שלב')",
                   (ghost, uuid.uuid4().hex, world.third_version))

    deferred(db, body)
    assert _mismatched_children(db) == 0, "a child row belongs to a different version than its stage"


def test_deferred_fk_lets_a_draft_row_hang_on_a_stage_of_a_published_version(db, world):
    """The consequence: the stage is created in a draft, the draft is published, and the published flow now carries a
    gate whose own version_id is another, still-editable draft - deleting that draft (or the gate) changes a
    published version."""
    ghost = 987_655

    def body() -> None:
        db.execute(STAGE_CHILD_INSERT["gate_def"], (uuid.uuid4().hex, world.other_version, ghost))
        db.execute("INSERT INTO stage_def(id, uid, version_id, stage_key, name, is_initial) "
                   "VALUES (?, ?, ?, 'ghost', 'שלב', 1)", (ghost, uuid.uuid4().hex, world.third_version))

    if deferred(db, body):
        world.publish(world.third_version)
    gates_of_published = count(
        db,
        "SELECT count(*) FROM gate_def g JOIN stage_def s ON s.id = g.stage_id JOIN workflow_version v "
        "ON v.id = s.version_id WHERE v.status = 'published' AND g.version_id <> v.id",
    )
    assert gates_of_published == 0, "a published stage carries a gate that belongs to another (draft) version"


def test_deferred_fk_pins_an_instance_to_a_draft_version(db, world):
    """'Instances pin a PUBLISHED version only': ``workflow_instance_published_only`` compares the status of a version
    that does not exist yet (NULL), so the instance is accepted and the version is then created as a draft."""
    task = ins(db, "task", title="משימה")
    fresh = ins(db, "workflow_definition", name="תהליך חדש")
    ghost = 777_777

    def body() -> None:
        db.execute("INSERT INTO workflow_instance(uid, task_id, version_id, started_at, created_at, updated_at) "
                   "VALUES (?, ?, ?, ?, ?, ?)", (uuid.uuid4().hex, task, ghost, NOW, NOW, NOW))
        db.execute("INSERT INTO workflow_version(id, uid, definition_id, version_no, created_at) "
                   "VALUES (?, ?, ?, 1, ?)", (ghost, uuid.uuid4().hex, fresh, NOW))

    deferred(db, body)
    pinned_to_unpublished = count(
        db,
        "SELECT count(*) FROM workflow_instance i JOIN workflow_version v ON v.id = i.version_id "
        "WHERE v.status <> 'published'",
    )
    assert pinned_to_unpublished == 0, "an instance is pinned to a draft version"


def test_deferred_fk_lets_a_migration_row_move_an_instance_to_another_definition(db, world):
    """``workflow_migration_valid`` validates only when from/to/instance all exist; the check is skipped for a target
    that does not exist yet. The target is then created inside ANOTHER definition and published, and the
    instance - licensed by the row - is re-pinned across definitions."""
    ghost = 555_555
    start_definition = world.definition
    fresh = ins(db, "workflow_definition", name="תהליך יעד")

    def body() -> None:
        db.execute("INSERT INTO workflow_migration(instance_id, from_version_id, to_version_id, applied_at, "
                   "actor_label, plan_json) VALUES (?, ?, ?, ?, 'בודק', '{}')",
                   (world.instance, world.v1, ghost, NOW))
        db.execute("INSERT INTO workflow_version(id, uid, definition_id, version_no, created_at) "
                   "VALUES (?, ?, ?, 1, ?)", (ghost, uuid.uuid4().hex, fresh, NOW))

    if deferred(db, body):
        world.publish(ghost)
        try:
            db.execute("UPDATE workflow_instance SET version_id = ? WHERE id = ?", (ghost, world.instance))
        except sqlite3.IntegrityError:
            pass
    now_definition = count(db, "SELECT v.definition_id FROM workflow_instance i JOIN workflow_version v "
                               "ON v.id = i.version_id WHERE i.id = ?", (world.instance,))
    assert now_definition == start_definition, "the instance was moved into a version of another definition"


def test_deferred_fk_gives_a_stage_instance_a_stage_of_a_version_it_is_not_pinned_to(db, world):
    ghost = 444_444

    def body() -> None:
        db.execute("INSERT INTO stage_instance(uid, instance_id, stage_def_id, stage_key, created_at, updated_at) "
                   "VALUES (?, ?, ?, 'other', ?, ?)", (uuid.uuid4().hex, world.instance, ghost, NOW, NOW))
        db.execute("INSERT INTO stage_def(id, uid, version_id, stage_key, name) VALUES (?, ?, ?, 'other', 'שלב')",
                   (ghost, uuid.uuid4().hex, world.third_version))

    deferred(db, body)
    foreign = count(db, "SELECT count(*) FROM stage_instance si JOIN stage_def s ON s.id = si.stage_def_id "
                        "JOIN workflow_instance i ON i.id = si.instance_id WHERE s.version_id <> i.version_id")
    assert foreign == 0, "a stage instance runs a stage of a version its instance is not pinned to"


def test_deferred_fk_records_an_override_on_a_gate_that_forbids_overrides(db, world):
    """'Overrides only where configured': the override check reads allow_override of a gate that does not exist yet
    (NULL, so it passes); the gate is created afterwards with allow_override = 0."""
    ghost = 333_333

    def body() -> None:
        db.execute("INSERT INTO gate_decision(uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label, "
                   "override_reason) VALUES (?, ?, ?, 'overridden', ?, 'בודק', 'דחוף')",
                   (uuid.uuid4().hex, world.si, ghost, NOW))
        db.execute("INSERT INTO gate_def(id, uid, version_id, stage_id, kind, name, allow_override) "
                   "VALUES (?, ?, ?, ?, 'approval', 'שער קשיח', 0)",
                   (ghost, uuid.uuid4().hex, world.other_version, world.o1))

    deferred(db, body)
    bad = count(db, "SELECT count(*) FROM gate_decision d JOIN gate_def g ON g.id = d.gate_def_id "
                    "WHERE d.decision = 'overridden' AND g.allow_override <> 1")
    assert bad == 0, "an override was recorded on a gate that does not allow overrides"
    assert count(db, "SELECT count(*) FROM gate_decision d JOIN gate_def g ON g.id = d.gate_def_id "
                     "JOIN stage_instance si ON si.id = d.stage_instance_id WHERE g.stage_id <> si.stage_def_id") == 0


def test_deferred_fk_attaches_a_deliverable_instance_to_a_deliverable_of_another_stage(db, world):
    ghost = 222_222

    def body() -> None:
        db.execute("INSERT INTO deliverable_instance(uid, stage_instance_id, deliverable_def_id, created_at, "
                   "updated_at) VALUES (?, ?, ?, ?, ?)", (uuid.uuid4().hex, world.si, ghost, NOW, NOW))
        db.execute("INSERT INTO deliverable_def(id, uid, version_id, stage_id, name) VALUES (?, ?, ?, ?, 'תוצר')",
                   (ghost, uuid.uuid4().hex, world.other_version, world.o1))

    deferred(db, body)
    bad = count(db, "SELECT count(*) FROM deliverable_instance di JOIN deliverable_def d ON d.id = di.deliverable_def_id "
                    "JOIN stage_instance si ON si.id = di.stage_instance_id WHERE d.stage_id <> si.stage_def_id")
    assert bad == 0


def test_deferred_fk_makes_a_version_based_on_a_version_of_another_definition(db, world):
    """``based_on_mismatch`` is NULL-safe too, and ``based_on_version_id`` is frozen once published."""
    ghost = 111_111

    def body() -> None:
        db.execute("INSERT INTO workflow_version(uid, definition_id, version_no, based_on_version_id, created_at) "
                   "VALUES (?, ?, 5, ?, ?)", (uuid.uuid4().hex, fresh, ghost, NOW))
        db.execute("INSERT INTO workflow_version(id, uid, definition_id, version_no, created_at) "
                   "VALUES (?, ?, ?, 1, ?)", (ghost, uuid.uuid4().hex, elsewhere, NOW))

    fresh = ins(db, "workflow_definition", name="תהליך ה")
    elsewhere = ins(db, "workflow_definition", name="תהליך ד")
    deferred(db, body)
    bad = count(db, "SELECT count(*) FROM workflow_version v JOIN workflow_version b ON b.id = v.based_on_version_id "
                    "WHERE b.definition_id <> v.definition_id")
    assert bad == 0


# ===================================================================================================================
# 3. REPLACE guards and explicit non-positive ids (a foreign tool: recursive_triggers OFF)
# ===================================================================================================================


def _nonpositive_cases(db: sqlite3.Connection, w: World, rid: int) -> dict[str, Callable[[], tuple[str, dict]]]:
    """name -> () -> (table, replacement row for the row that was stored with the explicit id *rid*)."""

    def audit() -> tuple[str, dict]:
        ins(db, "audit_log", id=rid, occurred_at=NOW, actor_label="orig", entity_kind="task", operation="created")
        return "audit_log", dict(row_of(db, "audit_log", rid), actor_label="evil")

    def progress() -> tuple[str, dict]:
        ins(db, "progress_history", id=rid, entity_kind="task", entity_id=w.task, occurred_at=NOW, percent=10)
        return "progress_history", dict(row_of(db, "progress_history", rid), percent=99)

    def deadline() -> tuple[str, dict]:
        ins(db, "deadline_history", id=rid, entity_kind="task", entity_id=w.task, occurred_at=NOW,
            field="current_due", old_value="2026-01-01", new_value="2026-02-01", reason="x", actor_label="a")
        return "deadline_history", dict(row_of(db, "deadline_history", rid), reason="evil")

    def event() -> tuple[str, dict]:
        ins(db, "transition_event", id=rid, instance_id=w.instance, kind="start", occurred_at=NOW,
            actor_label="orig")
        return "transition_event", dict(row_of(db, "transition_event", rid), actor_label="evil")

    def decision() -> tuple[str, dict]:
        ins(db, "gate_decision", id=rid, stage_instance_id=w.si, gate_def_id=w.gate, decision="approved",
            decided_at=NOW, actor_label="orig")
        return "gate_decision", dict(row_of(db, "gate_decision", rid), actor_label="evil", uid=uuid.uuid4().hex)

    def migration() -> tuple[str, dict]:
        ins(db, "workflow_migration", id=rid, instance_id=w.instance, from_version_id=w.v1, to_version_id=w.v2,
            applied_at=NOW, actor_label="orig", plan_json="{}")
        return "workflow_migration", dict(row_of(db, "workflow_migration", rid), actor_label="evil")

    def field() -> tuple[str, dict]:
        wt = ins(db, "work_type", name="סוג " + str(rid))
        ins(db, "field_definition", id=rid, work_type_id=wt, key="temp", label="חום", data_type="number")
        return "field_definition", dict(row_of(db, "field_definition", rid), data_type="text",
                                        uid=uuid.uuid4().hex, key="other")

    def published_stage() -> tuple[str, dict]:
        flow = Flow(db, "תהליך מוסתר " + str(rid))
        # a draft version of another definition hosts the replacement
        d2 = ins(db, "workflow_definition", name="מארח " + str(rid))
        host = ins(db, "workflow_version", definition_id=d2, version_no=1)
        stored = ins(db, "workflow_version", definition_id=flow.definition, version_no=3)
        ins(db, "stage_def", id=rid, version_id=stored, stage_key="solo", name="מקורי", is_initial=1)
        w.publish(stored)
        return "stage_def", {"id": rid, "uid": uuid.uuid4().hex, "version_id": host, "stage_key": "evil",
                             "name": "זדוני"}

    def published_version() -> tuple[str, dict]:
        d = ins(db, "workflow_definition", name="מוסתר " + str(rid))
        ins(db, "workflow_version", id=rid, definition_id=d, version_no=1)
        w.publish(rid)
        return "workflow_version", {"id": rid, "uid": uuid.uuid4().hex, "definition_id": d, "version_no": 2,
                                    "status": "draft", "created_at": NOW}

    return {"audit_log": audit, "progress_history": progress, "deadline_history": deadline,
            "transition_event": event, "gate_decision": decision, "workflow_migration": migration,
            "field_definition": field, "stage_def": published_stage, "workflow_version": published_version}


@pytest.mark.parametrize("rid", [0, -1, -4])
@pytest.mark.parametrize("case", ["audit_log", "progress_history", "deadline_history", "transition_event",
                                  "gate_decision", "workflow_migration", "field_definition", "stage_def",
                                  "workflow_version"])
def test_replace_guards_do_not_protect_a_row_stored_with_a_non_positive_id(db, world, case, rid):
    """The BEFORE INSERT guards are ``WHEN NEW.id > 0`` (id is -1 inside a BEFORE trigger when auto-assigned), so a
    row that was inserted with an explicit id <= 0 can be REPLACEd by a connection that has recursive_triggers OFF
    (the default of every other tool): the claim 'a connection opened by another tool with the default pragma is
    protected too' does not hold for these rows."""
    try:
        table, replacement = _nonpositive_cases(db, world, rid)[case]()
    except sqlite3.IntegrityError:
        return  # the schema refuses a non-positive id outright (e.g. CHECK (id > 0)): the hole is closed
    before = row_of(db, table, replacement["id"])
    db.execute("PRAGMA recursive_triggers=OFF")
    accepted, _ = probe(db, lambda: replace_into(db, table, replacement))
    assert not accepted, table + " row with id " + str(rid) + " was rewritten by INSERT OR REPLACE"
    assert row_of(db, table, replacement["id"]) == before


# --- has_history: BEFORE DELETE only ----------------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason="Known limit: only a foreign tool that opens the file with recursive_triggers=OFF can do this; "
    "every application connection turns it ON. A BEFORE INSERT guard cannot tell REPLACE from "
    "OR IGNORE/upsert, so it would break idempotent imports. Pinned in test_schema_hardening_limits.py.",
)
@pytest.mark.parametrize("kind", ["task", "project"])
def test_HOLE_replace_by_uid_deletes_a_work_item_with_history_when_recursive_triggers_are_off(db, kind):
    """'Hard delete of a task/project with history is refused (has_history)'. The guard is a BEFORE DELETE trigger;
    task/project have no BEFORE INSERT guard, so with recursive_triggers OFF an INSERT OR REPLACE that collides on the
    uid deletes the row without firing it. History and comments then point at a row that no longer exists."""
    table_name = "title" if kind == "task" else "name"
    item = ins(db, kind, **{table_name: "פריט"})
    uid = db.execute("SELECT uid FROM " + kind + " WHERE id = ?", (item,)).fetchone()[0]
    ins(db, "progress_history", entity_kind=kind, entity_id=item, occurred_at=NOW, percent=5)
    ins(db, "comment", entity_kind=kind, entity_id=item, author_label="בודק", body="הערה", created_at=NOW)
    db.execute("PRAGMA recursive_triggers=OFF")
    values = {"id": item + 5000, "uid": uid, table_name: "פריט מוחלף", table_name + "_norm" if kind == "task"
              else "name_norm": "פריט מוחלף", "created_at": NOW, "updated_at": NOW}
    try:
        replace_into(db, kind, values)
    except sqlite3.IntegrityError:
        return
    orphans = count(db, "SELECT count(*) FROM progress_history WHERE entity_kind = ? AND entity_id NOT IN "
                        "(SELECT id FROM " + kind + ")", (kind,))
    orphans += count(db, "SELECT count(*) FROM comment WHERE entity_kind = ? AND entity_id NOT IN "
                         "(SELECT id FROM " + kind + ")", (kind,))
    assert orphans == 0, "the " + kind + " with history was deleted by REPLACE"


@pytest.mark.parametrize("pragmas", [("OFF", "ON"), ("OFF", "OFF")])
def test_HELD_replace_of_locked_rows_with_positive_ids_is_refused_even_with_both_foreign_tool_defaults(
        db, world, pragmas):
    """What the BEFORE INSERT guards DO protect on a connection with the foreign tool's defaults."""
    db.execute("PRAGMA recursive_triggers=" + pragmas[0])
    db.execute("PRAGMA foreign_keys=" + pragmas[1])
    audit = ins(db, "audit_log", occurred_at=NOW, actor_label="a", entity_kind="task", operation="created")
    cases = {
        "audit_log": audit,
        "stage_def": world.s1,
        "gate_def": world.gate,
        "workflow_version": world.v1,
        "workflow_instance": world.instance,
    }
    for table, row_id in cases.items():
        before = row_of(db, table, row_id)
        tampered = dict(before)
        for column in ("actor_label", "name", "status"):
            if column in tampered:
                tampered[column] = "evil" if column != "status" else "draft"
        accepted, _ = probe(db, lambda t=table, v=tampered: replace_into(db, t, v))
        assert not accepted, table
        assert row_of(db, table, row_id) == before


@pytest.mark.parametrize("clause", ["OR IGNORE", "OR FAIL", "OR ROLLBACK", "OR REPLACE"])
def test_HELD_every_conflict_clause_is_refused_on_append_only_rows(db, world, clause):
    history = ins(db, "progress_history", entity_kind="task", entity_id=world.task, occurred_at=NOW, percent=10)
    before = row_of(db, "progress_history", history)
    db.execute("BEGIN")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT " + clause + " INTO progress_history(id, entity_kind, entity_id, occurred_at, percent) "
                   "VALUES (?, 'task', ?, ?, 99)", (history, world.task, NOW))
    if db.in_transaction:
        db.execute("ROLLBACK")
    assert row_of(db, "progress_history", history) == before


def test_HELD_upsert_cannot_rewrite_append_only_or_locked_rows(db, world):
    history = ins(db, "progress_history", entity_kind="task", entity_id=world.task, occurred_at=NOW, percent=10)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO progress_history(id, entity_kind, entity_id, occurred_at, percent) VALUES "
                   "(?, 'task', ?, ?, 99) ON CONFLICT(id) DO UPDATE SET percent = 99", (history, world.task, NOW))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO stage_def(id, uid, version_id, stage_key, name) VALUES (?, 'u', ?, 'intake', 'x') "
                   "ON CONFLICT(version_id, stage_key) DO UPDATE SET name = 'evil'", (world.s1 + 100, world.v1))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO workflow_instance(uid, task_id, version_id, started_at, created_at, updated_at) "
                   "VALUES ('x', ?, ?, ?, ?, ?) ON CONFLICT(task_id) WHERE task_id IS NOT NULL "
                   "DO UPDATE SET version_id = ?",
                   (world.task, world.v2, NOW, NOW, NOW, world.v2))
    assert db.execute("SELECT version_id FROM workflow_instance WHERE id = ?", (world.instance,)).fetchone()[0] \
        == world.v1


# ===================================================================================================================
# 4. CHECKs weaker than their documentation
# ===================================================================================================================

STAMP_TARGETS: dict[str, Callable[[sqlite3.Connection, World, str], object]] = {
    "progress_history.occurred_at": lambda c, w, s: ins(
        c, "progress_history", entity_kind="task", entity_id=w.task, occurred_at=s),
    "deadline_history.occurred_at": lambda c, w, s: ins(
        c, "deadline_history", entity_kind="task", entity_id=w.task, occurred_at=s, field="current_due",
        old_value=None, new_value="2026-02-01", reason="x", actor_label="בודק"),
    "transition_event.occurred_at": lambda c, w, s: ins(
        c, "transition_event", instance_id=w.instance, kind="hold", occurred_at=s, actor_label="בודק"),
    "gate_decision.decided_at": lambda c, w, s: ins(
        c, "gate_decision", stage_instance_id=w.si, gate_def_id=w.gate, decision="approved", decided_at=s,
        actor_label="בודק"),
    "workflow_migration.applied_at": lambda c, w, s: ins(
        c, "workflow_migration", instance_id=w.instance, from_version_id=w.v1, to_version_id=w.v2, applied_at=s,
        actor_label="בודק", plan_json="{}"),
}

# Not canonical UTC (the contract: ``store.now()`` = %Y-%m-%dT%H:%M:%S.%fZ, "sortable as text").
NON_CANONICAL = {
    "offset_plus": "2026-03-01T08:00:00+14:00",
    "offset_minus": "2026-03-01T08:00:00-05:00",
    "offset_zero": "2026-03-01T08:00:00+00:00",
    "naive": "2026-03-01T08:00:00",
    "naive_fraction": "2026-03-01T08:00:00.123456",
    "lowercase_z": "2026-03-01T08:00:00z",
    "space_before_z": "2026-03-01T08:00:00 Z",
    "trailing_space": "2026-03-01T08:00:00.000000Z ",
    "trailing_newline": "2026-03-01T08:00:00.000000Z\n",
    "hour_24": "2026-03-01T24:00:00.000000Z",
    "nul_tail": "2026-03-01T08:00:00.000000Z\x00junk",
    "nul_before_z": "2026-03-01T08:00:00\x00Z",
}


@pytest.mark.parametrize("stamp", list(NON_CANONICAL.values()), ids=list(NON_CANONICAL))
@pytest.mark.parametrize("target", list(STAMP_TARGETS))
def test_history_timestamps_must_be_canonical_utc(db, world, target, stamp):
    accepted, _ = probe(db, lambda: STAMP_TARGETS[target](db, world, stamp))
    assert not accepted, repr(stamp) + " was accepted into " + target


def test_accepted_timestamps_sort_chronologically_as_text(db, world):
    """The reason canonical UTC matters: history is read by (entity_kind, entity_id, occurred_at). Whatever the schema
    accepts must sort, as text, in chronological order."""
    candidates = ["2026-03-01T08:00:00.000000Z", "2026-03-01T00:30:00.000000Z", "2026-03-01T08:00:00+14:00",
                  "2026-02-28T23:00:00-05:00", "2026-03-01T01:00:00.000000Z", "2026-03-01T08:00:00.5Z"]
    accepted = []
    for stamp in candidates:
        ok, _ = probe(db, lambda s=stamp: STAMP_TARGETS["progress_history.occurred_at"](db, world, s))
        if ok:
            accepted.append(stamp)
    julian = {s: db.execute("SELECT julianday(?)", (s,)).fetchone()[0] for s in accepted}
    assert sorted(accepted) == sorted(accepted, key=lambda s: julian[s]), \
        "text order and chronological order disagree for " + str(accepted)


@pytest.mark.parametrize("stamp", ["", "garbage", "08:00:00", "2026-03-01", "2026-02-30T08:00:00Z",
                                   "2026-03-01T08:00:00.000000Z\x00junk"])
def test_audit_log_validates_its_timestamp(db, stamp):
    """audit_log is the one append-only table whose ``occurred_at`` is free text. m0001 is frozen, but a BEFORE INSERT
    trigger in m0002 (like ``audit_log_no_replace``) can validate it; ``audit()`` always writes ``utc_now()``."""
    accepted, _ = probe(db, lambda: ins(db, "audit_log", occurred_at=stamp, actor_label="a", entity_kind="task",
                                        operation="created"))
    assert not accepted, repr(stamp) + " was accepted as an audit timestamp"


JSON_TARGETS: dict[str, Callable[[sqlite3.Connection, World, str], object]] = {
    "person.notify_json": lambda c, w, s: ins(c, "person", display_name="אדם " + uuid.uuid4().hex[:5],
                                              notify_json=s),
    "field_definition.rules_json": lambda c, w, s: ins(
        c, "field_definition", work_type_id=ins(c, "work_type", name="סוג " + uuid.uuid4().hex[:5]),
        key="rk", label="שדה", data_type="number", rules_json=s),
    "workflow_migration.plan_json": lambda c, w, s: ins(
        c, "workflow_migration", instance_id=w.instance, from_version_id=w.v1, to_version_id=w.v2, applied_at=NOW,
        actor_label="בודק", plan_json=s),
}


@pytest.mark.parametrize("text", ['{}\x00junk', '{"a": 1}\x00{{{', '{}\x00'], ids=["junk", "garbage", "bare_nul"])
@pytest.mark.parametrize("target", list(JSON_TARGETS))
def test_json_columns_refuse_a_nul_tail_that_python_cannot_parse(db, world, target, text):
    """``json_valid`` sees a C string: everything after a NUL is invisible to it (the machine-key CHECK already
    compensates with ``length(x) = length(CAST(x AS BLOB))``; the timestamp and JSON CHECKs do not). The stored text
    is then not JSON for the application's own reader."""
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)
    accepted, _ = probe(db, lambda: JSON_TARGETS[target](db, world, text))
    assert not accepted, repr(text) + " was accepted into " + target


@pytest.mark.parametrize("blank", ["", " ", "\t", "\n", " ", "　"])
def test_comment_author_label_is_a_real_actor(db, world, blank):
    """Hardening added a non-blank rule to every history ``actor_label`` and every name/label/body; the comment's
    ``author_label`` was missed."""
    accepted, _ = probe(db, lambda: ins(db, "comment", entity_kind="task", entity_id=world.task,
                                        author_label=blank, body="הערה", created_at=NOW))
    assert not accepted, repr(blank) + " was accepted as the author of a comment"


BAD_STAGE_KEYS = ["", " ", "Intake", "intake stage", "שלב", "intake\n", "1intake", "_intake", "intake-2"]


@pytest.mark.parametrize("key", BAD_STAGE_KEYS)
def test_stage_keys_outside_the_stage_definition_use_the_stage_key_alphabet(db, world, key):
    """Stage keys are ``[a-z][a-z0-9_]*`` in ``stage_def`` (a CHECK) and in every service regex, and the m0003 header says
    events, reports and migrations identify a stage by that key - but ``step.stage_key`` and the stage keys of a
    transition event take any text, including text that can never match a stage."""
    attempts = {
        "step.stage_key": lambda: ins(db, "step", task_id=world.task, name="צעד", stage_key=key),
        "transition_event.from_stage_key": lambda: ins(
            db, "transition_event", instance_id=world.instance, kind="advance", occurred_at=NOW, actor_label="בודק",
            from_stage_key=key, to_stage_key="review"),
        "transition_event.to_stage_key": lambda: ins(
            db, "transition_event", instance_id=world.instance, kind="advance", occurred_at=NOW, actor_label="בודק",
            from_stage_key="intake", to_stage_key=key),
    }
    accepted = [name for name, attempt in attempts.items() if probe(db, attempt)[0]]
    assert accepted == [], repr(key) + " was accepted by " + ", ".join(accepted)


@pytest.mark.xfail(
    strict=True,
    reason="Open engine decision: step_template.weight is any positive finite float (wave-1 definition/IO "
    "tests pin that) while step.weight is bounded to (0, 1e15). The workflow engine must scale a stage's "
    "template weights (they are relative) or refuse a template it cannot represent when instantiating.",
)
@pytest.mark.parametrize("weight", [1e15, 1e100, 1.7976931348623157e308])
def test_HOLE_a_step_template_weight_can_always_be_instantiated_as_a_step(db, world, weight):
    """The definition accepts every finite template weight (deliberately, to keep wave 1 green) but the step created
    from the template is bounded by 1e15: a workflow whose template weight is accepted can never be started (the engine
    that copies the weight into ``step.weight`` gets a CHECK failure). Either bound the template or the step, not one."""
    template_ok, _ = probe(db, lambda: ins(db, "step_template", version_id=world.other_version, stage_id=world.o1,
                                           name="צעד", weight=weight))
    step_ok, _ = probe(db, lambda: ins(db, "step", task_id=world.task, name="צעד", weight=weight))
    assert template_ok == step_ok, (
        "template weight accepted=" + str(template_ok) + " but a step with that weight accepted=" + str(step_ok)
    )


def test_a_stale_migration_row_licenses_a_second_unrecorded_move(db, world):
    """'Changing the pinned version requires a workflow_migration row': the instance trigger accepts ANY historical row
    with the right (instance, from, to). After v1 -> v2 -> v1 (two rows, both legal) the instance can go to v2 AGAIN
    on the strength of the first row: a third version change with no migration row of its own."""
    move = "UPDATE workflow_instance SET version_id = ? WHERE id = ?"
    row = ("INSERT INTO workflow_migration(instance_id, from_version_id, to_version_id, applied_at, actor_label, "
           "plan_json) VALUES (?, ?, ?, ?, 'בודק', '{}')")
    db.execute(row, (world.instance, world.v1, world.v2, NOW))
    db.execute(move, (world.v2, world.instance))
    db.execute(row, (world.instance, world.v2, world.v1, NOW))
    db.execute(move, (world.v1, world.instance))
    moves_recorded = count(db, "SELECT count(*) FROM workflow_migration WHERE instance_id = ?", (world.instance,))
    assert moves_recorded == 2
    accepted, _ = probe(db, lambda: db.execute(move, (world.v2, world.instance)))
    assert not accepted, "the instance moved v1 -> v2 a second time without a migration row recording it"


# ===================================================================================================================
# 5. attacks that were defeated (kept as regression guards)
# ===================================================================================================================


def _plant_ring(conn: sqlite3.Connection, table: str, size: int = 3) -> list[int]:
    """A parent ring on a 'damaged file': the cycle triggers are removed while it is written, then restored."""
    triggers = conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? "
                            "AND name LIKE ? ESCAPE '\\'", (table, table + "\\_no\\_cycle%")).fetchall()
    assert len(triggers) == 2
    for row in triggers:
        conn.execute("DROP TRIGGER " + row["name"])
    ids = [ins(conn, table, name="ring" + str(i)) for i in range(size)]
    for i, row_id in enumerate(ids):
        conn.execute("UPDATE " + table + " SET parent_id = ? WHERE id = ?", (ids[(i + 1) % size], row_id))
    for row in triggers:
        conn.execute(row["sql"])
    return ids


@pytest.mark.parametrize("table", ["project", "subject"])
def test_HELD_cycle_guards_terminate_on_pre_existing_rings(db, table):
    ring = _plant_ring(db, table)
    leaf = ins(db, table, name="עלה")
    for statement, params in (
        ("UPDATE " + table + " SET parent_id = ? WHERE id = ?", (ring[0], leaf)),
        ("UPDATE " + table + " SET parent_id = ? WHERE id = ?", (ring[1], leaf)),   # moved to another ring member
        ("UPDATE " + table + " SET parent_id = NULL WHERE id = ?", (ring[0],)),   # breaking the ring is legal
    ):
        db.execute(statement, params)
    kid = ins(db, table, name="ילד", parent_id=ring[2])
    assert kid > 0
    with pytest.raises(sqlite3.IntegrityError, match="_cycle"):
        db.execute("UPDATE " + table + " SET parent_id = ? WHERE id = ?", (kid, ring[2]))


def test_HELD_dependency_guard_terminates_on_a_pre_existing_ring(db):
    tasks = [ins(db, "task", title="משימה " + str(i)) for i in range(3)]
    trigger = db.execute("SELECT sql FROM sqlite_master WHERE name = 'task_dependency_no_cycle'").fetchone()[0]
    db.execute("DROP TRIGGER task_dependency_no_cycle")
    for i in range(3):
        db.execute("INSERT INTO task_dependency(predecessor_id, successor_id) VALUES (?, ?)",
                   (tasks[i], tasks[(i + 1) % 3]))
    db.execute(trigger)
    extra = ins(db, "task", title="נוספת")
    db.execute("INSERT INTO task_dependency(predecessor_id, successor_id) VALUES (?, ?)", (extra, tasks[0]))
    with pytest.raises(sqlite3.IntegrityError, match="dependency_cycle"):
        db.execute("INSERT INTO task_dependency(predecessor_id, successor_id) VALUES (?, ?)", (tasks[0], extra))


def test_HELD_the_ring_guard_still_refuses_the_two_row_ring_inserted_with_deferred_keys(db):
    def body() -> None:
        db.execute("INSERT INTO project(id, uid, name, name_norm, parent_id, created_at, updated_at) VALUES "
                   "(10, 'a', 'a', 'a', 11, ?, ?), (11, 'b', 'b', 'b', 10, ?, ?)", (NOW, NOW, NOW, NOW))

    assert not deferred(db, body)
    assert count(db, "SELECT count(*) FROM project") == 0


def test_HELD_whitespace_set_is_exactly_the_python_set(db):
    """Every code point except the surrogates: the database 'blank' equals ``str.isspace`` - no gap in either direction
    (invisible but non-space characters such as U+200B or U+200F are accepted by both layers on purpose)."""
    from researchmanager.database.migrations.sqlparts import BLANK_SET_SQL

    rows = db.execute(
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 1114111) SELECT i FROM n "
        "WHERE i NOT BETWEEN 55296 AND 57343 AND length(trim(char(i), " + BLANK_SET_SQL + ")) = 0"
    ).fetchall()
    in_db = {r[0] for r in rows}
    in_python = {i for i in range(1, 0x110000) if not 0xD800 <= i <= 0xDFFF and chr(i).isspace()}
    assert in_db == in_python


def _key_alphabet_fuzz_inputs() -> list[str]:
    import random

    rng = random.Random(20261210)
    alphabet = list("abxyz019_AZ -.\n\t\x00\x7f") + ["א", "ב", "é", "ａ", "ⅰ", "​", " ", "́", "İ",
                                                    "ı", "ß", "\U0001f600"]
    return ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 5))) for _ in range(1500)]


@pytest.mark.parametrize("table", ["field_definition", "field_choice", "stage_def"])
def test_HELD_machine_key_checks_accept_exactly_the_documented_alphabet(db, world, table):
    wt = ins(db, "work_type", name="סוג מפתחות")
    field = ins(db, "field_definition", work_type_id=wt, key="chooser", label="בחירה", data_type="choice")
    pattern = {"field_definition": r"[a-z][a-z0-9_]*", "field_choice": r"[a-z0-9][a-z0-9_]*",
               "stage_def": r"[a-z][a-z0-9_]*"}[table]

    def attempt(key: str) -> object:
        if table == "field_definition":
            return ins(db, "field_definition", work_type_id=wt, key=key, label="שדה", data_type="text")
        if table == "field_choice":
            return ins(db, "field_choice", field_id=field, key=key, label="ערך")
        return ins(db, "stage_def", version_id=world.other_version, stage_key=key, name="שלב")

    for key in _key_alphabet_fuzz_inputs():
        accepted, _ = probe(db, lambda k=key: attempt(k))
        assert accepted == bool(re.fullmatch(pattern, key, flags=re.ASCII)), repr(key)


@pytest.mark.parametrize("table,column", [("stage_def", "name"), ("transition_def", "label"),
                                          ("gate_def", "name"), ("deliverable_def", "name"),
                                          ("step_template", "name")])
def test_HELD_every_column_of_a_published_child_row_is_locked(db, world, table, column):
    row = {"stage_def": world.s1, "transition_def": world.trans, "gate_def": world.gate,
           "deliverable_def": world.deliv, "step_template": world.tpl}[table]
    for col in columns(db, table):
        if col == "id":
            continue
        accepted, _ = probe(db, lambda c=col: db.execute("UPDATE " + table + " SET " + c + " = " + c
                                                         + " WHERE id = ?", (row,)))
        assert not accepted, table + "." + col + " of a published row can be updated"
    assert column in columns(db, table)


@pytest.mark.parametrize("state", ["published", "retired"])
def test_HELD_every_column_of_a_locked_version_row_is_frozen_except_the_documented_ones(db, world, state):
    if state == "retired":
        db.execute("UPDATE workflow_version SET status = 'retired' WHERE id = ?", (world.v1,))
    changes = {"definition_id": world.other_definition, "version_no": 99, "based_on_version_id": world.v2,
               "published_at": "2027-01-01T00:00:00.000000Z", "uid": uuid.uuid4().hex, "created_at": "2020-01-01"}
    for column, value in changes.items():
        accepted, _ = probe(db, lambda c=column, v=value: db.execute(
            "UPDATE workflow_version SET " + c + " = ? WHERE id = ?", (v, world.v1)))
        assert not accepted, column + " of a " + state + " version can be changed"


@pytest.mark.parametrize("text", ["[]", "5", '"x"', "null", "true", "{", "", "{'a': 1}", "{a: 1}", '{"a": 1,}',
                                  "{\"a\": NaN}"])
@pytest.mark.parametrize("target", list(JSON_TARGETS))
def test_HELD_json_object_columns_refuse_every_other_shape(db, world, target, text):
    accepted, _ = probe(db, lambda: JSON_TARGETS[target](db, world, text))
    assert not accepted


@pytest.mark.parametrize("value", [float("inf"), -float("inf"), 1e15, 1e308, -0.0, 0.0, -1.0])
def test_HELD_step_and_task_weights_refuse_every_non_positive_or_unbounded_number(db, world, value):
    assert not probe(db, lambda: ins(db, "step", task_id=world.task, name="צעד", weight=value))[0]
    assert not probe(db, lambda: ins(db, "task", title="משקל", agg_weight=value))[0]
    assert probe(db, lambda: ins(db, "step", task_id=world.task, name="צעד", weight=999_999_999_999_999.0))[0]


def test_HELD_a_published_version_cannot_gain_a_child_through_a_draft_insert_select(db, world):
    """INSERT ... SELECT copying the published flow's gate rows into a draft version while keeping the published
    stage ids is refused row by row."""
    accepted, _ = probe(db, lambda: db.execute(
        "INSERT INTO gate_def(uid, version_id, stage_id, kind, name) "
        "SELECT lower(hex(randomblob(8))), ?, stage_id, kind, name FROM gate_def WHERE version_id = ?",
        (world.other_version, world.v1)))
    assert not accepted
