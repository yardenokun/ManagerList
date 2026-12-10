"""The settings page, driven like a user: type, click, pick rows, press keys; then look at the repository."""

from __future__ import annotations

import json
import re
import sys
import types
from datetime import date, timedelta

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QTableWidget,
    QTabBar,
)

from researchmanager import db, logic, workspace
from researchmanager.repo import UserError
from researchmanager.ui import settings_page, widgets
from researchmanager.ui.context import AppContext
from researchmanager.ui.settings_page import SettingsPage
from researchmanager.ui.task_table import COLUMNS

TITLES = [
    "מבנה ארגוני",
    "אנשים",
    "פרויקטים",
    "סוגי משימות",
    "שלבי ברירת מחדל",
    "נושאים ותתי־נושאים",
    "סטטוסים",
    "סדרי עדיפויות",
    "כללי דחיפות",
    "התראות ומועדי יעד",
    "נתיבים ותיקיות",
    "תצוגה",
]
EMPTY_NAME = "השם הוא שדה חובה"
DUPLICATE = "שם זה כבר קיים"
SIMPLE_LISTS = ["branch", "department", "grp", "task_type", "priority", "subject"]


@pytest.fixture
def page(ctx, qtbot):
    page = SettingsPage(ctx)
    qtbot.addWidget(page)
    page.resize(1100, 680)
    page.show()
    return page


def settle(qtbot):
    """Lets the timers run: the repository's refresh signal, and the redraw after a refused edit."""
    qtbot.wait(5)


def open_section(page, title):
    page.sections.setCurrentRow(TITLES.index(title))
    return page.stack.currentWidget()


def names(editor):
    return [editor.table.item(row, 0).text() for row in range(editor.table.rowCount())]


def pick(editor, name):
    editor.table.setCurrentCell(names(editor).index(name), 0)


def add(editor, qtbot, name, **combos):
    editor.name_edit.setText(name)
    for key, value in combos.items():
        combo = editor.inputs[key]
        combo.setCurrentIndex(combo.findData(value))
    editor.add_button.click()
    settle(qtbot)


def rename(editor, qtbot, old, new):
    editor.table.item(names(editor).index(old), 0).setText(new)
    settle(qtbot)


def shown_error(owner):
    return None if owner.error.isHidden() else owner.error.text()


def type_id(repo, name):
    return next(t["id"] for t in repo.list_items("task_type") if t["name"] == name)


# ------------------------------------------------------------------------------------------------ the page


def test_every_section_loads_in_order(page):
    assert [page.sections.item(i).text() for i in range(page.sections.count())] == TITLES
    for row, title in enumerate(TITLES):
        page.sections.setCurrentRow(row)
        assert page.title_label.text() == title
        assert page.stack.currentIndex() == row
        assert page.stack.currentWidget().isVisible()
        assert page.hint_label.text()


def test_section_list_is_on_the_right(page):
    list_x = page.sections.mapTo(page, page.sections.rect().topLeft()).x()
    stack_x = page.stack.mapTo(page, page.stack.rect().topLeft()).x()
    assert list_x > stack_x
    assert page.layoutDirection() == Qt.LayoutDirection.RightToLeft


def test_page_fits_the_smallest_window(ctx, qtbot):
    page = SettingsPage(ctx)
    qtbot.addWidget(page)
    page.resize(890, 590)  # 1100 x 680 minus the sidebar and the header
    page.show()
    assert page.minimumSizeHint().width() <= 890
    assert page.minimumSizeHint().height() <= 590
    for row in range(page.sections.count()):
        page.sections.setCurrentRow(row)
        content = page.stack.currentWidget()
        assert content.width() >= content.minimumSizeHint().width()
        assert content.height() >= content.minimumSizeHint().height()


def test_demo_data_fills_every_section(demo_ctx, qtbot):
    page = SettingsPage(demo_ctx)
    qtbot.addWidget(page)
    page.resize(1100, 680)
    page.show()
    assert len(names(page.editors["person"])) == len(demo_ctx.repo.list_people())
    assert names(page.editors["project"]) == [p["name"] for p in demo_ctx.repo.list_items("project")]
    for row in range(page.sections.count()):
        page.sections.setCurrentRow(row)
        assert page.stack.currentWidget().isVisible()


def test_page_redraws_when_the_data_changes_elsewhere(page, ctx, qtbot):
    editor = page.editors["branch"]
    ctx.repo.add_item("branch", "ענף שנוסף מחוץ למסך")
    settle(qtbot)
    assert names(editor) == ["ענף שנוסף מחוץ למסך"]
    ctx.repo.add_item("department", "מחלקה חדשה")
    ctx.refresh()
    assert names(page.editors["department"]) == ["מחלקה חדשה"]


def test_no_unexpected_latin_text(demo_ctx, qtbot):
    """Every label, button, tooltip, heading and cell is Hebrew; paths and file names are isolated as LTR."""
    page = SettingsPage(demo_ctx)
    qtbot.addWidget(page)
    texts = []
    for widget in page.findChildren(QLabel):
        if not isinstance(widget, widgets.LtrLabel):
            texts.append(widget.text())
    for widget in page.findChildren(QAbstractButton):
        texts += [widget.text(), widget.toolTip()]
    for widget in page.findChildren(QComboBox):
        texts += [widget.itemText(i) for i in range(widget.count())] + [widget.toolTip()]
    for widget in page.findChildren(QLineEdit):
        texts.append(widget.placeholderText())
    for widget in page.findChildren(QTableWidget):
        texts += [widget.horizontalHeaderItem(c).text() for c in range(widget.columnCount())]
        texts += [
            widget.item(r, c).text()
            for r in range(widget.rowCount())
            for c in range(widget.columnCount())
            if widget.item(r, c)
        ]
    for widget in page.findChildren(QListWidget):
        texts += [widget.item(i).text() for i in range(widget.count())]
    for widget in page.findChildren(QTabBar):
        texts += [widget.tabText(i) for i in range(widget.count())]
    latin = [re.findall("[A-Za-z]+", re.sub("\u2066.*?\u2069", "", text)) for text in texts]
    assert [found for found in latin if found] == []


# ------------------------------------------------------------------------------------------------ simple lists


