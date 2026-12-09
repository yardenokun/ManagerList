"""Attack B on the schema hardening: collateral damage.

The hardening (recursive_triggers, REPLACE guards, version-lock merge, blank/key/timestamp/JSON/finite CHECKs,
entity-must-exist and has_history triggers, ON DELETE RESTRICT on work_type_id, ``migrate(finalize=)``, collision-free
backup names, strict ``check_date``) is only worth having if every LEGAL operation still works. This file never
asks whether the schema refuses enough (``tests/test_db_foundation.py`` does that); it asks whether it refuses too
much, or got slower, or changed the behaviour of something that is not an integrity rule:

* realistic flows through the REAL services (people, classification, work types with fields/choices/values,
  workflow definitions: draft -> publish -> clone -> edit -> retire -> duplicate -> export/import, deadline policies,
  histories written through ``store``),
* the workflow engine's lifecycle in plain SQL (instantiate, advance, gates, override, rework, hold, migrate),
* the v1 and v2 -> latest migration of workspaces that hold data, with a realistic seed run by ``finalize``,
* read-only open (zero writes), backup / restore / duplicate / snapshot import of a populated workspace,
* three workspaces in a row, schema fingerprint stability (also across interpreter hash seeds),
* cost of every new trigger: constant VM work per statement however many rows exist, linear scaling at 20000 rows,
* ON DELETE RESTRICT versus archive flows, deletion flows that must stay possible,
* services never leaking a raw ``sqlite3.IntegrityError`` for odd-but-storable text.

A failing test here is a proven regression of a legal operation. Tests named ``test_REGRESSION_*`` that pass are the
proof that the operation survived.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import types
import uuid
from pathlib import Path

import pytest
from helpers_workflow import build_experiments, build_lifecycle, stage_by_key
from helpers_worktypes import unique

from researchmanager.core import classification as cl
from researchmanager.core import deadlines as dl
from researchmanager.core import people
from researchmanager.core import seed as seed_module
from researchmanager.core import store
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_io as wio
from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.database import migrate as mig
from researchmanager.database.connection import connect, memory_connection, rm_norm, tx
from researchmanager.database.migrations import m0001_core, m0002_work
from researchmanager.errors import RMError, ValidationError
from researchmanager.services import backup as bk

ROOT = Path(__file__).resolve().parent.parent
NOW = "2026-03-01T08:00:00.000000Z"
LATER = "2026-03-02T09:30:00.000000Z"
REAL = list(mig.MIGRATIONS)

# ============================================================================================ raw helpers

_COLS: dict[str, tuple[str, ...]] = {}


def cols(conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
    key = f"{id(conn)}:{table}"
    got = _COLS.get(key)
    if got is None:
        got = tuple(r[1] for r in conn.execute("SELECT * FROM pragma_table_info(?)", (table,)))
        _COLS[key] = got
    return got


def raw(conn: sqlite3.Connection, table: str, **values: object) -> int:
    """Parameterized INSERT filling uid / timestamps / *_norm like the services do."""
    have = cols(conn, table)
    data = dict(values)
    if "uid" in have:
        data.setdefault("uid", uuid.uuid4().hex)
    for stamp in ("created_at", "updated_at"):
        if stamp in have:
            data.setdefault(stamp, NOW)
    for source, target in (("name", "name_norm"), ("title", "title_norm"), ("display_name", "name_norm")):
        if target in have and source in data:
            data.setdefault(target, rm_norm(str(data[source])))
    names = list(data)
    sql = "INSERT INTO " + table + " (" + ", ".join(names) + ") VALUES (" + ", ".join("?" for _ in names) + ")"
    return int(conn.execute(sql, list(data.values())).lastrowid or 0)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def listing(folder: Path) -> list[str]:
    return sorted(os.listdir(folder))


def user_tables(conn: sqlite3.Connection) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
        )
    ]


def snapshot(source) -> dict[str, list[tuple]]:
    """Every row of every table (order independent). ``source`` is a path or an open connection."""
    owns = not isinstance(source, sqlite3.Connection)
    conn = connect(source, "ro") if owns else source
    try:
        return {
            t: sorted((tuple(r) for r in conn.execute("SELECT * FROM " + t)), key=repr) for t in user_tables(conn)
        }
    finally:
        if owns:
            conn.close()


def count(conn: sqlite3.Connection, table: str) -> int:
    assert table in user_tables(conn), table
    return int(conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0])  # noqa: S608 (checked above)


def objects(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        kind: conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = ?", (kind,)).fetchone()[0]
        for kind in ("table", "index", "trigger")
    }


@pytest.fixture(autouse=True)
def _fingerprint_cache():
    mig.expected_fingerprint.cache_clear()
    yield
    mig.expected_fingerprint.cache_clear()


def _swap_migrations(monkeypatch, modules) -> None:
    monkeypatch.setattr(mig, "MIGRATIONS", list(modules))
    mig.expected_fingerprint.cache_clear()


# ============================================================================================ a populated workspace


def populate(session) -> types.SimpleNamespace:
    """A workspace that looks used: built ONLY through the public services (plus ``store`` for tasks/projects and
    the histories, which have no service yet). Everything a later phase will meet is present: Hebrew and
    URI-hostile text, nested subjects/projects, every custom field type, choices, values on tasks and projects,
    two published workflows (one with a retired predecessor), comments, histories, deadline policies, audit rows."""
    s = session
    w = types.SimpleNamespace()

    # people
    w.dana = people.create_person(
        s, "ד\"ר דנה כהן", email="dana@example.org", phone="050-1234567", department="כימיה", role_title="חוקרת ראשית",
        notes="הערה עם תווים # % & ; = +", notify={"channels": {"email": True}},
    )
    w.avi = people.create_person(s, "אבי לוי", department="פיזיקה")
    w.noa = people.create_person(s, "נועה ברק")
    people.set_notification_prefs(s, w.avi, {"events": {"weekly_summary": True}})
    w.retired_person = people.create_person(s, "יוסי ישן")
    people.archive_person(s, w.retired_person)

    # classification
    w.cat = cl.create_category(s, "מחקר ופיתוח", color="#2255aa")
    w.cat2 = cl.create_category(s, "רכש")
    w.tag = cl.create_tag(s, "דחוף")
    w.subject = cl.create_subject(s, "כימיה אנליטית")
    w.subject_child = cl.create_subject(s, "כרומטוגרפיה", parent_id=w.subject)
    w.prio = cl.create_priority(s, "גבוהה", color="#cc0000")
    w.prio2 = cl.create_priority(s, "רגילה")
    w.status = cl.create_status_label(s, "בעבודה", "in_progress")
    w.status2 = cl.create_status_label(s, "ממתין לספק", "waiting")

    # a work type with every field type
    w.type = wt.create_work_type(s, "ניהול ניסויים (בדיקה)", applies_task=True, applies_project=True,
                                 default_category_id=w.cat, color="#118844", icon="flask")
    w.f = {}
    for data_type, label in (
        ("text", "מזהה ניסוי"), ("longtext", "שאלת מחקר"), ("number", "חזרות"), ("date", "תאריך הרצה"),
        ("bool", "אושר"), ("choice", "סטטוס ניסוי"), ("multichoice", "ציוד"), ("person", "מפעיל"),
    ):
        kwargs = {"unit": "יח'"} if data_type == "number" else {}
        if data_type == "number":
            kwargs["rules"] = {"min": 0, "max": 1000}
        w.f[data_type] = wt.create_field(s, w.type, label, data_type, **kwargs)
    w.choices = [wt.add_choice(s, w.f["choice"], label) for label in ("טרם הותחל", "רץ", "כשל")]
    w.equipment = [wt.add_choice(s, w.f["multichoice"], label) for label in ("מיקרוסקופ", "ספקטרומטר", "צנטריפוגה")]

    # projects / tasks
    w.project = store.insert(
        s, "project", store.add_norm({"name": "פרויקט־על", "work_type_id": w.type, "category_id": w.cat,
                                      "current_due": "2026-06-30", "baseline_due": "2026-06-30"}), kind="project")
    w.subproject = store.insert(
        s, "project", store.add_norm({"name": "תת־פרויקט", "parent_id": w.project, "subject_id": w.subject_child}),
        kind="project")
    w.task = store.insert(
        s, "task",
        {"title": "ריצת ניסוי 1", "title_norm": store.norm("ריצת ניסוי 1"), "project_id": w.subproject,
         "work_type_id": w.type, "category_id": w.cat, "priority_id": w.prio, "status_label_id": w.status,
         "state": "in_progress", "planned_start": "2026-03-01", "current_due": "2026-03-20",
         "baseline_due": "2026-03-20", "estimated_effort_h": 12.5, "progress_mode": "equal_steps"},
        kind="task")
    w.task2 = store.insert(s, "task", {"title": "משימה בלי פרויקט", "title_norm": store.norm("משימה בלי פרויקט")},
                           kind="task")
    for i, name in enumerate(("הכנת דוגמאות", "הרצה", "ניתוח")):
        store.insert(s, "step", {"task_id": w.task, "name": name, "position": i + 1,
                                 "state": "done" if i == 0 else "open", "fraction": 1.0 if i == 0 else 0.0,
                                 "weight": 1.0 + i}, kind="step")
    s.conn.execute("INSERT INTO task_member(task_id, person_id, role, created_at) VALUES (?,?,?,?)",
                   (w.task, w.dana, "owner", NOW))
    s.conn.execute("INSERT INTO task_member(task_id, person_id, role, created_at) VALUES (?,?,?,?)",
                   (w.task, w.avi, "collaborator", NOW))
    s.conn.execute("INSERT INTO project_member(project_id, person_id, role, created_at) VALUES (?,?,?,?)",
                   (w.project, w.dana, "leader", NOW))
    s.conn.execute("INSERT INTO task_tag(task_id, tag_id) VALUES (?,?)", (w.task, w.tag))
    s.conn.execute("INSERT INTO task_dependency(predecessor_id, successor_id) VALUES (?,?)", (w.task, w.task2))

    wt.set_values(s, "task", w.task, {
        w.f["text"]: "EXP-001", w.f["longtext"]: "האם הריכוז משפיע על התגובה?\nשורה שנייה", w.f["number"]: 3,
        w.f["date"]: "2026-03-05", w.f["bool"]: True, w.f["choice"]: w.choices[1],
        w.f["multichoice"]: [w.equipment[0], w.equipment[2]], w.f["person"]: w.dana,
    })
    wt.set_values(s, "project", w.project, {w.f["text"]: "PRJ-1", w.f["choice"]: w.choices[0]})

    # comments and histories (no services yet: through ``store`` like the later phase will)
    store.insert(s, "comment", {"entity_kind": "task", "entity_id": w.task, "author_label": "בודק",
                                "body": "התחלנו"}, kind="comment")
    store.insert(s, "progress_history", {"entity_kind": "task", "entity_id": w.task, "occurred_at": NOW,
                                         "percent": 33.3, "numerator": 1, "denominator": 3,
                                         "basis": "equal_steps"}, kind="progress_history")
    store.insert(s, "deadline_history", {"entity_kind": "task", "entity_id": w.task, "occurred_at": NOW,
                                         "field": "current_due", "old_value": None, "new_value": "2026-03-20",
                                         "actor_label": s.actor}, kind="deadline_history")

    # deadline policies at every scope
    dl.set_policy(s, "workspace", None, 5, 7)
    dl.set_policy(s, "work_type", w.type, 2, 2)
    dl.set_policy(s, "project", w.project, 1, 1, True)
    dl.set_policy(s, "task", w.task, 4, 4)

    # workflows: one published with a retired predecessor, one experiments template
    w.exp = build_experiments(s, "ניסוי בדיקה", publish=True)
    draft = wd.ensure_draft(s, w.exp.definition_id)
    wd.add_step_template(s, stage_by_key(s.conn, draft, "goal"), "סקירת ספרות", weight=3.0)
    wd.publish_draft(s, w.exp.definition_id)  # v2 published, v1 retired
    w.life = build_lifecycle(s, "מחזור בדיקה", publish=True)
    wt.set_default_workflow(s, w.type, w.exp.definition_id)
    return w


@pytest.fixture
def populated(session):
    return session, populate(session)


# ============================================================================================ service flows


def test_REGRESSION_people_lifecycle_through_the_service(session):
    s = session
    a = people.create_person(s, "  דנה   לוי  ", email="d@example.org", department="כימיה", notify={"channels": {"email": True}})
    b = people.create_person(s, "דנה לוי", email="other@example.org", department="פיזיקה")  # same name, other dept
    assert a != b
    with pytest.raises(ValidationError) as dup:
        people.create_person(s, "דנה לוי", email="d@example.org", department="כימיה")
    assert dup.value.code == "duplicate_name"
    assert people.update_person(s, a, {"notes": "עודכן", "phone": "03-1234567"})
    prefs = people.set_notification_prefs(s, a, {"events": {"weekly_summary": True}})
    assert prefs["events"]["weekly_summary"] is True
    assert json.loads(people.get_person(s.conn, a)["notify_json"])["events"]["weekly_summary"] is True
    people.archive_person(s, a)
    assert people.get_person(s.conn, a)["archived_at"] is not None
    people.restore_person(s, a)
    assert people.get_person(s.conn, a)["archived_at"] is None
    # delete: unreferenced works, referenced is refused as in_use (RESTRICT must not leak as an IntegrityError)
    task = store.insert(s, "task", {"title": "t", "title_norm": "t"}, kind="task")
    s.conn.execute("INSERT INTO task_member(task_id, person_id, role, created_at) VALUES (?,?,?,?)", (task, a, "owner", NOW))
    with pytest.raises(ValidationError) as in_use:
        people.delete_person(s, a)
    assert in_use.value.code == "in_use"
    people.delete_person(s, b)
    assert people.get_person(s.conn, b) is None
    assert len(people.list_people(s.conn)) >= 1


def test_REGRESSION_classification_lifecycle_through_the_service(session):
    s = session
    cat = cl.create_category(s, unique("קטגוריה"))
    cat2 = cl.create_category(s, unique("קטגוריה"))
    cl.update_category(s, cat, {"color": "#112233"})
    cl.reorder_categories(s, [cat2, cat, *[r["id"] for r in cl.list_categories(s.conn) if r["id"] not in (cat, cat2)]])
    root = cl.create_subject(s, unique("נושא"))
    child = cl.create_subject(s, unique("תת־נושא"), parent_id=root)
    grand = cl.create_subject(s, unique("תת־תת"), parent_id=child)
    with pytest.raises(ValidationError) as cyc:
        cl.reparent_subject(s, root, grand)
    assert cyc.value.code == "cycle"
    assert cl.reparent_subject(s, grand, root)  # a legal move
    assert cl.subject_depth(s.conn, grand) == cl.subject_depth(s.conn, child)
    prio = cl.create_priority(s, unique("עדיפות"), rank=1)
    label = cl.create_status_label(s, unique("סטטוס"), "blocked")
    spare = cl.create_status_label(s, unique("סטטוס"), "blocked")  # the default of a state cannot be archived
    cl.set_default_status_label(s, label)
    tag = cl.create_tag(s, unique("תגית"))
    task = store.insert(s, "task", {"title": "t", "title_norm": "t", "category_id": cat, "priority_id": prio,
                                    "status_label_id": label, "subject_id": child}, kind="task")
    for archive, restore, row_id in (
        (cl.archive_category, cl.restore_category, cat), (cl.archive_priority, cl.restore_priority, prio),
        (cl.archive_status_label, cl.restore_status_label, spare), (cl.archive_tag, cl.restore_tag, tag),
    ):
        archive(s, row_id)
        restore(s, row_id)
    cl.archive_subject(s, child)
    cl.restore_subject(s, child)
    row = s.conn.execute("SELECT category_id, priority_id, status_label_id, subject_id FROM task WHERE id = ?", (task,)).fetchone()
    assert tuple(row) == (cat, prio, label, child), "archive/restore must never detach the work from its labels"


def test_REGRESSION_work_types_with_fields_choices_and_values(populated):
    s, w = populated
    conn = s.conn
    got = wt.get_values(conn, "task", w.task)
    assert got[w.f["text"]] == "EXP-001" and got[w.f["bool"]] is True and got[w.f["number"]] == 3
    assert sorted(got[w.f["multichoice"]]) == sorted([w.equipment[0], w.equipment[2]])
    # clear and re-set every kind of value (UPDATE / DELETE / INSERT paths of the value triggers)
    wt.set_values(s, "task", w.task, {w.f["text"]: None, w.f["multichoice"]: [], w.f["choice"]: w.choices[2],
                                      w.f["number"]: 7.5, w.f["longtext"]: "  \n  "})
    got = wt.get_values(conn, "task", w.task)
    assert w.f["text"] not in got and w.f["multichoice"] not in got and w.f["longtext"] not in got
    assert got[w.f["choice"]] == w.choices[2] and got[w.f["number"]] == 7.5
    # edit metadata of live fields/choices (immutability triggers must not touch label/colour/position/archive)
    wt.update_field(s, w.f["text"], label="מזהה ניסוי (חדש)", help_text="עזרה", required=True)
    wt.rename_choice(s, w.choices[1], "רץ בהצלחה")
    wt.recolor_choice(s, w.choices[1], "#00aa00")
    wt.reorder_choices(s, w.f["choice"], [w.choices[2], w.choices[1], w.choices[0]])
    wt.reorder_fields(s, w.type, list(reversed([f.id for f in wt.describe_fields(conn, w.type)])))
    wt.archive_choice(s, w.choices[0])
    wt.restore_choice(s, w.choices[0])
    wt.archive_field(s, w.f["bool"])
    wt.restore_field(s, w.f["bool"])
    # duplicate: copies live fields and choices, keys survive
    dup = wt.duplicate_work_type(s, w.type)
    assert [f.key for f in wt.describe_fields(conn, dup)] == [f.key for f in wt.describe_fields(conn, w.type)]
    dup_choice_field = next(f for f in wt.describe_fields(conn, dup) if f.data_type == "choice")
    assert [c.label for c in dup_choice_field.choices] == ["כשל", "רץ בהצלחה", "טרם הותחל"]
    # archive the type that tasks use: tasks keep it, restore works, required fields are reported
    wt.archive_work_type(s, w.type)
    assert conn.execute("SELECT work_type_id FROM task WHERE id = ?", (w.task,)).fetchone()[0] == w.type
    wt.restore_work_type(s, w.type)
    assert wt.missing_required(conn, "task", w.task) is not None
    wt.apply_defaults(s, "task", w.task2)


def test_REGRESSION_workflow_definitions_draft_publish_clone_retire_duplicate_export_import(populated):
    s, w = populated
    conn = s.conn
    exp = w.exp
    versions = [(r["version_no"], r["status"]) for r in
                conn.execute("SELECT version_no, status FROM workflow_version WHERE definition_id = ? ORDER BY version_no",
                             (exp.definition_id,))]
    assert versions == [(1, "retired"), (2, "published")]
    # open a new draft = clone of the published version, edit every child kind, publish again
    draft = wd.ensure_draft(s, exp.definition_id)
    assert draft not in (exp.version_id,)
    clone_counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t} WHERE version_id = ?", (draft,)).fetchone()[0]
                    for t in ("stage_def", "transition_def", "gate_def", "deliverable_def", "step_template")}
    assert all(clone_counts.values()), clone_counts
    new_stage = wd.add_stage(s, draft, "בקרת איכות", stage_key="qa", duration_days=2)
    gate = wd.add_gate(s, new_stage, "אישור איכות", kind="approval", allow_override=True)
    deliverable = wd.add_deliverable(s, new_stage, "דוח איכות")
    step = wd.add_step_template(s, new_stage, "בדיקה ידנית", weight=1e20)  # the service accepts the finite float range
    wd.update_stage(s, new_stage, description="תיאור", owner_label="אחראי איכות")
    wd.update_gate(s, gate, approver_label="ראש המעבדה")
    wd.update_deliverable(s, deliverable, required=False)
    wd.update_step_template(s, step, weight=2.5)
    wd.move_step_template(s, step, 1)
    wd.move_gate(s, gate, 1)
    wd.move_deliverable(s, deliverable, 1)
    wd.move_stage(s, new_stage, 2)
    summ = stage_by_key(conn, draft, "summarize")
    t_id = wd.add_transition(s, summ, new_stage, "reopen", requires_reason=True)
    wd.update_transition(s, t_id, label="חזרה לבקרה")
    wd.move_transition(s, t_id, 1)
    wd.remove_transition(s, t_id)
    wd.remove_step_template(s, step)
    wd.remove_deliverable(s, deliverable)
    wd.remove_gate(s, gate)
    wd.remove_stage(s, new_stage)
    wd.set_draft_notes(s, draft, "הערות לגרסה")
    wd.discard_draft(s, exp.definition_id)
    assert conn.execute("SELECT COUNT(*) FROM workflow_version WHERE id = ?", (draft,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM stage_def WHERE version_id = ?", (draft,)).fetchone()[0] == 0
    # and again: open, change, publish => v3 published, v2 retired
    draft = wd.ensure_draft(s, exp.definition_id)
    wd.update_stage(s, stage_by_key(conn, draft, "goal"), description="עודכן")
    wd.publish_draft(s, exp.definition_id, notes="גרסה 3")
    assert [r[0] for r in conn.execute("SELECT status FROM workflow_version WHERE definition_id = ? ORDER BY version_no",
                                       (exp.definition_id,))] == ["retired", "retired", "published"]
    # duplicate, rename, archive, restore
    copy = wd.duplicate_definition(s, exp.definition_id, "עותק של ניסוי")
    wd.rename_definition(s, copy, "עותק אחר")
    wd.archive_definition(s, copy)
    wd.restore_definition(s, copy)
    # export -> import round trip yields an identical document
    data = wio.export_definition(conn, exp.definition_id)
    text = wio.dump_yaml(data)
    imported = wio.import_definition(s, wio.load_yaml(text), name="ייבוא בדיקה", on_duplicate="suffix",
                                     require_publishable=False)
    assert wio.export_definition(conn, imported.definition_id)["name"] == "ייבוא בדיקה"
    wd.publish_draft(s, imported.definition_id)
    again = wio.export_definition(conn, imported.definition_id)
    assert again["stages"] == data["stages"] and again["transitions"] == data["transitions"]


def test_REGRESSION_deadline_policies_at_every_scope_including_orphans(populated):
    s, w = populated
    conn = s.conn
    assert dl.get_policy(conn, "workspace").policy.approaching_days == 5
    assert dl.get_policy(conn, "work_type", w.type).policy.extended_days == 2
    dl.set_policy(s, "task", w.task, 6, 6)  # upsert/replace
    assert dl.get_policy(conn, "task", w.task).policy.approaching_days == 6
    eff = dl.effective_policy(conn, task_id=w.task)
    assert eff.policy.approaching_days == 6
    assert dl.clear_policy(s, "task", w.task) is True and dl.clear_policy(s, "task", w.task) is False
    # a policy for an item that never existed is legal (the hardening must not have added an existence check)
    conn.execute("INSERT INTO deadline_policy(scope, scope_id, created_at, updated_at) VALUES ('task', 987654, ?, ?)", (NOW, NOW))
    assert len(dl.find_orphan_policies(conn)) == 1
    assert dl.purge_orphan_policies(s) == 1
    assert dl.find_orphan_policies(conn) == []


def test_REGRESSION_histories_comments_and_audit_are_written_through_store(populated):
    s, w = populated
    conn = s.conn
    for i in range(5):
        store.insert(s, "progress_history", {"entity_kind": "project", "entity_id": w.project,
                                             "occurred_at": f"2026-03-0{i + 1}T10:00:00.000000Z",
                                             "percent": 10.0 * i, "numerator": i, "denominator": 10}, kind="progress_history")
    store.insert(s, "progress_history", {"entity_kind": "project", "entity_id": w.project,
                                         "occurred_at": store.now(), "percent": None, "numerator": 0,
                                         "denominator": 0}, kind="progress_history")  # "not applicable": empty project
    for field in store_fields():
        store.insert(s, "deadline_history", {"entity_kind": "task", "entity_id": w.task2, "occurred_at": store.now(),
                                             "field": field, "old_value": "2026-01-01", "new_value": "2026-02-01",
                                             "actor_label": s.actor, "reason": "שינוי היקף"}, kind="deadline_history")
    cid = store.insert(s, "comment", {"entity_kind": "project", "entity_id": w.project, "author_label": s.actor,
                                      "body": "הערה על הפרויקט"}, kind="comment")
    store.update(s, "comment", cid, {"body": "הערה ערוכה", "edited_at": store.now()}, kind="comment")
    assert count(conn, "audit_log") > 20
    # history is append-only for the application too
    with pytest.raises(sqlite3.IntegrityError, match="history_append_only"):
        conn.execute("UPDATE progress_history SET percent = 1")
    # the audit rows the services wrote carry real timestamps in the canonical shape
    assert all(r[0].endswith("Z") for r in conn.execute("SELECT occurred_at FROM audit_log"))


def store_fields() -> tuple[str, ...]:
    from researchmanager.core.constants import DATE_FIELDS

    return DATE_FIELDS


# ============================================================================================ engine lifecycle (SQL)


def _stage_instance(conn, instance_id, version_id, key, *, visit=1, status="active", **extra) -> int:
    return raw(conn, "stage_instance", instance_id=instance_id, stage_def_id=stage_by_key(conn, version_id, key),
               stage_key=key, visit_no=visit, status=status, **extra)


def _event(conn, instance_id, kind, frm, to, at=NOW, **extra) -> int:
    return raw(conn, "transition_event", instance_id=instance_id, from_stage_key=frm, to_stage_key=to, kind=kind,
               occurred_at=at, actor_label="בודק", **extra)


def test_REGRESSION_the_workflow_engine_can_run_an_instance_from_start_to_finish_and_migrate_it(bare_session):
    """Everything a later engine must be able to write, in the order it will write it: instantiate a published
    version (stage instances, steps from templates, deliverables), advance, gate decisions (satisfied / approved /
    revoked / overridden), rework loop (second visit), hold/resume, publish a newer version and migrate the running
    instance to it (migration row, re-pin, new stage instance, history of the old stages kept), then complete."""
    s = bare_session
    conn = s.conn
    exp = build_experiments(s, "ניסוי מנוע", publish=True)
    v1 = exp.version_id
    task = store.insert(s, "task", {"title": "ניסוי חי", "title_norm": "ניסוי חי"}, kind="task")
    with tx(conn):
        inst = raw(conn, "workflow_instance", task_id=task, version_id=v1, started_at=NOW)
        si_goal = _stage_instance(conn, inst, v1, "goal", started_at=NOW)
        _event(conn, inst, "start", None, "goal")
        for tpl in conn.execute("SELECT name, weight FROM step_template WHERE stage_id = ? ORDER BY position, id",
                                (stage_by_key(conn, v1, "goal"),)).fetchall():
            raw(conn, "step", task_id=task, name=tpl["name"], weight=tpl["weight"], stage_key="goal")

    def advance(frm_si, frm, to, *, kind="advance", visit=1):
        conn.execute("UPDATE stage_instance SET status = 'completed', completed_at = ?, updated_at = ? WHERE id = ?",
                     (LATER, LATER, frm_si))
        new = _stage_instance(conn, inst, conn.execute("SELECT version_id FROM workflow_instance WHERE id = ?", (inst,)).fetchone()[0],
                              to, visit=visit, started_at=LATER)
        _event(conn, inst, kind, frm, to, LATER)
        return new

    with tx(conn):
        si_design = advance(si_goal, "goal", "design")
        si_exec = advance(si_design, "design", "execute", kind="skip")
        for dl_row in conn.execute("SELECT id FROM deliverable_def WHERE stage_id = ?", (stage_by_key(conn, v1, "execute"),)):
            di = raw(conn, "deliverable_instance", stage_instance_id=si_exec, deliverable_def_id=dl_row["id"])
            for status in ("draft", "submitted", "accepted"):
                conn.execute("UPDATE deliverable_instance SET status = ?, updated_at = ? WHERE id = ?", (status, LATER, di))
        gate = conn.execute("SELECT id FROM gate_def WHERE stage_id = ?", (stage_by_key(conn, v1, "execute"),)).fetchone()[0]
        raw(conn, "gate_decision", stage_instance_id=si_exec, gate_def_id=gate, decision="satisfied", decided_at=LATER,
            actor_label="בודק", comment="כל הנתונים נשמרו")
        si_analyze = advance(si_exec, "execute", "analyze")
        si_verify = advance(si_analyze, "analyze", "verify")
        approval = conn.execute("SELECT id FROM gate_def WHERE stage_id = ?", (stage_by_key(conn, v1, "verify"),)).fetchone()[0]
        raw(conn, "gate_decision", stage_instance_id=si_verify, gate_def_id=approval, decision="rejected", decided_at=LATER,
            actor_label="בודק", comment="נדרשת הרצה חוזרת")
        # rework: back to execute (second visit), the first visit stays as history
        conn.execute("UPDATE stage_instance SET status = 'returned', completed_at = ? WHERE id = ?", (LATER, si_verify))
        si_exec2 = _stage_instance(conn, inst, v1, "execute", visit=2, started_at=LATER)
        _event(conn, inst, "rework", "verify", "execute", LATER, reason="הרצה חוזרת")
        conn.execute("UPDATE workflow_instance SET status = 'on_hold', updated_at = ? WHERE id = ?", (LATER, inst))
        _event(conn, inst, "hold", None, None, LATER, reason="ציוד בתיקון")
        conn.execute("UPDATE workflow_instance SET status = 'active', updated_at = ? WHERE id = ?", (LATER, inst))
        _event(conn, inst, "resume", None, None, LATER)
        # an override on a gate that allows it
        prep_gate = conn.execute("SELECT id FROM gate_def WHERE allow_override = 1 LIMIT 1").fetchone()[0]
        prep_stage = conn.execute("SELECT stage_id FROM gate_def WHERE id = ?", (prep_gate,)).fetchone()[0]
        prep_si = raw(conn, "stage_instance", instance_id=inst, stage_def_id=prep_stage,
                      stage_key=conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (prep_stage,)).fetchone()[0],
                      visit_no=1, status="skipped")
        raw(conn, "gate_decision", stage_instance_id=prep_si, gate_def_id=prep_gate, decision="overridden",
            decided_at=LATER, actor_label="ראש המעבדה", override_reason="דחיפות")
        raw(conn, "gate_decision", stage_instance_id=prep_si, gate_def_id=prep_gate, decision="revoked",
            decided_at=LATER, actor_label="ראש המעבדה")

    # a newer version is published; the running instance keeps its pinned (now retired) version
    draft = wd.ensure_draft(s, exp.definition_id)
    wd.update_stage(s, stage_by_key(conn, draft, "execute"), description="תיאור חדש")
    new_tpl = wd.add_step_template(s, stage_by_key(conn, draft, "execute"), "בדיקת מכשור", weight=1.5)
    v2 = wd.publish_draft(s, exp.definition_id)
    assert conn.execute("SELECT status FROM workflow_version WHERE id = ?", (v1,)).fetchone()[0] == "retired"
    assert conn.execute("SELECT version_id FROM workflow_instance WHERE id = ?", (inst,)).fetchone()[0] == v1
    # history of the retired version can still grow while the instance has not moved
    conn.execute("UPDATE stage_instance SET notes = 'הערה' WHERE id = ?", (si_exec2,))
    raw(conn, "gate_decision", stage_instance_id=si_exec, gate_def_id=gate, decision="revoked", decided_at=LATER,
        actor_label="בודק")

    # explicit migration: record it, re-pin, supersede the active stage instance and continue in v2
    with tx(conn):
        raw(conn, "workflow_migration", instance_id=inst, from_version_id=v1, to_version_id=v2, applied_at=LATER,
            actor_label="בודק", plan_json=json.dumps({"stages": {"execute": "execute"}, "new_steps": [new_tpl]}))
        conn.execute("UPDATE workflow_instance SET version_id = ?, updated_at = ? WHERE id = ?", (v2, LATER, inst))
        conn.execute("UPDATE stage_instance SET status = 'superseded', completed_at = ? WHERE id = ?", (LATER, si_exec2))
        si_exec3 = _stage_instance(conn, inst, v2, "execute", visit=3, started_at=LATER)
        raw(conn, "step", task_id=task, name="בדיקת מכשור", weight=1.5, stage_key="execute")
    # old stage instances (v1 stages) stay editable by status after the migration, and decisions on them stay possible
    conn.execute("UPDATE stage_instance SET notes = 'אחרי המעבר' WHERE id = ?", (si_exec,))
    raw(conn, "gate_decision", stage_instance_id=si_exec, gate_def_id=gate, decision="satisfied", decided_at=LATER,
        actor_label="בודק")
    with tx(conn):
        current = si_exec3
        for key, visit in (("verify", 11), ("summarize", 12)):
            conn.execute("UPDATE stage_instance SET status = 'completed', completed_at = ? WHERE id = ?", (LATER, current))
            current = _stage_instance(conn, inst, v2, key, visit=visit, started_at=LATER)
        conn.execute("UPDATE stage_instance SET status = 'completed', completed_at = ? WHERE id = ?", (LATER, current))
        conn.execute("UPDATE workflow_instance SET status = 'completed', ended_at = ? WHERE id = ?", (LATER, inst))
        _event(conn, inst, "complete", "summarize", None, LATER)
    store.update(s, "task", task, {"state": "completed", "completed_at": LATER}, kind="task")
    store.set_archived(s, "task", task, True, kind="task")
    store.set_archived(s, "task", task, False, kind="task")
    assert count(conn, "gate_decision") == 6 and count(conn, "workflow_migration") == 1
    assert count(conn, "transition_event") >= 8
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_REGRESSION_a_second_instance_for_a_project_and_a_lifecycle_template(bare_session):
    s = bare_session
    conn = s.conn
    life = build_lifecycle(s, "מחזור חיים", publish=True)
    project = store.insert(s, "project", {"name": "פרויקט", "name_norm": "פרויקט"}, kind="project")
    with tx(conn):
        inst = raw(conn, "workflow_instance", project_id=project, version_id=life.version_id, started_at=NOW)
        si = _stage_instance(conn, inst, life.version_id, "discovery", started_at=NOW)
        for deliverable in conn.execute("SELECT id FROM deliverable_def WHERE stage_id = ?", (life.stages["discovery"],)):
            raw(conn, "deliverable_instance", stage_instance_id=si, deliverable_def_id=deliverable["id"], status="na")
    assert count(conn, "deliverable_instance") == 2


# ============================================================================================ migrations with data


def _seed_like_the_real_one(conn: sqlite3.Connection) -> None:
    """What a real ``apply_defaults`` will have to do, in plain SQL (it only receives a connection): classification,
    a work type with typed fields and choices, a published workflow, the default-workflow link, a settings marker.
    Idempotent through the ``seed.version`` setting, like the real one."""
    if conn.execute("SELECT 1 FROM workspace_setting WHERE key = 'seed.version'").fetchone():
        return
    for i, name in enumerate(("מחקר ופיתוח", "פיתוח", "ניסויים", "חישוב", "רכש", "ציוד", "תחזוקה", "אדמיניסטרציה",
                              "תיעוד", "ישיבות", "הדרכה", "אישי", "אחר")):
        raw(conn, "category", name=name, sort_order=i)
    for rank, name in enumerate(("דחוף", "גבוהה", "רגילה", "נמוכה"), start=1):
        raw(conn, "priority_level", name=name, rank=rank)
    for i, (name, semantic) in enumerate((("טרם התחיל", "not_started"), ("בביצוע", "in_progress"),
                                          ("בהמתנה", "waiting"), ("חסום", "blocked"), ("מוקפא", "on_hold"),
                                          ("הושלם", "completed"), ("בוטל", "cancelled"))):
        raw(conn, "status_label", name=name, semantic=semantic, is_default=1, sort_order=i)
    work_type = raw(conn, "work_type", name="ניהול ניסויים", is_builtin=1, applies_task=1, applies_project=1)
    field = raw(conn, "field_definition", work_type_id=work_type, key="protocol_version", label="גרסת פרוטוקול",
                data_type="text", rules_json=json.dumps({"max_length": 40}), position=1)
    choice_field = raw(conn, "field_definition", work_type_id=work_type, key="outcome", label="תוצאה",
                       data_type="choice", position=2)
    for position, key in enumerate(("success", "failure", "inconclusive"), start=1):
        raw(conn, "field_choice", field_id=choice_field, key=key, label=key, position=position)
    definition = raw(conn, "workflow_definition", name="ניהול ניסויים", is_builtin=1)
    version = raw(conn, "workflow_version", definition_id=definition, version_no=1)  # born a draft
    first = raw(conn, "stage_def", version_id=version, stage_key="plan", name="תכנון", is_initial=1, position=1)
    last = raw(conn, "stage_def", version_id=version, stage_key="report", name="סיכום", is_terminal=1, position=2)
    raw(conn, "transition_def", version_id=version, from_stage_id=first, to_stage_id=last, kind="advance")
    raw(conn, "gate_def", version_id=version, stage_id=first, kind="approval", name="אישור תכנון")
    raw(conn, "deliverable_def", version_id=version, stage_id=last, name="דוח")
    raw(conn, "step_template", version_id=version, stage_id=first, name="הגדרת משתנים", weight=1.0)
    conn.execute("INSERT INTO stage_required_field(stage_id, field_id) VALUES (?, ?)", (first, field))
    conn.execute("UPDATE workflow_version SET status = 'published', published_at = ? WHERE id = ?", (NOW, version))
    conn.execute("UPDATE work_type SET default_workflow_id = ? WHERE id = ?", (definition, work_type))
    conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('seed.version', '1')")


def _v1_workspace(ws_dir, monkeypatch, *, rows: int = 80):
    path = ws_dir / "ישן.rmdb"
    _swap_migrations(monkeypatch, [m0001_core])
    ws.create_workspace(path, "סביבה ישנה", actor="t", seed=None)
    _swap_migrations(monkeypatch, REAL)
    conn = connect(path, "rw")
    try:
        with tx(conn):
            conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('ui.theme', '\"dark\"')")
            for i in range(rows):
                conn.execute(
                    "INSERT INTO audit_log(occurred_at, actor_label, entity_kind, entity_id, operation, changes_json)"
                    " VALUES (?,?,?,?,?,?)",
                    (f"2026-02-{i % 27 + 1:02d}T10:00:00.000000Z", "בודק", "workspace", i, "edited",
                     json.dumps({"שם": ["א", f"ב{i}"]}, ensure_ascii=False)))
    finally:
        conn.close()
    return path


def test_REGRESSION_a_v1_workspace_with_data_migrates_with_a_realistic_seed_and_a_backup(ws_dir, monkeypatch):
    path = _v1_workspace(ws_dir, monkeypatch)
    before = snapshot(path)
    monkeypatch.setattr(seed_module, "apply_defaults", _seed_like_the_real_one)
    session = ws.open_workspace(path, read_only=False, actor="דנה", allow_migration=True)
    try:
        conn = session.conn
        assert session.info.schema_version == mig.latest_version() and not session.read_only
        # v1 data intact, one migration audit row, the seed committed with the schema
        old_audit = [tuple(r) for r in conn.execute(
            "SELECT id, occurred_at, actor_label, actor_person_id, entity_kind, entity_id, operation, changes_json, reason,"
            " batch_uid FROM audit_log WHERE operation <> 'workspace_migrated' ORDER BY id")]
        assert old_audit == sorted(before["audit_log"], key=lambda r: r[0]) and len(old_audit) == 81
        migrated = conn.execute("SELECT actor_label, reason, changes_json FROM audit_log WHERE operation = 'workspace_migrated'").fetchall()
        assert len(migrated) == 1 and migrated[0]["actor_label"] == "דנה" and ".pre-v1-" in migrated[0]["reason"]
        assert json.loads(migrated[0]["changes_json"]) == {"schema_version": [1, mig.latest_version()]}
        assert count(conn, "category") == 13 and count(conn, "status_label") == 7 and count(conn, "workflow_definition") == 1
        assert conn.execute("SELECT status FROM workflow_version").fetchone()[0] == "published"
        assert mig.fingerprint(conn) == mig.expected_fingerprint(mig.latest_version())
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert [r["version"] for r in conn.execute("SELECT version FROM schema_migration ORDER BY version")] == [1, 2, 3]
        # and the services work on the migrated file
        type_id = conn.execute("SELECT id FROM work_type").fetchone()[0]
        assert [f.key for f in wt.describe_fields(conn, type_id)] == ["protocol_version", "outcome"]
        people.create_person(session, "חוקר חדש")
        store.insert(session, "task", {"title": "משימה", "title_norm": "משימה", "work_type_id": type_id}, kind="task")
        with pytest.raises(sqlite3.IntegrityError):  # the new rules are live in the migrated file
            conn.execute("UPDATE audit_log SET actor_label = 'x'")
    finally:
        session.close()
    backups = sorted(ws_dir.glob("*.pre-v1-*.rmbak"))
    assert len(backups) == 1
    assert snapshot(backups[0])["audit_log"] == before["audit_log"]  # the backup is the v1 file, untouched by the upgrade
    assert connect(backups[0], "ro").execute("PRAGMA user_version").fetchone()[0] == 1


def test_REGRESSION_a_failed_seed_leaves_the_v1_file_alone_and_the_retry_succeeds_once(ws_dir, monkeypatch):
    path = _v1_workspace(ws_dir, monkeypatch)
    before = snapshot(path)
    calls = {"n": 0}

    def flaky(conn):
        calls["n"] += 1
        _seed_like_the_real_one(conn)
        if calls["n"] == 1:
            raise RuntimeError("seed bug")

    monkeypatch.setattr(seed_module, "apply_defaults", flaky)
    with pytest.raises(RMError) as err:
        ws.open_workspace(path, read_only=False, actor="t", allow_migration=True)
    assert err.value.code == "migration_failed"
    assert snapshot(path) == before and connect(path, "ro").execute("PRAGMA user_version").fetchone()[0] == 1
    session = ws.open_workspace(path, read_only=False, actor="t", allow_migration=True)  # retry, same second or not
    try:
        assert count(session.conn, "category") == 13
        assert session.conn.execute("SELECT COUNT(*) FROM audit_log WHERE operation = 'workspace_migrated'").fetchone()[0] == 1
    finally:
        session.close()
    names = [p.name for p in sorted(ws_dir.glob("*.pre-v1-*.rmbak"))]
    assert len(names) == 2 and len(set(names)) == 2


def test_REGRESSION_a_v2_workspace_with_data_migrates_to_latest(ws_dir, monkeypatch):
    """v2 = the work model (people ... deadline policy) without workflows: populate it through the services, then
    upgrade it with the real m0003 (ALTER TABLE work_type + the whole workflow schema)."""
    path = ws_dir / "v2.rmdb"
    _swap_migrations(monkeypatch, [m0001_core, m0002_work])
    ws.create_workspace(path, "גרסה 2", actor="t", seed=None)
    session = ws.open_workspace(path, read_only=False, actor="t")
    try:
        s = session
        dana = people.create_person(s, "דנה", notify={"channels": {"email": True}})
        cat = cl.create_category(s, "מחקר")
        wtype = wt.create_work_type(s, "סוג ישן", applies_project=True)
        text = wt.create_field(s, wtype, "הערה", "text")
        choice = wt.create_field(s, wtype, "בחירה", "choice")
        options = [wt.add_choice(s, choice, label) for label in ("א", "ב")]
        multi = wt.create_field(s, wtype, "ריבוי", "multichoice")
        multi_options = [wt.add_choice(s, multi, label) for label in ("ג", "ד")]
        project = store.insert(s, "project", store.add_norm({"name": "פרויקט", "work_type_id": wtype}), kind="project")
        task = store.insert(s, "task", {"title": "משימה", "title_norm": "משימה", "project_id": project, "work_type_id": wtype,
                                        "category_id": cat, "current_due": "2026-04-01"}, kind="task")
        wt.set_values(s, "task", task, {text: "ערך", choice: options[1], multi: multi_options})
        store.insert(s, "comment", {"entity_kind": "task", "entity_id": task, "author_label": "t", "body": "x"}, kind="comment")
        store.insert(s, "progress_history", {"entity_kind": "task", "entity_id": task, "occurred_at": NOW, "percent": 10},
                     kind="progress_history")
        store.insert(s, "deadline_history", {"entity_kind": "task", "entity_id": task, "occurred_at": NOW,
                                             "field": "current_due", "new_value": "2026-04-01", "actor_label": "t"},
                     kind="deadline_history")
        dl.set_policy(s, "task", task, 2, 2)
        s.conn.execute("INSERT INTO task_member(task_id, person_id, role, created_at) VALUES (?,?,?,?)", (task, dana, "owner", NOW))
    finally:
        session.close()
    before = snapshot(path)
    _swap_migrations(monkeypatch, REAL)
    inspection = ws.inspect_workspace(path)
    assert inspection.verdict is ws.Verdict.NEEDS_MIGRATION and inspection.info.schema_version == 2
    session = ws.open_workspace(path, read_only=False, actor="t", allow_migration=True)
    try:
        conn = session.conn
        after = snapshot(conn)
        for table, rows in before.items():
            if table in ("work_type", "audit_log", "schema_migration"):
                continue  # work_type gained a column, the others gained rows
            assert after[table] == rows, table
        assert [tuple(r[:-1]) for r in after["work_type"]] == [tuple(r) for r in before["work_type"]]
        assert all(r[-1] is None for r in after["work_type"])  # default_workflow_id starts NULL
        assert wt.get_values(conn, "task", task)[text] == "ערך"
        assert mig.fingerprint(conn) == mig.expected_fingerprint(3)
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # new rules are live for the old data and the new tables work with it
        definition = wd.create_definition(session, "תהליך חדש")
        wt.set_default_workflow(session, wtype, definition)
        with pytest.raises(sqlite3.IntegrityError, match="has_history"):
            conn.execute("DELETE FROM task WHERE id = ?", (task,))
    finally:
        session.close()


# ============================================================================================ read-only, copies


def _file_state(path: Path) -> tuple[str, int, list[str]]:
    return sha(path), path.stat().st_mtime_ns, listing(path.parent)


def test_REGRESSION_read_only_open_of_a_populated_workspace_writes_nothing(populated):
    session, w = populated
    path = session.path
    session.close()
    before = _file_state(path)
    ro = ws.open_workspace(path, read_only=True, actor="צופה")
    try:
        conn = ro.conn
        assert ro.read_only
        # every kind of read the application does
        assert people.list_people(conn) and people.person_references(conn, w.dana).total_references >= 2
        assert people.person_work(conn, w.dana).tasks_owned
        assert cl.list_categories(conn) and cl.list_subjects(conn) and cl.list_priorities(conn) and cl.list_status_labels(conn)
        assert cl.list_tags(conn)
        fields = wt.describe_fields(conn, w.type)
        assert len(fields) == 8 and wt.get_values(conn, "task", w.task)
        assert wt.missing_required(conn, "task", w.task) is not None
        assert wt.usage_counts(conn, w.type)
        definition = wd.get_definition(conn, w.exp.definition_id)
        assert definition is not None
        assert wio.export_definition(conn, w.exp.definition_id)["stages"]
        assert dl.list_policies(conn) and dl.effective_policy(conn, task_id=w.task)
        assert ws.recent_activity(ro, 5)
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert mig.fingerprint(conn) == mig.expected_fingerprint(mig.latest_version())
        # and every kind of write is refused, including the ones that would fire the new triggers
        for sql in (
            "UPDATE task SET title = 'x'", "DELETE FROM task_field_value",
            "INSERT OR REPLACE INTO progress_history(id, entity_kind, entity_id, occurred_at) VALUES (1,'task',1,'" + NOW + "')",
            "UPDATE workflow_version SET notes = 'x'", "DELETE FROM person",
        ):
            with pytest.raises(sqlite3.OperationalError, match="readonly|read-only"):
                conn.execute(sql)
        with pytest.raises(RMError):
            people.create_person(ro, "לא יכול")
        with pytest.raises(RMError):
            wd.create_definition(ro, "לא יכול")
    finally:
        ro.close()
    assert _file_state(path) == before, "a read-only session must leave bytes, mtime and the folder untouched"


def test_REGRESSION_inspecting_a_populated_workspace_is_free_of_side_effects(populated):
    session, _ = populated
    path = session.path
    session.close()
    before = _file_state(path)
    for _ in range(3):
        inspection = ws.inspect_workspace(path)
        assert inspection.verdict is ws.Verdict.OK and inspection.info.schema_version == mig.latest_version()
    assert _file_state(path) == before


def _same_data(left: dict, right: dict, *, ignore=("meta", "audit_log")) -> None:
    assert left.keys() == right.keys()
    for table in left:
        if table not in ignore:
            assert left[table] == right[table], table


def test_REGRESSION_backup_restore_duplicate_and_snapshot_import_of_a_populated_workspace(populated, ws_dir):
    session, w = populated
    source = session.path
    session.close()
    original = snapshot(source)
    fingerprint = None
    produced = {}
    for kind, name, extra in (
        (bk.CopyKind.BACKUP, "גיבוי - 20260301-120000.rmbak", {}),
        (bk.CopyKind.RESTORE, "משוחזר.rmdb", {}),
        (bk.CopyKind.DUPLICATE, "עותק.rmdb", {"new_name": "עותק של סביבה"}),
        (bk.CopyKind.IMPORT_SNAPSHOT, "תמונת מצב.rmdb", {}),
    ):
        dest = ws_dir / name
        result = bk.copy_workspace(source, dest, kind=kind, actor="בודק", **extra)
        assert result.path == dest and dest.exists() and result.schema_version == mig.latest_version()
        produced[kind] = dest
        copy = snapshot(dest)
        _same_data(original, copy)
        conn = connect(dest, "ro")
        try:
            fp = mig.fingerprint(conn)
            fingerprint = fingerprint or fp
            assert fp == fingerprint == mig.expected_fingerprint(mig.latest_version())
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            conn.close()
    assert sha(source) == hashlib.sha256(source.read_bytes()).hexdigest() and snapshot(source) == original
    # the live copies open read-write, run the services and keep every guard
    for kind in (bk.CopyKind.RESTORE, bk.CopyKind.DUPLICATE, bk.CopyKind.IMPORT_SNAPSHOT):
        live = ws.open_workspace(produced[kind], read_only=False, actor="בודק")
        try:
            conn = live.conn
            task = store.insert(live, "task", {"title": "חדשה", "title_norm": "חדשה", "work_type_id": w.type}, kind="task")
            wt.set_values(live, "task", task, {w.f["text"]: "ערך"})
            with pytest.raises(sqlite3.IntegrityError, match="append_only"):
                conn.execute("INSERT OR REPLACE INTO progress_history(id, entity_kind, entity_id, occurred_at) VALUES (1,'task',?,?)",
                             (task, NOW))
            with pytest.raises(sqlite3.IntegrityError, match="version_immutable"):
                conn.execute("DELETE FROM workflow_version WHERE status = 'published'")
            assert conn.execute("PRAGMA recursive_triggers").fetchone()[0] == 1
        finally:
            live.close()
    # the backup is a backup: read-only readable by the summary, restorable (done above), never a live workspace
    summary = bk.read_summary(produced[bk.CopyKind.BACKUP])
    assert summary.is_backup and summary.schema_version == mig.latest_version()


def test_REGRESSION_a_pre_migration_backup_of_the_v2_populated_file_restores_and_migrates_again(ws_dir, monkeypatch):
    path = ws_dir / "v2.rmdb"
    _swap_migrations(monkeypatch, [m0001_core, m0002_work])
    ws.create_workspace(path, "ג2", actor="t", seed=None)
    session = ws.open_workspace(path, read_only=False, actor="t")
    people.create_person(session, "דנה")
    session.close()
    _swap_migrations(monkeypatch, REAL)
    ws.open_workspace(path, read_only=False, actor="t", allow_migration=True).close()
    backup = next(ws_dir.glob("*.pre-v2-*.rmbak"))
    restored = ws_dir / "restored.rmdb"
    bk.copy_workspace(backup, restored, kind=bk.CopyKind.RESTORE, actor="t")
    assert ws.inspect_workspace(restored).verdict is ws.Verdict.NEEDS_MIGRATION
    ws.open_workspace(restored, read_only=False, actor="t", allow_migration=True).close()
    after = ws.inspect_workspace(restored)
    assert after.verdict is ws.Verdict.OK and after.info.schema_version == mig.latest_version()
    assert len(list(ws_dir.glob("restored.pre-v2-*.rmbak"))) == 1


# ============================================================================================ creation, fingerprints


def test_REGRESSION_creating_and_opening_three_workspaces_in_a_row(ws_dir):
    paths = []
    for index in range(3):
        path = ws_dir / f"סביבה {index}.rmdb"
        info = ws.create_workspace(path, f"סביבה {index}", actor="בודק")
        assert info.schema_version == mig.latest_version()
        paths.append(path)
    fingerprints = set()
    for path in paths * 2:  # open each twice, one after another, like a user switching workspaces
        session = ws.open_workspace(path, read_only=False, actor="בודק")
        try:
            fingerprints.add(mig.fingerprint(session.conn))
            people.create_person(session, unique("אדם"))
            assert session.conn.execute("PRAGMA recursive_triggers").fetchone()[0] == 1
        finally:
            session.close()
    assert len(fingerprints) == 1
    assert fingerprints == {mig.expected_fingerprint(mig.latest_version())}
    assert listing(ws_dir) == sorted(p.name for p in paths)  # no lock, journal, partial or backup left behind


def test_REGRESSION_creating_a_workspace_with_a_custom_seed_callable_and_the_default_seed(ws_dir):
    custom = ws_dir / "custom.rmdb"
    ws.create_workspace(custom, "מותאם", actor="t", seed=_seed_like_the_real_one)
    default = ws_dir / "default.rmdb"
    ws.create_workspace(default, "ברירת מחדל", actor="t")
    for path, categories in ((custom, 13), (default, None)):
        session = ws.open_workspace(path, read_only=True, actor="t")
        try:
            if categories is not None:
                assert count(session.conn, "category") == categories
                assert count(session.conn, "workflow_version") == 1
            assert mig.fingerprint(session.conn) == mig.expected_fingerprint(mig.latest_version())
        finally:
            session.close()
    # a failing seed creates nothing at all
    broken = ws_dir / "broken.rmdb"
    with pytest.raises(RMError):
        ws.create_workspace(broken, "שבור", actor="t", seed=lambda conn: conn.execute("INSERT INTO category(uid) VALUES ('x')"))
    assert not broken.exists() and listing(ws_dir) == ["custom.rmdb", "default.rmdb"]


def test_REGRESSION_the_schema_fingerprint_is_stable_across_fresh_databases_and_hash_seeds():
    first, second = memory_connection(), memory_connection()
    mig.migrate(first)
    mig.migrate(second)
    reference = mig.fingerprint(first)
    assert mig.fingerprint(second) == reference == mig.expected_fingerprint(mig.latest_version())
    assert objects(first) == objects(second)
    program = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from researchmanager.database.migrate import expected_fingerprint, latest_version;"
        "print(expected_fingerprint(latest_version()))"
    )
    seen = set()
    for hash_seed in ("0", "1", "424242", "random"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PYTHONUTF8": "1"}
        done = subprocess.run([sys.executable, "-c", program, str(ROOT)], capture_output=True, text=True, env=env,
                              timeout=120, cwd=str(ROOT))
        assert done.returncode == 0, done.stderr
        seen.add(done.stdout.strip())
    assert seen == {reference}


def test_REGRESSION_a_migrated_database_has_the_same_fingerprint_as_a_fresh_one_for_every_start_version(monkeypatch):
    fresh = memory_connection()
    mig.migrate(fresh)
    for start in (0, 1, 2):
        conn = memory_connection()
        if start:
            _swap_migrations(monkeypatch, REAL[:start])
        if start:
            mig.migrate(conn)
        _swap_migrations(monkeypatch, REAL)
        mig.migrate(conn)
        assert mig.fingerprint(conn) == mig.fingerprint(fresh), start
        assert objects(conn) == objects(fresh)


# ============================================================================================ cost of the new triggers

SMALL, BIG = 150, 6000


def vm_steps(conn: sqlite3.Connection, sql: str, params=()) -> int:
    """Virtual-machine instructions one statement executes (trigger programs included), in a transaction that is
    rolled back. A b-tree seek is ONE instruction whatever the table size, so a constant count proves 'indexed'; a
    scan multiplies the count by the number of rows."""
    counter = [0]

    def tick() -> int:
        counter[0] += 1
        return 0

    conn.execute("BEGIN")
    try:
        conn.set_progress_handler(tick, 1)
        try:
            conn.execute(sql, params)
        finally:
            conn.set_progress_handler(None, 0)
    finally:
        conn.execute("ROLLBACK")
    return counter[0]


def build_scale_world(n: int) -> types.SimpleNamespace:
    """``n`` of everything a busy workspace accumulates, written with executemany inside one transaction."""
    conn = memory_connection()
    mig.migrate(conn)
    w = types.SimpleNamespace(conn=conn, n=n)
    with tx(conn):
        w.category = raw(conn, "category", name="קטגוריה")
        w.type = raw(conn, "work_type", name="סוג")
        w.num_field = raw(conn, "field_definition", work_type_id=w.type, key="num", label="מספר", data_type="number")
        w.choice_field = raw(conn, "field_definition", work_type_id=w.type, key="pick", label="בחירה", data_type="choice")
        conn.executemany(
            "INSERT INTO field_choice(uid, field_id, key, label, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            [(f"c{i}", w.choice_field, f"k{i}", f"ל{i}", NOW, NOW) for i in range(n)])
        conn.executemany(
            "INSERT INTO task(uid, title, title_norm, work_type_id, category_id, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)", [(f"t{i}", f"t{i}", f"t{i}", w.type, w.category, NOW, NOW) for i in range(n)])
        conn.executemany(
            "INSERT INTO project(uid, name, name_norm, parent_id, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            [(f"p{i}", f"p{i}", f"p{i}", None if i < 10 else (i % 10) + 1, NOW, NOW) for i in range(n)])
        conn.executemany(
            "INSERT INTO subject(uid, name, name_norm, parent_id, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            [(f"s{i}", f"s{i}", f"s{i}", None if i < 10 else (i % 10) + 1, NOW, NOW) for i in range(n)])
        conn.executemany("INSERT INTO step(uid, task_id, name, weight, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                         [(f"st{i}", i + 1, "צעד", 1.5, NOW, NOW) for i in range(n)])
        conn.executemany("INSERT INTO task_field_value(task_id, field_id, v_num) VALUES (?,?,?)",
                         [(i + 1, w.num_field, float(i)) for i in range(n)])
        conn.executemany("INSERT INTO task_field_value(task_id, field_id, v_choice_id) VALUES (?,?,?)",
                         [(i + 1, w.choice_field, i + 1) for i in range(n)])
        conn.executemany(
            "INSERT INTO comment(uid, entity_kind, entity_id, author_label, body, created_at) VALUES (?,?,?,?,?,?)",
            [(f"cm{i}", "task", i + 1, "a", "b", NOW) for i in range(n)])
        conn.executemany(
            "INSERT INTO progress_history(entity_kind, entity_id, occurred_at, percent) VALUES (?,?,?,?)",
            [("task", i + 1, NOW, 5.0) for i in range(n)])
        conn.executemany(
            "INSERT INTO deadline_history(entity_kind, entity_id, occurred_at, field, new_value, actor_label)"
            " VALUES (?,?,?,?,?,?)", [("task", i + 1, NOW, "current_due", "2026-01-01", "a") for i in range(n)])
        conn.executemany(
            "INSERT INTO audit_log(occurred_at, actor_label, entity_kind, entity_id, operation) VALUES (?,?,?,?,?)",
            [(NOW, "a", "task", i, "created") for i in range(n)])
        # workflow: one published version with n children of every kind, n instances pinned to it
        w.definition = raw(conn, "workflow_definition", name="תהליך")
        w.v1 = raw(conn, "workflow_version", definition_id=w.definition, version_no=1)
        w.stage_a = raw(conn, "stage_def", version_id=w.v1, stage_key="a", name="א", is_initial=1, position=1)
        w.stage_b = raw(conn, "stage_def", version_id=w.v1, stage_key="b", name="ב", is_terminal=1, position=2)
        conn.executemany("INSERT INTO step_template(uid, version_id, stage_id, name, weight) VALUES (?,?,?,?,?)",
                         [(f"x{i}", w.v1, w.stage_a, "צעד", 1.0) for i in range(n)])
        conn.executemany("INSERT INTO gate_def(uid, version_id, stage_id, kind, name) VALUES (?,?,?,?,?)",
                         [(f"g{i}", w.v1, w.stage_a, "approval", "שער") for i in range(n)])
        conn.executemany("INSERT INTO deliverable_def(uid, version_id, stage_id, name) VALUES (?,?,?,?)",
                         [(f"d{i}", w.v1, w.stage_a, "תוצר") for i in range(n)])
        conn.execute("UPDATE workflow_version SET status = 'published', published_at = ? WHERE id = ?", (NOW, w.v1))
        # n more published versions of other definitions
        for i in range(n // 10):
            definition = raw(conn, "workflow_definition", name=f"תהליך {i}")
            version = raw(conn, "workflow_version", definition_id=definition, version_no=1)
            conn.execute("UPDATE workflow_version SET status = 'published', published_at = ? WHERE id = ?", (NOW, version))
        conn.executemany(
            "INSERT INTO workflow_instance(uid, task_id, version_id, started_at, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            [(f"i{i}", i + 1, w.v1, NOW, NOW, NOW) for i in range(n)])
        conn.executemany(
            "INSERT INTO stage_instance(uid, instance_id, stage_def_id, stage_key, visit_no, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)", [(f"si{i}", i + 1, w.stage_a, "a", 1, "active", NOW, NOW) for i in range(n)])
        conn.executemany("INSERT INTO transition_event(instance_id, kind, occurred_at, actor_label) VALUES (?,?,?,?)",
                         [(i + 1, "start", NOW, "a") for i in range(n)])
        gates = [r[0] for r in conn.execute("SELECT id FROM gate_def ORDER BY id LIMIT ?", (n,))]
        conn.executemany(
            "INSERT INTO gate_decision(uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label)"
            " VALUES (?,?,?,?,?,?)", [(f"gd{i}", i + 1, gates[i], "approved", NOW, "a") for i in range(n)])
        deliverables = [r[0] for r in conn.execute("SELECT id FROM deliverable_def ORDER BY id LIMIT ?", (n,))]
        conn.executemany(
            "INSERT INTO deliverable_instance(uid, stage_instance_id, deliverable_def_id, created_at, updated_at)"
            " VALUES (?,?,?,?,?)", [(f"di{i}", i + 1, deliverables[i], NOW, NOW) for i in range(n)])
    # a second published version to migrate to, and a plain draft definition for draft-editing statements
    with tx(conn):
        w.v2 = raw(conn, "workflow_version", definition_id=w.definition, version_no=2)
        conn.execute("UPDATE workflow_version SET status = 'published', published_at = ? WHERE id = ?", (NOW, w.v2))
        w.draft_definition = raw(conn, "workflow_definition", name="טיוטה")
        w.draft = raw(conn, "workflow_version", definition_id=w.draft_definition, version_no=1)
        w.draft_stage = raw(conn, "stage_def", version_id=w.draft, stage_key="a", name="א", is_initial=1)
        conn.executemany("INSERT INTO step_template(uid, version_id, stage_id, name, weight) VALUES (?,?,?,?,?)",
                         [(f"dx{i}", w.draft, w.draft_stage, "צעד", 1.0) for i in range(n)])
        conn.executemany("INSERT INTO gate_def(uid, version_id, stage_id, kind, name) VALUES (?,?,?,?,?)",
                         [(f"dg{i}", w.draft, w.draft_stage, "approval", "שער") for i in range(n)])
        w.draft_task = raw(conn, "task", title="ללא היסטוריה")
        w.draft_task_comment = raw(conn, "comment", entity_kind="task", entity_id=w.draft_task, author_label="a", body="b")
    return w


_WORLDS: dict[int, types.SimpleNamespace] = {}


def world(n: int) -> types.SimpleNamespace:
    if n not in _WORLDS:
        _WORLDS[n] = build_scale_world(n)
    return _WORLDS[n]


def _statements(w: types.SimpleNamespace):
    """name -> (sql, params): one representative statement per new trigger / guarded table, all of which succeed."""
    n = w.n
    pick = n // 2
    return {
        "insert audit_log": ("INSERT INTO audit_log(occurred_at, actor_label, entity_kind, operation) VALUES (?,?,?,?)",
                             (NOW, "a", "task", "x")),
        "insert progress_history": ("INSERT INTO progress_history(entity_kind, entity_id, occurred_at, percent) VALUES ('task', ?, ?, 5)", (pick, NOW)),
        "insert deadline_history": ("INSERT INTO deadline_history(entity_kind, entity_id, occurred_at, field, new_value, actor_label)"
                                    " VALUES ('task', ?, ?, 'current_due', '2026-02-02', 'a')", (pick, NOW)),
        "insert comment": ("INSERT INTO comment(uid, entity_kind, entity_id, author_label, body, created_at) VALUES ('new','task',?,'a','b',?)", (pick, NOW)),
        "update comment": ("UPDATE comment SET body = 'edited', edited_at = ? WHERE id = ?", (NOW, pick)),
        "insert step": ("INSERT INTO step(uid, task_id, name, weight, created_at, updated_at) VALUES ('newstep', ?, 'x', 2.5, ?, ?)", (pick, NOW, NOW)),
        "insert task": ("INSERT INTO task(uid, title, title_norm, work_type_id, created_at, updated_at) VALUES ('newtask','x','x',?,?,?)", (w.type, NOW, NOW)),
        "insert child project": ("INSERT INTO project(uid, name, name_norm, parent_id, created_at, updated_at) VALUES ('newp','x','x',?,?,?)", (pick, NOW, NOW)),
        "reparent project": ("UPDATE project SET parent_id = 2 WHERE id = ?", (n - 1,)),
        "insert child subject": ("INSERT INTO subject(uid, name, name_norm, parent_id, created_at, updated_at) VALUES ('news','x','x',?,?,?)", (pick, NOW, NOW)),
        "insert number value": ("INSERT INTO task_field_value(task_id, field_id, v_num) VALUES (?,?,1)", (w.draft_task, w.num_field)),
        "update choice value": ("UPDATE task_field_value SET v_choice_id = ? WHERE task_id = ? AND field_id = ?", (pick + 1, pick, w.choice_field)),
        "insert field_choice": ("INSERT INTO field_choice(uid, field_id, key, label, created_at, updated_at) VALUES ('nc', ?, 'newkey', 'x', ?, ?)", (w.choice_field, NOW, NOW)),
        "update field_choice": ("UPDATE field_choice SET label = 'y', color = '#112233', archived_at = ? WHERE id = ?", (NOW, pick)),
        "insert field_definition": ("INSERT INTO field_definition(uid, work_type_id, key, label, data_type, created_at, updated_at) VALUES ('nf', ?, 'newf', 'x', 'text', ?, ?)", (w.type, NOW, NOW)),
        "update field_definition": ("UPDATE field_definition SET label = 'y', position = 5 WHERE id = ?", (w.num_field,)),
        "delete task without history": ("DELETE FROM task WHERE id = ?", (w.draft_task,)),
        "archive task": ("UPDATE task SET archived_at = ? WHERE id = ?", (NOW, pick)),
        "insert step_template into a big draft": ("INSERT INTO step_template(uid, version_id, stage_id, name, weight) VALUES ('nx', ?, ?, 'x', 1)", (w.draft, w.draft_stage)),
        "update step_template in a big draft": ("UPDATE step_template SET name = 'y', weight = 3 WHERE uid = 'dx7'", ()),
        "delete step_template in a big draft": ("DELETE FROM step_template WHERE uid = 'dx7'", ()),
        "insert gate_def into a big draft": ("INSERT INTO gate_def(uid, version_id, stage_id, kind, name) VALUES ('ng', ?, ?, 'checklist', 'x')", (w.draft, w.draft_stage)),
        "update gate_def in a big draft": ("UPDATE gate_def SET name = 'y' WHERE uid = 'dg7'", ()),
        "insert stage_def into a draft": ("INSERT INTO stage_def(uid, version_id, stage_key, name) VALUES ('ns', ?, 'zz', 'x')", (w.draft,)),
        "update stage_def": ("UPDATE stage_def SET name = 'y' WHERE id = ?", (w.draft_stage,)),
        "insert transition_def": ("INSERT INTO transition_def(uid, version_id, from_stage_id, to_stage_id, kind) VALUES ('nt', ?, ?, ?, 'advance')", (w.draft, w.draft_stage, w.draft_stage)),
        "insert workflow_version": ("INSERT INTO workflow_version(uid, definition_id, version_no, created_at) VALUES ('nv', ?, 9, ?)", (w.definition, NOW)),
        "publish a draft": ("UPDATE workflow_version SET status = 'published', published_at = ? WHERE id = ?", (NOW, w.draft)),
        "insert workflow_instance": ("INSERT INTO workflow_instance(uid, task_id, version_id, started_at, created_at, updated_at) VALUES ('ni', ?, ?, ?, ?, ?)", (w.draft_task, w.v1, NOW, NOW, NOW)),
        "insert stage_instance": ("INSERT INTO stage_instance(uid, instance_id, stage_def_id, stage_key, visit_no, status, created_at, updated_at) VALUES ('nsi', ?, ?, 'b', 1, 'pending', ?, ?)", (pick, w.stage_b, NOW, NOW)),
        "insert transition_event": ("INSERT INTO transition_event(instance_id, kind, occurred_at, actor_label) VALUES (?, 'advance', ?, 'a')", (pick, NOW)),
        "insert gate_decision": ("INSERT INTO gate_decision(uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label) VALUES ('ngd', ?, ?, 'revoked', ?, 'a')", (pick, pick, NOW)),
        "insert deliverable_instance": ("INSERT INTO deliverable_instance(uid, stage_instance_id, deliverable_def_id, created_at, updated_at) VALUES ('ndi', ?, ?, ?, ?)", (pick, 1, NOW, NOW)),
        "insert workflow_migration": ("INSERT INTO workflow_migration(instance_id, from_version_id, to_version_id, applied_at, actor_label, plan_json) VALUES (?, ?, ?, ?, 'a', '{}')", (pick, w.v1, w.v2, NOW)),
        "repoint an instance (migration row first)": None,
    }


STATEMENTS = [name for name, value in _statements(types.SimpleNamespace(n=1, type=1, num_field=1, choice_field=1, draft_task=1, draft=1, draft_stage=1, stage_b=1, v1=1, v2=1, definition=1, stage_a=1)).items() if value]


@pytest.mark.parametrize("name", STATEMENTS)
def test_REGRESSION_every_trigger_costs_the_same_with_150_and_6000_rows(name):
    """The number of VM instructions of a statement (its triggers included) must not grow with the table size."""
    costs = {}
    for size in (SMALL, BIG):
        w = world(size)
        sql, params = _statements(w)[name]
        costs[size] = vm_steps(w.conn, sql, params)
    assert costs[SMALL] > 0
    assert costs[BIG] <= costs[SMALL] * 1.25 + 25, f"{name}: {costs} (a scan hides in a trigger)"


def test_REGRESSION_the_statements_measured_above_really_succeed_and_fire_their_triggers():
    """Guard for the guard: a statement that failed would cost almost nothing at both sizes and pass trivially."""
    w = world(SMALL)
    for name, value in _statements(w).items():
        if not value:
            continue
        sql, params = value
        w.conn.execute("BEGIN")
        try:
            cursor = w.conn.execute(sql, params)
            assert cursor.rowcount != 0, name
        finally:
            w.conn.execute("ROLLBACK")
    triggers = w.conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger'").fetchone()[0]
    assert triggers >= 70
    # a statement through a trigger body costs visibly more than the same insert without triggers
    bare = memory_connection()
    bare.execute("CREATE TABLE audit_log(id INTEGER PRIMARY KEY, occurred_at TEXT, actor_label TEXT, entity_kind TEXT, operation TEXT)")
    plain = vm_steps(bare, "INSERT INTO audit_log(occurred_at, actor_label, entity_kind, operation) VALUES (?,?,?,?)", (NOW, "a", "t", "x"))
    sql, params = _statements(w)["insert audit_log"]
    assert vm_steps(w.conn, sql, params) > plain
    # sensitivity: an unindexed lookup DOES grow with the table, so the constant counts above mean something
    scan = "UPDATE task SET notes = 'x' WHERE title = 't5'"
    assert vm_steps(world(BIG).conn, scan) > 10 * vm_steps(world(SMALL).conn, scan)


@pytest.mark.parametrize("table_rows", [20000])
def test_REGRESSION_twenty_thousand_rows_of_the_hot_tables_scale_linearly(table_rows):
    """Wall-clock sanity next to the instruction counts: steps, audit rows, field values, histories, comments,
    child projects and tasks, 2000 vs 20000 rows (linear = 10x). The threshold is generous (30x) so that a noisy
    machine does not fail it, a quadratic trigger (100x) always does."""

    def run(n: int) -> float:
        conn = memory_connection()
        mig.migrate(conn)
        category = raw(conn, "category", name="ק")
        work_type = raw(conn, "work_type", name="ס")
        field = raw(conn, "field_definition", work_type_id=work_type, key="num", label="מ", data_type="number")
        started = time.perf_counter()
        with tx(conn):
            for i in range(n):
                task = conn.execute(
                    "INSERT INTO task(uid, title, title_norm, work_type_id, category_id, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?)", (f"t{i}", "t", "t", work_type, category, NOW, NOW)).lastrowid
                conn.execute("INSERT INTO step(uid, task_id, name, weight, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                             (f"s{i}", task, "צעד", 1.5, NOW, NOW))
                conn.execute("INSERT INTO task_field_value(task_id, field_id, v_num) VALUES (?,?,?)", (task, field, float(i)))
                conn.execute("INSERT INTO audit_log(occurred_at, actor_label, entity_kind, entity_id, operation) VALUES (?,?,?,?,?)",
                             (NOW, "a", "task", task, "created"))
                conn.execute("INSERT INTO progress_history(entity_kind, entity_id, occurred_at, percent) VALUES ('task',?,?,1)", (task, NOW))
                conn.execute("INSERT INTO comment(uid, entity_kind, entity_id, author_label, body, created_at) VALUES (?, 'task', ?, 'a', 'b', ?)",
                             (f"c{i}", task, NOW))
                conn.execute("INSERT INTO project(uid, name, name_norm, parent_id, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                             (f"p{i}", f"p{i}", f"p{i}", None if i < 10 else (i % 10) + 1, NOW, NOW))
        return time.perf_counter() - started

    small = run(table_rows // 10)
    big = run(table_rows)
    assert big < 30 * max(small, 0.02), f"2000 rows {small:.2f}s, 20000 rows {big:.2f}s"
    assert big < 120


# ============================================================================================ RESTRICT, archive, deletes


def test_REGRESSION_archiving_a_referenced_type_is_still_the_way_and_every_archive_flow_survives_restrict(populated):
    s, w = populated
    conn = s.conn
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute("DELETE FROM work_type WHERE id = ?", (w.type,))
    # every archive/restore the services offer on referenced rows works and keeps the references
    wt.archive_work_type(s, w.type)
    assert wt.get_work_type(conn, w.type)["archived_at"] is not None
    wt.restore_work_type(s, w.type)
    for archive, restore, row_id in (
        (cl.archive_category, cl.restore_category, w.cat), (cl.archive_subject, cl.restore_subject, w.subject_child),
        (cl.archive_priority, cl.restore_priority, w.prio), (cl.archive_tag, cl.restore_tag, w.tag),
        (people.archive_person, people.restore_person, w.dana),
    ):
        archive(s, row_id)
        restore(s, row_id)
    wd.archive_definition(s, w.exp.definition_id)
    wd.restore_definition(s, w.exp.definition_id)
    row = conn.execute("SELECT work_type_id, category_id, priority_id, status_label_id FROM task WHERE id = ?", (w.task,)).fetchone()
    assert tuple(row) == (w.type, w.cat, w.prio, w.status)
    # archived types can still be duplicated, and a restored type still takes values
    wt.archive_work_type(s, w.type)
    assert wt.duplicate_work_type(s, w.type)
    wt.restore_work_type(s, w.type)
    wt.set_values(s, "task", w.task, {w.f["text"]: "אחרי ארכיון"})


def test_REGRESSION_a_type_nobody_uses_can_still_be_deleted_with_its_fields_choices_and_defaults(populated):
    s, w = populated
    conn = s.conn
    unused = wt.create_work_type(s, "סוג חולף", default_category_id=w.cat)
    pick = wt.create_field(s, unused, "בחירה", "choice")
    for label in ("א", "ב"):
        wt.add_choice(s, pick, label)
    wt.set_default_workflow(s, unused, w.life.definition_id)
    dl.set_policy(s, "work_type", unused, 1, 1)
    with tx(conn):
        conn.execute("DELETE FROM work_type WHERE id = ?", (unused,))
    assert conn.execute("SELECT COUNT(*) FROM field_definition WHERE work_type_id = ?", (unused,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM field_choice WHERE field_id = ?", (pick,)).fetchone()[0] == 0
    assert [r.row_id for r in dl.find_orphan_policies(conn)] != []  # the policy is clutter that the service purges
    assert dl.purge_orphan_policies(s) >= 1
    # a type whose tasks were moved to another type (or detached) is deletable too
    moving = wt.create_work_type(s, "סוג עובר")
    task = store.insert(s, "task", {"title": "נודדת", "title_norm": "נודדת", "work_type_id": moving}, kind="task")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM work_type WHERE id = ?", (moving,))
    store.update(s, "task", task, {"work_type_id": w.type}, kind="task")
    conn.execute("DELETE FROM work_type WHERE id = ?", (moving,))
    assert conn.execute("SELECT work_type_id FROM task WHERE id = ?", (task,)).fetchone()[0] == w.type


def test_REGRESSION_deleting_classification_still_detaches_instead_of_blocking(populated):
    """Category/subject/priority/status label are labels (ON DELETE SET NULL): the hardening only changed work_type."""
    s, w = populated
    conn = s.conn
    # subjects: the child first (parent_id RESTRICT), the work keeps living
    task_subject = store.insert(s, "task", {"title": "נושא", "title_norm": "נושא", "subject_id": w.subject_child}, kind="task")
    with tx(conn):
        conn.execute("UPDATE project SET subject_id = NULL WHERE subject_id = ?", (w.subject_child,))
        conn.execute("DELETE FROM subject WHERE id = ?", (w.subject_child,))
    assert conn.execute("SELECT subject_id FROM task WHERE id = ?", (task_subject,)).fetchone()[0] is None
    for table, column in (("category", "category_id"), ("priority_level", "priority_id"), ("status_label", "status_label_id")):
        ident = {"category": w.cat, "priority_level": w.prio, "status_label": w.status}[table]
        conn.execute("DELETE FROM " + table + " WHERE id = ?", (ident,))  # noqa: S608 (fixed names)
        assert conn.execute("SELECT " + column + " FROM task WHERE id = ?", (w.task,)).fetchone()[0] is None  # noqa: S608
    assert conn.execute("SELECT state FROM task WHERE id = ?", (w.task,)).fetchone()[0] == "in_progress"
    assert conn.execute("SELECT work_type_id FROM task WHERE id = ?", (w.task,)).fetchone()[0] == w.type


def test_REGRESSION_hard_delete_of_work_without_history_still_works_and_takes_its_dependents_along(bare_session):
    s = bare_session
    conn = s.conn
    parent = store.insert(s, "project", store.add_norm({"name": "אב"}), kind="project")
    child = store.insert(s, "project", store.add_norm({"name": "בן", "parent_id": parent}), kind="project")
    task = store.insert(s, "task", {"title": "משימה", "title_norm": "משימה", "project_id": child}, kind="task")
    other = store.insert(s, "task", {"title": "אחרת", "title_norm": "אחרת"}, kind="task")
    person = people.create_person(s, "אחראי")
    tag = cl.create_tag(s, "תגית")
    store.insert(s, "step", {"task_id": task, "name": "צעד"}, kind="step")
    for ident, kind in ((task, "task"), (child, "project")):
        store.insert(s, "comment", {"entity_kind": kind, "entity_id": ident, "author_label": "a", "body": "x"}, kind="comment")
    conn.execute("INSERT INTO task_member(task_id, person_id, role, created_at) VALUES (?,?, 'owner', ?)", (task, person, NOW))
    conn.execute("INSERT INTO task_tag(task_id, tag_id) VALUES (?,?)", (task, tag))
    conn.execute("INSERT INTO task_dependency(predecessor_id, successor_id) VALUES (?,?)", (task, other))
    conn.execute("INSERT INTO project_relation(project_id, related_id) VALUES (?,?)", (parent, child))
    dl.set_policy(s, "task", task, 1, 1)
    with pytest.raises(sqlite3.IntegrityError):  # tasks of a project, children of a project: still RESTRICT
        conn.execute("DELETE FROM project WHERE id = ?", (child,))
    with tx(conn):
        dl.clear_policy(s, "task", task)  # what the deadline service documents for services that hard-delete
        conn.execute("DELETE FROM task WHERE id = ?", (task,))
        conn.execute("DELETE FROM project WHERE id = ?", (child,))
        conn.execute("DELETE FROM project WHERE id = ?", (parent,))
    assert count(conn, "comment") == 0 and count(conn, "step") == 0 and count(conn, "task_member") == 0
    assert count(conn, "task_tag") == 0 and count(conn, "task_dependency") == 0 and count(conn, "project_relation") == 0
    assert count(conn, "task") == 1 and count(conn, "deadline_policy") == 0
    people.delete_person(s, person)  # no reference left


def test_REGRESSION_discarding_a_draft_deleting_drafts_children_and_a_never_published_definition_still_work(bare_session):
    s = bare_session
    conn = s.conn
    definition = wd.create_definition(s, "טיוטה בלבד")
    draft = wd.ensure_draft(s, definition)
    stage = wd.add_stage(s, draft, "ראשון", stage_key="first")
    wd.add_gate(s, stage, "שער")
    wd.add_deliverable(s, stage, "תוצר")
    wd.add_step_template(s, stage, "צעד", weight=2.0)
    wd.discard_draft(s, definition)
    assert count(conn, "workflow_version") == 0 and count(conn, "stage_def") == 0 and count(conn, "gate_def") == 0
    draft = wd.ensure_draft(s, definition)
    wd.add_stage(s, draft, "שוב", stage_key="again")
    with tx(conn):  # a never-published definition may be deleted outright (only drafts, nothing pinned)
        conn.execute("DELETE FROM workflow_definition WHERE id = ?", (definition,))
    assert count(conn, "workflow_version") == 0 and count(conn, "stage_def") == 0


def test_REGRESSION_replacing_a_draft_row_and_plain_upserts_on_unguarded_tables_still_work(bare_session):
    """The REPLACE guards must leave drafts and ordinary configuration tables editable by REPLACE / upsert."""
    s = bare_session
    conn = s.conn
    definition = wd.create_definition(s, "תהליך")
    draft = wd.ensure_draft(s, definition)
    stage = wd.add_stage(s, draft, "ראשון", stage_key="first")
    tpl = wd.add_step_template(s, stage, "צעד", weight=1.0)
    row = conn.execute("SELECT * FROM step_template WHERE id = ?", (tpl,)).fetchone()
    conn.execute("INSERT OR REPLACE INTO step_template(id, uid, version_id, stage_id, name, weight, position) VALUES (?,?,?,?,?,?,?)",
                 (tpl, row["uid"], draft, stage, "צעד מוחלף", 4.0, 1))
    assert conn.execute("SELECT name, weight FROM step_template WHERE id = ?", (tpl,)).fetchone()[:] == ("צעד מוחלף", 4.0)
    conn.execute("INSERT OR REPLACE INTO workspace_setting(key, value_json) VALUES ('a', '1')")
    conn.execute("INSERT OR REPLACE INTO workspace_setting(key, value_json) VALUES ('a', '2')")
    conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('b', '1') ON CONFLICT(key) DO UPDATE SET value_json = '3'")
    conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES ('b', '1') ON CONFLICT(key) DO UPDATE SET value_json = '3'")
    conn.execute("INSERT OR REPLACE INTO deadline_policy(scope, scope_id, created_at, updated_at) VALUES ('workspace', NULL, ?, ?)", (NOW, NOW))
    dl.set_policy(s, "workspace", None, 2, 2)
    store_value = {r[0]: r[1] for r in conn.execute("SELECT key, value_json FROM workspace_setting")}
    assert store_value == {"a": "2", "b": "3"}
    conn.execute("INSERT OR IGNORE INTO task_tag(task_id, tag_id) SELECT 1, 1 WHERE 0")  # plain IGNORE syntax is fine


# ============================================================================================ services never leak raw errors

ODD_TEXTS = [
    w + part
    for w in ("", "\t", "\n", "\u00a0", "\u2003", "\u3000", "\u200b", "\u200f", "\u202b", "\x1c", "\x85", "\u2028", "\ufeff",
              "\u180e", "\u1680", "\u2060")
    for part in ("", "א", "אב ", " אב")
] + ["א\x00ב", "\x00א", "'", '"', "--", ";", "%", "אבג" * 120, "\U0001F600", "e\u0301", "\ud7ff", "ﬁ", "İ"]


def _odd_texts():
    seen, out = set(), []
    for text in ODD_TEXTS:
        if text not in seen:
            seen.add(text)
            out.append(text)
    return out


def test_REGRESSION_no_service_leaks_a_raw_database_error_for_odd_but_storable_text(bare_session):
    """Whatever the tightened CHECKs (blank = any Unicode whitespace, machine keys, JSON objects ...) refuse must have
    been refused by the service first: for every text, the service either stores it or raises its own
    ValidationError - never ``sqlite3.IntegrityError``."""
    s = bare_session
    type_id = wt.create_work_type(s, "בסיס")
    choice_field = wt.create_field(s, type_id, "בחירה", "choice")
    text_field = wt.create_field(s, type_id, "טקסט", "longtext")
    task = store.insert(s, "task", {"title": "T", "title_norm": "t", "work_type_id": type_id}, kind="task")
    definition = wd.create_definition(s, "תהליך")
    draft = wd.ensure_draft(s, definition)
    stage = wd.add_stage(s, draft, "ראשון")
    counter = iter(range(10_000))

    def n() -> int:
        return next(counter)

    actions = {
        "person": lambda v: people.create_person(s, v or "x", email=None, notes=v, department=v, role_title=v),
        "category": lambda v: cl.create_category(s, v),
        "tag": lambda v: cl.create_tag(s, v),
        "subject": lambda v: cl.create_subject(s, v),
        "status": lambda v: cl.create_status_label(s, v, "in_progress"),
        "work type": lambda v: wt.create_work_type(s, v, description=v),
        "field": lambda v: wt.create_field(s, type_id, v, "text", help_text=v, unit=v),
        "choice": lambda v: wt.add_choice(s, choice_field, v),
        "text value": lambda v: wt.set_values(s, "task", task, {text_field: v}),
        "definition": lambda v: wd.create_definition(s, v, v),
        "stage": lambda v: wd.add_stage(s, draft, v, description=v, owner_label=v, reviewer_label=v, entry_criteria=v,
                                        exit_criteria=v),
        "gate": lambda v: wd.add_gate(s, stage, v, approver_label=v),
        "deliverable": lambda v: wd.add_deliverable(s, stage, v),
        "step template": lambda v: wd.add_step_template(s, stage, v),
        "comment": lambda v: store.insert(s, "comment", {"entity_kind": "task", "entity_id": task, "author_label": v or "x", "body": v}, kind="comment"),
    }
    leaked = []
    for label, action in actions.items():
        for text in _odd_texts():
            try:
                action(text)
            except (ValidationError, RMError):
                continue
            except sqlite3.IntegrityError as exc:  # the tightened CHECKs beat the service: a gap
                leaked.append((label, repr(text[:12]), str(exc)[:60]))
            except ValueError:
                continue  # NUL/surrogates refused by the driver-level guard of some paths (not a database refusal)
    # ``comment`` has no service, so a blank body reaching the CHECK is the expected refusal for it
    leaked = [item for item in leaked if item[0] != "comment"]
    assert not leaked, leaked[:10]


def test_REGRESSION_weights_and_numbers_the_services_accept_are_stored(bare_session):
    s = bare_session
    definition = wd.create_definition(s, "משקלים")
    draft = wd.ensure_draft(s, definition)
    stage = wd.add_stage(s, draft, "ראשון")
    for weight in (5e-324, 1e-300, 0.5, 1, 1e14, 1e15, 1e100, 1.7976931348623157e308):
        wd.add_step_template(s, stage, f"צעד {weight!r}", weight=weight)
    type_id = wt.create_work_type(s, "מספרים")
    number = wt.create_field(s, type_id, "מספר", "number")
    task = store.insert(s, "task", {"title": "T", "title_norm": "t", "work_type_id": type_id}, kind="task")
    for value in (0, -1.5, 1e300, 5e-324):
        wt.set_values(s, "task", task, {number: value})
        assert wt.get_values(s.conn, "task", task)[number] == value


# ============================================================================== idempotent SQL on guarded tables
#
# ``INSERT OR IGNORE`` / ``ON CONFLICT DO NOTHING`` / ``ON CONFLICT DO UPDATE`` are the idiomatic way for a seed, an
# importer or a repair script to be re-runnable. On an unguarded table (category, workspace_setting, meta) they work as
# SQL defines them. The BEFORE INSERT "no replace" guards of field_definition, field_choice and workflow_instance raise
# for every duplicate no matter which conflict clause the statement carries (a trigger cannot see the clause), so the
# same statements abort there. No current service writes this way, which is why this is a minor finding, but the
# behaviour of the idiom differs from table to table for no integrity reason: ignoring a duplicate or updating the
# label of an existing choice destroys nothing.


def _idempotency_world() -> types.SimpleNamespace:
    conn = memory_connection()
    mig.migrate(conn)
    w = types.SimpleNamespace(conn=conn)
    with tx(conn):
        w.type = raw(conn, "work_type", name="סוג")
        w.field = raw(conn, "field_definition", uid="f-one", work_type_id=w.type, key="pick", label="בחירה",
                      data_type="choice")
        w.choice = raw(conn, "field_choice", uid="c-one", field_id=w.field, key="k1", label="ראשון")
        w.task = raw(conn, "task", title="משימה")
        definition = raw(conn, "workflow_definition", name="זרימה")
        version = raw(conn, "workflow_version", definition_id=definition, version_no=1)
        raw(conn, "stage_def", version_id=version, stage_key="a", name="א", is_initial=1, is_terminal=1, position=1)
        conn.execute("UPDATE workflow_version SET status = 'published', published_at = ? WHERE id = ?", (NOW, version))
        w.version = version
        w.instance = raw(conn, "workflow_instance", uid="i-one", task_id=w.task, version_id=version, started_at=NOW)
    return w


_CHOICE_COLUMNS = "(uid, field_id, key, label, created_at, updated_at)"
_FIELD_COLUMNS = "(uid, work_type_id, key, label, data_type, created_at, updated_at)"
_INSTANCE_COLUMNS = "(uid, task_id, version_id, started_at, created_at, updated_at)"

# (id, statement builder, what must hold afterwards)
_IDEMPOTENT = [
    ("choice or-ignore duplicate key",
     lambda w: (f"INSERT OR IGNORE INTO field_choice {_CHOICE_COLUMNS} VALUES ('c-two', ?, 'k1', 'שני', ?, ?)",
                (w.field, NOW, NOW)),
     lambda w: ("SELECT COUNT(*), MIN(label) FROM field_choice", (1, "ראשון"))),
    ("choice or-ignore duplicate uid",
     lambda w: (f"INSERT OR IGNORE INTO field_choice {_CHOICE_COLUMNS} VALUES ('c-one', ?, 'k2', 'שני', ?, ?)",
                (w.field, NOW, NOW)),
     lambda w: ("SELECT COUNT(*), MIN(label) FROM field_choice", (1, "ראשון"))),
    ("choice on-conflict-do-nothing uid",
     lambda w: (f"INSERT INTO field_choice {_CHOICE_COLUMNS} VALUES ('c-one', ?, 'k2', 'שני', ?, ?) "
                "ON CONFLICT (uid) DO NOTHING", (w.field, NOW, NOW)),
     lambda w: ("SELECT COUNT(*), MIN(label) FROM field_choice", (1, "ראשון"))),
    ("choice upsert by uid updates the label",
     lambda w: (f"INSERT INTO field_choice {_CHOICE_COLUMNS} VALUES ('c-one', ?, 'k1', 'חדש', ?, ?) "
                "ON CONFLICT (uid) DO UPDATE SET label = excluded.label", (w.field, NOW, NOW)),
     lambda w: ("SELECT COUNT(*), MIN(label) FROM field_choice", (1, "חדש"))),
    ("choice upsert by (field_id, key) updates the label",
     lambda w: (f"INSERT INTO field_choice {_CHOICE_COLUMNS} VALUES ('c-new', ?, 'k1', 'חדש', ?, ?) "
                "ON CONFLICT (field_id, key) DO UPDATE SET label = excluded.label", (w.field, NOW, NOW)),
     lambda w: ("SELECT COUNT(*), MIN(label) FROM field_choice", (1, "חדש"))),
    ("field or-ignore duplicate key",
     lambda w: (f"INSERT OR IGNORE INTO field_definition {_FIELD_COLUMNS} VALUES ('f-two', ?, 'pick', 'אחר', 'text', ?, ?)",
                (w.type, NOW, NOW)),
     lambda w: ("SELECT COUNT(*), MIN(label) FROM field_definition", (1, "בחירה"))),
    ("field upsert by uid updates the label",
     lambda w: (f"INSERT INTO field_definition {_FIELD_COLUMNS} VALUES ('f-one', ?, 'pick', 'תווית חדשה', 'choice', ?, ?) "
                "ON CONFLICT (uid) DO UPDATE SET label = excluded.label", (w.type, NOW, NOW)),
     lambda w: ("SELECT COUNT(*), MIN(label) FROM field_definition", (1, "תווית חדשה"))),
    ("instance or-ignore a second instance for the same task",
     lambda w: (f"INSERT OR IGNORE INTO workflow_instance {_INSTANCE_COLUMNS} VALUES ('i-two', ?, ?, ?, ?, ?)",
                (w.task, w.version, NOW, NOW, NOW)),
     lambda w: ("SELECT COUNT(*), MIN(uid) FROM workflow_instance", (1, "i-one"))),
    ("instance on-conflict-do-nothing a second instance for the same task",
     lambda w: (f"INSERT INTO workflow_instance {_INSTANCE_COLUMNS} VALUES ('i-three', ?, ?, ?, ?, ?) "
                "ON CONFLICT DO NOTHING", (w.task, w.version, NOW, NOW, NOW)),
     lambda w: ("SELECT COUNT(*), MIN(uid) FROM workflow_instance", (1, "i-one"))),
]


@pytest.mark.parametrize("label, statement, expected", _IDEMPOTENT, ids=[item[0] for item in _IDEMPOTENT])
def test_or_ignore_and_upsert_still_mean_what_sql_says_on_guarded_tables(label, statement, expected):
    w = _idempotency_world()
    sql, params = statement(w)
    check_sql, want = expected(w)
    # the same idiom on an unguarded table behaves as SQL defines it (the control that makes the contrast fair)
    w.conn.execute("INSERT INTO workspace_setting (key, value_json) VALUES ('k', '1')")
    assert w.conn.execute("INSERT OR IGNORE INTO workspace_setting (key, value_json) VALUES ('k', '2')").rowcount == 0
    # the guarded table must honour the conflict clause too: no exception, duplicate skipped / row updated in place
    w.conn.execute(sql, params)
    assert tuple(w.conn.execute(check_sql).fetchone()) == want
    # and nothing else moved: the original row keeps its id (no delete + re-insert, so no cascade)
    assert w.conn.execute("SELECT id FROM field_definition").fetchone()[0] == w.field
    assert w.conn.execute("SELECT COUNT(*) FROM workflow_instance").fetchone()[0] == 1
