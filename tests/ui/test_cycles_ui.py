"""The screens of the recurring tasks and of the dates of steps: the status editor ("מחזורי"), the task dialog ("כל
כמה זמן" and "למחזור הבא"), the tasks page (menu item, button, mark in the table), the dates in the steps editor.
Real repository and real widgets; message boxes are patched (see conftest)."""

from __future__ import annotations

from datetime import date

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QStyleOptionViewItem

from manager_ist import cycles, logic
from manager_ist.ui import steps_editor, task_dialog, task_table
from manager_ist.ui.settings_page import RECURRING, SettingsPage
from manager_ist.ui.steps_editor import DONE_ON, DUE, TICKED, TYPE_STEP, StepsEditor
from manager_ist.ui.task_dialog import TaskDialog
from manager_ist.ui.tasks_page import TasksPage

TODAY = date(2026, 12, 10)
REFUSAL = 'משימה מחזורית דורשת "כל כמה זמן"'


# ------------------------------------------------------------------------------------------------ helpers


def recurring_id(ctx) -> int:
    return next(s["id"] for s in ctx.repo.list_items("status") if s["recurring"])


def plain_status(ctx, kind="in_progress") -> int:
    return next(s["id"] for s in ctx.repo.list_items("status") if s["kind"] == kind and not s["recurring"])


def recurring_task(ctx, title="חיוב חודשי", every=2, unit="month", due="2026-12-10", steps=(), **fields) -> int:
    task_id = ctx.repo.save_task(
        {"title": title, "status_id": recurring_id(ctx), "recurrence_every": every, "recurrence_unit": unit,
         "current_due": due, **fields},
        [], list(steps),
    )  # fmt: skip
    ctx.refresh()
    return task_id


def open_dialog(ctx, qtbot, task_id=None) -> TaskDialog:
    ctx.set_today(TODAY)
    dialog = TaskDialog(ctx, task_id)
    qtbot.addWidget(dialog)
    return dialog


def pick(combo, text: str) -> None:
    index = combo.findText(text)
    assert index >= 0, text
    combo.setCurrentIndex(index)


def cycle_shown(dialog) -> bool:
    return not dialog.cycle_box.isHidden() and not dialog.cycle_caption.isHidden()


# ------------------------------------------------------------------------------------------------ the status editor


@pytest.fixture
def settings(ctx, qtbot):
    page = SettingsPage(ctx)
    qtbot.addWidget(page)
    page.resize(1100, 680)
    page.show()
    return page


def kind_combo(editor, name):
    row = [editor.table.item(r, 0).text() for r in range(editor.table.rowCount())].index(name)
    return editor.table.cellWidget(row, 1)


def test_the_kind_list_of_a_status_has_a_recurring_entry_after_in_progress(settings):
    combo = settings.editors["status"].inputs["kind"]
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "טרם החל", "ממתין לאישור", "בתהליך", "מחזורי", "מעוכב", "הושלם", "בוטל",
    ]  # fmt: skip
    assert combo.itemData(3) == RECURRING


def test_the_seeded_recurring_status_shows_as_recurring_and_can_be_made_plain_and_back(settings, ctx, qtbot):
    editor = settings.editors["status"]
    combo = kind_combo(editor, "מחזורי")
    assert combo.currentText() == "מחזורי" and combo.currentData() == RECURRING
    combo.setCurrentIndex(combo.findData("blocked"))
    qtbot.wait(5)
    status = next(s for s in ctx.repo.list_items("status") if s["name"] == "מחזורי")
    assert (status["kind"], status["recurring"]) == ("blocked", 0)  # the flag goes with the kind
    again = kind_combo(editor, "מחזורי")  # the list was drawn again
    again.setCurrentIndex(again.findData(RECURRING))
    qtbot.wait(5)
    status = next(s for s in ctx.repo.list_items("status") if s["name"] == "מחזורי")
    assert (status["kind"], status["recurring"]) == ("in_progress", 1)


def test_a_status_added_as_recurring_is_an_open_status_with_the_flag(settings, ctx, qtbot):
    editor = settings.editors["status"]
    editor.inputs["kind"].setCurrentIndex(editor.inputs["kind"].findData(RECURRING))
    editor.name_edit.setText("חודשי")
    editor.add_button.click()
    qtbot.wait(5)
    status = next(s for s in ctx.repo.list_items("status") if s["name"] == "חודשי")
    assert (status["kind"], status["recurring"]) == ("in_progress", 1)
    assert kind_combo(editor, "חודשי").currentText() == "מחזורי"


