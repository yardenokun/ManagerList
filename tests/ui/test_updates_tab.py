"""UpdatesTab and its place in the task form: adding, the two views (by date, by step), the filter, editing, deleting,
the steps that are not stored yet or were removed, and the journal being independent of the form's save and cancel.
Real repository on a synthetic workspace; message boxes are patched (see conftest)."""

from __future__ import annotations

from datetime import date

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QContextMenuEvent, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QToolButton

from manager_ist.ui import updates_tab
from manager_ist.ui.app import COLORS
from manager_ist.ui.task_dialog import TaskDialog
from manager_ist.ui.updates_tab import UpdatesTab

TODAY = date(2026, 12, 14)
WHOLE = "המשימה כולה"
REMOVED = " (שלב שהוסר)"


# ------------------------------------------------------------------------------------------------ helpers


@pytest.fixture
def work(ctx) -> dict:
    """A saved task with the steps "איסוף" and "ניתוח" (they run in parallel), "דוח", and a cross-cutting folder."""
    ctx.set_today(TODAY)
    steps = [{"title": "איסוף"}, {"title": "ניתוח"}, {"title": "דוח"}, {"title": "תיקיית גיבוי", "kind": "folder"}]
    task_id = ctx.repo.save_task({"title": "מחקר"}, [], steps)
    stored = {step["title"]: step["id"] for step in ctx.repo.get_task(task_id)["steps"]}
    return {"id": task_id, **stored}


def make_tab(ctx, qtbot, task_id: int | None) -> UpdatesTab:
    tab = UpdatesTab(ctx)
    qtbot.addWidget(tab)
    tab.load(task_id)
    if task_id is not None:
        tab.set_steps(ctx.repo.get_task(task_id)["steps"])
    return tab


def new_dialog(ctx, qtbot, task_id: int | None = None) -> TaskDialog:
    ctx.set_today(TODAY)
    dlg = TaskDialog(ctx, task_id)
    qtbot.addWidget(dlg)
    return dlg


def pick(combo, text: str) -> None:
    index = combo.findText(text)
    assert index >= 0, f"{text!r} is not offered: {[combo.itemText(i) for i in range(combo.count())]}"
    combo.setCurrentIndex(index)


def offered(combo) -> list[str]:
    return [combo.itemText(i) for i in range(combo.count())]


def write(tab: UpdatesTab, text: str) -> None:
    """Types `text` in the box of the tab, one key per character (QTest.keyClicks cannot type Hebrew), and presses Enter."""
    tab.text.clear()
    for char in text:
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QApplication.sendEvent(tab.text, QKeyEvent(kind, 0, Qt.KeyboardModifier.NoModifier, char))
    QTest.keyClick(tab.text, Qt.Key.Key_Return)


def type_step(dlg: TaskDialog, title: str) -> None:
    """A new step typed in the steps list of the form (the typing ended as a click elsewhere ends it)."""
    dlg.steps.add_button.click()
    dlg.steps.list.indexWidget(dlg.steps.list.currentIndex()).setText(title)
    dlg.steps.commit_edit()


def table_rows(tab: UpdatesTab) -> list[list[str]]:
    table = tab.table
    return [[table.item(row, column).text() for column in range(3)] for row in range(table.rowCount())]


def tree_rows(tab: UpdatesTab) -> list[tuple[str, list[tuple[str, str]]]]:
    tree = tab.tree
    groups = []
    for index in range(tree.topLevelItemCount()):
        group = tree.topLevelItem(index)
        groups.append((group.text(0), [(group.child(i).text(0), group.child(i).text(1)) for i in range(group.childCount())]))
    return groups


def stored(ctx, task_id: int) -> list[tuple[str, str, int | None]]:
    """(day, text, step id) of the stored updates, in the order of the repository."""
    return [(u["day"], u["text"], u["step_id"]) for u in ctx.repo.task_updates(task_id)]


def trigger(menu: QMenu, text: str) -> None:
    action = next(action for action in menu.actions() if action.text() == text)
    action.trigger()


def second_task(ctx) -> int:
    return ctx.repo.save_task({"title": "משימה אחרת"}, [], [{"title": "שלב של אחרת"}])


# ------------------------------------------------------------------------------------------------ adding


