"""Work types, custom field definitions, choices, validation rules and generated-UI metadata (service layer)."""

from __future__ import annotations

import ast
import dataclasses
import json
import re
import sqlite3
from pathlib import Path

import pytest
from helpers_worktypes import (
    audit_count,
    audit_ops,
    audit_rows,
    changes_of,
    count_rows,
    make_category,
    make_choice_field,
    make_field,
    make_person,
    make_project,
    make_task,
    make_type,
    make_workflow,
    refuses,
    unique,
)

from researchmanager.core import store
from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.core.constants import FIELD_TYPES, PROGRESS_MODES
from researchmanager.errors import ReadOnlyWorkspace
from researchmanager.i18n import t
from researchmanager.i18n.he import STRINGS

MODULE = Path(wt.__file__)
HEBREW = re.compile(r"[א-ת]")


def test_full_lifecycle(session):
    """A user builds a type, uses it on records, evolves it, copies it, retires it and brings it back."""
    conn = session.conn
    flow = make_workflow(session)
    wid = wt.create_work_type(session, "ניהול ניסויים אישי", applies_task=True, applies_project=True, icon="flask")
    wt.set_default_workflow(session, wid, flow)
    question = wt.create_field(session, wid, "שאלת מחקר", "longtext", required=True)
    runs = wt.create_field(session, wid, "מספר חזרות", "number", unit="חזרות", rules={"min": 1, "max": 50}, default=3)
    method, options = make_choice_field(session, wid, ["ידני", "אוטומטי"], label="שיטה")
    team = wt.create_field(session, wid, "צוות", "multichoice")
    members = [wt.add_choice(session, team, name) for name in ("דנה", "רון", "מיכל")]
    when = wt.create_field(session, wid, "תאריך ביצוע", "date")
    lead = wt.create_field(session, wid, "אחראי", "person")
    approved = wt.create_field(session, wid, "אושר", "bool")
    raw = wt.create_field(session, wid, "קישור לנתונים", "resource")
    note = wt.create_field(session, wid, "הערה", "text")
    assert [s.data_type for s in wt.describe_fields(conn, wid)] == [
        "longtext", "number", "choice", "multichoice", "date", "person", "bool", "resource", "text",
    ]  # fmt: skip

    person = make_person(session)
    task, project = make_task(session, wid), make_project(session, wid)
    wt.apply_defaults(session, "task", task)
    assert [s.id for s in wt.missing_required(conn, "task", task)] == [question]  # required, not yet filled in
    wt.set_values(session, "task", task, {
        question: "האם X משפיע על Y?", method: options[1], team: [members[0], members[2]], when: "2026-04-01",
        lead: person, approved: False, raw: 11, note: "  ראשוני ",
    })  # fmt: skip
    wt.set_values(session, "project", project, {"f1": "שאלה ברמת הפרויקט"})
    wt.require_complete(conn, "task", task)
    values = wt.get_values(conn, "task", task)
    assert values[runs] == 3.0 and values[team] == (members[0], members[2]) and values[note] == "ראשוני"

    wt.update_field(session, runs, label="מספר חזרות מתוכנן", rules={"min": 1, "max": 100})  # evolve the definition
    wt.archive_choice(session, members[1])
    wt.archive_field(session, note)
    assert wt.get_values(conn, "task", task)[note] == "ראשוני"  # history of an archived field stays
    assert note not in [s.id for s in wt.describe_fields(conn, wid)]

    copy_id = wt.duplicate_work_type(session, wid)
    assert [s.label for s in wt.describe_fields(conn, copy_id)][:2] == ["שאלת מחקר", "מספר חזרות מתוכנן"]
    assert [c.label for c in wt.describe_fields(conn, copy_id)[3].choices] == ["דנה", "מיכל"]  # archived choice skipped

    wt.archive_work_type(session, wid)
    assert wid not in [r["id"] for r in wt.list_work_types(conn)] and copy_id in [r["id"] for r in wt.list_work_types(conn)]
    assert wt.get_values(conn, "task", task)[question] == "האם X משפיע על Y?"  # existing records are unaffected
    with refuses("worktype_archived_edit"):
        wt.create_field(session, wid, "חדש", "text")
    wt.restore_work_type(session, wid)
    wt.create_field(session, wid, "חדש", "text")
    assert wt.usage_counts(conn, wid) == {"task": 1, "project": 1, "subproject": 0}
    ops = audit_ops(conn)
    for operation in ("work_type_created", "work_type_workflow_set", "field_created", "choice_added", "field_values_set",
                      "field_updated", "choice_archived", "field_archived", "work_type_duplicated", "work_type_archived",
                      "work_type_restored"):  # fmt: skip
        assert operation in ops, operation


# ============================================================================================ work type creation


def test_create_defaults(session):
    wid = wt.create_work_type(session, "  ניסוי חדש  ")
    row = wt.get_work_type(session.conn, wid)
    assert row["name"] == "ניסוי חדש"
    assert row["name_norm"] == store.norm("ניסוי חדש")
    assert (row["applies_task"], row["applies_project"], row["applies_subproject"]) == (1, 0, 0)
    assert row["default_progress_mode"] == "auto"
    assert row["is_builtin"] == 0 and row["archived_at"] is None and row["default_workflow_id"] is None
    assert row["description"] is None and row["color"] is None and row["icon"] is None
    assert re.fullmatch(r"[0-9a-f]{32}", row["uid"])
    assert audit_ops(session.conn, "work_type", wid) == ["work_type_created"]


def test_create_with_every_attribute(session):
    category = make_category(session)
    wid = wt.create_work_type(
        session, unique(), description="תיאור מלא", applies_task=True, applies_project=True,
        applies_subproject=True, color="#1A2B3C", icon="flask", default_category_id=category,
        default_progress_mode="weighted_steps",
    )  # fmt: skip
    row = wt.get_work_type(session.conn, wid)
    assert row["description"] == "תיאור מלא"
    assert (row["applies_task"], row["applies_project"], row["applies_subproject"]) == (1, 1, 1)
    assert row["color"] == "#1a2b3c"  # stored lower-case
    assert row["icon"] == "flask" and row["default_category_id"] == category
    assert row["default_progress_mode"] == "weighted_steps"


def test_blank_optional_texts_are_stored_as_null(session):
    wid = wt.create_work_type(session, unique(), description="   ", color="  ", icon="")
    row = wt.get_work_type(session.conn, wid)
    assert row["description"] is None and row["color"] is None and row["icon"] is None


def test_sort_order_follows_creation(session):
    first, second = make_type(session), make_type(session)
    assert wt.get_work_type(session.conn, second)["sort_order"] > wt.get_work_type(session.conn, first)["sort_order"]


@pytest.mark.parametrize(("length", "ok"), [(1, True), (199, True), (200, True), (201, False)])
def test_name_length_boundary(session, length, ok):
    name = "א" * length
    if ok:
        assert wt.get_work_type(session.conn, wt.create_work_type(session, name))["name"] == name
    else:
        with refuses("too_long"):
            wt.create_work_type(session, name)


@pytest.mark.parametrize("name", ["", "   ", "\t\n", None])
def test_blank_name_is_required(session, name):
    with refuses("required"):
        wt.create_work_type(session, name)


@pytest.mark.parametrize("name", [5, b"abc", ["x"]])
def test_name_must_be_text(session, name):
    with refuses("invalid_value"):
        wt.create_work_type(session, name)


def test_name_with_nul_is_refused(session):
    with refuses("invalid_value"):
        wt.create_work_type(session, "ab\x00c")


@pytest.mark.parametrize(("length", "ok"), [(5000, True), (5001, False)])
def test_description_length_boundary(session, length, ok):
    if ok:
        wt.create_work_type(session, unique(), description="ת" * length)
    else:
        with refuses("too_long"):
            wt.create_work_type(session, unique(), description="ת" * length)


@pytest.mark.parametrize(
    "flags",
    [
        {"applies_task": False},
        {"applies_task": False, "applies_project": False, "applies_subproject": False},
    ],
)
def test_at_least_one_entity_kind(session, flags):
    with refuses("worktype_applies_none"):
        wt.create_work_type(session, unique(), **flags)


@pytest.mark.parametrize("flag", ["yes", 2, -1, 1.0, None])
def test_flags_must_be_boolean(session, flag):
    with refuses("invalid_value"):
        wt.create_work_type(session, unique(), applies_project=flag)


@pytest.mark.parametrize("color", ["red", "#12345", "#1234567", "#GGGGGG", "123456", "#12 456", 5, "#" + "a" * 40])
def test_invalid_colors(session, color):
    with refuses("invalid_value"):
        wt.create_work_type(session, unique(), color=color)


@pytest.mark.parametrize("icon", ["Flask", "-flask", "flask flask", "מבחנה", "a" * 65, 7, "flask_x"])
def test_invalid_icons(session, icon):
    with refuses("invalid_value"):
        wt.create_work_type(session, unique(), icon=icon)


@pytest.mark.parametrize("icon", ["flask", "chart-bar", "microscope", "route"])
def test_valid_icons(session, icon):
    assert wt.get_work_type(session.conn, wt.create_work_type(session, unique(), icon=icon))["icon"] == icon


@pytest.mark.parametrize("icon", ["a", "9x", "a" * 64, "does-not-exist", "flask-2", "x" * 10])
def test_well_formed_icon_names_outside_the_bundle_are_refused(session, icon):
    """The docstring promises "an icon of the bundled set": ui/icons.py raises FileNotFoundError for any other name,
    so a stored unknown icon would crash rendering."""
    assert icon not in wt.icon_names()
    with refuses("worktype_icon_unknown"):
        wt.create_work_type(session, unique(), icon=icon)
    wid = make_type(session)
    with refuses("worktype_icon_unknown"):
        wt.update_work_type(session, wid, icon=icon)
    assert wt.get_work_type(session.conn, wid)["icon"] is None


def test_icon_names_lists_exactly_the_bundled_svg_files(session):
    from researchmanager import app_paths

    names = wt.icon_names()
    assert names == sorted(names) and len(names) > 50
    assert names == sorted(p.stem for p in app_paths.icons_dir().glob("*.svg"))
    for name in names:  # every bundled icon is accepted, so a picker built from icon_names() can never fail
        assert wt.get_work_type(session.conn, wt.create_work_type(session, unique(), icon=name))["icon"] == name


def test_a_type_keeps_its_icon_when_it_is_re_saved_even_if_the_bundle_changed(session, monkeypatch, tmp_path):
    """An icon a type already holds is not re-validated against the bundle (nothing the user did is wrong)."""
    from researchmanager import app_paths

    wid = wt.create_work_type(session, unique(), icon="flask")
    (tmp_path / "other.svg").write_text("<svg/>", encoding="utf-8")
    monkeypatch.setattr(app_paths, "icons_dir", lambda: tmp_path)
    assert wt.update_work_type(session, wid, icon="flask", description="עודכן") == {
        "description": (None, "עודכן")
    }
    with refuses("worktype_icon_unknown"):
        wt.update_work_type(session, wid, icon="microscope")  # a different icon must be in the (changed) bundle
    assert wt.update_work_type(session, wid, icon="other")["icon"] == ("flask", "other")


def test_icon_names_is_empty_when_the_icon_folder_is_missing(monkeypatch, tmp_path):
    from researchmanager import app_paths

    monkeypatch.setattr(app_paths, "icons_dir", lambda: tmp_path / "missing")
    assert wt.icon_names() == []


@pytest.mark.parametrize("mode", PROGRESS_MODES)
def test_every_progress_mode_is_accepted(session, mode):
    wid = wt.create_work_type(session, unique(), default_progress_mode=mode)
    assert wt.get_work_type(session.conn, wid)["default_progress_mode"] == mode


@pytest.mark.parametrize("mode", ["fast", "", None, 3])
def test_invalid_progress_mode(session, mode):
    with refuses("invalid_value"):
        wt.create_work_type(session, unique(), default_progress_mode=mode)


def test_default_category_must_exist_and_be_live(session):
    with refuses("entity_not_found"):
        wt.create_work_type(session, unique(), default_category_id=99999)
    with refuses("archived_ref"):
        wt.create_work_type(session, unique(), default_category_id=make_category(session, archived=True))
    for bad in (0, -1, True, "1"):
        with refuses("invalid_value"):
            wt.create_work_type(session, unique(), default_category_id=bad)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("בדיקה ייחודית", "בדיקה ייחודית"),
        ("בדיקה ייחודית", "בְּדִיקָה ייחודית"),  # niqqud is ignored
        ("בדיקה ייחודית", "  בדיקה ייחודית  "),
        ("Lab test unique", "LAB TEST UNIQUE"),  # case-insensitive
    ],
    ids=["same", "niqqud", "whitespace", "case"],
)
def test_names_are_unique_among_live_types(session, first, second):
    first_id = wt.create_work_type(session, first)
    with refuses("duplicate_name"):
        wt.create_work_type(session, second)
    assert wt.get_work_type(session.conn, first_id)["name"] == first.strip()