def test_a_plain_status_made_recurring_becomes_in_progress(settings, ctx, qtbot):
    editor = settings.editors["status"]
    ctx.repo.add_item("status", "מעוכב אצלי", kind="blocked")
    editor.reload()
    combo = kind_combo(editor, "מעוכב אצלי")
    combo.setCurrentIndex(combo.findData(RECURRING))
    qtbot.wait(5)
    status = next(s for s in ctx.repo.list_items("status") if s["name"] == "מעוכב אצלי")
    assert (status["kind"], status["recurring"]) == ("in_progress", 1)


def test_the_section_hint_explains_the_recurring_kind(settings):
    from manager_ist.ui import settings_page

    hint = dict((title, text) for title, _icon, text in settings_page.SECTIONS)["סטטוסים"]
    assert "מחזורי" in hint and "למחזור הבא" in hint


# ------------------------------------------------------------------------------------------------ next cycle (context)


def test_next_cycle_asks_with_both_dates_and_moves_the_task(ctx, dialogs):
    ctx.set_today(TODAY)
    task_id = recurring_task(ctx, due="2026-12-10", every=2, unit="month")
    dialogs.expect("ask", True)
    assert ctx.next_cycle(task_id) is True
    assert dialogs.texts("ask") == ["מועד היעד יעבור מ־10/12/2026 ל־10/02/2027."]
    _name, _args, kwargs = dialogs.calls[0]
    assert kwargs == {"yes": "למחזור הבא", "no": "ביטול"}  # "ביטול" is the default answer of widgets.ask
    task = ctx.repo.get_task(task_id)
    assert (task["current_due"], task["original_due"]) == ("2027-02-10", "2026-12-10")


def test_next_cycle_changes_nothing_when_the_question_is_refused(ctx, dialogs):
    task_id = recurring_task(ctx)
    dialogs.expect("ask", False)
    assert ctx.next_cycle(task_id) is False
    assert ctx.repo.get_task(task_id)["current_due"] == "2026-12-10"


def test_next_cycle_shows_the_refusal_of_the_repository(ctx, dialogs):
    plain = ctx.repo.save_task({"title": "רגילה", "current_due": "2026-12-10"}, [], [])
    archived = recurring_task(ctx, "בארכיון")
    ctx.repo.set_task_archived(archived, True)
    no_date = recurring_task(ctx, "בלי תאריך", due=None)
    dialogs.expect("error", None, None, None)
    assert [ctx.next_cycle(task_id) for task_id in (plain, archived, no_date)] == [False] * 3
    assert dialogs.texts("error") == [
        "המשימה אינה מחזורית",
        "משימה בארכיון אינה עוברת למחזור הבא",
        'למשימה אין מועד יעד (תג"ב), ולכן אי אפשר להעביר אותה למחזור הבא',
    ]
    assert dialogs.texts("ask") == []  # nothing is asked about what cannot be done


# ------------------------------------------------------------------------------------------------ the task dialog


def test_the_cycle_is_shown_only_for_a_recurring_status(ctx, qtbot):
    dialog = open_dialog(ctx, qtbot)
    assert not cycle_shown(dialog)
    pick(dialog.combos["status_id"], "מחזורי")
    assert cycle_shown(dialog)
    assert dialog.cycle_every.value() == 0 and dialog.cycle_unit.currentData() is None  # nothing chosen for him
    assert [dialog.cycle_unit.itemText(i) for i in range(dialog.cycle_unit.count())] == ["", "ימים", "שבועות", "חודשים"]
    assert dialog.next_cycle_button.isHidden()  # a task that is not saved yet has no cycle to move
    pick(dialog.combos["status_id"], "בתהליך")
    assert not cycle_shown(dialog)


def test_a_missing_cycle_is_said_before_the_question_about_a_folder_and_the_cursor_goes_to_it(
    ctx, qtbot, folder_asked
):
    dialog = open_dialog(ctx, qtbot)
    dialog.title.setText("חוזרת")
    pick(dialog.combos["status_id"], "מחזורי")
    dialog.save_button.click()
    assert REFUSAL in dialog.message.text() and folder_asked == []  # no question about a folder for a save that fails
    assert dialog.focusWidget() in (dialog.cycle_every, dialog.cycle_every.lineEdit())
    dialog.cycle_every.setValue(2)
    dialog.save_button.click()
    assert folder_asked == [] and dialog.focusWidget() is dialog.cycle_unit


