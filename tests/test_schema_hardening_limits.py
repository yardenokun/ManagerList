"""What a SQLite trigger cannot do, proved and pinned.

Two findings of the second schema review ask for things that cannot be had together with something else that is
required (the idempotent SQL idioms, the wave-1 service tests). This file is the proof, so that nobody "fixes" one of
them later by silently breaking the other:

1. A BEFORE INSERT trigger receives exactly the same ``NEW`` row for ``INSERT OR REPLACE``, ``INSERT OR IGNORE``,
   ``ON CONFLICT DO NOTHING`` and ``ON CONFLICT DO UPDATE``. It cannot refuse the first without refusing the others.
   Consequently, with ``recursive_triggers`` OFF (the default of every other SQLite tool; every application
   connection turns it ON) a REPLACE that collides on a uid / composite key of a MUTABLE row cannot be stopped by an
   insert-side guard, and the delete-side guards (``has_history``, ``field_choice_no_delete``) never fire.
   Locked rows (append-only, published) keep the guard: for them every clause is meaningless anyway.
2. ``step_template.weight`` (any finite positive float, pinned by the definition service and the import/export tests)
   cannot be made equal to ``step.weight`` (bounded below 1e15, pinned by the foundation tests and by the review's own
   ``test_HELD_step_and_task_weights_refuse_...``) without breaking one of those pins. Measured: bounding the template
   below 1e15 fails 11 tests (3 in test_workflow_defs, 3 in test_workflow_io, 3 in test_db_foundation, 2 in
   test_schema_hardening_attack_b); lifting the step bound fails 4 (2 in test_db_foundation, 2 HELD tests).
3. A single-statement swap of two rows' parents is refused or accepted depending on the order SQLite visits the rows;
   a row trigger has no "end of statement".
"""

from __future__ import annotations

import sqlite3
import uuid

import pytest

from researchmanager.database.connection import memory_connection
from researchmanager.database.migrate import migrate

NOW = "2026-03-01T08:00:00.000000Z"


# ===================================================================================================================
# 1. the trigger cannot see the conflict clause
# ===================================================================================================================

STATEMENTS = {
    "replace": "INSERT OR REPLACE INTO t(uid, v) VALUES ('u', 'new')",
    "ignore": "INSERT OR IGNORE INTO t(uid, v) VALUES ('u', 'new')",
    "do nothing": "INSERT INTO t(uid, v) VALUES ('u', 'new') ON CONFLICT (uid) DO NOTHING",
    "upsert": "INSERT INTO t(uid, v) VALUES ('u', 'new') ON CONFLICT (uid) DO UPDATE SET v = excluded.v",
}


def _run(statement: str) -> tuple[list[tuple], list[tuple]]:
    """(what the BEFORE INSERT trigger observed, the table afterwards) for one statement on a scratch database."""
    conn = sqlite3.connect(":memory:", autocommit=True)
    conn.execute("PRAGMA recursive_triggers=OFF")
    conn.executescript(
        """
        CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL UNIQUE, v TEXT);
        CREATE TABLE seen (n INTEGER PRIMARY KEY AUTOINCREMENT, new_id, new_uid, new_v, old_id, old_v);
        CREATE TRIGGER t_before BEFORE INSERT ON t BEGIN
            INSERT INTO seen(new_id, new_uid, new_v, old_id, old_v)
            VALUES (NEW.id, NEW.uid, NEW.v, (SELECT id FROM t WHERE uid = NEW.uid),
                    (SELECT v FROM t WHERE uid = NEW.uid));
        END;
        INSERT INTO t(uid, v) VALUES ('u', 'old');
        DELETE FROM seen;
        """
    )
    conn.execute(statement)
    observed = conn.execute("SELECT new_id, new_uid, new_v, old_id, old_v FROM seen").fetchall()
    rows = conn.execute("SELECT id, uid, v FROM t ORDER BY id").fetchall()
    conn.close()
    return [tuple(r) for r in observed], [tuple(r) for r in rows]


def test_a_before_insert_trigger_observes_the_same_row_for_replace_ignore_and_upsert():
    runs = {name: _run(sql) for name, sql in STATEMENTS.items()}
    observed = {name: run[0] for name, run in runs.items()}
    assert len({tuple(v) for v in observed.values()}) == 1, observed
    assert next(iter(observed.values())) == [(-1, "u", "new", 1, "old")]
    # ... while the outcomes could hardly differ more: the row is replaced (new id), kept, kept, or updated in place
    outcomes = {name: run[1] for name, run in runs.items()}
    assert outcomes["replace"] == [(2, "u", "new")]
    assert outcomes["ignore"] == outcomes["do nothing"] == [(1, "u", "old")]
    assert outcomes["upsert"] == [(1, "u", "new")]


