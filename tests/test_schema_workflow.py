"""Adversarial raw-SQL tests of the workflow-engine schema (migration m0003_workflow).

Same conventions as ``tests/test_schema_work.py``: tests whose docstring starts with "Regression guard (was ...)"
were failing ``test_BUG_*`` tests that proved a defect and now pin its fix (the docstring keeps severity and
reproducer); every other test proves an invariant the migration claims. All must stay green.

Vocabulary: a *flow* is one definition with a draft version holding three stages (intake -> review -> done), the
transitions between them, two gates (one that allows overrides, one that does not), a deliverable, a step template and
a required field. ``flow.publish()`` / ``flow.retire()`` move its version through the lifecycle.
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
LATER = "2026-03-02T09:30:00.000000Z"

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


def value(conn, table, column, row_id):
    return conn.execute("SELECT " + column + " FROM " + table + " WHERE id = ?", (row_id,)).fetchone()[0]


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


@pytest.fixture
def db():
    conn = memory_connection()
    migrate(conn)
    yield conn
    conn.close()


def task(conn, title="משימה", **kw):
    return ins(conn, "task", title=title, **kw)


def project(conn, name="פרויקט", **kw):
    return ins(conn, "project", name=name, **kw)


def person(conn, name="דנה כהן"):
    return ins(conn, "person", display_name=name)


def definition(conn, name=None, **kw):
    return ins(conn, "workflow_definition", name="תהליך " + uuid.uuid4().hex[:6] if name is None else name, **kw)


def version(conn, definition_id, version_no=1, **kw):
    return ins(conn, "workflow_version", definition_id=definition_id, version_no=version_no, **kw)


def stage(conn, version_id, key, **kw):
    kw.setdefault("name", "שלב " + key)
    return ins(conn, "stage_def", version_id=version_id, stage_key=key, **kw)


def transition(conn, version_id, src, dst, kind="advance", **kw):
    return ins(conn, "transition_def", version_id=version_id, from_stage_id=src, to_stage_id=dst, kind=kind, **kw)


def gate(conn, version_id, stage_id, **kw):
    kw.setdefault("kind", "approval")
    kw.setdefault("name", "שער")
    return ins(conn, "gate_def", version_id=version_id, stage_id=stage_id, **kw)


def deliverable(conn, version_id, stage_id, **kw):
    kw.setdefault("name", "תוצר")
    return ins(conn, "deliverable_def", version_id=version_id, stage_id=stage_id, **kw)


def step_tpl(conn, version_id, stage_id, **kw):
    kw.setdefault("name", "צעד")
    return ins(conn, "step_template", version_id=version_id, stage_id=stage_id, **kw)


def work_type(conn):
    return ins(conn, "work_type", name="סוג " + uuid.uuid4().hex[:6])


def field(conn, wt, key="temp", data_type="number"):
    return ins(conn, "field_definition", work_type_id=wt, key=key, label="שדה", data_type=data_type)


class Flow:
    """One definition, one draft version with three stages and every kind of child row."""

    def __init__(self, conn, *, name=None):
        self.conn = conn
        self.definition = definition(conn, name)
        self.version = version(conn, self.definition)
        self.s1 = stage(conn, self.version, "intake", is_initial=1, position=1)
        self.s2 = stage(conn, self.version, "review", position=2, is_optional=1)
        self.s3 = stage(conn, self.version, "done", position=3, is_terminal=1)
        self.t12 = transition(conn, self.version, self.s1, self.s2, "advance")
        self.t23 = transition(conn, self.version, self.s2, self.s3, "advance")
        self.t21 = transition(conn, self.version, self.s2, self.s1, "rework", requires_reason=1)
        self.gate = gate(conn, self.version, self.s1, kind="approval", allow_override=0)
        self.gate_ov = gate(conn, self.version, self.s2, kind="checklist", allow_override=1)
        self.deliv = deliverable(conn, self.version, self.s2)
        self.tpl = step_tpl(conn, self.version, self.s1, weight=2)
        self.wt = work_type(conn)
        self.field = field(conn, self.wt)
        ins(conn, "stage_required_field", stage_id=self.s1, field_id=self.field)

    @property
    def stages(self):
        return {"intake": self.s1, "review": self.s2, "done": self.s3}

    def publish(self):
        self.conn.execute("UPDATE workflow_version SET status='published', published_at=? WHERE id=?",
                          (NOW, self.version))
        return self

    def retire(self):
        self.conn.execute("UPDATE workflow_version SET status='retired' WHERE id=?", (self.version,))
        return self

    def next_version(self, *, publish=True, extra_stage=None, version_no=2):
        """A second version of the same definition holding the same stage keys (needs the first one not a draft)."""
        v2 = version(self.conn, self.definition, version_no, based_on_version_id=self.version)
        ids = {key: stage(self.conn, v2, key, is_initial=1 if key == "intake" else 0, position=pos)
               for pos, key in enumerate(("intake", "review", "done"), start=1)}
        if extra_stage:
            ids[extra_stage] = stage(self.conn, v2, extra_stage, position=9)
        if publish:
            self.conn.execute("UPDATE workflow_version SET status='published', published_at=? WHERE id=?", (NOW, v2))
        return v2, ids

    def instance(self, *, task_id=None, version_id=None, **kw):
        tid = task_id if task_id is not None else task(self.conn, "משימה " + uuid.uuid4().hex[:6])
        return ins(self.conn, "workflow_instance", task_id=tid, version_id=version_id or self.version,
                   started_at=NOW, **kw)

    def stage_instance(self, instance_id, stage_id=None, key=None, **kw):
        stage_id = stage_id or self.s1
        key = key or {v: k for k, v in self.stages.items()}[stage_id]
        return ins(self.conn, "stage_instance", instance_id=instance_id, stage_def_id=stage_id, stage_key=key, **kw)

    def decision(self, stage_instance_id, gate_id=None, decision="approved", **kw):
        kw.setdefault("decided_at", NOW)
        kw.setdefault("actor_label", "בודק")
        return ins(self.conn, "gate_decision", stage_instance_id=stage_instance_id,
                   gate_def_id=gate_id or self.gate, decision=decision, **kw)

    def migration(self, instance_id, from_version, to_version, **kw):
        kw.setdefault("applied_at", NOW)
        kw.setdefault("actor_label", "בודק")
        kw.setdefault("plan_json", "{}")
        return ins(self.conn, "workflow_migration", instance_id=instance_id, from_version_id=from_version,
                   to_version_id=to_version, **kw)

    def event(self, instance_id, kind="start", **kw):
        kw.setdefault("occurred_at", NOW)
        kw.setdefault("actor_label", "בודק")
        return ins(self.conn, "transition_event", instance_id=instance_id, kind=kind, **kw)


@pytest.fixture
def flow(db):
    """A draft flow."""
    return Flow(db)


@pytest.fixture
def pub(db):
    """The same flow, published (children are now locked)."""
    return Flow(db).publish()


# Every table created by m0003.
WORKFLOW_TABLES = (
    "workflow_definition workflow_version stage_def stage_required_field transition_def gate_def deliverable_def "
    "step_template workflow_instance workflow_migration stage_instance transition_event gate_decision "
    "deliverable_instance"
).split()
CHILD_TABLES = ["stage_def", "transition_def", "gate_def", "deliverable_def", "step_template", "stage_required_field"]


# ========================================================================================= structure


def test_workflow_tables_exist_are_strict_and_stay_consistent(db):
    rows = {r["name"]: r for r in db.execute("PRAGMA table_list")}
    for table in WORKFLOW_TABLES:
        assert table in rows and rows[table]["strict"] == 1, table
    assert [t for t in WORKFLOW_TABLES if rows[t]["wr"]] == ["stage_required_field"]
    assert integrity_check(db) and db.execute("PRAGMA foreign_key_check").fetchall() == []


WORKFLOW_FKS: dict[tuple[str, str], tuple[str, str]] = {
    ("workflow_version", "definition_id"): ("workflow_definition", "CASCADE"),
    ("workflow_version", "based_on_version_id"): ("workflow_version", "SET NULL"),
    ("stage_def", "version_id"): ("workflow_version", "CASCADE"),
    ("stage_required_field", "stage_id"): ("stage_def", "CASCADE"),
    ("stage_required_field", "field_id"): ("field_definition", "RESTRICT"),
    ("transition_def", "version_id"): ("workflow_version", "CASCADE"),
    ("transition_def", "from_stage_id"): ("stage_def", "CASCADE"),
    ("transition_def", "to_stage_id"): ("stage_def", "CASCADE"),
    ("gate_def", "version_id"): ("workflow_version", "CASCADE"),
    ("gate_def", "stage_id"): ("stage_def", "CASCADE"),
    ("deliverable_def", "version_id"): ("workflow_version", "CASCADE"),
    ("deliverable_def", "stage_id"): ("stage_def", "CASCADE"),
    ("step_template", "version_id"): ("workflow_version", "CASCADE"),
    ("step_template", "stage_id"): ("stage_def", "CASCADE"),
    ("workflow_instance", "task_id"): ("task", "RESTRICT"),
    ("workflow_instance", "project_id"): ("project", "RESTRICT"),
    ("workflow_instance", "version_id"): ("workflow_version", "RESTRICT"),
    ("workflow_migration", "instance_id"): ("workflow_instance", "RESTRICT"),
    ("workflow_migration", "from_version_id"): ("workflow_version", "RESTRICT"),
    ("workflow_migration", "to_version_id"): ("workflow_version", "RESTRICT"),
    ("stage_instance", "instance_id"): ("workflow_instance", "CASCADE"),
    ("stage_instance", "stage_def_id"): ("stage_def", "RESTRICT"),
    ("stage_instance", "owner_person_id"): ("person", "SET NULL"),
    ("transition_event", "instance_id"): ("workflow_instance", "RESTRICT"),
    ("gate_decision", "stage_instance_id"): ("stage_instance", "RESTRICT"),
    ("gate_decision", "gate_def_id"): ("gate_def", "RESTRICT"),
    ("deliverable_instance", "stage_instance_id"): ("stage_instance", "CASCADE"),
    ("deliverable_instance", "deliverable_def_id"): ("deliverable_def", "RESTRICT"),
    ("deliverable_instance", "owner_person_id"): ("person", "SET NULL"),
}


def test_workflow_foreign_keys_are_exactly_the_documented_set(db):
    actual = {}
    for table in WORKFLOW_TABLES:
        for fk in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,)):
            actual[(table, fk["from"])] = (fk["table"], fk["on_delete"], fk["on_update"], fk["to"])
    assert set(actual) == set(WORKFLOW_FKS), set(actual) ^ set(WORKFLOW_FKS)
    for key, (parent, action) in WORKFLOW_FKS.items():
        got_parent, got_action, on_update, target = actual[key]
        assert (got_parent, got_action, on_update, target) == (parent, action, "NO ACTION", "id"), key


ENUMS = [
    ("stage_def", "duration_basis", ("calendar", "workdays")),
    ("transition_def", "kind", C.TRANSITION_KINDS),
    ("gate_def", "kind", C.GATE_KINDS),
    ("gate_def", "applies_on", ("entry", "exit")),
    ("workflow_version", "status", C.VERSION_STATUSES),
    ("workflow_instance", "status", ("active", "on_hold", "completed", "cancelled")),
    ("stage_instance", "status", C.STAGE_STATUSES),
    ("transition_event", "kind", ("start", "advance", "skip", "branch", "rework", "reopen", "hold", "resume",
                                  "complete", "cancel")),
    ("gate_decision", "decision", ("satisfied", "approved", "rejected", "revoked", "overridden")),
    ("deliverable_instance", "status", ("missing", "draft", "submitted", "accepted", "na")),
]


@pytest.mark.parametrize("table,column,values", ENUMS, ids=lambda v: v if isinstance(v, str) else "")
def test_enum_checks_list_exactly_the_documented_values(db, table, column, values):
    sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
    match = re.search(r"\b" + column + r"\s+IN\s*\(([^)]*)\)", sql)
    assert match and set(re.findall(r"'([^']*)'", match.group(1))) == set(values)


def test_transition_kinds_of_definitions_are_a_subset_of_event_kinds(db):
    events = dict((c, set(v)) for t, c, v in ENUMS if t == "transition_event")["kind"]
    assert set(C.TRANSITION_KINDS) <= events


def test_every_check_trigger_and_index_works_on_the_real_connection_settings(bare_session):
    """The app opens workspaces with trusted_schema=OFF; no trigger/CHECK of m0003 may use an unsafe function."""
    conn = bare_session.conn
    conn.execute("BEGIN")
    try:
        assert workflow_scenario(conn) >= 14
    finally:
        conn.execute("ROLLBACK")
    assert count(conn, "workflow_definition") == 0


# ========================================================================================= definitions


def test_definition_names_are_unique_among_live_rows(db):
    first = definition(db, "ניהול ניסויים")
    must_refuse(db, "INSERT INTO workflow_definition(uid,name,name_norm,created_at,updated_at) VALUES('u','x',?,?,?)",
                (rm_norm("ניהול ניסויים"), NOW, NOW), match="UNIQUE constraint failed: workflow_definition.name_norm")
    db.execute("UPDATE workflow_definition SET archived_at=? WHERE id=?", (NOW, first))
    second = definition(db, "ניהול ניסויים")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        db.execute("UPDATE workflow_definition SET archived_at=NULL WHERE id=?", (first,))
    assert second != first


@pytest.mark.parametrize("name", ["", " ", "     "])
def test_definition_name_cannot_be_blank(db, name):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        definition(db, name)


@pytest.mark.parametrize("flag", [2, -1])
def test_definition_builtin_flag_is_boolean(db, flag):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        definition(db, is_builtin=flag)


def test_definition_with_only_a_draft_can_be_deleted_and_unlinks_work_types(db):
    d = definition(db)
    version(db, d)
    wt = ins(db, "work_type", name="סוג", default_workflow_id=d)
    db.execute("DELETE FROM workflow_definition WHERE id=?", (d,))
    assert count(db, "workflow_version") == 0
    assert value(db, "work_type", "default_workflow_id", wt) is None


@pytest.mark.parametrize("finisher", ["publish", "retire"])
def test_definition_with_a_published_or_retired_version_cannot_be_deleted(db, flow, finisher):
    flow.publish()
    if finisher == "retire":
        flow.retire()
    must_refuse(db, "DELETE FROM workflow_definition WHERE id=?", (flow.definition,), match="^version_immutable$")
    assert count(db, "workflow_version") == 1 and count(db, "stage_def") == 3


# ============================================================================================ versions


def test_version_numbers_are_positive_and_unique_per_definition(db):
    d = definition(db)
    for bad in (0, -1):
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            version(db, d, bad)
    first = version(db, d, 1)
    must_refuse(db, "INSERT INTO workflow_version(uid,definition_id,version_no,created_at) VALUES('u',?,1,?)",
                (d, NOW), match="UNIQUE constraint failed")
    db.execute("UPDATE workflow_version SET status='published', published_at=? WHERE id=?", (NOW, first))
    version(db, d, 2)
    version(db, definition(db), 1)  # another definition has its own numbering


def test_only_one_draft_per_definition(db):
    d1, d2 = definition(db), definition(db)
    v1 = version(db, d1, 1)
    must_refuse(db, "INSERT INTO workflow_version(uid,definition_id,version_no,created_at) VALUES('u',?,2,?)",
                (d1, NOW), match="UNIQUE constraint failed: workflow_version.definition_id")
    version(db, d2, 1)  # another definition may have its own draft
    db.execute("UPDATE workflow_version SET status='published', published_at=? WHERE id=?", (NOW, v1))
    version(db, d1, 2)  # publishing frees the draft slot


def test_published_at_must_match_the_status(db):
    d = definition(db)
    must_refuse(db, "INSERT INTO workflow_version(uid,definition_id,version_no,published_at,created_at) "
                    "VALUES('u',?,1,?,?)", (d, NOW, NOW), match="CHECK constraint failed")
    v = version(db, d)
    must_refuse(db, "UPDATE workflow_version SET status='published' WHERE id=?", (v,), match="CHECK constraint failed")
    must_refuse(db, "UPDATE workflow_version SET published_at=? WHERE id=?", (NOW, v), match="CHECK constraint failed")
    assert value(db, "workflow_version", "status", v) == "draft"


LIFECYCLE = [
    ("draft", "draft", None), ("draft", "published", None), ("draft", "retired", "^version_bad_transition$"),
    ("published", "published", None), ("published", "retired", None),
    ("published", "draft", "^version_bad_transition$"),
    ("retired", "draft", "^version_immutable$"), ("retired", "published", "^version_immutable$"),
    ("retired", "retired", "^version_immutable$"),
]


def _bring_to(conn, flow, state):
    if state in ("published", "retired"):
        flow.publish()
    if state == "retired":
        flow.retire()


@pytest.mark.parametrize("old,new,refusal", LIFECYCLE, ids=[f"{a}->{b}" for a, b, _ in LIFECYCLE])
def test_version_lifecycle_transitions(db, flow, old, new, refusal):
    _bring_to(db, flow, old)
    published_at = None if new == "draft" else NOW
    sql = "UPDATE workflow_version SET status=?, published_at=COALESCE(published_at, ?) WHERE id=?"
    if new == "draft":
        sql = "UPDATE workflow_version SET status=?, published_at=NULL WHERE id=?"
        params = (new, flow.version)
    else:
        params = (new, published_at, flow.version)
    if refusal is None:
        db.execute(sql, params)
        assert value(db, "workflow_version", "status", flow.version) == new
    else:
        must_refuse(db, sql, params, match=refusal)
        assert value(db, "workflow_version", "status", flow.version) == old


def test_retiring_keeps_published_at_and_cannot_rewrite_it(db, pub):
    must_refuse(db, "UPDATE workflow_version SET status='retired', published_at=? WHERE id=?", (LATER, pub.version),
                match="^version_immutable$")
    pub.retire()
    assert value(db, "workflow_version", "published_at", pub.version) == NOW


@pytest.mark.parametrize("column,new", [("definition_id", None), ("version_no", 9), ("based_on_version_id", None),
                                        ("published_at", LATER)])
def test_published_version_identity_columns_are_frozen(db, pub, column, new):
    if column == "definition_id":
        new = definition(db)
    if column == "based_on_version_id":
        other, _ = pub.next_version(publish=False)
        new = other
    must_refuse(db, "UPDATE workflow_version SET " + column + "=? WHERE id=?", (new, pub.version),
                match="^version_immutable$")


@pytest.mark.parametrize("column,new", [("version_no", 5), ("notes", "הערות"), ("based_on_version_id", None)])
def test_draft_version_stays_editable(db, flow, column, new):
    db.execute("UPDATE workflow_version SET " + column + "=? WHERE id=?", (new, flow.version))
    assert value(db, "workflow_version", column, flow.version) == new


def test_retired_version_is_completely_frozen(db, pub):
    pub.retire()
    for column, new in (("notes", "x"), ("version_no", 7), ("uid", "zzz"), ("created_at", "x"), ("based_on_version_id", None)):
        must_refuse(db, "UPDATE workflow_version SET " + column + "=? WHERE id=?", (new, pub.version),
                    match="^version_immutable$")


def test_only_drafts_can_be_deleted_and_their_children_go_with_them(db, flow):
    assert count(db, "stage_def") == 3 and count(db, "transition_def") == 3 and count(db, "gate_def") == 2
    db.execute("DELETE FROM workflow_version WHERE id=?", (flow.version,))
    for table in CHILD_TABLES:
        assert count(db, table) == 0, table


@pytest.mark.parametrize("finisher", ["publish", "retire"])
def test_published_and_retired_versions_cannot_be_deleted(db, flow, finisher):
    flow.publish()
    if finisher == "retire":
        flow.retire()
    must_refuse(db, "DELETE FROM workflow_version WHERE id=?", (flow.version,), match="^version_immutable$")
    must_refuse(db, "DELETE FROM workflow_version", match="^version_immutable$")
    assert count(db, "stage_def") == 3 and count(db, "gate_def") == 2


# ====================================================================== child tables: version locking


def _child_ops(f: Flow):
    """(insert_sql, insert_params, update_sql, update_params, delete_sql, delete_params) per child table."""
    v = f.version
    return {
        "stage_def": (
            "INSERT INTO stage_def(uid,version_id,stage_key,name) VALUES(?,?,'extra','שלב')", (uuid.uuid4().hex, v),
            "UPDATE stage_def SET name='שונה' WHERE id=?", (f.s3,),
            "DELETE FROM stage_def WHERE id=?", (f.s3,)),
        "transition_def": (
            "INSERT INTO transition_def(uid,version_id,from_stage_id,to_stage_id,kind) VALUES(?,?,?,?,'skip')",
            (uuid.uuid4().hex, v, f.s1, f.s3),
            "UPDATE transition_def SET label='שונה' WHERE id=?", (f.t12,),
            "DELETE FROM transition_def WHERE id=?", (f.t12,)),
        "gate_def": (
            "INSERT INTO gate_def(uid,version_id,stage_id,kind,name) VALUES(?,?,?,'approval','שער')",
            (uuid.uuid4().hex, v, f.s3),
            "UPDATE gate_def SET allow_override=1 WHERE id=?", (f.gate,),
            "DELETE FROM gate_def WHERE id=?", (f.gate,)),
        "deliverable_def": (
            "INSERT INTO deliverable_def(uid,version_id,stage_id,name) VALUES(?,?,?,'תוצר')",
            (uuid.uuid4().hex, v, f.s3),
            "UPDATE deliverable_def SET required=0 WHERE id=?", (f.deliv,),
            "DELETE FROM deliverable_def WHERE id=?", (f.deliv,)),
        "step_template": (
            "INSERT INTO step_template(uid,version_id,stage_id,name) VALUES(?,?,?,'צעד')", (uuid.uuid4().hex, v, f.s3),
            "UPDATE step_template SET weight=9 WHERE id=?", (f.tpl,),
            "DELETE FROM step_template WHERE id=?", (f.tpl,)),
        "stage_required_field": (
            "INSERT INTO stage_required_field(stage_id,field_id) VALUES(?,?)", (f.s3, f.field),
            "UPDATE stage_required_field SET stage_id=? WHERE stage_id=?", (f.s2, f.s1),
            "DELETE FROM stage_required_field WHERE field_id=?", (f.field,)),
    }


@pytest.mark.parametrize("table", CHILD_TABLES)
def test_draft_children_can_be_inserted_updated_and_deleted(db, flow, table):
    ins_sql, ins_p, upd_sql, upd_p, del_sql, del_p = _child_ops(flow)[table]
    db.execute(ins_sql, ins_p)
    db.execute(upd_sql, upd_p)
    db.execute(del_sql, del_p)


@pytest.mark.parametrize("state", ["published", "retired"])
@pytest.mark.parametrize("op", ["insert", "update", "delete"])
@pytest.mark.parametrize("table", CHILD_TABLES)
def test_children_of_published_and_retired_versions_are_immutable(db, flow, table, op, state):
    ins_sql, ins_p, upd_sql, upd_p, del_sql, del_p = _child_ops(flow)[table]
    _bring_to(db, flow, state)
    before = count(db, table)
    sql, params = {"insert": (ins_sql, ins_p), "update": (upd_sql, upd_p), "delete": (del_sql, del_p)}[op]
    must_refuse(db, sql, params, match="^version_immutable$")
    assert count(db, table) == before


def test_children_cannot_be_moved_into_or_out_of_a_locked_version(db, flow):
    draft_other = Flow(db)  # an unrelated draft
    flow.publish()
    # into the published version
    must_refuse(db, "UPDATE stage_def SET version_id=? WHERE id=?", (flow.version, draft_other.s3),
                match="^version_immutable$")
    must_refuse(db, "UPDATE gate_def SET version_id=? WHERE id=?", (flow.version, draft_other.gate),
                match="^version_immutable$")
    # out of the published version
    must_refuse(db, "UPDATE stage_def SET version_id=? WHERE id=?", (draft_other.version, flow.s3),
                match="^version_immutable$")
    must_refuse(db, "UPDATE step_template SET version_id=? WHERE id=?", (draft_other.version, flow.tpl),
                match="^version_immutable$")


def test_deleting_a_draft_stage_cascades_its_own_children_only(db, flow):
    db.execute("DELETE FROM stage_def WHERE id=?", (flow.s2,))
    assert count(db, "stage_def") == 2
    assert count(db, "transition_def") == 0  # t12, t23 and t21 all touch the deleted stage
    assert count(db, "gate_def") == 1 and count(db, "deliverable_def") == 0 and count(db, "step_template") == 1
    assert count(db, "stage_required_field") == 1


def test_a_required_field_is_protected_while_a_stage_needs_it(db, flow):
    must_refuse(db, "DELETE FROM field_definition WHERE id=?", (flow.field,), match="FOREIGN KEY constraint failed")
    must_refuse(db, "DELETE FROM work_type WHERE id=?", (flow.wt,), match="FOREIGN KEY constraint failed")
    db.execute("DELETE FROM stage_required_field")
    db.execute("DELETE FROM field_definition WHERE id=?", (flow.field,))


# ============================================================================================== stages


def test_stage_keys_are_unique_per_version(db, flow):
    must_refuse(db, "INSERT INTO stage_def(uid,version_id,stage_key,name) VALUES('u',?,'intake','x')",
                (flow.version,), match="UNIQUE constraint failed: stage_def.version_id, stage_def.stage_key")
    other = Flow(db)
    assert other.s1 and count(db, "stage_def", "stage_key='intake'") == 2  # same key in another version


def test_exactly_one_initial_stage_per_version_at_most(db, flow):
    must_refuse(db, "UPDATE stage_def SET is_initial=1 WHERE id=?", (flow.s2,),
                match="UNIQUE constraint failed: stage_def.version_id")
    must_refuse(db, "INSERT INTO stage_def(uid,version_id,stage_key,name,is_initial) VALUES('u',?,'second','x',1)",
                (flow.version,), match="UNIQUE constraint failed")
    db.execute("UPDATE stage_def SET is_initial=0 WHERE id=?", (flow.s1,))
    db.execute("UPDATE stage_def SET is_initial=1 WHERE id=?", (flow.s2,))  # moving the start is allowed in a draft
    stage(db, flow.version, "extra")  # non-initial stages are unlimited
    Flow(db)  # another version has its own initial stage


def test_several_terminal_and_optional_stages_are_fine(db, flow):
    stage(db, flow.version, "failed", is_terminal=1)
    stage(db, flow.version, "skipped", is_optional=1)
    assert count(db, "stage_def", "is_terminal=1") == 2


@pytest.mark.parametrize("column", ["is_optional", "is_initial", "is_terminal", "require_steps_done"])
@pytest.mark.parametrize("bad", [2, -1])
def test_stage_flags_are_boolean(db, flow, column, bad):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        stage(db, flow.version, "flagged", **{column: bad})


@pytest.mark.parametrize("days,ok", [(0, True), (1, True), (30, True), (None, True), (-1, False)])
def test_stage_duration_is_not_negative(db, flow, days, ok):
    if ok:
        stage(db, flow.version, "timed", duration_days=days)
    else:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            stage(db, flow.version, "timed", duration_days=days)


@pytest.mark.parametrize("basis,ok", [("calendar", True), ("workdays", True), ("hours", False), ("", False)])
def test_stage_duration_basis(db, flow, basis, ok):
    if ok:
        stage(db, flow.version, "timed", duration_basis=basis)
    else:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            stage(db, flow.version, "timed", duration_basis=basis)


@pytest.mark.parametrize("key,ok", [("intake_2", True), ("ab", True), ("Intake", False), ("1st", False),
                                    ("_x", False), ("", False), ("שלב", False)])
def test_stage_key_obvious_cases(db, flow, key, ok):
    if ok:
        stage(db, flow.version, key)
    else:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            stage(db, flow.version, key)


def test_stage_key_is_a_real_identifier_check(db, flow):
    """Regression guard (was MEDIUM). ``stage_key GLOB '[a-z][a-z0-9_]*'`` means "letter, one [a-z0-9_] char, then ANY characters": spaces,
    semicolons, newlines, Hebrew pass, while the legal one-letter key ``a`` is refused. ``stage_key`` is the stable
    identifier that instances, history and exported templates use.

    Repro: INSERT INTO stage_def(uid,version_id,stage_key,name) VALUES('u',1,'ab C-D;x','n');   (accepted)
           INSERT INTO stage_def(uid,version_id,stage_key,name) VALUES('u',1,'a','n');          (refused)
    Fix: ``CHECK (stage_key GLOB '[a-z]*' AND stage_key NOT GLOB '*[^a-z0-9_]*')``.
    """
    garbage = ["ab C-D", "ab;DROP", "ab\n", "ab-cd", "abא", "ab ", "ab/../c"]
    accepted = accepted_among(db, [(repr(k), lambda k=k: stage(db, flow.version, k)) for k in garbage])
    refused = [k for k in ("a", "q") if not accepted_among(db, [(k, lambda k=k: stage(db, flow.version, k))])]
    assert not accepted and not refused, f"accepted garbage keys {accepted}; refused legal single-letter keys {refused}"


NAME_TARGETS: dict[str, Callable] = {
    "workflow_definition.name": lambda c, v: definition(c, v),
    "stage_def.name": lambda c, v: ins(c, "stage_def", version_id=version(c, definition(c)), stage_key="ab", name=v),
    "gate_def.name": lambda c, v: (lambda f: gate(c, f.version, f.s1, name=v))(Flow(c)),
    "deliverable_def.name": lambda c, v: (lambda f: deliverable(c, f.version, f.s1, name=v))(Flow(c)),
    "step_template.name": lambda c, v: (lambda f: step_tpl(c, f.version, f.s1, name=v))(Flow(c)),
}


@pytest.mark.parametrize("target", NAME_TARGETS)
@pytest.mark.parametrize("blank", ["", " ", "   "])
def test_blank_workflow_names_are_refused(db, target, blank):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        NAME_TARGETS[target](db, blank)


@pytest.mark.parametrize("target", NAME_TARGETS)
def test_whitespace_only_workflow_names_are_refused(db, target):
    """Regression guard (was LOW). ``length(trim(name)) > 0`` only trims U+0020; a tab/newline/NBSP-only name is "not blank".

    Repro: INSERT INTO stage_def(uid,version_id,stage_key,name) VALUES('u',1,'ab',char(9));  (accepted)
    Fix: trim ``' '||char(9,10,11,12,13,160,12288)`` in every non-blank CHECK.
    """
    values = ["\t", "\n", " ", "　"]
    accepted = accepted_among(db, [(repr(v), lambda v=v: NAME_TARGETS[target](db, v)) for v in values])
    assert not accepted, f"{target} accepted whitespace-only values {accepted}"


# ================================================================================ transitions, gates


@pytest.mark.parametrize("kind", C.TRANSITION_KINDS)
def test_every_transition_kind_is_accepted_and_rework_loops_are_valid(db, flow, kind):
    transition(db, flow.version, flow.s3, flow.s1, kind)  # a loop back to the start (rework / reopen / ...)
    assert count(db, "transition_def", "kind=?", (kind,)) >= 1


@pytest.mark.parametrize("kind", ["archive", "Advance", "", "hold"])
def test_unknown_transition_kinds_are_refused(db, flow, kind):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        transition(db, flow.version, flow.s3, flow.s1, kind)


def test_transition_pair_and_kind_must_be_unique(db, flow):
    must_refuse(db, "INSERT INTO transition_def(uid,version_id,from_stage_id,to_stage_id,kind) VALUES('u',?,?,?,'advance')",
                (flow.version, flow.s1, flow.s2), match="UNIQUE constraint failed")
    transition(db, flow.version, flow.s1, flow.s2, "skip")  # same pair, other kind


def test_transition_endpoints_must_belong_to_the_transitions_version(db, flow):
    other = Flow(db)
    for src, dst in ((other.s1, flow.s2), (flow.s1, other.s2), (other.s1, other.s2)):
        must_refuse(db, "INSERT INTO transition_def(uid,version_id,from_stage_id,to_stage_id,kind) "
                        "VALUES(?,?,?,?,'branch')", (uuid.uuid4().hex, flow.version, src, dst),
                    match="^transition_version_mismatch$")
    must_refuse(db, "UPDATE transition_def SET to_stage_id=? WHERE id=?", (other.s3, flow.t12),
                match="^transition_version_mismatch$")
    must_refuse(db, "UPDATE transition_def SET version_id=? WHERE id=?", (other.version, flow.t12),
                match="^transition_version_mismatch$")
    transition(db, flow.version, flow.s3, flow.s2, "reopen")


def test_transition_flag_and_label(db, flow):
    must_refuse(db, "UPDATE transition_def SET requires_reason=2 WHERE id=?", (flow.t12,), match="CHECK constraint")
    db.execute("UPDATE transition_def SET requires_reason=1, label='חזרה לתיקון' WHERE id=?", (flow.t12,))


@pytest.mark.parametrize("column,values,ok", [
    ("kind", C.GATE_KINDS, True), ("kind", ("signoff", ""), False),
    ("applies_on", ("entry", "exit"), True), ("applies_on", ("both", ""), False)])
def test_gate_enums(db, flow, column, values, ok):
    for v in values:
        if ok:
            gate(db, flow.version, flow.s1, **{column: v})
        else:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                gate(db, flow.version, flow.s1, **{column: v})


@pytest.mark.parametrize("weight,ok", [(None, True), (0.5, True), (3, True), (0, False), (-1, False)])
def test_step_template_weight_is_positive(db, flow, weight, ok):
    if ok:
        step_tpl(db, flow.version, flow.s1, weight=weight)
    else:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            step_tpl(db, flow.version, flow.s1, weight=weight)


@pytest.mark.parametrize("table,bad", [("gate_def", 2), ("deliverable_def", 2), ("deliverable_def", -1)])
def test_boolean_columns_on_definitions(db, flow, table, bad):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        if table == "gate_def":
            gate(db, flow.version, flow.s1, allow_override=bad)
        else:
            deliverable(db, flow.version, flow.s1, required=bad)


@pytest.mark.parametrize("table,extra_cols,extra_vals", [("gate_def", ",kind", ",'approval'"),
                                                         ("deliverable_def", "", ""), ("step_template", "", "")])
def test_definition_children_require_an_existing_stage(db, flow, table, extra_cols, extra_vals):
    must_refuse(db, "INSERT INTO " + table + "(uid,version_id,stage_id,name" + extra_cols + ") VALUES(?,?,9999,'x'"
                + extra_vals + ")", (uuid.uuid4().hex, flow.version), match="FOREIGN KEY constraint failed")


@pytest.mark.parametrize("table", ["gate_def", "deliverable_def", "step_template"])
def test_child_rows_cannot_attach_to_a_published_stage_through_a_draft_version_id(db, pub, table):
    """Regression guard (was HIGH). Only ``transition_def`` has a "same version as its stages" trigger. ``gate_def``, ``deliverable_def`` and
    ``step_template`` carry a redundant ``version_id`` that is only checked for being a draft, never for equalling
    ``stage_def.version_id``. Declaring a draft ``version_id`` while pointing ``stage_id`` at a stage of a PUBLISHED
    version adds a gate/deliverable/step to the published (supposedly immutable) version.

    Repro: INSERT INTO gate_def(uid,version_id,stage_id,kind,name) VALUES('u', <draft id>, <published stage>,
           'approval','x');  -> the published version's stage now has an extra gate.
    Fix: BEFORE INSERT/UPDATE triggers on each table:
         ``SELECT RAISE(ABORT,'child_version_mismatch') WHERE (SELECT version_id FROM stage_def WHERE id =
         NEW.stage_id) IS NOT NEW.version_id;`` (or drop the redundant column and derive the version via stage_def).
    """
    draft, _ = pub.next_version(publish=False)
    make = {"gate_def": gate, "deliverable_def": deliverable, "step_template": step_tpl}[table]
    before = count(db, table, "stage_id = ?", (pub.s1,))
    try:
        make(db, draft, pub.s1)
    except sqlite3.IntegrityError:
        return
    pytest.fail(f"a {table} row was attached to published stage {pub.s1} through draft version {draft} "
                f"({before} -> {count(db, table, 'stage_id = ?', (pub.s1,))} rows)")


@pytest.mark.parametrize("table", ["gate_def", "deliverable_def", "step_template"])
def test_child_rows_cannot_be_moved_onto_a_published_stage_by_update(db, pub, table):
    """Regression guard (was HIGH). Same defect through UPDATE: a draft child row re-pointed (``stage_id``) at a published version's stage
    keeps its draft ``version_id`` and passes the version-lock trigger.

    Repro: UPDATE gate_def SET stage_id = <published stage> WHERE id = <gate of a draft version>;
    Fix: see test_child_rows_cannot_attach_to_a_published_stage_through_a_draft_version_id.
    """
    draft_flow = Flow(db)
    column_sql = {
        "gate_def": "UPDATE gate_def SET stage_id=? WHERE id=?",
        "deliverable_def": "UPDATE deliverable_def SET stage_id=? WHERE id=?",
        "step_template": "UPDATE step_template SET stage_id=? WHERE id=?",
    }[table]
    row = {"gate_def": draft_flow.gate, "deliverable_def": draft_flow.deliv, "step_template": draft_flow.tpl}[table]
    must_refuse(db, column_sql, (pub.s1, row), match="immutable|mismatch",
                why=f"a draft {table} row now hangs off stage {pub.s1} of a published version")


def test_stage_cannot_be_moved_to_another_version(db, flow):
    """Regression guard (was MEDIUM). ``stage_def.version_id`` is freely updatable in a draft; transitions/gates that reference the stage keep
    their old ``version_id``, so a transition ends up connecting stages of two different versions (the very thing
    ``transition_version_mismatch`` forbids on transition writes).

    Repro: UPDATE stage_def SET version_id = <other draft> WHERE id = <stage used by a transition>;
    Fix: ``BEFORE UPDATE OF version_id ON stage_def BEGIN SELECT RAISE(ABORT,'stage_version_immutable'); END;``
    """
    other = Flow(db)
    must_refuse(db, "UPDATE stage_def SET version_id=?, stage_key='moved' WHERE id=?", (other.version, flow.s3),
                why="stage moved to another version while transitions still reference it")
    crossing = db.execute(
        "SELECT count(*) FROM transition_def t JOIN stage_def a ON a.id=t.from_stage_id "
        "JOIN stage_def b ON b.id=t.to_stage_id WHERE a.version_id <> t.version_id OR b.version_id <> t.version_id"
    ).fetchone()[0]
    assert crossing == 0


def test_published_version_uid_and_created_at_are_frozen(db, pub):
    """Regression guard (was LOW). The lifecycle trigger freezes definition/version_no/based_on/published_at of a published version but not
    ``uid`` (stable export identity) or ``created_at``; a retired version is frozen completely.

    Repro: UPDATE workflow_version SET uid='other' WHERE status='published';
    Fix: extend the ``NEW.published_at IS OLD.published_at`` conjunction with ``AND NEW.uid IS OLD.uid AND
    NEW.created_at IS OLD.created_at``.
    """
    changed = accepted_among(db, [
        ("uid", lambda: db.execute("UPDATE workflow_version SET uid='changed' WHERE id=?", (pub.version,))),
        ("created_at", lambda: db.execute("UPDATE workflow_version SET created_at='x' WHERE id=?", (pub.version,))),
    ])
    assert not changed, f"published version columns changed: {changed}"


@pytest.mark.parametrize("status", ["published", "retired"])
def test_version_cannot_be_inserted_directly_as_published_or_retired(db, status):
    """Regression guard (was MEDIUM). The lifecycle trigger is BEFORE UPDATE only. An INSERT with ``status='published'`` creates a published
    version with NO children (children of non-drafts are locked, so it can never gain a stage) that instances may
    pin; ``status='retired'`` creates a "retired" version that was never published (``published_at`` NULL).

    Repro: INSERT INTO workflow_version(uid,definition_id,version_no,status,published_at,created_at)
           VALUES('u',1,1,'published','t','t');
    Fix: ``BEFORE INSERT ON workflow_version WHEN NEW.status <> 'draft' BEGIN SELECT RAISE(ABORT,
    'version_bad_transition'); END;`` (imports insert a draft, add children, then publish).
    """
    d = definition(db)
    published_at = NOW if status == "published" else None
    must_refuse(db, "INSERT INTO workflow_version(uid,definition_id,version_no,status,published_at,created_at) "
                    "VALUES('u',?,1,?,?,?)", (d, status, published_at, NOW), why=f"version inserted as {status}")


def test_published_version_without_any_stage_cannot_be_pinned(db):
    """MEDIUM (consequence of the previous defect): an instance pinned to an empty "published" version has no
    stage to start in. Repro: see test_version_cannot_be_inserted_directly_as_published_or_retired, then insert a
    workflow_instance for that version. Fix: same trigger (versions must be published by UPDATE, after stages)."""
    d = definition(db)
    try:
        v = version(db, d, 1, status="published", published_at=NOW)
    except sqlite3.IntegrityError:
        return
    try:
        ins(db, "workflow_instance", task_id=task(db), version_id=v, started_at=NOW)
    except sqlite3.IntegrityError:
        return
    pytest.fail("an instance was pinned to a published version that has no stages at all")


def test_version_cannot_be_based_on_a_version_of_another_definition(db, flow):
    """Regression guard (was LOW). ``based_on_version_id`` has no same-definition check.

    Repro: INSERT INTO workflow_version(...,definition_id=1,version_no=2,based_on_version_id=<version of def 2>);
    Fix: BEFORE INSERT/UPDATE trigger comparing ``(SELECT definition_id FROM workflow_version WHERE id =
    NEW.based_on_version_id)`` with ``NEW.definition_id``.
    """
    flow.publish()
    foreign = Flow(db).publish().version
    must_refuse(db, "INSERT INTO workflow_version(uid,definition_id,version_no,based_on_version_id,created_at) "
                    "VALUES('u',?,2,?,?)", (flow.definition, foreign, NOW),
                why="a version based on a version of a different definition")


# ================================================================================ instances (pinning)


def test_instance_can_pin_only_a_published_version(db, flow):
    must_refuse(db, "INSERT INTO workflow_instance(uid,task_id,version_id,started_at,created_at,updated_at) "
                    "VALUES('u',?,?,?,?,?)", (task(db), flow.version, NOW, NOW, NOW), match="^version_not_published$")
    flow.publish()
    inst = flow.instance()
    assert value(db, "workflow_instance", "status", inst) == "active"
    flow.retire()
    must_refuse(db, "INSERT INTO workflow_instance(uid,task_id,version_id,started_at,created_at,updated_at) "
                    "VALUES('u',?,?,?,?,?)", (task(db), flow.version, NOW, NOW, NOW), match="^version_not_published$")
    assert value(db, "workflow_instance", "version_id", inst) == flow.version  # existing instances are untouched


def test_instance_belongs_to_exactly_one_of_task_or_project(db, pub):
    t, p = task(db), project(db)
    for tid, pid in ((None, None), (t, p)):
        must_refuse(db, "INSERT INTO workflow_instance(uid,task_id,project_id,version_id,started_at,created_at,updated_at)"
                        " VALUES(?,?,?,?,?,?,?)", (uuid.uuid4().hex, tid, pid, pub.version, NOW, NOW, NOW),
                    match="CHECK constraint failed")
    ins(db, "workflow_instance", project_id=p, version_id=pub.version, started_at=NOW)
    pub.instance(task_id=t)


def test_a_task_and_a_project_each_have_at_most_one_instance(db, pub):
    t, p = task(db), project(db)
    pub.instance(task_id=t)
    must_refuse(db, "INSERT INTO workflow_instance(uid,task_id,version_id,started_at,created_at,updated_at) "
                    "VALUES('u',?,?,?,?,?)", (t, pub.version, NOW, NOW, NOW),
                match="UNIQUE constraint failed: workflow_instance.task_id")
    ins(db, "workflow_instance", project_id=p, version_id=pub.version, started_at=NOW)
    must_refuse(db, "INSERT INTO workflow_instance(uid,project_id,version_id,started_at,created_at,updated_at) "
                    "VALUES('u',?,?,?,?,?)", (p, pub.version, NOW, NOW, NOW),
                match="UNIQUE constraint failed: workflow_instance.project_id")
    pub.instance()  # other tasks are unaffected


@pytest.mark.parametrize("status", ["active", "on_hold", "completed", "cancelled"])
def test_instance_statuses(db, pub, status):
    inst = pub.instance(status=status)
    assert value(db, "workflow_instance", "status", inst) == status


@pytest.mark.parametrize("status", ["pending", "archived", "", "Active"])
def test_unknown_instance_statuses_are_refused(db, pub, status):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        pub.instance(status=status)


def test_instance_references_are_restricted(db, pub):
    t = task(db)
    inst = pub.instance(task_id=t)
    must_refuse(db, "DELETE FROM task WHERE id=?", (t,), match="FOREIGN KEY constraint failed")
    must_refuse(db, "DELETE FROM workflow_version WHERE id=?", (pub.version,), match="^version_immutable$")
    must_refuse(db, "INSERT INTO workflow_instance(uid,task_id,version_id,started_at,created_at,updated_at) "
                    "VALUES('u',?,9999,?,?,?)", (task(db), NOW, NOW, NOW), match="FOREIGN KEY|version_not_published")
    db.execute("DELETE FROM workflow_instance WHERE id=?", (inst,))
    db.execute("DELETE FROM task WHERE id=?", (t,))


def test_changing_the_pinned_version_requires_a_matching_migration_row(db, pub):
    v2, _ = pub.next_version()
    v3, _ = pub.next_version(version_no=3)
    inst = pub.instance()
    change = "UPDATE workflow_instance SET version_id=? WHERE id=?"
    must_refuse(db, change, (v2, inst), match="^migration_required$")
    other_inst = pub.instance()
    pub.migration(other_inst, pub.version, v2)  # a migration of ANOTHER instance does not count
    must_refuse(db, change, (v2, inst), match="^migration_required$")
    pub.migration(inst, pub.version, v3)  # a row for ANOTHER target does not count either
    must_refuse(db, change, (v2, inst), match="^migration_required$")
    assert value(db, "workflow_instance", "version_id", inst) == pub.version
    pub.migration(inst, pub.version, v2)
    db.execute(change, (v2, inst))
    assert value(db, "workflow_instance", "version_id", inst) == v2
    must_refuse(db, change, (pub.version, inst), match="^migration_required$")  # moving back needs its own row
    pub.migration(inst, v2, pub.version)
    db.execute(change, (pub.version, inst))


def test_migration_target_must_still_be_published(db, pub):
    """A migration row can only name a published target (see test_migration_rows_describe_a_real_move); a target
    that is retired AFTER the row was written still cannot be pinned."""
    v2, _ = pub.next_version()
    inst = pub.instance()
    pub.migration(inst, pub.version, v2)
    db.execute("UPDATE workflow_version SET status='retired' WHERE id=?", (v2,))
    must_refuse(db, "UPDATE workflow_instance SET version_id=? WHERE id=?", (v2, inst), match="^version_not_published$")
    assert value(db, "workflow_instance", "version_id", inst) == pub.version


def test_rewriting_the_same_version_or_other_columns_needs_no_migration(db, pub):
    inst = pub.instance()
    db.execute("UPDATE workflow_instance SET version_id=version_id, status='on_hold', updated_at=? WHERE id=?",
               (LATER, inst))
    db.execute("UPDATE workflow_instance SET status='completed', ended_at=? WHERE id=?", (LATER, inst))
    assert value(db, "workflow_instance", "ended_at", inst) == LATER


def test_instance_survives_the_retirement_of_its_version(db, pub):
    inst = pub.instance()
    si = pub.stage_instance(inst)
    pub.retire()
    db.execute("UPDATE workflow_instance SET status='completed', ended_at=? WHERE id=?", (LATER, inst))
    db.execute("UPDATE stage_instance SET status='active', started_at=? WHERE id=?", (LATER, si))
    assert count(db, "stage_instance") == 1


def test_deleting_an_instance_cascades_stage_instances_but_not_history(db, pub):
    inst = pub.instance()
    si = pub.stage_instance(inst, pub.s2)  # the deliverable belongs to the 'review' stage
    ins(db, "deliverable_instance", stage_instance_id=si, deliverable_def_id=pub.deliv)
    db.execute("DELETE FROM workflow_instance WHERE id=?", (inst,))
    assert count(db, "stage_instance") == 0 and count(db, "deliverable_instance") == 0
    inst2 = pub.instance()
    si2 = pub.stage_instance(inst2)
    pub.event(inst2)
    must_refuse(db, "DELETE FROM workflow_instance WHERE id=?", (inst2,), match="FOREIGN KEY constraint failed")
    inst3 = pub.instance()
    pub.decision(pub.stage_instance(inst3))
    must_refuse(db, "DELETE FROM workflow_instance WHERE id=?", (inst3,), match="FOREIGN KEY constraint failed")
    assert count(db, "stage_instance") == 2 and si2


def test_a_recorded_migration_blocks_deleting_the_instance_and_the_versions(db, pub):
    v2, _ = pub.next_version()
    inst = pub.instance()
    pub.migration(inst, pub.version, v2)
    must_refuse(db, "DELETE FROM workflow_instance WHERE id=?", (inst,), match="FOREIGN KEY constraint failed")
    must_refuse(db, "DELETE FROM workflow_version WHERE id=?", (v2,), match="^version_immutable$")


# ====================================================================================== stage instances


def test_stage_instance_must_use_a_stage_of_the_pinned_version(db, pub):
    v2, ids2 = pub.next_version()
    inst = pub.instance()
    pub.stage_instance(inst, pub.s1)
    must_refuse(db, "INSERT INTO stage_instance(uid,instance_id,stage_def_id,stage_key,created_at,updated_at) "
                    "VALUES('u',?,?,'intake',?,?)", (inst, ids2["intake"], NOW, NOW), match="^stage_version_mismatch$")
    si = pub.stage_instance(inst, pub.s2, visit_no=1)
    must_refuse(db, "UPDATE stage_instance SET stage_def_id=? WHERE id=?", (ids2["review"], si),
                match="^stage_version_mismatch$")
    db.execute("UPDATE stage_instance SET stage_def_id=?, stage_key='done' WHERE id=?", (pub.s3, si))  # same version


def test_stage_instance_visit_numbers_are_unique_per_stage(db, pub):
    inst = pub.instance()
    pub.stage_instance(inst, pub.s1, visit_no=1)
    must_refuse(db, "INSERT INTO stage_instance(uid,instance_id,stage_def_id,stage_key,visit_no,created_at,updated_at) "
                    "VALUES('u',?,?,'intake',1,?,?)", (inst, pub.s1, NOW, NOW),
                match="UNIQUE constraint failed: stage_instance.instance_id, stage_instance.stage_key")
    pub.stage_instance(inst, pub.s1, visit_no=2)  # a rework loop visits the stage again
    for bad in (0, -1):
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            pub.stage_instance(inst, pub.s2, visit_no=bad)


def test_only_one_active_stage_per_instance(db, pub):
    inst, other = pub.instance(), pub.instance()
    first = pub.stage_instance(inst, pub.s1, status="active")
    must_refuse(db, "INSERT INTO stage_instance(uid,instance_id,stage_def_id,stage_key,status,created_at,updated_at) "
                    "VALUES('u',?,?,'review','active',?,?)", (inst, pub.s2, NOW, NOW),
                match="UNIQUE constraint failed: stage_instance.instance_id")
    second = pub.stage_instance(inst, pub.s2, status="pending")
    must_refuse(db, "UPDATE stage_instance SET status='active' WHERE id=?", (second,), match="UNIQUE constraint failed")
    pub.stage_instance(other, pub.s1, status="active")  # another instance is independent
    db.execute("UPDATE stage_instance SET status='completed', completed_at=? WHERE id=?", (LATER, first))
    db.execute("UPDATE stage_instance SET status='active' WHERE id=?", (second,))  # hand-over works
    pub.stage_instance(inst, pub.s3, status="completed")  # any number of finished stages
    pub.stage_instance(inst, pub.s1, visit_no=2, status="superseded")


@pytest.mark.parametrize("status", C.STAGE_STATUSES)
def test_every_stage_status_is_accepted(db, pub, status):
    assert pub.stage_instance(pub.instance(), pub.s1, status=status)


@pytest.mark.parametrize("status", ["done", "in_progress", "Active", ""])
def test_unknown_stage_statuses_are_refused(db, pub, status):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        pub.stage_instance(pub.instance(), pub.s1, status=status)


@pytest.mark.parametrize("column", ["planned_start", "planned_due"])
@pytest.mark.parametrize("bad", ["2026-02-30", "2026-13-01", "01/02/2026", "2026-01-01T10:00", ""])
def test_stage_instance_dates_are_real_calendar_dates(db, pub, column, bad):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        pub.stage_instance(pub.instance(), pub.s1, **{column: bad})
    pub.stage_instance(pub.instance(), pub.s1, **{column: "2028-02-29"})


def test_stage_owner_is_cleared_when_the_person_is_deleted(db, pub):
    p = person(db)
    si = pub.stage_instance(pub.instance(), pub.s1, owner_person_id=p)
    db.execute("DELETE FROM person WHERE id=?", (p,))
    assert value(db, "stage_instance", "owner_person_id", si) is None


def test_stage_definitions_in_use_cannot_be_deleted(db, pub):
    pub.stage_instance(pub.instance(), pub.s1)
    must_refuse(db, "DELETE FROM stage_def WHERE id=?", (pub.s1,), match="^version_immutable$")


def test_stage_instance_key_must_match_its_stage_definition(db, pub):
    """Regression guard (was MEDIUM). ``stage_instance.stage_key`` duplicates ``stage_def.stage_key`` (the stable key that transition events,
    reports and migrations use) without any consistency check, so an instance can claim to be in stage 'run' while
    pointing at the definition 'intake'.

    Repro: INSERT INTO stage_instance(...,stage_def_id=<'intake' stage>,stage_key='run',...);
    Fix: BEFORE INSERT/UPDATE trigger: ``SELECT RAISE(ABORT,'stage_key_mismatch') WHERE NEW.stage_key IS NOT
    (SELECT stage_key FROM stage_def WHERE id = NEW.stage_def_id)`` (or generate the column).
    """
    inst = pub.instance()
    must_refuse(db, "INSERT INTO stage_instance(uid,instance_id,stage_def_id,stage_key,created_at,updated_at) "
                    "VALUES('u',?,?,'run',?,?)", (inst, pub.s1, NOW, NOW), why="stage_key 'run' on the 'intake' stage")
    si = pub.stage_instance(inst, pub.s2)
    must_refuse(db, "UPDATE stage_instance SET stage_key='intake' WHERE id=?", (si,),
                why="stage_key rewritten to a key of another stage")


def test_stage_instance_cannot_be_moved_to_an_instance_pinned_to_another_version(db, pub):
    """Regression guard (was LOW). The same-version trigger on stage_instance fires on ``UPDATE OF stage_def_id`` only; changing
    ``instance_id`` moves the row to an instance pinned to a different version unchecked.

    Repro: UPDATE stage_instance SET instance_id = <instance on version 2> WHERE id = <stage of version 1>;
    Fix: fire the trigger on ``UPDATE OF stage_def_id, instance_id``.
    """
    v2, _ = pub.next_version()
    inst1, inst2 = pub.instance(), pub.instance(version_id=v2)
    si = pub.stage_instance(inst1, pub.s1)
    must_refuse(db, "UPDATE stage_instance SET instance_id=? WHERE id=?", (inst2, si), match="mismatch",
                why="stage of version 1 moved into an instance of version 2")


# ====================================================================================== gate decisions


@pytest.mark.parametrize("decision", ["satisfied", "approved", "rejected", "revoked"])
def test_plain_decisions_need_no_override_reason(db, pub, decision):
    si = pub.stage_instance(pub.instance())
    assert pub.decision(si, pub.gate, decision)


@pytest.mark.parametrize("decision", ["approve", "pending", "OVERRIDDEN", ""])
def test_unknown_decisions_are_refused(db, pub, decision):
    si = pub.stage_instance(pub.instance())
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        pub.decision(si, pub.gate, decision)


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_override_needs_a_non_blank_reason(db, pub, reason):
    si = pub.stage_instance(pub.instance())
    must_refuse(db, "INSERT INTO gate_decision(uid,stage_instance_id,gate_def_id,decision,decided_at,actor_label,"
                    "override_reason) VALUES(?,?,?,'overridden',?,'בודק',?)",
                (uuid.uuid4().hex, si, pub.gate_ov, NOW, reason), match="CHECK constraint failed")


def test_override_is_refused_on_a_gate_that_does_not_allow_it(db, pub):
    si = pub.stage_instance(pub.instance(), pub.s1)
    must_refuse(db, "INSERT INTO gate_decision(uid,stage_instance_id,gate_def_id,decision,decided_at,actor_label,"
                    "override_reason) VALUES(?,?,?,'overridden',?,'בודק','דחוף')",
                (uuid.uuid4().hex, si, pub.gate, NOW), match="^override_not_allowed$")
    assert count(db, "gate_decision") == 0


def test_override_is_accepted_on_a_gate_that_allows_it_and_records_actor_and_reason(db, pub):
    si = pub.stage_instance(pub.instance(), pub.s2)
    did = pub.decision(si, pub.gate_ov, "overridden", override_reason="הציוד מושבת", actor_label="מנהלת",
                       comment="אושר חריג")
    row = db.execute("SELECT * FROM gate_decision WHERE id=?", (did,)).fetchone()
    assert (row["actor_label"], row["override_reason"], row["decided_at"]) == ("מנהלת", "הציוד מושבת", NOW)


def test_gate_definitions_cannot_be_flipped_to_allow_overrides_after_publication(db, pub):
    must_refuse(db, "UPDATE gate_def SET allow_override=1 WHERE id=?", (pub.gate,), match="^version_immutable$")


def test_decision_history_keeps_every_change_of_mind(db, pub):
    si = pub.stage_instance(pub.instance(), pub.s1)
    ids = [pub.decision(si, pub.gate, d) for d in ("approved", "revoked", "rejected", "approved")]
    assert ids == sorted(ids) and count(db, "gate_decision") == 4


def test_decision_references_are_restricted(db, pub):
    si = pub.stage_instance(pub.instance(), pub.s1)
    pub.decision(si, pub.gate)
    must_refuse(db, "DELETE FROM stage_instance WHERE id=?", (si,), match="FOREIGN KEY constraint failed")
    must_refuse(db, "DELETE FROM gate_def WHERE id=?", (pub.gate,), match="^version_immutable$")
    must_refuse(db, "INSERT INTO gate_decision(uid,stage_instance_id,gate_def_id,decision,decided_at,actor_label) "
                    "VALUES('u',9999,?,'approved',?,'x')", (pub.gate, NOW), match="FOREIGN KEY constraint failed")


@pytest.mark.parametrize("target", ["gate_decision", "transition_event", "workflow_migration"])
def test_workflow_append_only_tables_refuse_update_delete_and_upsert(db, pub, target):
    inst = pub.instance()
    si = pub.stage_instance(inst, pub.s1)
    v2, _ = pub.next_version()
    pub.decision(si)
    pub.event(inst)
    pub.migration(inst, pub.version, v2)
    for sql in ("UPDATE " + target + " SET id = id", "UPDATE " + target + " SET id = id + 100",
                "DELETE FROM " + target + " WHERE id = 1", "DELETE FROM " + target):
        must_refuse(db, sql, match="^history_append_only$")
    assert count(db, target) == 1
    upserts = {
        "gate_decision": (
            "INSERT INTO gate_decision(id,uid,stage_instance_id,gate_def_id,decision,decided_at,actor_label)"
            " VALUES (1,'zz',?,?,'rejected','t','evil') ON CONFLICT(id) DO UPDATE SET actor_label='evil'",
            (si, pub.gate)),
        "transition_event": (
            "INSERT INTO transition_event(id,instance_id,kind,occurred_at,actor_label) VALUES "
            "(1,?,'cancel','t','evil') ON CONFLICT(id) DO UPDATE SET actor_label='evil'",
            (inst,)),
        "workflow_migration": (
            "INSERT INTO workflow_migration(id,instance_id,from_version_id,to_version_id,applied_at,"
            "actor_label,plan_json) VALUES (1,?,?,?,'t','evil','{}') ON CONFLICT(id) DO UPDATE SET actor_label='evil'",
            (inst, pub.version, v2)),
    }
    sql, params = upserts[target]
    must_refuse(db, sql, params, match="^history_append_only$")


# ==================================================================================== deliverable instances


def test_deliverable_instance_is_unique_per_stage_instance_and_definition(db, pub):
    si = pub.stage_instance(pub.instance(), pub.s2)
    ins(db, "deliverable_instance", stage_instance_id=si, deliverable_def_id=pub.deliv)
    must_refuse(db, "INSERT INTO deliverable_instance(uid,stage_instance_id,deliverable_def_id,created_at,updated_at) "
                    "VALUES('u',?,?,?,?)", (si, pub.deliv, NOW, NOW), match="UNIQUE constraint failed")
    si2 = pub.stage_instance(pub.instance(), pub.s2)
    ins(db, "deliverable_instance", stage_instance_id=si2, deliverable_def_id=pub.deliv)


@pytest.mark.parametrize("status", ["missing", "draft", "submitted", "accepted", "na"])
def test_deliverable_statuses(db, pub, status):
    si = pub.stage_instance(pub.instance(), pub.s2)
    did = ins(db, "deliverable_instance", stage_instance_id=si, deliverable_def_id=pub.deliv, status=status)
    assert value(db, "deliverable_instance", "status", did) == status


@pytest.mark.parametrize("status", ["done", "approved", "", "Missing"])
def test_unknown_deliverable_statuses_are_refused(db, pub, status):
    si = pub.stage_instance(pub.instance(), pub.s2)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        ins(db, "deliverable_instance", stage_instance_id=si, deliverable_def_id=pub.deliv, status=status)


@pytest.mark.parametrize("bad", ["2026-02-30", "2026-1-1", "", "2026-01-01 10:00"])
def test_deliverable_due_date_is_a_real_calendar_date(db, pub, bad):
    si = pub.stage_instance(pub.instance(), pub.s2)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        ins(db, "deliverable_instance", stage_instance_id=si, deliverable_def_id=pub.deliv, due_date=bad)


def test_deliverable_defaults_to_missing_and_owner_is_nulled_with_the_person(db, pub):
    p = person(db)
    si = pub.stage_instance(pub.instance(), pub.s2)
    did = ins(db, "deliverable_instance", stage_instance_id=si, deliverable_def_id=pub.deliv, owner_person_id=p)
    assert value(db, "deliverable_instance", "status", did) == "missing"
    db.execute("DELETE FROM person WHERE id=?", (p,))
    assert value(db, "deliverable_instance", "owner_person_id", did) is None


def test_deliverable_definition_in_use_cannot_be_deleted(db, pub):
    si = pub.stage_instance(pub.instance(), pub.s2)
    ins(db, "deliverable_instance", stage_instance_id=si, deliverable_def_id=pub.deliv)
    must_refuse(db, "DELETE FROM deliverable_def WHERE id=?", (pub.deliv,), match="^version_immutable$")


def test_gate_decision_must_reference_a_gate_of_its_stage(db, pub):
    """Regression guard (was MEDIUM). Nothing ties ``gate_decision.gate_def_id`` to the stage of ``stage_instance_id`` (or even to the same
    workflow version), so an approval can be recorded against a gate that has nothing to do with that stage; the
    override-allowed check then consults the wrong gate.

    Repro: INSERT INTO gate_decision(...,stage_instance_id=<stage 'review' instance>,gate_def_id=<gate of 'intake'>,..)
    Fix: BEFORE INSERT trigger: ``SELECT RAISE(ABORT,'gate_stage_mismatch') WHERE (SELECT stage_id FROM gate_def WHERE
    id = NEW.gate_def_id) IS NOT (SELECT stage_def_id FROM stage_instance WHERE id = NEW.stage_instance_id)``.
    """
    foreign = Flow(db).publish()
    si = pub.stage_instance(pub.instance(), pub.s2)
    for gate_id, why in ((pub.gate, "gate of stage 'intake' on a 'review' stage instance"),
                         (foreign.gate, "gate of an unrelated workflow")):
        must_refuse(db, "INSERT INTO gate_decision(uid,stage_instance_id,gate_def_id,decision,decided_at,actor_label) "
                        "VALUES(?,?,?,'approved',?,'x')", (uuid.uuid4().hex, si, gate_id, NOW), why=why)


def test_deliverable_instance_must_reference_a_deliverable_of_its_stage(db, pub):
    """Regression guard (was MEDIUM). Same missing link for ``deliverable_instance.deliverable_def_id`` vs the stage instance's stage.

    Repro: INSERT INTO deliverable_instance(...,stage_instance_id=<'intake' stage instance>,deliverable_def_id=
           <deliverable of 'review'>,...);
    Fix: BEFORE INSERT/UPDATE trigger comparing ``deliverable_def.stage_id`` with ``stage_instance.stage_def_id``.
    """
    foreign = Flow(db).publish()
    si = pub.stage_instance(pub.instance(), pub.s1)
    for deliverable_id, why in ((pub.deliv, "deliverable of 'review' on an 'intake' stage instance"),
                                (foreign.deliv, "deliverable of an unrelated workflow")):
        must_refuse(db, "INSERT INTO deliverable_instance(uid,stage_instance_id,deliverable_def_id,created_at,updated_at)"
                        " VALUES(?,?,?,?,?)", (uuid.uuid4().hex, si, deliverable_id, NOW, NOW), why=why)


@pytest.mark.parametrize("actor,reason,why", [
    ("", "הציוד מושבת", "override with an empty actor"),
    ("   ", "הציוד מושבת", "override with a blank actor"),
    ("מנהלת", "\t", "override whose reason is only a tab"),
    ("מנהלת", " ", "override whose reason is only a no-break space"),
])
def test_override_audit_trail_refuses_blank_actor_or_whitespace_reason(db, pub, actor, reason, why):
    """Regression guard (was MEDIUM). Spec 10: overrides "with actor/date/reason". ``actor_label`` is NOT NULL but may be '' and the reason
    check trims only U+0020, so an override can be recorded with nobody accountable or a reason made of a tab.

    Repro: INSERT INTO gate_decision(...,decision,actor_label,override_reason) VALUES (...,'overridden','',' x');
    Fix: ``CHECK (length(trim(actor_label)) > 0)`` on every history table and a full-whitespace trim for the reason.
    """
    si = pub.stage_instance(pub.instance(), pub.s2)
    must_refuse(db, "INSERT INTO gate_decision(uid,stage_instance_id,gate_def_id,decision,decided_at,actor_label,"
                    "override_reason) VALUES(?,?,?,'overridden',?,?,?)",
                (uuid.uuid4().hex, si, pub.gate_ov, NOW, actor, reason), why=why)


# ========================================================================= transition events, migrations


@pytest.mark.parametrize("kind", ["start", "advance", "skip", "branch", "rework", "reopen", "hold", "resume",
                                  "complete", "cancel"])
def test_every_event_kind_is_accepted(db, pub, kind):
    assert pub.event(pub.instance(), kind, from_stage_key="intake", to_stage_key="review", reason="סיבה")


@pytest.mark.parametrize("kind", ["approve", "Start", "", "archive"])
def test_unknown_event_kinds_are_refused(db, pub, kind):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        pub.event(pub.instance(), kind)


@pytest.mark.parametrize("overrides,ok", [(None, True), ('{"gates":[1]}', True), ("[]", True), ("{bad", False), ("", False)])
def test_event_overrides_must_be_valid_json(db, pub, overrides, ok):
    inst = pub.instance()
    if ok:
        pub.event(inst, "advance", overrides_json=overrides)
    else:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            pub.event(inst, "advance", overrides_json=overrides)


def test_event_requires_an_instance_and_an_actor(db, pub):
    must_refuse(db, "INSERT INTO transition_event(instance_id,kind,occurred_at,actor_label) VALUES(9999,'start',?,'x')",
                (NOW,), match="FOREIGN KEY constraint failed")
    must_refuse(db, "INSERT INTO transition_event(instance_id,kind,occurred_at) VALUES(?,'start',?)",
                (pub.instance(), NOW), match="NOT NULL constraint failed")


@pytest.mark.parametrize("plan,ok", [("{}", True), ('{"stages":{"a":"b"}}', True), ("{bad", False), ("", False)])
def test_migration_plan_must_be_valid_json(db, pub, plan, ok):
    v2, _ = pub.next_version()
    inst = pub.instance()
    if ok:
        pub.migration(inst, pub.version, v2, plan_json=plan)
    else:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            pub.migration(inst, pub.version, v2, plan_json=plan)


@pytest.mark.parametrize("which", ["instance", "from", "to"])
def test_migration_references_must_exist(db, pub, which):
    v2, _ = pub.next_version()
    inst = pub.instance()
    ids = {"instance": inst, "from": pub.version, "to": v2}
    ids[which] = 9999
    must_refuse(db, "INSERT INTO workflow_migration(instance_id,from_version_id,to_version_id,applied_at,actor_label,"
                    "plan_json) VALUES(?,?,?,?,'x','{}')", (ids["instance"], ids["from"], ids["to"], NOW),
                match="FOREIGN KEY constraint failed")


@pytest.mark.parametrize("case", ["from_is_not_the_pinned_version", "to_equals_from", "other_definition"])
def test_migration_rows_describe_a_real_move(db, pub, case):
    """Regression guard (was MEDIUM). ``workflow_migration`` only needs valid FKs and JSON. It may claim a ``from_version_id`` the instance
    is not on, a no-op ``to == from``, or a target belonging to a completely different workflow definition, and the
    instance-update guard (which only looks for *a matching row*) then lets the pin move there.

    Repro: INSERT INTO workflow_migration(instance_id,from_version_id,to_version_id,...) VALUES (1, <not v of 1>, ...)
    Fix: BEFORE INSERT trigger asserting ``from_version_id = instance.version_id``, ``to_version_id <> from_version_id``
    and equal ``workflow_version.definition_id`` for both versions.
    """
    v2, _ = pub.next_version()
    other = Flow(db).publish().version
    inst = pub.instance()
    args = {
        "from_is_not_the_pinned_version": (v2, pub.version),  # the instance is on v1, the row says it was on v2
        "to_equals_from": (pub.version, pub.version),
        "other_definition": (pub.version, other),
    }[case]
    must_refuse(db, "INSERT INTO workflow_migration(instance_id,from_version_id,to_version_id,applied_at,actor_label,"
                    "plan_json) VALUES(?,?,?,?,'x','{}')", (inst, args[0], args[1], NOW), why=case)


# ============================================================================== REPLACE cannot bypass the locks


def _replace_targets(db):
    """Per table: (sql, params, probe_sql, probe_params, expected probe value) for a REPLACE that must be refused."""
    lone = Flow(db).publish()  # published, no instance pins it, so the FK RESTRICTs cannot mask the defect
    f = Flow(db)
    solo = stage(db, f.version, "solo", position=9)  # a stage nothing else references
    f.publish()
    draft = Flow(db)
    pub = Flow(db).publish()
    inst = pub.instance()
    si = pub.stage_instance(inst, pub.s1)
    v2, _ = pub.next_version()
    gd, ev, mg = pub.decision(si), pub.event(inst), pub.migration(inst, pub.version, v2)
    return {
        "workflow_version": (
            "INSERT OR REPLACE INTO workflow_version(id,uid,definition_id,version_no,status,created_at) "
            "VALUES(?,'forged',?,1,'draft',?)", (lone.version, lone.definition, NOW),
            "SELECT status FROM workflow_version WHERE id=?", (lone.version,), "published"),
        "stage_def": (
            "INSERT OR REPLACE INTO stage_def(id,uid,version_id,stage_key,name) VALUES(?,'forged',?,'solo','x')",
            (solo, draft.version), "SELECT version_id FROM stage_def WHERE id=?", (solo,), f.version),
        "gate_decision": (
            "INSERT OR REPLACE INTO gate_decision(id,uid,stage_instance_id,gate_def_id,decision,decided_at,actor_label)"
            " VALUES(?,'forged',?,?,'rejected',?,'evil')", (gd, si, pub.gate, NOW),
            "SELECT actor_label FROM gate_decision WHERE id=?", (gd,), "בודק"),
        "transition_event": (
            "INSERT OR REPLACE INTO transition_event(id,instance_id,kind,occurred_at,actor_label) "
            "VALUES(?,?,'cancel',?,'evil')", (ev, inst, NOW),
            "SELECT actor_label FROM transition_event WHERE id=?", (ev,), "בודק"),
        "workflow_migration": (
            "INSERT OR REPLACE INTO workflow_migration(id,instance_id,from_version_id,to_version_id,applied_at,"
            "actor_label,plan_json) VALUES(?,?,?,?,?,'evil','{}')", (mg, inst, pub.version, v2, NOW),
            "SELECT actor_label FROM workflow_migration WHERE id=?", (mg,), "בודק"),
    }


@pytest.mark.parametrize("table", ["workflow_version", "stage_def", "gate_decision", "transition_event",
                                   "workflow_migration"])
def test_insert_or_replace_cannot_bypass_version_locks_and_append_only_history(db, table):
    """Regression guard (was HIGH). SQLite fires DELETE triggers for rows removed by a REPLACE conflict only when ``recursive_triggers`` is
    ON, and the application connection left it OFF (it is now ON; see tests/test_db_foundation.py). ``INSERT OR REPLACE`` therefore (a) turns a published version
    into an editable draft (cascade-deleting its stages), (b) swaps a published stage for a row of a draft version,
    and (c) rewrites gate decisions, transition events and migration rows.

    Repro: INSERT OR REPLACE INTO workflow_version(id,uid,definition_id,version_no,status,created_at)
           VALUES (<published id>,'x',<def>,1,'draft','t');
    Fix: ``PRAGMA recursive_triggers=ON`` in ``database.connection.connect()`` / ``memory_connection()`` (verified to
    make the existing DELETE triggers abort the REPLACE); add a real-workspace regression test.
    """
    sql, params, probe_sql, probe_params, expected = _replace_targets(db)[table]
    must_refuse(db, sql, params, match="immutable|append_only", why=f"INSERT OR REPLACE rewrote {table}")
    assert db.execute(probe_sql, probe_params).fetchone()[0] == expected


def test_insert_or_replace_cannot_turn_a_published_version_into_a_draft_on_a_real_workspace(bare_session):
    """Regression guard (was HIGH). The same defect on the application's own connection (file workspace opened via ``open_workspace``)."""
    conn = bare_session.conn
    conn.execute("BEGIN")
    try:
        f = Flow(conn).publish()
        must_refuse(
            conn,
            "INSERT OR REPLACE INTO workflow_version(id,uid,definition_id,version_no,status,created_at) "
            "VALUES(?,?,?,1,'draft',?)", (f.version, "forged", f.definition, NOW),
            match="immutable", why="published version replaced by an editable draft")
        assert value(conn, "workflow_version", "status", f.version) == "published"
    finally:
        conn.execute("ROLLBACK")