def test_saving_a_recurring_task_without_a_cycle_is_refused_with_the_sentence_of_the_repository(ctx, qtbot):
    dialog = open_dialog(ctx, qtbot)
    dialog.title.setText("חוזרת")
    pick(dialog.combos["status_id"], "מחזורי")
    dialog.save_button.click()
    assert dialog.saved_ids == [] and REFUSAL in dialog.message.text()
    dialog.cycle_every.setValue(2)  # the number alone is not enough
    dialog.save_button.click()
    assert dialog.saved_ids == [] and REFUSAL in dialog.message.text()


def test_a_recurring_task_is_saved_with_its_cycle_and_comes_back_with_it(ctx, qtbot):
    dialog = open_dialog(ctx, qtbot)
    dialog.title.setText("חוזרת")
    pick(dialog.combos["status_id"], "מחזורי")
    dialog.cycle_every.setValue(3)
    dialog.cycle_unit.setCurrentIndex(dialog.cycle_unit.findData("week"))
    dialog.save_button.click()
    (task_id,) = dialog.saved_ids
    task = ctx.repo.get_task(task_id)
    assert (task["recurrence_every"], task["recurrence_unit"]) == (3, "week")
    row = next(r for r in ctx.tasks() if r.id == task_id)
    assert (row.recurring, row.recurrence_text) == (True, "כל 3 שבועות")
    reopened = open_dialog(ctx, qtbot, task_id)
    assert cycle_shown(reopened)
    assert (reopened.cycle_every.value(), reopened.cycle_unit.currentText()) == (3, "שבועות")
    assert not reopened.next_cycle_button.isHidden()  # a saved recurring task can be moved on


def test_the_cycle_is_cleared_when_the_status_is_not_recurring_any_more(ctx, qtbot):
    task_id = recurring_task(ctx)
    dialog = open_dialog(ctx, qtbot, task_id)
    pick(dialog.combos["status_id"], "בתהליך")
    assert dialog._collect()[0]["recurrence_every"] is None and dialog._collect()[0]["recurrence_unit"] is None
    dialog.save_button.click()
    task = ctx.repo.get_task(task_id)
    assert (task["recurrence_every"], task["recurrence_unit"]) == (None, None)


def test_save_and_add_another_keeps_the_cycle_for_the_next_task_of_the_series(ctx, qtbot):
    assert "recurrence_every" in task_dialog.KEPT and "recurrence_unit" in task_dialog.KEPT
    dialog = open_dialog(ctx, qtbot)
    dialog.title.setText("ראשונה")
    pick(dialog.combos["status_id"], "מחזורי")
    dialog.cycle_every.setValue(2)
    dialog.cycle_unit.setCurrentIndex(dialog.cycle_unit.findData("month"))
    dialog.save_more_button.click()
    assert len(dialog.saved_ids) == 1
    assert dialog.combos["status_id"].currentText() == "טרם החל" and not cycle_shown(dialog)
    pick(dialog.combos["status_id"], "מחזורי")
    assert (dialog.cycle_every.value(), dialog.cycle_unit.currentData()) == (2, "month")


def test_the_cycle_is_a_change_that_the_dialog_asks_about_when_it_is_closed(ctx, qtbot, dialogs):
    dialog = open_dialog(ctx, qtbot, recurring_task(ctx))
    dialog.cycle_every.setValue(5)
    dialogs.expect("ask", False)  # "המשך עריכה"
    dialog.reject()
    assert dialogs.texts("ask") == ["יש שינויים שלא נשמרו. לסגור את החלון ולוותר עליהם?"]


