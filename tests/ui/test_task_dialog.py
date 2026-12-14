"""TaskDialog: every field, the fields that fill themselves in, steps, save-and-add-another, validation,
keyboard and closing. Real repository on a synthetic workspace; message boxes are patched (see conftest)."""

from __future__ import annotations

import os
import re
from datetime import date
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QIcon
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

from manager_ist.ui import steps_editor, task_dialog, widgets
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


def step_dict(title: str, **fields) -> dict:
    """A step as StepsEditor.steps() gives it: a plain step with nothing but what `fields` sets."""
    return {"title": title, "done": False, "documents": [], "kind": "step", "ref": "", "due_date": None,
            "done_date": None, **fields}  # fmt: skip


def tick_step(dlg, row: int, done: bool = True) -> None:
    dlg.steps.list.item(row).setCheckState(Qt.CheckState.Checked if done else Qt.CheckState.Unchecked)


def start_step(editor, title: str) -> None:
    """Presses "+ שלב" and types `title` into the new row that opens (the typing is not ended)."""
    editor.add_button.click()
    field = editor.list.indexWidget(editor.list.currentIndex())
    assert isinstance(field, QLineEdit), "the new step is not open for typing"
    field.setText(title)


def type_step(editor, title: str) -> None:
    """A new step typed in full (the typing ended as a click elsewhere ends it)."""
    start_step(editor, title)
    editor.commit_edit()


def trigger(menu, text: str) -> None:
    """Chooses `text` in a menu of the right mouse button, as a click on it does."""
    action = next(action for action in menu.actions() if action.text() == text)
    assert action.isEnabled(), text
    action.trigger()


def progress(dlg) -> str:
    """The progress of the steps as the tooltip of the "· 3/5" after the heading spells it out."""
    return dlg.steps.progress_label.toolTip()


def new_dialog(ctx, qtbot, task_id=None) -> TaskDialog:
    ctx.set_today(TODAY)
    dlg = TaskDialog(ctx, task_id)
    qtbot.addWidget(dlg)
    return dlg


def row_of(ctx, task_id: int):
    return next(r for r in ctx.tasks() if r.id == task_id)


@pytest.fixture
def org(ctx) -> SimpleNamespace:
    """People (one archived), subjects with subtopics."""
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
    types = {t["name"]: t["id"] for t in r.list_items("task_type")}
    o.experiments, o.general = types["ניהול ניסויים"], types["משימה כללית"]
    statuses = {s["kind"]: s["id"] for s in r.list_items("status") if not s["recurring"]}
    o.not_started, o.in_progress, o.done = statuses["not_started"], statuses["in_progress"], statuses["done"]
    o.high = next(p["id"] for p in r.list_items("priority") if p["name"] == "גבוה")
    return o


def full_task(o) -> dict:
    """A task with every field set, as the repository stores it."""
    return {
        "title": "בדיקת יציבות", "description": "תיאור\nבשתי שורות",
        "folder": "D:\\Projects\\אלפא", "type_id": o.experiments, "subject_id": o.subject,
        "subtopic_id": o.purify, "issuer_id": o.yossi, "enterer_id": o.alon,
        "responsible_id": o.dana,
        "priority_id": o.high, "status_id": o.in_progress,
        "start_date": "2026-11-05", "original_due": "2026-12-01", "current_due": "2026-12-20",
    }  # fmt: skip


# ------------------------------------------------------------------------------------------------ creating


