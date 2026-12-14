"""Tests of manager_ist/repo.py (all SQL and every save rule) and of the demo-workspace tool."""

import dataclasses
import json
import re
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

from manager_ist import db, logic
from manager_ist import repo as repo_module
from manager_ist.repo import LOOKUPS, UserError
from manager_ist.workspace import check_workspace, open_workspace

TODAY = date(2026, 6, 15)
REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def repo(ws):
    return ws.repo


def status_id(repo, kind):
    return next(s["id"] for s in repo.list_items("status") if s["kind"] == kind)


def new_task(repo, title="משימה", participants=(), steps=(), **fields):
    return repo.save_task({"title": title, **fields}, list(participants), list(steps))


def errors(call, *args, **kwargs) -> str:
    """The Hebrew message of the UserError that the call must raise."""
    with pytest.raises(UserError) as error:
        call(*args, **kwargs)
    assert re.search("[\u0590-\u05ff]", str(error.value)), f"not Hebrew: {error.value!r}"
    return str(error.value)


# ------------------------------------------------------------------------------------------ settings


def test_default_settings(repo):
    assert repo.warn_days() == 3
    assert repo.urgent_limit() == 8
    assert repo.urgency_rules() == logic.DEFAULT_URGENCY
    assert repo.workspace_name() == "סביבת בדיקה"
    assert repo.get_setting("nothing") is None
    assert repo.get_setting("nothing", "fallback") == "fallback"


def test_set_and_get_setting_overwrites(repo):
    repo.set_setting("custom", "1")
    repo.set_setting("custom", "2")
    assert repo.get_setting("custom") == "2"


def test_settings_are_stored_in_the_database_and_survive_reopening(ws):
    ws.repo.set_warn_days(7)
    ws.repo.set_urgent_limit(12)
    ws.repo.set_urgency_rules(["created", "overdue"])
    ws.repo.set_workspace_name("שם חדש")
    ws.close()
    reopened = open_workspace(str(ws.folder))
    try:
        assert (reopened.repo.warn_days(), reopened.repo.urgent_limit()) == (7, 12)
        assert reopened.repo.urgency_rules() == ["created", "overdue"]
        assert reopened.name == "שם חדש"
    finally:
        reopened.close()


@pytest.mark.parametrize("value", [0, 1, 3, 365])
def test_warn_days_accepts_the_valid_range(repo, value):
    repo.set_warn_days(value)
    assert repo.warn_days() == value


@pytest.mark.parametrize("value", [-1, 366, 1000, "3", None, 3.5])
def test_warn_days_rejects_everything_else(repo, value):
    errors(repo.set_warn_days, value)
    assert repo.warn_days() == 3


@pytest.mark.parametrize("value", [1, 8, 100])
def test_urgent_limit_accepts_the_valid_range(repo, value):
    repo.set_urgent_limit(value)
    assert repo.urgent_limit() == value


@pytest.mark.parametrize("value", [0, -3, 101, "8", None])
def test_urgent_limit_rejects_everything_else(repo, value):
    errors(repo.set_urgent_limit, value)
    assert repo.urgent_limit() == 8


def test_urgency_rules_keep_the_given_order(repo):
    repo.set_urgency_rules(["status", "days_left", "priority"])
    assert repo.urgency_rules() == ["status", "days_left", "priority"]
    repo.set_urgency_rules([])
    assert repo.urgency_rules() == []  # no rules: tasks are listed by task number


@pytest.mark.parametrize("rules", [["nonsense"], ["overdue", "overdue"], ["priority", "x"]])
def test_urgency_rules_reject_unknown_or_repeated_criteria(repo, rules):
    errors(repo.set_urgency_rules, rules)
    assert repo.urgency_rules() == logic.DEFAULT_URGENCY


def test_damaged_stored_settings_fall_back_to_defaults(repo):
    repo.set_setting("warn_days", "many")
    repo.set_setting("urgent_limit", "")
    repo.set_setting("urgency_rules", "{not json")
    assert (repo.warn_days(), repo.urgent_limit(), repo.urgency_rules()) == (3, 8, logic.DEFAULT_URGENCY)
    repo.set_setting("urgency_rules", '{"a": 1}')
    assert repo.urgency_rules() == logic.DEFAULT_URGENCY
    repo.set_setting("urgency_rules", json.dumps(["created", "retired_rule", "priority"]))
    assert repo.urgency_rules() == ["created", "priority"]


def test_workspace_name_is_trimmed_and_required(repo):
    repo.set_workspace_name("  המעבדה  ")
    assert repo.workspace_name() == "המעבדה"
    errors(repo.set_workspace_name, "   ")
    assert repo.workspace_name() == "המעבדה"


# ------------------------------------------------------------------------------------------ lookups


def test_default_lists(repo):
    assert [s["name"] for s in repo.list_items("status")] == [
        "טרם החל",
        "ממתין לאישור",
        "בתהליך",
        "מעוכב",
        "הושלם",
        "בוטל",
        "מחזורי",
    ]
    assert [s["kind"] for s in repo.list_items("status")] == [*logic.STATUS_KINDS, "in_progress"]
    assert [s["name"] for s in repo.list_items("status") if s["recurring"]] == ["מחזורי"]
    assert [p["name"] for p in repo.list_items("priority")] == ["מיידי", "גבוה", "בינוני", "נמוך", "ללא דחיפות"]
    types = repo.list_items("task_type")
    assert [t["name"] for t in types] == list(db.DEFAULT_TASK_TYPES) and [t["catalog"] for t in types].count("") == 11
    assert (types[1]["name"], types[1]["catalog"]) == ("ניהול פרויקט", "engineering_project")
    assert repo.list_items("subject") == []
    first = repo.list_items("priority")[0]
    assert set(first) == {"id", "name", "sort", "archived"}
    assert set(repo.list_items("status")[0]) == {"id", "name", "sort", "archived", "kind", "recurring"}


@pytest.mark.parametrize("table", [t for t in LOOKUPS if t != "status"])
def test_add_items_append_to_every_list(repo, table):
    before = len(repo.list_items(table))
    a = repo.add_item(table, "  פריט ראשון ")
    b = repo.add_item(table, "פריט שני")
    items = repo.list_items(table)
    assert [i["name"] for i in items][-2:] == ["פריט ראשון", "פריט שני"]  # trimmed, in order
    assert len(items) == before + 2
    assert [i["id"] for i in items][-2:] == [a, b]
    assert items[-2]["sort"] < items[-1]["sort"]
    assert items[-1]["archived"] == 0


def test_add_status_needs_a_valid_kind(repo):
    new = repo.add_item("status", "בבדיקה", kind="in_progress")
    assert next(s for s in repo.list_items("status") if s["id"] == new)["kind"] == "in_progress"
    errors(repo.add_item, "status", "ללא סוג")
    errors(repo.add_item, "status", "סוג שגוי", kind="finished")
    assert [s["name"] for s in repo.list_items("status")][-1] == "בבדיקה"


def test_there_is_no_project_list_any_more(repo):
    assert LOOKUPS == ("subject", "task_type", "priority", "status")
    for call in (lambda: repo.list_items("project"), lambda: repo.add_item("project", "x"),
                 lambda: repo.usage_count("project", 1), lambda: repo.usage_counts("project"),
                 lambda: repo.delete_item("project", 1)):  # fmt: skip
        with pytest.raises(ValueError):
            call()


def test_unknown_extras_are_a_programming_error_not_a_user_error(repo):
    with pytest.raises(ValueError):
        repo.add_item("subject", "x", folder="C:\\")
    with pytest.raises(ValueError):
        repo.add_item("subject", "x", kind="done")
    with pytest.raises(ValueError):
        repo.update_item("subject", repo.add_item("subject", "y"), sort=9)


@pytest.mark.parametrize("name", ["", "   ", "\t\n", None])
def test_blank_names_are_refused_everywhere(repo, name):
    assert errors(repo.add_item, "subject", name) == "השם הוא שדה חובה"
    errors(repo.add_person, name)
    sid = repo.add_item("subject", "נושא")
    errors(repo.add_subtopic, sid, name)
    assert len(repo.list_items("subject")) == 1 and repo.list_people() == [] and repo.list_subtopics() == []


def test_duplicate_names_are_refused_in_every_list(repo):
    for table in [t for t in LOOKUPS if t not in ("status", "priority", "task_type")]:
        repo.add_item(table, "שם")
        assert errors(repo.add_item, table, "שם") == "שם זה כבר קיים"
        assert errors(repo.add_item, table, "  שם  ") == "שם זה כבר קיים"
        assert len(repo.list_items(table)) == 1
    assert errors(repo.add_item, "priority", "מיידי") == "שם זה כבר קיים"
    assert errors(repo.add_item, "task_type", "רכש") == "שם זה כבר קיים"
    assert errors(repo.add_item, "status", "הושלם", kind="done") == "שם זה כבר קיים"


def test_duplicate_names_ignore_latin_case_and_the_same_name_may_live_in_two_lists(repo):
    repo.add_item("subject", "Alpha")
    assert errors(repo.add_item, "subject", "ALPHA") == "שם זה כבר קיים"
    repo.add_item("priority", "Alpha")  # a different list


def test_an_archived_item_still_reserves_its_name(repo):
    sid = repo.add_item("subject", "ישן")
    repo.set_archived("subject", sid, True)
    assert errors(repo.add_item, "subject", "ישן") == "שם זה כבר קיים"


def test_update_item_renames(repo):
    a = repo.add_item("subject", "א")
    repo.add_item("subject", "ב")
    repo.update_item("subject", a, name="  א חדש ")
    assert [s["name"] for s in repo.list_items("subject")] == ["א חדש", "ב"]
    repo.update_item("subject", a, name="א חדש")  # the same name again is not a duplicate
    assert errors(repo.update_item, "subject", a, name="ב") == "שם זה כבר קיים"
    errors(repo.update_item, "subject", a, name="  ")
    assert [s["name"] for s in repo.list_items("subject")] == ["א חדש", "ב"]


def test_update_item_unknown_id_and_no_fields(repo):
    assert errors(repo.update_item, "subject", 999, name="x") == "הפריט לא נמצא"
    sid = repo.add_item("subject", "x")
    repo.update_item("subject", sid)  # nothing to change
    assert repo.list_items("subject")[0]["name"] == "x"


def test_status_kind_can_be_changed(repo):
    waiting = status_id(repo, "waiting")
    repo.update_item("status", waiting, kind="blocked")
    assert next(s for s in repo.list_items("status") if s["id"] == waiting)["kind"] == "blocked"
    errors(repo.update_item, "status", waiting, kind="nonsense")
    new_task(repo, status_id=waiting)
    assert repo.all_tasks(TODAY)[0].status_kind == "blocked"


REQUIRED = {"done": 'חייב להישאר לפחות סטטוס פעיל אחד מסוג "הושלם"',
            "not_started": 'חייב להישאר לפחות סטטוס פעיל אחד מסוג "טרם החל"'}  # fmt: skip


@pytest.mark.parametrize("kind", ["done", "not_started"])
def test_the_last_active_done_and_not_started_status_cannot_be_archived_or_retyped(repo, kind):
    only = status_id(repo, kind)
    repo.dirty = False
    assert errors(repo.set_archived, "status", only, True) == REQUIRED[kind]
    assert errors(repo.update_item, "status", only, kind="in_progress") == REQUIRED[kind]
    assert errors(repo.update_item, "status", only, name="שם חדש", kind="waiting") == REQUIRED[kind]
    status = next(s for s in repo.list_items("status") if s["id"] == only)
    assert status["kind"] == kind and not status["archived"] and status["name"] != "שם חדש"
    assert repo.dirty is False


@pytest.mark.parametrize("kind", ["done", "not_started"])
def test_a_second_active_status_of_the_kind_frees_the_first_but_never_both(repo, kind):
    first = status_id(repo, kind)
    second = repo.add_item("status", "סטטוס נוסף", kind=kind)
    repo.set_archived("status", first, True)
    assert errors(repo.set_archived, "status", second, True) == REQUIRED[kind]
    assert errors(repo.update_item, "status", second, kind="blocked") == REQUIRED[kind]
    repo.set_archived("status", first, False)  # restoring is always allowed
    repo.update_item("status", first, kind="blocked")  # two active ones again: either may change
    assert errors(repo.set_archived, "status", second, True) == REQUIRED[kind]


def test_status_rule_leaves_renaming_other_kinds_and_archived_statuses_alone(repo):
    done = status_id(repo, "done")
    repo.update_item("status", done, name="הסתיים", kind="done")  # same kind: only a rename
    assert next(s for s in repo.list_items("status") if s["id"] == done)["name"] == "הסתיים"
    for kind in ("in_progress", "waiting", "blocked", "cancelled"):
        repo.set_archived("status", status_id(repo, kind), True)  # not required kinds
    old = repo.add_item("status", "ישן", kind="done")
    repo.set_archived("status", old, True)
    repo.update_item("status", old, kind="cancelled")  # an archived status is not "active": free to change
    assert next(s for s in repo.list_items("status", True) if s["id"] == old)["kind"] == "cancelled"
    assert errors(repo.update_item, "status", 999, kind="done") == "הפריט לא נמצא"
    assert errors(repo.set_archived, "status", 999, True) == "הפריט לא נמצא"


def test_the_status_rule_does_not_apply_to_other_lists(repo):
    for p in repo.list_items("priority"):
        repo.set_archived("priority", p["id"], True)
    assert repo.list_items("priority") == []


def test_items_move_one_step_at_a_time(repo):
    ids = [repo.add_item("subject", name) for name in "abc"]
    for delta in (0, 2, -2, 5):
        with pytest.raises(ValueError):
            repo.move_item("subject", ids[0], delta)
    assert [s["id"] for s in repo.list_items("subject")] == ids


def test_only_the_lookup_tables_are_addressable(repo):
    removed = ("branch", "department", "grp")  # the organisational lists no longer exist
    others = ("person", "task", "setting", "subtopic", "subject; DROP TABLE task", "sqlite_master", "")
    for bad in (*others, *removed):
        with pytest.raises(ValueError):
            repo.list_items(bad)
        with pytest.raises(ValueError):
            repo.add_item(bad, "x")
        with pytest.raises(ValueError):
            repo.update_item(bad, 1, name="x")
        with pytest.raises(ValueError):
            repo.set_archived(bad, 1, True)
        with pytest.raises(ValueError):
            repo.move_item(bad, 1, 1)
    assert repo.conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 0  # the task table still exists