def test_final_letters_fold_for_uniqueness(session):
    wt.create_work_type(session, "מסוף")
    with refuses("duplicate_name"):
        wt.create_work_type(session, "מסופ")


def test_db_unique_index_backs_the_service(session):
    conn = session.conn
    name = unique()
    wt.create_work_type(session, name)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO work_type (uid, name, name_norm, created_at, updated_at) VALUES ('u1', ?, ?, 'x', 'x')",
            (name, store.norm(name)),
        )


def test_archived_names_can_be_reused_but_not_restored_over_a_live_one(session):
    name = unique()
    old = wt.create_work_type(session, name)
    wt.archive_work_type(session, old)
    new = wt.create_work_type(session, name)  # allowed: only live names are unique
    with refuses("duplicate_name"):
        wt.restore_work_type(session, old)
    assert wt.get_work_type(session.conn, old)["archived_at"] is not None
    wt.archive_work_type(session, new)
    wt.restore_work_type(session, old)
    assert wt.get_work_type(session.conn, old)["archived_at"] is None


def test_db_check_requires_an_entity_kind(session):
    wid = make_type(session)
    with pytest.raises(sqlite3.IntegrityError):
        session.conn.execute(
            "UPDATE work_type SET applies_task = 0, applies_project = 0, applies_subproject = 0 WHERE id = ?", (wid,)
        )


# ============================================================================================ work type update


def test_update_changes_and_audits(session):
    wid = make_type(session)
    category = make_category(session)
    diff = wt.update_work_type(
        session, wid, name="שם חדש", description="תיאור", color="#ABCDEF", icon="flask",
        default_category_id=category, default_progress_mode="manual", applies_project=True,
    )  # fmt: skip
    assert set(diff) == {
        "name", "name_norm", "description", "color", "icon", "default_category_id", "default_progress_mode",
        "applies_project",
    }  # fmt: skip
    row = wt.get_work_type(session.conn, wid)
    assert row["name"] == "שם חדש" and row["name_norm"] == store.norm("שם חדש") and row["color"] == "#abcdef"
    assert row["applies_project"] == 1 and row["updated_at"] >= row["created_at"]
    audit = audit_rows(session.conn, "work_type", wid, "work_type_updated")
    assert len(audit) == 1
    changes = changes_of(audit[0])
    assert changes["name"][1] == "שם חדש" and "name_norm" not in changes and "updated_at" not in changes


def test_update_without_changes_writes_nothing(session):
    wid = make_type(session, "שם קבוע")
    before = audit_count(session.conn)
    assert wt.update_work_type(session, wid, name="שם קבוע", color=None) == {}
    assert wt.update_work_type(session, wid) == {}
    assert audit_count(session.conn) == before


def test_update_can_clear_optional_attributes(session):
    category = make_category(session)
    wid = make_type(session, color="#112233", icon="flask", description="x", default_category_id=category)
    wt.update_work_type(session, wid, color=None, icon=None, description=None, default_category_id=None)
    row = wt.get_work_type(session.conn, wid)
    assert row["color"] is None and row["icon"] is None and row["description"] is None
    assert row["default_category_id"] is None


def test_update_rename_collision_and_self_rename(session):
    first, second = make_type(session, "Alpha lab"), make_type(session, "Beta lab")
    with refuses("duplicate_name"):
        wt.update_work_type(session, second, name="  ALPHA LAB ")
    wt.update_work_type(session, first, name="ALPHA LAB")  # a case-only change of its own name is fine
    assert wt.get_work_type(session.conn, first)["name"] == "ALPHA LAB"
    assert wt.get_work_type(session.conn, second)["name"] == "Beta lab"


def test_update_rejects_unknown_attribute_and_bad_values(session):
    wid = make_type(session)
    with pytest.raises(ValueError, match="unknown work type attribute"):
        wt.update_work_type(session, wid, is_builtin=1)
    with pytest.raises(ValueError, match="unknown work type attribute"):
        wt.update_work_type(session, wid, archived_at="2026-01-01")
    with refuses("required"):
        wt.update_work_type(session, wid, name=" ")
    with refuses("invalid_value"):
        wt.update_work_type(session, wid, color="blue")
    with refuses("invalid_value"):
        wt.update_work_type(session, wid, sort_order=-1)
    with refuses("invalid_value"):
        wt.update_work_type(session, wid, sort_order=True)
    wt.update_work_type(session, wid, sort_order=0)
    assert wt.get_work_type(session.conn, wid)["sort_order"] == 0


def test_update_missing_type(session):
    with refuses("entity_not_found"):
        wt.update_work_type(session, 99999, name="x")


def test_update_keeps_an_archived_default_category_but_refuses_a_new_archived_one(session):
    category = make_category(session)
    wid = make_type(session, default_category_id=category)
    session.conn.execute("UPDATE category SET archived_at = ? WHERE id = ?", (store.now(), category))
    wt.update_work_type(session, wid, description="עדכון שאינו נוגע בקטגוריה", default_category_id=category)
    with refuses("archived_ref"):
        wt.update_work_type(session, wid, default_category_id=make_category(session, archived=True))


def test_update_applies_none_is_refused(session):
    wid = make_type(session)
    with refuses("worktype_applies_none"):
        wt.update_work_type(session, wid, applies_task=False)


@pytest.mark.parametrize(
    ("kind", "column"),
    [("task", "applies_task"), ("project", "applies_project"), ("subproject", "applies_subproject")],
)
def test_entity_kind_cannot_be_dropped_while_records_use_the_type(session, kind, column):
    wid = make_type(session, applies_task=True, applies_project=True, applies_subproject=True)
    if kind == "task":
        make_task(session, wid)
    elif kind == "project":
        make_project(session, wid)
    else:
        make_project(session, wid, parent_id=make_project(session))
    with refuses("worktype_applies_in_use") as info:
        wt.update_work_type(session, wid, **{column: False})
    assert t("worktype.entity." + kind) in info.value.user_message()
    assert wt.get_work_type(session.conn, wid)[column] == 1


def test_entity_kind_can_be_dropped_when_unused_or_when_only_other_kinds_use_it(session):
    wid = make_type(session, applies_task=True, applies_project=True, applies_subproject=True)
    make_project(session, wid, parent_id=make_project(session))  # only a subproject uses it
    wt.update_work_type(session, wid, applies_project=False, applies_task=False)  # neither is used
    row = wt.get_work_type(session.conn, wid)
    assert (row["applies_task"], row["applies_project"], row["applies_subproject"]) == (0, 0, 1)
    with refuses("worktype_applies_none"):
        wt.update_work_type(session, wid, applies_subproject=False)


def test_archived_records_still_pin_the_applicability(session):
    wid = make_type(session, applies_project=True)
    make_task(session, wid, archived=True)
    with refuses("worktype_applies_in_use"):
        wt.update_work_type(session, wid, applies_task=False)


def test_usage_counts(session):
    wid = make_type(session, applies_task=True, applies_project=True, applies_subproject=True)
    assert wt.usage_counts(session.conn, wid) == {"task": 0, "project": 0, "subproject": 0}
    make_task(session, wid)
    make_task(session, wid, archived=True)
    parent = make_project(session, wid)
    make_project(session, wid, parent_id=parent)
    make_project(session, None, parent_id=parent)
    assert wt.usage_counts(session.conn, wid) == {"task": 2, "project": 1, "subproject": 1}
    with refuses("entity_not_found"):
        wt.usage_counts(session.conn, 99999)


# ============================================================================================ archive / restore / list


def test_archive_and_restore_cycle(session):
    wid = make_type(session)
    wt.archive_work_type(session, wid)
    assert wt.get_work_type(session.conn, wid)["archived_at"] is not None
    wt.archive_work_type(session, wid)  # idempotent: no second audit row
    wt.restore_work_type(session, wid)
    assert wt.get_work_type(session.conn, wid)["archived_at"] is None
    wt.restore_work_type(session, wid)  # idempotent
    assert audit_ops(session.conn, "work_type", wid) == ["work_type_created", "work_type_archived", "work_type_restored"]


def test_archive_and_restore_missing_type(session):
    with refuses("entity_not_found"):
        wt.archive_work_type(session, 99999)
    with refuses("entity_not_found"):
        wt.restore_work_type(session, 99999)


def test_archived_type_stays_readable_for_existing_records(session):
    wid = make_type(session)
    field_id, choices = make_choice_field(session, wid)
    task = make_task(session, wid)
    wt.set_values(session, "task", task, {field_id: choices[0]})
    wt.archive_work_type(session, wid)
    assert wt.get_work_type(session.conn, wid)["archived_at"] is not None
    assert [s.id for s in wt.describe_fields(session.conn, wid)] == [field_id]
    assert wt.get_values(session.conn, "task", task) == {field_id: choices[0]}
    assert session.conn.execute("SELECT work_type_id FROM task WHERE id = ?", (task,)).fetchone()[0] == wid
    # values of existing records can still be edited (this is data entry, not type editing)
    wt.set_values(session, "task", task, {field_id: choices[1]})
    assert wt.get_values(session.conn, "task", task) == {field_id: choices[1]}


def test_archived_type_is_not_editable_until_restored(session):
    wid = make_type(session)
    field_id, choices = make_choice_field(session, wid)
    wt.archive_work_type(session, wid)
    edits = [
        lambda: wt.update_work_type(session, wid, name="חדש"),
        lambda: wt.set_default_workflow(session, wid, None),
        lambda: wt.create_field(session, wid, "חדש", "text"),
        lambda: wt.update_field(session, field_id, label="חדש"),
        lambda: wt.archive_field(session, field_id),
        lambda: wt.restore_field(session, field_id),
        lambda: wt.reorder_fields(session, wid, [field_id]),
        lambda: wt.add_choice(session, field_id, "חדש"),
        lambda: wt.rename_choice(session, choices[0], "חדש"),
        lambda: wt.recolor_choice(session, choices[0], "#112233"),
        lambda: wt.archive_choice(session, choices[0]),
        lambda: wt.restore_choice(session, choices[0]),
        lambda: wt.reorder_choices(session, field_id, choices),
    ]
    for edit in edits:
        with refuses("worktype_archived_edit"):
            edit()
    wt.restore_work_type(session, wid)
    wt.update_work_type(session, wid, name="חדש לגמרי")  # editable again


def test_list_work_types_filters_and_order(bare_session):
    session = bare_session
    a = make_type(session, "ב סוג", applies_task=True)
    b = make_type(session, "א סוג", applies_task=False, applies_project=True)
    c = make_type(session, "ג סוג", applies_task=False, applies_subproject=True)
    d = make_type(session, "ד סוג", applies_task=True, applies_project=True, applies_subproject=True)
    wt.archive_work_type(session, d)

    def ids(**kwargs):
        return [r["id"] for r in wt.list_work_types(session.conn, **kwargs)]

    assert ids() == [a, b, c]  # creation order (sort_order), archived hidden
    assert ids(include_archived=True) == [a, b, c, d]
    assert ids(applies_to="task") == [a]
    assert ids(applies_to="project") == [b]
    assert ids(applies_to="subproject") == [c]
    assert ids(applies_to="task", include_archived=True) == [a, d]
    wt.update_work_type(session, c, sort_order=0)
    assert ids() == [c, a, b]
    with refuses("invalid_value"):
        wt.list_work_types(session.conn, applies_to="epic")


def test_list_ties_break_by_name(bare_session):
    session = bare_session
    first, second = make_type(session, "תתת"), make_type(session, "אאא")
    wt.update_work_type(session, first, sort_order=5)
    wt.update_work_type(session, second, sort_order=5)
    assert [r["name"] for r in wt.list_work_types(session.conn)] == ["אאא", "תתת"]


def test_get_work_type_missing(session):
    with refuses("entity_not_found"):
        wt.get_work_type(session.conn, 99999)


# ============================================================================================ default workflow


def test_set_and_clear_default_workflow(session):
    wid, flow = make_type(session), make_workflow(session)
    wt.set_default_workflow(session, wid, flow)
    assert wt.get_work_type(session.conn, wid)["default_workflow_id"] == flow
    row = audit_rows(session.conn, "work_type", wid, "work_type_workflow_set")[0]
    assert changes_of(row) == {"default_workflow_id": [None, flow]}
    wt.set_default_workflow(session, wid, flow)  # unchanged: no extra audit row
    assert len(audit_rows(session.conn, "work_type", wid, "work_type_workflow_set")) == 1
    wt.set_default_workflow(session, wid, None)
    assert wt.get_work_type(session.conn, wid)["default_workflow_id"] is None