def test_next_cycle_in_the_dialog_asks_then_moves_the_date_and_the_form_follows(ctx, qtbot, dialogs):
    task_id = recurring_task(ctx, due="2026-12-10", every=1, unit="month")
    dialog = open_dialog(ctx, qtbot, task_id)
    dialogs.expect("ask", True)
    dialog.next_cycle_button.click()
    assert dialogs.texts("ask") == ["מועד היעד יעבור מ־10/12/2026 ל־10/01/2027."]
    assert ctx.repo.get_task(task_id)["current_due"] == "2027-01-10"
    assert dialog.dates["current_due"].date_iso() == "2027-01-10"
    assert dialog.dates["original_due"].date_iso() == "2026-12-10"
    assert "מועד יעד מקורי" in dialog.due_note.text() and "10/12/2026" in dialog.due_note.text()
    assert dialog._collect() == dialog._initial  # what is on the form is what is stored: no "unsaved" question
    dialogs.expect("ask", True)
    dialog.next_cycle_button.click()  # and again: one cycle at a time
    assert ctx.repo.get_task(task_id)["current_due"] == "2027-02-10"
    dialog.save_button.click()  # saving afterwards keeps the new date
    assert ctx.repo.get_task(task_id)["current_due"] == "2027-02-10"


def test_next_cycle_in_the_dialog_answered_no_changes_nothing(ctx, qtbot, dialogs):
    task_id = recurring_task(ctx)
    dialog = open_dialog(ctx, qtbot, task_id)
    dialogs.expect("ask", False)
    dialog.next_cycle_button.click()
    assert ctx.repo.get_task(task_id)["current_due"] == "2026-12-10"
    assert dialog.dates["current_due"].date_iso() == "2026-12-10"


@pytest.mark.parametrize("change", ["due", "cycle", "status"])
def test_next_cycle_in_the_dialog_wants_the_form_saved_first(ctx, qtbot, dialogs, change):
    task_id = recurring_task(ctx)
    dialog = open_dialog(ctx, qtbot, task_id)
    if change == "due":
        dialog.dates["current_due"].set_date_iso("2026-12-12")
    elif change == "cycle":
        dialog.cycle_every.setValue(7)
    else:
        pick(dialog.combos["status_id"], "בתהליך")
    dialog.next_cycle_button.click()
    assert dialog.message.text() == task_dialog.NOT_SAVED_FOR_CYCLE
    assert dialogs.texts("ask") == []  # it does not even ask
    assert ctx.repo.get_task(task_id)["current_due"] == "2026-12-10"


def test_the_title_edited_in_the_form_does_not_stop_the_next_cycle(ctx, qtbot, dialogs):
    task_id = recurring_task(ctx)
    dialog = open_dialog(ctx, qtbot, task_id)
    dialog.title.setText("שם אחר")
    dialogs.expect("ask", True)
    dialog.next_cycle_button.click()
    assert ctx.repo.get_task(task_id)["current_due"] == "2027-02-10"
    assert dialog.title.text() == "שם אחר"  # still unsaved, still on the form


def test_the_button_follows_the_status_of_a_saved_task(ctx, qtbot):
    task_id = ctx.repo.save_task({"title": "רגילה", "current_due": "2026-12-10"}, [], [])
    dialog = open_dialog(ctx, qtbot, task_id)
    assert dialog.next_cycle_button.isHidden()
    pick(dialog.combos["status_id"], "מחזורי")
    assert not dialog.next_cycle_button.isHidden() and not dialog.cycle_box.isHidden()


def test_the_tab_order_visits_the_cycle_between_the_status_and_the_folder(ctx, qtbot):
    dialog = open_dialog(ctx, qtbot, recurring_task(ctx))
    dialog.show()
    qtbot.waitExposed(dialog)
    chain, widget = [], dialog.title
    while True:  # the real focus chain, without the widgets that cannot take the Tab key now
        widget = widget.nextInFocusChain()
        if widget is dialog.title:
            break
        takes_tab = widget.focusPolicy() & Qt.FocusPolicy.TabFocus and widget.focusProxy() is None
        if widget.isVisible() and widget.isEnabled() and takes_tab:  # (the inner line edit of a spin box has a proxy)
            chain.append(widget)
    spin = dialog.cycle_every
    wanted = [dialog.combos["status_id"], spin, dialog.cycle_unit, dialog.folder]
    assert [chain.index(w) for w in wanted] == sorted(chain.index(w) for w in wanted)
    assert chain.index(dialog.cycle_unit) == chain.index(spin) + 1
    assert chain.index(dialog.folder) == chain.index(dialog.cycle_unit) + 1
    assert chain.index(dialog.next_cycle_button) < chain.index(dialog.save_button)  # with the buttons of the window
    dialog.hide()