@pytest.mark.parametrize("table", SIMPLE_LISTS)
def test_add_rename_reorder_archive_restore(page, ctx, qtbot, table):
    editor, repo = page.editors[table], ctx.repo
    start = names(editor)
    for name in ("אלפא", "בטא", "גמא"):
        add(editor, qtbot, name)
    assert names(editor) == [*start, "אלפא", "בטא", "גמא"]
    assert [i["name"] for i in repo.list_items(table)] == names(editor)
    assert editor.name_edit.text() == ""

    rename(editor, qtbot, "בטא", "דלתא")
    assert names(editor) == [*start, "אלפא", "דלתא", "גמא"]
    assert "דלתא" in [i["name"] for i in repo.list_items(table)]

    pick(editor, "גמא")
    editor.up_button.click()
    settle(qtbot)
    assert names(editor)[-3:] == ["אלפא", "גמא", "דלתא"]
    assert [i["name"] for i in repo.list_items(table)][-3:] == ["אלפא", "גמא", "דלתא"]
    assert editor.table.item(editor.table.currentRow(), 0).text() == "גמא"  # the moved item stays selected
    editor.down_button.click()
    settle(qtbot)
    assert names(editor)[-3:] == ["אלפא", "דלתא", "גמא"]

    pick(editor, "דלתא")
    assert editor.archive_button.text() == "לארכיון"
    editor.archive_button.click()  # not used by any task: no question
    settle(qtbot)
    assert "דלתא" not in names(editor)
    assert [i["name"] for i in repo.list_items(table, include_archived=True) if i["archived"]] == ["דלתא"]

    editor.show_archived.setChecked(True)
    assert "דלתא" in names(editor)
    assert not editor.table.isColumnHidden(editor.table.columnCount() - 1)
    pick(editor, "דלתא")
    assert editor.archive_button.text() == "שחזור"
    editor.archive_button.click()
    settle(qtbot)
    assert [i["archived"] for i in repo.list_items(table, include_archived=True) if i["name"] == "דלתא"] == [0]
    editor.show_archived.setChecked(False)
    assert editor.table.isColumnHidden(editor.table.columnCount() - 1)
    assert "דלתא" in names(editor)


@pytest.mark.parametrize("table", SIMPLE_LISTS)
def test_empty_and_duplicate_names_are_refused(page, ctx, qtbot, table):
    editor = page.editors[table]
    add(editor, qtbot, "ראשון")
    before = names(editor)

    add(editor, qtbot, "   ")
    assert shown_error(editor) == EMPTY_NAME
    add(editor, qtbot, "ראשון")
    assert shown_error(editor) == DUPLICATE
    assert editor.name_edit.text() == "ראשון"  # kept, so it can be corrected
    assert names(editor) == before

    rename(editor, qtbot, "ראשון", "")
    assert shown_error(editor) == EMPTY_NAME
    assert names(editor) == before  # the cell shows the stored name again

    add(editor, qtbot, "שני")
    assert shown_error(editor) is None  # the message goes away with the next successful edit
    rename(editor, qtbot, "שני", "ראשון")
    assert shown_error(editor) == DUPLICATE
    assert names(editor) == [*before, "שני"]


def test_move_buttons_follow_the_selection(page, qtbot):
    editor = page.editors["branch"]
    assert not editor.up_button.isEnabled() and not editor.archive_button.isEnabled()
    for name in ("א", "ב", "ג"):
        add(editor, qtbot, name)
    pick(editor, "א")
    assert not editor.up_button.isEnabled() and editor.down_button.isEnabled()
    pick(editor, "ג")
    assert editor.up_button.isEnabled() and not editor.down_button.isEnabled()


def test_selection_is_kept_when_the_page_refreshes(page, ctx, qtbot):
    editor = page.editors["priority"]
    pick(editor, "רגילה")
    selected = editor.current_id()
    ctx.repo.add_item("priority", "זמנית")
    settle(qtbot)
    assert editor.current_id() == selected
    ctx.refresh()
    assert editor.current_id() == selected


def test_typed_text_survives_a_refresh(page, ctx):
    editor = page.editors["branch"]
    editor.name_edit.setText("עוד לא נשמר")
    ctx.refresh()
    assert editor.name_edit.text() == "עוד לא נשמר"


def test_keyboard_enter_adds_and_escape_clears(page, qtbot):
    editor = page.editors["branch"]
    editor.name_edit.setFocus()
    editor.name_edit.setText("מחלקה מהמקלדת")
    qtbot.keyClick(editor.name_edit, Qt.Key.Key_Return)
    settle(qtbot)
    assert names(editor) == ["מחלקה מהמקלדת"]
    editor.name_edit.setText("טיוטה")
    qtbot.keyClick(editor.name_edit, Qt.Key.Key_Escape)
    assert editor.name_edit.text() == ""


def test_in_place_rename_with_the_real_editor(page, qtbot):
    editor = page.editors["priority"]
    row = names(editor).index("נמוכה")
    editor.table.setCurrentCell(row, 0)
    editor.table.editItem(editor.table.item(row, 0))
    line = editor.table.viewport().findChild(QLineEdit)
    line.setText("זניחה")
    qtbot.keyClick(line, Qt.Key.Key_Return)
    settle(qtbot)
    assert names(editor)[-1] == "זניחה"

    editor.table.editItem(editor.table.item(row, 0))
    line = editor.table.viewport().findChild(QLineEdit)
    line.setText("לא יישמר")
    qtbot.keyClick(line, Qt.Key.Key_Escape)  # Esc cancels the edit
    settle(qtbot)
    assert names(editor)[-1] == "זניחה"


def test_hebrew_names_are_kept_exactly(page, ctx, qtbot):
    editor = page.editors["subject"]
    odd = ["שָׁלוֹם עוֹלָם", "ךםןףץ וכל האותיות הסופיות", "מעבדת PCR (שלב 2)"]
    for name in odd:
        add(editor, qtbot, name)
    add(editor, qtbot, "   עם רווחים   ")
    assert names(editor) == [*odd, "עם רווחים"]
    assert [i["name"] for i in ctx.repo.list_items("subject")] == names(editor)
    add(editor, qtbot, "שלום עולם")  # another spelling of the same words is a different name
    assert shown_error(editor) is None