def test_default_workflow_must_exist_and_be_live(session):
    wid = make_type(session)
    with refuses("entity_not_found"):
        wt.set_default_workflow(session, wid, 99999)
    with refuses("archived_ref"):
        wt.set_default_workflow(session, wid, make_workflow(session, archived=True))
    for bad in (0, -3, True, "1", 1.5):
        with refuses("invalid_value"):
            wt.set_default_workflow(session, wid, bad)
    with refuses("entity_not_found"):
        wt.set_default_workflow(session, 99999, None)
    assert wt.get_work_type(session.conn, wid)["default_workflow_id"] is None


# ============================================================================================ duplicate


def _rich_type(session):
    """A type exercising everything duplicate must carry over; returns ids."""
    category, flow = make_category(session), make_workflow(session)
    wid = wt.create_work_type(
        session, "סוג עשיר", description="תיאור", applies_task=True, applies_project=True, color="#112233",
        icon="flask", default_category_id=category, default_progress_mode="equal_steps",
    )  # fmt: skip
    wt.set_default_workflow(session, wid, flow)
    session.conn.execute("UPDATE work_type SET is_builtin = 1 WHERE id = ?", (wid,))
    number = wt.create_field(
        session, wid, "מספר דגימות", "number", help_text="כמה", unit="יח׳", required=True, default=5,
        rules={"min": 0, "max": 10}, key="samples",
    )  # fmt: skip
    kind, kind_choices = make_choice_field(session, wid, ["א", "ב", "ג"], label="סוג מדידה")
    wt.recolor_choice(session, kind_choices[0], "#ff0000")
    wt.update_field(session, kind, default="c2")
    tags, tag_choices = make_choice_field(session, wid, ["x", "y"], multi=True, label="תגיות מדידה")
    wt.update_field(session, tags, default=["c1", "c2"])
    wt.archive_choice(session, kind_choices[2])  # archived choice must not be copied
    dead = make_field(session, wid, "text", "שדה ישן")
    wt.archive_field(session, dead)  # archived field must not be copied
    return {"type": wid, "category": category, "flow": flow, "number": number, "kind": kind, "tags": tags}


def test_duplicate_copies_attributes_fields_and_choices(session):
    ids = _rich_type(session)
    conn = session.conn
    copy_id = wt.duplicate_work_type(session, ids["type"])
    src, copy = wt.get_work_type(conn, ids["type"]), wt.get_work_type(conn, copy_id)
    assert copy_id != ids["type"] and copy["uid"] != src["uid"]
    assert copy["name"] == t("worktype.copy_name", name="סוג עשיר")
    for column in (
        "description", "applies_task", "applies_project", "applies_subproject", "color", "icon",
        "default_category_id", "default_progress_mode", "default_workflow_id",
    ):  # fmt: skip
        assert copy[column] == src[column], column
    assert copy["is_builtin"] == 0 and copy["archived_at"] is None
    assert copy["sort_order"] > src["sort_order"]

    src_fields, copy_fields = wt.describe_fields(conn, ids["type"]), wt.describe_fields(conn, copy_id)
    assert len(src_fields) == len(copy_fields) == 3  # the archived field is not copied
    all_ids = {s.id for s in src_fields} | {s.id for s in copy_fields}
    assert len(all_ids) == 6  # new ids
    assert len({s.uid for s in src_fields} | {s.uid for s in copy_fields}) == 6  # new uids
    for old, new in zip(src_fields, copy_fields, strict=True):
        assert new.work_type_id == copy_id
        for attr in ("key", "label", "help", "data_type", "unit", "required", "default", "rules", "position"):
            assert getattr(new, attr) == getattr(old, attr), attr
        assert [(c.key, c.label, c.color, c.position) for c in new.choices] == [
            (c.key, c.label, c.color, c.position) for c in old.choices
        ]
        assert {c.id for c in new.choices}.isdisjoint({c.id for c in old.choices})
        assert {c.uid for c in new.choices}.isdisjoint({c.uid for c in old.choices})
    kind_copy = next(s for s in copy_fields if s.label == "סוג מדידה")
    assert [c.label for c in kind_copy.choices] == ["א", "ב"]  # archived choice left out
    assert kind_copy.default == "c2" and kind_copy.choice("c2") is not None
    assert next(s for s in copy_fields if s.key == "samples").default == 5
    assert audit_ops(conn, "work_type", copy_id) == ["work_type_created", "work_type_duplicated"]
    dup_row = audit_rows(conn, "work_type", copy_id, "work_type_duplicated")[0]
    assert changes_of(dup_row) == {"source_id": [None, ids["type"]], "fields": [None, 3]}


def test_duplicate_is_independent_from_the_source(session):
    ids = _rich_type(session)
    copy_id = wt.duplicate_work_type(session, ids["type"])
    copy_fields = wt.describe_fields(session.conn, copy_id)
    target = next(s for s in copy_fields if s.data_type == "choice")
    wt.add_choice(session, target.id, "חדש בעותק")
    wt.update_field(session, target.id, label="שונה בעותק")
    wt.archive_field(session, next(s for s in copy_fields if s.key == "samples").id)
    source_fields = wt.describe_fields(session.conn, ids["type"])
    assert [s.label for s in source_fields] == ["מספר דגימות", "סוג מדידה", "תגיות מדידה"]
    assert [c.label for c in source_fields[1].choices] == ["א", "ב"]


def test_duplicate_names_are_made_unique(session):
    wid = make_type(session, "מקור")
    first, second, third = (wt.duplicate_work_type(session, wid) for _ in range(3))
    names = [wt.get_work_type(session.conn, i)["name"] for i in (first, second, third)]
    assert names == ["העתק של מקור", "העתק של מקור (2)", "העתק של מקור (3)"]
    nested = wt.duplicate_work_type(session, first)
    assert wt.get_work_type(session.conn, nested)["name"] == "העתק של העתק של מקור"


def test_duplicate_with_explicit_name(session):
    wid = make_type(session)
    copy_id = wt.duplicate_work_type(session, wid, name="  שם מפורש ")
    assert wt.get_work_type(session.conn, copy_id)["name"] == "שם מפורש"
    with refuses("duplicate_name"):
        wt.duplicate_work_type(session, wid, name="שם מפורש")
    with refuses("required"):
        wt.duplicate_work_type(session, wid, name="  ")
    with refuses("too_long"):
        wt.duplicate_work_type(session, wid, name="ת" * 201)


def test_duplicate_name_stays_within_the_name_limit(session):
    wid = make_type(session, "ש" * 200)
    first = wt.duplicate_work_type(session, wid)
    second = wt.duplicate_work_type(session, wid)
    names = [wt.get_work_type(session.conn, i)["name"] for i in (first, second)]
    assert all(len(n) <= 200 for n in names) and names[0] != names[1]


def test_duplicate_drops_links_that_are_no_longer_live(session):
    category, flow = make_category(session), make_workflow(session)
    wid = make_type(session, default_category_id=category)
    wt.set_default_workflow(session, wid, flow)
    session.conn.execute("UPDATE category SET archived_at = ? WHERE id = ?", (store.now(), category))
    session.conn.execute("UPDATE workflow_definition SET archived_at = ? WHERE id = ?", (store.now(), flow))
    row = wt.get_work_type(session.conn, wt.duplicate_work_type(session, wid))
    assert row["default_category_id"] is None and row["default_workflow_id"] is None


def test_duplicate_of_an_archived_type_is_live(session):
    wid = make_type(session)
    make_field(session, wid, "text")
    wt.archive_work_type(session, wid)
    copy_id = wt.duplicate_work_type(session, wid)
    assert wt.get_work_type(session.conn, copy_id)["archived_at"] is None
    assert len(wt.describe_fields(session.conn, copy_id)) == 1


def test_duplicate_missing_type(session):
    with refuses("entity_not_found"):
        wt.duplicate_work_type(session, 99999)


@pytest.mark.parametrize("failing", ["_insert_choice", "_insert_field", "record"])
def test_duplicate_is_atomic(session, monkeypatch, failing):
    ids = _rich_type(session)
    conn = session.conn
    before = {t_: count_rows(conn, t_) for t_ in ("work_type", "field_definition", "field_choice")}
    audits = audit_count(conn)

    def boom(*args, **kwargs):
        raise RuntimeError("forced failure")

    if failing == "record":
        original = session.record

        def record(kind, entity_id, operation, *rest, **kwargs):
            if operation == "work_type_duplicated":
                raise RuntimeError("forced failure")
            return original(kind, entity_id, operation, *rest, **kwargs)

        monkeypatch.setattr(session, "record", record)
    else:
        monkeypatch.setattr(wt, failing, boom)
    with pytest.raises(RuntimeError, match="forced failure"):
        wt.duplicate_work_type(session, ids["type"])
    assert {t_: count_rows(conn, t_) for t_ in before} == before
    assert audit_count(conn) == audits
    assert not conn.in_transaction
    monkeypatch.undo()
    assert wt.duplicate_work_type(session, ids["type"])  # the session is still healthy


# ============================================================================================ field creation


def test_create_field_basic(session):
    wid = make_type(session)
    fid = wt.create_field(session, wid, "  שם הדגימה ", "text", help_text="הסבר", required=True)
    spec = wt.get_field(session.conn, fid)
    assert (spec.label, spec.data_type, spec.help, spec.required) == ("שם הדגימה", "text", "הסבר", True)
    assert spec.key == "f1" and spec.unit is None and spec.default is None and dict(spec.rules) == {}
    assert spec.position == 1 and not spec.archived and spec.choices == () and spec.work_type_id == wid
    assert audit_ops(session.conn, "field_definition", fid) == ["field_created"]


@pytest.mark.parametrize("data_type", FIELD_TYPES)
def test_every_data_type_can_be_created(session, data_type):
    wid = make_type(session)
    spec = wt.get_field(session.conn, make_field(session, wid, data_type))
    assert spec.data_type == data_type and spec.type_label == wt.field_type_label(data_type)


def test_generated_keys_are_sequential_unique_and_never_reused(session):
    wid, other = make_type(session), make_type(session)
    first = [make_field(session, wid, "text") for _ in range(3)]
    assert [wt.get_field(session.conn, f).key for f in first] == ["f1", "f2", "f3"]
    wt.archive_field(session, first[2])  # an archived key is still taken
    assert wt.get_field(session.conn, make_field(session, wid, "text")).key == "f4"
    assert wt.get_field(session.conn, make_field(session, other, "text")).key == "f1"  # keys are per type


def test_ascii_labels_become_readable_keys_with_fallback(session):
    wid = make_type(session)
    assert wt.get_field(session.conn, make_field(session, wid, "text", "Sample ID")).key == "sample_id"
    assert wt.get_field(session.conn, make_field(session, wid, "text", "  Run #2 / (repeat) ")).key == "run_2_repeat"
    assert wt.get_field(session.conn, make_field(session, wid, "text", "123")).key == "f1"  # not a valid key start
    assert wt.get_field(session.conn, make_field(session, wid, "text", "X")).key == "f2"  # too short for a key
    assert wt.get_field(session.conn, make_field(session, wid, "text", "ID מדגם")).key == "f3"  # mixed script
    only_symbols = make_field(session, wid, "text", "###")
    assert wt.get_field(session.conn, only_symbols).key == "f4"
    # an archived field keeps its slug: a new field with the same label falls back to f<n>
    old = make_field(session, wid, "text", "Batch")
    wt.archive_field(session, old)
    assert wt.get_field(session.conn, make_field(session, wid, "text", "Batch")).key == "f5"


def test_slug_is_truncated_to_the_key_limit(session):
    wid = make_type(session)
    key = wt.get_field(session.conn, make_field(session, wid, "text", "x" * 100)).key
    assert key == "x" * wt.KEY_MAX


@pytest.mark.parametrize("key", ["ab", "a1", "sample_id", "a" * 40, "x_1_y", "abc_", "a_"])
def test_explicit_keys(session, key):
    wid = make_type(session)
    assert wt.get_field(session.conn, make_field(session, wid, "text", key=key)).key == key


@pytest.mark.parametrize(
    "key", ["", "a", "F1", "1abc", "_abc", "a-b", "a b", "אבג", "a" * 41, "abc\n", "Abc", "a.b", "a/b", 5, 1.5, True, b"abc"]
)
def test_invalid_explicit_keys(session, key):
    wid = make_type(session)
    with refuses("worktype_key_invalid"):
        make_field(session, wid, "text", key=key)


def test_explicit_key_must_be_unique_within_the_type_even_when_archived(session):
    wid, other = make_type(session), make_type(session)
    first = make_field(session, wid, "text", key="shared")
    with refuses("worktype_key_duplicate"):
        make_field(session, wid, "text", key="shared")
    wt.archive_field(session, first)
    with refuses("worktype_key_duplicate"):
        make_field(session, wid, "text", key="shared")
    make_field(session, other, "text", key="shared")  # a different type may use it


@pytest.mark.parametrize("label", ["", "   ", None])
def test_field_label_is_required(session, label):
    with refuses("required"):
        wt.create_field(session, make_type(session), label, "text")