def test_the_dialog_still_fits_its_minimum_size_with_the_cycle_shown(ctx, qtbot):
    dialog = open_dialog(ctx, qtbot, recurring_task(ctx))
    assert dialog.minimumSizeHint().expandedTo(dialog.minimumSize()) == dialog.minimumSize()
    pick(dialog.combos["status_id"], "בתהליך")
    assert dialog.minimumSizeHint().expandedTo(dialog.minimumSize()) == dialog.minimumSize()


def test_the_cycle_takes_the_place_of_the_note_about_the_original_due_date(ctx, qtbot):
    task_id = recurring_task(ctx)
    ctx.repo.advance_cycle(task_id)  # the due date was moved: there is a note to show
    dialog = open_dialog(ctx, qtbot, task_id)
    assert dialog.due_note.isHidden() and not dialog.cycle_box.isHidden()
    pick(dialog.combos["status_id"], "בתהליך")
    assert not dialog.due_note.isHidden() and "10/12/2026" in dialog.due_note.text() and dialog.cycle_box.isHidden()


# ------------------------------------------------------------------------------------------------ steps keep their dates


def dated_steps(type_step=None) -> list[dict]:
    return [
        {"title": "הכנה", "done": True, "due_date": "2026-12-01", "done_date": "2026-11-30", "documents": [r"D:\א"]},
        {"title": "ביצוע", "done": False, "due_date": "2026-12-15", "type_step_id": type_step},
        {"title": "סיכום", "done": True, "done_date": "2026-12-08"},
        {"title": "תיקיית מדריך", "kind": "folder", "ref": "engineering_project/13"},
    ]  # fmt: skip


def stored_steps(ctx, task_id) -> list[tuple]:
    return [
        (s["title"], s["done"], s["documents"], s["kind"], s["ref"], s["type_step_id"], s["due_date"], s["done_date"])
        for s in ctx.repo.get_task(task_id)["steps"]
    ]


def test_opening_a_task_and_saving_it_keeps_the_dates_and_the_link_of_every_step(ctx, qtbot):
    kind = ctx.repo.list_items("task_type")[0]["id"]
    (default,) = ctx.repo.set_type_step_rows(kind, [{"title": "ביצוע", "mode": "suggested"}])
    task_id = ctx.repo.save_task({"title": "עם שלבים", "type_id": kind}, [], dated_steps(default))
    before = stored_steps(ctx, task_id)
    assert before[0][6:] == ("2026-12-01", "2026-11-30") and before[1][5] == default  # what the test stands on
    dialog = open_dialog(ctx, qtbot, task_id)
    dialog._save(False)
    assert dialog.saved_ids == [task_id]
    assert stored_steps(ctx, task_id) == before


def test_a_step_done_from_the_task_list_keeps_its_done_date_through_the_dialog(ctx, qtbot):
    task_id = ctx.repo.save_task({"title": "ממשימות", "status_id": plain_status(ctx)}, [], [{"title": "שלב"}])
    (step,) = ctx.repo.get_task(task_id)["steps"]
    ctx.repo.set_step_done(step["id"], True, "2026-12-03")  # what "סימון כהושלמה" of the page does
    dialog = open_dialog(ctx, qtbot, task_id)
    dialog._save(False)
    assert [(s["done"], s["done_date"]) for s in ctx.repo.get_task(task_id)["steps"]] == [(True, "2026-12-03")]


def test_the_dialog_gives_the_steps_editor_the_day_of_the_context(ctx, qtbot):
    task_id = ctx.repo.save_task({"title": "משימה"}, [], [{"title": "שלב"}])
    dialog = open_dialog(ctx, qtbot, task_id)
    dialog.steps.list.item(0).setCheckState(Qt.CheckState.Checked)
    dialog._save(False)
    assert ctx.repo.get_task(task_id)["steps"][0]["done_date"] == TODAY.isoformat()


# ------------------------------------------------------------------------------------------------ the steps editor


@pytest.fixture
def editor(qtbot):
    widget = StepsEditor()
    qtbot.addWidget(widget)
    widget.today = lambda: TODAY
    widget.resize(420, 560)
    widget.show()
    return widget


def step_rows(editor) -> list[dict]:
    return editor.steps()