def test_the_delete_side_does_not_fire_for_a_replace_when_recursive_triggers_is_off():
    conn = sqlite3.connect(":memory:", autocommit=True)
    conn.executescript(
        """
        CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL UNIQUE);
        CREATE TRIGGER t_no_delete BEFORE DELETE ON t BEGIN SELECT RAISE(ABORT, 'no_delete'); END;
        INSERT INTO t(uid) VALUES ('u');
        """
    )
    conn.execute("PRAGMA recursive_triggers=OFF")
    conn.execute("INSERT OR REPLACE INTO t(uid) VALUES ('u')")  # the replaced row's DELETE trigger never ran
    conn.execute("PRAGMA recursive_triggers=ON")
    with pytest.raises(sqlite3.IntegrityError, match="no_delete"):
        conn.execute("INSERT OR REPLACE INTO t(uid) VALUES ('u')")
    conn.close()


@pytest.fixture
def db():
    conn = memory_connection()
    migrate(conn)
    yield conn
    conn.close()


def _task_with_history(db: sqlite3.Connection, kind: str) -> tuple[int, str]:
    label = "title" if kind == "task" else "name"
    norm = "title_norm" if kind == "task" else "name_norm"
    db.execute(f"INSERT INTO {kind} (uid, {label}, {norm}, created_at, updated_at) VALUES (?,?,?,?,?)",
               ("w-" + kind, "פריט", "פריט", NOW, NOW))
    item = db.execute(f"SELECT id FROM {kind} WHERE uid = ?", ("w-" + kind,)).fetchone()[0]
    db.execute("INSERT INTO progress_history(entity_kind, entity_id, occurred_at, percent) VALUES (?,?,?,5)",
               (kind, item, NOW))
    return item, "w-" + kind


@pytest.mark.parametrize("kind", ["task", "project"])
@pytest.mark.parametrize("recursive,refused", [("ON", True), ("OFF", False)])
def test_replace_by_uid_of_a_work_item_with_history_is_refused_exactly_when_recursive_triggers_is_on(
        db, kind, recursive, refused):
    """The documented limit of ``has_history``: it is a DELETE trigger, so it protects every connection that has the
    pragma ON (all of the application's) and none that has it OFF. The insert-side alternative would refuse
    ``INSERT OR IGNORE`` of an already known task that has history (the re-runnable import) as well, see the next test."""
    item, uid = _task_with_history(db, kind)
    label = "title" if kind == "task" else "name"
    norm = "title_norm" if kind == "task" else "name_norm"
    db.execute("PRAGMA recursive_triggers=" + recursive)
    sql = (f"INSERT OR REPLACE INTO {kind} (id, uid, {label}, {norm}, created_at, updated_at) "
           "VALUES (?,?,?,?,?,?)")
    params = (item + 5000, uid, "מוחלף", "מוחלף", NOW, NOW)
    if refused:
        with pytest.raises(sqlite3.IntegrityError, match="has_history"):
            db.execute(sql, params)
        assert db.execute(f"SELECT count(*) FROM {kind} WHERE id = ?", (item,)).fetchone()[0] == 1
    else:
        db.execute(sql, params)
        orphans = db.execute("SELECT count(*) FROM progress_history WHERE entity_kind = ? AND entity_id NOT IN "
                             f"(SELECT id FROM {kind})", (kind,)).fetchone()[0]
        assert orphans == 1  # the documented limit of a foreign tool with the default pragma


@pytest.mark.parametrize("kind", ["task", "project"])
def test_the_idempotent_import_idiom_must_keep_working_on_a_work_item_that_has_history(db, kind):
    """The price of an insert-side guard: ``INSERT OR IGNORE`` / upsert by uid of a task that already has history."""
    item, uid = _task_with_history(db, kind)
    label = "title" if kind == "task" else "name"
    norm = "title_norm" if kind == "task" else "name_norm"
    for pragma in ("ON", "OFF"):
        db.execute("PRAGMA recursive_triggers=" + pragma)
        cursor = db.execute(f"INSERT OR IGNORE INTO {kind} (uid, {label}, {norm}, created_at, updated_at) "
                            "VALUES (?,?,?,?,?)", (uid, "x", "x", NOW, NOW))
        assert cursor.rowcount == 0
        db.execute(f"INSERT INTO {kind} (uid, {label}, {norm}, created_at, updated_at) VALUES (?,?,?,?,?) "
                   f"ON CONFLICT (uid) DO UPDATE SET {label} = excluded.{label}", (uid, "עודכן", "עודכן", NOW, NOW))
    assert db.execute(f"SELECT {label}, id FROM {kind} WHERE uid = ?", (uid,)).fetchone()[:] == ("עודכן", item)


@pytest.mark.parametrize("table", ["field_definition", "field_choice", "workflow_instance"])
def test_the_three_mutable_tables_have_no_insert_guard_on_uid_or_composite_keys(db, table):
    """The structural half of the decision: the BEFORE INSERT guard of these tables names only the explicit id."""
    guard = db.execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ? AND name IN "
                       "('field_definition_no_replace', 'field_choice_no_replace', 'workflow_instance_published_only')",
                       (table,)).fetchone()[0]
    assert "NEW.uid" not in guard
    assert "NEW.task_id" not in guard and "NEW.project_id" not in guard
    assert "NEW.key" not in guard
    assert "NEW.id > 0" in guard