def test_field_label_limits_and_types(session):
    wid = make_type(session)
    make_field(session, wid, "text", "א" * 200)
    with refuses("too_long"):
        make_field(session, wid, "text", "ב" * 201)
    with refuses("invalid_value"):
        make_field(session, wid, "text", 123)
    with refuses("invalid_value"):
        make_field(session, wid, "text", "a\x00b")


def test_field_labels_are_unique_among_live_fields_of_a_type(session):
    wid, other = make_type(session), make_type(session)
    first = make_field(session, wid, "text", "תוצאה")
    with refuses("duplicate_name"):
        make_field(session, wid, "number", " תוצאה ")
    make_field(session, other, "text", "תוצאה")  # other types are independent
    wt.archive_field(session, first)
    make_field(session, wid, "text", "תוצאה")  # an archived label may be reused


def test_invalid_data_type_and_missing_type(session):
    wid = make_type(session)
    for bad in ("string", "", None, "TEXT"):
        with refuses("invalid_value"):
            wt.create_field(session, wid, unique(), bad)
    with refuses("entity_not_found"):
        wt.create_field(session, 99999, "x", "text")


def test_help_unit_required_and_position_validation(session):
    wid = make_type(session)
    make_field(session, wid, "text", help_text="ה" * 2000)
    with refuses("too_long"):
        make_field(session, wid, "text", help_text="ה" * 2001)
    with refuses("invalid_value"):
        make_field(session, wid, "text", help_text=5)
    with refuses("invalid_value"):
        make_field(session, wid, "text", required="yes")
    with refuses("invalid_value"):
        make_field(session, wid, "text", required=2)
    make_field(session, wid, "number", unit="ק״ג")
    make_field(session, wid, "number", unit="  ")
    with refuses("too_long"):
        make_field(session, wid, "number", unit="א" * 51)
    for data_type in set(FIELD_TYPES) - {"number"}:
        with refuses("invalid_value"):
            make_field(session, wid, data_type, unit="ק״ג")
    assert wt.get_field(session.conn, make_field(session, wid, "number", unit="  ")).unit is None
    for bad in (-1, 1_000_001, True, "3", 1.5):
        with refuses("invalid_value"):
            make_field(session, wid, "text", position=bad)


def test_position_defaults_to_the_end_and_can_be_explicit(session):
    wid = make_type(session)
    a, b = make_field(session, wid, "text"), make_field(session, wid, "text")
    first = make_field(session, wid, "text", position=0)
    last = make_field(session, wid, "text", position=1_000_000)
    assert [s.id for s in wt.describe_fields(session.conn, wid)] == [first, a, b, last]


def test_field_creation_is_audited_with_its_values(session):
    wid = make_type(session)
    fid = make_field(session, wid, "number", "משקל", unit="גרם", rules={"min": 0})
    changes = changes_of(audit_rows(session.conn, "field_definition", fid)[0])
    assert changes["label"] == [None, "משקל"] and changes["data_type"] == [None, "number"]
    assert changes["unit"] == [None, "גרם"] and "rules_json" in changes and "uid" not in changes


# ============================================================================================ rules


VALID_RULES = [
    ("number", {"min": 0, "max": 10}),
    ("number", {"min": -5.5}),
    ("number", {"max": 0}),
    ("number", {"min": 3, "max": 3}),
    ("text", {"max_length": 1}),
    ("text", {"max_length": 1000}),
    ("longtext", {"max_length": 50_000}),
    ("longtext", {"max_length": 7}),
    ("date", {"min": "2026-01-01", "max": "2026-12-31"}),
    ("date", {"min": "2026-01-01"}),
    ("date", {"max": "2026-01-01"}),
    ("date", {"min": "2026-05-05", "max": "2026-05-05"}),
]
INVALID_RULES = [
    ("number", {"regex": ".*"}),
    ("number", {"pattern": "[0-9]+"}),
    ("number", {"max_length": 5}),
    ("number", {"exec": "1+1"}),
    ("number", {"__proto__": 1}),
    ("text", {"min": 1}),
    ("text", {"max": 1}),
    ("text", {"pattern": "a"}),
    ("longtext", {"regex": "x"}),
    ("date", {"max_length": 3}),
    ("bool", {"min": 0}),
    ("choice", {"max": 1}),
    ("multichoice", {"max_length": 3}),
    ("person", {"min": 1}),
    ("resource", {"max": 1}),
    ("number", {"min": 5, "max": 4}),
    ("date", {"min": "2026-12-31", "max": "2026-01-01"}),
    ("number", {"min": True}),
    ("number", {"max": False}),
    ("number", {"min": "5"}),
    ("number", {"min": None}),
    ("number", {"min": float("nan")}),
    ("number", {"max": float("inf")}),
    ("number", {"min": float("-inf")}),
    ("text", {"max_length": 0}),
    ("text", {"max_length": -1}),
    ("text", {"max_length": 1001}),
    ("text", {"max_length": 5.5}),
    ("text", {"max_length": True}),
    ("text", {"max_length": "5"}),
    ("longtext", {"max_length": 50_001}),
    ("date", {"min": "2026-02-30"}),
    ("date", {"min": "01/01/2026"}),
    ("date", {"min": "2026-1-1"}),
    ("date", {"min": 20260101}),
    ("date", {"min": "2026-01-01T00:00:00"}),
    ("number", "min=1"),
    ("number", ["min"]),
    ("number", 5),
]


@pytest.mark.parametrize(("data_type", "rules"), VALID_RULES)
def test_valid_rules_are_stored_canonically(session, data_type, rules):
    wid = make_type(session)
    fid = make_field(session, wid, data_type, rules=rules)
    assert dict(wt.get_field(session.conn, fid).rules) == rules
    stored = session.conn.execute("SELECT rules_json FROM field_definition WHERE id = ?", (fid,)).fetchone()[0]
    assert json.loads(stored) == rules
    assert wt.normalize_rules(data_type, rules) == rules


@pytest.mark.parametrize(("data_type", "rules"), INVALID_RULES)
def test_invalid_rules_are_refused(session, data_type, rules):
    wid = make_type(session)
    before = count_rows(session.conn, "field_definition")
    with refuses("worktype_field_rules_invalid"):
        make_field(session, wid, data_type, rules=rules)
    with refuses("worktype_field_rules_invalid"):
        wt.normalize_rules(data_type, rules)
    assert count_rows(session.conn, "field_definition") == before


@pytest.mark.parametrize("empty", [None, {}])
def test_empty_rules_are_stored_as_null(session, empty):
    fid = make_field(session, make_type(session), "number", rules=empty)
    assert session.conn.execute("SELECT rules_json FROM field_definition WHERE id = ?", (fid,)).fetchone()[0] is None


def test_normalize_rules_rejects_unknown_data_types():
    with refuses("invalid_value"):
        wt.normalize_rules("string", {})


def test_rules_view_is_read_only(session):
    spec = wt.get_field(session.conn, make_field(session, make_type(session), "number", rules={"min": 1}))
    with pytest.raises(TypeError):
        spec.rules["min"] = 5  # type: ignore[index]


def test_db_rejects_malformed_rules_json(session):
    fid = make_field(session, make_type(session), "number")
    with pytest.raises(sqlite3.IntegrityError):
        session.conn.execute("UPDATE field_definition SET rules_json = 'not json' WHERE id = ?", (fid,))


# ============================================================================================ defaults


def test_defaults_are_validated_like_values(session):
    wid = make_type(session)
    person = make_person(session)
    good = {
        "text": "ברירת מחדל", "longtext": "שורה 1\nשורה 2", "number": 5, "date": "2026-05-01", "bool": False,
        "person": person, "resource": 7,
    }  # fmt: skip
    for data_type, value in good.items():
        fid = make_field(session, wid, data_type, default=value)
        stored = wt.get_field(session.conn, fid).default
        assert stored == (float(value) if data_type == "number" else value), data_type
    # whitespace-only defaults mean "no default"
    assert wt.get_field(session.conn, make_field(session, wid, "text", default="  ")).default is None


@pytest.mark.parametrize(
    ("data_type", "rules", "default", "code"),
    [
        ("number", {"max": 10}, 11, "fieldvalue_too_large"),
        ("number", {"min": 0}, -1, "fieldvalue_too_small"),
        ("number", None, "abc", "fieldvalue_type"),
        ("number", None, True, "fieldvalue_type"),
        ("text", {"max_length": 3}, "abcd", "fieldvalue_too_long"),
        ("text", None, 5, "fieldvalue_type"),
        ("date", None, "2026-02-30", "bad_date"),
        ("date", {"min": "2026-06-01"}, "2026-05-31", "fieldvalue_too_small"),
        ("bool", None, "yes", "fieldvalue_type"),
        ("bool", None, 1, "fieldvalue_type"),
        ("person", None, 99999, "entity_not_found"),
        ("person", None, "x", "fieldvalue_type"),
        ("resource", None, 0, "fieldvalue_type"),
        ("choice", None, "c1", "fieldvalue_choice_unknown"),  # a brand-new field has no choices yet
        ("multichoice", None, ["c1"], "fieldvalue_choice_unknown"),
        ("multichoice", None, "c1", "fieldvalue_type"),
    ],
)
def test_invalid_defaults_are_refused(session, data_type, rules, default, code):
    wid = make_type(session)
    with refuses(code):
        make_field(session, wid, data_type, rules=rules, default=default)
    assert wt.describe_fields(session.conn, wid) == []


def test_default_of_an_archived_person_is_refused(session):
    with refuses("archived_ref"):
        make_field(session, make_type(session), "person", default=make_person(session, archived=True))


def test_choice_defaults_use_keys_and_follow_archiving(session):
    wid = make_type(session)
    single, ids = make_choice_field(session, wid, ["א", "ב", "ג"])
    multi, mids = make_choice_field(session, wid, ["x", "y", "z"], multi=True)
    wt.update_field(session, single, default=ids[1])  # an id is accepted and stored as the stable key
    wt.update_field(session, multi, default=["c1", mids[1], "c3", "c3"])
    assert wt.get_field(session.conn, single).default == "c2"
    assert wt.get_field(session.conn, multi).default == ("c1", "c2", "c3")
    wt.archive_choice(session, ids[1])
    wt.archive_choice(session, mids[0])
    assert wt.get_field(session.conn, single).default is None  # an archived choice leaves the default
    assert wt.get_field(session.conn, multi).default == ("c2", "c3")
    wt.archive_choice(session, mids[1])
    wt.archive_choice(session, mids[2])
    assert wt.get_field(session.conn, multi).default is None
    with refuses("archived_ref"):
        wt.update_field(session, single, default=ids[1])
    wt.update_field(session, single, default=None)
    assert wt.get_field(session.conn, single).default is None


def test_tightening_rules_must_keep_the_existing_default_valid(session):
    wid = make_type(session)
    fid = make_field(session, wid, "number", default=5, rules={"max": 10})
    with refuses("fieldvalue_too_large"):
        wt.update_field(session, fid, rules={"max": 3})
    assert dict(wt.get_field(session.conn, fid).rules) == {"max": 10}
    wt.update_field(session, fid, rules={"max": 3}, default=2)  # changing both together is fine
    assert wt.get_field(session.conn, fid).default == 2.0
    wt.update_field(session, fid, rules={"max": 3}, default=None)
    wt.update_field(session, fid, rules=None)
    assert dict(wt.get_field(session.conn, fid).rules) == {}


# ============================================================================================ field update


def test_update_field_attributes(session):
    wid = make_type(session)
    fid = make_field(session, wid, "number", "משקל")
    diff = wt.update_field(
        session, fid, label="משקל סופי", help_text="בגרם", unit="גרם", required=True, default=3,
        rules={"min": 0, "max": 100}, position=9,
    )  # fmt: skip
    assert set(diff) == {"label", "help_text", "unit", "required", "default_json", "rules_json", "position"}
    spec = wt.get_field(session.conn, fid)
    assert (spec.label, spec.help, spec.unit, spec.required, spec.default, spec.position) == (
        "משקל סופי", "בגרם", "גרם", True, 3.0, 9,
    )  # fmt: skip
    assert dict(spec.rules) == {"min": 0, "max": 100}
    audit = audit_rows(session.conn, "field_definition", fid, "field_updated")
    assert len(audit) == 1 and changes_of(audit[0])["label"] == ["משקל", "משקל סופי"]
    assert wt.update_field(session, fid, label="משקל סופי", required=True) == {}  # nothing changed: nothing audited
    assert len(audit_rows(session.conn, "field_definition", fid, "field_updated")) == 1


def test_update_field_can_clear_optional_attributes(session):
    fid = make_field(session, make_type(session), "number", help_text="x", unit="y", default=1, rules={"min": 0})
    wt.update_field(session, fid, help_text=None, unit=None, default=None, rules=None, required=False)
    spec = wt.get_field(session.conn, fid)
    assert spec.help is None and spec.unit is None and spec.default is None and dict(spec.rules) == {}