def test_archiving_hides_items_but_keeps_them(repo):
    a = repo.add_item("subject", "א")
    repo.add_item("subject", "ב")
    repo.set_archived("subject", a, True)
    assert [s["name"] for s in repo.list_items("subject")] == ["ב"]
    assert [s["name"] for s in repo.list_items("subject", include_archived=True)] == ["א", "ב"]
    assert repo.list_items("subject", include_archived=True)[0]["archived"] == 1
    repo.set_archived("subject", a, False)
    assert [s["name"] for s in repo.list_items("subject")] == ["א", "ב"]
    assert errors(repo.set_archived, "subject", 999, True) == "הפריט לא נמצא"


def test_an_item_in_use_can_be_archived_and_stays_on_its_tasks(repo):
    sid = repo.add_item("subject", "נושא")
    tid = new_task(repo, subject_id=sid)
    assert repo.usage_count("subject", sid) == 1
    repo.set_archived("subject", sid, True)
    assert repo.all_tasks(TODAY)[0].subject_name == "נושא"
    assert repo.get_task(tid)["subject_id"] == sid


def names(repo, table, **kw):
    return [i["name"] for i in repo.list_items(table, **kw)]


def test_move_item_swaps_neighbours(repo):
    for n in "אבגד":
        repo.add_item("subject", n)
    ids = {n: i["id"] for n, i in zip("אבגד", repo.list_items("subject"), strict=True)}
    repo.move_item("subject", ids["ג"], -1)
    assert names(repo, "subject") == ["א", "ג", "ב", "ד"]
    repo.move_item("subject", ids["א"], +1)
    assert names(repo, "subject") == ["ג", "א", "ב", "ד"]
    repo.move_item("subject", ids["ג"], -1)  # already first: nothing happens
    repo.move_item("subject", ids["ד"], +1)  # already last
    assert names(repo, "subject") == ["ג", "א", "ב", "ד"]
    assert [s["sort"] for s in repo.list_items("subject")] == [1, 2, 3, 4]
    assert errors(repo.move_item, "subject", 999, 1) == "הפריט לא נמצא"


def test_move_item_skips_archived_items_and_keeps_them_in_place(repo):
    for n in "אבגד":
        repo.add_item("subject", n)
    ids = {n: i["id"] for n, i in zip("אבגד", repo.list_items("subject"), strict=True)}
    repo.set_archived("subject", ids["ב"], True)
    repo.move_item("subject", ids["ד"], -1)  # the visible neighbour is ג
    assert names(repo, "subject") == ["א", "ד", "ג"]
    assert names(repo, "subject", include_archived=True) == ["א", "ב", "ד", "ג"]


def test_move_item_among_archived_items(repo):
    for n in "אבג":
        repo.add_item("subject", n)
    ids = {n: i["id"] for n, i in zip("אבג", repo.list_items("subject"), strict=True)}
    repo.set_archived("subject", ids["א"], True)
    repo.set_archived("subject", ids["ג"], True)
    repo.move_item("subject", ids["ג"], -1)
    assert names(repo, "subject", include_archived=True) == ["ג", "ב", "א"]


def test_move_item_repairs_equal_sort_values(repo):
    for n in "אבג":
        repo.add_item("subject", n)
    repo.conn.execute("UPDATE subject SET sort = 5")
    repo.conn.commit()
    ids = {s["name"]: s["id"] for s in repo.list_items("subject")}
    repo.move_item("subject", ids["ב"], -1)
    assert names(repo, "subject") == ["ב", "א", "ג"]
    assert sorted(s["sort"] for s in repo.list_items("subject")) == [1, 2, 3]


def test_move_status_and_priority_change_the_ranks_used_by_the_dashboard(repo):
    critical, high = (p["id"] for p in repo.list_items("priority")[:2])
    a = new_task(repo, "א", priority_id=critical)
    b = new_task(repo, "ב", priority_id=high)
    ranks = {r.id: r.priority_rank for r in repo.all_tasks(TODAY)}
    assert ranks[a] < ranks[b]
    repo.move_item("priority", critical, +1)
    ranks = {r.id: r.priority_rank for r in repo.all_tasks(TODAY)}
    assert ranks[b] < ranks[a]


def test_usage_count_for_every_kind_of_reference(repo):
    ids = {
        "subject": repo.add_item("subject", "נושא"),
        "task_type": repo.list_items("task_type")[0]["id"],
        "priority": repo.list_items("priority")[0]["id"],
        "status": status_id(repo, "waiting"),
    }
    ids["subtopic"] = repo.add_subtopic(ids["subject"], "תת")
    for table, item_id in ids.items():
        assert repo.usage_count(table, item_id) == 0
    new_task(
        repo, subject_id=ids["subject"], subtopic_id=ids["subtopic"],
        type_id=ids["task_type"], priority_id=ids["priority"], status_id=ids["status"],
    )  # fmt: skip
    new_task(repo, status_id=ids["status"])
    expected = {"status": 2}
    for table, item_id in ids.items():
        assert repo.usage_count(table, item_id) == expected.get(table, 1), table


def test_usage_count_of_a_person_counts_each_task_once(repo):
    p = repo.add_person("דנה")
    q = repo.add_person("נועם")
    new_task(repo, "ראשונה", responsible_id=p)
    new_task(repo, "שנייה", issuer_id=p)
    new_task(repo, "שלישית", participants=[p], responsible_id=q)
    new_task(repo, "רביעית", responsible_id=p, issuer_id=p)  # both roles: still one task
    new_task(repo, "חמישית", issuer_id=p, participants=[p])  # issuer and participant: still one task
    new_task(repo, "שישית", responsible_id=q)
    new_task(repo, "שביעית", enterer_id=p)
    new_task(repo, "שמינית", enterer_id=p, issuer_id=p, responsible_id=p)  # every role: still one task
    assert repo.usage_count("person", p) == 7
    assert repo.usage_count("person", q) == 2
    assert repo.usage_count("person", 999) == 0


def test_usage_count_includes_archived_tasks_and_refuses_unknown_tables(repo):
    sid = repo.add_item("subject", "נושא")
    tid = new_task(repo, subject_id=sid)
    repo.set_task_archived(tid, True)
    assert repo.usage_count("subject", sid) == 1
    with pytest.raises(ValueError):
        repo.usage_count("setting", 1)


def count(repo, table):
    return repo.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_deleting_tasks_removes_them_with_their_steps_and_documents(repo):
    person = repo.add_person("דנה")
    steps = [{"title": "שלב", "documents": [r"C:\docs\a.docx"]}, {"title": "עוד שלב"}]
    gone = new_task(repo, "ישנה", participants=[person], steps=steps, responsible_id=person)
    kept = new_task(repo, "פעילה", participants=[person], steps=steps)
    other = new_task(repo, "בארכיון אחר")
    for task_id in (gone, other):
        repo.set_task_archived(task_id, True)
    with repo.conn:
        repo.conn.execute("INSERT INTO person_task_order (person_id, task_id, position) VALUES (?, ?, 1)", (person, gone))
    assert repo.delete_tasks([gone]) == 1
    assert {t.id for t in repo.all_tasks(TODAY)} == {kept, other}
    assert (count(repo, "task"), count(repo, "task_person"), count(repo, "task_step")) == (2, 1, 2)
    assert count(repo, "step_document") == 1  # the documents of the deleted task went with its steps
    assert count(repo, "person_task_order") == 0  # so did its place in the order a person set
    assert [p["name"] for p in repo.list_people()] == ["דנה"]  # people and lookups stay


def test_tasks_can_be_deleted_whether_or_not_they_are_archived(repo):
    active = new_task(repo, "פעילה", steps=[{"title": "שלב"}])
    archived = new_task(repo, "ישנה")
    third = new_task(repo, "שלישית")
    repo.set_task_archived(archived, True)
    assert repo.delete_tasks([active, archived, 999]) == 2  # 999 does not exist: ignored
    assert repo.delete_tasks([active]) == 0  # already gone
    assert repo.delete_tasks([]) == 0
    assert [r.id for r in repo.all_tasks(TODAY)] == [third]
    assert count(repo, "task_step") == 0


def test_deleting_tasks_marks_the_workspace_changed_only_when_something_went(repo):
    task_id = new_task(repo)
    repo.dirty = False
    assert repo.delete_tasks([999]) == 0
    assert not repo.dirty
    assert repo.delete_tasks([task_id, task_id]) == 1  # a repeated number is deleted once
    assert repo.dirty


def test_deleting_tasks_is_all_or_nothing(repo):
    ids = [new_task(repo, f"משימה {i}", steps=[{"title": "שלב"}]) for i in range(3)]
    with repo.conn:
        repo.conn.execute(
            f"CREATE TRIGGER stop BEFORE DELETE ON task WHEN old.id = {ids[2]} BEGIN SELECT RAISE(ABORT, 'no'); END"
        )
    with pytest.raises(sqlite3.DatabaseError):
        repo.delete_tasks(ids)
    assert [r.id for r in repo.all_tasks(TODAY)] == ids and count(repo, "task_step") == 3


def test_usage_counts_of_a_whole_list_equal_the_usage_count_of_each_item(repo):
    subject = repo.add_item("subject", "נושא")
    spare = repo.add_item("subject", "נושא שאין בו משימות")
    subtopic = repo.add_subtopic(subject, "תת")
    p, q, r, unused = (repo.add_person(name) for name in ("דנה", "נועם", "רות", "ללא משימות"))
    waiting = status_id(repo, "waiting")
    new_task(repo, "א", responsible_id=p, issuer_id=p, enterer_id=p, participants=[q], subject_id=subject,
             subtopic_id=subtopic, status_id=waiting)  # fmt: skip
    new_task(repo, "ב", issuer_id=q, participants=[p, r], status_id=waiting)
    archived = new_task(repo, "ג", responsible_id=r, subject_id=subject)
    repo.set_task_archived(archived, True)
    new_task(repo, "ללא הפניות")
    assert repo.usage_counts("status")[waiting] == 2
    assert repo.usage_counts("subtopic") == {subtopic: 1}
    assert repo.usage_counts("subject") == {subject: 2}  # an archived task counts; an unused item is absent
    assert repo.usage_counts("person") == {p: 2, q: 2, r: 2}  # every role of one task counts that task once
    assert spare not in repo.usage_counts("subject") and unused not in repo.usage_counts("person")
    for table in (*LOOKUPS, "subtopic", "person"):
        if table == "person":
            items = repo.list_people(include_archived=True)
        elif table == "subtopic":
            items = repo.list_subtopics(include_archived=True)
        else:
            items = repo.list_items(table, include_archived=True)
        counts = repo.usage_counts(table)
        assert None not in counts and all(count > 0 for count in counts.values())
        for item in items:
            assert counts.get(item["id"], 0) == repo.usage_count(table, item["id"]), (table, item["name"])


def test_usage_counts_refuse_an_unknown_table_and_ask_for_one_query(repo):
    for table in ("setting", "task", "task_person", "", "x; DROP TABLE task"):
        with pytest.raises(ValueError):
            repo.usage_counts(table)
    statements = []
    repo.conn.set_trace_callback(statements.append)
    for table in ("person", "subject", "subtopic"):
        repo.usage_counts(table)
    repo.conn.set_trace_callback(None)
    assert len(statements) == 3


# ------------------------------------------------------------------------------------------ deleting list items


def task_of(repo, task_id):
    return repo.get_task(task_id)


def test_deleting_an_unused_item_of_every_list_changes_no_task(repo):
    task = new_task(repo, "לא קשורה")
    subject = repo.add_item("subject", "נושא")
    ids = {
        "subject": subject,
        "subtopic": repo.add_subtopic(subject, "תת"),
        "task_type": repo.add_item("task_type", "סוג"),
        "priority": repo.add_item("priority", "דחיפות"),
        "status": status_id(repo, "waiting"),
        "person": repo.add_person("דנה"),
    }
    for table in ("subtopic", "subject", "task_type", "priority", "status", "person"):
        assert repo.delete_item(table, ids[table]) == 0, table  # an unused status needs no replacement
        assert errors(repo.delete_item, table, ids[table]) == "הפריט לא נמצא"  # it is really gone
    assert repo.list_people(include_archived=True) == [] and repo.list_subtopics(include_archived=True) == []
    assert repo.list_items("subject", include_archived=True) == []
    assert "ממתין לאישור" not in names(repo, "status", include_archived=True)
    assert [r.id for r in repo.all_tasks(TODAY)] == [task]


def test_deleting_a_subject_takes_its_subtopics_and_empties_the_field_of_its_tasks(repo):
    subject, other = repo.add_item("subject", "נושא"), repo.add_item("subject", "אחר")
    sub, sub2 = repo.add_subtopic(subject, "תת"), repo.add_subtopic(subject, "עוד")
    foreign = repo.add_subtopic(other, "של אחר")
    person = repo.add_person("דנה")
    a = new_task(repo, "א", subject_id=subject, subtopic_id=sub, responsible_id=person, description="תיאור")
    b = new_task(repo, "ב", subject_id=subject)
    c = new_task(repo, "ג", subject_id=other, subtopic_id=foreign)
    repo.set_task_archived(b, True)  # an archived task is changed too
    assert repo.usage_count("subject", subject) == 2
    assert repo.delete_item("subject", subject) == 2
    assert names(repo, "subject", include_archived=True) == ["אחר"]
    assert [t["name"] for t in repo.list_subtopics(include_archived=True)] == ["של אחר"]
    for task_id in (a, b):
        task = repo.get_task(task_id)
        assert (task["subject_id"], task["subtopic_id"]) == (None, None)
    kept = repo.get_task(a)
    assert (kept["title"], kept["description"], kept["responsible_id"]) == ("א", "תיאור", person)
    assert repo.get_task(b)["archived_at"] is not None
    assert (repo.get_task(c)["subject_id"], repo.get_task(c)["subtopic_id"]) == (other, foreign)
    assert sub2 not in [t["id"] for t in repo.list_subtopics(include_archived=True)]


def test_deleting_a_subject_with_only_subtopics_and_archived_ones(repo):
    subject = repo.add_item("subject", "נושא")
    sub = repo.add_subtopic(subject, "תת")
    repo.set_subtopic_archived(sub, True)
    assert repo.delete_item("subject", subject) == 0
    assert repo.list_subtopics(include_archived=True) == []


def test_deleting_a_subtopic_keeps_the_subject_of_its_tasks(repo):
    subject = repo.add_item("subject", "נושא")
    sub, spare = repo.add_subtopic(subject, "תת"), repo.add_subtopic(subject, "אחר")
    task_id = new_task(repo, "א", subtopic_id=sub)
    assert repo.delete_item("subtopic", sub) == 1
    task = repo.get_task(task_id)
    assert (task["subject_id"], task["subtopic_id"]) == (subject, None)
    assert [t["id"] for t in repo.list_subtopics()] == [spare]


