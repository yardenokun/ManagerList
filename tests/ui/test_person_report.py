"""The window "דוח משימות לאדם" (manager_ist/ui/person_report.py) and its entry in the "ייצוא" menu of the main
window, driven like a user: pick a person, drag a row, press the buttons; then look at the table, the repository
and the Excel file. Message boxes and file pickers are replaced by the `dialogs` fixture."""

from __future__ import annotations

import os
import re
import threading
from datetime import date

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMenu

from manager_ist import report
from manager_ist.ui import person_report
from manager_ist.ui.main_window import MainWindow
from manager_ist.ui.person_report import NO_PERSON, PersonReportDialog
from manager_ist.ui.widgets import ltr

TODAY = date(2026, 6, 15)
LEFT = Qt.MouseButton.LeftButton


# ------------------------------------------------------------------------------------------------ the data


@pytest.fixture
def team(ctx):
    """Dana's open tasks (one as a participant, one with steps), tasks that are not hers, and a closed one."""
    repo = ctx.repo
    people = {name: repo.add_person(name) for name in ("דנה לוי", "נועם כהן", "אבי בכיר", "גלית זוטרה")}
    repo.set_issuer_rank(people["אבי בכיר"], 1)
    repo.set_issuer_rank(people["גלית זוטרה"], 5)
    high, low = (next(p["id"] for p in repo.list_items("priority") if p["name"] == n) for n in ("גבוה", "נמוך"))
    done = next(s["id"] for s in repo.list_items("status") if s["kind"] == "done")
    dana, noam = people["דנה לוי"], people["נועם כהן"]
    ids = {}
    ids["late"] = repo.save_task({"title": "מאוחרת", "responsible_id": dana, "current_due": "2026-07-20", "priority_id": high}, [], [])
    ids["soon"] = repo.save_task(
        {"title": "קרובה", "responsible_id": dana, "current_due": "2026-06-18", "priority_id": low, "issuer_id": people["אבי בכיר"]},
        [], [{"title": "שלב א", "done": True}, {"title": "שלב ב"}],
    )  # fmt: skip
    ids["shared"] = repo.save_task({"title": "משותפת", "responsible_id": noam, "current_due": "2026-06-30"}, [dana], [])
    ids["undated"] = repo.save_task({"title": "בלי תאריך", "responsible_id": dana}, [], [])
    ids["tie_junior"] = repo.save_task(
        {"title": "אותו יום, נותן זוטר", "responsible_id": dana, "current_due": "2026-07-01", "issuer_id": people["גלית זוטרה"]}, [], [])  # fmt: skip
    ids["tie_senior"] = repo.save_task(
        {"title": "אותו יום, נותן בכיר", "responsible_id": dana, "current_due": "2026-07-01", "issuer_id": people["אבי בכיר"]}, [], [])  # fmt: skip
    ids["not_hers"] = repo.save_task({"title": "של נועם", "responsible_id": noam, "current_due": "2026-06-17"}, [], [])
    ids["gave_only"] = repo.save_task({"title": "היא רק נתנה", "responsible_id": noam, "issuer_id": dana}, [], [])
    ids["closed"] = repo.save_task({"title": "הושלמה", "responsible_id": dana, "status_id": done}, [], [])
    ctx.set_today(TODAY)
    return ids | {"people": people}


# What the default order gives for Dana: by the due date, a task with no date last, a tie by the rank of the giver.
DEFAULT = ["soon", "shared", "tie_senior", "tie_junior", "late", "undated"]


@pytest.fixture
def dialog(ctx, team, qtbot):
    """The open window. It is closed here and not by qtbot, which would ask about an order that is not saved."""
    dlg = PersonReportDialog(ctx)
    dlg.show()
    qtbot.waitExposed(dlg)
    yield dlg
    dlg.dirty = False
    dlg.close()
    dlg.deleteLater()