def test_update_field_validation(session):
    wid = make_type(session)
    fid, other = make_field(session, wid, "text", "Alpha"), make_field(session, wid, "text", "Beta")
    with refuses("duplicate_name"):
        wt.update_field(session, other, label=" alpha ")
    wt.update_field(session, other, label="BETA")  # own label, other case: allowed
    assert wt.get_field(session.conn, other).label == "BETA"
    with refuses("required"):
        wt.update_field(session, fid, label="")
    with refuses("invalid_value"):
        wt.update_field(session, fid, unit="ק״ג")  # only numbers have units
    with refuses("invalid_value"):
        wt.update_field(session, fid, required="yes")
    with refuses("invalid_value"):
        wt.update_field(session, fid, position=-1)
    with refuses("worktype_field_rules_invalid"):
        wt.update_field(session, fid, rules={"min": 1})
    with pytest.raises(ValueError, match="unknown field attribute"):
        wt.update_field(session, fid, archived_at=None)
    with pytest.raises(ValueError, match="unknown field attribute"):
        wt.update_field(session, fid, uid="x")
    with refuses("entity_not_found"):
        wt.update_field(session, 99999, label="x")


def test_update_field_accepts_help_as_an_alias_of_help_text(session):
    fid = make_field(session, make_type(session), "text", help_text="ישן")
    wt.update_field(session, fid, help="חדש")
    assert wt.get_field(session.conn, fid).help == "חדש"
    wt.update_field(session, fid, help=None)
    assert wt.get_field(session.conn, fid).help is None
    with pytest.raises(ValueError, match="either help or help_text"):
        wt.update_field(session, fid, help="א", help_text="ב")


def test_update_field_on_an_archived_field_is_refused(session):
    fid = make_field(session, make_type(session), "text")
    wt.archive_field(session, fid)
    with refuses("worktype_archived_edit"):
        wt.update_field(session, fid, label="חדש")
    wt.restore_field(session, fid)
    wt.update_field(session, fid, label="חדש")


# ============================================================================================ immutability


@pytest.mark.parametrize(("attribute", "value"), [("key", "other_key"), ("data_type", "number")])
def test_service_refuses_to_change_key_and_data_type(session, attribute, value):
    fid = make_field(session, make_type(session), "text", key="orig")
    before, audits = wt.get_field(session.conn, fid), audit_count(session.conn)
    with refuses("worktype_field_immutable"):
        wt.update_field(session, fid, **{attribute: value}, label="שונה")
    assert wt.get_field(session.conn, fid) == before  # the label change was not applied either
    assert audit_count(session.conn) == audits


def test_service_refuses_to_move_a_field_to_another_type(session):
    wid, other = make_type(session), make_type(session)
    fid = make_field(session, wid, "text")
    with refuses("worktype_field_immutable"):
        wt.update_field(session, fid, work_type_id=other)
    assert wt.get_field(session.conn, fid).work_type_id == wid


def test_restating_the_immutable_values_is_harmless(session):
    wid = make_type(session)
    fid = make_field(session, wid, "text", key="orig")
    wt.update_field(session, fid, key="orig", data_type="text", work_type_id=wid, label="שם חדש")
    assert wt.get_field(session.conn, fid).label == "שם חדש"


@pytest.mark.parametrize(
    "assignment", ["key = 'zzz'", "data_type = 'number'", "work_type_id = {other}"], ids=["key", "data_type", "type"]
)
def test_database_trigger_forbids_changing_key_data_type_and_type(session, assignment):
    wid, other = make_type(session), make_type(session)
    fid = make_field(session, wid, "text", key="orig")
    sql = "UPDATE field_definition SET " + assignment.format(other=other) + " WHERE id = ?"
    with pytest.raises(sqlite3.IntegrityError, match="field_immutable"):
        session.conn.execute(sql, (fid,))
    row = session.conn.execute("SELECT key, data_type, work_type_id FROM field_definition WHERE id = ?", (fid,)).fetchone()
    assert tuple(row) == ("orig", "text", wid)


def test_database_trigger_also_stops_the_audited_store_helper(session):
    fid = make_field(session, make_type(session), "text")
    with pytest.raises(sqlite3.IntegrityError, match="field_immutable"):
        store.update(session, "field_definition", fid, {"key": "other"}, kind="field_definition")
    assert not session.conn.in_transaction


@pytest.mark.parametrize("key", ["1abc", "_abc", "Abc", "", "-x"])
def test_database_key_check_rejects_bad_first_characters(session, key):
    wid = make_type(session)
    with pytest.raises(sqlite3.IntegrityError):
        session.conn.execute(
            "INSERT INTO field_definition (uid, work_type_id, key, label, data_type, created_at, updated_at) "
            "VALUES ('u', ?, ?, 'x', 'text', 'x', 'x')",
            (wid, key),
        )


def test_database_other_field_checks(session):
    wid = make_type(session)
    base = (
        "INSERT INTO field_definition (uid, work_type_id, key, label, data_type, required, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'x', 'x')"
    )
    session.conn.execute(base, ("u1", wid, "ok", "תווית", "text", 0))
    for uid, key, label, data_type, required in [
        ("u2", "k2", "תווית", "string", 0),  # unknown data type
        ("u3", "k3", "   ", "text", 0),  # blank label
        ("u4", "k4", "תווית", "text", 2),  # required is 0/1
        ("u5", "ok", "תווית", "text", 0),  # (type, key) is unique
        ("u1", "k6", "תווית", "text", 0),  # uid is unique
    ]:
        with pytest.raises(sqlite3.IntegrityError):
            session.conn.execute(base, (uid, wid, key, label, data_type, required))


# ============================================================================================ field archive / restore / reorder


def test_archive_and_restore_field(session):
    wid = make_type(session)
    first, second, third = (make_field(session, wid, "text") for _ in range(3))
    wt.archive_field(session, first)
    wt.archive_field(session, first)  # idempotent
    assert [s.id for s in wt.describe_fields(session.conn, wid)] == [second, third]
    assert [s.id for s in wt.describe_fields(session.conn, wid, include_archived=True)] == [second, third, first]
    wt.restore_field(session, first)
    wt.restore_field(session, first)  # idempotent
    assert [s.id for s in wt.describe_fields(session.conn, wid)] == [second, third, first]  # restored last
    assert audit_ops(session.conn, "field_definition", first) == ["field_created", "field_archived", "field_restored"]
    with refuses("entity_not_found"):
        wt.archive_field(session, 99999)
    with refuses("entity_not_found"):
        wt.restore_field(session, 99999)


def test_restore_field_is_refused_when_its_label_was_taken(session):
    wid = make_type(session)
    old = make_field(session, wid, "text", "תווית")
    wt.archive_field(session, old)
    make_field(session, wid, "text", "תווית")
    with refuses("duplicate_name"):
        wt.restore_field(session, old)
    assert wt.get_field(session.conn, old).archived


def test_reorder_fields(session):
    wid = make_type(session)
    a, b, c, d = (make_field(session, wid, "text") for _ in range(4))
    wt.archive_field(session, d)
    wt.reorder_fields(session, wid, [c, a, b])
    assert [s.id for s in wt.describe_fields(session.conn, wid)] == [c, a, b]
    assert [s.position for s in wt.describe_fields(session.conn, wid)] == [1, 2, 3]
    assert wt.get_field(session.conn, d).archived  # archived fields are not part of the order
    row = audit_rows(session.conn, "work_type", wid, "fields_reordered")[0]
    assert changes_of(row) == {"order": [[a, b, c], [c, a, b]]}
    before = audit_count(session.conn)
    wt.reorder_fields(session, wid, (c, a, b))  # unchanged order: nothing written
    assert audit_count(session.conn) == before


@pytest.mark.parametrize(
    "build",
    [
        lambda ids, foreign: ids[:-1],  # a field is missing
        lambda ids, foreign: [*ids, foreign],  # a foreign field
        lambda ids, foreign: [*ids, ids[0]],  # duplicate
        lambda ids, foreign: [],  # nothing
        lambda ids, foreign: [str(i) for i in ids],  # wrong item type
        lambda ids, foreign: [True, *ids[1:]],  # bool is not an id
        lambda ids, foreign: "123",  # not a sequence of ids
        lambda ids, foreign: None,
    ],
    ids=["missing", "foreign", "duplicate", "empty", "strings", "bool", "string", "none"],
)
def test_reorder_fields_must_be_a_permutation_of_the_live_fields(session, build):
    wid, other = make_type(session), make_type(session)
    ids = [make_field(session, wid, "text") for _ in range(3)]
    foreign = make_field(session, other, "text")
    with refuses("worktype_reorder_mismatch"):
        wt.reorder_fields(session, wid, build(ids, foreign))
    assert [s.id for s in wt.describe_fields(session.conn, wid)] == ids


def test_reorder_fields_is_atomic(session, monkeypatch):
    wid = make_type(session)
    a, b = make_field(session, wid, "text"), make_field(session, wid, "text")

    def record(*args, **kwargs):
        raise RuntimeError("forced failure")

    monkeypatch.setattr(session, "record", record)
    with pytest.raises(RuntimeError, match="forced failure"):
        wt.reorder_fields(session, wid, [b, a])
    monkeypatch.undo()
    assert [s.id for s in wt.describe_fields(session.conn, wid)] == [a, b]
    assert not session.conn.in_transaction


# ============================================================================================ choices


def test_add_choices_with_stable_keys(session):
    wid = make_type(session)
    fid = make_field(session, wid, "choice")
    first = wt.add_choice(session, fid, "  ראשונה ", color="#ABCDEF")
    second = wt.add_choice(session, fid, "שנייה", key="special")
    third = wt.add_choice(session, fid, "שלישית")
    spec = wt.get_field(session.conn, fid)
    assert [(c.key, c.label, c.color, c.position) for c in spec.choices] == [
        ("c1", "ראשונה", "#abcdef", 1), ("special", "שנייה", None, 2), ("c2", "שלישית", None, 3),
    ]  # fmt: skip
    assert [c.id for c in spec.choices] == [first, second, third]
    wt.archive_choice(session, third)
    assert wt.list_choices(session.conn, fid)[-1].key == "special"
    assert wt.get_field(session.conn, fid).choices[-1].key == "c2"
    again = wt.add_choice(session, fid, "רביעית")
    assert wt.get_field(session.conn, fid).choice(again).key == "c3"  # an archived key is never reused
    assert audit_ops(session.conn, "field_choice", first) == ["choice_added"]


def test_multichoice_fields_take_choices_too(session):
    fid = make_field(session, make_type(session), "multichoice")
    assert wt.add_choice(session, fid, "אחת")


@pytest.mark.parametrize("data_type", sorted(set(FIELD_TYPES) - {"choice", "multichoice"}))
def test_other_types_have_no_choices(session, data_type):
    fid = make_field(session, make_type(session), data_type)
    with refuses("worktype_field_not_choice"):
        wt.add_choice(session, fid, "אפשרות")


def test_choice_validation(session):
    wid = make_type(session)
    fid, other = make_field(session, wid, "choice"), make_field(session, wid, "choice")
    first = wt.add_choice(session, fid, "אחת")
    wt.add_choice(session, other, "אחת")  # the same label in another field is fine
    with refuses("duplicate_name"):
        wt.add_choice(session, fid, " אחת ")
    with refuses("required"):
        wt.add_choice(session, fid, " ")
    with refuses("too_long"):
        wt.add_choice(session, fid, "א" * 201)
    with refuses("invalid_value"):
        wt.add_choice(session, fid, 5)
    with refuses("invalid_value"):
        wt.add_choice(session, fid, "x", color="red")
    with refuses("invalid_value"):
        wt.add_choice(session, fid, "x", position=-1)
    with refuses("entity_not_found"):
        wt.add_choice(session, 99999, "x")
    for key in ("", "a", "-a", "A", "a b", "a" * 41, 5, "אבג"):
        with refuses("worktype_key_invalid"):
            wt.add_choice(session, fid, "מפתח", key=key)
    wt.add_choice(session, fid, "מספרי", key="1abc")  # choice keys may start with a digit
    with refuses("worktype_key_duplicate"):
        wt.add_choice(session, fid, "כפול", key="1abc")
    assert wt.get_field(session.conn, fid).choice(first) is not None


def test_add_choice_to_an_archived_field_is_refused(session):
    fid = make_field(session, make_type(session), "choice")
    wt.archive_field(session, fid)
    with refuses("worktype_archived_edit"):
        wt.add_choice(session, fid, "אחת")


