"""TaskDialog: every field, the fields that fill themselves in, steps, save-and-add-another, validation,
keyboard and closing. Real repository on a synthetic workspace; message boxes are patched (see conftest)."""

from __future__ import annotations

import os
import re
from datetime import date
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QWidget,
)

from manager_ist.ui import task_dialog, widgets
from manager_ist.ui.app import COLORS
from manager_ist.ui.task_dialog import TaskDialog

ARCHIVED = " (בארכיון)"
TODAY = date(2026, 12, 10)


# ------------------------------------------------------------------------------------------------ helpers


def offered(combo) -> list[str]:
    return [combo.itemText(i) for i in range(combo.count())]


def pick(combo, text: str) -> None:
    index = combo.findText(text)
    assert index >= 0, f"{text!r} is not offered: {offered(combo)}"
    combo.setCurrentIndex(index)


def people_items(dlg) -> dict:
    return {dlg.participants.item(i).text(): dlg.participants.item(i) for i in range(dlg.participants.count())}


def tick(dlg, name: str, checked: bool = True) -> None:
    people_items(dlg)[name].setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)


def step_texts(dlg) -> list[str]:
    return [dlg.steps.list.item(i).text() for i in range(dlg.steps.list.count())]


def tick_step(dlg, row: int, done: bool = True) -> None:
    dlg.steps.list.item(row).setCheckState(Qt.CheckState.Checked if done else Qt.CheckState.Unchecked)


def new_dialog(ctx, qtbot, task_id=None) -> TaskDialog:
    ctx.set_today(TODAY)
    dlg = TaskDialog(ctx, task_id)
    qtbot.addWidget(dlg)
    return dlg


def row_of(ctx, task_id: int):
    return next(r for r in ctx.tasks() if r.id == task_id)


@pytest.fixture
def org(ctx) -> SimpleNamespace:
    """People (one archived), subjects with subtopics, a project."""
    r = ctx.repo
    o = SimpleNamespace(repo=r)
    o.dana = r.add_person("דנה כהן")
    o.yossi = r.add_person("יוסי לוי")
    o.alon = r.add_person("אלון נחום")
    o.michal = r.add_person("מיכל אברהם")
    r.set_person_archived(o.michal, True)
    o.subject, o.subject2 = r.add_item("subject", "חלבונים"), r.add_item("subject", "תרביות")
    o.expression = r.add_subtopic(o.subject, "ביטוי")
    o.purify = r.add_subtopic(o.subject, "טיהור")
    o.media = r.add_subtopic(o.subject2, "מדיה")
    o.project = r.add_item("project", "פרויקט אלפא")
    types = {t["name"]: t["id"] for t in r.list_items("task_type")}
    o.experiments, o.general = types["ניהול ניסויים"], types["משימה כללית"]
    statuses = {s["kind"]: s["id"] for s in r.list_items("status")}
    o.not_started, o.in_progress, o.done = statuses["not_started"], statuses["in_progress"], statuses["done"]
    o.high = next(p["id"] for p in r.list_items("priority") if p["name"] == "גבוה")
    return o


def full_task(o) -> dict:
    """A task with every field set, as the repository stores it."""
    return {
        "title": "בדיקת יציבות", "description": "תיאור\nבשתי שורות", "notes": "הערה חשובה",
        "folder": "D:\\Projects\\אלפא", "type_id": o.experiments, "subject_id": o.subject,
        "subtopic_id": o.purify, "project_id": o.project, "issuer_id": o.yossi, "enterer_id": o.alon,
        "responsible_id": o.dana,
        "priority_id": o.high, "status_id": o.in_progress, "received_date": "2026-11-01",
        "start_date": "2026-11-05", "original_due": "2026-12-01", "current_due": "2026-12-20",
    }  # fmt: skip


# ------------------------------------------------------------------------------------------------ creating