@pytest.fixture
def out(tmp_path):
    """An empty folder for the Excel files (tmp_path holds the workspace of the test)."""
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


def pick(dlg, name: str) -> None:
    dlg.person_combo.setCurrentIndex(dlg.person_combo.findText(name))


def titles(dlg) -> list[str]:
    return [dlg.table.item(row, 1).text() for row in range(dlg.table.rowCount())]


def ids_shown(dlg, team) -> list[str]:
    """The keys of `team` of the tasks in the table, top to bottom (the table must show the tasks of `dlg.rows`)."""
    names = {tid: key for key, tid in team.items() if key != "people"}
    assert titles(dlg) == [r.title for r in dlg.rows]
    return [names[r.id] for r in dlg.rows]


def row_text(dlg, row: int) -> list[str]:
    return [dlg.table.item(row, c).text() for c in range(dlg.table.columnCount())]


def pick_dana(dlg) -> None:
    pick(dlg, "דנה לוי")


# ------------------------------------------------------------------------------------------------ opening


def test_the_window_opens_with_nobody_chosen_and_nothing_to_do(dialog):
    assert dialog.person_combo.currentText() == NO_PERSON and dialog.person_combo.currentData() is None
    assert dialog.table.rowCount() == 0
    assert not any(b.isEnabled() for b in (dialog.export_button, dialog.save_button, dialog.default_button))
    assert dialog.status.text() == "בחרו אדם כדי לראות את המשימות שהוא צריך לבצע."
    assert dialog.windowTitle() == "דוח משימות לאדם"


def test_the_people_to_choose_from_are_the_active_ones_in_alphabetical_order(ctx, team, qtbot):
    gone = ctx.repo.add_person("אבא בארכיון")
    ctx.repo.set_person_archived(gone, True)
    dlg = PersonReportDialog(ctx)
    qtbot.addWidget(dlg)
    names = [dlg.person_combo.itemText(i) for i in range(dlg.person_combo.count())]
    assert names == [NO_PERSON, "אבי בכיר", "גלית זוטרה", "דנה לוי", "נועם כהן"]


def test_it_is_a_normal_resizable_window_with_the_three_title_bar_buttons(dialog):
    flags = dialog.windowFlags()
    for hint in (Qt.WindowType.WindowMinMaxButtonsHint, Qt.WindowType.WindowCloseButtonHint, Qt.WindowType.WindowSystemMenuHint):
        assert flags & hint
    assert not flags & Qt.WindowType.FramelessWindowHint
    assert dialog.minimumSize().width() < dialog.width() and dialog.maximumSize().width() > 10000  # nothing is fixed
    dialog.resize(1500, 900)
    assert dialog.width() == 1500


def test_the_texts_are_hebrew_but_for_the_word_excel(dialog, latin_leftovers):
    pick_dana(dialog)
    leftovers = [t for t in latin_leftovers(dialog) if re.search("[A-Za-z]", t.replace("Excel", ""))]
    assert leftovers == []
    assert dialog.export_button.text() == "ייצוא ל־Excel..."


# ------------------------------------------------------------------------------------------------ the tasks of a person


def test_a_person_sees_his_open_tasks_in_the_default_order(dialog, team):
    pick_dana(dialog)
    assert ids_shown(dialog, team) == DEFAULT  # not his: "not_hers", "gave_only"; closed: "closed"
    assert [dialog.table.item(row, 0).text() for row in range(6)] == ["1", "2", "3", "4", "5", "6"]
    assert dialog.status.text() == '6 משימות פתוחות. הסדר לפי מועד היעד (תג"ב).'
    assert [dialog.table.horizontalHeaderItem(c).text() for c in range(9)] == [h for _k, h in report.COLUMNS]