def test_rename_and_recolor_choice(session):
    fid, ids = make_choice_field(session, make_type(session), ["Alpha", "Beta", "Gamma"])
    wt.rename_choice(session, ids[0], "  שם חדש ")
    assert wt.get_field(session.conn, fid).choice(ids[0]).label == "שם חדש"
    assert wt.get_field(session.conn, fid).choice(ids[0]).key == "c1"  # the key never changes
    with refuses("duplicate_name"):
        wt.rename_choice(session, ids[1], "שם חדש")
    with refuses("duplicate_name"):
        wt.rename_choice(session, ids[2], "BETA")
    wt.rename_choice(session, ids[1], "BETA")  # its own label in another case is fine
    wt.rename_choice(session, ids[1], "BETA")  # unchanged: nothing audited
    with refuses("required"):
        wt.rename_choice(session, ids[0], "")
    with refuses("too_long"):
        wt.rename_choice(session, ids[0], "ת" * 201)
    wt.recolor_choice(session, ids[0], "#00FF00")
    assert wt.get_field(session.conn, fid).choice(ids[0]).color == "#00ff00"
    wt.recolor_choice(session, ids[0], None)
    assert wt.get_field(session.conn, fid).choice(ids[0]).color is None
    with refuses("invalid_value"):
        wt.recolor_choice(session, ids[0], "green")
    with refuses("entity_not_found"):
        wt.rename_choice(session, 99999, "x")
    with refuses("entity_not_found"):
        wt.recolor_choice(session, 99999, "#000000")
    assert audit_ops(session.conn, "field_choice", ids[0]) == [
        "choice_added", "choice_renamed", "choice_recolored", "choice_recolored",
    ]  # fmt: skip
    assert audit_ops(session.conn, "field_choice", ids[1]) == ["choice_added", "choice_renamed"]


def test_archived_choice_keeps_its_label_and_cannot_be_renamed(session):
    fid, ids = make_choice_field(session, make_type(session))
    wt.archive_choice(session, ids[1])
    wt.archive_choice(session, ids[1])  # idempotent
    archived = wt.get_field(session.conn, fid).choice(ids[1])
    assert archived.archived and archived.label == "בית"
    assert archived.id == ids[1]
    with refuses("worktype_archived_edit"):
        wt.rename_choice(session, ids[1], "אחר")
    with refuses("worktype_archived_edit"):
        wt.recolor_choice(session, ids[1], "#000000")
    assert [c.id for c in wt.list_choices(session.conn, fid)] == [ids[0], ids[2]]
    assert [c.id for c in wt.list_choices(session.conn, fid, include_archived=True)] == [ids[0], ids[2], ids[1]]
    assert audit_ops(session.conn, "field_choice", ids[1]) == ["choice_added", "choice_archived"]
    with refuses("entity_not_found"):
        wt.archive_choice(session, 99999)


def test_restore_choice(session):
    fid, ids = make_choice_field(session, make_type(session))
    wt.archive_choice(session, ids[0])
    wt.restore_choice(session, ids[0])
    wt.restore_choice(session, ids[0])  # idempotent
    assert [c.id for c in wt.list_choices(session.conn, fid)] == [ids[1], ids[2], ids[0]]  # restored last
    wt.archive_choice(session, ids[0])
    wt.add_choice(session, fid, "אלף")  # takes the archived label
    with refuses("duplicate_name"):
        wt.restore_choice(session, ids[0])
    with refuses("entity_not_found"):
        wt.restore_choice(session, 99999)


def test_reorder_choices(session):
    fid, ids = make_choice_field(session, make_type(session), ["א", "ב", "ג", "ד"])
    wt.archive_choice(session, ids[3])
    wt.reorder_choices(session, fid, [ids[2], ids[0], ids[1]])
    assert [c.id for c in wt.list_choices(session.conn, fid)] == [ids[2], ids[0], ids[1]]
    row = audit_rows(session.conn, "field_definition", fid, "choices_reordered")[0]
    assert changes_of(row) == {"order": [[ids[0], ids[1], ids[2]], [ids[2], ids[0], ids[1]]]}
    before = audit_count(session.conn)
    wt.reorder_choices(session, fid, [ids[2], ids[0], ids[1]])
    assert audit_count(session.conn) == before
    for bad in ([ids[0]], [*ids[:3], ids[3]], [ids[0], ids[0], ids[1]], [], None):
        with refuses("worktype_reorder_mismatch"):
            wt.reorder_choices(session, fid, bad)
    other, other_ids = make_choice_field(session, make_type(session))
    with refuses("worktype_reorder_mismatch"):
        wt.reorder_choices(session, fid, [ids[2], ids[0], other_ids[0]])
    with refuses("worktype_field_not_choice"):
        wt.reorder_choices(session, make_field(session, make_type(session), "text"), [])


def test_archive_choice_is_atomic(session, monkeypatch):
    wid = make_type(session)
    fid, ids = make_choice_field(session, wid)
    wt.update_field(session, fid, default="c1")

    def boom(*args, **kwargs):
        raise RuntimeError("forced failure")

    monkeypatch.setattr(wt, "_drop_default_choice", boom)
    with pytest.raises(RuntimeError, match="forced failure"):
        wt.archive_choice(session, ids[0])
    monkeypatch.undo()
    spec = wt.get_field(session.conn, fid)
    assert not spec.choice(ids[0]).archived and spec.default == "c1"
    assert not session.conn.in_transaction


def test_choices_are_never_deleted_by_the_service():
    public = [name for name in wt.__all__ if name.startswith(("delete", "remove", "drop"))]
    assert public == []


# ============================================================================================ describe_fields


def test_describe_fields_in_position_order(session):
    wid, other = make_type(session), make_type(session)
    a = make_field(session, wid, "text", "ראשון")
    b = make_field(session, wid, "number", "שני", unit="מ׳", required=True, default=2, rules={"min": 0},
                   help_text="עזרה")  # fmt: skip
    c = make_field(session, wid, "choice", "שלישי")
    make_field(session, other, "text", "של סוג אחר")
    wt.add_choice(session, c, "אפשרות ב", color="#102030")
    wt.add_choice(session, c, "אפשרות א")
    specs = wt.describe_fields(session.conn, wid)
    assert [s.id for s in specs] == [a, b, c]
    number = specs[1]
    assert (number.key, number.label, number.help, number.data_type, number.unit, number.required) == (
        "f2", "שני", "עזרה", "number", "מ׳", True,
    )  # fmt: skip
    assert number.default == 2.0 and dict(number.rules) == {"min": 0} and number.position == 2
    assert [(ch.label, ch.color, ch.archived) for ch in specs[2].choices] == [
        ("אפשרות ב", "#102030", False), ("אפשרות א", None, False),
    ]  # fmt: skip
    assert all(isinstance(s, wt.FieldSpec) and isinstance(s.choices, tuple) for s in specs)
    assert specs[0].type_label == t("worktype.fieldtype.text")


def test_describe_fields_follows_positions_not_creation_order(session):
    wid = make_type(session)
    a, b, c = (make_field(session, wid, "text") for _ in range(3))
    wt.update_field(session, a, position=30)
    wt.update_field(session, b, position=10)
    wt.update_field(session, c, position=10)  # tie: creation order decides
    assert [s.id for s in wt.describe_fields(session.conn, wid)] == [b, c, a]


def test_describe_fields_archived_handling(session):
    wid = make_type(session)
    live, dead = make_field(session, wid, "choice", "חי"), make_field(session, wid, "choice", "מת")
    kept, gone = wt.add_choice(session, live, "נשאר"), wt.add_choice(session, live, "הוסתר")
    wt.add_choice(session, dead, "של שדה מת")
    wt.archive_choice(session, gone)
    wt.archive_field(session, dead)
    plain = wt.describe_fields(session.conn, wid)
    assert [s.id for s in plain] == [live] and [c.id for c in plain[0].choices] == [kept]
    full = wt.describe_fields(session.conn, wid, include_archived=True)
    assert [(s.id, s.archived) for s in full] == [(live, False), (dead, True)]
    assert [(c.id, c.archived) for c in full[0].choices] == [(kept, False), (gone, True)]
    assert [c.label for c in full[1].choices] == ["של שדה מת"]  # an archived field keeps its choices


def test_describe_fields_empty_and_missing(session):
    assert wt.describe_fields(session.conn, make_type(session)) == []
    with refuses("entity_not_found"):
        wt.describe_fields(session.conn, 99999)
    with refuses("entity_not_found"):
        wt.get_field(session.conn, 99999)
    with refuses("entity_not_found"):
        wt.list_choices(session.conn, 99999)


def test_specs_are_frozen(session):
    spec = wt.describe_fields(session.conn, _type_with_choice(session))[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.label = "x"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.choices[0].label = "x"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        spec.choices.append(None)  # type: ignore[attr-defined]


def _type_with_choice(session) -> int:
    wid = make_type(session)
    make_choice_field(session, wid, ["אחת"])
    return wid


def test_field_spec_choice_lookup(session):
    fid, ids = make_choice_field(session, make_type(session), ["א", "ב"])
    spec = wt.get_field(session.conn, fid)
    assert spec.choice(ids[1]).label == "ב" and spec.choice("c1").id == ids[0]
    assert spec.choice(999) is None and spec.choice("zzz") is None


def test_entity_fields_follow_the_record_type(session):
    wid, other = make_type(session), make_type(session)
    fid = make_field(session, wid, "text")
    make_field(session, other, "text")
    assert [s.id for s in wt.entity_fields(session.conn, "task", make_task(session, wid))] == [fid]
    assert [s.id for s in wt.entity_fields(session.conn, "project", make_project(session, wid))] == [fid]
    assert wt.entity_fields(session.conn, "task", make_task(session, None)) == []
    with refuses("invalid_value"):
        wt.entity_fields(session.conn, "step", 1)
    with refuses("entity_not_found"):
        wt.entity_fields(session.conn, "task", 99999)


# ============================================================================================ catalog


def test_every_field_type_has_a_distinct_hebrew_label():
    labels = {name: wt.field_type_label(name) for name in FIELD_TYPES}
    assert len(set(labels.values())) == len(FIELD_TYPES)
    for name, label in labels.items():
        assert HEBREW.search(label) and not re.search(r"[A-Za-z]", label), name
    assert labels["bool"] == "כן/לא" and labels["multichoice"] == "בחירה מרובה"
    assert wt.field_type_choices() == [(name, labels[name]) for name in FIELD_TYPES]
    with pytest.raises(ValueError, match="unknown field data type"):
        wt.field_type_label("string")


def _module_calls():
    return [n for n in ast.walk(ast.parse(MODULE.read_text(encoding="utf-8"))) if isinstance(n, ast.Call)]


def test_every_error_code_raised_has_a_hebrew_message_with_its_placeholders():
    seen = {}
    for call in _module_calls():
        name = getattr(call.func, "id", None)
        if name != "ValidationError" or not call.args or not isinstance(call.args[0], ast.Constant):
            continue
        code = call.args[0].value
        kwargs = {kw.arg for kw in call.keywords if kw.arg}
        seen.setdefault(code, []).append(kwargs)
    assert len(seen) >= 20
    for code, usages in seen.items():
        message = STRINGS[f"error.{code}"]
        assert HEBREW.search(message), code
        placeholders = set(re.findall(r"\{([a-z_]+)\}", message))
        for kwargs in usages:
            assert placeholders <= kwargs, f"{code}: message needs {placeholders - kwargs}"


def test_every_audit_operation_has_a_hebrew_label():
    operations = set()
    for call in _module_calls():
        for kw in call.keywords:
            if kw.arg == "operation" and isinstance(kw.value, ast.Constant):
                operations.add(kw.value.value)
        func = call.func
        if isinstance(func, ast.Attribute) and func.attr == "record" and len(call.args) >= 3:
            if isinstance(call.args[2], ast.Constant):
                operations.add(call.args[2].value)
    assert operations >= {"work_type_created", "field_created", "choice_added", "field_values_set", "fields_reordered"}
    for operation in operations:
        assert HEBREW.search(STRINGS[f"audit.op.{operation}"]), operation


def test_copy_name_patterns():
    assert t("worktype.copy_name", name="X") == "העתק של X"
    assert t("worktype.copy_name_n", name="X", n=3) == "העתק של X (3)"


# ============================================================================================ integrity translation


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("field_immutable", "worktype_field_immutable"),
        ("UNIQUE constraint failed: work_type.name_norm", "duplicate_name"),
        ("CHECK constraint failed: something", "invalid_value"),
    ],
)
def test_predictable_integrity_errors_never_leak(session, monkeypatch, message, code):
    fid = make_field(session, make_type(session), "text")

    def boom(*args, **kwargs):
        raise sqlite3.IntegrityError(message)

    monkeypatch.setattr(store, "update", boom)
    with refuses(code) as info:
        wt.update_field(session, fid, label="חדש")
    assert message in info.value.detail


# ============================================================================================ read-only