def test_new_task_dialog_starts_with_the_defaults(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert dlg.windowTitle() == "הוספת משימה"
    assert dlg.title.text() == ""
    assert dlg.combos["status_id"].currentText() == "טרם החל"  # the first active status of kind not_started
    assert not dlg.dates["completed_date"].isEnabled()
    assert not dlg.save_more_button.isHidden()
    assert dlg.message.text() == ""
    assert dlg.steps.list.count() == 0
    assert dlg.isModal()


def stored_hidden(ctx, task_id: int) -> tuple:
    row = ctx.repo.conn.execute("SELECT notes, project_id, received_date FROM task WHERE id = ?", (task_id,)).fetchone()
    return tuple(row)


def test_a_new_task_has_no_notes_no_project_and_no_received_date(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)  # the test clock says 10.12.2026: a received date is not filled in with it any more
    for gone in ("notes", "received_date", "project"):
        assert not hasattr(dlg, gone), gone
    assert "project_id" not in dlg.combos and "received_date" not in dlg.dates
    dlg.title.setText("משימה חדשה")
    dlg.save_button.click()
    assert stored_hidden(ctx, dlg.saved_ids[0]) == ("", None, None)


def test_an_edit_keeps_what_is_stored_in_the_columns_the_form_does_not_have(ctx, org, qtbot):
    """Notes, project and received date are not on the form any more (P1) and no workspace loses them by an edit."""
    task_id = ctx.repo.save_task(full_task(org), [org.alon], [])
    with ctx.repo.conn:
        ctx.repo.conn.execute(
            "UPDATE task SET notes = ?, received_date = ? WHERE id = ?", ("הערה ישנה\nבשתי שורות", "2026-11-01", task_id)
        )
        project = ctx.repo.conn.execute("INSERT INTO project(name, sort) VALUES ('פרויקט ישן', 1)").lastrowid
        ctx.repo.conn.execute("UPDATE task SET project_id = ? WHERE id = ?", (project, task_id))
    before = stored_hidden(ctx, task_id)
    assert before == ("הערה ישנה\nבשתי שורות", project, "2026-11-01")
    dlg = new_dialog(ctx, qtbot, task_id)
    dlg.title.setText("שם חדש")
    pick(dlg.combos["status_id"], "הושלם")
    dlg.folder.setText("")
    dlg.save_button.click()
    assert ctx.repo.get_task(task_id)["title"] == "שם חדש"
    assert stored_hidden(ctx, task_id) == before
    second = new_dialog(ctx, qtbot, task_id)  # and again, with the steps replaced
    second.steps.add_button.click()
    second.steps.list.indexWidget(second.steps.list.currentIndex()).setText("שלב")
    second.steps.commit_edit()
    second.save_button.click()
    assert stored_hidden(ctx, task_id) == before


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
    assert all(task[k] is None for k in ("type_id", "responsible_id", "issuer_id", "enterer_id", "priority_id"))
    assert len(ctx.repo.all_tasks(TODAY)) == 1


def test_create_with_everything(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("בדיקת יציבות")
    dlg.description.setPlainText("תיאור\nבשתי שורות")
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    pick(dlg.combos["subject_id"], "חלבונים")
    pick(dlg.combos["subtopic_id"], "טיהור")
    pick(dlg.combos["issuer_id"], "יוסי לוי")
    pick(dlg.combos["enterer_id"], "אלון נחום")
    pick(dlg.combos["responsible_id"], "דנה כהן")
    tick(dlg, "אלון נחום")
    pick(dlg.combos["priority_id"], "גבוה")
    pick(dlg.combos["status_id"], "בתהליך")
    for field, value in (("start_date", "2026-11-05"), ("current_due", "2026-12-20")):
        dlg.dates[field].set_date_iso(value)
    tick_step(dlg, 0)
    tick_step(dlg, 1)
    dlg.folder.setText("D:\\Projects\\אלפא")
    dlg.save_button.click()

    [task_id] = dlg.saved_ids
    task = ctx.repo.get_task(task_id)
    assert (task["title"], task["description"]) == ("בדיקת יציבות", "תיאור\nבשתי שורות")
    assert (task["type_id"], task["subject_id"], task["subtopic_id"]) == (org.experiments, org.subject, org.purify)
    assert (task["issuer_id"], task["responsible_id"], task["participants"]) == (org.yossi, org.dana, [org.alon])
    assert task["enterer_id"] == org.alon
    assert (task["priority_id"], task["status_id"]) == (org.high, org.in_progress)
    assert (task["start_date"], task["current_due"]) == ("2026-11-05", "2026-12-20")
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
    assert dlg.save_more_button.isHidden()

    # the form shows what is stored
    assert dlg.title.text() == "בדיקת יציבות"
    assert dlg.description.toPlainText() == "תיאור\nבשתי שורות"
    assert dlg.folder.text() == "D:\\Projects\\אלפא"
    shown = {field: combo.currentData() for field, combo in dlg.combos.items()}
    stored = ctx.repo.get_task(task_id)
    assert shown == {field: stored[field] for field in shown}
    assert {field: edit.date_iso() for field, edit in dlg.dates.items()} == {
        "start_date": "2026-11-05", "original_due": "2026-12-01",
        "current_due": "2026-12-20", "completed_date": None}  # fmt: skip
    assert people_items(dlg)["אלון נחום"].checkState() == Qt.CheckState.Checked
    assert step_texts(dlg) == ["שלב א", "שלב ב"]
    assert not dlg.dates["completed_date"].isEnabled()
    assert dlg.due_note.text() == "מועד יעד מקורי: " + widgets.ltr("01/12/2026")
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
    pick(dlg.combos["issuer_id"], "ללא")
    pick(dlg.combos["enterer_id"], "דנה כהן")  # was אלון נחום
    pick(dlg.combos["responsible_id"], "אלון נחום")  # was a participant: leaves the participant list
    pick(dlg.combos["priority_id"], "ללא")
    pick(dlg.combos["status_id"], "הושלם")
    dlg.dates["current_due"].set_date_iso("2026-12-31")
    dlg.dates["start_date"].set_date_iso(None)
    dlg.folder.setText("")
    dlg.save_button.click()

    task = ctx.repo.get_task(task_id)
    assert task["title"] == "כותרת חדשה" and task["description"] == "תיאור חדש"
    assert (task["type_id"], task["subject_id"], task["subtopic_id"]) == (org.general, org.subject2, org.media)
    assert (task["issuer_id"], task["priority_id"]) == (None, None)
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
            "subject_id": org.subject}  # fmt: skip
    task_id = r.save_task(task, [org.michal], [])
    r.set_person_archived(org.michal, True)
    r.set_archived("subject", org.subject, True)
    r.set_archived("task_type", org.general, True)
    edit = new_dialog(ctx, qtbot, task_id)
    assert edit.combos["issuer_id"].currentText() == "מיכל אברהם" + ARCHIVED
    assert edit.combos["enterer_id"].currentText() == "מיכל אברהם" + ARCHIVED
    assert edit.combos["subject_id"].currentText() == "חלבונים" + ARCHIVED
    assert edit.combos["type_id"].currentText() == "משימה כללית" + ARCHIVED
    assert people_items(edit)["מיכל אברהם" + ARCHIVED].checkState() == Qt.CheckState.Checked
    assert "חלבונים" + ARCHIVED not in offered(new_dialog(ctx, qtbot).combos["subject_id"])
    assert "חלבונים" not in offered(new_dialog(ctx, qtbot).combos["subject_id"])
    edit.save_button.click()  # the archived items stay on the task
    task = r.get_task(task_id)
    assert (task["issuer_id"], task["subject_id"], task["type_id"]) == (org.michal, org.subject, org.general)
    assert task["enterer_id"] == org.michal and task["participants"] == [org.michal]


def test_choosing_the_responsible_person_fills_in_nothing_else(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    pick(dlg.combos["priority_id"], "גבוה")
    before = {field: combo.currentData() for field, combo in dlg.combos.items() if field != "responsible_id"}
    for name in ("דנה כהן", "אלון נחום", "ללא"):
        pick(dlg.combos["responsible_id"], name)
        assert {f: c.currentData() for f, c in dlg.combos.items() if f != "responsible_id"} == before


def test_the_task_form_has_no_branch_department_or_group(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert set(dlg.combos) == {
        "type_id", "subject_id", "subtopic_id", "issuer_id", "enterer_id", "responsible_id",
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
    assert [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())] == ["תיאור", "אחריות", "תאריכים", "עדכונים"]
    dlg.tabs.setCurrentIndex(1)
    qtbot.wait(10)
    page = dlg.tabs.currentWidget()
    top_to_bottom = [dlg.combos["issuer_id"], dlg.combos["enterer_id"], dlg.participant_search, dlg.participants]
    assert all(page.isAncestorOf(widget) and widget.isVisible() for widget in top_to_bottom)
    tops = [widget.mapTo(page, QPoint(0, 0)).y() for widget in top_to_bottom]
    assert tops[0] < tops[1] < tops[2]
    labels = [label.text() for label in page.findChildren(QLabel)]
    assert labels == ["נותן המשימה", "מזין המשימה", "משתתפים נוספים"]
    for plus in (dlg.add_issuer_button, dlg.add_enterer_button, dlg.add_participant_button):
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
              dlg.participant_search, dlg.add_participant_button, dlg.participants]  # fmt: skip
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
    pick(dlg.combos["subject_id"], "חלבונים")
    ctx.repo.set_archived("subject", org.subject, True)  # archived while the dialog is open
    dlg.save_button.click()
    assert dlg.message.text() == "לא ניתן לבחור פריט שהועבר לארכיון"
    assert dlg.saved_ids == [] and ctx.repo.all_tasks(TODAY) == []
    pick(dlg.combos["subject_id"], "ללא")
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


def test_steps_are_copied_from_the_type_edited_reordered_and_completed(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    assert step_texts(dlg) == []
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert step_texts(dlg) == ctx.repo.type_steps(org.experiments) and len(step_texts(dlg)) == 6
    assert dlg.steps.progress_label.text() == "\u200f· 0/6" and progress(dlg) == "הושלמו 0 מתוך 6 (0%)"
    dialogs.expect("ask", True)
    trigger(dlg.steps.steps_menu(dlg.steps.list.item(2)), "הסרת השלב")  # "הכנות" is not needed: 5 steps left
    assert dialogs.texts("ask") == ['להסיר מהמשימה את השלב "הכנות"?']
    assert "הכנות" not in step_texts(dlg) and len(step_texts(dlg)) == 5
    for row in (0, 1, 2):
        tick_step(dlg, row)
    assert dlg.steps.progress_label.text() == "\u200f· 3/5" and progress(dlg) == "הושלמו 3 מתוך 5 (60%)"
    dlg.steps.list.item(2).setText("ביצוע הניסוי הראשון")  # inline edit of a step that is done
    type_step(dlg.steps, "שלב נוסף")
    assert progress(dlg) == "הושלמו 3 מתוך 6 (50%)"
    trigger(dlg.steps.steps_menu(dlg.steps.list.item(5)), "הזזה למעלה")
    trigger(dlg.steps.steps_menu(dlg.steps.list.item(4)), "הזזה למעלה")
    assert step_texts(dlg)[3] == "שלב נוסף" and step_texts(dlg)[5] == "סיכום ותיעוד"
    trigger(dlg.steps.steps_menu(dlg.steps.list.item(3)), "הזזה למטה")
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
    assert dlg.steps.hint.text() == "אין שלבים: ההתקדמות נקבעת לפי הסטטוס (0%)" and not dlg.steps.hint.isHidden()
    assert dlg.steps.progress_label.text() == "" and progress(dlg) == ""
    pick(dlg.combos["status_id"], "הושלם")
    assert dlg.steps.hint.text() == "אין שלבים: ההתקדמות נקבעת לפי הסטטוס (100%)"
    add_steps(dlg, "שלב")
    assert dlg.steps.hint.isHidden() and progress(dlg) == "הושלמו 0 מתוך 1 (0%)"


def test_default_steps_follow_the_type_while_the_list_is_untouched(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert len(step_texts(dlg)) == 6
    pick(dlg.combos["type_id"], "משימה כללית")  # a type without default steps
    assert step_texts(dlg) == []
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert len(step_texts(dlg)) == 6 and not dlg.steps.touched


def test_default_steps_are_not_copied_once_the_user_changed_the_list(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    type_step(dlg.steps, "שלב שלי")
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert step_texts(dlg) == ["שלב שלי"]
    pick(dlg.combos["type_id"], "משימה כללית")
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert step_texts(dlg) == ["שלב שלי"]


def test_ticking_a_copied_step_counts_as_touching_the_list(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    tick_step(dlg, 0)
    pick(dlg.combos["type_id"], "משימה כללית")
    assert len(step_texts(dlg)) == 6 and dlg.steps.steps()[0]["done"]


def test_editing_a_task_never_changes_its_steps_until_asked_in_the_menu(ctx, org, qtbot):
    task_id = ctx.repo.save_task({"title": "t", "type_id": org.general}, [], [{"title": "שלב א", "done": True}])
    dlg = new_dialog(ctx, qtbot, task_id)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert step_texts(dlg) == ["שלב א"]
    trigger(dlg.steps.steps_menu(dlg.steps.list.item(0)), "העתק שלבי ברירת מחדל של סוג המשימה")  # adds what is missing
    assert step_texts(dlg) == ["שלב א", *ctx.repo.type_steps(org.experiments)]
    dlg.steps.copy_action.trigger()  # nothing new to add the second time
    assert len(step_texts(dlg)) == 7
    dlg.save_button.click()
    assert [s["title"] for s in ctx.repo.get_task(task_id)["steps"]][:2] == ["שלב א", "הגדרת מטרת הניסוי"]
    assert ctx.repo.get_task(task_id)["steps"][0]["done"] is True


def test_copying_the_default_steps_explains_when_it_cannot_work(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dialogs.expect("say", None, None)
    dlg.steps.copy_action.trigger()  # no type chosen
    pick(dlg.combos["type_id"], "משימה כללית")
    trigger(dlg.steps.steps_menu(None), "העתק שלבי ברירת מחדל של סוג המשימה")  # no default steps; an empty list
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


def test_the_menu_of_a_step_moves_it_only_where_it_can_go(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    editor = dlg.steps

    def offered_in(row: int) -> dict[str, bool]:
        return {a.text(): a.isEnabled() for a in editor.steps_menu(editor.list.item(row)).actions() if a.text()}

    for title in ("א", "ב", "ג"):
        type_step(editor, title)
    first = offered_in(0)
    assert first == {"שינוי שם": True, "הזזה למעלה": False, "הזזה למטה": True, "הסרת השלב": True,
                     "העתק שלבי ברירת מחדל של סוג המשימה": True}  # fmt: skip
    last = offered_in(2)
    assert last["הזזה למעלה"] and not last["הזזה למטה"] and editor.list.currentRow() == 2  # the row of the menu
    type_step(editor, "   ")  # a name of blanks adds nothing
    assert step_texts(dlg) == ["א", "ב", "ג"] and editor.list.currentRow() == 2


def test_a_new_step_left_empty_goes_away_and_is_not_a_change(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    editor = dlg.steps
    type_step(editor, "א")
    editor.touched = False
    with qtbot.assertNotEmitted(editor.changed):
        editor.add_button.click()
        assert step_texts(dlg) == ["א", ""] and editor.area_title.text() == "מסמכים · שלב חדש"  # open for typing
        field = editor.list.indexWidget(editor.list.currentIndex())
        QTest.keyClick(field, Qt.Key.Key_Escape)  # nothing typed: Escape
        qtbot.waitUntil(lambda: step_texts(dlg) == ["א"])
    assert not editor.touched and progress(dlg) == "הושלמו 0 מתוך 1 (0%)"


def test_enter_ends_the_typing_of_a_new_step_and_does_not_save(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("x")
    start_step(dlg.steps, "שלב מהמקלדת")
    QTest.keyClick(dlg.steps.list.indexWidget(dlg.steps.list.currentIndex()), Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: dlg.steps.list.indexWidget(dlg.steps.list.currentIndex()) is None)
    assert step_texts(dlg) == ["שלב מהמקלדת"] and dlg.steps.touched
    assert dlg.saved_ids == [] and ctx.repo.all_tasks(TODAY) == []
    type_step(dlg.steps, "שלב שני")
    assert step_texts(dlg) == ["שלב מהמקלדת", "שלב שני"]  # a new step goes after the last one


def test_a_step_emptied_by_the_user_is_ignored(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    for title in ("א", "ב"):
        type_step(dlg.steps, title)
    dlg.steps.list.item(0).setText("   ")
    assert dlg.steps.steps() == [step_dict("ב")]
    assert progress(dlg) == "הושלמו 0 מתוך 1 (0%)"
    dlg.title.setText("x")
    dlg.save_button.click()
    assert [s["title"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]] == ["ב"]


# ------------------------------------------------------------------------------------------------ step documents


def document_texts(dlg) -> list[str]:
    """The stored paths of the documents listed for the selected step."""
    items = (dlg.steps.documents.item(i) for i in range(dlg.steps.documents.count()))
    return [item.data(steps_editor.LOCATION) for item in items]


def has_ink(icon) -> bool:
    """True when the icon draws something (a blank icon is fully transparent)."""
    image = icon.pixmap(QSize(24, 24)).toImage()
    return any(image.pixelColor(x, y).alpha() for x in range(image.width()) for y in range(image.height()))


def ink_colours(icon, mode=QIcon.Mode.Normal) -> set[str]:
    image = icon.pixmap(QSize(24, 24), mode).toImage()
    pixels = (image.pixelColor(x, y) for x in range(image.width()) for y in range(image.height()))
    return {colour.name() for colour in pixels if colour.alpha() == 255}


def link_documents(dlg, dialogs, *paths: str) -> None:
    """Chooses "הוספה" > "מסמכים…" for the selected step; the picker answers with `paths`."""
    dialogs.expect("pick_open_files", list(paths))
    dlg.steps.add_documents_action.trigger()


def add_steps(dlg, *titles: str) -> None:
    for title in titles:
        type_step(dlg.steps, title)


def test_the_steps_and_their_documents_stay_visible_on_every_tab(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "שלב")  # the selected step shows its documents under the list
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    editor = dlg.steps
    assert "שלבי ביצוע" not in [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]  # no tab of their own
    for index in range(dlg.tabs.count()):
        dlg.tabs.setCurrentIndex(index)
        qtbot.wait(10)
        for widget in (editor, editor.add_button, editor.list, editor.documents, editor.area_title,
                       editor.add_document_button, editor.progress_label):  # fmt: skip
            inside = QRect(widget.mapTo(dlg, QPoint(0, 0)), widget.size())
            assert widget.isVisible() and not dlg.tabs.isAncestorOf(widget), (index, widget)
            assert dlg.rect().contains(inside) and inside.width() >= 24 and inside.height() >= 16, (index, widget)
    form_left = dlg.tabs.mapTo(dlg, QPoint(0, 0)).x()
    assert editor.mapTo(dlg, QPoint(0, 0)).x() + editor.width() < form_left  # the steps are the left-hand column
    assert editor.width() > 330 and dlg.tabs.width() > editor.width()  # in this right-to-left window
    dlg.hide()


def test_the_steps_column_fits_the_smallest_window_without_overlap(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    dlg.steps.list.setCurrentRow(0)  # its documents show under the list
    dlg.steps.add_documents([r"D:\Projects\אלפא\פרוטוקול ניסוי\גרסה אחרונה.docx" * 4])  # long: shortened, not wider
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    kinds = (QAbstractButton, QComboBox, QLineEdit, QListWidget, QPlainTextEdit)
    shown = [w for w in dlg.findChildren(QWidget) if isinstance(w, kinds) and w.isVisible()]
    shown = [w for w in shown if not any(w.parent() is not dlg and o is w.parent() for o in shown)]  # no inner parts
    rects = [QRect(w.mapTo(dlg, QPoint(0, 0)), w.size()) for w in shown]
    assert len(shown) >= 20  # the form (with its two folder buttons) and the steps column
    for widget, rect in zip(shown, rects, strict=True):
        assert dlg.rect().contains(rect), widget  # not cut off by the window
        if isinstance(widget, QPushButton):
            assert widget.height() >= 28, widget
    for i, first in enumerate(rects):
        for j, second in enumerate(rects[i + 1 :], i + 1):
            related = shown[i].isAncestorOf(shown[j]) or shown[j].isAncestorOf(shown[i])
            assert related or not first.intersects(second), (shown[i], shown[j])
    row = dlg.steps.list.viewport().height() // task_dialog.ROW_HEIGHT
    assert row >= 4 and dlg.steps.documents.viewport().height() // task_dialog.ROW_HEIGHT >= 2  # usable lists
    assert dlg.minimumSizeHint().expandedTo(dlg.minimumSize()) == dlg.minimumSize()
    dlg.hide()


def test_a_step_keeps_its_own_documents_and_the_panel_follows_the_selection(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    editor = dlg.steps
    assert editor.list.currentRow() == -1 and editor.area.isHidden()  # nothing selected: no documents shown
    editor.list.setCurrentRow(0)
    assert not editor.area.isHidden() and document_texts(dlg) == []
    first, second = r"D:\Data\פרוטוקול.docx", r"\\server\share\נתונים.xlsx"
    link_documents(dlg, dialogs, first, second)
    assert document_texts(dlg) == [first, second]
    assert dialogs.calls[0][1] == ("בחירת מסמכים לשלב", "כל הקבצים (*.*)", None)  # nothing linked yet: no start
    assert editor.documents.currentRow() == 1  # the one added last is selected
    editor.list.setCurrentRow(1)
    assert document_texts(dlg) == []  # another step has its own list
    link_documents(dlg, dialogs, r"E:\other\x.pdf")
    editor.list.setCurrentRow(0)
    assert document_texts(dlg) == [first, second]
    link_documents(dlg, dialogs, r"D:\Data\שלישי.docx")
    assert dialogs.calls[-1][1][2] == "\\\\server\\share\\"  # the picker starts where the last document is
    assert [has_ink(editor.list.item(i).icon()) for i in range(4)] == [True, True, False, False]  # marked
    assert all(not editor.list.item(i).icon().isNull() for i in range(4))  # a blank one keeps the titles aligned
    marker = editor.list.item(0).icon()
    assert ink_colours(marker, QIcon.Mode.Selected) == ink_colours(marker)  # not washed out on the selected row
    assert editor.list.item(0).toolTip() == "מסמכים ותיקיות בשלב: 3" and editor.list.item(2).toolTip() == ""
    assert editor.documents.item(0).toolTip() == widgets.path_text(first)  # the whole path, however long
    assert editor.documents.textElideMode() == Qt.TextElideMode.ElideMiddle  # a long path is shortened, not cut off
    assert editor.documents.layoutDirection() == Qt.LayoutDirection.LeftToRight


def test_a_folder_can_be_linked_to_a_step(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "שלב")
    dialogs.expect("pick_folder", r"D:\Data\תיקיית שלב", None, r"D:\Data\אחרת")
    dlg.steps.add_folder_action.trigger()
    assert document_texts(dlg) == [r"D:\Data\תיקיית שלב"]
    dlg.steps.add_folder_action.trigger()  # cancelled: nothing changes
    assert document_texts(dlg) == [r"D:\Data\תיקיית שלב"]
    dlg.steps.add_folder_action.trigger()
    assert document_texts(dlg) == [r"D:\Data\תיקיית שלב", r"D:\Data\אחרת"]
    assert [args for _name, args, _kw in dialogs.calls] == [
        ("בחירת תיקייה לשלב", None), ("בחירת תיקייה לשלב", "D:\\Data"), ("בחירת תיקייה לשלב", "D:\\Data")]  # fmt: skip


def test_a_location_is_linked_to_a_step_once(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "שלב")
    link_documents(dlg, dialogs, r"D:\a\b.docx")
    link_documents(dlg, dialogs, r"d:\A\B.DOCX", r"  D:\a\c.docx  ", "   ")  # the same file in other letters, a blank
    assert document_texts(dlg) == [r"D:\a\b.docx", r"D:\a\c.docx"]
    with qtbot.assertNotEmitted(dlg.steps.changed):
        link_documents(dlg, dialogs, r"D:\a\b.docx")  # nothing new: not a change
        link_documents(dlg, dialogs)  # the picker was cancelled
    assert document_texts(dlg) == [r"D:\a\b.docx", r"D:\a\c.docx"]


def test_without_a_selected_step_nothing_can_be_linked(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    editor = dlg.steps
    assert editor.list.count() == 0 and editor.area.isHidden() and not editor.hint.isHidden()
    editor.add_documents([r"D:\a.docx"])  # nothing happens
    assert editor.steps() == [] and not editor.touched
    add_steps(dlg, "א")
    assert not editor.area.isHidden() and editor.area_title.text() == "מסמכים · א" and editor.hint.isHidden()
    assert editor.documents.count() == 0
    editor.add_documents([r"D:\a.docx"])
    assert document_texts(dlg) == [r"D:\a.docx"]
    editor.list.setCurrentRow(-1)  # steps, but none selected
    assert editor.area.isHidden() and document_texts(dlg) == []
    editor.add_documents([r"D:\b.docx"])  # nothing happens
    assert editor.steps()[0]["documents"] == [r"D:\a.docx"]


def test_open_shows_the_folder_of_the_selected_document_and_never_the_file(ctx, org, qtbot, dialogs, monkeypatch):
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    monkeypatch.setattr(os, "startfile", lambda *a, **k: pytest.fail("a linked document is never opened"))
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "שלב")
    link_documents(dlg, dialogs, r"D:\a\one.docx", r"\\server\share\two")
    trigger(dlg.steps.documents_menu(dlg.steps.documents.item(0)), "פתיחת התיקייה")
    assert opened == [r"D:\a\one.docx"]  # the same function as the task's own "פתיחה": it opens a folder
    dlg.steps.documents.itemDoubleClicked.emit(dlg.steps.documents.item(1))
    assert opened == [r"D:\a\one.docx", r"\\server\share\two"]  # double click = open


def test_removing_a_document_unlinks_it_and_leaves_the_file(ctx, org, qtbot, dialogs, tmp_path):
    real = tmp_path / "דוח.docx"
    real.write_text("תוכן", encoding="utf-8")
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "שלב")
    link_documents(dlg, dialogs, str(real), r"D:\other.docx")
    dialogs.expect("ask", False, True, True)
    trigger(dlg.steps.documents_menu(dlg.steps.documents.item(0)), "הסרה מהשלב")  # "ביטול": nothing changes
    assert document_texts(dlg) == [str(real), r"D:\other.docx"]
    trigger(dlg.steps.documents_menu(dlg.steps.documents.item(0)), "הסרה מהשלב")
    assert document_texts(dlg) == [r"D:\other.docx"] and dlg.steps.documents.currentRow() == 0
    assert real.read_text(encoding="utf-8") == "תוכן"  # only the link is gone
    question = dialogs.texts("ask")[0]
    assert question == f"להסיר את הקישור אל {widgets.ltr('דוח.docx')}?\nהקובץ או התיקייה עצמם לא נמחקים."
    assert dialogs.calls[-1][2] == {"yes": "הסרה", "no": "ביטול"}
    QTest.keyClick(dlg.steps.documents, Qt.Key.Key_Delete)  # the Delete key asks too
    item = dlg.steps.list.item(0)
    assert document_texts(dlg) == [] and not has_ink(item.icon()) and item.toolTip() == ""  # the mark goes too
    assert len(dialogs.texts("ask")) == 3 and dlg.steps.documents.count() == 0


def test_the_documents_of_steps_are_never_looked_up(ctx, org, qtbot, dialogs, monkeypatch):
    """A path may lie on a share that is not there: nothing may touch it while the form is filled in or saved."""
    paths = ["Z:\\no\\such\\drive\\a.docx", "\\\\no-such-server\\share\\folder"]
    touched = []

    def spy(owner, name):
        real = getattr(owner, name)

        def watched(*args, **kwargs):
            touched.extend(str(arg) for arg in args[:1])  # the path (a file descriptor or nothing is fine too)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, watched)

    for name in ("isdir", "exists", "isfile", "islink", "getsize", "realpath"):
        spy(os.path, name)
    for name in ("stat", "lstat", "scandir", "listdir"):
        spy(os, name)
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("x")
    add_steps(dlg, "שלב")
    link_documents(dlg, dialogs, *paths)
    dlg.save_button.click()
    task_id = dlg.saved_ids[0]
    again = new_dialog(ctx, qtbot, task_id)  # and when it is loaded again, shown and changed
    again.steps.list.setCurrentRow(0)
    again.steps.documents.setCurrentRow(0)
    dialogs.expect("ask", True)
    again.steps.remove_document()
    assert ctx.repo.get_task(task_id)["steps"][0]["documents"] == paths
    assert not [p for p in touched if "no-such" in p or "no\\such" in p]


def test_documents_are_saved_with_their_steps_and_come_back_when_editing(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("עם מסמכים בשלבים")
    add_steps(dlg, "א", "ב", "ג")
    dlg.steps.list.setCurrentRow(0)
    link_documents(dlg, dialogs, r"D:\a\1.docx", r"D:\a\2.xlsx")
    dlg.steps.list.setCurrentRow(2)
    link_documents(dlg, dialogs, r"\\srv\share\3")
    dlg.save_button.click()
    task_id = dlg.saved_ids[0]
    saved = ctx.repo.get_task(task_id)["steps"]
    assert [(s["title"], s["documents"]) for s in saved] == [
        ("א", [r"D:\a\1.docx", r"D:\a\2.xlsx"]), ("ב", []), ("ג", [r"\\srv\share\3"])]  # fmt: skip
    edit = new_dialog(ctx, qtbot, task_id)
    assert [(s["title"], s["documents"]) for s in edit.steps.steps()] == [
        (s["title"], s["documents"]) for s in saved]  # fmt: skip
    assert edit.steps.list.currentRow() == -1  # nothing is selected after loading
    edit.steps.list.setCurrentRow(0)
    assert document_texts(edit) == [r"D:\a\1.docx", r"D:\a\2.xlsx"]
    edit.save_button.click()  # saved again without a change: nothing is lost
    assert [s["documents"] for s in ctx.repo.get_task(task_id)["steps"]] == [s["documents"] for s in saved]


def test_documents_move_with_their_step_and_go_with_a_removed_step(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("x")
    add_steps(dlg, "א", "ב", "ג")
    for row, path in enumerate((r"D:\א", r"D:\ב", r"D:\ג")):
        dlg.steps.list.setCurrentRow(row)
        link_documents(dlg, dialogs, path)
    dlg.steps.list.setCurrentRow(1)
    dlg.steps.move(-1)  # "ב" is first now, with its own document
    assert [(s["title"], s["documents"]) for s in dlg.steps.steps()] == [
        ("ב", [r"D:\ב"]), ("א", [r"D:\א"]), ("ג", [r"D:\ג"])]  # fmt: skip
    dlg.steps.list.item(0).setText("ב אחרי שינוי שם")  # renamed in place: the documents stay
    assert dlg.steps.steps()[0]["documents"] == [r"D:\ב"] and document_texts(dlg) == [r"D:\ב"]
    dlg.steps.list.setCurrentRow(1)
    dialogs.expect("ask", True)
    QTest.keyClick(dlg.steps.list, Qt.Key.Key_Delete)  # "א" goes, and so do its documents
    assert dialogs.texts("ask") == ['להסיר מהמשימה את השלב "א"?\n\nיוסרו גם הקישורים למסמכים ולתיקיות שצורפו. '
                                    "הקבצים עצמם לא נמחקים."]  # fmt: skip
    assert [(s["title"], s["documents"]) for s in dlg.steps.steps()] == [
        ("ב אחרי שינוי שם", [r"D:\ב"]), ("ג", [r"D:\ג"])]  # fmt: skip
    dlg.save_button.click()
    assert ctx.repo.conn.execute("SELECT COUNT(*) FROM step_document").fetchone()[0] == 2


def test_linking_or_unlinking_a_document_counts_as_a_change(ctx, org, qtbot, dialogs):
    task_id = ctx.repo.save_task({"title": "t"}, [], [{"title": "שלב", "documents": [r"D:\a.docx"]}])
    for answers, change in (((False,), lambda d: d.steps.add_documents([r"D:\b.docx"])),
                            ((True, False), lambda d: d.steps.remove_document())):  # fmt: skip
        dlg = new_dialog(ctx, qtbot, task_id)
        dlg.steps.list.setCurrentRow(0)
        dlg.steps.documents.setCurrentRow(0)
        dialogs.expect("ask", *answers)  # "להסיר את הקישור…?" first, then "יש שינויים שלא נשמרו…"
        change(dlg)
        with qtbot.assertNotEmitted(dlg.rejected):
            dlg.reject()
    assert [text.startswith("יש שינויים שלא נשמרו") for text in dialogs.texts("ask")] == [True, False, True]


def test_documents_stop_the_default_steps_from_being_replaced(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    dlg.steps.list.setCurrentRow(0)  # selecting a step changes nothing
    pick(dlg.combos["type_id"], "משימה כללית")
    assert step_texts(dlg) == []
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    dlg.steps.list.setCurrentRow(0)
    link_documents(dlg, dialogs, r"D:\a.docx")  # the list is the user's now
    pick(dlg.combos["type_id"], "משימה כללית")
    assert len(step_texts(dlg)) == 6 and document_texts(dlg) == [r"D:\a.docx"]


def test_the_next_task_starts_without_documents(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("ראשונה")
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    dlg.steps.list.setCurrentRow(0)
    link_documents(dlg, dialogs, r"D:\a.docx")
    dlg.save_more_button.click()
    assert len(step_texts(dlg)) == 6 and document_texts(dlg) == []  # fresh default steps, nothing linked
    assert dlg.steps.list.currentRow() == -1 and dlg.steps.area.isHidden()
    assert all(s["documents"] == [] for s in dlg.steps.steps())
    assert [s["documents"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]][0] == [r"D:\a.docx"]
    with qtbot.waitSignal(dlg.accepted, timeout=1000):  # nothing changed since: closing does not ask
        dlg.cancel_button.click()
    assert dialogs.texts("ask") == []


A, B, C = r"D:\x\a.docx", r"D:\x\b.docx", r"D:\x\c.docx"


def with_documents(ctx, qtbot, dialogs, *paths: str):
    """A new dialog with one step that has `paths` linked (three by default)."""
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "שלב")
    link_documents(dlg, dialogs, *(paths or (A, B, C)))
    return dlg


def test_the_documents_of_a_loaded_task_show_when_its_step_is_selected(ctx, org, qtbot):
    task_id = ctx.repo.save_task({"title": "t"}, [], [{"title": "שלב", "documents": [A, B]}])
    dlg = new_dialog(ctx, qtbot, task_id)
    editor = dlg.steps
    assert editor.area.isHidden() and document_texts(dlg) == []  # nothing is selected after loading
    editor.list.setCurrentRow(0)
    assert not editor.area.isHidden() and document_texts(dlg) == [A, B] and editor.documents.currentRow() == -1
    menu = editor.documents_menu(editor.documents.item(1))  # the right mouse button on a document selects it
    assert editor.documents.currentRow() == 1 and [a.text() for a in menu.actions()] == ["פתיחת התיקייה", "הסרה מהשלב"]
    assert editor.documents_menu(None).isEmpty()  # beside the documents: no menu


def test_the_menu_and_enter_open_the_document_of_any_row(ctx, org, qtbot, dialogs, monkeypatch):
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    dlg = with_documents(ctx, qtbot, dialogs)
    for row, path in ((2, C), (1, B)):
        trigger(dlg.steps.documents_menu(dlg.steps.documents.item(row)), "פתיחת התיקייה")
        assert opened[-1] == path
    dlg.steps.documents.setCurrentRow(0)
    QTest.keyClick(dlg.steps.documents, Qt.Key.Key_Return)
    assert opened[-1] == A
    assert len(opened) == 3


def test_removing_a_document_keeps_a_sensible_selection(ctx, org, qtbot, dialogs):
    dlg = with_documents(ctx, qtbot, dialogs)
    editor = dlg.steps
    dialogs.expect("ask", True, True, True)
    editor.documents.setCurrentRow(1)
    editor.remove_document()  # the middle one: the next one takes its place
    assert document_texts(dlg) == [A, C] and editor.documents.currentRow() == 1
    editor.remove_document()  # the last one: the new last one is selected
    assert document_texts(dlg) == [A] and editor.documents.currentRow() == 0
    link_documents(dlg, dialogs, B, C)
    editor.documents.setCurrentRow(0)
    editor.remove_document()  # the first one: the one that moved up
    assert document_texts(dlg) == [B, C] and editor.documents.currentRow() == 0


def test_the_documents_panel_follows_a_step_that_is_removed(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "א", "ב")
    dlg.steps.list.setCurrentRow(0)
    link_documents(dlg, dialogs, A, B)
    dlg.steps.list.setCurrentRow(1)
    link_documents(dlg, dialogs, C)
    dlg.steps.list.setCurrentRow(0)
    dialogs.expect("ask", True, True)
    dlg.steps.remove()  # "א" goes: "ב" is selected now, with its own document
    assert dlg.steps.list.currentRow() == 0 and step_texts(dlg) == ["ב"] and document_texts(dlg) == [C]
    dlg.steps.remove()  # the last step: nothing is left to show
    assert dlg.steps.list.count() == 0 and document_texts(dlg) == [] and dlg.steps.area.isHidden()


def test_removing_the_last_of_two_steps_selects_the_one_before_it(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "א", "ב")
    dlg.steps.list.setCurrentRow(0)
    link_documents(dlg, dialogs, A)
    dlg.steps.list.setCurrentRow(1)
    link_documents(dlg, dialogs, C)
    dialogs.expect("ask", True)
    dlg.steps.remove()  # "ב" is selected and last
    assert dlg.steps.list.currentRow() == 0 and document_texts(dlg) == [A]


def test_save_and_add_another_without_default_steps_clears_the_documents(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)  # no type: no default steps for the next task
    dlg.title.setText("ראשונה")
    add_steps(dlg, "א")
    link_documents(dlg, dialogs, A)
    dlg.save_more_button.click()
    assert dlg.steps.list.count() == 0 and document_texts(dlg) == []
    assert dlg.steps.area.isHidden() and not dlg.steps.hint.isHidden()


def test_ticking_a_step_keeps_its_documents_and_both_are_saved(ctx, org, qtbot, dialogs):
    dlg = with_documents(ctx, qtbot, dialogs, A, B)
    dlg.title.setText("x")
    tick_step(dlg, 0)
    assert dlg.steps.steps() == [step_dict("שלב", done=True, documents=[A, B], done_date=TODAY.isoformat())]
    dlg.save_button.click()
    (step,) = ctx.repo.get_task(dlg.saved_ids[0])["steps"]
    assert (step["done"], step["documents"]) == (True, [A, B])


def test_opening_and_saving_a_task_keeps_the_default_step_each_step_was_made_from(ctx, org, qtbot):
    type_id = ctx.repo.add_item("task_type", "מחקר")
    first, second = ctx.repo.set_type_step_rows(type_id, [{"title": "הגדרת השאלה"}, {"title": "איסוף חומר"}])
    task_id = ctx.repo.save_task({"title": "t", "type_id": type_id}, [], [
        {"title": "הגדרת השאלה", "done": True, "type_step_id": first},
        {"title": "שלב שהוקלד", "done": False},
        {"title": "איסוף חומר", "done": False, "type_step_id": second},
    ])  # fmt: skip
    dlg = new_dialog(ctx, qtbot, task_id)
    steps = dlg.steps.steps()
    assert [step.get("type_step_id") for step in steps] == [first, None, second]
    assert "type_step_id" not in steps[1]  # a step typed by hand has the same keys as ever
    dlg.save_button.click()
    saved = ctx.repo.get_task(dlg.saved_ids[0])["steps"]
    assert [(s["title"], s["done"], s["type_step_id"]) for s in saved] == [
        ("הגדרת השאלה", True, first), ("שלב שהוקלד", False, None), ("איסוף חומר", False, second)]  # fmt: skip


def test_the_picker_of_a_step_without_documents_does_not_start_in_another_steps_folder(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "א", "ב")
    dlg.steps.list.setCurrentRow(0)
    link_documents(dlg, dialogs, A)
    dlg.steps.list.setCurrentRow(1)
    link_documents(dlg, dialogs)  # cancelled; step "ב" has nothing linked yet
    assert dialogs.calls[-1][1][2] is None


def test_documents_keep_the_order_they_were_linked_in(ctx, org, qtbot, dialogs):
    paths = [r"D:\z", r"D:\a", r"D:\m"]  # not alphabetical
    dlg = with_documents(ctx, qtbot, dialogs, *paths)
    dlg.title.setText("x")
    assert document_texts(dlg) == paths
    dlg.save_button.click()
    assert ctx.repo.get_task(dlg.saved_ids[0])["steps"][0]["documents"] == paths


def test_linking_and_unlinking_tell_the_dialog_that_something_changed(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    add_steps(dlg, "שלב")
    with qtbot.waitSignal(dlg.steps.changed, timeout=1000):
        link_documents(dlg, dialogs, A)
    dialogs.expect("ask", True)
    with qtbot.waitSignal(dlg.steps.changed, timeout=1000):
        dlg.steps.remove_document()


def test_the_steps_widgets_are_visited_in_reading_order(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    e = dlg.steps
    wanted = [dlg.folder, dlg.choose_button, dlg.open_button, dlg.tabs, e.add_button, e.pick_button, e.list,
              e.add_document_button, e.documents, dlg.save_button]  # fmt: skip
    chain, widget = [], dlg.title
    while widget not in chain:
        chain.append(widget)
        widget = widget.nextInFocusChain()
    assert [w for w in chain if w in wanted] == wanted  # the form and its tabs, the steps, then the buttons
    dlg.hide()


def test_the_step_buttons_and_both_lists_have_names(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    e = dlg.steps
    assert e.list.accessibleName() == "שלבי ביצוע" and e.documents.accessibleName() == "מסמכים ותיקיות של השלב הנבחר"
    names = [b.accessibleName() for b in (e.add_button, e.add_document_button, dlg.choose_button)]
    assert names == ["הוספת שלב", "הוספת מסמכים או תיקייה לשלב", "בחירת תיקייה"]
    assert [a.text() for a in e.add_document_button.menu().actions()] == ["מסמכים…", "תיקייה…"]


def test_hebrew_paths_are_drawn_in_order_while_the_stored_path_is_exact(ctx, org, qtbot, dialogs, monkeypatch):
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    path = r"D:\מחקר\אלפא\דוח סופי.docx"
    dlg = with_documents(ctx, qtbot, dialogs, path)
    item = dlg.steps.documents.item(0)
    assert item.text() == widgets.ltr("D:\\\u200eמחקר\\\u200eאלפא\\\u200eדוח סופי.docx") == widgets.path_text(path)
    assert item.text().replace("\u200e", "")[2:-2] == path and item.data(steps_editor.LOCATION) == path
    assert item.toolTip() == item.text()  # the tooltip is right to left: the left-to-right run keeps the path in order
    dlg.steps.documents.itemDoubleClicked.emit(item)
    assert opened == [path]  # the exact path, never the text that was drawn
    dlg.title.setText("x")
    dlg.save_button.click()
    assert ctx.repo.get_task(dlg.saved_ids[0])["steps"][0]["documents"] == [path]  # saved without the marks


def test_step_documents_answer_the_question_about_documents(ctx, org, qtbot, dialogs, folder_asked):
    """A task whose documents are linked to its steps is not asked whether it has documents."""
    dlg = with_documents(ctx, qtbot, dialogs, A)
    dlg.title.setText("עם מסמך בשלב")
    dlg.save_button.click()
    assert folder_asked == [] and dlg.result() == dlg.DialogCode.Accepted
    other = new_dialog(ctx, qtbot)  # steps without documents: the question is still asked
    other.title.setText("בלי מסמכים")
    add_steps(other, "שלב")
    other.save_button.click()
    assert len(folder_asked) == 1


def test_the_question_about_documents_looks_at_every_step(ctx, org, qtbot, dialogs, folder_asked):
    for with_documents_in in (0, 1, 2):  # the first, the middle or the last of three steps
        dlg = new_dialog(ctx, qtbot)
        dlg.title.setText(f"משימה {with_documents_in}")
        add_steps(dlg, "א", "ב", "ג")
        dlg.steps.list.setCurrentRow(with_documents_in)
        link_documents(dlg, dialogs, A)
        dlg.save_button.click()
        assert folder_asked == [], with_documents_in
        assert dlg.result() == dlg.DialogCode.Accepted


def test_a_step_name_still_being_typed_counts_as_a_change_when_closing(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    start_step(dlg.steps, "  ")  # only blanks: nothing to lose
    with qtbot.waitSignal(dlg.rejected, timeout=1000):
        dlg.cancel_button.click()
    assert dialogs.calls == []
    other = new_dialog(ctx, qtbot)
    start_step(other.steps, "שלב שהוקלד")
    dialogs.expect("ask", False)
    with qtbot.assertNotEmitted(other.rejected):
        other.reject()
    assert dialogs.texts("ask") == ["יש שינויים שלא נשמרו. לסגור את החלון ולוותר עליהם?"]
    assert step_texts(other) == ["שלב שהוקלד"]  # the editing goes on with what was typed


def test_the_blank_and_the_marker_icons_have_the_same_size_and_the_shared_icon_is_untouched(ctx, org, qtbot):
    shared = steps_editor.icon("file")
    key = shared.cacheKey()
    blank, marker = steps_editor._marker(None), steps_editor._marker("file")
    steps_editor._marker("file")  # again: nothing piles up anywhere
    assert blank.actualSize(QSize(24, 24)) == marker.actualSize(QSize(24, 24)) and not has_ink(blank)
    assert shared.cacheKey() == key and shared.pixmap(QSize(24, 24), QIcon.Mode.Selected).cacheKey() == shared.pixmap(
        QSize(24, 24), QIcon.Mode.Selected).cacheKey()  # fmt: skip


def test_a_step_typed_but_not_added_is_saved_with_the_task(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("x")
    add_steps(dlg, "ראשון")
    start_step(dlg.steps, "  שני שהוקלד  ")  # Save is pressed while the name is still being typed
    dlg.save_button.click()
    assert [s["title"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]] == ["ראשון", "שני שהוקלד"]


# ------------------------------------------------------------------------------------------------ save and add another


def test_save_and_add_another_keeps_the_context_and_clears_the_rest(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("משימה ראשונה")
    dlg.description.setPlainText("לא יועתק")
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    pick(dlg.combos["subject_id"], "חלבונים")
    pick(dlg.combos["subtopic_id"], "ביטוי")
    pick(dlg.combos["issuer_id"], "יוסי לוי")
    pick(dlg.combos["enterer_id"], "אלון נחום")
    pick(dlg.combos["responsible_id"], "דנה כהן")
    pick(dlg.combos["priority_id"], "גבוה")
    pick(dlg.combos["status_id"], "בתהליך")
    tick(dlg, "אלון נחום")
    dlg.dates["current_due"].set_date_iso("2026-12-20")
    dlg.dates["start_date"].set_date_iso("2026-12-01")
    dlg.folder.setText("D:\\x")
    tick_step(dlg, 0)
    dlg.save_more_button.click()

    assert len(dlg.saved_ids) == 1 and dlg.result() != dlg.DialogCode.Accepted  # still open
    first = ctx.repo.get_task(dlg.saved_ids[0])
    assert first["title"] == "משימה ראשונה" and first["steps"][0]["done"]
    assert dlg.message.text() == "המשימה נשמרה"
    # cleared
    assert dlg.title.text() == "" and dlg.description.toPlainText() == ""
    assert dlg.folder.text() == ""
    assert all(edit.date_iso() is None for edit in dlg.dates.values())
    assert dlg.combos["status_id"].currentText() == "טרם החל"
    assert people_items(dlg)["אלון נחום"].checkState() == Qt.CheckState.Checked  # people of the series stay
    # kept
    kept = {f: dlg.combos[f].currentText() for f in ("type_id", "subject_id", "subtopic_id",
            "issuer_id", "enterer_id", "responsible_id", "priority_id")}  # fmt: skip
    assert kept == {"type_id": "ניהול ניסויים", "subject_id": "חלבונים", "subtopic_id": "ביטוי",
                    "issuer_id": "יוסי לוי", "enterer_id": "אלון נחום",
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
    assert (second["subject_id"], second["subtopic_id"]) == (org.subject, org.expression)
    assert second["priority_id"] == org.high and second["status_id"] == org.not_started
    assert second["issuer_id"] == org.yossi and second["responsible_id"] == org.yossi
    assert second["enterer_id"] == org.alon  # the person who enters the series stays
    assert second["participants"] == [org.alon] and stored_hidden(ctx, second["id"]) == ("", None, None)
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
        lambda d: d.folder.setText("x"),
        lambda d: pick(d.combos["responsible_id"], "דנה כהן"),
        lambda d: d.dates["start_date"].set_date_iso("2026-12-01"),
        lambda d: tick(d, "יוסי לוי"),
        lambda d: type_step(d.steps, "x"),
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
                       ("description", Qt.Key.Key_Enter)):  # fmt: skip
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
    assert dlg.description.tabChangesFocus()


def test_tab_order_follows_the_reading_order_of_the_right_to_left_form(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.show()
    qtbot.waitExposed(dlg)
    due = dlg.dates["current_due"].focusProxy()
    essentials = [dlg.title, dlg.combos["type_id"], dlg.combos["subject_id"], dlg.combos["responsible_id"], due,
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
    # the subtopic box is disabled without a subject; the folder, then the open tab, come after the status
    assert dlg.combos["subtopic_id"] not in chain
    after_status = chain[chain.index(dlg.combos["status_id"]) + 1 :]
    assert after_status[:3] == [dlg.folder, dlg.choose_button, dlg.make_folders]  # the open button needs a folder
    assert dlg.description in after_status
    dlg.hide()


def test_the_essentials_fit_without_scrolling(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.resize(dlg.minimumSizeHint().expandedTo(dlg.size()))
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.height() < 700 and dlg.minimumSizeHint().height() < 700  # fits a 1366x768 screen with the taskbar
    essentials = [dlg.title, dlg.combos["type_id"], dlg.combos["responsible_id"], dlg.dates["current_due"],
                  dlg.combos["priority_id"], dlg.combos["status_id"], dlg.folder, dlg.choose_button,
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
    assert dlg.minimumSize().width() <= 1000 and dlg.minimumSize().height() <= 620  # fits 1366x768 with a taskbar
    assert dlg.minimumSizeHint().expandedTo(dlg.minimumSize()) == dlg.minimumSize()  # the minimum is enough
    dlg.show()
    qtbot.waitExposed(dlg)
    for size in (dlg.minimumSize(), QSize(1366, 700), QSize(1920, 1000)):
        dlg.resize(size)
        qtbot.wait(20)
        assert dlg.size() == size
        assert dlg.tabs.width() + dlg.steps.width() > dlg.width() - 80  # the content follows the window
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
    row = [dlg.folder, dlg.choose_button, dlg.open_button]
    for widget in row:
        assert widget.isVisible() and not dlg.tabs.isAncestorOf(widget)  # not inside a tab
        assert status_bottom < widget.mapTo(dlg, QPoint(0, 0)).y() < tabs_top
    caption = next(label for label in dlg.findChildren(QLabel) if label.buddy() is dlg.folder)
    assert caption.text() == "תיקיית המשימה"
    buttons = [widget.mapTo(dlg, QPoint(0, 0)).x() for widget in row[1:]]  # in one row under the path, right to left
    assert buttons == sorted(buttons, reverse=True)
    assert len({widget.mapTo(dlg, QPoint(0, 0)).y() for widget in row[1:]}) == 1
    assert dlg.folder.mapTo(dlg, QPoint(0, 0)).y() < row[1].mapTo(dlg, QPoint(0, 0)).y()
    assert dlg.folder.width() > 150  # the path field takes the free width
    choices = [action.text() for action in dlg.choose_button.menu().actions()]  # one button, two ways to choose
    assert choices == ["בחירת תיקייה קיימת…", "תיקייה חדשה בשם המשימה…"]  # no document: only folders
    description_tab = dlg.tabs.widget(0)
    assert description_tab.isAncestorOf(dlg.description) and not description_tab.isAncestorOf(dlg.folder)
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
    dlg.browse_action.trigger()
    assert dlg.folder.text() == "D:\\Data\\מחקר"
    dlg.browse_action.trigger()  # cancelled: unchanged
    assert dlg.folder.text() == "D:\\Data\\מחקר"
    dlg.browse_action.trigger()
    assert dlg.folder.text() == "E:\\other"
    starts = [kw.get("start", args[1] if len(args) > 1 else None) for n, args, kw in dialogs.calls]
    assert starts == [None, "D:\\Data\\מחקר", "D:\\Data\\מחקר"]  # the dialog starts in the current folder


def test_saving_without_a_folder_asks_and_can_save_without(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("בלי תיקייה")
    dialogs.expect("choose", 2)  # "אין תיקייה": not every task needs a folder
    dlg.save_button.click()
    [(name, args, kwargs)] = dialogs.calls
    assert name == "choose" and args[0] == "למשימה אין תיקייה.\nהאם יש תיקייה למשימה?"
    assert args[1] == ["בחירת תיקייה קיימת...", "יצירת תיקייה למשימה...", "אין תיקייה"]
    assert kwargs == {"default": 2}  # Enter means "no folder", it never creates anything
    assert dlg.result() == dlg.DialogCode.Accepted
    assert ctx.repo.get_task(dlg.saved_ids[0])["folder"] == ""


def test_the_question_can_pick_an_existing_folder_and_then_saves(ctx, org, qtbot, dialogs, tmp_path):
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("עם תיקייה קיימת")
    dialogs.expect("choose", 0)
    dialogs.expect("pick_folder", str(tmp_path))
    dlg.save_button.click()
    assert [name for name, _, _ in dialogs.calls] == ["choose", "pick_folder"]
    assert dlg.folder.text() == str(tmp_path)
    assert ctx.repo.get_task(dlg.saved_ids[0])["folder"] == str(tmp_path)  # only the location is kept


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
    dialogs.expect("choose", 0, 1, None)  # an existing folder, a new one, then Esc
    dialogs.expect("pick_folder", None, None)  # both pickers are cancelled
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


def test_a_new_folder_needs_a_title_and_a_failure_is_reported(ctx, org, qtbot, dialogs, tmp_path, monkeypatch):
    dlg = new_dialog(ctx, qtbot)
    dlg.create_folder_action.trigger()  # no title yet: nothing to name the folder after
    assert dlg.message.text() == "יש לתת שם למשימה לפני יצירת תיקייה שלה" and dlg.folder.text() == ""
    dlg.title.setText("???")  # only forbidden characters: still no name
    dlg.create_folder_action.trigger()
    assert dlg.folder.text() == "" and dialogs.calls == []
    dlg.title.setText("משימה")
    dialogs.expect("pick_folder", str(tmp_path / "אין כזו" / "בכלל"))  # a folder the system refuses to use
    dialogs.expect("error")
    monkeypatch.setattr(task_dialog.os, "makedirs", lambda *a, **k: (_ for _ in ()).throw(PermissionError("denied")))
    dlg.create_folder_action.trigger()
    assert dlg.folder.text() == ""
    text = dialogs.texts("error")[0]
    assert text.startswith("לא ניתן ליצור את התיקייה")
    assert widgets.path_text(str(tmp_path / "אין כזו" / "בכלל" / "משימה")) in text  # Hebrew folder names keep their order


def test_an_existing_folder_of_that_name_is_linked_not_touched(ctx, org, qtbot, dialogs, tmp_path):
    existing = tmp_path / "משימה"
    existing.mkdir()
    (existing / "קובץ.txt").write_text("x", encoding="utf-8")
    dlg = new_dialog(ctx, qtbot)
    dlg.title.setText("משימה")
    dialogs.expect("pick_folder", str(tmp_path))
    dlg.create_folder_action.trigger()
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
        texts = [dlg.windowTitle(), dlg.message.text(), dlg.steps.progress_label.text(), dlg.steps.hint.text()]
        texts += [action.text() for action in dlg.choose_button.menu().actions()]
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


# ------------------------------------------------------------------------------------------------ the owner's form (P1)


def plain(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).replace("*", "").strip()


def caption_of(dlg, widget) -> str:
    """The text of the label whose buddy is `widget`, without the markup of the red star."""
    return plain(next(label.text() for label in dlg.findChildren(QLabel) if label.buddy() is widget))


def starred(dlg, widget) -> bool:
    return any("*" in label.text() for label in dlg.findChildren(QLabel) if label.buddy() is widget)


def test_the_top_of_the_form_is_in_the_owners_order_with_its_labels(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    dlg.show()
    qtbot.waitExposed(dlg)
    fields = [
        (dlg.title, "שם המשימה"), (dlg.combos["type_id"], "סוג משימה"), (dlg.combos["subject_id"], "נושא"),
        (dlg.combos["subtopic_id"], "תת־נושא"), (dlg.combos["responsible_id"], "אחראי משימה"),
        (dlg.dates["current_due"], 'מועד יעד (תג"ב)'), (dlg.combos["priority_id"], "עדיפות"),
        (dlg.combos["status_id"], "סטטוס"), (dlg.folder, "תיקיית המשימה"),
    ]  # fmt: skip
    assert [caption_of(dlg, widget) for widget, _label in fields] == [label for _widget, label in fields]
    places = [widget.mapTo(dlg, QPoint(0, 0)) for widget, _label in fields]
    for (_, before), (_, after), a, b in zip(fields, fields[1:], places, places[1:], strict=False):
        lower = b.y() > a.y() + 10
        left_in_the_same_row = abs(b.y() - a.y()) <= 10 and b.x() < a.x()  # the form is read from the right
        assert lower or left_in_the_same_row, f"{after!r} does not follow {before!r}"
    assert not any(dlg.tabs.isAncestorOf(widget) for widget, _label in fields)  # all of them are always visible
    dlg.hide()


def test_the_lower_part_of_the_form_is_the_description_the_people_and_the_dates(ctx, org, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())] == ["תיאור", "אחריות", "תאריכים", "עדכונים"]
    page = [dlg.tabs.widget(i) for i in range(3)]
    assert caption_of(dlg, dlg.description) == "תיאור המשימה" and page[0].isAncestorOf(dlg.description)
    people = [(dlg.combos["issuer_id"], "נותן המשימה"), (dlg.combos["enterer_id"], "מזין המשימה"),
              (dlg.participant_search, "משתתפים נוספים")]  # fmt: skip
    for widget, label in people:
        assert page[1].isAncestorOf(widget) and caption_of(dlg, widget) == label
    dates = [("start_date", "תאריך התחלה"), ("original_due", "מועד יעד מקורי"), ("completed_date", "תאריך השלמה")]
    for field, label in dates:
        assert page[2].isAncestorOf(dlg.dates[field]) and caption_of(dlg, dlg.dates[field]) == label
    assert not page[2].isAncestorOf(dlg.dates["current_due"])  # the due date is in the top part
    assert {"notes", "project_id", "received_date"}.isdisjoint({*dlg.combos, *dlg.dates, *vars(dlg)})


def test_the_due_date_has_one_name_everywhere_in_the_dialog(ctx, org, qtbot):
    task_id = ctx.repo.save_task(full_task(org), [], [])
    texts = []
    for dlg in (new_dialog(ctx, qtbot), new_dialog(ctx, qtbot, task_id)):
        dlg.dates["current_due"].set_date_iso("2026-12-12")  # a due date in the past: the warning names it
        texts += [plain(label.text()) for label in dlg.findChildren(QLabel)] + [dlg.message.text()]
        texts += [widget.toolTip() for widget in dlg.findChildren(QWidget)]
        texts += [widget.accessibleName() for widget in dlg.findChildren(QWidget)]
    assert any('מועד יעד (תג"ב)' in text for text in texts)
    assert [text for text in texts if "מועד יעד נוכחי" in text or "מועד היעד הנוכחי" in text] == []


def test_the_required_fields_have_a_star_and_the_others_do_not(ctx, org, qtbot, all_required):
    dlg = new_dialog(ctx, qtbot)
    assert task_dialog.REQUIRED == ("title", "type_id", "responsible_id", "priority_id", "status_id")
    required = [dlg.title, *(dlg.combos[f] for f in ("type_id", "responsible_id", "priority_id", "status_id"))]
    optional = [dlg.combos[f] for f in ("subject_id", "subtopic_id", "issuer_id", "enterer_id")]
    optional += [dlg.dates["current_due"], dlg.folder, dlg.description]
    assert all(starred(dlg, widget) and widget.accessibleDescription() == "שדה חובה" for widget in required)
    assert not any(starred(dlg, widget) or widget.accessibleDescription() for widget in optional)


def test_saving_without_the_required_fields_is_refused_and_says_which(ctx, org, qtbot, dialogs, all_required):
    dlg = new_dialog(ctx, qtbot)
    dlg.show()
    qtbot.waitExposed(dlg)
    dlg.save_button.click()  # nothing filled in
    assert dlg.message.text() == "יש למלא את שדות החובה: שם המשימה, סוג משימה, אחראי משימה, עדיפות"
    assert COLORS["danger"] in dlg.message.styleSheet()
    assert dlg.focusWidget() is dlg.title  # the first one that is missing
    dlg.title.setText("משימה עם חובה")
    dlg.save_button.click()
    assert dlg.message.text() == "יש למלא את שדות החובה: סוג משימה, אחראי משימה, עדיפות"
    assert dlg.focusWidget() is dlg.combos["type_id"]
    pick(dlg.combos["type_id"], "משימה כללית")
    dlg.save_more_button.click()  # "save and add another" asks the same of the form
    assert dlg.message.text() == "יש למלא את שדות החובה: אחראי משימה, עדיפות"
    assert dlg.focusWidget() is dlg.combos["responsible_id"]
    pick(dlg.combos["responsible_id"], "דנה כהן")
    dlg.save_button.click()
    assert dlg.message.text() == "יש למלא את שדות החובה: עדיפות" and dlg.focusWidget() is dlg.combos["priority_id"]
    assert dlg.saved_ids == [] and ctx.repo.all_tasks(TODAY) == [] and dialogs.calls == []
    pick(dlg.combos["priority_id"], "גבוה")
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted and len(dlg.saved_ids) == 1
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert (task["type_id"], task["responsible_id"], task["priority_id"]) == (org.general, org.dana, org.high)
    dlg.hide()


def test_a_missing_name_alone_is_reported_in_the_repositorys_words(ctx, org, qtbot, all_required):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "משימה כללית")
    pick(dlg.combos["responsible_id"], "דנה כהן")
    pick(dlg.combos["priority_id"], "גבוה")
    dlg.save_button.click()
    assert dlg.message.text() == "שם המשימה הוא שדה חובה" and dlg.saved_ids == []


def test_the_rule_binds_the_form_only_not_the_repository(ctx, org, qtbot):
    ctx.repo.save_task({"title": "בלי סוג, אחראי ועדיפות"}, [], [])  # an import does the same
    assert len(ctx.repo.all_tasks(TODAY)) == 1


def test_an_old_task_without_the_required_fields_must_get_them_before_it_is_saved_again(ctx, org, qtbot, all_required):
    task_id = ctx.repo.save_task({"title": "ישנה", "folder": "C:\\x"}, [], [])
    dlg = new_dialog(ctx, qtbot, task_id)
    dlg.save_button.click()
    assert dlg.message.text() == "יש למלא את שדות החובה: סוג משימה, אחראי משימה, עדיפות"
    assert dlg.result() != dlg.DialogCode.Accepted
    for field, name in (("type_id", "משימה כללית"), ("responsible_id", "דנה כהן"), ("priority_id", "גבוה")):
        pick(dlg.combos[field], name)
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted and ctx.repo.get_task(task_id)["priority_id"] == org.high


def test_a_complete_task_is_saved_as_it_is_with_the_rule_on(ctx, org, qtbot, all_required):
    task_id = ctx.repo.save_task(full_task(org), [org.alon], [])
    dlg = new_dialog(ctx, qtbot, task_id)
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted


def test_the_plus_next_to_the_additional_participants_adds_and_ticks_a_person(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    button = dlg.add_participant_button
    assert button.toolTip() == button.accessibleName() == "הוספת משתתף נוסף חדש"
    pick(dlg.combos["responsible_id"], "דנה כהן")
    tick(dlg, "אלון נחום")
    dialogs.expect("ask_text", "נועה בר")
    button.click()
    assert people_items(dlg)["נועה בר"].checkState() == Qt.CheckState.Checked  # the new person takes part
    assert people_items(dlg)["אלון נחום"].checkState() == Qt.CheckState.Checked  # and nobody was un-ticked
    assert dlg.combos["responsible_id"].currentText() == "דנה כהן"
    assert all("נועה בר" in offered(dlg.combos[f]) for f in ("issuer_id", "enterer_id", "responsible_id"))
    assert dlg.combos["issuer_id"].currentText() == "ללא" and dlg.combos["enterer_id"].currentText() == "ללא"
    dialogs.expect("ask_text", None)  # cancelled: nothing changes
    button.click()
    assert [n for n, item in people_items(dlg).items() if item.checkState() == Qt.CheckState.Checked] == [
        "אלון נחום", "נועה בר"]  # fmt: skip
    dialogs.expect("ask_text", "יוסי לוי")  # a known name ticks that person
    button.click()
    assert people_items(dlg)["יוסי לוי"].checkState() == Qt.CheckState.Checked
    assert len(ctx.repo.list_people()) == 4  # three before and "נועה בר"
    dlg.title.setText("עם משתתפים")
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert sorted(task["participants"]) == sorted([org.alon, org.yossi, next(
        p["id"] for p in ctx.repo.list_people() if p["name"] == "נועה בר")])  # fmt: skip


def test_the_plus_of_the_participants_warns_when_the_person_is_the_responsible_one(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["responsible_id"], "דנה כהן")
    dialogs.expect("ask_text", "דנה כהן")
    dlg.add_participant_button.click()
    assert "האחראי על המשימה" in dlg.message.text()
    dlg.title.setText("x")
    dlg.save_button.click()
    assert ctx.repo.get_task(dlg.saved_ids[0])["participants"] == []


def test_the_plus_of_the_participants_refuses_an_archived_person(ctx, org, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot)
    dialogs.expect("ask_text", "מיכל אברהם")
    dlg.add_participant_button.click()
    assert "בארכיון" in dlg.message.text() and "מיכל אברהם" not in people_items(dlg)


PROJECT_TYPE = "ניהול פרויקט"


def test_the_folder_button_of_a_project_task_says_open_the_project_folder(ctx, org, qtbot, monkeypatch):
    project_type = next(t["id"] for t in ctx.repo.list_items("task_type") if t["catalog"] == "engineering_project")
    dlg = new_dialog(ctx, qtbot)
    assert dlg.open_button.text() == "פתיחה"  # no type yet
    pick(dlg.combos["type_id"], PROJECT_TYPE)
    assert dlg.open_button.text() == widgets.PROJECT_FOLDER_TEXT == "פתח תיקיית פרויקט"
    pick(dlg.combos["type_id"], "ניהול ניסויים")
    assert dlg.open_button.text() == "פתיחה"
    pick(dlg.combos["type_id"], PROJECT_TYPE)
    dlg.folder.setText("D:\\Data\\פרויקט")
    assert dlg.open_button.isEnabled()
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    dlg.open_button.click()
    assert opened == ["D:\\Data\\פרויקט"]
    stored = ctx.repo.save_task({"title": "פרויקט", "type_id": project_type, "folder": "D:\\Data\\פרויקט"}, [], [])
    assert new_dialog(ctx, qtbot, stored).open_button.text() == widgets.PROJECT_FOLDER_TEXT  # also when editing
    plain_task = ctx.repo.save_task({"title": "רגילה", "type_id": org.general, "folder": "D:\\Data\\x"}, [], [])
    assert new_dialog(ctx, qtbot, plain_task).open_button.text() == "פתיחה"


def test_a_renamed_project_type_still_makes_the_button_a_project_button(ctx, org, qtbot):
    project_type = next(t["id"] for t in ctx.repo.list_items("task_type") if t["catalog"] == "engineering_project")
    ctx.repo.update_item("task_type", project_type, name="פרויקט הנדסי חדש")
    dlg = new_dialog(ctx, qtbot)
    pick(dlg.combos["type_id"], "פרויקט הנדסי חדש")
    assert dlg.open_button.text() == widgets.PROJECT_FOLDER_TEXT


def test_the_dialog_saves_a_task_of_the_demo_workspace_with_the_rule_on(demo_ctx, qtbot, all_required):
    demo_ctx.set_today(TODAY)
    row = next(r for r in demo_ctx.tasks() if r.type_id and r.responsible_id and r.priority_id and not r.archived)
    dlg = TaskDialog(demo_ctx, row.id)
    qtbot.addWidget(dlg)
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted and dlg.saved_ids == [row.id]