def test_deleting_a_priority_leaves_its_tasks_without_one(repo):
    first, second = repo.list_items("priority")[0]["id"], repo.list_items("priority")[1]["id"]
    a = new_task(repo, "א", priority_id=first)
    b = new_task(repo, "ב", priority_id=second)
    assert repo.delete_item("priority", first) == 1
    assert repo.get_task(a)["priority_id"] is None and repo.get_task(b)["priority_id"] == second
    assert {r.id: r.priority_rank for r in repo.all_tasks(TODAY)}[a] == 9999  # as any task without one
    assert first not in [i["id"] for i in repo.list_items("priority", include_archived=True)]


def test_deleting_a_task_type_takes_its_default_steps_and_never_a_file(repo, tmp_path):
    kept_type, doomed = repo.list_items("task_type")[0]["id"], repo.add_item("task_type", "לפרק")
    repo.set_type_steps(doomed, ["א", "ב"])
    repo.set_type_steps(kept_type, ["ג"])
    format_file = tmp_path / "טופס.docx"
    format_file.write_text("x", encoding="utf-8")
    with repo.conn:
        step = repo.conn.execute("SELECT id FROM task_type_step WHERE type_id = ?", (doomed,)).fetchone()[0]
        repo.conn.execute(
            "INSERT INTO type_step_format (type_step_id, position, rel_path) VALUES (?, 1, ?)", (step, "טופס.docx")
        )
    task_id = new_task(repo, "א", type_id=doomed, steps=[{"title": "שלב משלו"}])
    assert repo.usage_count("task_type", doomed) == 1
    assert repo.delete_item("task_type", doomed) == 1
    assert repo.get_task(task_id)["type_id"] is None
    assert [s["title"] for s in repo.get_task(task_id)["steps"]] == ["שלב משלו"]  # its own steps stay
    assert repo.type_steps(doomed) == [] and repo.type_steps(kept_type) == ["ג"]
    assert count(repo, "type_step_format") == 0  # only the database rows go
    assert format_file.read_text(encoding="utf-8") == "x"
    assert doomed not in [t["id"] for t in repo.list_items("task_type", include_archived=True)]


def test_deleting_a_person_removes_them_from_every_role(repo):
    p, q = repo.add_person("דנה"), repo.add_person("נועם")
    a = new_task(repo, "א", responsible_id=p, issuer_id=q, enterer_id=p, participants=[p, q])
    b = new_task(repo, "ב", issuer_id=p, participants=[q])
    c = new_task(repo, "ג", responsible_id=q, participants=[p])
    d = new_task(repo, "ד", responsible_id=q, enterer_id=q)
    repo.set_task_archived(c, True)
    with repo.conn:
        repo.conn.execute("INSERT INTO person_task_order (person_id, task_id, position) VALUES (?, ?, 1)", (p, a))
    assert repo.usage_count("person", p) == 3
    assert repo.delete_item("person", p) == 3
    assert [x["name"] for x in repo.list_people(include_archived=True)] == ["נועם"]
    task = repo.get_task(a)
    assert (task["responsible_id"], task["issuer_id"], task["enterer_id"], task["participants"]) == (None, q, None, [q])
    assert (repo.get_task(b)["issuer_id"], repo.get_task(b)["participants"]) == (None, [q])
    assert (repo.get_task(c)["responsible_id"], repo.get_task(c)["participants"]) == (q, [])
    assert (repo.get_task(d)["responsible_id"], repo.get_task(d)["enterer_id"]) == (q, q)
    assert count(repo, "person_task_order") == 0 and count(repo, "task") == 4
    assert repo.usage_count("person", q) == 4


def test_deleting_an_item_stamps_the_tasks_it_changed_only(repo, monkeypatch):
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-01-01T08:00:00")
    sid = repo.add_item("subject", "נושא")
    used, untouched = new_task(repo, "א", subject_id=sid), new_task(repo, "ב")
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-02-02T09:00:00")
    repo.delete_item("subject", sid)
    assert repo.get_task(used)["updated_at"] == "2026-02-02T09:00:00"
    assert repo.get_task(untouched)["updated_at"] == "2026-01-01T08:00:00"


def test_a_used_status_needs_another_active_status_to_move_its_tasks_to(repo):
    waiting, working = status_id(repo, "waiting"), status_id(repo, "in_progress")
    a = new_task(repo, "א", status_id=waiting)
    b = new_task(repo, "ב", status_id=waiting)
    c = new_task(repo, "ג", status_id=working)
    repo.set_task_archived(b, True)
    assert repo.usage_count("status", waiting) == 2
    assert "סטטוס אחר" in errors(repo.delete_item, "status", waiting)  # no replacement given
    assert "סטטוס אחר" in errors(repo.delete_item, "status", waiting, 999)  # one that does not exist
    assert "סטטוס אחר" in errors(repo.delete_item, "status", waiting, waiting)  # itself
    repo.set_archived("status", working, True)
    assert "סטטוס אחר" in errors(repo.delete_item, "status", waiting, working)  # an archived one
    repo.set_archived("status", working, False)
    cycle = next(s["id"] for s in repo.list_items("status") if s["recurring"])  # the seeded one
    assert "מחזורי" in errors(repo.delete_item, "status", waiting, cycle)  # the moved tasks would have no cycle
    assert [repo.get_task(i)["status_id"] for i in (a, b, c)] == [waiting, waiting, working]  # nothing changed
    assert waiting in [s["id"] for s in repo.list_items("status")]
    assert repo.delete_item("status", waiting, working) == 2
    assert [repo.get_task(i)["status_id"] for i in (a, b, c)] == [working] * 3
    assert waiting not in [s["id"] for s in repo.list_items("status", include_archived=True)]
    assert repo.get_task(b)["archived_at"] is not None


def test_a_status_that_tasks_use_cannot_be_made_recurring_because_they_would_have_no_cycle(repo):
    working = status_id(repo, "in_progress")
    task = new_task(repo, "א", status_id=working)
    assert "כל כמה זמן" in errors(repo.update_item, "status", working, recurring=True)
    assert not next(s for s in repo.list_items("status") if s["id"] == working)["recurring"]
    spare = repo.add_item("status", "ריק", kind="in_progress")  # a status nobody uses may be made recurring
    repo.update_item("status", spare, recurring=True)
    repo.update_item("status", spare, recurring=True)  # and saying it again changes nothing
    assert repo.get_task(task)["status_id"] == working


def test_moving_tasks_to_a_done_status_sets_the_completion_date_and_away_from_it_clears_it(repo):
    done, working = status_id(repo, "done"), status_id(repo, "in_progress")
    extra_done = repo.add_item("status", "הסתיים", kind="done")  # so that the original may go
    a = new_task(repo, "א", status_id=working)
    b = new_task(repo, "ב", status_id=done, completed_date="2026-03-03")
    c = new_task(repo, "ג", status_id=done)
    repo.delete_item("status", working, extra_done)
    assert repo.get_task(a)["completed_date"] == date.today().isoformat()
    repo.delete_item("status", done, extra_done)
    assert repo.get_task(b)["completed_date"] == "2026-03-03"  # done to done: the date stays
    assert repo.get_task(c)["completed_date"] is not None
    open_status = status_id(repo, "waiting")
    repo.add_item("status", "סיום", kind="done")  # a done status stays, so extra_done may go
    repo.delete_item("status", extra_done, open_status)
    assert [repo.get_task(i)["completed_date"] for i in (a, b, c)] == [None] * 3
    assert {repo.get_task(i)["status_id"] for i in (a, b, c)} == {open_status}


def test_the_last_active_done_or_not_started_status_can_never_be_deleted(repo):
    done, not_started = status_id(repo, "done"), status_id(repo, "not_started")
    task_id = new_task(repo, "א", status_id=done)
    other = status_id(repo, "waiting")
    assert 'מסוג "הושלם"' in errors(repo.delete_item, "status", done)
    assert 'מסוג "הושלם"' in errors(repo.delete_item, "status", done, other)  # nor with a replacement
    assert 'מסוג "טרם החל"' in errors(repo.delete_item, "status", not_started)
    assert 'מסוג "טרם החל"' in errors(repo.ensure_deletable, "status", not_started)
    repo.ensure_deletable("status", other)  # no error: it is deletable
    assert repo.get_task(task_id)["status_id"] == done
    second = repo.add_item("status", "הסתיים", kind="done")
    repo.delete_item("status", done, second)  # now another active one of its kind remains
    assert repo.get_task(task_id)["status_id"] == second
    assert 'מסוג "הושלם"' in errors(repo.delete_item, "status", second)  # and now it is the last one
    repo.add_item("status", "סיום", kind="done")
    repo.set_archived("status", second, True)
    repo.delete_item("status", second, other)  # an archived status is not "the last active one"
    assert repo.get_task(task_id)["status_id"] == other


def test_ensure_deletable_checks_the_item_and_the_table(repo):
    assert errors(repo.ensure_deletable, "person", 999) == "הפריט לא נמצא"
    for table in ("project", "task", "setting", "", "person; DROP TABLE task"):
        with pytest.raises(ValueError):
            repo.ensure_deletable(table, 1)
        with pytest.raises(ValueError):
            repo.delete_item(table, 1)
    assert count(repo, "task") == 0 and repo.list_people() == []


def test_a_person_with_a_place_in_the_organisation_is_not_deleted_before_he_leaves_it(repo):
    from manager_ist import org

    unit = org.add_unit(repo, "ענף א")
    dana, gil = repo.add_person("דנה"), repo.add_person("גיל")
    org.assign(repo, dana, unit, "member")
    org.assign(repo, gil, unit, None)  # in a unit, but not a user: his tasks belong to the unit
    for person in (dana, gil):
        assert "מבנה ארגוני" in errors(repo.ensure_deletable, "person", person)
        assert "מבנה ארגוני" in errors(repo.delete_item, "person", person)
    assert {p["id"] for p in repo.list_people()} == {dana, gil}
    for person in (dana, gil):
        org.remove_user(repo, person)  # leaves the unit, the role and the code
        repo.delete_item("person", person)
    assert repo.list_people() == []


def test_a_failed_deletion_changes_nothing(repo):
    p = repo.add_person("דנה")
    sid = repo.add_item("subject", "נושא")
    sub = repo.add_subtopic(sid, "תת")
    waiting, working = status_id(repo, "waiting"), status_id(repo, "in_progress")
    a = new_task(repo, "א", responsible_id=p, participants=[p], subject_id=sid, subtopic_id=sub, status_id=waiting)
    before = repo.get_task(a)
    with repo.conn:
        for table in ("person", "subtopic", "subject", "status"):
            repo.conn.execute(
                f"CREATE TRIGGER stop_{table} BEFORE DELETE ON {table} BEGIN SELECT RAISE(ABORT, 'no'); END"
            )
    for table, item_id, args in (("person", p, ()), ("subject", sid, ()), ("status", waiting, (working,))):
        with pytest.raises(sqlite3.DatabaseError):
            repo.delete_item(table, item_id, *args)
        assert repo.get_task(a) == before, table  # the tasks were not touched either
        assert not repo.conn.in_transaction
    assert [x["id"] for x in repo.list_people()] == [p] and [t["id"] for t in repo.list_subtopics()] == [sub]
    assert repo.dirty is True  # from the set-up writes: the failed deletions added nothing


# ------------------------------------------------------------------------------------------ subtopics


def test_subtopics_belong_to_a_subject_and_keep_their_order(repo):
    s1, s2 = repo.add_item("subject", "א"), repo.add_item("subject", "ב")
    a = repo.add_subtopic(s1, "ראשון")
    b = repo.add_subtopic(s1, "  שני ")
    c = repo.add_subtopic(s2, "אחר")
    assert [t["name"] for t in repo.list_subtopics(s1)] == ["ראשון", "שני"]
    assert [t["name"] for t in repo.list_subtopics(s2)] == ["אחר"]
    assert [t["id"] for t in repo.list_subtopics()] == [a, b, c]
    assert set(repo.list_subtopics(s1)[0]) == {"id", "subject_id", "name", "sort", "archived"}
    assert repo.list_subtopics(s1)[0]["subject_id"] == s1
    assert repo.list_subtopics(999) == []


def test_subtopic_names_are_unique_within_a_subject_only(repo):
    s1, s2 = repo.add_item("subject", "א"), repo.add_item("subject", "ב")
    repo.add_subtopic(s1, "זהה")
    repo.add_subtopic(s2, "זהה")
    assert errors(repo.add_subtopic, s1, "זהה") == "שם זה כבר קיים"
    assert errors(repo.add_subtopic, 999, "x") == "הנושא לא נמצא"


def test_update_archive_and_move_subtopics(repo):
    s1, s2 = repo.add_item("subject", "א"), repo.add_item("subject", "ב")
    a, b, c = (repo.add_subtopic(s1, n) for n in ("א1", "א2", "א3"))
    other = repo.add_subtopic(s2, "ב1")
    repo.update_subtopic(a, "א1 חדש")
    assert errors(repo.update_subtopic, a, "א2") == "שם זה כבר קיים"
    errors(repo.update_subtopic, a, " ")
    assert errors(repo.update_subtopic, 999, "x") == "הפריט לא נמצא"
    repo.move_subtopic(c, -1)
    assert [t["name"] for t in repo.list_subtopics(s1)] == ["א1 חדש", "א3", "א2"]
    repo.move_subtopic(a, -1)  # first already
    repo.move_subtopic(other, +1)  # the only one of its subject
    assert [t["name"] for t in repo.list_subtopics(s2)] == ["ב1"]
    repo.set_subtopic_archived(b, True)
    assert [t["name"] for t in repo.list_subtopics(s1)] == ["א1 חדש", "א3"]
    assert [t["name"] for t in repo.list_subtopics(s1, include_archived=True)] == ["א1 חדש", "א3", "א2"]
    repo.set_subtopic_archived(b, False)
    assert len(repo.list_subtopics(s1)) == 3
    assert errors(repo.move_subtopic, 999, 1) == "הפריט לא נמצא"


# ------------------------------------------------------------------------------------------ people


def test_add_and_list_people(repo):
    p = repo.add_person("  דנה לוי ")
    q = repo.add_person("נועם")
    people = {x["id"]: x for x in repo.list_people()}
    assert people[p]["name"] == "דנה לוי"
    assert people[q]["name"] == "נועם"
    assert set(people[p]) == {"id", "name", "archived", "issuer_rank"}
    assert people[p]["archived"] == 0 and people[p]["issuer_rank"] is None  # nobody has a rank at first