def test_the_columns_of_a_row_are_those_of_the_excel_report(dialog):
    pick_dana(dialog)
    assert row_text(dialog, 0) == ["1", "קרובה", "", "נמוך", "טרם החל", "18/06/2026", "אבי בכיר", "דנה לוי", "1/2"]
    assert row_text(dialog, 1)[1:] == ["משותפת", "", "", "טרם החל", "30/06/2026", "", "נועם כהן", ""]  # a participant's task
    assert row_text(dialog, 5)[1:6] == ["בלי תאריך", "", "", "טרם החל", ""]  # no date: an empty cell, not "None"


def test_the_rank_of_the_giver_decides_between_tasks_due_on_the_same_day(dialog, team):
    pick_dana(dialog)
    shown = ids_shown(dialog, team)
    assert shown.index("tie_senior") < shown.index("tie_junior")


def test_a_person_with_no_open_tasks_gets_an_empty_table_that_says_so(dialog):
    pick(dialog, "גלית זוטרה")
    assert dialog.table.rowCount() == 0 and dialog.status.text() == "אין משימות פתוחות לאדם הזה."
    assert not dialog.export_button.isEnabled()


def test_changing_the_person_shows_his_tasks(dialog, team):
    pick_dana(dialog)
    pick(dialog, "נועם כהן")
    assert sorted(titles(dialog)) == sorted(["משותפת", "של נועם", "היא רק נתנה"])
    pick(dialog, NO_PERSON)
    assert dialog.table.rowCount() == 0 and dialog.person_id is None


def test_a_saved_order_is_shown_and_new_tasks_follow_it(ctx, team, dialog):
    ctx.repo.set_person_task_order(team["people"]["דנה לוי"], [team["undated"], team["late"], team["soon"]])
    pick_dana(dialog)
    assert ids_shown(dialog, team) == ["undated", "late", "soon", "shared", "tie_senior", "tie_junior"]
    assert dialog.saved and not dialog.dirty
    assert dialog.status.text() == "6 משימות פתוחות. הסדר שנשמר."
    assert dialog.default_button.isEnabled() and not dialog.save_button.isEnabled()


def test_a_saved_order_never_brings_back_a_closed_task(ctx, team, dialog):
    ctx.repo.set_person_task_order(team["people"]["דנה לוי"], [team["closed"], team["not_hers"], team["gave_only"], team["late"]])
    pick_dana(dialog)
    assert ids_shown(dialog, team) == ["late", "soon", "shared", "tie_senior", "tie_junior", "undated"]


# ------------------------------------------------------------------------------------------------ moving a row