@pytest.fixture
def populated(make_workspace):
    """A workspace with a type, fields, a record and values, opened read-write once and then read-only."""
    path = make_workspace()
    rw = ws.open_workspace(path, read_only=False, actor="בודק")
    ids: dict[str, int] = {"flow": make_workflow(rw)}
    ids["type"] = make_type(rw, applies_project=True)
    ids["field"], ids["choices"] = make_choice_field(rw, ids["type"], ["א", "ב"], required=True)
    ids["text"] = make_field(rw, ids["type"], "text", "טקסט")
    ids["task"] = make_task(rw, ids["type"])
    wt.set_values(rw, "task", ids["task"], {ids["text"]: "שלום"})
    rw.close()
    ro = ws.open_workspace(path, read_only=True, actor="בודק")
    yield ro, ids
    ro.close()


def test_read_only_session_reads_everything_and_writes_nothing(populated):
    ro, ids = populated
    conn = ro.conn
    assert wt.get_work_type(conn, ids["type"])["name"]
    assert len(wt.list_work_types(conn)) >= 1
    assert wt.usage_counts(conn, ids["type"])["task"] == 1
    assert [s.id for s in wt.describe_fields(conn, ids["type"])] == [ids["field"], ids["text"]]
    assert wt.get_field(conn, ids["field"]).choices[0].label == "א"
    assert wt.list_choices(conn, ids["field"])[0].label == "א"
    assert wt.get_values(conn, "task", ids["task"]) == {ids["text"]: "שלום"}
    assert [s.id for s in wt.missing_required(conn, "task", ids["task"])] == [ids["field"]]
    assert wt.default_values(conn, ids["type"]) == {}
    assert [s.id for s in wt.entity_fields(conn, "task", ids["task"])] == [ids["field"], ids["text"]]
    with refuses("fieldvalue_required_missing"):
        wt.require_complete(conn, "task", ids["task"])


def test_every_mutation_refuses_a_read_only_session(populated):
    ro, ids = populated
    conn = ro.conn
    t_, f, c, text, task = ids["type"], ids["field"], ids["choices"], ids["text"], ids["task"]
    calls = [
        lambda: wt.create_work_type(ro, "חדש"),
        lambda: wt.update_work_type(ro, t_, name="חדש"),
        lambda: wt.archive_work_type(ro, t_),
        lambda: wt.restore_work_type(ro, t_),
        lambda: wt.duplicate_work_type(ro, t_),
        lambda: wt.set_default_workflow(ro, t_, ids["flow"]),
        lambda: wt.create_field(ro, t_, "חדש", "text"),
        lambda: wt.update_field(ro, text, label="חדש"),
        lambda: wt.archive_field(ro, text),
        lambda: wt.restore_field(ro, text),
        lambda: wt.reorder_fields(ro, t_, [text, f]),
        lambda: wt.add_choice(ro, f, "חדש"),
        lambda: wt.rename_choice(ro, c[0], "חדש"),
        lambda: wt.recolor_choice(ro, c[0], "#000000"),
        lambda: wt.archive_choice(ro, c[0]),
        lambda: wt.restore_choice(ro, c[0]),
        lambda: wt.reorder_choices(ro, f, [c[1], c[0]]),
        lambda: wt.set_values(ro, "task", task, {text: "אחר"}),
        lambda: wt.apply_defaults(ro, "task", task),
    ]
    before = {t_name: count_rows(conn, t_name) for t_name in ("work_type", "field_definition", "field_choice")}
    audits = audit_count(conn)
    for call in calls:
        with pytest.raises(ReadOnlyWorkspace) as info:
            call()
        assert info.value.user_message() == t("error.read_only")
    assert {t_name: count_rows(conn, t_name) for t_name in before} == before
    assert audit_count(conn) == audits
    assert wt.get_values(conn, "task", task) == {text: "שלום"}


def test_read_only_refusal_comes_before_any_lookup(ro_session):
    with pytest.raises(ReadOnlyWorkspace):
        wt.update_work_type(ro_session, 99999, name="x")
    with pytest.raises(ReadOnlyWorkspace):
        wt.set_values(ro_session, "nonsense", 99999, {"x": 1})


# ============================================================================================ hardening (review round)


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    """One writable, unseeded workspace for this section: every test works on its own types, fields and records
    (unique names, relative counts), which avoids building a workspace for each of the ~600 cases."""
    path = tmp_path_factory.mktemp("worktypes_hardening") / "hardening.rmdb"
    ws.create_workspace(path, "הקשחה", actor="tester", seed=None)
    opened = ws.open_workspace(path, read_only=False, actor="בודק")
    yield opened
    opened.close()


INT64_MAX = 2**63 - 1
INT64_MIN = -(2**63)


# ---- number rules beyond the float range


@pytest.mark.parametrize(
    "big", [10**309, -(10**309), 10**400, -(10**400), 2**1024, pytest.param(10**5000, id="10^5000")]
)
@pytest.mark.parametrize("key", ["min", "max"])
def test_number_rules_that_do_not_fit_a_float_are_a_validation_error(shared, big, key):
    with refuses("worktype_field_rules_invalid"):
        wt.normalize_rules("number", {key: big})
    wid = make_type(shared)
    with refuses("worktype_field_rules_invalid"):
        make_field(shared, wid, "number", rules={key: big})
    fid = make_field(shared, wid, "number")
    with refuses("worktype_field_rules_invalid"):
        wt.update_field(shared, fid, rules={key: big})
    assert wt.get_field(shared.conn, fid).rules == {} and count_rows(shared.conn, "field_definition") > 0


@pytest.mark.parametrize("edge", [10**308, -(10**308), 2**1023, 1.7976931348623157e308, -1.7976931348623157e308, 5e-324])
def test_number_rules_at_the_edge_of_the_float_range_are_accepted(shared, edge):
    assert wt.normalize_rules("number", {"min": edge}) == {"min": edge}
    wid = make_type(shared)
    fid = make_field(shared, wid, "number", rules={"max": edge})
    assert dict(wt.get_field(shared.conn, fid).rules) == {"max": edge}


def test_a_min_and_max_that_do_not_fit_a_float_do_not_hide_a_contradiction():
    with refuses("worktype_field_rules_invalid"):
        wt.normalize_rules("number", {"min": 10**400, "max": 1})
    with refuses("worktype_field_rules_invalid"):
        wt.normalize_rules("number", {"min": 2, "max": 1})


# ---- FieldSpec is hashable and immutable


def test_field_specs_are_hashable_and_can_key_dicts_and_sets(shared):
    wid = make_type(shared)
    choice, _ids = make_choice_field(shared, wid)
    number = make_field(shared, wid, "number", rules={"min": 1, "max": 9}, default=3)
    multi, _ = make_choice_field(shared, wid, multi=True)
    wt.update_field(shared, multi, default=["c1", "c3"])
    specs = wt.describe_fields(shared.conn, wid)
    assert len({*specs}) == len(specs) == 3
    by_spec = {spec: spec.label for spec in specs}
    assert by_spec[wt.get_field(shared.conn, number)] == wt.get_field(shared.conn, number).label
    assert wt.get_field(shared.conn, choice) in set(specs)
    assert hash(wt.get_field(shared.conn, number)) == hash(wt.get_field(shared.conn, number))
    assert hash(wt.describe_fields(shared.conn, wid)[2]) == hash(wt.get_field(shared.conn, multi))  # tuple default


def test_specs_with_different_rules_or_defaults_are_different_keys(shared):
    wid = make_type(shared)
    fid = make_field(shared, wid, "number", rules={"min": 1})
    before = wt.get_field(shared.conn, fid)
    wt.update_field(shared, fid, rules={"min": 2})
    after = wt.get_field(shared.conn, fid)
    assert before != after and len({before, after}) == 2


def test_frozen_rules_behave_like_a_read_only_mapping():
    rules = wt.FrozenRules({"max": 5, "min": 1})
    assert rules == {"min": 1, "max": 5} == dict(rules) and rules != {"min": 1}
    assert list(rules) == ["max", "min"] and len(rules) == 2 and rules["min"] == 1 and rules.get("zzz") is None
    assert "max" in rules and "zzz" not in rules
    assert hash(rules) == hash(wt.FrozenRules({"min": 1, "max": 5}))  # key order does not matter
    assert wt.FrozenRules() == {} == wt.FrozenRules(None) and not wt.FrozenRules()
    assert "min" in repr(rules)
    with pytest.raises(KeyError):
        rules["zzz"]
    with pytest.raises(TypeError):
        rules["min"] = 2  # type: ignore[index]
    with pytest.raises(AttributeError):
        rules.extra = 1  # type: ignore[attr-defined]


def test_frozen_rules_do_not_follow_later_changes_to_the_source_dict():
    source = {"min": 1}
    rules = wt.FrozenRules(source)
    source["min"] = 99
    assert rules == {"min": 1}


# ---- readers tolerate what a direct writer left behind


def _raw_field(shared, data_type: str, rules_json: str | None, default_json: str | None = None) -> tuple[int, int]:
    """A field row exactly as a damaged file or an old/foreign writer could have left it. The schema now requires
    ``rules_json`` to be a JSON object, so the CHECK constraints are switched off for this one insert: the readers
    must still tolerate whatever is on disk (defence in depth)."""
    wid = make_type(shared)
    shared.conn.execute("PRAGMA ignore_check_constraints=ON")
    try:
        fid = store.insert(
            shared, "field_definition",
            {
                "work_type_id": wid, "key": "raw_field", "label": "שדה גולמי", "data_type": data_type,
                "rules_json": rules_json, "default_json": default_json, "position": 1,
            },
            kind="field_definition",
        )  # fmt: skip
    finally:
        shared.conn.execute("PRAGMA ignore_check_constraints=OFF")
    return wid, fid


@pytest.mark.parametrize("data_type", ["number", "date", "text", "longtext", "bool", "choice", "person"])
@pytest.mark.parametrize("stored", ["[1, 2]", '"text"', "5", "5.5", "null", "true", "[]", '{"min": "abc"}', '{"max": [1]}',
                                    '{"max_length": "abc"}', '{"min": null}', '{"regex": "^a"}', '{"max_length": 0}', "{}"])  # fmt: skip
def test_stored_rules_of_the_wrong_shape_read_as_no_rules(shared, data_type, stored):
    wid, fid = _raw_field(shared, data_type, stored)
    assert dict(wt.get_field(shared.conn, fid).rules) == {}
    assert [dict(s.rules) for s in wt.describe_fields(shared.conn, wid)] == [{}]
    assert wt.default_values(shared.conn, wid) == {}


def test_well_formed_stored_rules_survive_their_malformed_neighbours(shared, caplog):
    caplog.set_level("WARNING", logger="researchmanager.core.worktypes")
    _wid, fid = _raw_field(shared, "number", '{"min": 1, "max": "x", "regex": "a", "extra": [1]}')
    assert dict(wt.get_field(shared.conn, fid).rules) == {"min": 1}
    assert caplog.text.count("ignoring malformed stored rule") == 3


def test_rules_of_another_data_type_are_ignored_when_read(shared):
    _wid, fid = _raw_field(shared, "text", '{"min": 1, "max_length": 7}')
    assert dict(wt.get_field(shared.conn, fid).rules) == {"max_length": 7}
    _wid, fid = _raw_field(shared, "number", '{"max_length": 7, "max": 4}')
    assert dict(wt.get_field(shared.conn, fid).rules) == {"max": 4}


@pytest.mark.parametrize(
    ("data_type", "stored", "kept"),
    [
        ("number", '{"min": 5, "max": 1}', {}),
        ("number", '{"min": 1, "max": 1}', {"min": 1, "max": 1}),
        ("number", '{"min": 1e999}', {}),
        ("number", "{\"min\": 1" + "0" * 400 + "}", {}),
        ("date", '{"min": "2025-01-01", "max": "2024-01-01"}', {}),
        ("date", '{"min": "2024-02-30"}', {}),
        ("date", '{"min": "2024-1-1"}', {}),
        ("date", '{"min": "2024-01-01"}', {"min": "2024-01-01"}),
        ("text", '{"max_length": 1000}', {"max_length": 1000}),
        ("text", '{"max_length": 1001}', {}),
        ("longtext", '{"max_length": 50000}', {"max_length": 50000}),
        ("longtext", '{"max_length": 50001}', {}),
        ("text", '{"max_length": true}', {}),
        ("text", '{"max_length": 2.5}', {}),
    ],
)  # fmt: skip
def test_stored_rules_are_re_validated_with_the_same_vocabulary(shared, data_type, stored, kept):
    _wid, fid = _raw_field(shared, data_type, stored)
    assert dict(wt.get_field(shared.conn, fid).rules) == kept


def test_values_are_still_saved_on_a_field_with_unreadable_rules(shared):
    wid, fid = _raw_field(shared, "number", "[1, 2]")
    task = make_task(shared, wid)
    wt.set_values(shared, "task", task, {fid: "5"})
    assert wt.get_values(shared.conn, "task", task) == {fid: 5.0}
    assert wt.update_field(shared, fid, rules={"min": 0})["rules_json"] == ("[1, 2]", '{"min": 0}')