def test_a_typed_update_is_added_with_enter_to_the_whole_task(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    tab.show()
    qtbot.waitExposed(tab)
    assert tab.day_edit.date_iso() == TODAY.isoformat()  # the day of the context, not of the machine
    tab.text.setFocus()
    write(tab, "הנתונים הגיעו")
    assert stored(ctx, work["id"]) == [(TODAY.isoformat(), "הנתונים הגיעו", None)]
    assert tab.text.text() == "" and tab.error.isHidden()
    qtbot.waitUntil(tab.text.hasFocus)  # ready for the next one
    assert table_rows(tab) == [["14/12/2026", WHOLE, "הנתונים הגיעו"]]
    assert tab.count_label.text() == "עדכון אחד"


def test_the_add_button_adds_an_update_of_a_step_and_the_day_and_the_step_stay(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    pick(tab.step_combo, "ניתוח")
    tab.day_edit.set_date_iso("2026-12-09")
    tab.text.setText("ממתין לאישור")
    with qtbot.waitSignal(tab.counted) as counted:
        tab.add_button.click()
    assert counted.args == [1]
    assert stored(ctx, work["id"]) == [("2026-12-09", "ממתין לאישור", work["ניתוח"])]
    assert tab.step_combo.currentText() == "ניתוח" and tab.day_edit.date_iso() == "2026-12-09"
    assert table_rows(tab) == [["09/12/2026", "ניתוח", "ממתין לאישור"]]


def test_both_views_show_the_new_update(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    tab.by_step_button.click()
    pick(tab.step_combo, "איסוף")
    write(tab, "התחלנו")
    assert tree_rows(tab)[1] == ("איסוף · עדכון אחד, האחרון 14/12/2026", [("14/12/2026", "התחלנו")])
    tab.by_date_button.click()
    assert table_rows(tab) == [["14/12/2026", "איסוף", "התחלנו"]]


def test_an_empty_text_is_refused_in_red_and_adds_nothing(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    write(tab, "   ")
    assert not tab.error.isHidden() and tab.error.text()
    assert stored(ctx, work["id"]) == []
    write(tab, "תקין")
    assert tab.error.isHidden() and len(stored(ctx, work["id"])) == 1


def test_an_empty_day_is_refused(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    tab.day_edit.set_date_iso(None)
    write(tab, "בלי תאריך")
    assert tab.error.text() == updates_tab.NO_DAY and stored(ctx, work["id"]) == []


def test_a_task_that_is_not_saved_has_no_updates_and_takes_none(ctx, qtbot):
    tab = make_tab(ctx, qtbot, None)
    for widget in (tab.step_combo, tab.day_edit, tab.text, tab.add_button):
        assert not widget.isEnabled()
    assert tab.note.text() == "אפשר להוסיף עדכונים אחרי שמירת המשימה" and not tab.note.isHidden()
    assert tab.table.rowCount() == 0 and tab.count_label.text() == "אין עדכונים"


def test_a_saved_task_says_that_updates_are_kept_at_once(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    assert tab.note.isHidden()  # the line is only for a task that is not saved yet
    for widget in (tab.text, tab.add_button):
        assert widget.toolTip() == "עדכונים נשמרים מיד, גם אם תבטל את שינויי הטופס"
    assert all(widget.isEnabled() for widget in (tab.step_combo, tab.day_edit, tab.text, tab.add_button))


def test_the_choices_are_the_whole_task_and_the_steps_and_not_the_folder(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    assert offered(tab.step_combo) == [WHOLE, "איסוף", "ניתוח", "דוח"]
    assert tab.step_combo.currentText() == WHOLE


def test_a_step_that_is_not_stored_yet_is_shown_greyed_with_a_tooltip(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    stored_steps = ctx.repo.get_task(work["id"])["steps"]
    tab.set_steps([*stored_steps, {"title": "שלב חדש", "kind": "step"}])
    new = tab.step_combo.findText("שלב חדש")
    assert new >= 0 and not tab.step_combo.model().item(new).isEnabled()
    assert tab.step_combo.itemData(new, Qt.ItemDataRole.ToolTipRole) == "יופיע כאן אחרי שמירת המשימה"
    assert tab.step_combo.model().item(tab.step_combo.findText("דוח")).isEnabled()
    tab.select_step(None)
    assert tab.step_combo.currentText() == WHOLE


def test_set_steps_keeps_the_choice_of_a_step_that_is_still_there(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    pick(tab.step_combo, "ניתוח")
    steps = ctx.repo.get_task(work["id"])["steps"]
    tab.set_steps([{**step, "title": step["title"] + " 2"} if step["title"] == "ניתוח" else step for step in steps])
    assert tab.step_combo.currentText() == "ניתוח 2"
    tab.set_steps([step for step in steps if step["title"] != "ניתוח"])  # gone from the form: back to the whole task
    assert tab.step_combo.currentText() == WHOLE


def test_select_step_presets_a_stored_step_only(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    tab.select_step(work["דוח"])
    assert tab.step_combo.currentText() == "דוח"
    tab.select_step(987654)  # not a step of the form: nothing changes
    assert tab.step_combo.currentText() == "דוח"
    tab.select_step(work["תיקיית גיבוי"])  # a folder is not a step
    assert tab.step_combo.currentText() == "דוח"


def test_no_stray_latin_letters_in_the_tab(ctx, work, qtbot, latin_leftovers):
    tab = make_tab(ctx, qtbot, work["id"])
    tab.by_step_button.click()
    assert latin_leftovers(tab) == []


# ------------------------------------------------------------------------------------------------ the two views


def seed(ctx, work) -> None:
    """Updates of two parallel steps and of the whole task on several days (two on one day)."""
    repo, task_id = ctx.repo, work["id"]
    repo.add_update(task_id, "הוחלט על שיטה", "2026-12-01")
    repo.add_update(task_id, "המדגם הגיע", "2026-12-10", work["איסוף"])
    repo.add_update(task_id, "התחלנו לנתח", "2026-12-12", work["ניתוח"])
    repo.add_update(task_id, "חסר חלק מהמדגם", "2026-12-12", work["איסוף"])
    repo.add_update(task_id, "אושר מול הלקוח", "2026-12-14")


def test_the_date_view_is_one_list_newest_day_first(ctx, work, qtbot):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    assert table_rows(tab) == [
        ["14/12/2026", WHOLE, "אושר מול הלקוח"],
        ["12/12/2026", "איסוף", "חסר חלק מהמדגם"],  # entered after "התחלנו לנתח": first among the same day
        ["12/12/2026", "ניתוח", "התחלנו לנתח"],
        ["10/12/2026", "איסוף", "המדגם הגיע"],
        ["01/12/2026", WHOLE, "הוחלט על שיטה"],
    ]
    assert tab.count_label.text() == "5 עדכונים"


def test_the_step_view_shows_every_step_at_once_also_the_ones_without_updates(ctx, work, qtbot):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    tab.by_step_button.click()
    assert tab.pages.currentWidget() is tab.tree and tab.by_step_button.isChecked()
    assert tree_rows(tab) == [
        (f"{WHOLE} · 2 עדכונים, האחרון 14/12/2026", [("14/12/2026", "אושר מול הלקוח"), ("01/12/2026", "הוחלט על שיטה")]),
        ("איסוף · 2 עדכונים, האחרון 12/12/2026", [("12/12/2026", "חסר חלק מהמדגם"), ("10/12/2026", "המדגם הגיע")]),
        ("ניתוח · עדכון אחד, האחרון 12/12/2026", [("12/12/2026", "התחלנו לנתח")]),
        ("דוח · אין עדכונים", []),  # a step nobody wrote about is there too
    ]
    assert all(tab.tree.topLevelItem(i).isExpanded() for i in range(4))  # parallel steps are compared at a glance
    assert tab.count_label.text() == "5 עדכונים"
    tab.by_date_button.click()
    assert tab.pages.currentWidget() is tab.table and len(table_rows(tab)) == 5


def test_an_empty_task_shows_its_steps_with_no_updates(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    tab.by_step_button.click()
    assert [heading for heading, _rows in tree_rows(tab)] == [
        f"{WHOLE} · אין עדכונים", "איסוף · אין עדכונים", "ניתוח · אין עדכונים", "דוח · אין עדכונים",
    ]
    assert tab.count_label.text() == "אין עדכונים"


def test_the_filter_narrows_both_views_and_the_count(ctx, work, qtbot):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    assert offered(tab.filter_combo) == ["הכל", WHOLE, "איסוף", "ניתוח", "דוח"]
    pick(tab.filter_combo, "איסוף")
    assert [row[2] for row in table_rows(tab)] == ["חסר חלק מהמדגם", "המדגם הגיע"] and tab.count_label.text() == "2 עדכונים"
    tab.by_step_button.click()
    assert [heading for heading, _rows in tree_rows(tab)] == ["איסוף · 2 עדכונים, האחרון 12/12/2026"]
    pick(tab.filter_combo, WHOLE)
    assert [heading for heading, _rows in tree_rows(tab)] == [f"{WHOLE} · 2 עדכונים, האחרון 14/12/2026"]
    pick(tab.filter_combo, "דוח")
    assert tree_rows(tab) == [("דוח · אין עדכונים", [])] and tab.count_label.text() == "אין עדכונים"
    tab.by_date_button.click()
    assert table_rows(tab) == []
    pick(tab.filter_combo, "הכל")
    assert len(table_rows(tab)) == 5


def test_the_filter_stays_when_an_update_is_added(ctx, work, qtbot):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    pick(tab.filter_combo, "ניתוח")
    pick(tab.step_combo, "ניתוח")
    write(tab, "נמצאה תבנית")
    assert tab.filter_combo.currentText() == "ניתוח"
    assert [row[2] for row in table_rows(tab)] == ["נמצאה תבנית", "התחלנו לנתח"]


def test_the_whole_task_is_muted_in_the_date_view(ctx, work, qtbot):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    whole, step = tab.table.item(0, 1), tab.table.item(1, 1)
    assert whole.foreground().color().name().lower() == COLORS["muted"].lower()
    assert step.foreground().style() == Qt.BrushStyle.NoBrush  # the colour of the text of the theme


def test_a_long_update_wraps_and_makes_its_row_taller_in_both_views(ctx, work, qtbot):
    long = "הנתונים הגיעו וצריך לבדוק את כל מה שכתוב בהם ולוודא שהכול תקין. " * 3
    ctx.repo.add_update(work["id"], "קצר", "2026-12-13")
    ctx.repo.add_update(work["id"], long, "2026-12-12")
    tab = make_tab(ctx, qtbot, work["id"])
    tab.resize(560, 500)
    tab.show()
    qtbot.waitExposed(tab)
    assert tab.table.rowHeight(1) > 2 * tab.table.rowHeight(0)
    tab.by_step_button.click()
    group = tab.tree.topLevelItem(0)
    short, tall = (tab.tree.visualItemRect(group.child(i)).height() for i in (0, 1))
    assert tall > 2 * short


# ------------------------------------------------------------------------------------------------ editing


def test_enter_on_a_row_edits_it_and_the_view_follows(ctx, work, qtbot, modal):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    tab.table.setCurrentCell(3, 0)  # "המדגם הגיע", step איסוף, 10/12
    seen = {}

    def fill(form) -> None:
        seen.update(day=form.day_edit.date_iso(), step=form.step_combo.currentText(), text=form.text_edit.toPlainText(),
                    steps=offered(form.step_combo), title=form.windowTitle())  # fmt: skip
        form.text_edit.setPlainText("המדגם הגיע במלואו")
        form.day_edit.set_date_iso("2026-12-13")
        pick(form.step_combo, "ניתוח")
        form.accept()

    modal(fill)
    QTest.keyClick(tab.table, Qt.Key.Key_Return)
    assert seen == {"day": "2026-12-10", "step": "איסוף", "text": "המדגם הגיע", "steps": [WHOLE, "איסוף", "ניתוח", "דוח"],
                    "title": "עריכת עדכון"}  # fmt: skip
    assert (("2026-12-13", "המדגם הגיע במלואו", work["ניתוח"])) in stored(ctx, work["id"])
    assert table_rows(tab)[1] == ["13/12/2026", "ניתוח", "המדגם הגיע במלואו"]
    assert len(table_rows(tab)) == 5


def test_a_double_click_on_a_row_opens_the_same_form(ctx, work, qtbot, modal):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    tab.resize(700, 500)
    tab.show()
    qtbot.waitExposed(tab)
    opened = []
    modal(lambda form: (opened.append(form.text_edit.toPlainText()), form.reject()))
    centre = tab.table.visualItemRect(tab.table.item(0, 2)).center()
    QTest.mouseClick(tab.table.viewport(), Qt.MouseButton.LeftButton, pos=centre)  # the first click of the two
    QTest.mouseDClick(tab.table.viewport(), Qt.MouseButton.LeftButton, pos=centre)
    assert opened == ["אושר מול הלקוח"]
    assert len(stored(ctx, work["id"])) == 5  # cancelled: nothing changed


def test_the_menu_has_edit_and_delete_and_edit_works_in_the_step_view(ctx, work, qtbot, modal):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    tab.by_step_button.click()
    update = next(u for u in ctx.repo.task_updates(work["id"]) if u["text"] == "התחלנו לנתח")
    menu = tab.row_menu(update)
    assert [action.text() for action in menu.actions()] == ["עריכה...", "מחיקה..."]
    modal(lambda form: (form.text_edit.setPlainText("ניתוח התחיל"), form.accept()))
    trigger(menu, "עריכה...")
    assert tree_rows(tab)[2] == ("ניתוח · עדכון אחד, האחרון 12/12/2026", [("12/12/2026", "ניתוח התחיל")])


def test_a_group_title_cannot_be_edited_or_deleted(ctx, work, qtbot, monkeypatch, dialogs):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    tab.by_step_button.click()
    opened = []
    monkeypatch.setattr(updates_tab._EditDialog, "exec", lambda form: opened.append(form.text_edit.toPlainText()) or 0)
    tab.tree.setCurrentItem(tab.tree.topLevelItem(1))  # the title of "איסוף"
    QTest.keyClick(tab.tree, Qt.Key.Key_Return)
    QTest.keyClick(tab.tree, Qt.Key.Key_Delete)  # a question that was not expected would fail the test
    assert opened == [] and dialogs.calls == [] and len(stored(ctx, work["id"])) == 5
    tab.tree.setCurrentItem(tab.tree.topLevelItem(1).child(0))  # an update of it: Enter opens the form
    QTest.keyClick(tab.tree, Qt.Key.Key_Return)
    assert opened == ["חסר חלק מהמדגם"]


def test_the_edit_form_refuses_an_empty_text_or_day(ctx, work, qtbot, modal):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    states = []

    def look(form) -> None:
        states.append(form.ok_button.isEnabled())
        form.text_edit.setPlainText("  ")
        states.append(form.ok_button.isEnabled())
        form.text_edit.setPlainText("טקסט")
        form.day_edit.set_date_iso(None)
        states.append(form.ok_button.isEnabled())
        form.day_edit.set_date_iso("2026-12-02")
        states.append(form.ok_button.isEnabled())
        form.reject()

    modal(look)
    tab.edit(tab._updates[0])
    assert states == [True, False, False, True]


def test_an_update_of_a_removed_step_stays_with_it_when_edited(ctx, work, qtbot, modal):
    ctx.repo.add_update(work["id"], "נאסף חצי", "2026-12-10", work["איסוף"])
    steps = [step for step in ctx.repo.get_task(work["id"])["steps"] if step["title"] != "איסוף"]
    ctx.repo.save_task({"id": work["id"], "title": "מחקר"}, [], steps)
    tab = make_tab(ctx, qtbot, work["id"])
    assert table_rows(tab) == [["10/12/2026", "איסוף" + REMOVED, "נאסף חצי"]]
    seen = {}

    def fill(form) -> None:
        seen.update(steps=offered(form.step_combo), chosen=form.step_combo.currentText())
        form.text_edit.setPlainText("נאסף חצי, והשאר בדרך")
        form.accept()

    modal(fill)
    tab.edit(tab._updates[0])
    assert seen == {"steps": ["איסוף" + REMOVED, "ניתוח", "דוח"], "chosen": "איסוף" + REMOVED}  # it cannot go back to the task
    assert table_rows(tab) == [["10/12/2026", "איסוף" + REMOVED, "נאסף חצי, והשאר בדרך"]]


def test_the_removed_steps_are_the_last_groups_of_the_step_view_and_in_the_filter(ctx, work, qtbot):
    ctx.repo.add_update(work["id"], "נאסף חצי", "2026-12-10", work["איסוף"])
    steps = [step for step in ctx.repo.get_task(work["id"])["steps"] if step["title"] != "איסוף"]
    ctx.repo.save_task({"id": work["id"], "title": "מחקר"}, [], steps)
    tab = make_tab(ctx, qtbot, work["id"])
    assert offered(tab.filter_combo) == ["הכל", WHOLE, "ניתוח", "דוח", "איסוף" + REMOVED]
    tab.by_step_button.click()
    assert tree_rows(tab)[-1] == (f"איסוף{REMOVED} · עדכון אחד, האחרון 10/12/2026", [("10/12/2026", "נאסף חצי")])
    assert [heading.split(" · ")[0] for heading, _rows in tree_rows(tab)] == [WHOLE, "ניתוח", "דוח", "איסוף" + REMOVED]
    pick(tab.filter_combo, "איסוף" + REMOVED)
    assert [heading for heading, _rows in tree_rows(tab)] == [f"איסוף{REMOVED} · עדכון אחד, האחרון 10/12/2026"]


# ------------------------------------------------------------------------------------------------ deleting


def test_delete_asks_first_and_cancel_keeps_the_update(ctx, work, qtbot, dialogs):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    update = tab._updates[1]  # 12/12, איסוף
    dialogs.expect("ask", False)
    trigger(tab.row_menu(update), "מחיקה...")
    text, _args, kwargs = dialogs.texts("ask")[0], dialogs.calls[0][1], dialogs.calls[0][2]
    assert text.startswith("למחוק את העדכון מתאריך 12/12/2026?") and "חסר חלק מהמדגם" in text
    assert kwargs == {"yes": "מחיקה", "no": "ביטול"}  # "ביטול" is the default of widgets.ask
    assert len(stored(ctx, work["id"])) == 5 and len(table_rows(tab)) == 5


def test_delete_removes_the_update_after_a_yes_and_both_views_follow(ctx, work, qtbot, dialogs):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    dialogs.expect("ask", True)
    with qtbot.waitSignal(tab.counted) as counted:
        trigger(tab.row_menu(tab._updates[1]), "מחיקה...")
    assert counted.args == [4]
    assert "חסר חלק מהמדגם" not in [text for _day, text, _step in stored(ctx, work["id"])]
    assert len(table_rows(tab)) == 4 and tab.count_label.text() == "4 עדכונים"
    tab.by_step_button.click()
    assert tree_rows(tab)[1] == ("איסוף · עדכון אחד, האחרון 10/12/2026", [("10/12/2026", "המדגם הגיע")])


def test_the_delete_key_deletes_the_selected_update_after_a_question(ctx, work, qtbot, dialogs):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    tab.table.setCurrentCell(0, 0)
    dialogs.expect("ask", False, True)
    QTest.keyClick(tab.table, Qt.Key.Key_Delete)
    assert len(stored(ctx, work["id"])) == 5
    QTest.keyClick(tab.table, Qt.Key.Key_Delete)
    assert len(stored(ctx, work["id"])) == 4 and len(dialogs.texts("ask")) == 2
    assert "אושר מול הלקוח" not in [text for _day, text, _step in stored(ctx, work["id"])]


def test_a_long_update_is_quoted_cut_in_the_question(ctx, work, qtbot, dialogs):
    ctx.repo.add_update(work["id"], "א" * 300, "2026-12-12")
    tab = make_tab(ctx, qtbot, work["id"])
    dialogs.expect("ask", False)
    trigger(tab.row_menu(tab._updates[0]), "מחיקה...")
    assert dialogs.texts("ask")[0].endswith("א" * updates_tab.LAST_TEXT + "...")


def test_the_right_mouse_button_and_the_menu_key_open_the_menu_of_the_row(ctx, work, qtbot, monkeypatch):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    tab.resize(700, 500)
    tab.show()
    qtbot.waitExposed(tab)
    shown = []
    real_menu = tab.row_menu

    class Spy:  # the real menu would block the test: this one only says what it would have shown
        def __init__(self, update):
            self.menu = real_menu(update)

        def exec(self, _position) -> None:
            shown.append([action.text() for action in self.menu.actions()])

        def deleteLater(self) -> None:
            self.menu.deleteLater()

    monkeypatch.setattr(tab, "row_menu", Spy)
    viewport = tab.table.viewport()
    spot = tab.table.visualItemRect(tab.table.item(2, 2)).center()
    QApplication.sendEvent(viewport, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, spot, viewport.mapToGlobal(spot)))
    assert shown == [["עריכה...", "מחיקה..."]] and tab.table.currentRow() == 2
    tab.table.setCurrentCell(0, 0)
    QApplication.sendEvent(tab.table, QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, QPoint(5, 5), tab.mapToGlobal(QPoint(5, 5))))
    assert len(shown) == 2
    blank = QPoint(viewport.width() - 3, viewport.height() - 3)  # below the rows: nothing to edit
    QApplication.sendEvent(viewport, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, blank, viewport.mapToGlobal(blank)))
    assert len(shown) == 2


def test_the_toggle_buttons_are_exclusive_and_the_first_is_the_default(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    assert tab.by_date_button.isChecked() and not tab.by_step_button.isChecked()
    assert isinstance(tab.by_date_button, QToolButton)
    tab.by_step_button.click()
    assert tab.by_step_button.isChecked() and not tab.by_date_button.isChecked()
    assert [tab.by_date_button.text(), tab.by_step_button.text()] == ["לפי תאריך", "לפי שלב"]


# ------------------------------------------------------------------------------------------------ in the task form


def test_the_form_has_the_updates_tab_after_the_others_with_the_count(ctx, work, qtbot):
    dlg = new_dialog(ctx, qtbot, work["id"])
    tabs = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
    assert tabs == ["תיאור", "אחריות", "תאריכים", "עדכונים"]
    seed(ctx, work)
    dlg = new_dialog(ctx, qtbot, work["id"])
    assert dlg.tabs.tabText(3) == "עדכונים (5)"
    dlg.tabs.setCurrentWidget(dlg.updates)
    dlg.updates.text.setText("אחד נוסף")
    dlg.updates.add_button.click()
    assert dlg.tabs.tabText(3) == "עדכונים (6)"


def test_a_new_task_in_the_form_cannot_take_updates_yet_and_shows_its_steps(ctx, qtbot):
    dlg = new_dialog(ctx, qtbot)
    assert dlg.tabs.tabText(3) == "עדכונים" and not dlg.updates.add_button.isEnabled()
    type_step(dlg, "שלב ראשון")
    dlg.updates.by_step_button.click()
    assert tree_rows(dlg.updates)[-1] == ("שלב ראשון · אין עדכונים", [])
    dlg.title.setText("חדשה")
    dlg.save_button.click()
    task_id = dlg.saved_ids[0]
    reopened = new_dialog(ctx, qtbot, task_id)
    assert reopened.updates.add_button.isEnabled() and "שלב ראשון" in offered(reopened.updates.step_combo)


def test_a_step_added_in_the_form_is_greyed_until_the_task_is_saved(ctx, work, qtbot):
    dlg = new_dialog(ctx, qtbot, work["id"])
    type_step(dlg, "שלב טרי")
    combo = dlg.updates.step_combo
    assert offered(combo) == [WHOLE, "איסוף", "ניתוח", "דוח", "שלב טרי"]
    assert [combo.model().item(i).isEnabled() for i in range(5)] == [True, True, True, True, False]
    dlg.save_button.click()
    reopened = new_dialog(ctx, qtbot, work["id"])
    assert all(reopened.updates.step_combo.model().item(i).isEnabled() for i in range(5))


def test_selecting_a_saved_step_in_the_steps_list_presets_the_choice(ctx, work, qtbot):
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.steps.list.setCurrentRow(1)
    assert dlg.updates.step_combo.currentText() == "ניתוח"
    pick(dlg.updates.step_combo, "דוח")  # the user chooses otherwise: it stays until another step is selected
    assert dlg.updates.step_combo.currentText() == "דוח"
    type_step(dlg, "שלב טרי")  # selected, but it is not stored: nothing changes
    assert dlg.updates.step_combo.currentText() == "דוח"
    dlg.steps.list.setCurrentRow(0)
    assert dlg.updates.step_combo.currentText() == "איסוף"


def test_the_steps_list_carries_the_id_of_a_stored_step_and_a_new_step_has_none(ctx, work, qtbot):
    dlg = new_dialog(ctx, qtbot, work["id"])
    type_step(dlg, "שלב טרי")
    assert {step["title"]: step.get("id") for step in dlg.steps.steps()} == {
        "איסוף": work["איסוף"], "ניתוח": work["ניתוח"], "דוח": work["דוח"], "תיקיית גיבוי": work["תיקיית גיבוי"],
        "שלב טרי": None,
    }
    assert "id" not in next(step for step in dlg.steps.steps() if step["title"] == "שלב טרי")
    dlg.steps.list.item(0).setText("איסוף נתונים")  # a rename does not take the id away
    assert dlg.steps.steps()[0]["id"] == work["איסוף"]


def test_renaming_a_step_in_the_form_keeps_its_updates_attached(ctx, work, qtbot):
    seed(ctx, work)
    before = stored(ctx, work["id"])
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.steps.list.item(0).setText("איסוף נתונים")  # the rename shows in the tab at once
    assert "איסוף נתונים" in offered(dlg.updates.step_combo)
    assert table_rows(dlg.updates)[1][1] == "איסוף נתונים"
    dlg.save_button.click()
    assert stored(ctx, work["id"]) == before  # the same updates on the same steps
    again = new_dialog(ctx, qtbot, work["id"])
    assert [row[1] for row in table_rows(again.updates)] == [WHOLE, "איסוף נתונים", "ניתוח", "איסוף נתונים", WHOLE]
    assert not any(u["step_removed"] for u in ctx.repo.task_updates(work["id"]))


def test_moving_and_ticking_steps_keeps_their_updates_attached(ctx, work, qtbot):
    seed(ctx, work)
    before = stored(ctx, work["id"])
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.steps.list.setCurrentRow(2)
    dlg.steps.move(-2)  # "דוח" first
    dlg.steps.list.item(1).setCheckState(Qt.CheckState.Checked)  # "איסוף" done
    dlg.save_button.click()
    assert stored(ctx, work["id"]) == before


def test_removing_a_step_then_saving_shows_its_updates_as_removed_in_both_views(ctx, work, qtbot, dialogs):
    seed(ctx, work)
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.steps.list.setCurrentRow(1)  # "ניתוח"
    dialogs.expect("ask", True)
    dlg.steps.remove()
    dlg.save_button.click()
    again = new_dialog(ctx, qtbot, work["id"])
    assert ["ניתוח" + REMOVED, "התחלנו לנתח"] == [table_rows(again.updates)[2][1], table_rows(again.updates)[2][2]]
    again.updates.by_step_button.click()
    assert [heading.split(" · ")[0] for heading, _rows in tree_rows(again.updates)] == [
        WHOLE, "איסוף", "דוח", "ניתוח" + REMOVED,
    ]
    assert tree_rows(again.updates)[-1][1] == [("12/12/2026", "התחלנו לנתח")]
    assert "ניתוח" + REMOVED in offered(again.updates.filter_combo)
    assert "ניתוח" not in offered(again.updates.step_combo)


def test_saving_the_form_twice_neither_duplicates_nor_loses_updates(ctx, work, qtbot):
    seed(ctx, work)
    before = ctx.repo.task_updates(work["id"])
    for _ in range(2):
        dlg = new_dialog(ctx, qtbot, work["id"])
        dlg.save_button.click()
    assert ctx.repo.task_updates(work["id"]) == before


def test_cancelling_the_form_keeps_the_updates_added_in_it_and_it_does_not_count_as_a_change(ctx, work, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.tabs.setCurrentWidget(dlg.updates)
    pick(dlg.updates.step_combo, "איסוף")
    write(dlg.updates, "נשמר מיד")
    assert stored(ctx, work["id"]) == [(TODAY.isoformat(), "נשמר מיד", work["איסוף"])]
    dlg.cancel_button.click()  # no question: the form has no unsaved change
    assert dialogs.calls == [] and dlg.result() == dlg.DialogCode.Rejected
    assert len(stored(ctx, work["id"])) == 1
    again = new_dialog(ctx, qtbot, work["id"])
    assert table_rows(again.updates) == [["14/12/2026", "איסוף", "נשמר מיד"]]


def test_a_changed_form_still_asks_and_the_updates_survive_giving_up(ctx, work, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot, work["id"])
    write(dlg.updates, "יישאר")
    dlg.title.setText("שם חדש")
    dialogs.expect("ask", True)
    dlg.cancel_button.click()
    assert ctx.repo.get_task(work["id"])["title"] == "מחקר" and len(stored(ctx, work["id"])) == 1


def test_the_tab_is_in_the_tab_order_between_the_dates_and_the_steps(ctx, work, qtbot):
    dlg = new_dialog(ctx, qtbot, work["id"])
    updates = dlg.updates
    walked, widget = [], updates.step_combo
    while widget is not dlg.steps.add_button:
        walked.append(widget)
        widget = widget.nextInFocusChain()
    own = [updates.step_combo, updates.day_edit.findChild(QToolButton), updates.text, updates.add_button,
           updates.by_date_button, updates.by_step_button, updates.filter_combo, updates.table, updates.tree]  # fmt: skip
    assert [w for w in walked if w in own] == own  # the date field itself is several widgets: its clear button is one
    after = dlg.dates["completed_date"].findChild(QToolButton).nextInFocusChain()
    while after.focusPolicy() == Qt.FocusPolicy.NoFocus:  # labels are in the chain too
        after = after.nextInFocusChain()
    assert after is updates.step_combo


def test_the_form_with_the_updates_tab_still_fits_the_smallest_window(ctx, work, qtbot):
    seed(ctx, work)
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.tabs.setCurrentWidget(dlg.updates)
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.minimumSizeHint().expandedTo(dlg.minimumSize()) == dlg.minimumSize()
    for widget in (dlg.updates.step_combo, dlg.updates.day_edit, dlg.updates.text, dlg.updates.add_button,
                   dlg.updates.by_date_button, dlg.updates.filter_combo):  # fmt: skip
        assert widget.isVisible() and widget.width() > 40, widget
    assert dlg.updates.table.viewport().height() > 60
    dlg.hide()


def test_updates_of_another_task_are_not_shown(ctx, work, qtbot):
    ctx.repo.add_update(second_task(ctx), "של אחרת", "2026-12-01")
    tab = make_tab(ctx, qtbot, work["id"])
    assert table_rows(tab) == [] and tab.count_label.text() == "אין עדכונים"


# ------------------------------------------------------------------------------------------------ text typed and not added


def test_saving_the_form_adds_the_update_that_was_typed_and_not_added_once(ctx, work, qtbot):
    dlg = new_dialog(ctx, qtbot, work["id"])
    pick(dlg.updates.step_combo, "איסוף")
    dlg.updates.text.setText("נכתב ולא נוסף")
    assert dlg.updates.has_pending()
    dlg.save_button.click()
    assert dlg.saved_ids == [work["id"]]
    assert stored(ctx, work["id"]) == [(TODAY.isoformat(), "נכתב ולא נוסף", work["איסוף"])]  # once, on the chosen step


def test_ctrl_enter_in_the_box_adds_the_update_once_and_saves_the_form(ctx, work, qtbot):
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.updates.text.setText("בשמירה מהירה")
    QTest.keyClick(dlg.updates.text, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert dlg.saved_ids == [work["id"]]
    assert [text for _day, text, _step in stored(ctx, work["id"])] == ["בשמירה מהירה"]


def test_a_pending_update_that_cannot_be_added_stops_the_save_and_shows_why(ctx, work, qtbot):
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.title.setText("שם חדש")
    dlg.updates.day_edit.set_date_iso(None)
    dlg.updates.text.setText("בלי תאריך")
    dlg.save_button.click()
    assert dlg.saved_ids == [] and dlg.isModal() and ctx.repo.get_task(work["id"])["title"] == "מחקר"
    assert stored(ctx, work["id"]) == []
    assert dlg.tabs.currentWidget() is dlg.updates and dlg.updates.error.text() == updates_tab.NO_DAY
    assert not dlg.updates.error.isHidden() and dlg.updates.text.text() == "בלי תאריך"  # nothing is lost
    dlg.updates.day_edit.set_date_iso("2026-12-01")  # the user mends it and saves again
    dlg.save_button.click()
    assert dlg.saved_ids == [work["id"]] and ctx.repo.get_task(work["id"])["title"] == "שם חדש"
    assert stored(ctx, work["id"]) == [("2026-12-01", "בלי תאריך", None)]


def test_add_pending_does_nothing_for_an_empty_or_blank_box(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    assert not tab.has_pending() and tab.add_pending()
    tab.text.setText("   ")
    assert not tab.has_pending() and tab.add_pending()
    assert stored(ctx, work["id"]) == [] and tab.error.isHidden()


def test_cancel_asks_about_an_update_typed_and_not_added_and_back_keeps_everything(ctx, work, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.updates.text.setText("אל תאבד")
    dialogs.expect("ask", False, False)
    with qtbot.assertNotEmitted(dlg.rejected):
        dlg.cancel_button.click()
        QTest.keyClick(dlg, Qt.Key.Key_Escape)  # Esc is the same question
    assert dialogs.texts("ask") == ["יש עדכון שנכתב ולא נוסף. לסגור בלי להוסיף אותו?"] * 2
    assert dialogs.calls[0][2] == {"yes": "סגירה בלי להוסיף", "no": "חזרה"}
    assert dlg.updates.text.text() == "אל תאבד" and stored(ctx, work["id"]) == []


def test_confirming_closes_the_form_without_adding_the_update(ctx, work, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.updates.text.setText("לא יישמר")
    dialogs.expect("ask", True)
    with qtbot.waitSignal(dlg.rejected, timeout=1000):
        dlg.cancel_button.click()
    assert stored(ctx, work["id"]) == []


def test_no_question_when_the_update_box_is_empty_or_blank(ctx, work, qtbot, dialogs):
    for text in ("", "   "):
        dlg = new_dialog(ctx, qtbot, work["id"])
        dlg.updates.text.setText(text)
        with qtbot.waitSignal(dlg.rejected, timeout=1000):
            dlg.cancel_button.click()
    assert dialogs.calls == []


def test_one_question_when_the_form_has_changes_and_an_update_is_pending(ctx, work, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.title.setText("שינוי")
    dlg.updates.text.setText("וגם עדכון")
    dialogs.expect("ask", False, True)
    with qtbot.assertNotEmitted(dlg.rejected):
        dlg.cancel_button.click()
    with qtbot.waitSignal(dlg.rejected, timeout=1000):
        dlg.cancel_button.click()
    assert len(dialogs.texts("ask")) == 2  # one question each time, not two
    assert all("שינויים שלא נשמרו" in text and "עדכון שנכתב" in text for text in dialogs.texts("ask"))
    assert dialogs.calls[0][2] == {"yes": "סגירה ללא שמירה", "no": "המשך עריכה"}
    assert stored(ctx, work["id"]) == [] and ctx.repo.get_task(work["id"])["title"] == "מחקר"


def test_a_line_break_pasted_into_the_box_is_stored_as_a_space(ctx, work, qtbot):
    tab = make_tab(ctx, qtbot, work["id"])
    tab.text.setText("שורה אחת\r\nשורה שתיים\nושלוש")
    tab.add_button.click()
    assert [text for _day, text, _step in stored(ctx, work["id"])] == ["שורה אחת שורה שתיים ושלוש"]


# ------------------------------------------------------------------------------------------------ keeping the place


def seed_many(ctx, work, count: int = 40) -> None:
    """Many updates of the whole task, one a day, so that the list needs its scroll bar."""
    for number in range(count):
        ctx.repo.add_update(work["id"], f"עדכון מספר {number}", date.fromordinal(date(2026, 11, 1).toordinal() + number))


def shown_tab(ctx, qtbot, work, by_step: bool = False) -> UpdatesTab:
    tab = make_tab(ctx, qtbot, work["id"])
    tab.resize(640, 320)
    tab.show()
    qtbot.waitExposed(tab)
    if by_step:
        tab.by_step_button.click()
    return tab


def in_view(view, item) -> bool:
    """True when the row of `item` lies inside the visible part of the list."""
    rect = view.visualItemRect(item)
    return view.viewport().rect().intersects(rect) and not rect.isEmpty()


def test_an_added_update_becomes_the_current_row_and_is_shown_in_the_date_view(ctx, work, qtbot):
    seed_many(ctx, work)
    tab = shown_tab(ctx, qtbot, work)
    bar = tab.table.verticalScrollBar()
    bar.setValue(bar.maximum())  # the user is at the bottom: the new update is at the top
    assert bar.value() > 0
    write(tab, "הכי חדש")
    new = ctx.repo.task_updates(work["id"])[0]
    assert new["text"] == "הכי חדש"
    item = tab.table.currentItem()
    assert item is not None and item.row() == 0 and tab.table.item(0, 2).text() == "הכי חדש"
    assert tab.table.selectionModel().isRowSelected(0) and in_view(tab.table, tab.table.item(0, 0))


def test_an_added_update_becomes_the_current_row_and_is_shown_in_the_step_view(ctx, work, qtbot):
    seed_many(ctx, work)
    tab = shown_tab(ctx, qtbot, work, by_step=True)
    bar = tab.tree.verticalScrollBar()
    bar.setValue(bar.maximum())
    assert bar.value() > 0
    write(tab, "הכי חדש")
    item = tab.tree.currentItem()
    assert item is not None and item.text(1) == "הכי חדש" and item.parent() is tab.tree.topLevelItem(0)
    assert in_view(tab.tree, item) and tab.tree.selectedItems() == [item]


def test_a_deleted_update_leaves_nothing_selected_in_either_view(ctx, work, qtbot, dialogs):
    seed_many(ctx, work, 8)
    tab = shown_tab(ctx, qtbot, work)
    tab.table.setCurrentCell(2, 0)
    dialogs.expect("ask", True)
    trigger(tab.row_menu(tab._updates[2]), "מחיקה...")
    assert len(table_rows(tab)) == 7
    assert tab.table.currentRow() == -1 and tab.table.selectedItems() == []  # not the update that moved up
    tab.by_step_button.click()
    child = tab.tree.topLevelItem(0).child(3)
    tab.tree.setCurrentItem(child)
    dialogs.expect("ask", True)
    trigger(tab.row_menu(tab._updates[3]), "מחיקה...")
    assert tab.tree.topLevelItem(0).childCount() == 6
    assert tab.tree.currentItem() is None and tab.tree.selectedItems() == []


def test_the_scroll_position_and_the_current_row_stay_after_an_edit_in_the_date_view(ctx, work, qtbot, modal):
    seed_many(ctx, work)
    tab = shown_tab(ctx, qtbot, work)
    bar = tab.table.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    scrolled = bar.value()
    assert scrolled > 0
    row = tab.table.rowAt(40)
    tab.table.setCurrentCell(row, 0)
    edited = tab.table.item(row, 0).data(updates_tab.ID)
    modal(lambda form: (form.text_edit.setPlainText("עדכון ששונה"), form.accept()))
    QTest.keyClick(tab.table, Qt.Key.Key_Return)
    assert bar.value() == scrolled
    assert tab.table.currentItem().data(updates_tab.ID) == edited and tab.table.currentItem().text() == tab.table.item(row, 0).text()
    assert tab.table.item(row, 2).text() == "עדכון ששונה" and tab.table.selectionModel().isRowSelected(row)


def test_the_scroll_position_and_the_current_row_stay_when_the_steps_change(ctx, work, qtbot):
    seed_many(ctx, work)
    tab = shown_tab(ctx, qtbot, work, by_step=True)
    bar = tab.tree.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    scrolled = bar.value()
    item = tab.tree.itemAt(20, 40)
    tab.tree.setCurrentItem(item)
    text = item.text(1)
    tab.set_steps(ctx.repo.get_task(work["id"])["steps"])  # what the form does when a step is renamed
    assert bar.value() == scrolled and tab.tree.currentItem().text(1) == text


def test_the_current_update_stays_current_in_the_other_view(ctx, work, qtbot):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    tab.table.setCurrentCell(3, 0)  # "המדגם הגיע"
    tab.by_step_button.click()
    assert tab.tree.currentItem().text(1) == "המדגם הגיע"
    tab.tree.setCurrentItem(tab.tree.topLevelItem(0).child(1))  # "הוחלט על שיטה"
    tab.by_date_button.click()
    assert tab.table.item(tab.table.currentRow(), 2).text() == "הוחלט על שיטה"


def test_the_rows_of_the_step_view_follow_the_width_of_the_tab(ctx, work, qtbot):
    ctx.repo.add_update(work["id"], "הנתונים הגיעו וצריך לבדוק את כל מה שכתוב בהם ולוודא שהכול תקין. " * 2, "2026-12-12")
    tab = make_tab(ctx, qtbot, work["id"])
    tab.by_step_button.click()
    tab.resize(900, 500)
    tab.show()
    qtbot.waitExposed(tab)
    row = tab.tree.topLevelItem(0).child(0)

    def height() -> int:
        return tab.tree.visualItemRect(row).height()

    wide = height()
    tab.resize(380, 500)  # a narrower dialog or splitter: the text wraps to more lines, nothing is cut
    qtbot.waitUntil(lambda: height() > wide, timeout=3000)
    narrow = height()
    tab.resize(900, 500)
    qtbot.waitUntil(lambda: height() < narrow, timeout=3000)


# ------------------------------------------------------------------------------------------------ the edit form and stale rows


def test_no_edit_form_piles_up_after_several_edits(ctx, work, qtbot, modal):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    for number in range(3):
        modal(lambda form, n=number: (form.text_edit.setPlainText(f"שונה {n}"), form.accept()) if n < 2 else form.reject())
        tab.edit(tab._updates[0])
    qtbot.wait(50)  # the forms are deleted when the event loop is reached
    assert tab.findChildren(updates_tab._EditDialog) == []
    assert tab._updates[0]["text"] == "שונה 1"


def test_an_edit_of_an_update_that_is_gone_shows_why_and_refreshes_the_list(ctx, work, qtbot, modal):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    gone = tab._updates[0]
    ctx.repo.delete_update(gone["id"])  # deleted by someone else while the tab shows it
    modal(lambda form: (form.text_edit.setPlainText("מאוחר מדי"), form.accept()))
    tab.edit(gone)
    assert not tab.error.isHidden() and tab.error.text()
    assert len(table_rows(tab)) == 4 and "אושר מול הלקוח" not in [row[2] for row in table_rows(tab)]


def test_a_delete_of_an_update_that_is_gone_shows_why_and_refreshes_the_list(ctx, work, qtbot, dialogs):
    seed(ctx, work)
    tab = make_tab(ctx, qtbot, work["id"])
    gone = tab._updates[0]
    ctx.repo.delete_update(gone["id"])
    dialogs.expect("ask", True)
    tab.delete(gone)
    assert not tab.error.isHidden() and len(table_rows(tab)) == 4


def test_removing_a_saved_step_says_that_its_updates_stay_and_a_new_step_does_not(ctx, work, qtbot, dialogs):
    dlg = new_dialog(ctx, qtbot, work["id"])
    dlg.steps.list.setCurrentRow(1)  # "ניתוח", a stored step
    dialogs.expect("ask", False, False)
    dlg.steps.remove()
    assert dialogs.texts("ask") == ['להסיר מהמשימה את השלב "ניתוח"?\n\nהעדכונים של השלב, אם יש, יישארו במשימה עם שם השלב.']
    type_step(dlg, "שלב טרי")  # made in the form: it has no updates
    dlg.steps.list.setCurrentRow(3)
    dlg.steps.remove()
    assert dialogs.texts("ask")[1] == 'להסיר מהמשימה את השלב "שלב טרי"?'
    assert len(dlg.steps.steps()) == 5  # both were kept: "ביטול"