def test_a_step_has_a_due_date_and_a_done_date_and_the_link_to_its_default_step(editor):
    editor.set_steps(dated_steps(type_step=7))
    one, two, three, folder = step_rows(editor)
    assert (one["due_date"], one["done_date"], one["done"]) == ("2026-12-01", "2026-11-30", True)
    assert (two["due_date"], two["done_date"], two["done"], two["type_step_id"]) == ("2026-12-15", None, False, 7)
    assert (three["due_date"], three["done_date"]) == (None, "2026-12-08")
    assert (folder["due_date"], folder["done_date"], folder["kind"]) == (None, None, "folder")  # a folder has no dates
    assert set(one) == {"title", "done", "documents", "kind", "ref", "due_date", "done_date"}  # no link: no key
    assert set(two) == set(one) | {"type_step_id"}


def test_ticking_a_step_sets_today_and_unticking_clears_the_day(editor):
    editor.set_steps([{"title": "א"}, {"title": "ב", "due_date": "2026-12-20"}])
    editor.list.item(1).setCheckState(Qt.CheckState.Checked)
    assert [(s["done"], s["done_date"]) for s in step_rows(editor)] == [(False, None), (True, "2026-12-10")]
    assert step_rows(editor)[1]["due_date"] == "2026-12-20"  # the due date is untouched by a tick
    editor.list.item(1).setCheckState(Qt.CheckState.Unchecked)
    assert [(s["done"], s["done_date"]) for s in step_rows(editor)] == [(False, None), (False, None)]


def test_ticking_keeps_a_done_date_that_the_step_has_and_renaming_does_not_tick(editor):
    editor.set_steps([{"title": "א", "done": True, "done_date": "2026-12-01"}])
    editor.list.item(0).setText("א חדש")  # a rename is not a tick: nothing is written
    assert step_rows(editor)[0]["done_date"] == "2026-12-01"
    editor.list.item(0).setCheckState(Qt.CheckState.Unchecked)
    editor.list.item(0).setCheckState(Qt.CheckState.Checked)
    assert step_rows(editor)[0]["done_date"] == "2026-12-10"  # unticked and ticked again: today


def test_a_tick_reaches_the_dialog_as_a_change(editor, qtbot):
    editor.set_steps([{"title": "א"}])
    with qtbot.waitSignal(editor.changed):
        editor.list.item(0).setCheckState(Qt.CheckState.Checked)
    assert editor.touched


def test_the_dates_of_the_selected_step_are_shown_and_edited_in_its_panel(editor, qtbot):
    editor.set_steps(dated_steps())
    editor.list.setCurrentRow(0)
    assert not editor.dates_row.isHidden()
    assert (editor.due_edit.date_iso(), editor.done_edit.date_iso()) == ("2026-12-01", "2026-11-30")
    assert editor.done_edit.isEnabled()
    editor.list.setCurrentRow(1)
    assert (editor.due_edit.date_iso(), editor.done_edit.date_iso()) == ("2026-12-15", None)
    assert not editor.done_edit.isEnabled()  # a step that is not done has no done date
    with qtbot.waitSignal(editor.changed):
        editor.due_edit.set_date_iso("2026-12-18")
    assert step_rows(editor)[1]["due_date"] == "2026-12-18"
    editor.list.setCurrentRow(0)
    editor.done_edit.set_date_iso("2026-11-29")  # the day of a done step can be changed
    assert step_rows(editor)[0]["done_date"] == "2026-11-29"
    editor.due_edit.set_date_iso(None)
    assert step_rows(editor)[0]["due_date"] is None


def test_the_panel_follows_a_tick_and_a_folder_has_no_dates_panel(editor):
    editor.set_steps(dated_steps())
    editor.list.setCurrentRow(1)
    editor.list.item(1).setCheckState(Qt.CheckState.Checked)
    assert editor.done_edit.isEnabled() and editor.done_edit.date_iso() == "2026-12-10"
    editor.folders_open = True  # the group of folders is open: its rows can be selected
    editor._refresh()
    folder_row = next(r for r in range(editor.list.count()) if editor.list.item(r).data(steps_editor.KIND) == "folder")
    editor.list.setCurrentRow(folder_row)
    assert editor.dates_row.isHidden()


def test_selecting_a_step_does_not_change_it(editor):
    editor.set_steps(dated_steps())
    before = step_rows(editor)
    for row in range(3):
        editor.list.setCurrentRow(row)
    assert step_rows(editor) == before and not editor.touched