@pytest.mark.parametrize("stored", ['{"a": 1}', "[[1]]", '[{"a": 1}]', "[1, [2]]", "null", "{}", '"x"'])
def test_stored_defaults_that_no_validator_could_accept_read_as_no_default(shared, stored):
    wid, fid = _raw_field(shared, "multichoice", None, stored)
    spec = wt.get_field(shared.conn, fid)
    assert spec.default in (None, "x") and hash(spec) is not None
    assert wt.default_values(shared.conn, wid) == {}  # nothing usable, and nothing raised


@pytest.mark.parametrize(
    ("stored", "expected"),
    [("[1, 2]", (1, 2)), ('["c1", "c2"]', ("c1", "c2")), ('"c1"', "c1"), ("7", 7), ("2.5", 2.5), ("true", True), ("[]", ())],
)
def test_stored_defaults_of_scalars_and_lists_of_scalars_are_decoded(shared, stored, expected):
    _wid, fid = _raw_field(shared, "text", None, stored)
    assert wt.get_field(shared.conn, fid).default == expected


def test_a_type_with_one_broken_field_still_describes_its_other_fields(shared):
    wid, _bad = _raw_field(shared, "number", "[1, 2]", '{"a": 1}')
    good = make_field(shared, wid, "number", rules={"min": 1}, default=2)
    specs = wt.describe_fields(shared.conn, wid)
    assert [s.id for s in specs][-1] == good and len(specs) == 2
    assert wt.default_values(shared.conn, wid) == {good: 2.0}


# ---- ids: nothing reaches the driver as a value it cannot bind

READS = [
    ("get_work_type", lambda c, x: wt.get_work_type(c, x)),
    ("usage_counts", lambda c, x: wt.usage_counts(c, x)),
    ("describe_fields", lambda c, x: wt.describe_fields(c, x)),
    ("get_field", lambda c, x: wt.get_field(c, x)),
    ("list_choices", lambda c, x: wt.list_choices(c, x)),
    ("default_values", lambda c, x: wt.default_values(c, x)),
]


@pytest.mark.parametrize(("name", "call"), READS, ids=[n for n, _ in READS])
@pytest.mark.parametrize("bad", [INT64_MAX + 1, 2**70, 10**30, INT64_MIN - 1, 0, -1, INT64_MAX, INT64_MIN])
def test_reads_by_an_id_no_row_has_say_not_found(shared, name, call, bad):
    with refuses("entity_not_found"):
        call(shared.conn, bad)


@pytest.mark.parametrize(("name", "call"), READS, ids=[n for n, _ in READS])
@pytest.mark.parametrize("bad", [True, False, "1", 1.0, None, [1], {"a": 1}, object(), b"1"])
def test_reads_by_an_id_that_is_not_an_integer_are_invalid(shared, name, call, bad):
    """``True`` is not row 1 and ``"1"`` / ``1.0`` do not match by SQLite affinity; objects never reach the driver."""
    with refuses("invalid_value"):
        call(shared.conn, bad)


def test_the_first_row_is_not_found_by_a_bool(bare_session):
    wid = make_type(bare_session)
    assert wid == 1
    with refuses("invalid_value"):
        wt.get_work_type(bare_session.conn, True)
    assert wt.get_work_type(bare_session.conn, 1)["id"] == 1


MUTATIONS = [
    ("update_work_type", lambda s, x: wt.update_work_type(s, x, name="שם")),
    ("archive_work_type", lambda s, x: wt.archive_work_type(s, x)),
    ("restore_work_type", lambda s, x: wt.restore_work_type(s, x)),
    ("set_default_workflow", lambda s, x: wt.set_default_workflow(s, x, None)),
    ("duplicate_work_type", lambda s, x: wt.duplicate_work_type(s, x)),
    ("create_field", lambda s, x: wt.create_field(s, x, "חדש", "text")),
    ("reorder_fields", lambda s, x: wt.reorder_fields(s, x, [])),
    ("update_field", lambda s, x: wt.update_field(s, x, label="חדש")),
    ("archive_field", lambda s, x: wt.archive_field(s, x)),
    ("restore_field", lambda s, x: wt.restore_field(s, x)),
    ("add_choice", lambda s, x: wt.add_choice(s, x, "חדש")),
    ("reorder_choices", lambda s, x: wt.reorder_choices(s, x, [])),
    ("rename_choice", lambda s, x: wt.rename_choice(s, x, "חדש")),
    ("recolor_choice", lambda s, x: wt.recolor_choice(s, x, None)),
    ("archive_choice", lambda s, x: wt.archive_choice(s, x)),
    ("restore_choice", lambda s, x: wt.restore_choice(s, x)),
]


@pytest.mark.parametrize(("name", "call"), MUTATIONS, ids=[n for n, _ in MUTATIONS])
@pytest.mark.parametrize("bad", [INT64_MAX + 1, 2**70, INT64_MIN - 1, 0, -1])
def test_mutations_by_an_id_no_row_has_say_not_found_and_write_nothing(shared, name, call, bad):
    audits = audit_count(shared.conn)
    with refuses("entity_not_found"):
        call(shared, bad)
    assert audit_count(shared.conn) == audits


@pytest.mark.parametrize(("name", "call"), MUTATIONS, ids=[n for n, _ in MUTATIONS])
@pytest.mark.parametrize("bad", [True, "1", 1.5, None, [1], {"a": 1}])
def test_mutations_by_an_id_that_is_not_an_integer_are_invalid_and_write_nothing(shared, name, call, bad):
    audits = audit_count(shared.conn)
    with refuses("invalid_value"):
        call(shared, bad)
    assert audit_count(shared.conn) == audits


@pytest.mark.parametrize("bad", [INT64_MAX + 1, 2**70, 10**30])
def test_links_to_rows_beyond_the_integer_range_mean_not_found(shared, bad):
    wid = make_type(shared)
    with refuses("entity_not_found"):
        wt.set_default_workflow(shared, wid, bad)
    with refuses("entity_not_found"):
        wt.create_work_type(shared, unique(), default_category_id=bad)
    with refuses("entity_not_found"):
        wt.update_work_type(shared, wid, default_category_id=bad)
    assert wt.get_work_type(shared.conn, wid)["default_workflow_id"] is None


@pytest.mark.parametrize("bad", [True, "1", 1.5, 0, -3])
def test_links_that_are_not_positive_integers_are_invalid(shared, bad):
    wid = make_type(shared)
    with refuses("invalid_value"):
        wt.set_default_workflow(shared, wid, bad)
    with refuses("invalid_value"):
        wt.create_work_type(shared, unique(), default_category_id=bad)


def test_reorder_with_ids_beyond_the_integer_range_is_a_mismatch(shared):
    wid = make_type(shared)
    a = make_field(shared, wid, "text")
    with refuses("worktype_reorder_mismatch"):
        wt.reorder_fields(shared, wid, [a, INT64_MAX + 1])
    with refuses("worktype_reorder_mismatch"):
        wt.reorder_fields(shared, wid, [INT64_MAX + 1])


# ---- text that the database cannot store

SURROGATES = ["\ud800", "x\udc00", "\udfffא", "😀\ud83d"]


@pytest.mark.parametrize("text", SURROGATES)
def test_lone_surrogates_are_refused_in_every_text_input(shared, text):
    wid = make_type(shared)
    fid = make_field(shared, wid, "number")
    cf = make_field(shared, wid, "choice")
    choice = wt.add_choice(shared, cf, unique("אפשרות"))
    audits = audit_count(shared.conn)
    types = count_rows(shared.conn, "work_type")
    calls = (
        lambda: wt.create_work_type(shared, text),
        lambda: wt.create_work_type(shared, unique(), description=text),
        lambda: wt.update_work_type(shared, wid, name=text),
        lambda: wt.update_work_type(shared, wid, description=text),
        lambda: wt.duplicate_work_type(shared, wid, name=text),
        lambda: wt.create_field(shared, wid, text, "text"),
        lambda: wt.create_field(shared, wid, unique("שדה"), "text", help_text=text),
        lambda: wt.create_field(shared, wid, unique("שדה"), "number", unit=text),
        lambda: wt.update_field(shared, fid, label=text),
        lambda: wt.update_field(shared, fid, help_text=text),
        lambda: wt.update_field(shared, fid, unit=text),
        lambda: wt.add_choice(shared, cf, text),
        lambda: wt.rename_choice(shared, choice, text),
    )
    for call in calls:
        with refuses("invalid_value"):
            call()
    assert audit_count(shared.conn) == audits and count_rows(shared.conn, "work_type") == types
    assert [c.label for c in wt.list_choices(shared.conn, cf)] != [text]
    assert wt.get_field(shared.conn, fid).label != text and wt.get_work_type(shared.conn, wid)["name"] != text


@pytest.mark.parametrize("text", SURROGATES)
@pytest.mark.parametrize("data_type", ["text", "longtext"])
def test_a_lone_surrogate_is_not_a_valid_default(shared, text, data_type):
    wid = make_type(shared)
    with refuses("fieldvalue_type"):
        make_field(shared, wid, data_type, default=text)
    fid = make_field(shared, wid, data_type)
    with refuses("fieldvalue_type"):
        wt.update_field(shared, fid, default=text)
    assert wt.get_field(shared.conn, fid).default is None


@pytest.mark.parametrize("text", ["שם 😀 עם אימוג'י", "‏שם עם סימן", "ａｂｃ", "a" * 200])
def test_unusual_but_storable_text_is_accepted(shared, text):
    wid = wt.create_work_type(shared, unique() + text[:150], description=text)
    assert wt.get_work_type(shared.conn, wid)["description"] == text


def test_a_resource_default_beyond_the_integer_range_is_refused_but_the_maximum_is_fine(shared):
    wid = make_type(shared)
    with refuses("fieldvalue_type"):
        make_field(shared, wid, "resource", default=INT64_MAX + 1)
    fid = make_field(shared, wid, "resource", default=INT64_MAX)
    assert wt.get_field(shared.conn, fid).default == INT64_MAX
    assert wt.default_values(shared.conn, wid) == {fid: INT64_MAX}
    with refuses("fieldvalue_type"):
        wt.update_field(shared, fid, default=2**64)
    assert wt.get_field(shared.conn, fid).default == INT64_MAX


@pytest.mark.parametrize(
    "failure", [OverflowError("Python int too large to convert to SQLite INTEGER"),
                UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")],
)  # fmt: skip
def test_an_unforeseen_driver_refusal_in_any_mutation_is_a_hebrew_validation_error(shared, monkeypatch, failure):
    """``_guard`` is the last line of defence behind the validators: the error has a Hebrew message and the
    operation leaves nothing behind."""
    wid = make_type(shared)
    audits = audit_count(shared.conn)

    def explode(*args, **kwargs):
        raise failure

    monkeypatch.setattr(store, "update", explode)
    with refuses("invalid_value") as info:
        wt.update_work_type(shared, wid, description="x")
    assert type(failure).__name__ in info.value.detail
    monkeypatch.undo()
    assert audit_count(shared.conn) == audits and wt.get_work_type(shared.conn, wid)["description"] is None
    wt.update_work_type(shared, wid, description="x")  # the shared still works


# ---- duplicate re-encodes what it copies; list filter; copy / pickle of specs


def test_duplicate_does_not_carry_malformed_stored_rules_or_defaults_into_new_rows(shared):
    wid, bad = _raw_field(shared, "number", '{"min": 1, "max": "x", "regex": "a"}', '{"a": 1}')
    good = make_field(shared, wid, "number", rules={"max": 9}, default=4)
    copy_id = wt.duplicate_work_type(shared, wid)
    rows = shared.conn.execute(
        "SELECT key, rules_json, default_json FROM field_definition WHERE work_type_id = ? ORDER BY position",
        (copy_id,),
    ).fetchall()
    assert [(r["key"], r["rules_json"], r["default_json"]) for r in rows] == [
        ("raw_field", '{"min": 1}', None),
        (wt.get_field(shared.conn, good).key, '{"max": 9}', "4.0"),
    ]
    assert dict(wt.describe_fields(shared.conn, copy_id)[0].rules) == {"min": 1}
    assert bad != good


@pytest.mark.parametrize("applies_to", [["task"], {"task"}, 5, b"task", object(), "Task", ""])
def test_list_work_types_refuses_garbage_filters(shared, applies_to):
    with refuses("invalid_value"):
        wt.list_work_types(shared.conn, applies_to=applies_to)


def test_specs_survive_copy_and_pickle(shared):
    import copy
    import pickle

    wid = make_type(shared)
    make_choice_field(shared, wid, multi=True)
    make_field(shared, wid, "number", rules={"min": 1, "max": 3}, default=2)
    for spec in wt.describe_fields(shared.conn, wid):
        for clone in (copy.copy(spec), copy.deepcopy(spec), pickle.loads(pickle.dumps(spec))):  # noqa: S301
            assert clone == spec and hash(clone) == hash(spec) and dict(clone.rules) == dict(spec.rules)