def test_usage_column_counts_tasks(page, ctx, qtbot):
    repo = ctx.repo
    editor = page.editors["task_type"]
    first = type_id(repo, "רכש")
    for title in ("א", "ב"):
        repo.save_task({"title": title, "type_id": first}, [], [])
    repo.save_task({"title": "ג", "type_id": type_id(repo, "תחזוקה")}, [], [])
    ctx.refresh()
    usage = {name: editor.table.item(row, editor.table.columnCount() - 2).text() for row, name in enumerate(names(editor))}
    assert usage["רכש"] == "בשימוש ב־2 משימות"
    assert usage["תחזוקה"] == "בשימוש במשימה אחת"
    assert usage["מנהלה"] == "לא בשימוש"


def test_archiving_an_item_in_use_asks_first(page, ctx, qtbot, dialogs):
    repo = ctx.repo
    editor = page.editors["task_type"]
    used = type_id(repo, "רכש")
    task = repo.save_task({"title": "הזמנת חומרים", "type_id": used}, [], [])
    pick(editor, "רכש")

    dialogs.expect("ask", False)  # the user says no
    editor.archive_button.click()
    settle(qtbot)
    assert "בשימוש במשימה אחת" in dialogs.texts("ask")[0]
    assert [t["archived"] for t in repo.list_items("task_type", True) if t["id"] == used] == [0]
    assert "רכש" in names(editor)

    dialogs.expect("ask", True)  # the user says yes
    editor.archive_button.click()
    settle(qtbot)
    assert "רכש" not in names(editor)
    assert [t["archived"] for t in repo.list_items("task_type", True) if t["id"] == used] == [1]
    assert repo.get_task(task)["type_id"] == used  # the existing task keeps its type
    assert ctx.tasks()[0].type_name == "רכש"
    assert len(dialogs.calls) == 2


# ------------------------------------------------------------------------------------------------ people


def test_people_units_are_optional_and_persisted(page, ctx, qtbot):
    repo = ctx.repo
    branch = repo.add_item("branch", "ענף צפון")
    department = repo.add_item("department", "מחלקת מחקר")
    group = repo.add_item("grp", "קבוצת תאים")
    ctx.refresh()
    editor = page.editors["person"]
    assert not editor.up_button.isVisible() and not editor.down_button.isVisible()  # people are alphabetical

    add(editor, qtbot, "יוסי לוי")  # no unit at all
    add(
        editor, qtbot, "דנה כהן", branch_id=branch, department_id=department, group_id=group
    )
    people = {p["name"]: p for p in repo.list_people()}
    assert (people["יוסי לוי"]["branch_id"], people["יוסי לוי"]["department_id"]) == (None, None)
    assert [people["דנה כהן"][k] for k in ("branch_id", "department_id", "group_id")] == [branch, department, group]
    assert names(editor) == ["דנה כהן", "יוסי לוי"]  # alphabetical

    row = names(editor).index("יוסי לוי")
    combo = editor.table.cellWidget(row, 2)
    combo.setCurrentIndex(combo.findData(department))
    settle(qtbot)
    assert repo.list_people()[1]["department_id"] == department
    assert editor.table.cellWidget(names(editor).index("יוסי לוי"), 2).currentData() == department
    combo = editor.table.cellWidget(names(editor).index("יוסי לוי"), 2)
    combo.setCurrentIndex(combo.findData(None))  # back to "no department"
    settle(qtbot)
    assert [p for p in repo.list_people() if p["name"] == "יוסי לוי"][0]["department_id"] is None


def test_unit_columns_are_as_wide_as_the_names_in_them(page, ctx, qtbot):
    repo = ctx.repo
    long_name = "מחלקת אלקטרו־אופטיקה ומערכות לייזר"
    unit = repo.add_item("department", long_name)
    repo.add_person("אורי", department_id=unit)
    repo.add_person("דנה")
    editor = open_section(page, "אנשים")
    editor.reload()
    qtbot.wait(20)  # the cell widgets get their size when the table lays out
    for row in range(editor.table.rowCount()):  # every combo of the column has the room of the widest name
        combo = editor.table.cellWidget(row, 2)
        assert combo.width() == editor.table.columnWidth(2) - 16  # the 8 px cell padding on both sides
    assert editor.table.columnWidth(2) >= editor.table.fontMetrics().horizontalAdvance(long_name) + 44


def test_people_can_be_renamed_and_archived(page, ctx, qtbot, dialogs):
    repo = ctx.repo
    editor = page.editors["person"]
    add(editor, qtbot, "אבי")
    add(editor, qtbot, "בני")
    rename(editor, qtbot, "בני", "אבי")
    assert shown_error(editor) == DUPLICATE
    rename(editor, qtbot, "בני", "גלית")
    assert sorted(p["name"] for p in repo.list_people()) == ["אבי", "גלית"]

    person = next(p["id"] for p in repo.list_people() if p["name"] == "אבי")
    repo.save_task({"title": "משימה", "responsible_id": person}, [], [])
    ctx.refresh()
    pick(editor, "אבי")
    dialogs.expect("ask", True)
    editor.archive_button.click()
    settle(qtbot)
    assert "בשימוש במשימה אחת" in dialogs.texts("ask")[0]
    assert [p["name"] for p in repo.list_people()] == ["גלית"]
    assert repo.get_task(1)["responsible_id"] == person


def test_a_person_keeps_a_unit_that_was_archived_later(page, ctx, qtbot):
    repo = ctx.repo
    old = repo.add_item("branch", "ענף ישן")
    repo.add_item("branch", "ענף חדש")
    repo.add_person("מיכל", branch_id=old)
    repo.set_archived("branch", old, True)
    ctx.refresh()
    editor = page.editors["person"]
    combo = editor.table.cellWidget(0, 1)
    assert combo.currentData() == old and combo.currentText() == "ענף ישן (בארכיון)"
    assert [combo.itemText(i) for i in range(combo.count())] == ["ללא ענף", "ענף ישן (בארכיון)", "ענף חדש"]
    offered = editor.inputs["branch_id"]  # a new person can only be given an active unit
    assert [offered.itemText(i) for i in range(offered.count())] == ["ללא ענף", "ענף חדש"]


# ------------------------------------------------------------------------------------------------ projects