def test_new_task_dialog_starts_with_the_defaults(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert dlg.windowTitle() == "הוספת משימה"
    assert dlg.title.text() == ""
    assert dlg.combos["status_id"].currentText() == "טרם החל"  # the first active status of kind not_started
    assert not dlg.dates["completed_date"].isEnabled()
    assert not dlg.save_more_button.isHidden() and not dlg.copy_steps.isHidden()
    assert dlg.copy_steps.isChecked()
    assert dlg.message.text() == ""
    assert dlg.steps.list.count() == 0
    assert dlg.isModal()


def test_a_new_task_starts_with_today_as_the_received_date(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)  # the test clock says 10.12.2026
    assert dlg.dates["received_date"].date_iso() == "2026-12-10"
    dlg.reject()  # the date is part of the starting form: closing it asks nothing
    assert dialogs.calls == []
    kept = new_dialog(ctx, qtbot)
    kept.title.setText("התקבלה היום")
    kept.save_button.click()
    assert ctx.repo.get_task(kept.saved_ids[0])["received_date"] == "2026-12-10"


def test_the_received_date_can_be_changed_or_cleared(ctx, org, qtbot):
    changed = new_dialog(ctx, qtbot)
    changed.title.setText("התקבלה קודם")
    changed.dates["received_date"].set_date_iso("2026-12-01")
    changed.save_button.click()
    assert ctx.repo.get_task(changed.saved_ids[0])["received_date"] == "2026-12-01"
    cleared = new_dialog(ctx, qtbot)
    cleared.title.setText("בלי תאריך קבלה")
    cleared.dates["received_date"].set_date_iso(None)
    cleared.save_button.click()
    assert ctx.repo.get_task(cleared.saved_ids[0])["received_date"] is None


def test_editing_never_fills_in_a_received_date(ctx, org, qtbot):
    old = ctx.repo.save_task({"title": "ישנה", "folder": "C:\\x"}, [], [])
    edit = new_dialog(ctx, qtbot, old)
    assert edit.dates["received_date"].date_iso() is None
    edit.save_button.click()
    assert ctx.repo.get_task(old)["received_date"] is None


def test_the_next_task_of_a_series_starts_with_today_again(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("הראשונה")
    dlg.dates["received_date"].set_date_iso("2026-11-02")
    dlg.save_more_button.click()
    assert dlg.dates["received_date"].date_iso() == "2026-12-10"  # not the date typed for the previous one


def test_default_status_skips_archived_and_follows_the_order(ctx, org, qtbot):
    statuses = ctx.repo.list_items("status")
    ctx.repo.add_item("status", "טרם התחיל", kind="not_started")
    ctx.repo.set_archived("status", statuses[0]["id"], True)  # "טרם החל" is archived now
    dlg = new_dialog(ctx, qtbot)
    assert dlg.combos["status_id"].currentText() == "טרם התחיל"
    assert "טרם החל" not in offered(dlg.combos["status_id"])


def test_create_with_only_a_title(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("  משימה פשוטה  ")
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted
    [task_id] = dlg.saved_ids
    task = ctx.repo.get_task(task_id)
    assert task["title"] == "משימה פשוטה"
    assert task["status_id"] == org.not_started
    assert task["current_due"] is None and task["original_due"] is None and task["completed_date"] is None
    assert task["participants"] == [] and task["steps"] == []
    assert all(
        task[k] is None for k in ("type_id", "responsible_id", "issuer_id", "enterer_id", "priority_id", "project_id")
    )
    assert len(ctx.repo.all_tasks(TODAY)) == 1


def test_create_with_everything(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("בדיקת יציבות")
    dlg.description.setPlainText("תיאור\nבשתי שורות")
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    pick(dlg.combos["subject_id"], "חלבונים")
    pick(dlg.combos["subtopic_id"], "טיהור")
    pick(dlg.combos["project_id"], "פרויקט אלפא")
    pick(dlg.combos["issuer_id"], "יוסי לוי")
    pick(dlg.combos["enterer_id"], "אלון נחום")
    pick(dlg.combos["responsible_id"], "דנה כהן")
    tick(dlg, "אלון נחום")
    pick(dlg.combos["priority_id"], "גבוה")
    pick(dlg.combos["status_id"], "בתהליך")
    for field, value in (("received_date", "2026-11-01"), ("start_date", "2026-11-05"),
                         ("current_due", "2026-12-20")):  # fmt: skip
        dlg.dates[field].set_date_iso(value)
    tick_step(dlg, 0)
    tick_step(dlg, 1)
    dlg.notes.setPlainText("הערה חשובה")
    dlg.folder.setText("D:\\Projects\\אלפא")
    dlg.save_button.click()

    [task_id] = dlg.saved_ids
    task = ctx.repo.get_task(task_id)
    assert (task["title"], task["description"], task["notes"]) == ("בדיקת יציבות", "תיאור\nבשתי שורות", "הערה חשובה")
    assert (task["type_id"], task["subject_id"], task["subtopic_id"], task["project_id"]) == (
        org.experiments, org.subject, org.purify, org.project)  # fmt: skip
    assert (task["issuer_id"], task["responsible_id"], task["participants"]) == (org.yossi, org.dana, [org.alon])
    assert task["enterer_id"] == org.alon
    assert (task["priority_id"], task["status_id"]) == (org.high, org.in_progress)
    assert (task["received_date"], task["start_date"], task["current_due"]) == ("2026-11-01", "2026-11-05", "2026-12-20")
    assert task["original_due"] == "2026-12-20" and task["completed_date"] is None
    assert task["folder"] == "D:\\Projects\\אלפא"
    assert [(s["title"], s["done"]) for s in task["steps"]][:3] == [
        ("הגדרת מטרת הניסוי", True), ("תכנון הניסוי", True), ("הכנות", False)]  # fmt: skip
    assert len(task["steps"]) == 6


# ------------------------------------------------------------------------------------------------ editing


def test_edit_shows_and_saves_every_field(ctx, org, qtbot):
    task_id = ctx.repo.save_task(full_task(org), [org.alon], [{"title": "שלב א", "done": True}, {"title": "שלב ב", "done": False}])
    dlg = new_dialog(ctx, qtbot, task_id)
    assert dlg.windowTitle() == f"עריכת משימה #{task_id}"
    assert dlg.save_more_button.isHidden() and dlg.copy_steps.isHidden()

    # the form shows what is stored
    assert dlg.title.text() == "בדיקת יציבות"
    assert dlg.description.toPlainText() == "תיאור\nבשתי שורות" and dlg.notes.toPlainText() == "הערה חשובה"
    assert dlg.folder.text() == "D:\\Projects\\אלפא"
    shown = {field: combo.currentData() for field, combo in dlg.combos.items()}
    stored = ctx.repo.get_task(task_id)
    assert shown == {field: stored[field] for field in shown}
    assert {field: edit.date_iso() for field, edit in dlg.dates.items()} == {
        "received_date": "2026-11-01", "start_date": "2026-11-05", "original_due": "2026-12-01",
        "current_due": "2026-12-20", "completed_date": None}  # fmt: skip
    assert people_items(dlg)["אלון נחום"].checkState() == Qt.CheckState.Checked
    assert step_texts(dlg) == ["שלב א", "שלב ב"]
    assert not dlg.dates["completed_date"].isEnabled()
    assert dlg.due_note.text() == "מועד יעד מקורי: \u2066" + "01/12/2026" + "\u2069"
    assert dlg.message.text() == ""

    # unchanged form -> unchanged task
    dlg.save_button.click()
    after = ctx.repo.get_task(task_id)
    assert {k: v for k, v in after.items() if k != "steps"} == {k: v for k, v in stored.items() if k != "steps"} | {
        "updated_at": after["updated_at"]}  # fmt: skip
    assert [(s["title"], s["done"]) for s in after["steps"]] == [("שלב א", True), ("שלב ב", False)]


def test_edit_changes_persist(ctx, org, qtbot):
    task_id = ctx.repo.save_task(full_task(org), [org.alon], [{"title": "שלב א", "done": False}])
    dlg = new_dialog(ctx, qtbot, task_id)
    dlg.title.setText("כותרת חדשה")
    dlg.description.setPlainText("תיאור חדש")
    pick(dlg.combos["type_id"], "משימה כללית")
    pick(dlg.combos["subject_id"], "תרביות")  # the subtopic of the other subject disappears
    pick(dlg.combos["subtopic_id"], "מדיה")
    pick(dlg.combos["project_id"], "ללא")
    pick(dlg.combos["issuer_id"], "ללא")
    pick(dlg.combos["enterer_id"], "דנה כהן")  # was אלון נחום
    pick(dlg.combos["responsible_id"], "אלון נחום")  # was a participant: leaves the participant list
    pick(dlg.combos["priority_id"], "ללא")
    pick(dlg.combos["status_id"], "הושלם")
    dlg.dates["current_due"].set_date_iso("2026-12-31")
    dlg.dates["start_date"].set_date_iso(None)
    dlg.notes.setPlainText("")
    dlg.folder.setText("")
    dlg.save_button.click()

    task = ctx.repo.get_task(task_id)
    assert task["title"] == "כותרת חדשה" and task["description"] == "תיאור חדש" and task["notes"] == ""
    assert (task["type_id"], task["subject_id"], task["subtopic_id"]) == (org.general, org.subject2, org.media)
    assert (task["project_id"], task["issuer_id"], task["priority_id"]) == (None, None, None)
    assert task["enterer_id"] == org.dana
    assert task["responsible_id"] == org.alon and task["participants"] == []
    assert task["status_id"] == org.done and task["completed_date"] == TODAY.isoformat()
    assert task["current_due"] == "2026-12-31" and task["original_due"] == "2026-12-01"
    assert task["start_date"] is None and task["folder"] == ""


def test_issuer_and_responsible_are_independent(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("שני אנשים שונים")
    pick(dlg.combos["issuer_id"], "יוסי לוי")
    assert dlg.combos["responsible_id"].currentText() == "ללא"  # choosing one never fills the other
    pick(dlg.combos["responsible_id"], "דנה כהן")
    assert dlg.combos["issuer_id"].currentText() == "יוסי לוי"
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert (task["issuer_id"], task["responsible_id"]) == (org.yossi, org.dana)
    assert row_of(ctx, task["id"]).issuer_name == "יוסי לוי" and row_of(ctx, task["id"]).responsible_name == "דנה כהן"

    edit = new_dialog(ctx, qtbot, task["id"])
    pick(edit.combos["issuer_id"], "ללא")  # the responsible person stays
    edit.save_button.click()
    task = ctx.repo.get_task(task["id"])
    assert (task["issuer_id"], task["responsible_id"]) == (None, org.dana)


def test_the_enterer_is_a_third_independent_person(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("שלושה אנשים שונים")
    assert dlg.combos["enterer_id"].currentText() == "ללא"  # nobody is filled in: the enterer is not the user
    pick(dlg.combos["enterer_id"], "אלון נחום")
    assert (dlg.combos["issuer_id"].currentText(), dlg.combos["responsible_id"].currentText()) == ("ללא", "ללא")
    pick(dlg.combos["issuer_id"], "יוסי לוי")
    pick(dlg.combos["responsible_id"], "דנה כהן")
    assert dlg.combos["enterer_id"].currentText() == "אלון נחום"
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert (task["issuer_id"], task["enterer_id"], task["responsible_id"]) == (org.yossi, org.alon, org.dana)
    assert row_of(ctx, task["id"]).enterer_name == "אלון נחום"

    edit = new_dialog(ctx, qtbot, task["id"])
    pick(edit.combos["enterer_id"], "ללא")  # the other two stay
    edit.save_button.click()
    task = ctx.repo.get_task(task["id"])
    assert (task["issuer_id"], task["enterer_id"], task["responsible_id"]) == (org.yossi, None, org.dana)


def test_the_two_person_fields_explain_the_difference_in_their_tooltips(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert "נתן" in dlg.combos["issuer_id"].toolTip()
    assert "הזין" in dlg.combos["enterer_id"].toolTip() and "לא בהכרח" in dlg.combos["enterer_id"].toolTip()


def test_issuer_and_responsible_may_be_the_same_person_or_empty(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("אותו אדם")
    pick(dlg.combos["issuer_id"], "דנה כהן")
    pick(dlg.combos["responsible_id"], "דנה כהן")
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert task["issuer_id"] == task["responsible_id"] == org.dana


# ------------------------------------------------------------------------------------------------ new people


def other(dlg, qtbot) -> None:
    """Chooses "אחר..." in the responsible list; the box opens from the event loop, not inside the combo's signal."""
    pick(dlg.combos["responsible_id"], task_dialog.OTHER_PERSON)
    qtbot.wait(20)


def test_the_responsible_list_ends_with_other_and_the_issuer_has_a_plus(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    responsible = dlg.combos["responsible_id"]
    assert offered(responsible) == ["ללא", "אלון נחום", "דנה כהן", "יוסי לוי", "אחר..."]
    assert responsible.itemData(responsible.count() - 1) == task_dialog.ADD_PERSON
    assert offered(dlg.combos["issuer_id"]) == ["ללא", "אלון נחום", "דנה כהן", "יוסי לוי"]  # no "אחר..." here
    assert offered(dlg.combos["enterer_id"]) == offered(dlg.combos["issuer_id"])
    for button, name in ((dlg.add_issuer_button, "הוספת נותן משימה חדש"), (dlg.add_enterer_button, "הוספת מזין משימה חדש")):
        assert button.toolTip() == button.accessibleName() == name  # each says which field it adds to


def test_other_adds_a_person_and_selects_them_everywhere(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["issuer_id"], "יוסי לוי")
    tick(dlg, "אלון נחום")
    dialogs.expect("ask_text", "  רונית שמש ")
    other(dlg, qtbot)
    assert dialogs.calls == [("ask_text", ("אדם חדש", "שם האדם:"), {})]
    new_id = next(p["id"] for p in ctx.repo.list_people() if p["name"] == "רונית שמש")
    assert dlg.combos["responsible_id"].currentData() == new_id
    assert dlg.combos["issuer_id"].currentText() == "יוסי לוי"  # the other choices stay
    assert "רונית שמש" in offered(dlg.combos["issuer_id"])
    assert offered(dlg.combos["responsible_id"])[-1] == "אחר..."
    items = people_items(dlg)
    assert items["רונית שמש"].isHidden()  # the responsible person is never an additional participant
    assert items["אלון נחום"].checkState() == Qt.CheckState.Checked
    dlg.title.setText("עם אדם חדש")
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert (task["responsible_id"], task["issuer_id"], task["participants"]) == (new_id, org.yossi, [org.alon])


def test_other_cancelled_keeps_the_previous_choice(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["responsible_id"], "דנה כהן")
    people = ctx.repo.list_people(True)
    dialogs.expect("ask_text", None)
    other(dlg, qtbot)
    assert dlg.combos["responsible_id"].currentText() == "דנה כהן"
    assert ctx.repo.list_people(True) == people
    assert people_items(dlg)["דנה כהן"].isHidden()  # still the responsible person
    dlg.title.setText("x")
    dlg.save_button.click()
    assert ctx.repo.get_task(dlg.saved_ids[0])["responsible_id"] == org.dana


def test_other_with_a_name_that_exists_selects_that_person(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    people = ctx.repo.list_people(True)
    dialogs.expect("ask_text", "  דנה   כהן ")
    other(dlg, qtbot)
    assert dlg.combos["responsible_id"].currentData() == org.dana
    assert ctx.repo.list_people(True) == people  # nobody was added twice
    assert dlg.message.text() == ""


def test_other_with_the_name_of_an_archived_person_is_refused(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["responsible_id"], "יוסי לוי")
    dialogs.expect("ask_text", "מיכל אברהם")
    other(dlg, qtbot)
    assert dlg.combos["responsible_id"].currentText() == "יוסי לוי"
    assert "בארכיון" in dlg.message.text()
    assert len(ctx.repo.list_people(True)) == 4


def test_other_with_a_name_the_repository_refuses_shows_the_error(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dialogs.expect("ask_text", "   ")
    other(dlg, qtbot)
    assert dlg.combos["responsible_id"].currentText() == "ללא"
    assert dlg.message.text() == "השם הוא שדה חובה"
    assert len(ctx.repo.list_people(True)) == 4


def test_the_plus_next_to_the_issuer_adds_a_person(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["responsible_id"], "דנה כהן")
    dialogs.expect("ask_text", "נועה בר")
    dlg.add_issuer_button.click()
    assert dlg.combos["issuer_id"].currentText() == "נועה בר"
    assert dlg.combos["responsible_id"].currentText() == "דנה כהן"
    assert "נועה בר" in offered(dlg.combos["responsible_id"]) and "נועה בר" in people_items(dlg)
    pick(dlg.combos["issuer_id"], "יוסי לוי")
    dialogs.expect("ask_text", None)  # cancelled: the issuer stays
    dlg.add_issuer_button.click()
    assert dlg.combos["issuer_id"].currentText() == "יוסי לוי"
    dialogs.expect("ask_text", "דנה כהן")  # a known name selects that person
    dlg.add_issuer_button.click()
    assert dlg.combos["issuer_id"].currentData() == org.dana
    assert len(ctx.repo.list_people()) == 4  # 3 active before, plus "נועה בר" only


def test_the_plus_next_to_the_enterer_adds_a_person_and_changes_no_other_field(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["issuer_id"], "יוסי לוי")
    pick(dlg.combos["responsible_id"], "דנה כהן")
    dialogs.expect("ask_text", "נועה בר")
    dlg.add_enterer_button.click()
    assert dlg.combos["enterer_id"].currentText() == "נועה בר"
    assert (dlg.combos["issuer_id"].currentText(), dlg.combos["responsible_id"].currentText()) == (
        "יוסי לוי", "דנה כהן")  # fmt: skip
    for field in ("issuer_id", "responsible_id"):
        assert "נועה בר" in offered(dlg.combos[field])  # the new person is offered everywhere
    dialogs.expect("ask_text", None)  # cancelled: the enterer stays
    dlg.add_enterer_button.click()
    assert dlg.combos["enterer_id"].currentText() == "נועה בר"
    dialogs.expect("ask_text", "אלון נחום")  # a known name selects that person
    dlg.add_enterer_button.click()
    assert dlg.combos["enterer_id"].currentData() == org.alon
    assert len(ctx.repo.list_people()) == 4


def test_a_person_added_in_the_form_stays_when_the_form_is_cancelled(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dialogs.expect("ask_text", "גיל ירדני")
    dlg.add_issuer_button.click()
    dialogs.expect("ask", True)  # "close and give up the changes"
    dlg.reject()
    assert "גיל ירדני" in [p["name"] for p in ctx.repo.list_people()]  # a person is not part of the task


def test_other_works_when_editing_a_task(ctx, org, qtbot, dialogs):
    task_id = ctx.repo.save_task({"title": "קיימת", "responsible_id": org.dana, "folder": "C:\\x"}, [org.alon], [])
    dlg = new_dialog(ctx, qtbot, task_id)
    dialogs.expect("ask_text", "תמר פז")
    other(dlg, qtbot)
    dlg.save_button.click()
    task = ctx.repo.get_task(task_id)
    assert ctx.repo.list_people()[-1]["name"] == "תמר פז"
    assert task["responsible_id"] == ctx.repo.list_people()[-1]["id"] and task["participants"] == [org.alon]


# ------------------------------------------------------------------------------------------------ people


def test_participants_never_offer_the_responsible_person(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    tick(dlg, "דנה כהן")
    tick(dlg, "יוסי לוי")
    pick(dlg.combos["responsible_id"], "דנה כהן")
    items = people_items(dlg)
    assert items["דנה כהן"].isHidden() and items["דנה כהן"].checkState() == Qt.CheckState.Unchecked
    assert not items["יוסי לוי"].isHidden() and items["יוסי לוי"].checkState() == Qt.CheckState.Checked
    pick(dlg.combos["responsible_id"], "יוסי לוי")  # the new responsible leaves, the old one is back
    assert not people_items(dlg)["דנה כהן"].isHidden() and people_items(dlg)["יוסי לוי"].isHidden()
    dlg.title.setText("x")
    dlg.save_button.click()
    assert ctx.repo.get_task(dlg.saved_ids[0])["participants"] == []


def test_participant_search_ignores_niqqud_and_final_letters(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    tick(dlg, "אלון נחום")
    dlg.participant_search.setText("נחומ")  # final mem written as a regular mem
    visible = [name for name, item in people_items(dlg).items() if not item.isHidden()]
    assert visible == ["אלון נחום"]
    dlg.participant_search.setText("דָּנָה")  # with niqqud
    assert [n for n, i in people_items(dlg).items() if not i.isHidden()] == ["דנה כהן"]
    dlg.participant_search.setText("")
    assert not any(item.isHidden() for item in people_items(dlg).values())
    dlg.participant_search.setText("דנה")  # a checked person hidden by the search is still saved
    dlg.title.setText("x")
    dlg.save_button.click()
    assert ctx.repo.get_task(dlg.saved_ids[0])["participants"] == [org.alon]


def test_archived_people_and_items_are_offered_only_when_already_selected(ctx, org, qtbot):
    new = new_dialog(ctx, qtbot)
    assert "מיכל אברהם" not in offered(new.combos["issuer_id"])
    assert "מיכל אברהם" not in offered(new.combos["enterer_id"])
    assert "מיכל אברהם" not in people_items(new)

    r = ctx.repo
    r.set_person_archived(org.michal, False)  # a task can only choose active items: archive them afterwards
    task = {"title": "t", "issuer_id": org.michal, "enterer_id": org.michal, "type_id": org.general,
            "project_id": org.project}  # fmt: skip
    task_id = r.save_task(task, [org.michal], [])
    r.set_person_archived(org.michal, True)
    r.set_archived("project", org.project, True)
    r.set_archived("task_type", org.general, True)
    edit = new_dialog(ctx, qtbot, task_id)
    assert edit.combos["issuer_id"].currentText() == "מיכל אברהם" + ARCHIVED
    assert edit.combos["enterer_id"].currentText() == "מיכל אברהם" + ARCHIVED
    assert edit.combos["project_id"].currentText() == "פרויקט אלפא" + ARCHIVED
    assert edit.combos["type_id"].currentText() == "משימה כללית" + ARCHIVED
    assert people_items(edit)["מיכל אברהם" + ARCHIVED].checkState() == Qt.CheckState.Checked
    assert "פרויקט אלפא" + ARCHIVED not in offered(new_dialog(ctx, qtbot).combos["project_id"])
    assert "פרויקט אלפא" not in offered(new_dialog(ctx, qtbot).combos["project_id"])
    edit.save_button.click()  # the archived items stay on the task
    task = r.get_task(task_id)
    assert (task["issuer_id"], task["project_id"], task["type_id"]) == (org.michal, org.project, org.general)
    assert task["enterer_id"] == org.michal and task["participants"] == [org.michal]


def test_choosing_the_responsible_person_fills_in_nothing_else(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["project_id"], "פרויקט אלפא")
    pick(dlg.combos["priority_id"], "גבוה")
    before = {field: combo.currentData() for field, combo in dlg.combos.items() if field != "responsible_id"}
    for name in ("דנה כהן", "אלון נחום", "ללא"):
        pick(dlg.combos["responsible_id"], name)
        assert {f: c.currentData() for f, c in dlg.combos.items() if f != "responsible_id"} == before


def test_the_task_form_has_no_branch_department_or_group(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert set(dlg.combos) == {
        "type_id", "subject_id", "subtopic_id", "project_id", "issuer_id", "enterer_id", "responsible_id",
        "priority_id", "status_id"}  # fmt: skip
    assert {"branch_id", "department_id", "group_id"}.isdisjoint(task_dialog.LABELS)
    texts = [label.text() for label in dlg.findChildren(QLabel)]
    texts += [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
    for word in ("ענף", "מחלקה", "קבוצה"):
        assert not [text for text in texts if word in text], word
    dlg.title.setText("בלי יחידות")
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert {"branch_id", "department_id", "group_id"}.isdisjoint(task)


def test_the_people_tab_holds_the_issuer_the_enterer_the_search_and_the_list(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    assert [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())] == [
        "פרטים", "אחריות", "תאריכים", "שלבי ביצוע", "הערות"]  # fmt: skip
    dlg.tabs.setCurrentIndex(1)
    qtbot.wait(10)
    page = dlg.tabs.currentWidget()
    top_to_bottom = [dlg.combos["issuer_id"], dlg.combos["enterer_id"], dlg.participant_search, dlg.participants]
    assert all(page.isAncestorOf(widget) and widget.isVisible() for widget in top_to_bottom)
    tops = [widget.mapTo(page, QPoint(0, 0)).y() for widget in top_to_bottom]
    assert tops[0] < tops[1] < tops[2]
    labels = [label.text() for label in page.findChildren(QLabel)]
    assert labels == ["נותן המשימה", "מזין המשימה", "משתתפים נוספים"]
    for plus in (dlg.add_issuer_button, dlg.add_enterer_button):
        assert page.isAncestorOf(plus) and plus.isVisible()
    dlg.hide()


def test_tab_visits_the_people_tab_in_reading_order(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    dlg.tabs.setCurrentIndex(1)
    qtbot.wait(10)
    wanted = [dlg.combos["issuer_id"], dlg.add_issuer_button, dlg.combos["enterer_id"], dlg.add_enterer_button,
              dlg.participant_search, dlg.participants]  # fmt: skip
    chain, widget = [], dlg.combos["issuer_id"]
    while widget not in chain:
        chain.append(widget)
        widget = widget.nextInFocusChain()
    visited = [w for w in chain if w in wanted]
    assert visited == wanted
    dlg.hide()


# ------------------------------------------------------------------------------------------------ subtopics


def test_subtopics_follow_the_subject(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    sub = dlg.combos["subtopic_id"]
    assert not sub.isEnabled() and offered(sub) == ["ללא"]
    pick(dlg.combos["subject_id"], "חלבונים")
    assert sub.isEnabled() and offered(sub) == ["ללא", "ביטוי", "טיהור"]
    pick(sub, "טיהור")
    pick(dlg.combos["subject_id"], "תרביות")  # the chosen subtopic belongs to the other subject
    assert offered(sub) == ["ללא", "מדיה"] and sub.currentText() == "ללא"
    pick(dlg.combos["subject_id"], "חלבונים")
    pick(sub, "ביטוי")
    pick(dlg.combos["subject_id"], "ללא")
    assert not sub.isEnabled() and sub.currentData() is None
    dlg.title.setText("x")
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert task["subject_id"] is None and task["subtopic_id"] is None


def test_an_archived_subtopic_of_the_task_is_marked(ctx, org, qtbot):
    task_id = ctx.repo.save_task({"title": "t", "subject_id": org.subject, "subtopic_id": org.purify}, [], [])
    ctx.repo.set_subtopic_archived(org.purify, True)
    dlg = new_dialog(ctx, qtbot, task_id)
    assert dlg.combos["subtopic_id"].currentText() == "טיהור" + ARCHIVED
    assert offered(dlg.combos["subtopic_id"]) == ["ללא", "ביטוי", "טיהור" + ARCHIVED]
    fresh = new_dialog(ctx, qtbot)
    pick(fresh.combos["subject_id"], "חלבונים")
    assert offered(fresh.combos["subtopic_id"]) == ["ללא", "ביטוי"]  # not offered to a new choice


# ------------------------------------------------------------------------------------------------ dates


def test_original_due_is_filled_in_and_keeps_its_value(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    original, current = dlg.dates["original_due"], dlg.dates["current_due"]
    current.set_date_iso("2026-12-20")
    assert original.date_iso() == "2026-12-20"  # filled in from the current due date
    assert dlg.due_note.text() == ""
    current.set_date_iso("2026-12-22")  # still the same dialog, nothing saved yet: it follows
    assert original.date_iso() == "2026-12-22"
    dlg.title.setText("x")
    dlg.save_button.click()
    task_id = dlg.saved_ids[0]
    assert ctx.repo.get_task(task_id)["original_due"] == "2026-12-22"

    edit = new_dialog(ctx, qtbot, task_id)
    edit.dates["current_due"].set_date_iso("2027-01-15")  # the deadline is postponed
    assert edit.dates["original_due"].date_iso() == "2026-12-22"
    assert "22/12/2026" in edit.due_note.text()
    edit.dates["current_due"].set_date_iso("2026-12-22")
    assert edit.due_note.text() == ""  # equal again: no note
    edit.dates["current_due"].set_date_iso("2027-02-01")
    edit.save_button.click()
    task = ctx.repo.get_task(task_id)
    assert (task["current_due"], task["original_due"]) == ("2027-02-01", "2026-12-22")


def test_original_due_set_by_hand_stops_following(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.dates["original_due"].set_date_iso("2026-11-30")
    assert dlg.due_note.text() == ""  # no current due date yet
    dlg.dates["current_due"].set_date_iso("2026-12-20")
    assert dlg.dates["original_due"].date_iso() == "2026-11-30"
    assert "30/11/2026" in dlg.due_note.text()
    dlg.dates["original_due"].set_date_iso(None)  # emptied again: it follows again
    dlg.dates["current_due"].set_date_iso("2026-12-25")
    assert dlg.dates["original_due"].date_iso() == "2026-12-25"
    dlg.title.setText("x")
    dlg.save_button.click()


def test_clearing_the_current_due_of_a_following_original_clears_both(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.dates["current_due"].set_date_iso("2026-12-20")
    dlg.dates["current_due"].set_date_iso(None)
    assert dlg.dates["original_due"].date_iso() is None


def test_completion_date_follows_the_status(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    completed = dlg.dates["completed_date"]
    assert not completed.isEnabled() and completed.date_iso() is None
    pick(dlg.combos["status_id"], "הושלם")
    assert completed.isEnabled() and completed.date_iso() == TODAY.isoformat()  # pre-filled with today
    completed.set_date_iso("2026-12-01")
    pick(dlg.combos["status_id"], "בוטל")  # cancelled is not completed
    assert not completed.isEnabled() and completed.date_iso() is None
    pick(dlg.combos["status_id"], "הושלם")
    assert completed.date_iso() == TODAY.isoformat()
    completed.set_date_iso("2026-12-03")
    dlg.title.setText("x")
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert task["status_id"] == org.done and task["completed_date"] == "2026-12-03"


def test_completion_date_of_an_existing_task_is_kept_and_cleared_when_reopened(ctx, org, qtbot):
    task_id = ctx.repo.save_task({"title": "t", "status_id": org.done, "completed_date": "2026-11-20"}, [], [])
    dlg = new_dialog(ctx, qtbot, task_id)
    assert dlg.dates["completed_date"].isEnabled() and dlg.dates["completed_date"].date_iso() == "2026-11-20"
    pick(dlg.combos["status_id"], "בתהליך")
    assert dlg.dates["completed_date"].date_iso() is None
    dlg.save_button.click()
    assert ctx.repo.get_task(task_id)["completed_date"] is None


def test_due_before_start_is_a_warning_that_does_not_block(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("אזהרה")
    dlg.dates["start_date"].set_date_iso("2026-12-10")
    dlg.dates["current_due"].set_date_iso("2026-12-01")
    assert "קודם לתאריך ההתחלה" in dlg.message.text()
    dlg.dates["current_due"].set_date_iso("2026-12-15")
    assert dlg.message.text() == ""
    dlg.dates["current_due"].set_date_iso("2026-12-01")
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted and dlg.saved_ids
    assert dialogs.calls == []  # no box: the warning is inline


# ------------------------------------------------------------------------------------------------ validation


def test_empty_title_is_an_inline_error(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.save_button.click()
    assert dlg.message.text() == "שם המשימה הוא שדה חובה"
    assert COLORS["danger"] in dlg.message.styleSheet()  # red
    assert dlg.result() != dlg.DialogCode.Accepted and dlg.saved_ids == []
    dlg.title.setText("   ")  # blanks only
    dlg.save_button.click()
    assert dlg.message.text() == "שם המשימה הוא שדה חובה"
    assert ctx.repo.all_tasks(TODAY) == []
    dlg.title.setText("עכשיו יש שם")  # typing clears the message
    assert dlg.message.text() == ""
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted
    assert dialogs.calls == []  # never a message box


def test_repository_errors_are_shown_inline_and_the_dialog_stays(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("t")
    pick(dlg.combos["project_id"], "פרויקט אלפא")
    ctx.repo.set_archived("project", org.project, True)  # archived while the dialog is open
    dlg.save_button.click()
    assert dlg.message.text() == "לא ניתן לבחור פריט שהועבר לארכיון"
    assert dlg.saved_ids == [] and ctx.repo.all_tasks(TODAY) == []
    pick(dlg.combos["project_id"], "ללא")
    dlg.save_button.click()
    assert dlg.saved_ids
    assert dialogs.calls == []


def test_a_workspace_without_active_status_reports_it(ctx, org, qtbot):
    with ctx.repo.conn:  # a damaged workspace: the repository itself refuses to archive the last status of a kind
        ctx.repo.conn.execute("UPDATE status SET archived = 1")
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("t")
    dlg.save_button.click()
    assert "סטטוס" in dlg.message.text() and dlg.saved_ids == []


# ------------------------------------------------------------------------------------------------ steps


def test_steps_are_copied_from_the_type_edited_reordered_and_completed(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert step_texts(dlg) == []
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert step_texts(dlg) == ctx.repo.type_steps(org.experiments) and len(step_texts(dlg)) == 6
    assert dlg.steps.progress_label.text() == "הושלמו 0 מתוך 6 (0%)"
    dlg.steps.list.setCurrentRow(2)
    dlg.steps.remove_button.click()  # "הכנות" is not needed: 5 steps left
    assert "הכנות" not in step_texts(dlg) and len(step_texts(dlg)) == 5
    for row in (0, 1, 2):
        tick_step(dlg, row)
    assert dlg.steps.progress_label.text() == "הושלמו 3 מתוך 5 (60%)"
    dlg.steps.list.item(2).setText("ביצוע הניסוי הראשון")  # inline edit of a step that is done
    dlg.steps.new_step.setText("שלב נוסף")
    dlg.steps.add_button.click()
    assert dlg.steps.progress_label.text() == "הושלמו 3 מתוך 6 (50%)"
    assert dlg.steps.new_step.text() == ""
    dlg.steps.list.setCurrentRow(5)
    dlg.steps.up_button.click()
    dlg.steps.up_button.click()
    assert step_texts(dlg)[3] == "שלב נוסף" and step_texts(dlg)[5] == "סיכום ותיעוד"
    dlg.steps.down_button.click()
    assert step_texts(dlg)[4] == "שלב נוסף"
    dlg.title.setText("x")
    dlg.save_button.click()

    task_id = dlg.saved_ids[0]
    saved = ctx.repo.get_task(task_id)["steps"]
    assert [(s["title"], s["done"]) for s in saved] == [
        ("הגדרת מטרת הניסוי", True), ("תכנון הניסוי", True), ("ביצוע הניסוי הראשון", True),
        ("ניתוח תוצאות", False), ("שלב נוסף", False), ("סיכום ותיעוד", False)]  # fmt: skip
    row = row_of(ctx, task_id)
    assert (row.steps_done, row.steps_total, row.progress) == (3, 6, 50)


def test_progress_text_without_steps_follows_the_status(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert dlg.steps.progress_label.text() == "אין שלבים. ההתקדמות נקבעת לפי הסטטוס (0%)"
    pick(dlg.combos["status_id"], "הושלם")
    assert dlg.steps.progress_label.text() == "אין שלבים. ההתקדמות נקבעת לפי הסטטוס (100%)"


def test_default_steps_follow_the_type_while_the_list_is_untouched(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert len(step_texts(dlg)) == 6
    pick(dlg.combos["type_id"], "משימה כללית")  # a type without default steps
    assert step_texts(dlg) == []
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    dlg.copy_steps.setChecked(False)  # untouched list: the copied steps go away
    assert step_texts(dlg) == []
    pick(dlg.combos["type_id"], "משימה כללית")
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert step_texts(dlg) == []  # the box is off: nothing is copied
    dlg.copy_steps.setChecked(True)
    assert len(step_texts(dlg)) == 6


def test_default_steps_are_not_copied_once_the_user_changed_the_list(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.steps.new_step.setText("שלב שלי")
    dlg.steps.add_button.click()
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert step_texts(dlg) == ["שלב שלי"]
    dlg.copy_steps.setChecked(False)
    dlg.copy_steps.setChecked(True)
    assert step_texts(dlg) == ["שלב שלי"]


def test_ticking_a_copied_step_counts_as_touching_the_list(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    tick_step(dlg, 0)
    pick(dlg.combos["type_id"], "משימה כללית")
    assert len(step_texts(dlg)) == 6 and dlg.steps.steps()[0]["done"]


def test_editing_a_task_never_changes_its_steps_until_the_button(ctx, org, qtbot):
    task_id = ctx.repo.save_task({"title": "t", "type_id": org.general}, [], [{"title": "שלב א", "done": True}])
    dlg = new_dialog(ctx, qtbot, task_id)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert step_texts(dlg) == ["שלב א"]
    dlg.copy_button.click()  # the explicit button adds the defaults that are missing
    assert step_texts(dlg) == ["שלב א", *ctx.repo.type_steps(org.experiments)]
    dlg.copy_button.click()  # nothing new to add the second time
    assert len(step_texts(dlg)) == 7
    dlg.save_button.click()
    assert [s["title"] for s in ctx.repo.get_task(task_id)["steps"]][:2] == ["שלב א", "הגדרת מטרת הניסוי"]
    assert ctx.repo.get_task(task_id)["steps"][0]["done"] is True


def test_copy_default_steps_button_explains_when_it_cannot_work(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dialogs.expect("say", None, None)
    dlg.copy_button.click()  # no type chosen
    pick(dlg.combos["type_id"], "משימה כללית")
    dlg.copy_button.click()  # the type has no default steps
    first, second = dialogs.texts("say")
    assert "יש לבחור סוג משימה" in first and "אין שלבי ברירת מחדל" in second
    assert step_texts(dlg) == []


def test_changing_the_default_steps_of_a_type_does_not_touch_saved_tasks(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("x")
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    original = step_texts(dlg)
    dlg.save_button.click()
    ctx.repo.set_type_steps(org.experiments, ["רק שלב אחד"])
    assert [s["title"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]] == original
    assert step_texts(new_dialog(ctx, qtbot, dlg.saved_ids[0])) == original  # editing shows the saved steps
    newer = new_dialog(ctx, qtbot)
    pick(newer.combos["type_id"], "ניהול ניסויים")
    assert step_texts(newer) == ["רק שלב אחד"]  # a new task gets the new template


def test_steps_editor_buttons_follow_the_selection(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    editor = dlg.steps
    assert not editor.remove_button.isEnabled() and not editor.up_button.isEnabled()
    for title in ("א", "ב", "ג"):
        editor.new_step.setText(title)
        editor.add_button.click()
    editor.list.setCurrentRow(0)
    assert editor.remove_button.isEnabled() and not editor.up_button.isEnabled() and editor.down_button.isEnabled()
    editor.list.setCurrentRow(2)
    assert editor.up_button.isEnabled() and not editor.down_button.isEnabled()
    editor.new_step.setText("   ")  # blank input adds nothing
    editor.add_button.click()
    assert step_texts(dlg) == ["א", "ב", "ג"]


def test_a_step_emptied_by_the_user_is_ignored(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    for title in ("א", "ב"):
        dlg.steps.new_step.setText(title)
        dlg.steps.add_button.click()
    dlg.steps.list.item(0).setText("   ")
    assert dlg.steps.steps() == [{"title": "ב", "done": False}]
    assert dlg.steps.progress_label.text() == "הושלמו 0 מתוך 1 (0%)"
    dlg.title.setText("x")
    dlg.save_button.click()
    assert [s["title"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]] == ["ב"]


def test_enter_in_the_new_step_field_adds_a_step_and_does_not_save(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("x")
    dlg.steps.new_step.setText("שלב מהמקלדת")
    QTest.keyClick(dlg.steps.new_step, Qt.Key.Key_Return)
    assert step_texts(dlg) == ["שלב מהמקלדת"]
    assert dlg.saved_ids == [] and ctx.repo.all_tasks(TODAY) == []


# ------------------------------------------------------------------------------------------------ save and add another


def test_save_and_add_another_keeps_the_context_and_clears_the_rest(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("משימה ראשונה")
    dlg.description.setPlainText("לא יועתק")
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    pick(dlg.combos["subject_id"], "חלבונים")
    pick(dlg.combos["subtopic_id"], "ביטוי")
    pick(dlg.combos["project_id"], "פרויקט אלפא")
    pick(dlg.combos["issuer_id"], "יוסי לוי")
    pick(dlg.combos["enterer_id"], "אלון נחום")
    pick(dlg.combos["responsible_id"], "דנה כהן")
    pick(dlg.combos["priority_id"], "גבוה")
    pick(dlg.combos["status_id"], "בתהליך")
    tick(dlg, "אלון נחום")
    dlg.dates["current_due"].set_date_iso("2026-12-20")
    dlg.dates["start_date"].set_date_iso("2026-12-01")
    dlg.notes.setPlainText("הערה")
    dlg.folder.setText("D:\\x")
    tick_step(dlg, 0)
    dlg.save_more_button.click()

    assert len(dlg.saved_ids) == 1 and dlg.result() != dlg.DialogCode.Accepted  # still open
    first = ctx.repo.get_task(dlg.saved_ids[0])
    assert first["title"] == "משימה ראשונה" and first["steps"][0]["done"]
    assert dlg.message.text() == "המשימה נשמרה"
    # cleared
    assert dlg.title.text() == "" and dlg.description.toPlainText() == "" and dlg.notes.toPlainText() == ""
    assert dlg.folder.text() == ""
    assert all(edit.date_iso() is None for field, edit in dlg.dates.items() if field != "received_date")
    assert dlg.dates["received_date"].date_iso() == "2026-12-10"  # today, as for every new task
    assert dlg.combos["status_id"].currentText() == "טרם החל"
    assert people_items(dlg)["אלון נחום"].checkState() == Qt.CheckState.Checked  # people of the series stay
    # kept
    kept = {f: dlg.combos[f].currentText() for f in ("type_id", "subject_id", "subtopic_id", "project_id",
            "issuer_id", "enterer_id", "responsible_id", "priority_id")}  # fmt: skip
    assert kept == {"type_id": "ניהול ניסויים", "subject_id": "חלבונים", "subtopic_id": "ביטוי",
                    "project_id": "פרויקט אלפא", "issuer_id": "יוסי לוי", "enterer_id": "אלון נחום",
                    "responsible_id": "דנה כהן", "priority_id": "גבוה"}  # fmt: skip
    assert len(step_texts(dlg)) == 6 and not any(s["done"] for s in dlg.steps.steps())  # fresh default steps
    assert dlg.cancel_button.text() == "סגירה"
    assert people_items(dlg)["דנה כהן"].isHidden()  # the kept responsible person is not offered again

    dlg.title.setText("משימה שנייה")
    pick(dlg.combos["responsible_id"], "יוסי לוי")  # the next task may have another responsible person
    assert not people_items(dlg)["דנה כהן"].isHidden()
    assert people_items(dlg)["יוסי לוי"].isHidden()
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted and len(dlg.saved_ids) == 2
    second = ctx.repo.get_task(dlg.saved_ids[1])
    assert second["title"] == "משימה שנייה" and second["type_id"] == org.experiments
    assert (second["subject_id"], second["subtopic_id"], second["project_id"]) == (
        org.subject, org.expression, org.project)  # fmt: skip
    assert second["priority_id"] == org.high and second["status_id"] == org.not_started
    assert second["issuer_id"] == org.yossi and second["responsible_id"] == org.yossi
    assert second["enterer_id"] == org.alon  # the person who enters the series stays
    assert second["participants"] == [org.alon] and second["notes"] == ""
    assert second["description"] == "" and second["folder"] == "" and second["current_due"] is None
    assert {t.id for t in ctx.repo.all_tasks(TODAY)} == set(dlg.saved_ids)


def test_save_and_add_another_with_an_error_keeps_the_form(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "משימה כללית")
    dlg.save_more_button.click()  # no title
    assert dlg.message.text() == "שם המשימה הוא שדה חובה" and dlg.saved_ids == []
    assert dlg.combos["type_id"].currentText() == "משימה כללית"


def test_saved_message_goes_away_by_itself(ctx, org, qtbot, monkeypatch):
    monkeypatch.setattr(task_dialog, "SAVED_MS", 50)
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("t")
    dlg.save_more_button.click()
    assert dlg.message.text() == "המשימה נשמרה"
    qtbot.waitUntil(lambda: dlg.message.text() == "", timeout=2000)


def test_the_next_task_is_not_dirty_and_closing_does_not_ask(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    dlg.title.setText("t")
    dlg.save_more_button.click()
    dlg.cancel_button.click()  # the form holds only the kept context: no question
    assert dlg.result() == dlg.DialogCode.Accepted  # a task was saved, so the caller sees "saved"
    assert dialogs.calls == []


# ------------------------------------------------------------------------------------------------ closing


def test_cancel_of_an_untouched_form_closes_without_asking(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    with qtbot.waitSignal(dlg.rejected, timeout=1000):
        dlg.cancel_button.click()
    assert dlg.result() == dlg.DialogCode.Rejected and dialogs.calls == []


def test_cancel_of_a_changed_form_asks_first(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("שינוי")
    dialogs.expect("ask", False, True)
    with qtbot.assertNotEmitted(dlg.rejected):
        dlg.cancel_button.click()  # "keep editing"
    assert dlg.title.text() == "שינוי"
    with qtbot.waitSignal(dlg.rejected, timeout=1000):
        dlg.cancel_button.click()  # "discard"
    text = dialogs.texts("ask")[0]
    assert "שינויים שלא נשמרו" in text
    assert dialogs.calls[0][2] == {"yes": "סגירה ללא שמירה", "no": "המשך עריכה"}
    assert ctx.repo.all_tasks(TODAY) == []


def test_a_form_changed_back_is_not_dirty(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("שינוי")
    dlg.title.setText("")
    pick(dlg.combos["priority_id"], "גבוה")
    pick(dlg.combos["priority_id"], "ללא")
    with qtbot.waitSignal(dlg.rejected, timeout=1000):
        dlg.cancel_button.click()
    assert dialogs.calls == []


def test_every_kind_of_change_counts_as_dirty(ctx, org, qtbot, dialogs):
    changes = [
        lambda d: d.description.setPlainText("x"),
        lambda d: d.notes.setPlainText("x"),
        lambda d: d.folder.setText("x"),
        lambda d: pick(d.combos["responsible_id"], "דנה כהן"),
        lambda d: d.dates["start_date"].set_date_iso("2026-12-01"),
        lambda d: tick(d, "יוסי לוי"),
        lambda d: (d.steps.new_step.setText("x"), d.steps.add_button.click()),
        lambda d: pick(d.combos["status_id"], "בתהליך"),
    ]
    for change in changes:
        dlg = new_dialog(ctx, qtbot)
        change(dlg)
        dialogs.expect("ask", False)
        with qtbot.assertNotEmitted(dlg.rejected):
            dlg.reject()
    assert len(dialogs.texts("ask")) == len(changes)


def test_cancel_of_an_edit_without_changes_does_not_ask(ctx, org, qtbot, dialogs):
    task_id = ctx.repo.save_task(full_task(org), [org.alon], [{"title": "שלב", "done": True}])
    dlg = new_dialog(ctx, qtbot, task_id)
    with qtbot.waitSignal(dlg.rejected, timeout=1000):
        dlg.cancel_button.click()
    assert dialogs.calls == []


def test_escape_closes_like_cancel(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("x")
    dialogs.expect("ask", False, True)
    QTest.keyClick(dlg, Qt.Key.Key_Escape)
    assert dlg.title.text() == "x"
    with qtbot.waitSignal(dlg.rejected, timeout=1000):
        QTest.keyClick(dlg, Qt.Key.Key_Escape)


def test_closing_the_window_asks_like_cancel(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.show()
    dlg.title.setText("x")
    dialogs.expect("ask", False, True)
    dlg.close()
    assert dlg.isVisible()  # "keep editing": the window stays
    dlg.close()
    assert not dlg.isVisible()


# ------------------------------------------------------------------------------------------------ keyboard


def test_enter_in_single_line_fields_never_saves(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.show()
    dlg.title.setText("לא לשמור")
    for widget in (dlg.title, dlg.folder, dlg.participant_search, dlg.combos["type_id"], dlg.dates["current_due"].focusProxy()):
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QTest.keyClick(widget, key)
    assert dlg.saved_ids == [] and ctx.repo.all_tasks(TODAY) == []
    assert dlg.isVisible()
    dlg.hide()


def test_ctrl_enter_saves_from_any_field(ctx, org, qtbot):
    for field, key in (("title", Qt.Key.Key_Return), ("title", Qt.Key.Key_Enter), ("description", Qt.Key.Key_Return),
                       ("notes", Qt.Key.Key_Enter)):  # fmt: skip
        dlg = new_dialog(ctx, qtbot)
        dlg.title.setText(f"נשמר {field} {int(key)}")
        QTest.keyClick(getattr(dlg, field), key, Qt.KeyboardModifier.ControlModifier)
        assert dlg.result() == dlg.DialogCode.Accepted and len(dlg.saved_ids) == 1, field
        assert ctx.repo.get_task(dlg.saved_ids[0])["description"] == ""  # no newline typed by the shortcut


def test_enter_inside_the_description_types_a_newline_and_does_not_save(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("x")
    dlg.description.setPlainText("שורה")
    QTest.keyClick(dlg.description, Qt.Key.Key_Return)
    assert "\n" in dlg.description.toPlainText() and dlg.saved_ids == []


def test_tab_in_a_text_box_moves_the_focus(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert dlg.description.tabChangesFocus() and dlg.notes.tabChangesFocus()


def test_tab_order_follows_the_reading_order_of_the_right_to_left_form(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.show()
    qtbot.waitExposed(dlg)
    due = dlg.dates["current_due"].focusProxy()
    essentials = [dlg.title, dlg.combos["type_id"], dlg.combos["responsible_id"], due,
                  dlg.combos["priority_id"], dlg.combos["status_id"]]  # fmt: skip
    chain, widget = [dlg.title], dlg.title
    while True:  # follow the real focus chain, skipping widgets that cannot take the Tab key now
        widget = widget.nextInFocusChain()
        if widget is dlg.title:
            break
        takes_tab = widget.focusPolicy() & Qt.FocusPolicy.TabFocus and widget.focusProxy() is None
        if widget.isVisible() and widget.isEnabled() and takes_tab:
            chain.append(widget)
    position = [chain.index(w) for w in essentials]
    assert position == sorted(position)
    # the clear button of a date field comes right after the field
    assert type(chain[chain.index(due) + 1]).__name__ == "QToolButton"
    assert chain[chain.index(due) + 2] is dlg.combos["priority_id"]
    # geometry agrees: next widget is further left in the same row, or in a lower row
    centers = [w.mapTo(dlg, w.rect().center()) for w in essentials]
    for a, b in zip(centers, centers[1:], strict=False):
        assert b.y() > a.y() + 10 or (abs(b.y() - a.y()) <= 10 and b.x() < a.x())
    # inside the open tab: description, subject, project (the subtopic box is disabled without a subject)
    tab_order = [dlg.description, dlg.combos["subject_id"], dlg.combos["project_id"]]
    seen = [w for w in chain if w in tab_order]
    assert seen == tab_order
    dlg.hide()


def test_the_essentials_fit_without_scrolling(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.resize(dlg.minimumSizeHint().expandedTo(dlg.size()))
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.height() < 700 and dlg.sizeHint().height() < 700  # fits a 1366x768 screen with the taskbar
    essentials = [dlg.title, dlg.combos["type_id"], dlg.combos["responsible_id"], dlg.dates["current_due"],
                  dlg.combos["priority_id"], dlg.combos["status_id"], dlg.folder, dlg.browse_button,
                  dlg.open_button]  # fmt: skip
    tabs_top = dlg.tabs.mapTo(dlg, dlg.tabs.rect().topLeft()).y()
    for widget in essentials:
        rect = widget.rect()
        bottom = widget.mapTo(dlg, rect.bottomLeft()).y()
        assert widget.isVisible() and bottom <= tabs_top and rect.height() >= 28, widget
    assert dlg.save_button.isVisible()
    dlg.hide()


def test_the_window_has_the_standard_buttons_and_is_freely_resizable(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    flags = dlg.windowFlags()
    for wanted in (Qt.WindowType.WindowMinMaxButtonsHint, Qt.WindowType.WindowCloseButtonHint,
                   Qt.WindowType.WindowTitleHint, Qt.WindowType.WindowSystemMenuHint):  # fmt: skip
        assert flags & wanted, wanted
    assert not flags & Qt.WindowType.FramelessWindowHint
    assert dlg.maximumSize() == QSize(16777215, 16777215)  # never limited
    assert dlg.minimumSize().width() <= 800 and dlg.minimumSize().height() <= 600
    assert dlg.minimumSizeHint().expandedTo(dlg.minimumSize()) == dlg.minimumSize()  # the minimum is enough
    dlg.show()
    qtbot.waitExposed(dlg)
    for size in (dlg.minimumSize(), QSize(1366, 700), QSize(1920, 1000)):
        dlg.resize(size)
        qtbot.wait(20)
        assert dlg.size() == size
        assert dlg.tabs.width() > dlg.width() - 60  # the content follows the window
        assert dlg.save_button.isVisible() and dlg.save_button.geometry().bottom() <= dlg.height()
    dlg.showMaximized()
    assert dlg.isMaximized()
    dlg.showMinimized()
    assert dlg.isMinimized()
    dlg.hide()


def test_every_tab_fits_the_smallest_window_without_overlap(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    for index in range(dlg.tabs.count()):
        dlg.tabs.setCurrentIndex(index)
        qtbot.wait(10)
        page = dlg.tabs.currentWidget()
        for widget in page.findChildren(QWidget):
            if isinstance(widget, (QAbstractButton, QComboBox, QPlainTextEdit, QListWidget)) and widget.isVisible():
                inside = QRect(widget.mapTo(page, QPoint(0, 0)), widget.size())
                assert page.rect().contains(inside), (index, widget)  # not cut off by the window
                if isinstance(widget, (QPushButton, QComboBox)):
                    assert widget.height() >= 28, (index, widget)
    dlg.hide()


# ------------------------------------------------------------------------------------------------ folder


def test_the_folder_sits_at_the_top_under_the_status(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    status = dlg.combos["status_id"]
    status_bottom = status.mapTo(dlg, status.rect().bottomLeft()).y()
    tabs_top = dlg.tabs.mapTo(dlg, dlg.tabs.rect().topLeft()).y()
    row = [dlg.folder, dlg.document_button, dlg.browse_button, dlg.create_folder_button, dlg.open_button]
    for widget in row:
        assert widget.isVisible() and not dlg.tabs.isAncestorOf(widget)  # not inside a tab
        assert status_bottom < widget.mapTo(dlg, QPoint(0, 0)).y() < tabs_top
    caption = next(label for label in dlg.findChildren(QLabel) if label.buddy() is dlg.folder)
    assert caption.text() == "תיקייה או מסמך"
    lefts = [widget.mapTo(dlg, QPoint(0, 0)).x() for widget in row]  # right to left in this form
    assert lefts == sorted(lefts, reverse=True)
    assert dlg.folder.width() > 150  # the path field takes the free width
    notes_tab = dlg.tabs.widget(dlg.tabs.count() - 1)
    assert notes_tab.isAncestorOf(dlg.notes) and not notes_tab.isAncestorOf(dlg.folder)
    dlg.hide()


def test_folder_is_saved_as_typed_and_never_checked(ctx, org, qtbot, monkeypatch, dialogs):
    typed = "Z:\\no\\such\\folder\\תיקייה"
    touched = []
    for name in ("isdir", "exists", "isfile"):
        real = getattr(os.path, name)
        monkeypatch.setattr(os.path, name, lambda p, _real=real, _name=name: touched.append(p) or _real(p))
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("עם תיקייה")
    dlg.folder.setText(typed)
    dlg.save_button.click()
    assert ctx.repo.get_task(dlg.saved_ids[0])["folder"] == typed
    assert typed not in touched
    assert dialogs.calls == []


def test_folder_field_is_left_to_right_and_the_open_button_needs_a_path(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert dlg.folder.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert not dlg.open_button.isEnabled()
    dlg.folder.setText("   ")
    assert not dlg.open_button.isEnabled()
    dlg.folder.setText("C:\\x")
    assert dlg.open_button.isEnabled()


def test_browse_puts_the_chosen_folder_in_the_field(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dialogs.expect("pick_folder", "D:\\Data\\מחקר", None, "E:\\other")
    dlg.browse_button.click()
    assert dlg.folder.text() == "D:\\Data\\מחקר"
    dlg.browse_button.click()  # cancelled: unchanged
    assert dlg.folder.text() == "D:\\Data\\מחקר"
    dlg.browse_button.click()
    assert dlg.folder.text() == "E:\\other"
    starts = [kw.get("start", args[1] if len(args) > 1 else None) for n, args, kw in dialogs.calls]
    assert starts == [None, "D:\\Data\\מחקר", "D:\\Data\\מחקר"]  # the dialog starts in the current folder


def test_saving_without_a_folder_or_document_asks_and_can_save_without(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("בלי מסמכים")
    dialogs.expect("choose", 2)  # "אין מסמכים": not every task needs a folder
    dlg.save_button.click()
    [(name, args, kwargs)] = dialogs.calls
    assert name == "choose" and args[0] == "למשימה אין תיקייה או מסמך.\nהאם יש מסמכים למשימה?"
    assert args[1] == ["בחירת מסמך...", "יצירת תיקייה למשימה...", "אין מסמכים"]
    assert kwargs == {"default": 2}  # Enter means "no documents", it never creates anything
    assert dlg.result() == dlg.DialogCode.Accepted
    assert ctx.repo.get_task(dlg.saved_ids[0])["folder"] == ""


def test_the_question_can_link_a_document_and_then_saves(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("עם מסמך")
    document = "D:\\Data\\אלפא\\דוח סופי.docx"
    dialogs.expect("choose", 0)
    dialogs.expect("pick_open_file", document)
    dlg.save_button.click()
    assert [name for name, _, _ in dialogs.calls] == ["choose", "pick_open_file"]
    assert dialogs.calls[1][1][:2] == ("בחירת מסמך למשימה", "כל הקבצים (*.*)")
    assert dlg.folder.text() == document
    assert ctx.repo.get_task(dlg.saved_ids[0])["folder"] == document  # only the location is kept


def test_the_question_can_make_a_folder_for_the_task_and_then_saves(ctx, org, qtbot, dialogs, tmp_path):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText('בדיקה: "יציבות" / שלב 2?')
    dialogs.expect("choose", 1)
    dialogs.expect("pick_folder", str(tmp_path))
    dlg.save_button.click()
    made = tmp_path / "בדיקה יציבות שלב 2"  # the characters Windows forbids are gone
    assert made.is_dir() and list(made.iterdir()) == []
    assert dlg.folder.text() == str(made)
    assert ctx.repo.get_task(dlg.saved_ids[0])["folder"] == str(made)


def test_a_cancelled_picker_or_escape_keeps_the_dialog_open(ctx, org, qtbot, dialogs, tmp_path):
    dlg = new_dialog(ctx, qtbot)
    dlg.show()
    qtbot.waitExposed(dlg)
    dlg.title.setText("נשארים בחלון")
    dialogs.expect("choose", 0, 1, None)  # a document, a folder, then Esc
    dialogs.expect("pick_open_file", None)  # both pickers are cancelled
    dialogs.expect("pick_folder", None)
    for _ in range(3):
        dlg.save_button.click()
        assert dlg.isVisible() and dlg.saved_ids == [] and ctx.tasks() == []
    assert not (tmp_path / "נשארים בחלון").exists()  # nothing was made
    dlg.hide()


def test_there_is_no_question_with_a_location_or_without_a_title(ctx, org, qtbot, dialogs, folder_asked):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("עם תיקייה")
    dlg.folder.setText("C:\\Work")
    dlg.save_button.click()
    assert dlg.saved_ids and dialogs.calls == [] and folder_asked == []
    empty = new_dialog(ctx, qtbot)
    empty.save_button.click()  # no title: the title error comes first, nothing is asked
    assert empty.saved_ids == [] and folder_asked == [] and empty.message.text() == "שם המשימה הוא שדה חובה"


def test_a_whitespace_location_counts_as_none(ctx, org, qtbot, folder_asked):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("רווחים")
    dlg.folder.setText("   ")
    dlg.save_button.click()
    assert len(folder_asked) == 1
    assert ctx.repo.get_task(dlg.saved_ids[0])["folder"] == ""


def test_every_task_without_a_location_is_asked_about(ctx, org, qtbot, folder_asked):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("הראשונה")
    dlg.save_more_button.click()
    dlg.title.setText("השנייה")
    dlg.save_more_button.click()
    assert len(folder_asked) == 2 and len(dlg.saved_ids) == 2
    task_id = ctx.repo.save_task({"title": "ישנה"}, [], [])
    edit = new_dialog(ctx, qtbot, task_id)  # editing a task that has none asks too
    edit.save_button.click()
    assert len(folder_asked) == 3


def test_the_document_button_puts_the_chosen_document_in_the_field(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dialogs.expect("pick_open_file", "E:\\Docs\\חוזה.pdf", None)
    dlg.document_button.click()
    assert dlg.folder.text() == "E:\\Docs\\חוזה.pdf"
    dlg.document_button.click()  # cancelled: unchanged
    assert dlg.folder.text() == "E:\\Docs\\חוזה.pdf"
    assert dialogs.calls[1][1][2] == "E:\\Docs\\חוזה.pdf"  # the picker starts at the current location


def test_the_new_folder_button_needs_a_title_and_reports_a_failure(ctx, org, qtbot, dialogs, tmp_path, monkeypatch):
    dlg = new_dialog(ctx, qtbot)
    dlg.create_folder_button.click()  # no title yet: nothing to name the folder after
    assert dlg.message.text() == "יש לתת שם למשימה לפני יצירת תיקייה שלה" and dlg.folder.text() == ""
    dlg.title.setText("???")  # only forbidden characters: still no name
    dlg.create_folder_button.click()
    assert dlg.folder.text() == "" and dialogs.calls == []
    dlg.title.setText("משימה")
    dialogs.expect("pick_folder", str(tmp_path / "אין כזו" / "בכלל"))  # a folder the system refuses to use
    dialogs.expect("error")
    monkeypatch.setattr(task_dialog.os, "makedirs", lambda *a, **k: (_ for _ in ()).throw(PermissionError("denied")))
    dlg.create_folder_button.click()
    assert dlg.folder.text() == ""
    assert dialogs.texts("error")[0].startswith("לא ניתן ליצור את התיקייה")


def test_an_existing_folder_of_that_name_is_linked_not_touched(ctx, org, qtbot, dialogs, tmp_path):
    existing = tmp_path / "משימה"
    existing.mkdir()
    (existing / "קובץ.txt").write_text("x", encoding="utf-8")
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("משימה")
    dialogs.expect("pick_folder", str(tmp_path))
    dlg.create_folder_button.click()
    assert dlg.folder.text() == str(existing)
    assert [f.name for f in existing.iterdir()] == ["קובץ.txt"]


def test_open_folder_button_uses_the_explorer_helper(ctx, org, qtbot, monkeypatch):
    calls = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: calls.append((parent, path)))
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText("  C:\\Work\\אלפא  ")
    dlg.open_button.click()
    assert calls == [(dlg, "C:\\Work\\אלפא")]


# ------------------------------------------------------------------------------------------------ text


def test_no_stray_latin_letters_in_the_dialog(ctx, org, qtbot):
    for task_id in (None, ctx.repo.save_task({"title": "t"}, [], [])):
        dlg = new_dialog(ctx, qtbot, task_id)
        texts = [dlg.windowTitle(), dlg.message.text(), dlg.copy_steps.text(), dlg.steps.progress_label.text()]
        texts += [re.sub(r"<[^>]+>", "", label.text()) for label in dlg.findChildren(QLabel)]
        texts += [button.text() for button in dlg.findChildren(QAbstractButton)]
        texts += [edit.placeholderText() for edit in dlg.findChildren(QLineEdit)]
        texts += [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
        assert [t for t in texts if re.search("[A-Za-z]", t)] == []


def test_the_title_field_is_marked_as_required(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    labels = [label.text() for label in dlg.findChildren(QLabel)]
    assert any("שם המשימה" in text and "*" in text for text in labels)
    assert dlg.title.accessibleName() == "שם המשימה"


def test_dialog_works_on_the_demo_workspace(demo_ctx, qtbot):
    demo_ctx.set_today(TODAY)
    dlg = TaskDialog(demo_ctx)
    qtbot.addWidget(dlg)
    assert len(offered(dlg.combos["responsible_id"])) > 10
    dlg.title.setText("בדיקה על נתוני הדגמה")
    dlg.save_button.click()
    assert dlg.saved_ids
    some = next(r for r in demo_ctx.tasks() if r.steps_total and r.folder)
    edit = TaskDialog(demo_ctx, some.id)
    qtbot.addWidget(edit)
    assert edit.title.text() == some.title and edit.folder.text() == some.folder
    assert len(step_texts(edit)) == some.steps_total
