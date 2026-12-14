"""The window "משימות להיום": what it lists, "me", the switch, the "copy" button, double click, opening once a day
and the way the main window opens it. Real repository and widgets; message boxes are patched (see conftest)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from manager_ist import today
from manager_ist.ui import main_window, today_dialog
from manager_ist.ui.main_window import MainWindow
from manager_ist.ui.today_dialog import TodayDialog

TODAY = date(2026, 12, 10)


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def status_id(ctx, kind="in_progress") -> int:
    return next(s["id"] for s in ctx.repo.list_items("status") if s["kind"] == kind and not s["recurring"])


def add(ctx, title, due=None, steps=(), participants=(), **fields) -> int:
    task_id = ctx.repo.save_task(
        {"title": title, "current_due": due, "status_id": status_id(ctx), **fields}, list(participants), list(steps)
    )
    ctx.refresh()
    return task_id


@pytest.fixture
def people(ctx):
    return {name: ctx.repo.add_person(name) for name in ("דנה", "יואב", "גיל")}


@pytest.fixture
def busy(ctx, people):
    """Three tasks that are due (one overdue, one today, one by a step), then six others that are not yet."""
    ctx.set_today(TODAY)
    ids = {
        "overdue": add(ctx, "באיחור", day(-3), responsible_id=people["דנה"]),
        "today": add(ctx, "להיום", day(0), responsible_id=people["יואב"], participants=[people["דנה"]]),
        "step": add(ctx, "בגלל שלב", day(30), steps=[{"title": "שלב", "due_date": day(-1)}], responsible_id=people["גיל"]),
    }
    for i in range(6):
        ids[f"later{i}"] = add(ctx, f"אחר {i}", day(10 + i), responsible_id=people["דנה"] if i % 2 else people["גיל"])
    return ids


def titles(dialog) -> list[str]:
    return [dialog.table.item(r, 0).text() for r in range(dialog.table.rowCount())]


def cells(dialog, row: int) -> list[str]:
    return [dialog.table.item(row, c).text() for c in range(dialog.table.columnCount())]


@pytest.fixture
def window(ctx, qtbot):
    def make() -> TodayDialog:
        dialog = TodayDialog(ctx)
        qtbot.addWidget(dialog)
        return dialog

    return make


# ------------------------------------------------------------------------------------------------ what it lists


def test_the_due_tasks_come_first_then_a_line_of_its_own_then_the_others(ctx, busy, window):
    dialog = window()
    assert dialog.table.columnCount() == 5
    headers = [dialog.table.horizontalHeaderItem(c).text() for c in range(5)]
    assert headers == ["שם המשימה", "סטטוס", 'מועד יעד (תג"ב)', "אחראי משימה", "מועד השלב הבא"]
    assert {t.title for t in dialog.due} == {"באיחור", "להיום", "בגלל שלב"}
    assert len(dialog.fillers) == 2  # 3 due + 2 more make the 5 that the window always shows
    rows = titles(dialog)
    assert len(rows) == 3 + 1 + 2 and rows[3] == today_dialog.OTHERS_TEXT
    assert set(rows[:3]) == {"באיחור", "להיום", "בגלל שלב"}
    assert dialog.table.columnSpan(3, 0) == 5  # the separator is one line across the table
    assert not dialog.table.item(3, 0).flags() & Qt.ItemFlag.ItemIsSelectable


def test_the_columns_of_a_task(ctx, busy, window):
    dialog = window()
    line = next(cells(dialog, r) for r in range(3) if dialog.table.item(r, 0).text() == "באיחור")
    assert line == ["באיחור", "בתהליך", "07/12/2026", "דנה", ""]
    by_step = next(cells(dialog, r) for r in range(3) if dialog.table.item(r, 0).text() == "בגלל שלב")
    assert by_step[2] == "09/01/2027" and by_step[4] == "09/12/2026"  # the step is why the task is here
    today_line = next(cells(dialog, r) for r in range(3) if dialog.table.item(r, 0).text() == "להיום")
    assert today_line[2] == "10/12/2026" and today_line[4] == ""


def test_the_other_tasks_are_muted_and_the_due_ones_are_not(ctx, busy, window):
    dialog = window()
    muted = dialog.table.item(4, 0).foreground().color().name()
    normal = dialog.table.item(0, 0).foreground().color().name()
    assert muted != normal
    assert {dialog.table.item(4, c).foreground().color().name() for c in range(5)} == {muted}


def test_nothing_is_listed_twice_and_closed_or_archived_tasks_are_left_out(ctx, busy, window):
    done = add(ctx, "הושלמה", day(-5), status_id=status_id(ctx, "done"))
    old = add(ctx, "בארכיון", day(-5))
    ctx.repo.set_task_archived(old, True)
    ctx.refresh()
    shown = titles(window())
    assert "הושלמה" not in shown and "בארכיון" not in shown
    assert len(shown) == len(set(shown)) and done


def test_a_recurring_task_that_was_not_moved_on_is_listed_as_due(ctx, people, window):
    ctx.set_today(TODAY)
    recurring = next(s["id"] for s in ctx.repo.list_items("status") if s["recurring"])
    add(ctx, "חיוב חודשי", day(-2), status_id=recurring, recurrence_every=1, recurrence_unit="month")
    dialog = window()
    assert titles(dialog)[0] == "חיוב חודשי" and cells(dialog, 0)[1] == "מחזורי"


def test_with_no_open_task_there_is_nothing_to_show(ctx, window):
    dialog = window()
    assert dialog.table.rowCount() == 0 and dialog.status.text() == today_dialog.NOTHING
    assert not dialog.copy_button.isEnabled()


def test_the_window_lists_again_when_the_data_changes(ctx, busy, window, qtbot):
    dialog = window()
    before = len(dialog.due)
    add(ctx, "חדשה", day(-1), responsible_id=None)
    qtbot.waitUntil(lambda: len(dialog.due) == before + 1)
    assert "חדשה" in titles(dialog)


def test_the_count_line_says_how_many_are_due(ctx, busy, window):
    assert window().status.text() == "משימות שהגיע מועד היעד שלהן: 3"


def test_a_user_who_may_see_only_some_tasks_is_shown_only_those(ctx, busy, window, monkeypatch):
    visible = [row for row in ctx.tasks() if row.title in {"באיחור", "אחר 0"}]
    monkeypatch.setattr(ctx, "tasks", lambda: visible)
    assert set(titles(window())) - {today_dialog.OTHERS_TEXT} == {"באיחור", "אחר 0"}


# ------------------------------------------------------------------------------------------------ "me"


def test_me_is_chosen_from_the_active_people_and_filters_the_list(ctx, busy, people, window):
    ctx.repo.add_person("ארכיון")
    ctx.repo.set_person_archived(next(p["id"] for p in ctx.repo.list_people() if p["name"] == "ארכיון"), True)
    dialog = window()
    combo = dialog.me_combo
    assert [combo.itemText(i) for i in range(combo.count())] == ["ללא", "גיל", "דנה", "יואב"]  # active people only
    assert combo.currentText() == "ללא" and not combo.isHidden() and not dialog.me_label.isHidden()
    combo.setCurrentIndex(combo.findData(people["דנה"]))
    assert today.me_id(ctx.workspace.prefs) == people["דנה"]  # kept in the workspace
    assert {t.title for t in dialog.due} == {"באיחור", "להיום"}  # as responsible or as a participant
    assert "של דנה" in dialog.status.text()
    combo.setCurrentIndex(combo.findData(None))
    assert today.me_id(ctx.workspace.prefs) is None and len(dialog.due) == 3


def test_a_saved_me_is_used_when_the_window_opens(ctx, busy, people, window):
    ctx.set_pref(today.PREF_ME, people["גיל"])
    dialog = window()
    assert dialog.me_combo.currentText() == "גיל"
    assert {t.title for t in dialog.due} == {"בגלל שלב"}


@pytest.mark.parametrize("gone", ["deleted", "archived", "never existed"])
def test_a_saved_me_who_is_not_an_active_person_is_no_one(ctx, busy, people, window, gone):
    ghost = ctx.repo.add_person("מי שהלך")
    if gone == "deleted":
        ctx.repo.delete_item("person", ghost)
    elif gone == "archived":
        ctx.repo.set_person_archived(ghost, True)
    else:
        ghost = 9999
    ctx.set_pref(today.PREF_ME, ghost)
    dialog = window()
    assert len(dialog.due) == 3 and "של " not in dialog.status.text()  # everybody's tasks, not an empty list
    assert dialog.me_combo.currentText() == "ללא" and dialog.me_combo.currentData() is None
    assert today.me_id(ctx.workspace.prefs) == ghost  # looking does not rewrite the saved choice


def test_a_logged_in_user_is_me_and_the_choice_is_not_offered(ctx, busy, people, window, monkeypatch):
    monkeypatch.setattr(ctx, "me_person_id", lambda: people["דנה"])
    ctx.set_pref(today.PREF_ME, people["גיל"])  # an old choice does not count while somebody is logged in
    dialog = window()
    assert dialog.me_combo.isHidden() and dialog.me_label.isHidden()
    assert {t.title for t in dialog.due} == {"באיחור", "להיום"}


# ------------------------------------------------------------------------------------------------ the switch


def test_the_switch_shows_the_preference_and_writes_it(ctx, busy, window):
    dialog = window()
    assert dialog.switch_box.isChecked() and dialog.switch_box.text() == "להציג חלון זה בכל פתיחה של סביבת העבודה"
    dialog.switch_box.setChecked(False)
    assert ctx.workspace.prefs[today.PREF_ENABLED] is False
    dialog.switch_box.setChecked(True)
    assert ctx.workspace.prefs[today.PREF_ENABLED] is True
    ctx.set_pref(today.PREF_ENABLED, False)
    assert not window().switch_box.isChecked()


def test_a_preference_that_cannot_be_written_is_said_not_lost_in_silence(ctx, busy, window, dialogs, monkeypatch):
    from manager_ist.repo import UserError

    def refuse():
        raise UserError("לא ניתן לשמור")

    monkeypatch.setattr(ctx.workspace, "save_prefs", refuse)
    dialogs.expect("error")
    dialog = window()
    dialog.switch_box.setChecked(False)
    assert dialogs.texts("error") == ["לא ניתן לשמור"]


# ------------------------------------------------------------------------------------------------ the buttons and the rows


def test_the_copy_button_hands_the_two_lists_and_the_day_to_the_assignment_dialog_module(ctx, busy, window, monkeypatch):
    from manager_ist.ui import assignment_dialog

    calls = []
    monkeypatch.setattr(assignment_dialog, "show_today_text", lambda *args: calls.append(args))
    dialog = window()
    assert dialog.copy_button.text() == "הכנת הודעה להעתקה" and dialog.copy_button.isEnabled()
    dialog.copy_button.click()
    (args,) = calls
    assert args[0] is ctx and args[1] is dialog and args[2] == dialog.due and args[3] == dialog.fillers
    assert args[4] == TODAY


def test_a_double_click_on_a_task_opens_it_and_on_the_separator_does_nothing(ctx, busy, window, monkeypatch):
    opened = []
    monkeypatch.setattr(ctx, "edit_task", lambda task_id=None, parent=None: opened.append((task_id, parent)) or False)
    dialog = window()
    dialog.table.itemActivated.emit(dialog.table.item(0, 0))
    dialog.table.itemActivated.emit(dialog.table.item(0, 2))  # any cell of the row
    dialog.table.itemActivated.emit(dialog.table.item(3, 0))  # the line between the lists
    first = next(t.id for t in dialog.due if t.title == dialog.table.item(0, 0).text())
    assert opened == [(first, dialog), (first, dialog)]
    dialog.table.itemActivated.emit(dialog.table.item(4, 0))  # a task of the second list opens as well
    assert opened[-1][0] in {t.id for t in dialog.fillers}


def test_the_window_does_not_block_the_program(ctx, busy, window):
    dialog = window()
    assert not dialog.isModal() and dialog.windowFlags() & Qt.WindowType.WindowMinMaxButtonsHint
    assert dialog.windowTitle() == "משימות להיום" and dialog.objectName() == today_dialog.NAME


def test_the_close_button_closes_and_deletes_the_window(ctx, busy, window, qtbot):
    dialog = window()
    dialog.show()
    dialog.close_button.click()
    qtbot.waitUntil(lambda: not dialog.isVisible())


# ------------------------------------------------------------------------------------------------ once a day


def test_it_opens_once_a_day_and_writes_down_the_day(ctx, busy, qtbot):
    first = today_dialog.open_once_a_day(ctx)
    assert first is not None and first.isVisible()
    qtbot.addWidget(first)
    assert ctx.workspace.prefs[today.PREF_LAST_SHOWN] == TODAY.isoformat()
    assert today_dialog.open_once_a_day(ctx) is None  # the same day: not again
    ctx.set_today(TODAY + timedelta(days=1))
    second = today_dialog.open_once_a_day(ctx)
    assert second is not None  # the next day: again
    qtbot.addWidget(second)
    assert ctx.workspace.prefs[today.PREF_LAST_SHOWN] == (TODAY + timedelta(days=1)).isoformat()


def test_it_does_not_open_when_it_is_switched_off(ctx, busy):
    ctx.set_pref(today.PREF_ENABLED, False)
    assert today_dialog.open_once_a_day(ctx) is None
    assert ctx.workspace.prefs[today.PREF_LAST_SHOWN] in (None, "")


def test_it_does_not_open_without_tasks_and_the_day_is_not_used_up(ctx, qtbot):
    ctx.set_today(TODAY)
    assert today_dialog.open_once_a_day(ctx) is None
    assert ctx.workspace.prefs[today.PREF_LAST_SHOWN] in (None, "")
    add(ctx, "חדשה", day(0))
    window = today_dialog.open_once_a_day(ctx)  # the same day, now there is something to say
    assert window is not None
    qtbot.addWidget(window)


def test_it_opens_even_when_the_day_cannot_be_written_down(ctx, busy, qtbot, monkeypatch):
    from manager_ist.repo import UserError

    def refuse():
        raise UserError("לא ניתן לשמור")

    monkeypatch.setattr(ctx.workspace, "save_prefs", refuse)
    window = today_dialog.open_once_a_day(ctx)
    assert window is not None and window.isVisible()
    qtbot.addWidget(window)


# ------------------------------------------------------------------------------------------------ the main window


@pytest.fixture
def main(ctx, qtbot):
    made = []

    def make() -> MainWindow:
        win = MainWindow(ctx)
        made.append(win)
        win.resize(1366, 768)
        win.show()
        qtbot.waitExposed(win)
        return win

    yield make
    for win in made:
        win.hide()
        win.deleteLater()


def todays(win) -> list[QDialog]:
    return win.findChildren(QDialog, today_dialog.NAME)


def test_tests_do_not_get_the_window_by_themselves(ctx, busy, main, qtbot):
    assert main_window.TODAY_DELAY_MS >= 10**6  # conftest: far away
    win = main()
    qtbot.wait(50)
    assert todays(win) == [] and ctx.workspace.prefs[today.PREF_LAST_SHOWN] in (None, "")


def test_the_main_window_opens_it_shortly_after_it_opens(ctx, busy, main, qtbot, monkeypatch):
    monkeypatch.setattr(main_window, "TODAY_DELAY_MS", 10)
    win = main()
    qtbot.waitUntil(lambda: len(todays(win)) == 1)
    (window,) = todays(win)
    assert window.isVisible() and not window.isModal()
    assert ctx.workspace.prefs[today.PREF_LAST_SHOWN] == ctx.today().isoformat()
    assert win.isEnabled()  # the main window is not blocked behind it


def test_the_main_window_does_not_open_it_twice_in_a_day(ctx, busy, main, qtbot, monkeypatch):
    monkeypatch.setattr(main_window, "TODAY_DELAY_MS", 10)
    ctx.set_pref(today.PREF_LAST_SHOWN, TODAY.isoformat())
    win = main()
    qtbot.wait(100)
    assert todays(win) == []


def test_the_main_window_closes_it_with_the_workspace(ctx, busy, main, qtbot, monkeypatch):
    monkeypatch.setattr(main_window, "TODAY_DELAY_MS", 10)
    win = main()
    qtbot.waitUntil(lambda: len(todays(win)) == 1)
    (window,) = todays(win)
    win.close_workspace()
    qtbot.waitUntil(lambda: not window.isVisible())


def test_a_window_closed_before_the_moment_opens_nothing(ctx, busy, main, qtbot, monkeypatch):
    calls = []
    monkeypatch.setattr(today_dialog, "open_once_a_day", lambda *args: calls.append(args))
    monkeypatch.setattr(main_window, "TODAY_DELAY_MS", 50)
    win = main()
    win._closed = True  # what close_workspace sets (the real call also deletes the context)
    qtbot.wait(150)
    assert calls == []  # the closed workspace is not read again