def test_project_folder_is_typed_browsed_and_opened_on_request(page, ctx, qtbot, dialogs, monkeypatch):
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    repo = ctx.repo
    editor = page.editors["project"]
    field = editor.inputs["folder"]
    assert not field.open_button.isEnabled()  # nothing to open yet

    field.edit.setText(r"D:\מחקר\Proj A")
    add(editor, qtbot, "פרויקט אלפא")
    assert repo.list_items("project")[0]["folder"] == r"D:\מחקר\Proj A"
    assert field.text() == ""  # ready for the next project

    add(editor, qtbot, "פרויקט בטא")  # a project without a folder
    assert opened == []  # reading and drawing the page never opens a folder

    row = names(editor).index("פרויקט בטא")
    cell = editor.table.cellWidget(row, 1)
    assert not cell.open_button.isEnabled()
    dialogs.expect("pick_folder", r"E:\Data\Beta")
    cell.browse_button.click()
    settle(qtbot)
    assert dialogs.calls[0][0] == "pick_folder"
    assert [p["folder"] for p in repo.list_items("project")] == [r"D:\מחקר\Proj A", r"E:\Data\Beta"]

    cell = editor.table.cellWidget(row, 1)
    cell.edit.setText(r"  F:\Typed\Path  ")
    cell.edit.editingFinished.emit()
    settle(qtbot)
    assert repo.list_items("project")[1]["folder"] == r"F:\Typed\Path"  # trimmed

    editor.table.cellWidget(row, 1).open_button.click()
    assert opened == [r"F:\Typed\Path"]


def test_cancelling_the_folder_picker_changes_nothing(page, ctx, qtbot, dialogs):
    editor = page.editors["project"]
    add(editor, qtbot, "פרויקט")
    dialogs.expect("pick_folder", None)
    editor.table.cellWidget(0, 1).browse_button.click()
    settle(qtbot)
    assert ctx.repo.list_items("project")[0]["folder"] == ""


# ------------------------------------------------------------------------------------------------ default steps


def steps_shown(steps):
    return [steps.table.item(row, 1).text() for row in range(steps.table.rowCount())]


def choose_type(steps, name):
    steps.type_combo.setCurrentIndex(steps.type_combo.findText(name))


def test_default_steps_are_shown_in_order_per_type(page):
    steps = open_section(page, "שלבי ברירת מחדל")
    assert steps_shown(steps) == []  # the first type has no steps
    choose_type(steps, db.EXPERIMENT_TYPE)
    assert steps_shown(steps) == list(db.EXPERIMENT_STEPS)
    assert [steps.table.item(row, 0).text() for row in range(6)] == ["1", "2", "3", "4", "5", "6"]
    assert "אינו משנה משימות שכבר נוצרו" in " ".join(label.text() for label in steps.findChildren(QLabel))


def test_default_steps_add_edit_remove_reorder_are_saved_in_order(page, ctx, qtbot):
    repo = ctx.repo
    steps = open_section(page, "שלבי ברירת מחדל")
    choose_type(steps, "מנהלה")
    tid = steps.type_combo.currentData()
    for title in ("ראשון", "שני", "שלישי"):
        steps.step_edit.setText(title)
        steps.add_button.click()
        settle(qtbot)
    assert repo.type_steps(tid) == ["ראשון", "שני", "שלישי"]
    assert steps.table.currentRow() == 2  # the new step is selected

    steps.table.item(1, 1).setText("שני - ערוך")
    settle(qtbot)
    assert repo.type_steps(tid) == ["ראשון", "שני - ערוך", "שלישי"]

    steps.table.setCurrentCell(2, 0)
    steps.up_button.click()
    settle(qtbot)
    assert repo.type_steps(tid) == ["ראשון", "שלישי", "שני - ערוך"]
    assert steps.table.currentRow() == 1
    steps.table.setCurrentCell(0, 0)
    steps.down_button.click()
    settle(qtbot)
    assert repo.type_steps(tid) == ["שלישי", "ראשון", "שני - ערוך"]
    assert steps_shown(steps) == repo.type_steps(tid)

    steps.table.setCurrentCell(1, 0)
    steps.remove_button.click()
    settle(qtbot)
    assert repo.type_steps(tid) == ["שלישי", "שני - ערוך"]
    assert steps.table.currentRow() == 1  # the next step is selected


def test_default_steps_refuse_an_empty_title(page, ctx, qtbot):
    repo = ctx.repo
    steps = open_section(page, "שלבי ברירת מחדל")
    choose_type(steps, db.EXPERIMENT_TYPE)
    tid = steps.type_combo.currentData()
    steps.step_edit.setText("   ")
    steps.add_button.click()
    assert shown_error(steps) == "שם השלב הוא שדה חובה"
    steps.table.item(0, 1).setText("")
    settle(qtbot)
    assert shown_error(steps) == "שם השלב הוא שדה חובה"
    assert repo.type_steps(tid) == list(db.EXPERIMENT_STEPS)
    assert steps_shown(steps) == list(db.EXPERIMENT_STEPS)  # the cell shows the stored title again


def test_changing_default_steps_never_changes_existing_tasks(page, ctx, qtbot):
    repo = ctx.repo
    tid = type_id(repo, db.EXPERIMENT_TYPE)
    task = repo.save_task(
        {"title": "ניסוי", "type_id": tid}, [], [{"title": t, "done": i == 0} for i, t in enumerate(db.EXPERIMENT_STEPS)]
    )
    steps = open_section(page, "שלבי ברירת מחדל")
    choose_type(steps, db.EXPERIMENT_TYPE)
    steps.table.setCurrentCell(0, 0)
    steps.remove_button.click()
    steps.step_edit.setText("שלב חדש")
    steps.add_button.click()
    settle(qtbot)
    assert repo.type_steps(tid)[0] == "תכנון הניסוי" and repo.type_steps(tid)[-1] == "שלב חדש"
    assert [s["title"] for s in repo.get_task(task)["steps"]] == list(db.EXPERIMENT_STEPS)
    assert repo.get_task(task)["steps"][0]["done"] is True