# ========================================================================= real workspace / scenario


def workflow_scenario(conn) -> int:
    """Compact script of legal statements and refusals for every m0003 mechanism; returns the refusals proven."""
    proven = 0

    def refuse(sql, params=(), match="."):
        nonlocal proven
        must_refuse(conn, sql, params, match=match)
        proven += 1

    f = Flow(conn, name="תהליך " + uuid.uuid4().hex[:8])
    refuse("UPDATE stage_def SET is_initial=1 WHERE id=?", (f.s2,), "UNIQUE constraint failed")
    refuse("INSERT INTO workflow_version(uid,definition_id,version_no,created_at) VALUES('x',?,2,?)",
           (f.definition, NOW), "UNIQUE constraint failed")
    refuse("INSERT INTO transition_def(uid,version_id,from_stage_id,to_stage_id,kind) VALUES('x',?,?,?,'skip')",
           (f.version, f.s1, ins(conn, "stage_def", version_id=Flow(conn).version, stage_key="zz", name="x")),
           "^transition_version_mismatch$")
    refuse("UPDATE workflow_version SET status='retired' WHERE id=?", (f.version,), "^version_bad_transition$")
    f.publish()
    refuse("INSERT INTO stage_def(uid,version_id,stage_key,name) VALUES('x',?,'late','x')", (f.version,),
           "^version_immutable$")
    refuse("DELETE FROM gate_def WHERE id=?", (f.gate,), "^version_immutable$")
    refuse("UPDATE workflow_version SET version_no=9 WHERE id=?", (f.version,), "^version_immutable$")
    refuse("DELETE FROM workflow_version WHERE id=?", (f.version,), "^version_immutable$")
    inst = f.instance()
    si = f.stage_instance(inst, f.s2)
    f.stage_instance(inst, f.s1, status="active")
    refuse("UPDATE stage_instance SET status='active' WHERE id=?", (si,), "UNIQUE constraint failed")
    refuse("INSERT INTO stage_instance(uid,instance_id,stage_def_id,stage_key,visit_no,status,created_at,updated_at) "
           "VALUES('x',?,?,'done',2,'active',?,?)", (inst, f.s3, NOW, NOW), "UNIQUE constraint failed")
    refuse("INSERT INTO gate_decision(uid,stage_instance_id,gate_def_id,decision,decided_at,actor_label,override_reason)"
           " VALUES('x',?,?,'overridden',?,'a','r')", (si, f.gate, NOW), "^override_not_allowed$")
    did = f.decision(si, f.gate_ov, "overridden", override_reason="סיבה")
    refuse("UPDATE gate_decision SET comment='x' WHERE id=?", (did,), "^history_append_only$")
    ev = f.event(inst)
    refuse("DELETE FROM transition_event WHERE id=?", (ev,), "^history_append_only$")
    v2, _ = f.next_version()
    refuse("UPDATE workflow_instance SET version_id=? WHERE id=?", (v2, inst), "^migration_required$")
    f.migration(inst, f.version, v2)
    refuse("UPDATE workflow_migration SET plan_json='{}' ", match="^history_append_only$")
    conn.execute("UPDATE workflow_instance SET version_id=? WHERE id=?", (v2, inst))
    refuse("INSERT INTO workflow_instance(uid,task_id,version_id,started_at,created_at,updated_at) VALUES('x',?,?,?,?,?)",
           (ins(conn, "task", title="t"), Flow(conn).version, NOW, NOW, NOW), "^version_not_published$")
    return proven


def test_workflow_scenario_on_memory_connection(db):
    assert workflow_scenario(db) >= 14


def test_seeded_workspace_workflows_satisfy_the_engine_invariants(session):
    """Holds for whatever workflows the seed ships (vacuous while the seed is a no-op)."""
    conn = session.conn
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    for row in conn.execute("SELECT id FROM workflow_version WHERE status <> 'draft'"):
        stages = count(conn, "stage_def", "version_id = ?", (row["id"],))
        initial = count(conn, "stage_def", "version_id = ? AND is_initial = 1", (row["id"],))
        assert stages >= 1 and initial == 1, f"published version {row['id']}: {stages} stages, {initial} initial"
    for row in conn.execute("SELECT version_id, id FROM gate_def g WHERE version_id <> "
                            "(SELECT version_id FROM stage_def WHERE id = g.stage_id)"):
        pytest.fail(f"seeded gate {row['id']} is attached to a stage of another version")
    assert count(conn, "workflow_definition", "name_norm IS NULL OR name_norm = ''") == 0