def test_the_date_is_written_at_the_end_of_the_row(editor, qtbot):
    editor.set_steps([{"title": "א", "due_date": "2026-12-20"}, {"title": "ב", "done": True, "done_date": "2026-12-01"},
                      {"title": "ג"}])  # fmt: skip
    delegate = editor.list.itemDelegate()
    texts = [delegate._note(editor.list.model().index(row, 0)) for row in range(3)]
    assert texts == ["עד 20/12/2026", "בוצע 01/12/2026", ""]
    for row in range(3):  # painting a row with and without a date, and a catalog row, must not fail
        image = QPixmap(420, 28)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        option = QStyleOptionViewItem()
        option.rect = editor.list.visualItemRect(editor.list.item(row))
        option.font = editor.list.font()
        option.widget = editor.list
        option.direction = Qt.LayoutDirection.RightToLeft
        delegate.paint(painter, option, editor.list.model().index(row, 0))
        painter.end()


def test_a_long_title_gives_way_to_the_date(editor):
    long_title = "שם ארוך מאוד של שלב " * 8
    editor.set_steps([{"title": long_title, "due_date": "2026-12-20"}])
    delegate = editor.list.itemDelegate()
    option = QStyleOptionViewItem()
    option.rect = editor.list.visualItemRect(editor.list.item(0))
    option.font = editor.list.font()
    option.fontMetrics = editor.list.fontMetrics()
    option.widget = editor.list
    delegate.initStyleOption(option, editor.list.model().index(0, 0))
    assert option.text.endswith("…") and len(option.text) < len(long_title)
    plain = QStyleOptionViewItem(option)
    editor.set_steps([{"title": long_title}])
    delegate.initStyleOption(plain, editor.list.model().index(0, 0))
    assert len(plain.text) > len(option.text)  # without a date the title keeps more of the row


def test_rows_made_by_the_other_ways_of_adding_carry_no_dates(editor):
    offered = {"id": 5, "title": "מוצע", "mode": "suggested", "folder_name": "", "formats": []}
    editor.set_offered([offered])
    editor.append_missing([offered])
    editor.add()
    editor.list.indexWidget(editor.list.currentIndex()).setText("הוקלד")
    editor.commit_edit()
    assert [(s["title"], s["due_date"], s["done_date"], s.get("type_step_id")) for s in step_rows(editor)] == [
        ("מוצע", None, None, 5), ("הוקלד", None, None, None),
    ]  # fmt: skip


def test_the_steps_editor_roles_do_not_clash_with_the_roles_of_the_stage_picker(editor):
    from manager_ist.ui import stage_picker

    roles = {steps_editor.DOCUMENTS, DUE, DONE_ON, TYPE_STEP, TICKED, stage_picker.REF, stage_picker.KIND,
             stage_picker.NOTE, stage_picker.CHEVRON}  # fmt: skip
    assert len(roles) == 9


# ------------------------------------------------------------------------------------------------ the tasks page


@pytest.fixture
def page(ctx, qtbot):
    ctx.set_today(TODAY)
    widget = TasksPage(ctx)
    qtbot.addWidget(widget)
    widget.resize(1100, 700)
    widget.show()
    return widget


def select(page, *ids):
    page.table.clearSelection()
    for task_id in ids:
        page.table.select_id(task_id)


def menu_item(page, ids, text):
    menu = page._build_menu(ids)
    found = [a for a in menu.actions() if a.text() == text]
    return found[0] if found else None


def test_the_menu_offers_the_next_cycle_for_one_recurring_task_only(ctx, page):
    recurring = recurring_task(ctx)
    plain = ctx.repo.save_task({"title": "רגילה"}, [], [])
    other = recurring_task(ctx, "עוד אחת")
    ctx.refresh()
    assert menu_item(page, [plain], "למחזור הבא") is None
    assert menu_item(page, [recurring, other], "למחזור הבא") is None  # not for several tasks at once
    assert menu_item(page, [recurring, plain], "למחזור הבא") is None
    item = menu_item(page, [recurring], "למחזור הבא")
    assert item is not None and item.isEnabled()


def test_the_menu_item_is_greyed_for_an_archived_recurring_task(ctx, page):
    task_id = recurring_task(ctx)
    ctx.repo.set_task_archived(task_id, True)
    ctx.refresh()
    assert not menu_item(page, [task_id], "למחזור הבא").isEnabled()