def test_people_are_listed_alphabetically_with_hebrew_final_letters_folded(repo):
    for name in ["דנה", "דן", "גיל", "אורי", "דנית", "ברק", "Alon"]:
        repo.add_person(name)
    assert [p["name"] for p in repo.list_people()] == ["Alon", "אורי", "ברק", "גיל", "דן", "דנה", "דנית"]


def test_person_names_are_unique_and_required(repo):
    repo.add_person("דנה")
    assert errors(repo.add_person, "  דנה ") == "שם זה כבר קיים"
    assert errors(repo.add_person, "") == "השם הוא שדה חובה"
    assert [p["name"] for p in repo.list_people()] == ["דנה"]



def test_update_person(repo):
    p = repo.add_person("דנה")
    repo.add_person("נועם")
    repo.update_person(p, name="  דנה כהן ")
    assert [x["name"] for x in repo.list_people()] == ["דנה כהן", "נועם"]
    repo.update_person(p, name="דנה כהן")  # the same name again is not a duplicate
    assert errors(repo.update_person, p, name="נועם") == "שם זה כבר קיים"
    errors(repo.update_person, p, name="")
    assert errors(repo.update_person, 999, name="x") == "הפריט לא נמצא"
    assert [x["name"] for x in repo.list_people()] == ["דנה כהן", "נועם"]



def test_archived_people_are_hidden_but_kept(repo):
    p = repo.add_person("דנה")
    repo.add_person("נועם")
    repo.set_person_archived(p, True)
    assert [x["name"] for x in repo.list_people()] == ["נועם"]
    assert [x["name"] for x in repo.list_people(include_archived=True)] == ["דנה", "נועם"]
    repo.set_person_archived(p, False)
    assert len(repo.list_people()) == 2
    assert errors(repo.set_person_archived, 999, True) == "הפריט לא נמצא"


# ------------------------------------------------------------------------------------------ default steps


def test_default_steps_of_the_experiment_type(repo):
    experiment = next(t["id"] for t in repo.list_items("task_type") if t["name"] == "ניהול ניסויים")
    assert repo.type_steps(experiment) == [
        "הגדרת מטרת הניסוי",
        "תכנון הניסוי",
        "הכנות",
        "ביצוע הניסוי",
        "ניתוח תוצאות",
        "סיכום ותיעוד",
    ]
    general = repo.list_items("task_type")[0]["id"]
    assert repo.type_steps(general) == []


def test_set_type_steps_replaces_the_list(repo):
    general = repo.list_items("task_type")[0]["id"]
    repo.set_type_steps(general, ["  שלב א ", "", "שלב ב", "   ", "שלב ג"])
    assert repo.type_steps(general) == ["שלב א", "שלב ב", "שלב ג"]
    repo.set_type_steps(general, ["חדש"])
    assert repo.type_steps(general) == ["חדש"]
    repo.set_type_steps(general, [])
    assert repo.type_steps(general) == []
    assert errors(repo.set_type_steps, 999, ["x"]) == "הפריט לא נמצא"


def test_changing_a_template_never_changes_existing_task_steps(repo):
    experiment = next(t["id"] for t in repo.list_items("task_type") if t["name"] == "ניהול ניסויים")
    steps = [{"title": t, "done": i < 2} for i, t in enumerate(repo.type_steps(experiment))]
    tid = new_task(repo, type_id=experiment, steps=steps)
    repo.set_type_steps(experiment, ["רק שלב אחד"])
    assert [s["title"] for s in repo.get_task(tid)["steps"]] == [s["title"] for s in steps]
    assert [s["done"] for s in repo.get_task(tid)["steps"]] == [True, True, False, False, False, False]


def test_type_steps_follow_their_type_in_use(repo):
    general = repo.list_items("task_type")[0]["id"]
    repo.set_type_steps(general, ["א", "ב"])
    repo.set_archived("task_type", general, True)
    assert repo.type_steps(general) == ["א", "ב"]


# ------------------------------------------------------------------------------------------ save_task: basics


def test_minimal_task(repo, monkeypatch):
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-06-15T09:30:00")
    tid = new_task(repo, "  משימה ראשונה  ")
    task = repo.get_task(tid)
    assert task["title"] == "משימה ראשונה"
    assert task["status_id"] == status_id(repo, "not_started")  # the first status of the list
    assert (task["description"], task["notes"], task["folder"]) == ("", "", "")
    for column in ("type_id", "subject_id", "subtopic_id", "project_id", "issuer_id", "enterer_id",
                   "responsible_id", "priority_id", "received_date", "start_date", "original_due", "current_due",
                   "completed_date", "archived_at"):  # fmt: skip
        assert task[column] is None, column
    assert task["created_at"] == task["updated_at"] == "2026-06-15T09:30:00"
    assert task["participants"] == [] and task["steps"] == []
    assert not {"branch_id", "department_id", "group_id"} & set(task)
    assert tid == 1
    assert new_task(repo, "שנייה") == 2


def set_hidden_columns(repo, task_id) -> int:
    """Fills the three columns that left the program (notes, project, received date) the way an old file has them."""
    with repo.conn:
        project = repo.conn.execute("INSERT INTO project (name, sort) VALUES ('פרויקט ישן', 1)").lastrowid
        repo.conn.execute(
            "UPDATE task SET notes = 'הערה ישנה', project_id = ?, received_date = '2026-05-01' WHERE id = ?",
            (project, task_id),
        )
    return project


def test_a_save_keeps_the_columns_that_left_the_program(repo):
    tid = new_task(repo, "ישנה", description="תיאור")
    project = set_hidden_columns(repo, tid)
    task = repo.get_task(tid)
    task["title"], task["description"] = "ערוכה", ""
    repo.save_task(task, [], [])  # also when the data given has none of them at all
    repo.save_task({"id": tid, "title": "שוב ערוכה"}, [], [])
    kept = repo.get_task(tid)
    assert (kept["title"], kept["description"]) == ("שוב ערוכה", "")
    assert (kept["notes"], kept["project_id"], kept["received_date"]) == ("הערה ישנה", project, "2026-05-01")
    assert "notes" not in {f.name for f in dataclasses.fields(logic.TaskRow)}


def test_a_new_task_has_no_notes_project_or_received_date_even_when_given_some(repo):
    tid = new_task(repo, "חדשה", notes="x", project_id=1, received_date="2026-05-01")
    task = repo.get_task(tid)
    assert (task["notes"], task["project_id"], task["received_date"]) == ("", None, None)


@pytest.mark.parametrize("title", ["", "   ", "\n\t", None])
def test_title_is_required(repo, title):
    assert errors(repo.save_task, {"title": title}, [], []) == "שם המשימה הוא שדה חובה"
    assert errors(repo.save_task, {}, [], []) == "שם המשימה הוא שדה חובה"
    assert repo.all_tasks(TODAY) == []


def test_every_field_round_trips(repo):
    subject = repo.add_item("subject", "נושא")
    sub = repo.add_subtopic(subject, "תת")
    issuer, resp, other = repo.add_person("נותן"), repo.add_person("אחראי"), repo.add_person("משתתף")
    enterer = repo.add_person("מזין")
    data = {
        "title": "משימה מלאה", "description": "תיאור\nבשתי שורות", "folder": "  C:\\Work\\משימה ",
        "type_id": repo.list_items("task_type")[1]["id"], "subject_id": subject, "subtopic_id": sub,
        "issuer_id": issuer, "enterer_id": enterer, "responsible_id": resp,
        "priority_id": repo.list_items("priority")[0]["id"], "status_id": status_id(repo, "in_progress"),
        "start_date": "2026-05-02", "original_due": "2026-06-01", "current_due": "2026-06-20",
    }  # fmt: skip
    tid = repo.save_task(data, [other], [{"title": "שלב", "done": True}])
    task = repo.get_task(tid)
    for key, value in data.items():
        assert task[key] == (value.strip() if key == "folder" else value), key
    assert task["participants"] == [other]
    assert task["steps"][0]["title"] == "שלב" and task["steps"][0]["done"] is True
    row = repo.all_tasks(TODAY)[0]
    assert (row.issuer_name, row.enterer_name, row.responsible_name) == ("נותן", "מזין", "אחראי")
    assert (row.subject_name, row.subtopic_name, row.priority_name) == ("נושא", "תת", "מיידי")


def test_unknown_keys_in_data_are_ignored_so_a_loaded_task_can_be_saved_back(repo):
    tid = new_task(repo, "מקורית", participants=[repo.add_person("משתתף")], steps=[{"title": "שלב", "done": False}],
                   current_due="2026-07-01")  # fmt: skip
    task = repo.get_task(tid)
    task["title"] = "ערוכה"
    assert repo.save_task(task, task["participants"], task["steps"]) == tid
    again = repo.get_task(tid)
    assert again["title"] == "ערוכה"
    assert again["created_at"] == task["created_at"]
    assert again["participants"] == task["participants"]
    assert [s["title"] for s in again["steps"]] == ["שלב"]
    assert len(repo.all_tasks(TODAY)) == 1


def test_update_replaces_the_record_and_keeps_created_at(repo, monkeypatch):
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-01-01T08:00:00")
    tid = new_task(repo, "ישנה", description="x")
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-02-02T09:00:00")
    assert repo.save_task({"id": tid, "title": "חדשה"}, [], []) == tid
    task = repo.get_task(tid)
    assert (task["title"], task["description"]) == ("חדשה", "")  # a save stores exactly what it is given
    assert (task["created_at"], task["updated_at"]) == ("2026-01-01T08:00:00", "2026-02-02T09:00:00")
    assert len(repo.all_tasks(TODAY)) == 1


def test_updating_a_missing_task_is_a_user_error(repo):
    assert errors(repo.save_task, {"id": 999, "title": "x"}, [], []) == "המשימה לא נמצאה"
    assert errors(repo.get_task, 999) == "המשימה לא נמצאה"


def test_a_failed_save_changes_nothing(repo):
    tid = new_task(repo, "שלמה", steps=[{"title": "שלב", "done": False}], current_due="2026-07-01")
    before = repo.get_task(tid)
    errors(repo.save_task, {"id": tid, "title": "x", "current_due": "not a date"}, [], [])
    errors(repo.save_task, {"id": tid, "title": "x", "subject_id": 999}, [], [])
    errors(repo.save_task, {"id": tid, "title": "x"}, [999], [])
    assert repo.get_task(tid) == before


# ------------------------------------------------------------------------------------------ save_task: dates


DATE_LABELS = {
    "start_date": "תאריך התחלה",
    "original_due": "מועד יעד מקורי",
    "current_due": 'מועד יעד (תג"ב)',
    "completed_date": "תאריך השלמה",
}


@pytest.mark.parametrize("column", list(DATE_LABELS))
@pytest.mark.parametrize("bad", ["31/02/2026", "garbage", "2026-13-40", "10/12/26", "ממחר", 5])
def test_invalid_dates_are_refused_with_the_field_name(repo, column, bad):
    message = errors(repo.save_task, {"title": "x", column: bad}, [], [])
    assert "התאריך אינו תקין" in message
    assert DATE_LABELS[column] in message
    assert repo.all_tasks(TODAY) == []


@pytest.mark.parametrize("column", ["start_date", "current_due"])
def test_dates_are_normalised_to_iso(repo, column):
    for given in ("10/12/2026", "2026-12-10", " 10.12.2026 ", date(2026, 12, 10)):
        tid = new_task(repo, "x", **{column: given})
        assert repo.get_task(tid)[column] == "2026-12-10"


@pytest.mark.parametrize("empty", [None, "", "   "])
def test_empty_dates_mean_no_date(repo, empty):
    tid = new_task(repo, "x", start_date=empty, original_due=empty, current_due=empty)
    task = repo.get_task(tid)
    assert (task["start_date"], task["original_due"], task["current_due"]) == (None,) * 3


def test_original_due_is_taken_from_the_first_current_due(repo):
    tid = new_task(repo, "x", current_due="2026-07-01")
    assert repo.get_task(tid)["original_due"] == "2026-07-01"


def test_a_given_original_due_is_kept(repo):
    tid = new_task(repo, "x", original_due="2026-06-01", current_due="2026-07-01")
    task = repo.get_task(tid)
    assert (task["original_due"], task["current_due"]) == ("2026-06-01", "2026-07-01")


def test_no_deadline_means_no_original_either(repo):
    task = repo.get_task(new_task(repo, "x"))
    assert (task["original_due"], task["current_due"]) == (None, None)


def test_revising_the_current_due_never_touches_the_original(repo):
    tid = new_task(repo, "x", current_due="2026-07-01")
    task = repo.get_task(tid)
    task["current_due"] = "2026-08-15"
    repo.save_task(task, [], [])
    task = repo.get_task(tid)
    assert (task["original_due"], task["current_due"]) == ("2026-07-01", "2026-08-15")
    task["current_due"] = "2026-06-10"  # moving it earlier as well
    repo.save_task(task, [], [])
    assert repo.get_task(tid)["original_due"] == "2026-07-01"


def test_an_update_that_omits_the_original_keeps_the_stored_one(repo):
    tid = new_task(repo, "x", current_due="2026-07-01")
    repo.save_task({"id": tid, "title": "x", "current_due": "2026-09-09"}, [], [])
    task = repo.get_task(tid)
    assert (task["original_due"], task["current_due"]) == ("2026-07-01", "2026-09-09")
    repo.save_task({"id": tid, "title": "x", "original_due": "", "current_due": None}, [], [])
    assert repo.get_task(tid)["original_due"] == "2026-07-01"


def test_a_deadline_set_later_also_becomes_the_original(repo):
    tid = new_task(repo, "x")
    repo.save_task({"id": tid, "title": "x", "current_due": "2026-07-01"}, [], [])
    assert repo.get_task(tid)["original_due"] == "2026-07-01"


def test_original_and_current_due_may_differ_in_the_task_row(repo):
    new_task(repo, "x", original_due="2026-06-01", current_due="2026-06-20")
    row = repo.all_tasks(TODAY)[0]
    assert (row.original_due, row.current_due) == ("2026-06-01", "2026-06-20")
    assert row.deadline == logic.DEADLINE_OK  # judged by the current due date only


# ------------------------------------------------------------------------------------------ save_task: status


def test_done_status_fills_in_todays_completion_date(repo):
    tid = new_task(repo, "x", status_id=status_id(repo, "done"))
    assert repo.get_task(tid)["completed_date"] == date.today().isoformat()