# ===================================================================================================================
# 2. the weight contradiction
# ===================================================================================================================


def test_template_weights_and_step_weights_have_different_bounds_by_decision(db):
    """``step_template.weight`` accepts every finite positive float and ``step.weight`` < 1e15. They cannot be made equal:
    tightening the template breaks the wave-1 pins ``tests/test_workflow_defs.py::
    test_the_largest_and_smallest_finite_weights_are_accepted``, ``tests/test_workflow_io.py::
    test_the_largest_and_smallest_finite_weights_import_and_export`` and ``tests/test_db_foundation.py::
    test_a_step_template_weight_keeps_the_whole_finite_range_the_definition_service_accepts``; loosening the step
    breaks ``tests/test_db_foundation.py::test_efforts_weights_and_step_weights_refuse_non_finite_and_absurd_numbers``
    and ``tests/test_schema_hardening_attack_a.py::test_HELD_step_and_task_weights_refuse_every_non_positive_or_
    unbounded_number`` (the review's own hole test and this HELD test cannot both pass while the template accepts every
    finite weight: one needs the step to accept 1.8e308, the other needs it to refuse 1e308).
    What the future engine must do when it instantiates a template (clamp, or scale the weights of a stage) is
    written down in the m0003 header; this test pins the numbers that decision rests on."""
    wt = db.execute("INSERT INTO workflow_definition(uid, name, name_norm, created_at, updated_at) "
                    "VALUES ('d','ד','ד',?,?)", (NOW, NOW)).lastrowid
    version = db.execute("INSERT INTO workflow_version(uid, definition_id, version_no, created_at) VALUES ('v',?,1,?)",
                         (wt, NOW)).lastrowid
    stage = db.execute("INSERT INTO stage_def(uid, version_id, stage_key, name) VALUES ('s',?,'a','א')",
                       (version,)).lastrowid
    task = db.execute("INSERT INTO task(uid, title, title_norm, created_at, updated_at) VALUES ('t','ת','ת',?,?)",
                      (NOW, NOW)).lastrowid
    for weight in (1e15, 1e100, 1.7976931348623157e308):
        db.execute("INSERT INTO step_template(uid, version_id, stage_id, name, weight) VALUES (?,?,?,'צעד',?)",
                   (uuid.uuid4().hex, version, stage, weight))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            db.execute("INSERT INTO step(uid, task_id, name, weight, created_at, updated_at) VALUES (?,?,'צעד',?,?,?)",
                       (uuid.uuid4().hex, task, weight, NOW, NOW))


# ===================================================================================================================
# 3. a single-statement parent swap
# ===================================================================================================================


def _tree(db: sqlite3.Connection) -> tuple[int, int]:
    root = db.execute("INSERT INTO project(uid, name, name_norm, created_at, updated_at) VALUES ('a','א','א',?,?)",
                      (NOW, NOW)).lastrowid
    child = db.execute("INSERT INTO project(uid, name, name_norm, parent_id, created_at, updated_at) "
                       "VALUES ('b','ב','ב',?,?,?)", (root, NOW, NOW)).lastrowid
    return root, child


def _rings(db: sqlite3.Connection) -> int:
    return db.execute(
        "WITH RECURSIVE walk(origin, cur) AS (SELECT id, parent_id FROM project WHERE parent_id IS NOT NULL "
        "UNION SELECT w.origin, t.parent_id FROM walk w JOIN project t ON t.id = w.cur WHERE t.parent_id IS NOT NULL) "
        "SELECT count(*) FROM walk WHERE origin = cur"
    ).fetchone()[0]


def test_swapping_a_parent_and_its_child_works_as_two_updates(db):
    root, child = _tree(db)
    db.execute("UPDATE project SET parent_id = NULL WHERE id = ?", (child,))
    db.execute("UPDATE project SET parent_id = ? WHERE id = ?", (child, root))
    assert db.execute("SELECT parent_id FROM project WHERE id = ?", (root,)).fetchone()[0] == child
    assert _rings(db) == 0


def test_swapping_a_parent_and_its_child_in_one_statement_never_leaves_a_ring(db):
    """The final tree is valid but the row trigger sees the half-updated table: depending on the order SQLite visits the
    rows the statement is refused (``project_cycle``) or it works. Either way no ring survives."""
    root, child = _tree(db)
    try:
        db.execute("UPDATE project SET parent_id = CASE id WHEN ? THEN ? ELSE NULL END WHERE id IN (?, ?)",
                   (root, child, root, child))
    except sqlite3.IntegrityError as exc:
        assert "project_cycle" in str(exc)
    assert _rings(db) == 0