def test_alt_down_and_alt_up_move_the_selected_row(dialog, team, qtbot):
    pick_dana(dialog)
    dialog.table.setCurrentCell(0, 0)
    dialog.table.setFocus()
    QTest.keyClick(dialog.table, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
    assert ids_shown(dialog, team) == ["shared", "soon", *DEFAULT[2:]]
    assert dialog.table.currentRow() == 1  # the selection goes with the task
    QTest.keyClick(dialog.table, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
    assert ids_shown(dialog, team)[:3] == ["shared", "tie_senior", "soon"] and dialog.table.currentRow() == 2
    QTest.keyClick(dialog.table, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    assert ids_shown(dialog, team) == ["shared", "soon", *DEFAULT[2:]]  # down, down, up: one place down in all
    assert dialog.table.currentRow() == 1 and dialog.dirty


def test_the_first_row_cannot_move_up_and_the_last_cannot_move_down(dialog, team):
    pick_dana(dialog)
    dialog.table.setCurrentCell(0, 0)
    assert not dialog.up_action.isEnabled() and dialog.down_action.isEnabled()
    dialog.table.setCurrentCell(5, 0)
    assert dialog.up_action.isEnabled() and not dialog.down_action.isEnabled()
    dialog.up_action.setEnabled(True)
    dialog._move_selected(1)  # even called by hand it moves nothing
    assert ids_shown(dialog, team) == DEFAULT and not dialog.dirty


@pytest.fixture
def menus(monkeypatch) -> list[list[str]]:
    """The right-click menu is not shown (a real one waits for the user); the entries it would show are listed."""
    shown: list[list[str]] = []

    class ListedMenu(QMenu):
        def exec(self, *_args):
            shown.append([action.text() for action in self.actions()])

    monkeypatch.setattr(person_report, "QMenu", ListedMenu)
    return shown


def test_the_right_click_menu_offers_the_two_moves(dialog, team, menus):
    pick_dana(dialog)
    dialog.table.setCurrentCell(2, 0)
    menu = dialog._build_menu()
    assert [a.text() for a in menu.actions()] == ["הזזה למעלה", "הזזה למטה"] and all(a.isEnabled() for a in menu.actions())
    menu.actions()[1].trigger()  # "הזזה למטה"
    assert ids_shown(dialog, team)[2:4] == ["tie_junior", "tie_senior"]
    dialog._context_menu(QPoint(100, dialog.table.rowViewportPosition(4) + 5))
    assert menus == [["הזזה למעלה", "הזזה למטה"]] and dialog.table.currentRow() == 4  # the row clicked is selected
    dialog._context_menu(QPoint(100, dialog.table.viewport().height() - 1))  # empty space under the rows: no menu
    assert len(menus) == 1


def test_a_move_changes_only_the_screen_until_the_order_is_saved(ctx, team, dialog):
    pick_dana(dialog)
    dialog.table.setCurrentCell(5, 0)
    dialog.up_action.trigger()
    assert dialog.dirty and dialog.status.text() == "6 משימות פתוחות. הסדר שונה ולא נשמר."
    assert dialog.save_button.isEnabled() and dialog.default_button.isEnabled()
    assert ctx.repo.person_task_order(team["people"]["דנה לוי"]) == []  # nothing is written yet


# ------------------------------------------------------------------------------------------------ dragging


def send(widget, kind: QEvent.Type, point: QPoint, buttons=LEFT, button=LEFT) -> None:
    event = QMouseEvent(kind, QPointF(point), QPointF(widget.mapToGlobal(point)), button, buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


def middle(dlg, row: int, dx: int = 0) -> QPoint:
    table = dlg.table
    return QPoint(table.viewport().width() // 2 + dx, table.rowViewportPosition(row) + table.rowHeight(row) // 2)


def drag(dlg, source: int, target_point: QPoint, release: bool = True) -> None:
    """Press on a row, move to the point in two steps, release (a left button held down all the way)."""
    view = dlg.table.viewport()
    start = middle(dlg, source)
    send(view, QEvent.Type.MouseButtonPress, start)
    send(view, QEvent.Type.MouseMove, QPoint(start.x(), (start.y() + target_point.y()) // 2))
    send(view, QEvent.Type.MouseMove, target_point)
    if release:
        send(view, QEvent.Type.MouseButtonRelease, target_point, buttons=Qt.MouseButton.NoButton)
        QApplication.processEvents()  # the move is made after the release has been handled


def test_dragging_a_row_down_puts_it_in_the_place_of_the_row_it_is_dropped_on(dialog, team):
    pick_dana(dialog)
    drag(dialog, 0, middle(dialog, 3))
    assert ids_shown(dialog, team) == ["shared", "tie_senior", "tie_junior", "soon", "late", "undated"]
    assert dialog.table.currentRow() == 3 and dialog.dirty


def test_dragging_a_row_up(dialog, team):
    pick_dana(dialog)
    drag(dialog, 4, middle(dialog, 1))
    assert ids_shown(dialog, team) == ["soon", "late", "shared", "tie_senior", "tie_junior", "undated"]
    assert dialog.table.currentRow() == 1


def test_a_line_shows_where_the_row_will_land_and_goes_when_it_is_dropped(dialog):
    pick_dana(dialog)
    line, view = dialog.drag.line, dialog.table.viewport()
    drag(dialog, 1, middle(dialog, 4), release=False)
    assert line.isVisible() and view.cursor().shape() == Qt.CursorShape.ClosedHandCursor
    bottom_of_row_4 = dialog.table.rowViewportPosition(4) + dialog.table.rowHeight(4)
    assert abs(line.y() + 1 - bottom_of_row_4) <= 1  # going down: under the row it will pass
    send(view, QEvent.Type.MouseMove, middle(dialog, 0))
    assert abs(line.y() + 1 - dialog.table.rowViewportPosition(0)) <= 1  # going up: above the row it will pass
    send(view, QEvent.Type.MouseMove, middle(dialog, 1))
    assert not line.isVisible()  # back on its own row: no move
    send(view, QEvent.Type.MouseButtonRelease, middle(dialog, 1), buttons=Qt.MouseButton.NoButton)
    QApplication.processEvents()
    assert not line.isVisible() and view.cursor().shape() != Qt.CursorShape.ClosedHandCursor
    assert not dialog.dirty


def test_dropping_below_the_last_row_or_above_the_first_goes_to_the_end_or_the_start(dialog, team):
    pick_dana(dialog)
    height = dialog.table.viewport().height()
    assert dialog.table.rowViewportPosition(5) + dialog.table.rowHeight(5) < height  # there is room under the rows
    drag(dialog, 1, QPoint(100, height - 2))
    assert ids_shown(dialog, team)[-1] == "shared"
    drag(dialog, 3, QPoint(100, -20))
    assert ids_shown(dialog, team) == ["late", "soon", "tie_senior", "tie_junior", "undated", "shared"]
    assert dialog.table.currentRow() == 0


def test_a_click_selects_a_row_and_a_tiny_movement_is_not_a_drag(dialog, team):
    pick_dana(dialog)
    view, start = dialog.table.viewport(), middle(dialog, 2)
    send(view, QEvent.Type.MouseButtonPress, start)
    send(view, QEvent.Type.MouseMove, start + QPoint(0, 3))  # under the drag distance
    send(view, QEvent.Type.MouseButtonRelease, start + QPoint(0, 3), buttons=Qt.MouseButton.NoButton)
    QApplication.processEvents()
    assert dialog.table.currentRow() == 2 and ids_shown(dialog, team) == DEFAULT and not dialog.dirty


def test_pressing_in_the_empty_space_under_the_rows_starts_no_drag(dialog, team):
    pick_dana(dialog)
    view = dialog.table.viewport()
    empty = QPoint(100, view.height() - 3)
    send(view, QEvent.Type.MouseButtonPress, empty)
    send(view, QEvent.Type.MouseMove, QPoint(100, 10))
    send(view, QEvent.Type.MouseMove, QPoint(100, 40))
    send(view, QEvent.Type.MouseButtonRelease, QPoint(100, 40), buttons=Qt.MouseButton.NoButton)
    QApplication.processEvents()
    assert ids_shown(dialog, team) == DEFAULT and not dialog.drag.line.isVisible()


def test_a_right_button_press_never_starts_a_drag(dialog, team, menus):
    pick_dana(dialog)
    view, start = dialog.table.viewport(), middle(dialog, 0)
    right = Qt.MouseButton.RightButton
    send(view, QEvent.Type.MouseButtonPress, start, buttons=right, button=right)
    send(view, QEvent.Type.MouseMove, middle(dialog, 3), buttons=right, button=Qt.MouseButton.NoButton)
    send(view, QEvent.Type.MouseButtonRelease, middle(dialog, 3), buttons=Qt.MouseButton.NoButton, button=right)
    QApplication.processEvents()
    assert ids_shown(dialog, team) == DEFAULT


def test_several_drags_in_a_row_keep_every_task_once(dialog, team):
    pick_dana(dialog)
    for source, target in ((0, 5), (2, 0), (4, 1), (5, 5), (1, 3)):
        drag(dialog, source, middle(dialog, target))
    assert sorted(ids_shown(dialog, team)) == sorted(DEFAULT) and dialog.table.rowCount() == 6


# ------------------------------------------------------------------------------------------------ saving and forgetting


def test_saving_keeps_the_order_for_this_person_only(ctx, team, dialog):
    pick_dana(dialog)
    drag(dialog, 0, middle(dialog, 3))
    dialog.save_button.click()
    people = team["people"]
    assert ctx.repo.person_task_order(people["דנה לוי"]) == [team[k] for k in ("shared", "tie_senior", "tie_junior", "soon", "late", "undated")]
    assert ctx.repo.person_task_order(people["נועם כהן"]) == []
    assert not dialog.dirty and dialog.saved and not dialog.save_button.isEnabled()
    assert dialog.status.text() == "6 משימות פתוחות. הסדר שנשמר." and dialog.table.currentRow() == 3


def test_the_saved_order_is_there_when_the_window_is_opened_again(ctx, team, dialog, qtbot):
    pick_dana(dialog)
    dialog.table.setCurrentCell(5, 0)
    dialog.up_action.trigger()
    dialog.save_button.click()
    again = PersonReportDialog(ctx)
    qtbot.addWidget(again)
    pick_dana(again)
    assert titles(again) == titles(dialog) and again.saved


def test_a_task_added_after_saving_follows_the_saved_ones(ctx, team, dialog):
    pick_dana(dialog)
    dialog.table.setCurrentCell(5, 0)
    dialog.up_action.trigger()
    dialog.save_button.click()
    saved = titles(dialog)
    ctx.repo.save_task({"title": "חדשה ודחופה", "responsible_id": team["people"]["דנה לוי"], "current_due": "2026-06-16"}, [], [])
    pick(dialog, "נועם כהן")
    pick_dana(dialog)
    assert titles(dialog) == [*saved, "חדשה ודחופה"]


def test_default_asks_first_and_names_what_goes(ctx, team, dialog, dialogs):
    pick_dana(dialog)
    dialog.table.setCurrentCell(5, 0)
    dialog.up_action.trigger()
    dialog.save_button.click()
    dialogs.expect("ask", False)  # "ביטול"
    dialog.default_button.click()
    question, kwargs = dialogs.calls[-1][1][0], dialogs.calls[-1][2]
    assert "הסדר ששמרתם" in question and "יימחק" in question and question.endswith("להמשיך?")
    assert kwargs["no"] == "ביטול" and kwargs["yes"] != "ביטול" and not kwargs.get("default_yes")  # cancel is the default
    assert ctx.repo.person_task_order(team["people"]["דנה לוי"]) != [] and dialog.saved  # nothing was forgotten
    dialogs.expect("ask", True)
    dialog.default_button.click()
    assert ctx.repo.person_task_order(team["people"]["דנה לוי"]) == []
    assert ids_shown(dialog, team) == DEFAULT and not dialog.saved and not dialog.dirty
    assert not dialog.default_button.isEnabled() and dialog.status.text().endswith('הסדר לפי מועד היעד (תג"ב).')


def test_default_also_cancels_a_change_that_was_not_saved(ctx, team, dialog, dialogs):
    pick_dana(dialog)
    drag(dialog, 0, middle(dialog, 4))
    dialogs.expect("ask", True)
    dialog.default_button.click()
    assert "שלא נשמרו" in dialogs.calls[-1][1][0] and "יבוטלו" in dialogs.calls[-1][1][0]
    assert ids_shown(dialog, team) == DEFAULT and not dialog.dirty


def test_default_is_unavailable_when_there_is_nothing_to_forget(dialog):
    pick_dana(dialog)
    assert not dialog.default_button.isEnabled()


# ------------------------------------------------------------------------------------------------ leaving without saving


def test_closing_with_an_unsaved_order_asks_and_can_save_discard_or_stay(ctx, team, dialog, dialogs):
    pick_dana(dialog)
    drag(dialog, 0, middle(dialog, 3))
    mine = team["people"]["דנה לוי"]
    dialogs.expect("choose", 2)  # "חזרה"
    dialog.reject()
    assert dialog.isVisible() and dialog.dirty and ctx.repo.person_task_order(mine) == []
    assert dialogs.calls[-1][1][1] == ["שמירה", "ללא שמירה", "חזרה"] and dialogs.calls[-1][1][0].startswith("הסדר של המשימות שונה")
    dialogs.expect("choose", None)  # Esc on the question means stay
    dialog.reject()
    assert dialog.isVisible()
    dialogs.expect("choose", 1)  # "ללא שמירה"
    dialog.reject()
    assert not dialog.isVisible() and ctx.repo.person_task_order(mine) == []


def test_closing_with_an_unsaved_order_can_save_it(ctx, team, dialog, dialogs):
    pick_dana(dialog)
    drag(dialog, 0, middle(dialog, 3))
    dialogs.expect("choose", 0)  # "שמירה"
    dialog.reject()
    assert not dialog.isVisible()
    assert ctx.repo.person_task_order(team["people"]["דנה לוי"])[0] == team["shared"]


def test_closing_a_window_with_nothing_unsaved_asks_nothing(dialog):
    pick_dana(dialog)
    dialog.reject()  # the `dialogs` fixture fails the test on any question
    assert not dialog.isVisible()


def test_the_title_bar_close_button_asks_too(dialog, dialogs):
    pick_dana(dialog)
    drag(dialog, 0, middle(dialog, 3))
    dialogs.expect("choose", 2)
    dialog.close()
    assert dialog.isVisible()


def test_changing_the_person_with_an_unsaved_order_asks_and_can_stay(ctx, team, dialog, dialogs):
    pick_dana(dialog)
    drag(dialog, 0, middle(dialog, 3))
    shown = titles(dialog)
    dialogs.expect("choose", 2)  # stay with Dana
    pick(dialog, "נועם כהן")
    assert dialog.person_combo.currentText() == "דנה לוי" and dialog.person_id == team["people"]["דנה לוי"]
    assert titles(dialog) == shown and dialog.dirty  # her unsaved order is still on the screen
    dialogs.expect("choose", 1)  # go on without saving
    pick(dialog, "נועם כהן")
    assert dialog.person_combo.currentText() == "נועם כהן" and not dialog.dirty
    assert ctx.repo.person_task_order(team["people"]["דנה לוי"]) == []


def test_changing_the_person_can_save_the_order_of_the_person_left(ctx, team, dialog, dialogs):
    pick_dana(dialog)
    drag(dialog, 0, middle(dialog, 3))
    dialogs.expect("choose", 0)
    pick(dialog, "נועם כהן")
    assert dialog.person_combo.currentText() == "נועם כהן"
    assert ctx.repo.person_task_order(team["people"]["דנה לוי"])[0] == team["shared"]
    assert ctx.repo.person_task_order(team["people"]["נועם כהן"]) == []


# ------------------------------------------------------------------------------------------------ the Excel file


def test_export_writes_the_order_on_the_screen_even_when_it_is_not_saved(dialog, dialogs, out, team):
    pick_dana(dialog)
    drag(dialog, 0, middle(dialog, 3))
    target = str(out / "דוח.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    dialog.export_button.click()
    sheet = load_workbook(target)["דוח משימות"]
    assert sheet["A1"].value == "דוח משימות: דנה לוי" and sheet["A2"].value == "תאריך: 15/06/2026"
    assert [sheet.cell(line, 2).value for line in range(5, 11)] == titles(dialog)
    assert [sheet.cell(line, 1).value for line in range(5, 11)] == [1, 2, 3, 4, 5, 6]
    assert sheet.cell(8, 6).value.date() == date(2026, 6, 18)  # the first task of the default order, now fourth
    message = dialogs.texts("say")[0]
    assert ltr(target) in message and "מספר המשימות: 6" in message


def test_the_file_is_offered_under_the_name_of_the_person_and_the_day(dialog, dialogs, out):
    pick_dana(dialog)
    dialogs.expect("pick_save_file", None)  # the user cancels
    dialog.export_button.click()
    title, name_filter, default_name = dialogs.calls[-1][1][:3]
    assert title == "ייצוא דוח משימות ל־Excel" and "*.xlsx" in name_filter
    assert default_name == "דוח משימות דנה לוי 2026-06-15.xlsx"
    assert list(out.iterdir()) == []  # cancelled: nothing was written


def test_the_name_of_the_file_never_holds_what_windows_forbids(ctx, team, qtbot, dialogs):
    odd = ctx.repo.add_person('מה/זה:"שם"?')
    ctx.repo.save_task({"title": "משימה", "responsible_id": odd}, [], [])
    dlg = PersonReportDialog(ctx)
    qtbot.addWidget(dlg)
    pick(dlg, 'מה/זה:"שם"?')
    dialogs.expect("pick_save_file", None)
    dlg.export_button.click()
    name = dialogs.calls[-1][1][2]
    assert name == "דוח משימות מה זה שם 2026-06-15.xlsx" and not set('/:"?*<>|\\') & set(name)


def test_the_file_is_written_in_a_worker_thread(dialog, dialogs, out, monkeypatch):
    pick_dana(dialog)
    seen = []
    write = report.write_person_report

    def spy(*args):
        seen.append(threading.current_thread())
        write(*args)

    monkeypatch.setattr(report, "write_person_report", spy)
    dialogs.expect("pick_save_file", str(out / "x.xlsx"))
    dialogs.expect("say")
    dialog.export_button.click()
    assert seen and seen[0] is not threading.main_thread() and (out / "x.xlsx").is_file()


def test_a_file_that_is_open_in_excel_is_reported_and_nothing_is_left(dialog, dialogs, out, monkeypatch):
    pick_dana(dialog)
    target = out / "x.xlsx"
    dialogs.expect("pick_save_file", str(target))
    dialogs.expect("error")
    with monkeypatch.context() as patch:  # monkeypatch.undo() would also undo the patches of `dialogs`
        patch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(PermissionError()))
        dialog.export_button.click()
    assert not target.exists() and list(out.iterdir()) == []
    assert "פתוח ב־Excel" in dialogs.texts("error")[0] and ltr(str(target)) in dialogs.texts("error")[0]
    assert dialog.isEnabled() and dialog.table.rowCount() == 6  # the window is as it was


# ------------------------------------------------------------------------------------------------ the entry in the menu


@pytest.fixture
def window(ctx, qtbot):
    win = MainWindow(ctx)
    win.resize(1366, 768)
    win.show()
    qtbot.waitExposed(win)
    yield win
    win.hide()
    win.deleteLater()


def test_the_export_menu_has_the_personal_report_and_it_opens_the_window(window, ctx, monkeypatch):
    menu = window.export_button.menu()
    texts = [a.text() for a in menu.actions()]
    assert "דוח משימות לאדם..." in texts and texts.index("דוח משימות לאדם...") == 2  # after the two exports of tasks
    opened = []
    monkeypatch.setattr(PersonReportDialog, "exec", lambda self: opened.append((self.ctx, self.parent())) or QDialog.DialogCode.Rejected)
    menu.actions()[texts.index("דוח משימות לאדם...")].trigger()
    assert opened == [(ctx, window)]


def test_open_dialog_shows_the_window_and_cleans_it_up(ctx, team, qtbot, modal):
    closed = []

    def inspect(dlg):
        assert isinstance(dlg, PersonReportDialog) and dlg.isModal()
        dlg.reject()
        closed.append(dlg)

    modal(inspect)
    person_report.open_dialog(ctx, None)
    assert closed