def test_a_given_completion_date_is_kept_for_a_done_task(repo):
    tid = new_task(repo, "x", status_id=status_id(repo, "done"), completed_date="05/06/2026")
    assert repo.get_task(tid)["completed_date"] == "2026-06-05"


@pytest.mark.parametrize("kind", ["not_started", "in_progress", "waiting", "blocked", "cancelled"])
def test_other_statuses_have_no_completion_date(repo, kind):
    tid = new_task(repo, "x", status_id=status_id(repo, kind), completed_date="2026-06-05")
    assert repo.get_task(tid)["completed_date"] is None


def test_reopening_a_task_clears_the_completion_date(repo):
    tid = new_task(repo, "x", status_id=status_id(repo, "done"), completed_date="2026-06-05")
    task = repo.get_task(tid)
    task["status_id"] = status_id(repo, "in_progress")
    repo.save_task(task, [], [])
    assert repo.get_task(tid)["completed_date"] is None
    task["status_id"] = status_id(repo, "done")
    task["completed_date"] = None
    repo.save_task(task, [], [])
    assert repo.get_task(tid)["completed_date"] == date.today().isoformat()


def test_a_kind_change_in_settings_changes_what_a_save_does(repo):
    custom = repo.add_item("status", "בבדיקה סופית", kind="in_progress")
    tid = new_task(repo, "x", status_id=custom, completed_date="2026-06-05")
    assert repo.get_task(tid)["completed_date"] is None
    repo.update_item("status", custom, kind="done")
    repo.save_task(repo.get_task(tid), [], [])
    assert repo.get_task(tid)["completed_date"] == date.today().isoformat()


def test_missing_status_defaults_to_the_first_active_status(repo):
    first = repo.list_items("status")[0]["id"]
    assert repo.get_task(new_task(repo, "x"))["status_id"] == first
    repo.add_item("status", "טרם החל (חדש)", kind="not_started")  # now the first one may be archived
    repo.set_archived("status", first, True)
    assert repo.get_task(new_task(repo, "y"))["status_id"] == status_id(repo, "waiting")  # the next one in the list
    with repo.conn:  # a database edited outside the application
        repo.conn.execute("UPDATE status SET archived = 1")
    errors(repo.save_task, {"title": "z"}, [], [])


# ------------------------------------------------------------------------------------------ save_task: references


@pytest.mark.parametrize("column", ["type_id", "subject_id", "subtopic_id", "issuer_id", "enterer_id",
                                    "responsible_id", "priority_id", "status_id"])  # fmt: skip
def test_references_must_exist(repo, column):
    assert errors(repo.save_task, {"title": "x", column: 999}, [], []) == "הפריט שנבחר אינו קיים"
    assert repo.all_tasks(TODAY) == []


def test_archived_items_cannot_be_newly_chosen(repo):
    items = {
        "subject_id": repo.add_item("subject", "נושא"),
        "type_id": repo.list_items("task_type")[0]["id"],
        "priority_id": repo.list_items("priority")[0]["id"],
        "status_id": status_id(repo, "waiting"),
        "issuer_id": repo.add_person("נותן"),
        "enterer_id": repo.add_person("מזין"),
        "responsible_id": repo.add_person("אחראי"),
    }
    tables = {"subject_id": "subject", "type_id": "task_type", "priority_id": "priority", "status_id": "status"}
    for column, item_id in items.items():
        if column in tables:
            repo.set_archived(tables[column], item_id, True)
        else:
            repo.set_person_archived(item_id, True)
        assert (
            errors(repo.save_task, {"title": "x", column: item_id}, [], [])
            == "לא ניתן לבחור פריט שהועבר לארכיון"
        ), column
    assert repo.all_tasks(TODAY) == []


def test_archived_subtopic_and_participant_cannot_be_newly_chosen(repo):
    subject = repo.add_item("subject", "נושא")
    sub = repo.add_subtopic(subject, "תת")
    repo.set_subtopic_archived(sub, True)
    assert (
        errors(repo.save_task, {"title": "x", "subtopic_id": sub}, [], [])
        == "לא ניתן לבחור פריט שהועבר לארכיון"
    )
    person = repo.add_person("משתתף")
    repo.set_person_archived(person, True)
    assert errors(repo.save_task, {"title": "x"}, [person], []) == "לא ניתן לבחור פריט שהועבר לארכיון"


def test_archived_items_may_stay_on_an_existing_task(repo):
    resp, part, enterer = repo.add_person("אחראי"), repo.add_person("משתתף"), repo.add_person("מזין")
    waiting = status_id(repo, "waiting")
    subject = repo.add_item("subject", "נושא")
    sub = repo.add_subtopic(subject, "תת")
    tid = new_task(
        repo,
        "x",
        participants=[part],
        enterer_id=enterer,
        responsible_id=resp,
        status_id=waiting,
        subject_id=subject,
        subtopic_id=sub,
    )
    repo.set_archived("subject", subject, True)
    repo.set_person_archived(resp, True)
    repo.set_person_archived(part, True)
    repo.set_person_archived(enterer, True)
    repo.set_archived("status", waiting, True)
    repo.set_subtopic_archived(sub, True)
    task = repo.get_task(tid)
    task["title"] = "נערכה"
    repo.save_task(task, task["participants"], task["steps"])  # nothing newly chosen: fine
    saved = repo.get_task(tid)
    assert (saved["title"], saved["subject_id"], saved["responsible_id"], saved["status_id"]) == (
        "נערכה",
        subject,
        resp,
        waiting,
    )
    assert saved["enterer_id"] == enterer
    assert saved["participants"] == [part] and saved["subtopic_id"] == sub


def test_moving_away_from_an_archived_item_and_back_is_a_new_choice(repo):
    p1, p2 = repo.add_item("subject", "א"), repo.add_item("subject", "ב")
    tid = new_task(repo, "x", subject_id=p1)
    repo.set_archived("subject", p1, True)
    task = repo.get_task(tid)
    task["subject_id"] = p2
    repo.save_task(task, [], [])
    task["subject_id"] = p1
    assert errors(repo.save_task, task, [], []) == "לא ניתן לבחור פריט שהועבר לארכיון"
    assert repo.get_task(tid)["subject_id"] == p2


def test_a_subtopic_fills_in_its_subject_and_must_match_it(repo):
    s1, s2 = repo.add_item("subject", "א"), repo.add_item("subject", "ב")
    sub = repo.add_subtopic(s1, "תת")
    assert repo.get_task(new_task(repo, "x", subtopic_id=sub))["subject_id"] == s1
    assert repo.get_task(new_task(repo, "y", subtopic_id=sub, subject_id=s1))["subject_id"] == s1
    assert (
        errors(repo.save_task, {"title": "z", "subtopic_id": sub, "subject_id": s2}, [], [])
        == "תת־הנושא אינו שייך לנושא שנבחר"
    )
    assert len(repo.all_tasks(TODAY)) == 2
    assert repo.get_task(new_task(repo, "w", subject_id=s2))["subtopic_id"] is None


# ------------------------------------------------------------------------------------------ save_task: people and steps


def test_participants_exclude_the_responsible_person_and_duplicates(repo):
    resp, a, b = repo.add_person("אחראי"), repo.add_person("א"), repo.add_person("ב")
    tid = new_task(repo, "x", participants=[a, resp, b, a, b], responsible_id=resp)
    assert repo.get_task(tid)["participants"] == sorted([a, b])
    tid2 = new_task(repo, "y", participants=[resp])  # nobody responsible: the person is a plain participant
    assert repo.get_task(tid2)["participants"] == [resp]


def test_participants_are_replaced_on_update(repo):
    a, b = repo.add_person("א"), repo.add_person("ב")
    tid = new_task(repo, "x", participants=[a])
    repo.save_task({"id": tid, "title": "x"}, [b], [])
    assert repo.get_task(tid)["participants"] == [b]
    repo.save_task({"id": tid, "title": "x"}, [], [])
    assert repo.get_task(tid)["participants"] == []


def test_unknown_participant_is_refused(repo):
    assert errors(repo.save_task, {"title": "x"}, [999], []) == "הפריט שנבחר אינו קיים"


def test_responsible_and_issuer_are_independent(repo):
    p, q = repo.add_person("דנה"), repo.add_person("נועם")
    task = repo.get_task(new_task(repo, "x", issuer_id=p, responsible_id=q))
    assert (task["issuer_id"], task["responsible_id"]) == (p, q)
    same = repo.get_task(new_task(repo, "y", issuer_id=p, responsible_id=p))  # one person can be both
    assert (same["issuer_id"], same["responsible_id"]) == (p, p)


def test_the_enterer_is_independent_of_the_issuer_and_the_responsible(repo):
    p, q, r = repo.add_person("דנה"), repo.add_person("נועם"), repo.add_person("גיל")
    task = repo.get_task(new_task(repo, "x", issuer_id=p, enterer_id=q, responsible_id=r))
    assert (task["issuer_id"], task["enterer_id"], task["responsible_id"]) == (p, q, r)
    same = repo.get_task(new_task(repo, "y", issuer_id=p, enterer_id=p, responsible_id=p))  # one person, all three
    assert (same["issuer_id"], same["enterer_id"], same["responsible_id"]) == (p, p, p)
    alone = repo.get_task(new_task(repo, "z", enterer_id=q))  # only the enterer is set
    assert (alone["issuer_id"], alone["enterer_id"], alone["responsible_id"]) == (None, q, None)
    assert [row.enterer_name for row in repo.all_tasks(TODAY)] == ["נועם", "דנה", "נועם"]
    cleared = repo.save_task({**repo.get_task(alone["id"]), "enterer_id": None}, [], [])  # and it can be emptied
    assert repo.get_task(cleared)["enterer_id"] is None


def test_steps_keep_their_order_and_done_flags(repo):
    tid = new_task(
        repo, "x", steps=[{"title": "ג", "done": True}, {"title": " א ", "done": False}, {"title": "ב"}]
    )
    steps = repo.get_task(tid)["steps"]
    assert [(s["title"], s["done"]) for s in steps] == [("ג", True), ("א", False), ("ב", False)]
    assert len({s["id"] for s in steps}) == 3


def test_the_documents_of_a_step_keep_their_order_and_stay_with_their_step(repo):
    tid = new_task(
        repo,
        "x",
        steps=[
            {"title": "א", "documents": [r"C:\docs\b.docx", r"\\server\share\folder"]},
            {"title": "ב"},
            {"title": "ג", "documents": ["C:/c.xlsx"]},
        ],
    )
    steps = repo.get_task(tid)["steps"]
    assert [s["documents"] for s in steps] == [[r"C:\docs\b.docx", r"\\server\share\folder"], [], ["C:/c.xlsx"]]


def test_step_documents_are_stripped_and_a_repeated_location_is_kept_once(repo):
    documents = ["  C:/a.docx ", "", "   ", "c:/A.DOCX", "C:/b.docx"]
    tid = new_task(repo, "x", steps=[{"title": "א", "documents": documents}])
    assert repo.get_task(tid)["steps"][0]["documents"] == ["C:/a.docx", "C:/b.docx"]


def test_saving_again_replaces_the_documents_and_a_removed_step_takes_its_documents(repo):
    tid = new_task(repo, "x", steps=[{"title": "א", "documents": ["C:/1"]}, {"title": "ב", "documents": ["C:/2"]}])
    task = repo.get_task(tid)
    task["steps"][0]["documents"].append("C:/3")  # as the dialog gives them back
    repo.save_task(task, task["participants"], task["steps"][:1])  # step "ב" is removed
    assert [s["documents"] for s in repo.get_task(tid)["steps"]] == [["C:/1", "C:/3"]]
    assert repo.conn.execute("SELECT COUNT(*) FROM step_document").fetchone()[0] == 2  # nothing left of "ב"
    repo.save_task({"id": tid, "title": "x"}, [], [{"title": "א"}])  # a save with no "documents" clears them
    assert repo.get_task(tid)["steps"][0]["documents"] == []
    assert repo.conn.execute("SELECT COUNT(*) FROM step_document").fetchone()[0] == 0


def test_the_documents_of_a_dropped_blank_titled_step_go_with_it(repo):
    tid = new_task(repo, "x", steps=[{"title": "  ", "documents": ["C:/gone"]}, {"title": "ב"}])
    assert [s["documents"] for s in repo.get_task(tid)["steps"]] == [[]]  # not attached to the next step
    assert repo.conn.execute("SELECT COUNT(*) FROM step_document").fetchone()[0] == 0


def test_the_documents_of_done_and_open_steps_are_saved_with_their_flags(repo):
    steps = [{"title": "א", "done": True, "documents": ["C:/1"]}, {"title": "ב", "done": False, "documents": ["C:/2"]}]
    tid = new_task(repo, "x", steps=steps)
    assert [(s["done"], s["documents"]) for s in repo.get_task(tid)["steps"]] == [(True, ["C:/1"]), (False, ["C:/2"])]


def test_documents_keep_their_order_when_it_is_not_alphabetical(repo):
    paths = ["C:/z", "C:/a", "C:/m"]
    tid = new_task(repo, "x", steps=[{"title": "א", "documents": paths}])
    assert repo.get_task(tid)["steps"][0]["documents"] == paths


def test_the_documents_of_other_tasks_are_untouched(repo):
    first = new_task(repo, "ראשונה", steps=[{"title": "שלב", "documents": ["C:/first"]}])
    second = new_task(repo, "שנייה", steps=[{"title": "שלב", "documents": ["C:/second"]}])
    repo.save_task({"id": first, "title": "ראשונה"}, [], [{"title": "אחר", "documents": ["C:/other"]}])
    assert repo.get_task(second)["steps"][0]["documents"] == ["C:/second"]
    assert repo.get_task(first)["steps"][0]["documents"] == ["C:/other"]


def test_deleting_a_task_deletes_the_documents_of_its_steps(repo):
    tid = new_task(repo, "x", steps=[{"title": "שלב", "documents": ["C:/a", "C:/b"]}])
    with repo.conn:  # the program only archives tasks; a real delete must still leave nothing behind
        repo.conn.execute("DELETE FROM task WHERE id = ?", (tid,))
    assert repo.conn.execute("SELECT COUNT(*) FROM step_document").fetchone()[0] == 0


def test_steps_are_replaced_and_blank_titles_dropped(repo):
    tid = new_task(repo, "x", steps=[{"title": "ישן 1"}, {"title": "ישן 2"}])
    repo.save_task(
        {"id": tid, "title": "x"},
        [],
        [{"title": "חדש", "done": True}, {"title": "  "}, {"title": ""}, {"title": None}],
    )
    assert [(s["title"], s["done"]) for s in repo.get_task(tid)["steps"]] == [("חדש", True)]
    repo.save_task({"id": tid, "title": "x"}, [], [])
    assert repo.get_task(tid)["steps"] == []
    assert repo.conn.execute("SELECT COUNT(*) FROM task_step").fetchone()[0] == 0