def test_steps_follow_the_active_task_types(page, ctx, qtbot):
    repo = ctx.repo
    steps = open_section(page, "שלבי ברירת מחדל")
    archived = type_id(repo, "מנהלה")
    repo.set_archived("task_type", archived, True)
    settle(qtbot)
    assert steps.type_combo.findText("מנהלה") == -1
    for table in ("task_type",):
        for item in repo.list_items(table):
            repo.set_archived(table, item["id"], True)
    settle(qtbot)
    assert not steps.add_button.isEnabled() and steps.table.rowCount() == 0
    assert "אין סוגי משימות פעילים" in steps.hint.text()


def test_empty_lists_say_what_to_do_next(page, qtbot):
    steps = open_section(page, "שלבי ברירת מחדל")
    assert "אין עדיין שלבי ברירת מחדל" in steps.hint.text()
    assert "אינו משנה משימות שכבר נוצרו" in steps.hint.text()
    choose_type(steps, db.EXPERIMENT_TYPE)
    assert "אין עדיין" not in steps.hint.text()

    open_section(page, "נושאים ותתי־נושאים")
    subtopics = page.editors["subtopic"]
    assert not subtopics.isEnabled() and "יש לבחור נושא" in subtopics.hint.text()  # not "add the first one"
    add(page.editors["subject"], qtbot, "ביולוגיה")
    assert "אפשר להוסיף" in subtopics.hint.text()  # a subject is chosen: now the list is simply empty
    assert "אין עדיין פריטים" in open_section(page, "אנשים").hint.text()


# ------------------------------------------------------------------------------------------------ subjects


def test_subtopics_belong_to_the_selected_subject(page, ctx, qtbot):
    repo = ctx.repo
    subjects, subtopics = page.editors["subject"], page.editors["subtopic"]
    assert not subtopics.isEnabled()  # no subject chosen yet
    add(subjects, qtbot, "ביולוגיה")
    add(subjects, qtbot, "כימיה")
    assert subjects.table.currentRow() == 1 and subtopics.isEnabled()  # the new subject is selected

    pick(subjects, "ביולוגיה")
    assert names(subtopics) == []
    add(subtopics, qtbot, "תאים")
    add(subtopics, qtbot, "חלבונים")
    assert names(subtopics) == ["תאים", "חלבונים"]
    pick(subjects, "כימיה")
    assert names(subtopics) == []
    add(subtopics, qtbot, "תאים")  # the same name under another subject is fine
    assert shown_error(subtopics) is None
    add(subtopics, qtbot, "תאים")
    assert shown_error(subtopics) == DUPLICATE
    chemistry = subjects.current_id()
    assert [s["name"] for s in repo.list_subtopics(chemistry)] == ["תאים"]

    pick(subjects, "ביולוגיה")
    pick(subtopics, "חלבונים")
    subtopics.up_button.click()
    settle(qtbot)
    assert names(subtopics) == ["חלבונים", "תאים"]
    rename(subtopics, qtbot, "תאים", "")
    assert shown_error(subtopics) == EMPTY_NAME


def test_subtopic_title_names_the_subject_and_usage_is_counted(page, ctx, qtbot, dialogs):
    repo = ctx.repo
    subject = repo.add_item("subject", "פיזיקה")
    sub = repo.add_subtopic(subject, "אופטיקה")
    repo.save_task({"title": "מדידה", "subject_id": subject, "subtopic_id": sub}, [], [])
    ctx.refresh()
    section = open_section(page, "נושאים ותתי־נושאים")
    assert "יש לבחור נושא" in section.subtopics_title.text()
    pick(page.editors["subject"], "פיזיקה")
    assert "פיזיקה" in section.subtopics_title.text()
    subtopics = page.editors["subtopic"]
    assert subtopics.table.item(0, 1).text() == "בשימוש במשימה אחת"
    pick(subtopics, "אופטיקה")
    dialogs.expect("ask", True)
    subtopics.archive_button.click()
    settle(qtbot)
    assert repo.list_subtopics(subject) == []
    assert repo.get_task(1)["subtopic_id"] == sub


# ------------------------------------------------------------------------------------------------ statuses


def kind_combo(editor, name, column=1):
    return editor.table.cellWidget(names(editor).index(name), column)


def test_status_kind_is_chosen_and_changed(page, ctx, qtbot):
    repo = ctx.repo
    editor = page.editors["status"]
    kinds = [editor.inputs["kind"].itemText(i) for i in range(editor.inputs["kind"].count())]
    assert kinds == list(logic.KIND_LABELS.values())
    add(editor, qtbot, "בבדיקה", kind="waiting")
    assert [s["kind"] for s in repo.list_items("status") if s["name"] == "בבדיקה"] == ["waiting"]
    combo = kind_combo(editor, "בבדיקה")
    assert combo.currentText() == "ממתין"
    combo.setCurrentIndex(combo.findData("blocked"))
    settle(qtbot)
    assert [s["kind"] for s in repo.list_items("status") if s["name"] == "בבדיקה"] == ["blocked"]


@pytest.mark.parametrize(("name", "kind"), [("הושלם", "done"), ("טרם החל", "not_started")])
def test_the_last_done_and_not_started_status_cannot_be_archived_or_changed(page, ctx, qtbot, name, kind):
    repo = ctx.repo
    editor = page.editors["status"]
    status_id = next(s["id"] for s in repo.list_items("status") if s["name"] == name)
    with pytest.raises(UserError) as refused:
        repo.set_archived("status", status_id, True)
    message = str(refused.value)  # the page shows the message of the repository as it is
    assert logic.KIND_LABELS[kind] in message
    pick(editor, name)
    editor.archive_button.click()
    settle(qtbot)
    assert shown_error(editor) == message
    assert name in names(editor)
    assert [s["archived"] for s in repo.list_items("status", True) if s["name"] == name] == [0]

    combo = kind_combo(editor, name)
    combo.setCurrentIndex(combo.findData("in_progress"))
    settle(qtbot)
    assert shown_error(editor) == message
    assert [s["kind"] for s in repo.list_items("status") if s["name"] == name] == [kind]
    assert kind_combo(editor, name).currentData() == kind  # the combo shows the stored kind again