def test_the_menu_item_asks_and_moves_the_task(ctx, page, dialogs):
    task_id = recurring_task(ctx, due="2026-12-10", every=1, unit="week")
    dialogs.expect("ask", True)
    menu_item(page, [task_id], "למחזור הבא").trigger()
    assert dialogs.texts("ask") == ["מועד היעד יעבור מ־10/12/2026 ל־17/12/2026."]
    assert ctx.repo.get_task(task_id)["current_due"] == "2026-12-17"


def test_the_button_under_the_table_is_shown_for_one_recurring_task(ctx, page, dialogs, qtbot):
    recurring = recurring_task(ctx)
    plain = ctx.repo.save_task({"title": "רגילה"}, [], [])
    ctx.refresh()
    assert page.cycle_button.isHidden()  # nothing selected
    select(page, plain)
    assert page.cycle_button.isHidden()
    select(page, recurring)
    assert not page.cycle_button.isHidden() and page.cycle_button.isEnabled()
    assert page.cycle_button.text() == "למחזור הבא"
    dialogs.expect("ask", True)
    page.cycle_button.click()
    assert ctx.repo.get_task(recurring)["current_due"] == "2027-02-10"
    select(page, recurring, plain)
    assert page.cycle_button.isHidden()


def test_the_button_is_greyed_for_an_archived_recurring_task(ctx, page):
    task_id = recurring_task(ctx)
    ctx.repo.set_task_archived(task_id, True)
    ctx.refresh()
    page.archive_toggle.setChecked(True)
    select(page, task_id)
    assert not page.cycle_button.isHidden() and not page.cycle_button.isEnabled()


def test_the_footer_still_fits_with_the_button_at_the_minimum_width(ctx, page, qtbot):
    task_id = recurring_task(ctx)
    page.resize(1100, 680)
    select(page, task_id)
    qtbot.wait(20)
    for button in (page.done_button, page.cycle_button, page.archive_button):
        assert button.geometry().right() <= page.width() and button.geometry().left() >= 0
    assert not page.done_button.geometry().intersects(page.cycle_button.geometry())


def test_marking_done_writes_the_day_of_the_context_on_the_unfinished_steps(ctx, page, dialogs):
    task_id = ctx.repo.save_task(
        {"title": "עם שלבים", "status_id": plain_status(ctx)}, [], [{"title": "א", "done": True}, {"title": "ב"}]
    )
    ctx.refresh()
    dialogs.expect("choose", 0)  # "השלם הכול"
    page.mark_done([task_id])
    steps = ctx.repo.get_task(task_id)["steps"]
    assert [s["done"] for s in steps] == [True, True]
    assert steps[1]["done_date"] == TODAY.isoformat()


# ------------------------------------------------------------------------------------------------ the table


def test_a_recurring_task_is_marked_in_the_table_with_its_cycle_in_the_tooltip(ctx, page):
    recurring = recurring_task(ctx, "חוזרת <b>&", every=2, unit="week")
    plain = ctx.repo.save_task({"title": "רגילה"}, [], [])
    ctx.refresh()
    model = page.table.model()
    rows = {int(model.index(r, 0).data()): r for r in range(model.rowCount())}
    title = lambda task_id: model.index(rows[task_id], 1)  # noqa: E731
    assert not title(recurring).data(Qt.ItemDataRole.DecorationRole).isNull()
    assert title(plain).data(Qt.ItemDataRole.DecorationRole) is None
    tip = title(recurring).data(Qt.ItemDataRole.ToolTipRole)
    assert "משימה מחזורית: כל 2 שבועות" in tip and "חוזרת &lt;b&gt;&amp;" in tip  # the title is not read as HTML
    assert title(plain).data(Qt.ItemDataRole.ToolTipRole) is None
    assert task_table.RECURRING_TEXT == "משימה מחזורית: "


def test_a_task_that_left_the_recurring_status_is_not_marked(ctx, page):
    task_id = recurring_task(ctx)
    ctx.repo.save_task({**ctx.repo.get_task(task_id), "status_id": plain_status(ctx)}, [], [])
    ctx.refresh()
    model = page.table.model()
    row = next(r for r in range(model.rowCount()) if int(model.index(r, 0).data()) == task_id)
    assert model.index(row, 1).data(Qt.ItemDataRole.DecorationRole) is None


def test_the_cycle_texts_of_the_screens_are_the_words_of_the_cycles_module():
    assert cycles.recurrence_text(2, "week") == "כל 2 שבועות"
    assert logic.DUE_LABEL in task_dialog.NOT_SAVED_FOR_CYCLE