def test_steps_and_people_of_other_tasks_are_untouched(repo):
    p = repo.add_person("דנה")
    a = new_task(repo, "א", participants=[p], steps=[{"title": "שלב א"}])
    b = new_task(repo, "ב", participants=[p], steps=[{"title": "שלב ב"}])
    repo.save_task({"id": a, "title": "א"}, [], [])
    assert repo.get_task(b)["participants"] == [p]
    assert [s["title"] for s in repo.get_task(b)["steps"]] == ["שלב ב"]


def test_set_step_done_and_progress(repo, monkeypatch):
    tid = new_task(
        repo, "x", steps=[{"title": "א"}, {"title": "ב"}, {"title": "ג"}, {"title": "ד"}, {"title": "ה"}]
    )
    steps = repo.get_task(tid)["steps"]
    assert repo.all_tasks(TODAY)[0].progress == 0
    monkeypatch.setattr(repo_module, "_now", lambda: "2031-01-01T00:00:00")
    for step in steps[:3]:
        repo.set_step_done(step["id"], True)
    row = repo.all_tasks(TODAY)[0]
    assert (row.steps_done, row.steps_total, row.progress) == (3, 5, 60)  # the example of the specification
    assert repo.get_task(tid)["updated_at"] == "2031-01-01T00:00:00"
    repo.set_step_done(steps[0]["id"], False)
    assert repo.all_tasks(TODAY)[0].progress == 40
    assert errors(repo.set_step_done, 999, True) == "השלב לא נמצא"


def test_steps_keep_their_kind_and_catalog_entry_and_a_folder_is_never_done(repo):
    tid = new_task(
        repo,
        "x",
        steps=[
            {"title": "01 ייזום", "done": True, "kind": "step", "ref": "engineering_project/01"},
            {"title": "13 בקרת פרויקט", "done": True, "kind": "folder", "ref": "engineering_project/13"},
            {"title": "שלב שהוקלד", "done": False},  # no kind and no ref: a step typed by hand
        ],
    )
    steps = repo.get_task(tid)["steps"]
    assert [(s["title"], s["done"], s["kind"], s["ref"]) for s in steps] == [
        ("01 ייזום", True, "step", "engineering_project/01"),
        ("13 בקרת פרויקט", False, "folder", "engineering_project/13"),
        ("שלב שהוקלד", False, "step", ""),
    ]
    repo.save_task(repo.get_task(tid), [], steps)  # as the dialog gives them back: nothing changes but the ids
    assert [{**s, "id": 0} for s in repo.get_task(tid)["steps"]] == [{**s, "id": 0} for s in steps]


def test_a_step_of_an_unknown_kind_is_refused_and_nothing_is_saved(repo):
    with pytest.raises(ValueError):
        new_task(repo, "x", steps=[{"title": "א", "kind": "milestone"}])
    assert repo.all_tasks(TODAY) == []
    new_task(repo, "y", steps=[{"title": "  ", "kind": "milestone"}])  # a blank step is dropped before the check


def test_folders_are_not_counted_in_the_progress_and_cannot_be_ticked(repo):
    tid = new_task(
        repo,
        "x",
        steps=[
            {"title": "א", "done": True},
            {"title": "תיקייה", "kind": "folder"},
            {"title": "ב"},
            {"title": "תיקייה 2", "kind": "folder"},
        ],
    )
    row = repo.all_tasks(TODAY)[0]
    assert (row.steps_done, row.steps_total, row.progress) == (1, 2, 50)
    folder = repo.get_task(tid)["steps"][1]
    repo.set_step_done(folder["id"], True)  # the "finish the steps" command ticks every step: folders stay as they are
    assert repo.get_task(tid)["steps"][1]["done"] is False
    assert repo.all_tasks(TODAY)[0].progress == 50
    only_folders = new_task(repo, "y", steps=[{"title": "תיקייה", "kind": "folder"}])
    row = next(r for r in repo.all_tasks(TODAY) if r.id == only_folders)
    assert (row.steps_done, row.steps_total, row.progress) == (0, 0, 0)  # as a task without steps: by its status


def test_tasks_without_steps_have_binary_progress(repo):
    a = new_task(repo, "א")
    b = new_task(repo, "ב", status_id=status_id(repo, "done"))
    progress = {r.id: r.progress for r in repo.all_tasks(TODAY)}
    assert (progress[a], progress[b]) == (0, 100)


# ------------------------------------------------------------------------------------------ dates of steps


def step_dates(repo, task_id):
    return [(s["title"], s["done"], s["due_date"], s["done_date"]) for s in repo.get_task(task_id)["steps"]]


def test_the_dates_of_steps_are_saved_and_read_back(repo):
    tid = new_task(
        repo, "x",
        steps=[
            {"title": "א", "due_date": "2026-06-20"},
            {"title": "ב", "done": True, "due_date": "2026-06-10", "done_date": "2026-06-09"},
            {"title": "ג", "done": True, "done_date": "2026-06-11"},
            {"title": "ד"},
        ],
    )  # fmt: skip
    assert step_dates(repo, tid) == [
        ("א", False, "2026-06-20", None), ("ב", True, "2026-06-10", "2026-06-09"),
        ("ג", True, None, "2026-06-11"), ("ד", False, None, None),
    ]  # fmt: skip


def test_saving_the_steps_as_get_task_gives_them_keeps_every_date(repo):
    tid = new_task(
        repo, "x",
        steps=[{"title": "א", "due_date": "2026-06-20"}, {"title": "ב", "done": True, "done_date": "2026-06-09"}],
    )  # fmt: skip
    before = step_dates(repo, tid)
    task = repo.get_task(tid)
    repo.save_task(task, task["participants"], task["steps"])
    assert step_dates(repo, tid) == before


def test_dates_of_steps_are_normalised_like_every_other_date(repo):
    tid = new_task(
        repo, "x",
        steps=[
            {"title": "א", "due_date": "20/06/2026"},
            {"title": "ב", "due_date": " 2026-6-5 ", "done": True, "done_date": "9.6.2026"},
            {"title": "ג", "due_date": "", "done": True, "done_date": None},
            {"title": "ד", "due_date": date(2026, 7, 1)},
        ],
    )  # fmt: skip
    assert step_dates(repo, tid) == [
        ("א", False, "2026-06-20", None), ("ב", True, "2026-06-05", "2026-06-09"),
        ("ג", True, None, None), ("ד", False, "2026-07-01", None),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("key", "label"), [("due_date", "מועד יעד"), ("done_date", "תאריך ביצוע")]
)
@pytest.mark.parametrize("bad", ["מחר", "2026-02-30", "31/04/2026", "2026-13-01", "0000-01-01", 5])
def test_a_date_of_a_step_that_is_not_a_date_is_refused_and_names_the_step(repo, key, label, bad):
    tid = new_task(repo, "x", steps=[{"title": "ישן", "due_date": "2026-06-01"}])
    message = errors(
        repo.save_task, {"id": tid, "title": "x"}, [],
        [{"title": "ראשון"}, {"title": " שלב עם תאריך רע ", "done": True, key: bad}],
    )  # fmt: skip
    assert "שלב עם תאריך רע" in message and label in message and "התאריך אינו תקין" in message
    assert step_dates(repo, tid) == [("ישן", False, "2026-06-01", None)]  # nothing was changed


def test_the_date_of_a_blank_titled_step_is_not_checked_because_the_step_is_dropped(repo):
    tid = new_task(repo, "x", steps=[{"title": "  ", "due_date": "not a date"}, {"title": "א"}])
    assert [s["title"] for s in repo.get_task(tid)["steps"]] == ["א"]


def test_a_step_that_is_not_done_never_keeps_a_done_date(repo):
    tid = new_task(
        repo, "x",
        steps=[{"title": "א", "done": False, "done_date": "2026-06-09"}, {"title": "ב", "done_date": "2026-06-09"}],
    )  # fmt: skip
    assert step_dates(repo, tid) == [("א", False, None, None), ("ב", False, None, None)]


def test_a_folder_keeps_no_dates(repo):
    tid = new_task(
        repo, "x",
        steps=[{"title": "13 בקרה", "kind": "folder", "ref": "x/13", "due_date": "2026-06-20", "done": True,
                "done_date": "2026-06-09"}],
    )  # fmt: skip
    assert step_dates(repo, tid) == [("13 בקרה", False, None, None)]
    errors(repo.save_task, {"id": tid, "title": "x"}, [], [{"title": "תיקייה", "kind": "folder", "due_date": "?"}])


def test_a_step_without_dates_keys_has_none(repo):
    tid = new_task(repo, "x", steps=[{"title": "א", "done": True}])
    assert step_dates(repo, tid) == [("א", True, None, None)]  # a done step with no known day stays without one


def test_ticking_a_step_sets_the_day_it_was_done(repo):
    tid = new_task(repo, "x", steps=[{"title": "א", "due_date": "2026-06-20"}, {"title": "ב"}])
    first, second = (s["id"] for s in repo.get_task(tid)["steps"])
    repo.set_step_done(first, True)
    assert step_dates(repo, tid)[0] == ("א", True, "2026-06-20", date.today().isoformat())  # the due date is kept
    repo.set_step_done(second, True, day=date(2026, 6, 9))
    assert step_dates(repo, tid)[1] == ("ב", True, None, "2026-06-09")


def test_ticking_a_step_accepts_a_day_as_text_and_refuses_one_that_is_not_a_day(repo):
    tid = new_task(repo, "x", steps=[{"title": "א"}])
    (step,) = repo.get_task(tid)["steps"]
    assert errors(repo.set_step_done, step["id"], True, "אתמול") == "תאריך הביצוע אינו תקין"
    assert step_dates(repo, tid) == [("א", False, None, None)]
    repo.set_step_done(step["id"], True, "09/06/2026")
    assert step_dates(repo, tid) == [("א", True, None, "2026-06-09")]


def test_ticking_a_step_that_has_a_day_keeps_it(repo):
    tid = new_task(repo, "x", steps=[{"title": "א", "done": True, "done_date": "2026-06-01"}, {"title": "ב"}])
    done, other = (s["id"] for s in repo.get_task(tid)["steps"])
    repo.set_step_done(done, True)
    repo.set_step_done(done, True, day=date(2026, 6, 30))
    assert step_dates(repo, tid)[0] == ("א", True, None, "2026-06-01")
    repo.set_step_done(other, True, day=date(2026, 6, 5))
    repo.set_step_done(other, True)  # ticking again does not move the day to today
    assert step_dates(repo, tid)[1] == ("ב", True, None, "2026-06-05")


def test_unticking_a_step_removes_the_day_and_ticking_again_sets_a_new_one(repo):
    tid = new_task(repo, "x", steps=[{"title": "א", "due_date": "2026-06-20", "done": True, "done_date": "2026-06-01"}])
    (step,) = repo.get_task(tid)["steps"]
    repo.set_step_done(step["id"], False)
    assert step_dates(repo, tid) == [("א", False, "2026-06-20", None)]
    repo.set_step_done(step["id"], False)  # nothing to undo
    assert step_dates(repo, tid) == [("א", False, "2026-06-20", None)]
    repo.set_step_done(step["id"], True, day=date(2026, 6, 7))
    assert step_dates(repo, tid) == [("א", True, "2026-06-20", "2026-06-07")]


def test_ticking_a_folder_changes_nothing_not_even_the_date(repo):
    tid = new_task(repo, "x", steps=[{"title": "תיקייה", "kind": "folder"}])
    (folder,) = repo.get_task(tid)["steps"]
    repo.set_step_done(folder["id"], True, day=date(2026, 6, 7))
    assert step_dates(repo, tid) == [("תיקייה", False, None, None)]


def test_ticking_a_step_leaves_the_other_steps_and_tasks_alone(repo):
    a = new_task(repo, "א", steps=[{"title": "1"}, {"title": "2"}])
    b = new_task(repo, "ב", steps=[{"title": "1"}])
    repo.set_step_done(repo.get_task(a)["steps"][0]["id"], True, day=date(2026, 6, 7))
    assert step_dates(repo, a) == [("1", True, None, "2026-06-07"), ("2", False, None, None)]
    assert step_dates(repo, b) == [("1", False, None, None)]


def test_the_next_step_due_of_a_task_is_the_earliest_due_date_of_its_open_steps(repo):
    plain = new_task(repo, "בלי שלבים")
    undated = new_task(repo, "שלבים בלי תאריכים", steps=[{"title": "א"}, {"title": "ב"}])
    mixed = new_task(
        repo, "מעורבת",
        steps=[
            {"title": "סגור ומוקדם", "done": True, "due_date": "2026-01-01", "done_date": "2026-01-02"},
            {"title": "מאוחר", "due_date": "2026-07-30"},
            {"title": "מוקדם", "due_date": "2026-06-20"},
            {"title": "בלי תאריך"},
            {"title": "תיקייה", "kind": "folder", "due_date": "2026-01-01"},
        ],
    )  # fmt: skip
    all_done = new_task(
        repo, "הכול בוצע", steps=[{"title": "א", "done": True, "due_date": "2026-06-01"}]
    )  # fmt: skip
    rows = {r.id: r.next_step_due for r in repo.all_tasks(TODAY)}
    assert rows == {plain: None, undated: None, mixed: "2026-06-20", all_done: None}
    steps = repo.get_task(mixed)["steps"]
    repo.set_step_done(steps[2]["id"], True)  # the early one is done: the next open one counts
    assert next(r for r in repo.all_tasks(TODAY) if r.id == mixed).next_step_due == "2026-07-30"
    repo.set_step_done(steps[2]["id"], False)
    assert next(r for r in repo.all_tasks(TODAY) if r.id == mixed).next_step_due == "2026-06-20"


def test_the_next_step_due_comes_with_the_one_query_of_all_tasks(repo):
    for i in range(30):
        new_task(repo, f"משימה {i}", steps=[{"title": "א", "due_date": f"2026-07-{i % 28 + 1:02d}"}])
    statements = []
    repo.conn.set_trace_callback(statements.append)
    try:
        rows = repo.all_tasks(TODAY, warn_days=3)  # (the number of days is a setting: one more query)
    finally:
        repo.conn.set_trace_callback(None)
    # the additional participants are one query and the tasks (with the next step due date) the other: never one per task
    assert len(rows) == 30 and len(statements) == 2
    assert rows[0].next_step_due == "2026-07-01" and rows[29].next_step_due == "2026-07-02"