@pytest.mark.parametrize(("name", "kind"), [("הושלם", "done"), ("טרם החל", "not_started")])
def test_another_status_of_the_kind_allows_archiving_the_first(page, ctx, qtbot, name, kind):
    repo = ctx.repo
    editor = page.editors["status"]
    add(editor, qtbot, "גיבוי", kind=kind)
    pick(editor, name)
    editor.archive_button.click()
    settle(qtbot)
    assert shown_error(editor) is None
    assert name not in names(editor)
    pick(editor, "גיבוי")  # now it is the last one
    editor.archive_button.click()
    settle(qtbot)
    assert shown_error(editor) is not None and "גיבוי" in names(editor)
    editor.show_archived.setChecked(True)
    pick(editor, name)
    editor.archive_button.click()  # restoring is always allowed
    settle(qtbot)
    assert [s["archived"] for s in repo.list_items("status", True) if s["name"] == name] == [0]


def test_other_statuses_can_be_archived_freely(page, ctx, qtbot):
    editor = page.editors["status"]
    pick(editor, "ממתין")
    editor.archive_button.click()
    settle(qtbot)
    assert shown_error(editor) is None and "ממתין" not in names(editor)


# ------------------------------------------------------------------------------------------------ priorities


def test_priority_order_is_the_importance(page, ctx, qtbot):
    repo = ctx.repo
    editor = page.editors["priority"]
    assert names(editor) == ["קריטית", "גבוהה", "רגילה", "נמוכה"]  # the first is the most important
    low = next(p["id"] for p in repo.list_items("priority") if p["name"] == "נמוכה")
    repo.save_task({"title": "משימה", "priority_id": low}, [], [])
    assert ctx.tasks()[0].priority_rank == 4
    pick(editor, "נמוכה")
    for _ in range(3):
        editor.up_button.click()
        settle(qtbot)
    assert names(editor)[0] == "נמוכה"
    assert ctx.tasks()[0].priority_rank == 1


# ------------------------------------------------------------------------------------------------ urgency


def rule_keys(urgency):
    return [urgency.rules.item(i).data(Qt.ItemDataRole.UserRole) for i in range(urgency.rules.count())]


def checked(urgency):
    return [
        urgency.rules.item(i).data(Qt.ItemDataRole.UserRole)
        for i in range(urgency.rules.count())
        if urgency.rules.item(i).checkState() == Qt.CheckState.Checked
    ]


def make_tasks(repo):
    """Three open tasks whose urgent order depends on the rules."""
    today = date.today()
    priorities = {p["name"]: p["id"] for p in repo.list_items("priority")}
    for title, priority, days in (("רחוקה וקריטית", "קריטית", 10), ("מאוחרת ונמוכה", "נמוכה", -5), ("קרובה וגבוהה", "גבוהה", 1)):
        repo.save_task(
            {"title": title, "priority_id": priorities[priority], "current_due": (today + timedelta(days=days)).isoformat()},
            [],
            [],
        )


def urgent_titles(ctx):
    rows = logic.urgent_tasks(ctx.tasks(), ctx.repo.urgency_rules(), ctx.repo.urgent_limit())
    return [r.title for r in rows]


def test_urgency_lists_every_criterion_enabled_ones_first(page, ctx):
    urgency = open_section(page, "כללי דחיפות")
    assert rule_keys(urgency) == [*logic.DEFAULT_URGENCY, "created", "status"]
    assert checked(urgency) == logic.DEFAULT_URGENCY
    assert [urgency.rules.item(i).text().split(". ")[-1] for i in range(6)] == list(logic.URGENCY_CRITERIA.values())[:6]
    assert set(rule_keys(urgency)) == set(logic.URGENCY_CRITERIA)
    assert urgency.limit_box.value() == logic.DEFAULT_URGENT_LIMIT
    assert (urgency.limit_box.minimum(), urgency.limit_box.maximum()) == (3, 30)
    assert "משימות באיחור קודם, ואז עדיפות" in urgency.preview.text()


def test_urgency_rules_are_persisted_and_change_the_urgent_order(page, ctx, qtbot):
    repo = ctx.repo
    make_tasks(repo)
    assert urgent_titles(ctx) == ["מאוחרת ונמוכה", "רחוקה וקריטית", "קרובה וגבוהה"]  # overdue first, then priority
    urgency = open_section(page, "כללי דחיפות")
    for key in ("overdue", "overdue_days", "days_left"):  # leave only the priority
        urgency.rules.item(rule_keys(urgency).index(key)).setCheckState(Qt.CheckState.Unchecked)
        settle(qtbot)
    assert repo.urgency_rules() == ["priority"]
    assert checked(urgency) == ["priority"]
    assert rule_keys(urgency)[0] == "priority"
    assert urgent_titles(ctx) == ["רחוקה וקריטית", "קרובה וגבוהה", "מאוחרת ונמוכה"]
    assert urgency.preview.text().startswith("סדר הרשימה הדחופה: עדיפות")

    urgency.rules.item(rule_keys(urgency).index("days_left")).setCheckState(Qt.CheckState.Checked)
    settle(qtbot)
    assert repo.urgency_rules() == ["priority", "days_left"]  # a newly enabled rule is the least important
    urgency.rules.setCurrentRow(1)
    urgency.up_button.click()
    settle(qtbot)
    assert repo.urgency_rules() == ["days_left", "priority"]
    assert urgency.rules.currentItem().data(Qt.ItemDataRole.UserRole) == "days_left"  # the selection follows it
    assert urgent_titles(ctx) == ["מאוחרת ונמוכה", "קרובה וגבוהה", "רחוקה וקריטית"]
    urgency.down_button.click()
    settle(qtbot)
    assert repo.urgency_rules() == ["priority", "days_left"]


def test_urgency_move_buttons_only_work_on_enabled_rules(page, qtbot):
    urgency = open_section(page, "כללי דחיפות")
    urgency.rules.setCurrentRow(0)
    assert not urgency.up_button.isEnabled() and urgency.down_button.isEnabled()
    urgency.rules.setCurrentRow(3)
    assert urgency.up_button.isEnabled() and not urgency.down_button.isEnabled()  # the last enabled rule
    urgency.rules.setCurrentRow(5)  # a rule that is not used
    assert not urgency.up_button.isEnabled() and not urgency.down_button.isEnabled()


def test_urgency_with_no_rule_is_explained(page, ctx, qtbot):
    urgency = open_section(page, "כללי דחיפות")
    for key in list(logic.DEFAULT_URGENCY):
        urgency.rules.item(rule_keys(urgency).index(key)).setCheckState(Qt.CheckState.Unchecked)
        settle(qtbot)
    assert ctx.repo.urgency_rules() == []
    assert "אין כללים פעילים" in urgency.preview.text()