def test_an_archived_task_and_its_step_dates_are_still_in_all_tasks(repo):
    tid = new_task(repo, "x", steps=[{"title": "א", "due_date": "2026-06-20"}])
    repo.set_task_archived(tid, True)
    assert repo.all_tasks(TODAY)[0].next_step_due == "2026-06-20"


# ------------------------------------------------------------------------------------------ done / archive


def test_set_task_done(repo):
    tid = new_task(repo, "x", status_id=status_id(repo, "in_progress"), current_due="2026-06-01")
    repo.set_task_done(tid)
    task = repo.get_task(tid)
    assert task["status_id"] == status_id(repo, "done")
    assert task["completed_date"] == date.today().isoformat()
    row = repo.all_tasks(TODAY)[0]
    assert row.deadline == logic.DEADLINE_CLOSED  # no longer overdue


def test_set_task_done_keeps_an_existing_completion_date_and_does_nothing_when_already_done(repo):
    tid = new_task(repo, "x", status_id=status_id(repo, "done"), completed_date="2026-01-05")
    calls = []
    repo.on_change = lambda: calls.append(1)
    repo.set_task_done(tid)
    assert calls == []
    assert repo.get_task(tid)["completed_date"] == "2026-01-05"


def test_set_task_done_uses_the_first_active_done_status(repo):
    second_done = repo.add_item("status", "אושר סופית", kind="done")
    repo.set_archived("status", status_id(repo, "done"), True)
    tid = new_task(repo, "x")
    repo.set_task_done(tid)
    assert repo.get_task(tid)["status_id"] == second_done


def test_set_task_done_without_an_active_done_status_is_a_user_error(repo):
    tid = new_task(repo, "x")
    with repo.conn:  # a database edited outside the application
        repo.conn.execute("UPDATE status SET archived = 1 WHERE kind = 'done'")
    errors(repo.set_task_done, tid)
    assert repo.get_task(tid)["status_id"] == status_id(repo, "not_started")
    assert errors(repo.set_task_done, 999) == "המשימה לא נמצאה"


def test_set_task_done_leaves_the_steps_alone(repo):
    tid = new_task(repo, "x", steps=[{"title": "א"}, {"title": "ב"}])
    repo.set_task_done(tid)
    assert [s["done"] for s in repo.get_task(tid)["steps"]] == [False, False]


def test_archiving_tasks(repo, monkeypatch):
    tid = new_task(repo, "x")
    other = new_task(repo, "y")
    monkeypatch.setattr(repo_module, "_now", lambda: "2031-03-03T03:03:03")
    repo.set_task_archived(tid, True)
    assert repo.get_task(tid)["archived_at"] == "2031-03-03T03:03:03"
    rows = {r.id: r for r in repo.all_tasks(TODAY)}
    assert (rows[tid].archived, rows[other].archived) == (True, False)
    assert logic.apply_filters(list(rows.values()), logic.Filters()) == [rows[other]]
    repo.set_task_archived(tid, False)
    assert repo.get_task(tid)["archived_at"] is None
    assert not any(r.archived for r in repo.all_tasks(TODAY))
    assert errors(repo.set_task_archived, 999, True) == "המשימה לא נמצאה"


def test_the_only_ways_to_delete_are_whole_tasks_and_items_of_the_lists(repo):
    assert [n for n in dir(repo) if n.startswith(("delete", "remove"))] == [
        "delete_item",
        "delete_tasks",
        "delete_update",  # one update of a task (a free text with a day): no task, no step
        "remove_step_format",  # the row of a format of a default step: no task and no file
    ]
    assert "delete_archived_tasks" not in dir(repo)  # any task can be deleted, not only an archived one


# ------------------------------------------------------------------------------------------ all_tasks


def test_all_tasks_builds_complete_rows(repo):
    prio = repo.list_items("priority")
    waiting = status_id(repo, "waiting")
    subject = repo.add_item("subject", "נושא")
    sub = repo.add_subtopic(subject, "תת")
    issuer, resp, member = repo.add_person("נותן"), repo.add_person("אחראי"), repo.add_person("משתתף")
    task_type = repo.list_items("task_type")[3]
    tid = new_task(
        repo, "מלאה", description="תיאור", folder="C:\\x", type_id=task_type["id"], subject_id=subject,
        subtopic_id=sub, issuer_id=issuer, responsible_id=resp, participants=[member],
        priority_id=prio[2]["id"], status_id=waiting, start_date="2026-06-02",
        original_due="2026-06-10", current_due="2026-06-17", steps=[{"title": "א", "done": True}, {"title": "ב"}],
    )  # fmt: skip
    (row,) = repo.all_tasks(TODAY)
    assert isinstance(row, logic.TaskRow)
    assert (row.id, row.title, row.description, row.folder) == (tid, "מלאה", "תיאור", "C:\\x")
    assert row.participant_ids == (member,)
    assert (row.type_id, row.type_name) == (task_type["id"], task_type["name"])
    assert (row.subject_id, row.subject_name, row.subtopic_id, row.subtopic_name) == (
        subject,
        "נושא",
        sub,
        "תת",
    )
    assert (row.issuer_id, row.issuer_name, row.responsible_id, row.responsible_name) == (
        issuer,
        "נותן",
        resp,
        "אחראי",
    )
    assert (row.priority_id, row.priority_name, row.priority_rank) == (
        prio[2]["id"],
        "בינוני",
        prio[2]["sort"],
    )
    assert (row.status_id, row.status_name, row.status_kind, row.status_rank) == (
        waiting,
        "ממתין לאישור",
        "waiting",
        2,
    )
    assert (row.start_date, row.original_due, row.current_due) == (
        "2026-06-02",
        "2026-06-10",
        "2026-06-17",
    )
    assert row.completed_date is None and row.archived is False
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", row.created_at)
    assert (row.steps_done, row.steps_total, row.progress) == (1, 2, 50)
    assert (row.days_left, row.deadline) == (2, logic.DEADLINE_SOON)


def test_all_tasks_leaves_unset_references_empty_and_never_none_for_names(repo):
    new_task(repo, "ריקה")
    (row,) = repo.all_tasks(TODAY)
    for name in ("type_name", "subject_name", "subtopic_name", "issuer_name", "enterer_name",
                 "responsible_name", "priority_name"):  # fmt: skip
        assert getattr(row, name) == ""
    assert row.participant_ids == ()
    assert (row.priority_rank, row.priority_id, row.responsible_id) == (9999, None, None)
    assert logic.apply_filters([row], logic.Filters(text="ריקה")) == [
        row
    ]  # search works on rows without references


def test_all_tasks_uses_one_query_and_derives_with_the_given_or_stored_warning(repo):
    for offset in (0, 3, 4, -1):
        new_task(
            repo,
            f"משימה {offset}",
            status_id=status_id(repo, "in_progress"),
            current_due=(TODAY + timedelta(days=offset)).isoformat(),
        )
    statements = []
    repo.conn.set_trace_callback(statements.append)
    rows = repo.all_tasks(TODAY, warn_days=3)
    repo.conn.set_trace_callback(None)
    # one query for the tasks and one for their additional participants
    assert len(statements) == 2 and all(s.lstrip().upper().startswith("SELECT") for s in statements)
    assert [r.deadline for r in rows] == ["soon", "soon", "ok", "overdue"]
    assert [r.deadline for r in repo.all_tasks(TODAY, warn_days=0)] == ["soon", "ok", "ok", "overdue"]
    repo.set_warn_days(4)
    assert [r.deadline for r in repo.all_tasks(TODAY)] == [
        "soon",
        "soon",
        "soon",
        "overdue",
    ]  # the stored setting
    assert [r.deadline for r in repo.all_tasks(TODAY, None)] == ["soon", "soon", "soon", "overdue"]


def test_all_tasks_includes_archived_tasks_and_is_ordered_by_task_number(repo):
    ids = [new_task(repo, f"משימה {i}") for i in range(5)]
    repo.set_task_archived(ids[2], True)
    rows = repo.all_tasks(TODAY)
    assert [r.id for r in rows] == ids
    assert [r.archived for r in rows] == [False, False, True, False, False]


def test_all_tasks_of_an_empty_workspace(repo):
    assert repo.all_tasks(TODAY) == []


def test_the_task_query_columns_are_the_stored_fields_of_a_task_row_in_order(repo):
    """all_tasks builds each row from a plain tuple, so the order of the columns IS the order of the fields:
    reordering either one alone would scramble every row without an error."""
    columns = [column[0] for column in repo.conn.execute(repo_module._TASK_QUERY).description]
    fields = [field.name for field in dataclasses.fields(logic.TaskRow)]
    assert columns == fields[: len(columns)]
    # after them: the additional participants (from a second query) and the derived fields
    assert fields[len(columns) :] == ["participant_ids", "progress", "days_left", "deadline"]


def test_all_tasks_marks_archived_with_a_real_bool(repo):
    ids = [new_task(repo, "א"), new_task(repo, "ב")]
    repo.set_task_archived(ids[1], True)
    flags = [r.archived for r in repo.all_tasks(TODAY)]
    assert flags == [False, True] and all(type(flag) is bool for flag in flags)


def test_duplicate_keys_are_what_the_import_compares(repo):
    person = repo.add_person("דנה")
    first = new_task(repo, "ראשונה", responsible_id=person, current_due="2026-06-20")
    second = new_task(repo, "שנייה ללא אחראי")
    third = new_task(repo, "שלישית", responsible_id=person, current_due="2026-07-01")
    repo.set_task_archived(third, True)
    keys = repo.duplicate_keys()
    assert [tuple(k) for k in keys] == [
        ("ראשונה", "דנה", "2026-06-20", 0),
        ("שנייה ללא אחראי", "", None, 0),  # no responsible: an empty name; no due date: None
        ("שלישית", "דנה", "2026-07-01", 1),  # an archived task is returned too, marked
    ]
    assert (first, second, third) == (1, 2, 3)  # in task-number order
    rows = repo.all_tasks(TODAY)
    assert [tuple(k) for k in keys] == [(r.title, r.responsible_name, r.current_due, int(r.archived)) for r in rows]
    assert repo.conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == len(keys)


def test_participants_and_work_steps_of_every_task_come_from_two_queries_and_match_get_task(repo):
    people = [repo.add_person(name) for name in ("אבי", "בני", "גלית", "דנה")]
    first = new_task(
        repo, "עם הכול", responsible_id=people[0], participants=[people[3], people[1], people[2]],
        steps=[{"title": "ראשון", "done": True}, {"title": "13 בקרה", "kind": "folder", "ref": "x/13"},
               {"title": "שני"}, {"title": "שלישי", "done": True}],
    )  # fmt: skip
    second = new_task(repo, "ללא שלבים וללא משתתפים")
    third = new_task(repo, "תיקיות בלבד", participants=[people[0]], steps=[{"title": "תיקייה", "kind": "folder"}])
    repo.set_person_archived(people[3], True)
    repo.set_task_archived(first, True)  # an archived task and an archived participant are still listed
    with repo.conn:  # steps with the same position keep the order of their numbers
        repo.conn.executemany(
            "INSERT INTO task_step (task_id, position, title, done) VALUES (?, ?, ?, ?)",
            [(third, 5, "ב", 1), (third, 2, "ג", 0), (third, 2, "ד", 0)],
        )
    statements = []
    repo.conn.set_trace_callback(statements.append)
    participants, work = repo.task_participants(), repo.task_work_steps()
    repo.conn.set_trace_callback(None)
    assert len(statements) == 2
    assert participants == {first: sorted([people[1], people[2], people[3]]), third: [people[0]]}
    assert work == {
        first: [("ראשון", True, None, None), ("שני", False, None, None), ("שלישי", True, None, None)],
        third: [("ג", False, None, None), ("ד", False, None, None), ("ב", True, None, None)],
    }
    assert second not in participants and second not in work  # a task with none is simply absent
    for task_id in (first, second, third):
        task = repo.get_task(task_id)
        assert participants.get(task_id, []) == task["participants"]
        assert work.get(task_id, []) == [
            (s["title"], s["done"], s["due_date"], s["done_date"]) for s in task["steps"] if s["kind"] == "step"
        ]


def test_all_tasks_feeds_the_dashboard_numbers(repo):
    for kind, offset in (
        ("done", -5),
        ("in_progress", -2),
        ("in_progress", 1),
        ("not_started", 20),
        ("cancelled", None),
        ("waiting", None),
    ):
        due = None if offset is None else (TODAY + timedelta(days=offset)).isoformat()
        new_task(repo, f"{kind} {offset}", status_id=status_id(repo, kind), current_due=due)
    summary = logic.summarize(repo.all_tasks(TODAY))
    assert (summary.total, summary.done, summary.in_progress, summary.not_started, summary.cancelled) == (
        6,
        1,
        3,
        1,
        1,
    )
    assert (summary.overdue, summary.soon) == (1, 1)


def test_five_thousand_tasks_load_in_well_under_a_second(repo):
    conn = repo.conn
    statuses = [s["id"] for s in repo.list_items("status")]
    people = [repo.add_person(f"אדם {i}") for i in range(20)]
    now = "2026-01-01T00:00:00"
    with conn:
        conn.executemany(
            "INSERT INTO task (title, status_id, responsible_id, issuer_id, current_due, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    f"משימה {i}",
                    statuses[i % 6],
                    people[i % 20],
                    people[(i + 1) % 20],
                    (TODAY + timedelta(days=i % 90 - 30)).isoformat(),
                    now,
                    now,
                )
                for i in range(5000)
            ],
        )
        conn.executemany(
            "INSERT INTO task_step (task_id, position, title, done) VALUES (?, ?, 'שלב', ?)",
            [(t, p, int(p == 1)) for t in range(1, 5001, 2) for p in (1, 2, 3)],
        )
    started = time.perf_counter()
    rows = repo.all_tasks(TODAY)
    elapsed = time.perf_counter() - started
    assert len(rows) == 5000
    assert (rows[0].steps_done, rows[0].steps_total, rows[0].progress) == (1, 3, 33)
    assert (rows[1].steps_total, rows[1].responsible_name) == (0, "אדם 1")
    assert elapsed < 1.0, f"all_tasks took {elapsed:.2f}s for 5000 tasks"


# ------------------------------------------------------------------------------------------ change notification and transactions