def test_urgent_count_and_restore_defaults(page, ctx, qtbot):
    repo = ctx.repo
    urgency = open_section(page, "כללי דחיפות")
    urgency.limit_box.setValue(12)
    settle(qtbot)
    assert repo.urgent_limit() == 12
    urgency.limit_box.setValue(100)
    assert urgency.limit_box.value() == 30
    urgency.limit_box.setValue(0)
    assert urgency.limit_box.value() == 3
    settle(qtbot)
    assert repo.urgent_limit() == 3

    urgency.rules.item(0).setCheckState(Qt.CheckState.Unchecked)
    settle(qtbot)
    assert repo.urgency_rules() != logic.DEFAULT_URGENCY
    urgency.restore_button.click()
    settle(qtbot)
    assert repo.urgency_rules() == logic.DEFAULT_URGENCY
    assert repo.urgent_limit() == logic.DEFAULT_URGENT_LIMIT
    assert urgency.limit_box.value() == logic.DEFAULT_URGENT_LIMIT
    assert checked(urgency) == logic.DEFAULT_URGENCY


# ------------------------------------------------------------------------------------------------ warnings


def test_warning_days_are_persisted_and_change_the_deadline_states(page, ctx, qtbot):
    repo = ctx.repo
    warnings = open_section(page, "התראות ומועדי יעד")
    assert warnings.days_box.value() == 3 and (warnings.days_box.minimum(), warnings.days_box.maximum()) == (0, 60)
    due = (date.today() + timedelta(days=5)).isoformat()
    in_progress = next(s["id"] for s in repo.list_items("status") if s["name"] == "בתהליך")
    repo.save_task({"title": "בעוד חמישה ימים", "current_due": due, "status_id": in_progress}, [], [])
    settle(qtbot)
    assert ctx.tasks()[0].deadline == logic.DEADLINE_OK

    warnings.days_box.setValue(7)
    settle(qtbot)
    assert repo.warn_days() == 7
    assert ctx.tasks()[0].deadline == logic.DEADLINE_SOON  # after the refresh
    assert "7 ימים" in warnings.details[logic.DEADLINE_SOON].text()
    warnings.days_box.setValue(0)
    settle(qtbot)
    assert repo.warn_days() == 0 and ctx.tasks()[0].deadline == logic.DEADLINE_OK
    assert warnings.details[logic.DEADLINE_SOON].text() == "מועד היעד הוא היום"
    warnings.days_box.setValue(99)
    assert warnings.days_box.value() == 60


def test_legend_shows_the_four_colours_with_their_texts(page):
    warnings = open_section(page, "התראות ומועדי יעד")
    texts = [label.text() for label in warnings.findChildren(QLabel)]
    for state in (logic.DEADLINE_OK, logic.DEADLINE_SOON, logic.DEADLINE_OVERDUE, logic.DEADLINE_NONE):
        assert logic.DEADLINE_LABELS[state] in texts
    assert any("משימות שהושלמו או בוטלו אינן מייצרות התראות" in text for text in texts)


def test_completed_and_cancelled_tasks_never_warn(ctx):
    repo = ctx.repo
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    for kind in ("done", "cancelled"):
        status = next(s["id"] for s in repo.list_items("status") if s["kind"] == kind)
        repo.save_task({"title": kind, "current_due": yesterday, "status_id": status}, [], [])
    assert {row.deadline for row in ctx.tasks()} == {logic.DEADLINE_CLOSED}


# ------------------------------------------------------------------------------------------------ paths


def fake_excel_ui(monkeypatch, calls):
    module = types.ModuleType("researchmanager.ui.excel_ui")
    module.refresh_workbook_dialog = lambda ctx, parent: calls.append((ctx, parent))
    monkeypatch.setitem(sys.modules, "researchmanager.ui.excel_ui", module)
    monkeypatch.setattr(sys.modules["researchmanager.ui"], "excel_ui", module, raising=False)


def test_paths_are_shown_left_to_right(page, ctx):
    paths = open_section(page, "נתיבים ותיקיות")
    ws = ctx.workspace
    labels = paths.findChildren(widgets.LtrLabel)
    assert [label.text() for label in labels] == [str(ws.folder), str(ws.db_path), str(ws.backup_dir), str(ws.workbook_path)]
    assert all(label.layoutDirection() == Qt.LayoutDirection.LeftToRight for label in labels)
    assert paths.name_edit.text() == ws.name


def test_workspace_name_is_edited_in_place(page, ctx, qtbot):
    paths = open_section(page, "נתיבים ותיקיות")
    paths.name_edit.setText("  מעבדת הניסויים  ")
    paths.name_edit.editingFinished.emit()
    settle(qtbot)
    assert ctx.repo.workspace_name() == "מעבדת הניסויים" and ctx.workspace.name == "מעבדת הניסויים"
    paths.name_edit.setText("   ")
    paths.name_edit.editingFinished.emit()
    settle(qtbot)
    assert shown_error(paths) == EMPTY_NAME
    assert paths.name_edit.text() == "מעבדת הניסויים"


def test_workbook_state_and_refresh_button(page, ctx, qtbot, monkeypatch):
    calls = []
    fake_excel_ui(monkeypatch, calls)
    paths = open_section(page, "נתיבים ותיקיות")
    assert paths.workbook_status.text().startswith("חוברת העבודה לא מעודכנת")

    ctx.workspace.prefs["workbook"] = {"signature": "x", "refreshed_at": "2026-12-10T14:30:00", "stale": False}
    ctx.refresh()
    assert paths.workbook_status.text().startswith("חוברת העבודה מעודכנת")
    assert "10/12/2026 14:30" in paths.workbook_status.text()

    ctx.repo.add_item("branch", "שינוי כלשהו")  # any change makes the workbook out of date again
    settle(qtbot)
    assert paths.workbook_status.text().startswith("חוברת העבודה לא מעודכנת")

    paths.workbook_button.click()
    assert calls == [(ctx, paths)]


def test_refresh_button_redraws_the_state_after_the_dialog(page, ctx, monkeypatch):
    def refreshed(context, parent):
        context.workspace.prefs["workbook"] = {"signature": "y", "refreshed_at": "2026-12-11T09:05:00", "stale": False}

    module = types.ModuleType("researchmanager.ui.excel_ui")
    module.refresh_workbook_dialog = refreshed
    monkeypatch.setitem(sys.modules, "researchmanager.ui.excel_ui", module)
    monkeypatch.setattr(sys.modules["researchmanager.ui"], "excel_ui", module, raising=False)
    paths = open_section(page, "נתיבים ותיקיות")
    paths.workbook_button.click()
    assert paths.workbook_status.text().startswith("חוברת העבודה מעודכנת") and "11/12/2026 09:05" in paths.workbook_status.text()


def test_open_folder_buttons_use_explorer_on_request(page, ctx, monkeypatch):
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    paths = open_section(page, "נתיבים ותיקיות")
    assert opened == []
    paths.open_folder_button.click()
    paths.open_backups_button.click()
    assert opened == [str(ctx.workspace.folder), str(ctx.workspace.backup_dir)]


def test_backup_now_creates_a_file_and_lists_it(page, ctx, qtbot):
    ws = ctx.workspace
    paths = open_section(page, "נתיבים ותיקיות")
    assert paths.backups.rowCount() == 0 and workspace.list_backups(ws) == []
    paths.backup_button.click()
    files = workspace.list_backups(ws)
    assert len(files) == 1 and files[0].is_file() and files[0].stat().st_size > 0
    assert paths.backups.rowCount() == 1
    strip = lambda text: text.strip("\u2066\u2069")  # noqa: E731
    assert strip(paths.backups.item(0, 0).text()) == files[0].name
    assert re.fullmatch(r"\d+ KB|[\d.]+ MB", strip(paths.backups.item(0, 1).text()))
    assert re.fullmatch(r"\d\d/\d\d/\d{4} \d\d:\d\d", strip(paths.backups.item(0, 2).text()))
    assert paths.backups.currentRow() == 0
    sqlite_ok = workspace.db.is_intact(files[0])
    assert sqlite_ok


def test_a_failed_backup_is_shown_inline(page, monkeypatch):
    def refuse(ws):
        raise UserError("לא ניתן ליצור גיבוי של מסד הנתונים. ייתכן שאין מקום פנוי בדיסק")

    monkeypatch.setattr(settings_page.workspace, "backup_now", refuse)
    paths = open_section(page, "נתיבים ותיקיות")
    paths.backup_button.click()
    assert "לא ניתן ליצור גיבוי" in shown_error(paths)
    assert paths.backups.rowCount() == 0


# ------------------------------------------------------------------------------------------------ display


def test_display_columns_default_to_the_table_defaults(page):
    display = open_section(page, "תצוגה")
    assert list(display.checks) == [c[0] for c in COLUMNS]
    assert [box.text() for box in display.checks.values()] == [c[1] for c in COLUMNS]
    assert {key for key, box in display.checks.items() if box.isChecked()} == {c[0] for c in COLUMNS if c[2]}
    assert display.group_combo.currentData() == "department"
    assert [display.group_combo.itemText(i) for i in range(display.group_combo.count())] == [g[0] for g in logic.GROUPINGS.values()]


def test_display_preferences_are_written_to_workspace_json(page, ctx, qtbot):
    ws = ctx.workspace
    display = open_section(page, "תצוגה")
    changes = []
    ctx.prefs_changed.connect(lambda: changes.append(1))
    display.checks["branch"].setChecked(True)
    display.checks["progress"].setChecked(False)
    display.group_combo.setCurrentIndex(display.group_combo.findData("status"))
    wanted = [c[0] for c in COLUMNS if (c[2] or c[0] == "branch") and c[0] != "progress"]
    assert ws.prefs["task_columns"] == wanted and ws.prefs["group_by"] == "status"
    on_disk = json.loads((ws.folder / workspace.PREFS_NAME).read_text(encoding="utf-8"))
    assert on_disk["task_columns"] == wanted and on_disk["group_by"] == "status"
    assert len(changes) >= 3  # the other pages are told

    reopened = workspace.open_workspace(str(ws.folder))  # a later session reads the same file
    try:
        other = SettingsPage(AppContext(reopened))
        qtbot.addWidget(other)
        assert [key for key, box in other.display.checks.items() if box.isChecked()] == wanted
        assert other.display.group_combo.currentData() == "status"
    finally:
        reopened.close()


def test_at_least_one_column_stays_visible(page, ctx, qtbot):
    display = open_section(page, "תצוגה")
    for key in list(display.checks):
        if key != "id":
            display.checks[key].setChecked(False)
    settle(qtbot)
    assert ctx.workspace.prefs["task_columns"] == ["id"]
    display.checks["id"].setChecked(False)
    settle(qtbot)
    assert shown_error(display) == "יש להשאיר לפחות עמודה אחת מוצגת"
    assert ctx.workspace.prefs["task_columns"] == ["id"]
    assert display.checks["id"].isChecked()


def test_display_settings_and_the_pages_stay_in_step(ctx):
    """Found by the QA pass: Settings > Display changed nothing live and the two column choosers overwrote each
    other. Now one preference store tells every page (AppContext.set_pref)."""
    from researchmanager.ui.dashboard import DashboardPage
    from researchmanager.ui.tasks_page import TasksPage

    page, tasks, dashboard = SettingsPage(ctx), TasksPage(ctx), DashboardPage(ctx)
    display = open_section(page, "תצוגה")

    display.checks["type"].setChecked(True)  # settings -> tasks table
    assert "type" in tasks.table.visible_columns()
    display.group_combo.setCurrentIndex(display.group_combo.findData("project"))  # settings -> chart
    assert dashboard.group_combo.currentData() == "project"

    tasks._column_actions["branch"].setChecked(True)  # tasks-page menu -> settings, nothing is lost
    assert display.checks["branch"].isChecked() and display.checks["type"].isChecked()
    assert {"type", "branch"} <= set(ctx.workspace.prefs["task_columns"])

    dashboard.group_combo.setCurrentIndex(dashboard.group_combo.findData("status"))  # chart -> settings
    assert display.group_combo.currentData() == "status" and ctx.workspace.prefs["group_by"] == "status"