def test_every_committed_write_notifies_once(repo):
    calls = []
    repo.on_change = lambda: calls.append(1)
    assert repo.dirty is False
    pid = repo.add_item("subject", "ראשון")
    p = repo.add_person("דנה")
    sid = repo.add_item("subject", "נושא")
    second, third = repo.add_item("subject", "שני"), repo.add_item("subject", "שלישי")
    writes = [
        lambda: repo.set_setting("x", "1"), lambda: repo.set_warn_days(5), lambda: repo.set_urgent_limit(5),
        lambda: repo.set_urgency_rules(["status"]), lambda: repo.set_workspace_name("שם"),
        lambda: repo.update_item("subject", pid, name="חדש"), lambda: repo.set_archived("subject", pid, True),
        lambda: repo.add_item("subject", "רביעי"), lambda: repo.move_item("subject", third, -1),
        lambda: repo.move_item("subject", second, +1), lambda: repo.add_subtopic(sid, "תת"),
        lambda: repo.update_subtopic(1, "תת חדש"), lambda: repo.set_subtopic_archived(1, True),
        lambda: repo.add_person("נועם"), lambda: repo.update_person(p, name="דנה ב"), lambda: repo.set_person_archived(p, True),
        lambda: repo.set_type_steps(1, ["א"]), lambda: repo.save_task({"title": "x"}, [], [{"title": "שלב"}]),
        lambda: repo.set_step_done(1, True), lambda: repo.set_task_done(1), lambda: repo.set_task_archived(1, True),
        lambda: repo.delete_tasks([1]), lambda: repo.delete_item("subject", second),
        lambda: repo.delete_item("person", p),
    ]  # fmt: skip
    calls.clear()
    for number, write in enumerate(writes, 1):
        write()
        assert len(calls) == number, f"write #{number} notified {len(calls) - number + 1} times"
    assert repo.dirty is True


def test_reads_and_refused_writes_do_not_notify(repo):
    calls = []
    repo.on_change = lambda: calls.append(1)
    tid = new_task(repo, "x")
    calls.clear()
    repo.dirty = False
    repo.list_items("subject")
    repo.list_people()
    repo.list_subtopics()
    repo.all_tasks(TODAY)
    repo.get_task(tid)
    repo.usage_count("subject", 1)
    repo.usage_counts("subject")
    repo.usage_counts("person")
    repo.duplicate_keys()
    repo.task_participants()
    repo.task_work_steps()
    repo.type_steps(1)
    repo.get_setting("warn_days")
    repo.warn_days()
    errors(repo.add_item, "subject", "")
    errors(repo.save_task, {"title": ""}, [], [])
    errors(repo.set_warn_days, -5)
    errors(repo.update_item, "subject", 999, name="x")
    errors(repo.delete_item, "subject", 999)
    assert repo.delete_tasks([]) == 0 and repo.delete_tasks([999]) == 0
    repo.move_item("priority", repo.list_items("priority")[0]["id"], -1)  # already first: no change
    assert calls == []
    assert repo.dirty is False


def test_a_repo_without_a_callback_works(ws):
    assert ws.repo.on_change is None
    ws.repo.add_item("subject", "x")
    assert ws.repo.dirty


def test_transaction_commits_everything_at_once_and_notifies_once(repo):
    calls = []
    repo.on_change = lambda: calls.append(1)
    with repo.transaction():
        subject = repo.add_item("subject", "נושא")
        p = repo.add_person("דנה")
        new_task(repo, "משימה", responsible_id=p, subject_id=subject)
        assert calls == []  # nothing is reported before the commit
    assert calls == [1]
    assert repo.dirty
    assert not repo.conn.in_transaction
    assert len(repo.all_tasks(TODAY)) == 1


def test_transaction_rolls_back_everything_when_a_step_fails(repo):
    calls = []
    repo.on_change = lambda: calls.append(1)
    with pytest.raises(UserError), repo.transaction():
        repo.add_item("subject", "נושא")
        new_task(repo, "משימה")
        repo.add_item("subject", "נושא")  # duplicate: the import would stop here
    assert repo.list_items("subject") == [] and repo.all_tasks(TODAY) == []
    assert calls == [] and repo.dirty is False
    assert not repo.conn.in_transaction
    repo.add_item("subject", "אחרי")  # the repository is usable afterwards
    assert calls == [1]


def test_transaction_rolls_back_on_unexpected_errors_too(repo):
    with pytest.raises(RuntimeError), repo.transaction():
        repo.add_item("subject", "נושא")
        raise RuntimeError("bug")
    assert repo.list_items("subject") == []


def test_an_empty_transaction_does_not_count_as_a_change(repo):
    calls = []
    repo.on_change = lambda: calls.append(1)
    with repo.transaction():
        repo.list_items("subject")
    assert calls == [] and repo.dirty is False


def test_each_plain_write_is_its_own_transaction(repo):
    repo.add_item("subject", "א")
    assert not repo.conn.in_transaction
    errors(repo.add_item, "subject", "א")
    assert not repo.conn.in_transaction
    assert [p["name"] for p in repo.list_items("subject")] == ["א"]


def test_writes_that_cannot_happen_are_reported_in_hebrew_and_roll_back(repo):
    person = repo.add_person("דנה")
    task = new_task(repo, "משימה", responsible_id=person)
    repo.dirty = False
    repo.conn.execute("PRAGMA query_only = ON")  # what a write-protected database looks like
    assert "לשמור" in errors(repo.add_item, "subject", "x")
    assert "לשמור" in errors(repo.save_task, {"title": "x"}, [], [])
    assert "לשמור" in errors(repo.delete_item, "person", person)
    assert "לשמור" in errors(repo.delete_tasks, [task])
    repo.conn.execute("PRAGMA query_only = OFF")
    assert repo.list_items("subject") == [] and [r.id for r in repo.all_tasks(TODAY)] == [task]
    assert [p["id"] for p in repo.list_people()] == [person] and repo.get_task(task)["responsible_id"] == person
    assert repo.dirty is False


def test_programming_errors_in_queries_are_not_disguised_as_save_problems(repo):
    repo.conn.execute("DROP TABLE setting")
    with pytest.raises(sqlite3.OperationalError):
        repo.set_setting("x", "y")


# ------------------------------------------------------------------------------------------ the demo workspace


def test_demo_workspace_has_the_documented_shape(demo_ws):
    repo = demo_ws.repo
    assert "נתונים מדומים" in demo_ws.name
    assert len(repo.list_people()) == 14
    subjects = repo.list_items("subject")
    assert len(subjects) == 6
    assert all(2 <= len(repo.list_subtopics(s["id"])) <= 3 for s in subjects)
    assert len(repo.all_tasks(date.today())) == 80


def test_demo_tasks_cover_every_case(demo_ws):
    today = date.today()
    rows = demo_ws.repo.all_tasks(today)
    assert {r.status_kind for r in rows} == set(logic.STATUS_KINDS)
    assert {r.priority_name for r in rows} >= {"מיידי", "גבוה", "בינוני", "נמוך"}
    assert any(r.priority_id is None for r in rows)
    assert {r.deadline for r in rows} == {"none", "ok", "soon", "overdue", "closed"}
    assert any(r.status_kind == "in_progress" and r.deadline == "overdue" for r in rows)  # both at once
    dues = [date.fromisoformat(r.current_due) for r in rows if r.current_due]
    assert min(dues) >= today - timedelta(days=120) and max(dues) <= today + timedelta(days=60)
    assert min(dues) < today - timedelta(days=90) and max(dues) > today + timedelta(
        days=45
    )  # really spread out
    done = [r for r in rows if r.status_kind == "done"]
    assert done and all(r.completed_date and date.fromisoformat(r.completed_date) <= today for r in done)
    assert all(r.completed_date is None for r in rows if r.status_kind != "done")
    assert len({(r.steps_done, r.steps_total) for r in rows if r.steps_total}) >= 6  # several done-counts
    assert any(0 < r.progress < 100 for r in rows) and any(r.steps_total == 0 for r in rows)
    assert sum(1 for r in rows if r.archived) >= 2
    assert sum(1 for r in rows if r.original_due != r.current_due) >= 5  # postponed deadlines
    assert any(r.responsible_id is None for r in rows) and any(r.issuer_id is None for r in rows)
    assert any(demo_ws.repo.get_task(r.id)["participants"] for r in rows)
    assert all(r.created_at for r in rows)
    assert all(r.title.strip() for r in rows) and len({r.title for r in rows}) == 80


def test_demo_tasks_use_the_default_steps_of_experiment_tasks(demo_ws):
    repo = demo_ws.repo
    experiment = next(t["id"] for t in repo.list_items("task_type") if t["name"] == "ניהול ניסויים")
    rows = [r for r in repo.all_tasks(date.today()) if r.type_id == experiment]
    assert rows and all(r.steps_total == 6 for r in rows)


def test_demo_dashboard_numbers_are_consistent(demo_ws):
    rows = [r for r in demo_ws.repo.all_tasks(date.today()) if not r.archived]
    summary = logic.summarize(rows)
    assert summary.total == len(rows)
    assert summary.done + summary.in_progress + summary.not_started + summary.cancelled == summary.total
    assert summary.overdue > 0 and summary.soon > 0 and 0 < summary.done < summary.total - summary.cancelled
    assert len(logic.urgent_tasks(rows, demo_ws.repo.urgency_rules(), demo_ws.repo.urgent_limit())) == 8
    for group_by in logic.GROUPINGS:
        assert sum(s.count for s in logic.distribution(rows, group_by)) == len(rows)


def test_demo_workspace_is_deterministic(tmp_path):
    from tools.make_demo_workspace import build

    def fingerprint(parent):
        ws = build(str(parent))
        try:
            rows = ws.repo.all_tasks(date.today())
            return [(r.id, r.title, r.status_name, r.priority_name, r.responsible_name, r.current_due, r.original_due,
                     r.completed_date, r.steps_done, r.steps_total, r.archived, r.created_at) for r in rows]  # fmt: skip
        finally:
            ws.close()

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert fingerprint(tmp_path / "a") == fingerprint(tmp_path / "b")


def test_demo_workspace_is_a_valid_workspace_and_obeys_the_creation_rules(tmp_path):
    from tools.make_demo_workspace import DEMO_NAME, build

    ws = build(str(tmp_path))
    ws.close()
    assert ws.folder == tmp_path / DEMO_NAME
    check_workspace(str(ws.folder))
    errors(build, str(tmp_path))  # the folder exists now and is not empty
    custom = build(str(tmp_path), "demo # name")
    custom.close()
    assert custom.folder.name == "demo # name"


def test_demo_command_line(tmp_path, capsys):
    from tools.make_demo_workspace import DEMO_NAME, main

    assert main(["make_demo_workspace.py"]) == 2
    assert "usage" in capsys.readouterr().out
    assert main(["make_demo_workspace.py", str(tmp_path)]) == 0
    assert (tmp_path / DEMO_NAME / "workspace.db").is_file()
    assert str(tmp_path / DEMO_NAME) in capsys.readouterr().out
    assert main(["make_demo_workspace.py", str(tmp_path)]) == 1  # refuses to overwrite
    assert capsys.readouterr().out.strip()


def test_the_application_never_imports_the_demo_tool():
    sources = [*(REPO_ROOT / "manager_ist").rglob("*.py"), REPO_ROOT / "main.py"]
    assert sources
    for source in sources:
        if source.exists():
            assert "make_demo_workspace" not in source.read_text(encoding="utf-8"), source


def test_changing_the_kind_of_a_status_keeps_the_completion_dates_consistent(repo):
    """A task has a completion date exactly while its status is of kind 'done' (found by the QA pass)."""
    extra = repo.add_item("status", "אושר", kind="done")
    task = new_task(repo, "הושלמה", status_id=extra, completed_date="2026-05-01")
    repo.update_item("status", extra, kind="in_progress")
    assert repo.get_task(task)["completed_date"] is None
    repo.update_item("status", extra, kind="done")
    assert repo.get_task(task)["completed_date"] == date.today().isoformat()
    repo.update_item("status", extra, name="אושר סופית")  # a rename changes no dates
    assert repo.get_task(task)["completed_date"] == date.today().isoformat()


def test_people_usage_counts_use_an_index(repo):
    plan = " ".join(
        row[3]
        for row in repo.conn.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM task WHERE responsible_id = 1 OR issuer_id = 1 "
            "OR enterer_id = 1 OR id IN (SELECT task_id FROM task_person WHERE person_id = 1)"
        )
    )
    assert "SCAN task" not in plan, plan


# ------------------------------------------------------------------------------------------ settings password


def test_there_is_no_settings_password_at_first(repo):
    assert repo.has_settings_password() is False
    assert repo.settings_password_ok("") and repo.settings_password_ok("whatever")  # nothing to check


def test_setting_changing_and_removing_the_settings_password(repo):
    repo.set_settings_password("", "סיסמה1")
    assert repo.has_settings_password()
    assert repo.settings_password_ok("סיסמה1") and not repo.settings_password_ok("סיסמה2")
    assert not repo.settings_password_ok("")
    assert errors(repo.set_settings_password, "שגויה", "חדשה123") == "הסיסמה הנוכחית שגויה"
    assert repo.settings_password_ok("סיסמה1")  # a refused change leaves it as it was
    repo.set_settings_password("סיסמה1", "חדשה123")
    assert repo.settings_password_ok("חדשה123") and not repo.settings_password_ok("סיסמה1")
    assert errors(repo.set_settings_password, "", "") == "הסיסמה הנוכחית שגויה"  # removing needs the password too
    repo.set_settings_password("חדשה123", "")
    assert not repo.has_settings_password() and repo.settings_password_ok("")


def test_a_short_settings_password_is_refused(repo):
    assert errors(repo.set_settings_password, "", "abc") == "הסיסמה חייבת להכיל לפחות 4 תווים"
    assert not repo.has_settings_password()
    repo.set_settings_password("", "abcd")  # four is enough
    assert repo.has_settings_password()


def test_only_the_hash_of_the_settings_password_is_stored(repo):
    repo.set_settings_password("", "סיסמה סודית")
    stored = repo.get_setting("settings_lock")
    assert stored and "סיסמה" not in stored and logic.check_password("סיסמה סודית", stored)
    everything = " ".join(str(tuple(row)) for row in repo.conn.execute("SELECT * FROM setting"))
    assert "סיסמה סודית" not in everything


def test_the_settings_password_survives_closing_the_workspace(tmp_path):
    from manager_ist.workspace import create_workspace, open_workspace

    first = create_workspace(str(tmp_path), "עם סיסמה")
    first.repo.set_settings_password("", "נשמרת1")
    folder = first.folder
    first.close()
    again = open_workspace(str(folder))
    try:
        assert again.repo.has_settings_password() and again.repo.settings_password_ok("נשמרת1")
        assert not again.repo.settings_password_ok("אחרת")
    finally:
        again.close()
