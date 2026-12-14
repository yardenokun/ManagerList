"""TasksPage: the table, search and filters, column choice, row actions, and the link with the task dialog.
Real repository and the real task table; message boxes and the Explorer helper are patched (see conftest)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import types
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QMenu

from manager_ist import workspace
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.task_table import COLUMNS
from manager_ist.ui.tasks_page import TasksPage
from manager_ist.ui.widgets import MENU_MARK

ROOT = Path(__file__).resolve().parents[2]
NIQQUD_TITLE = "בדיקת איכות של מסמך סופי"


# ------------------------------------------------------------------------------------------------ helpers


def add_task(ctx, title: str, steps: tuple = (), **fields) -> int:
    task_id = ctx.repo.save_task({"title": title, **fields}, [], [{"title": t, "done": d} for t, d in steps])
    ctx.refresh()
    return task_id


def make_page(ctx, qtbot) -> TasksPage:
    """A page the user sees: a hidden page only notes a change and redraws when it is shown."""
    page = TasksPage(ctx)
    qtbot.addWidget(page)
    page.show()
    return page


def shown_ids(page) -> list[int]:
    model = page.table.model()
    return [int(model.index(row, 0).data()) for row in range(model.rowCount())]


def shown_titles(page) -> list[str]:
    model = page.table.model()
    return [model.index(row, 1).data() for row in range(model.rowCount())]


def status_id(ctx, kind: str) -> int:
    return next(s["id"] for s in ctx.repo.list_items("status") if s["kind"] == kind)


def action(menu: QMenu, text: str):
    return next(a for a in menu.actions() if a.text() == text)


def menu_texts(menu: QMenu) -> list[str]:
    return [a.text() for a in menu.actions()]


def pop_up(button) -> list[str]:
    """Opens the real drop-down menu of a button, returns the texts it shows and closes it again."""
    button.showMenu()
    menu = QApplication.activePopupWidget()
    assert isinstance(menu, QMenu)
    texts = [a.text() for a in menu.actions()]
    menu.close()
    return texts


def settle() -> None:
    """Lets the context redraw the pages (it coalesces the refresh requests of one event-loop turn)."""
    QTest.qWait(20)


def show(page, qtbot, size=(1100, 700)) -> None:
    page.resize(*size)
    page.show()
    qtbot.waitExposed(page)


@pytest.fixture
def edits(ctx, monkeypatch):
    """Records the calls of ctx.edit_task instead of opening the dialog."""
    calls = []
    monkeypatch.setattr(ctx, "edit_task", lambda task_id=None, parent=None: calls.append((task_id, parent)) or False)
    return calls


@pytest.fixture
def three(ctx):
    """Three tasks: open with steps (2 of 4 done), open without steps, completed."""
    ids = types.SimpleNamespace()
    ids.steps = add_task(ctx, "משימה עם שלבים", [("א", True), ("ב", True), ("ג", False), ("ד", False)],
                         status_id=status_id(ctx, "in_progress"), current_due="2026-12-20")  # fmt: skip
    ids.plain = add_task(ctx, "משימה בלי שלבים", folder="D:\\Data\\תיקייה", status_id=status_id(ctx, "not_started"))
    ids.done = add_task(ctx, "משימה שהושלמה", status_id=status_id(ctx, "done"), completed_date="2026-11-01")
    return ids


# ------------------------------------------------------------------------------------------------ showing tasks


def test_page_shows_the_tasks_and_the_count(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    assert shown_ids(page) == [three.steps, three.plain, three.done]
    assert page.count_label.text() == "3 משימות מתוך 3"
    ctx.filters.set(text="שלבים")
    assert shown_ids(page) == [three.steps, three.plain]  # "משימה עם שלבים" and "משימה בלי שלבים"
    assert page.count_label.text() == "2 משימות מתוך 3"
    ctx.filters.set(text="עם שלבים")
    assert page.count_label.text() == "משימה אחת מתוך 3"
    ctx.filters.set(text="אין כזה")
    assert page.count_label.text() == "0 משימות מתוך 3" and shown_ids(page) == []
    assert not page.table.empty_label.isHidden()


def test_the_total_counts_only_tasks_that_are_not_archived(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    ctx.repo.set_task_archived(three.done, True)
    ctx.refresh()
    assert shown_ids(page) == [three.steps, three.plain]
    assert page.count_label.text() == "2 משימות מתוך 2"
    page.archive_toggle.setChecked(True)
    assert shown_ids(page) == [three.steps, three.plain, three.done]
    assert page.count_label.text() == "3 משימות מתוך 3"
    assert shown_titles(page)[2] == "משימה שהושלמה (בארכיון)"  # the table marks archived tasks
    assert shown_titles(page)[0] == "משימה עם שלבים"
    page.archive_toggle.setChecked(False)
    assert shown_ids(page) == [three.steps, three.plain]


def test_page_follows_the_shared_filters(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    ctx.filters.set(status_id=status_id(ctx, "done"))
    assert shown_ids(page) == [three.done]
    ctx.filters.reset()
    assert shown_ids(page) == [three.steps, three.plain, three.done]
    page.filter_panel.combos["status_id"].setCurrentIndex(page.filter_panel.combos["status_id"].findData(status_id(ctx, "not_started")))
    assert ctx.filters.value.status_id == status_id(ctx, "not_started") and shown_ids(page) == [three.plain]


def test_page_refreshes_when_the_data_changes(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    new_id = ctx.repo.save_task({"title": "משימה חדשה מבחוץ"}, [], [])  # a write from anywhere
    qtbot.waitUntil(lambda: new_id in shown_ids(page), timeout=2000)
    assert page.count_label.text() == "4 משימות מתוך 4"
    ctx.repo.save_task({"id": new_id, "title": "שם אחר"}, [], [])
    qtbot.waitUntil(lambda: "שם אחר" in shown_titles(page), timeout=2000)


def test_a_hidden_page_redraws_when_it_is_shown_not_at_every_change(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    page.hide()
    new_id = ctx.repo.save_task({"title": "משימה חדשה בזמן שהעמוד מוסתר"}, [], [])
    ctx.refresh()
    ctx.filters.set(text="חדשה")
    assert page._stale and new_id not in shown_ids(page) and len(shown_ids(page)) == 3  # nobody sees it
    assert page.search.text() == "חדשה"  # only the search text follows (it is cheap and must not be left behind)
    page.show()
    assert not page._stale and shown_ids(page) == [new_id] and page.count_label.text() == "משימה אחת מתוך 4"
    page.hide()
    ctx.filters.reset()
    assert page._stale and shown_ids(page) == [new_id]
    page.refresh()  # called directly (as the tests do), it always draws, hidden or not
    assert not page._stale and len(shown_ids(page)) == 4


def test_selection_is_kept_by_task_number_after_a_refresh(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    page.table.select_id(three.plain)
    ctx.repo.save_task({"id": three.steps, "title": "שונה"}, [], [])  # the order and content change
    ctx.refresh()
    assert page.table.selected_ids() == [three.plain]
    page.table.selectAll()
    ctx.filters.set(text="משימה")  # the renamed task no longer matches: it leaves the table and the selection
    assert page.table.selected_ids() == [three.plain, three.done]
    ctx.filters.set(text="בלי")
    assert page.table.selected_ids() == [three.plain]
    ctx.filters.reset()
    assert page.table.selected_ids() == [three.plain]


# ------------------------------------------------------------------------------------------------ search


def test_search_box_and_the_shared_filter_stay_in_sync(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    page.search.setText("בלי")
    QTest.keyClick(page.search, Qt.Key.Key_Return)  # Enter searches at once (typing waits 250 ms)
    assert ctx.filters.value.text == "בלי" and shown_ids(page) == [three.plain]
    ctx.filters.set(text="שהושלמה")  # the header search box writes here
    assert page.search.text() == "שהושלמה" and shown_ids(page) == [three.done]
    ctx.filters.reset()
    assert page.search.text() == "" and len(shown_ids(page)) == 3
    page.search.setText("עם")
    qtbot.waitUntil(lambda: ctx.filters.value.text == "עם", timeout=2000)  # typing: after a short pause
    assert shown_ids(page) == [three.steps]
    page.search.clear()
    assert ctx.filters.value.text == "" and len(shown_ids(page)) == 3


def test_search_ignores_niqqud_and_final_letters(ctx, qtbot):
    final = add_task(ctx, NIQQUD_TITLE)
    add_task(ctx, "משהו אחר לגמרי")
    ana = ctx.repo.add_person("אלון נחום")
    by_person = add_task(ctx, "משימה ללא מילת חיפוש", responsible_id=ana)
    page = make_page(ctx, qtbot)
    for typed, expected in (
        ("סופי", [final]), ("סופִי", [final]), ("סוּפִי", [final]),  # niqqud in the search text
        ("מסמכ", [final]), ("מסמך", [final]), ("אייכות", []),  # final letters are folded
        ("נחומ", [by_person]), ("נחום", [by_person]), ("נָחוּם", [by_person]),
        ("איכות סופי", [final]), ("סופי איכות", [final]),
    ):  # fmt: skip
        ctx.filters.set(text=typed)
        assert shown_ids(page) == expected, typed
    ctx.filters.set(text=str(final))  # the task number is searchable too
    assert final in shown_ids(page)


# ------------------------------------------------------------------------------------------------ edit and add


def test_double_click_edits_the_task(ctx, three, qtbot, edits):
    page = make_page(ctx, qtbot)
    show(page, qtbot)
    row = shown_ids(page).index(three.plain)
    rect = page.table.visualRect(page.table.model().index(row, 1))
    viewport = page.table.viewport()
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=rect.center())  # like a user: first press, then the double click
    assert edits == []  # one click only selects
    QTest.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=rect.center())
    assert edits == [(three.plain, page)]
    page.hide()


def test_enter_edits_the_current_task(ctx, three, qtbot, edits):
    page = make_page(ctx, qtbot)
    page.table.select_id(three.done)
    QTest.keyClick(page.table, Qt.Key.Key_Return)
    assert edits == [(three.done, page)]


ADD_MENU = ["משימה חדשה", "העלאת רשימת משימות מקובץ Excel…", "הורדת תבנית לרשימת משימות…"]


def test_add_button_offers_a_new_task_a_list_from_excel_and_its_template(ctx, three, qtbot, edits):
    page = make_page(ctx, qtbot)
    assert page.add_button.menu() is page.add_menu and page.add_menu.isEmpty()  # filled when it first opens
    assert pop_up(page.add_button) == ADD_MENU
    assert pop_up(page.add_button) == ADD_MENU  # the second opening does not add the actions again
    assert edits == []  # opening the menu adds nothing
    action(page.add_menu, "משימה חדשה").trigger()
    assert edits == [(None, page)]


def test_the_keyboard_opens_the_add_menu(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    show(page, qtbot)
    page.add_button.setFocus()
    QTest.keyClick(page.add_button, Qt.Key.Key_Space)
    menu = QApplication.activePopupWidget()
    assert menu is page.add_menu and [a.text() for a in menu.actions()] == ADD_MENU
    menu.close()
    page.hide()


def test_the_add_menu_reaches_the_excel_dialogs(ctx, three, qtbot, edits, dialogs, tmp_path):
    page = make_page(ctx, qtbot)
    pop_up(page.add_button)
    dialogs.expect("pick_open_file", None)
    action(page.add_menu, ADD_MENU[1]).trigger()
    assert [name for name, *_ in dialogs.calls] == ["pick_open_file"]  # cancelled: nothing else happens
    target = str(tmp_path / "תבנית.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    action(page.add_menu, ADD_MENU[2]).trigger()
    assert dialogs.calls[1][0] == "pick_save_file" and os.path.getsize(target) > 0
    assert edits == []


def test_add_and_edit_through_the_real_dialog(ctx, qtbot, modal):
    page = make_page(ctx, qtbot)

    def add(dialog):
        dialog.title.setText("נוצרה מהעמוד")
        dialog.save_button.click()

    modal(add)
    pop_up(page.add_button)
    action(page.add_menu, "משימה חדשה").trigger()
    qtbot.waitUntil(lambda: shown_titles(page) == ["נוצרה מהעמוד"], timeout=2000)  # redrawn after saving
    task_id = shown_ids(page)[0]

    def rename(dialog):
        assert dialog.windowTitle() == f"עריכת משימה #{task_id}"
        dialog.title.setText("שונתה מהעמוד")
        dialog.save_button.click()

    modal(rename)
    page.edit_task(task_id)
    qtbot.waitUntil(lambda: shown_titles(page) == ["שונתה מהעמוד"], timeout=2000)


# ------------------------------------------------------------------------------------------------ mark done


def test_mark_done_without_open_steps_asks_nothing(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    page.mark_done([three.plain])
    task = ctx.repo.get_task(three.plain)
    assert task["status_id"] == status_id(ctx, "done") and task["completed_date"] == date.today().isoformat()
    assert dialogs.calls == []


def test_mark_done_with_open_steps_complete_everything(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    dialogs.expect("choose", 0)
    page.mark_done([three.steps])
    [(name, args, kwargs)] = dialogs.calls
    assert name == "choose" and "להשלים גם את כל השלבים?" in args[0]
    assert "2 שלבים שלא הושלמו" in args[0]
    assert args[1] == ["השלם הכול", "השאר את השלבים", "ביטול"]
    task = ctx.repo.get_task(three.steps)
    assert task["status_id"] == status_id(ctx, "done")
    assert all(step["done"] for step in task["steps"])
    row = next(r for r in ctx.tasks() if r.id == three.steps)
    assert row.progress == 100 and row.steps_done == 4


def test_mark_done_can_leave_the_steps_alone(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    dialogs.expect("choose", 1)
    page.mark_done([three.steps])
    task = ctx.repo.get_task(three.steps)
    assert task["status_id"] == status_id(ctx, "done")
    assert [s["done"] for s in task["steps"]] == [True, True, False, False]


@pytest.mark.parametrize("answer", [2, None])
def test_mark_done_can_be_cancelled(ctx, three, qtbot, dialogs, answer):
    page = make_page(ctx, qtbot)
    before = ctx.repo.get_task(three.steps)
    dialogs.expect("choose", answer)
    page.mark_done([three.steps])
    assert ctx.repo.get_task(three.steps) == before


def test_mark_done_of_several_tasks_asks_once(ctx, three, qtbot, dialogs):
    cancelled = add_task(ctx, "בוטלה", status_id=status_id(ctx, "cancelled"))
    more = add_task(ctx, "עוד אחת עם שלבים", [("x", False)], status_id=status_id(ctx, "in_progress"))
    page = make_page(ctx, qtbot)
    done_before = ctx.repo.get_task(three.done)
    dialogs.expect("choose", 0)
    page.mark_done([three.steps, three.plain, three.done, cancelled, more])
    assert len(dialogs.texts("choose")) == 1 and "ב־2 מהמשימות שנבחרו" in dialogs.texts("choose")[0]
    done = status_id(ctx, "done")
    assert [ctx.repo.get_task(i)["status_id"] for i in (three.steps, three.plain, more)] == [done] * 3
    assert ctx.repo.get_task(three.done) == done_before  # already completed: untouched
    assert ctx.repo.get_task(cancelled)["status_id"] == status_id(ctx, "cancelled")  # cancelled: not reopened as done
    assert all(s["done"] for i in (three.steps, more) for s in ctx.repo.get_task(i)["steps"])


def test_mark_done_with_nothing_open_does_nothing(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    page.mark_done([three.done])
    page.mark_done([])
    assert dialogs.calls == []


def test_mark_done_is_all_or_nothing(ctx, three, qtbot, dialogs):
    with ctx.repo.conn:  # a damaged workspace: the repository itself refuses to archive the last "done" status
        ctx.repo.conn.execute("UPDATE status SET archived = 1 WHERE kind = 'done'")
    page = make_page(ctx, qtbot)
    before = ctx.repo.get_task(three.steps)
    dialogs.expect("choose", 0)
    dialogs.expect("error")
    page.mark_done([three.steps])
    assert "סטטוס פעיל מסוג הושלם" in dialogs.texts("error")[0]
    assert ctx.repo.get_task(three.steps) == before  # the steps were not completed either


# ------------------------------------------------------------------------------------------------ archive


def test_archive_asks_and_hides_the_task(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    dialogs.expect("ask", False, True)
    page.set_archived([three.plain], True)  # "cancel"
    assert ctx.repo.get_task(three.plain)["archived_at"] is None
    page.set_archived([three.plain], True)
    assert ctx.repo.get_task(three.plain)["archived_at"] is not None
    settle()
    assert shown_ids(page) == [three.steps, three.done]
    text = dialogs.texts("ask")[0]
    assert '"משימה בלי שלבים"' in text and "לארכיון" in text
    assert dialogs.calls[0][2] == {"yes": "העברה לארכיון", "no": "ביטול"}


def test_archive_and_restore_several_tasks(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    dialogs.expect("ask", True, True)
    page.set_archived([three.steps, three.plain, three.done], True)
    assert "3 משימות" in dialogs.texts("ask")[0]
    settle()
    assert shown_ids(page) == []
    page.archive_toggle.setChecked(True)
    assert len(shown_ids(page)) == 3
    page.set_archived([three.steps, three.plain], False)  # restore
    assert "לשחזר 2 משימות" in dialogs.texts("ask")[1]
    assert all(ctx.repo.get_task(i)["archived_at"] is None for i in (three.steps, three.plain))
    assert ctx.repo.get_task(three.done)["archived_at"] is not None


def test_archive_ignores_tasks_that_are_already_in_that_state(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    page.set_archived([three.plain], False)  # not archived: nothing to restore, nothing to ask
    page.set_archived([], True)
    assert dialogs.calls == []


def test_delete_key_archives_the_selection_after_confirming(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    show(page, qtbot)
    page.activateWindow()
    page.table.select_id(three.plain)
    page.table.setFocus()
    qtbot.waitUntil(lambda: QApplication.focusWidget() is page.table, timeout=3000)
    dialogs.expect("ask", False, True)
    QTest.keyClick(page.table, Qt.Key.Key_Delete)
    assert ctx.repo.get_task(three.plain)["archived_at"] is None  # answered "cancel"
    QTest.keyClick(page.table, Qt.Key.Key_Delete)
    assert ctx.repo.get_task(three.plain)["archived_at"] is not None
    assert len(dialogs.texts("ask")) == 2
    page.hide()


# ------------------------------------------------------------------------------------------------ delete for good


def archive_all(ctx, *ids: int) -> None:
    for task_id in ids:
        ctx.repo.set_task_archived(task_id, True)
    ctx.refresh()


def stored_ids(ctx) -> set[int]:
    return {r["id"] for r in ctx.repo.conn.execute("SELECT id FROM task")}


def test_the_empty_archive_button_is_there_only_while_the_archive_is_shown(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    assert page.empty_archive_button.isHidden()
    page.archive_toggle.setChecked(True)
    assert not page.empty_archive_button.isHidden() and not page.empty_archive_button.isEnabled()  # nothing in it
    archive_all(ctx, three.done)
    settle()
    assert page.empty_archive_button.isEnabled()
    page.archive_toggle.setChecked(False)
    assert page.empty_archive_button.isHidden()


def test_deleting_asks_first_and_deletes_any_tasks_archived_or_not(ctx, three, qtbot, dialogs):
    archive_all(ctx, three.plain)
    page = make_page(ctx, qtbot)
    dialogs.expect("ask", False, True)
    page.delete([three.plain, three.steps])  # "cancel"
    assert stored_ids(ctx) == {three.steps, three.plain, three.done}
    page.delete([three.plain, three.steps])  # one archived task and one that is not
    assert stored_ids(ctx) == {three.done}
    settle()
    text = dialogs.texts("ask")[1]
    assert "2 משימות" in text and "לצמיתות" in text and "אי אפשר לבטל" in text
    assert "קבצים ותיקיות בדיסק לא יימחקו" in text
    assert "אפשר להעביר לארכיון במקום" in text  # one of them is not archived
    assert dialogs.calls[1][2] == {"yes": "מחיקה לצמיתות", "no": "ביטול"}  # the default answer is "cancel"


def test_deleting_one_task_names_it_and_deleting_archived_ones_does_not_suggest_the_archive(
    ctx, three, qtbot, dialogs
):
    archive_all(ctx, three.plain, three.done)
    page = make_page(ctx, qtbot)
    dialogs.expect("ask", True, True)
    page.delete([three.steps])
    page.delete([three.plain, three.done])
    one, two = dialogs.texts("ask")
    assert '"משימה עם שלבים"' in one and "אפשר להעביר לארכיון במקום" in one
    assert "2 משימות" in two and "אפשר להעביר לארכיון במקום" not in two
    assert stored_ids(ctx) == set()


def test_deleting_nothing_asks_nothing(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    page.delete([])
    page.delete([987654])  # not a task of this list
    assert dialogs.calls == [] and len(stored_ids(ctx)) == 3


def test_empty_archive_deletes_every_archived_task_also_the_ones_a_filter_hides(ctx, three, qtbot, dialogs):
    archive_all(ctx, three.steps, three.plain, three.done)
    page = make_page(ctx, qtbot)
    page.archive_toggle.setChecked(True)
    ctx.filters.set(text="שלבים")  # two of the three are shown
    assert len(shown_ids(page)) == 2
    spare = add_task(ctx, "משימה פעילה")
    dialogs.expect("ask", False, True)
    page.empty_archive_button.click()  # "cancel"
    assert len(stored_ids(ctx)) == 4
    page.empty_archive_button.click()
    assert stored_ids(ctx) == {spare}
    assert "כל המשימות שבארכיון (3)" in dialogs.texts("ask")[1]
    settle()
    assert shown_ids(page) == [] and not page.empty_archive_button.isEnabled()


def test_a_failed_delete_is_reported_and_nothing_is_lost(ctx, three, qtbot, dialogs, monkeypatch):
    archive_all(ctx, three.plain)
    page = make_page(ctx, qtbot)

    def refuse(_ids):
        raise UserError("לא ניתן לשמור את השינויים")

    monkeypatch.setattr(ctx.repo, "delete_tasks", refuse)
    dialogs.expect("ask", True)
    dialogs.expect("error")
    page.delete([three.plain])
    assert dialogs.texts("error") == ["לא ניתן לשמור את השינויים"]
    assert three.plain in stored_ids(ctx)


# ------------------------------------------------------------------------------------------------ context menu


def test_context_menu_of_one_task(ctx, three, qtbot, edits):
    page = make_page(ctx, qtbot)
    menu = page._build_menu([three.plain])
    assert menu_texts(menu) == [
        "עריכה", "סימון כהושלמה", "העברה לארכיון", "מחיקה...", "פתיחת התיקייה המשויכת", "ייצוא ל־Excel...",
        "שמירת טיוטה ל־Outlook...",
    ]  # fmt: skip
    assert all(a.isEnabled() for a in menu.actions())  # it has a folder and is open
    action(menu, "עריכה").trigger()
    assert edits == [(three.plain, page)]
    no_folder = page._build_menu([three.steps])
    assert not action(no_folder, "פתיחת התיקייה המשויכת").isEnabled()
    assert action(no_folder, "סימון כהושלמה").isEnabled()
    closed = page._build_menu([three.done])
    assert not action(closed, "סימון כהושלמה").isEnabled()  # already completed


def test_context_menu_of_several_tasks(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    menu = page._build_menu([three.steps, three.plain])
    assert not action(menu, "עריכה").isEnabled() and not action(menu, "פתיחת התיקייה המשויכת").isEnabled()
    assert action(menu, "סימון כהושלמה").isEnabled() and action(menu, "העברה לארכיון").isEnabled()
    assert action(menu, "מחיקה...").isEnabled()  # any selection of tasks can be deleted, archived or not


def test_context_menu_of_archived_tasks_offers_restore(ctx, three, qtbot, dialogs):
    ctx.repo.set_task_archived(three.done, True)
    ctx.repo.set_task_archived(three.plain, True)
    ctx.refresh()
    page = make_page(ctx, qtbot)
    page.archive_toggle.setChecked(True)
    menu = page._build_menu([three.done, three.plain])
    assert "שחזור מארכיון" in menu_texts(menu) and "העברה לארכיון" not in menu_texts(menu)
    assert "מחיקה..." in menu_texts(menu)
    dialogs.expect("ask", True)
    action(menu, "שחזור מארכיון").trigger()
    assert ctx.repo.get_task(three.done)["archived_at"] is None and ctx.repo.get_task(three.plain)["archived_at"] is None
    ctx.repo.set_task_archived(three.done, True)
    ctx.refresh()
    mixed = page._build_menu([three.done, three.steps])
    assert "העברה לארכיון" in menu_texts(mixed) and "שחזור מארכיון" not in menu_texts(mixed)
    assert "מחיקה..." in menu_texts(mixed)  # a mixed selection can be deleted as well
    dialogs.expect("ask", True)
    action(mixed, "העברה לארכיון").trigger()  # only the task that is not archived yet is affected
    assert '"משימה עם שלבים"' in dialogs.texts("ask")[1]
    assert ctx.repo.get_task(three.steps)["archived_at"] is not None


def test_context_menu_deletes_archived_tasks_for_good(ctx, three, qtbot, dialogs):
    archive_all(ctx, three.done, three.plain)
    page = make_page(ctx, qtbot)
    page.archive_toggle.setChecked(True)
    dialogs.expect("ask", True)
    action(page._build_menu([three.done, three.plain]), "מחיקה...").trigger()
    assert "2 משימות" in dialogs.texts("ask")[0]
    assert stored_ids(ctx) == {three.steps}


def test_context_menu_deletes_tasks_that_are_not_archived_too(ctx, three, qtbot, dialogs):
    page = make_page(ctx, qtbot)
    dialogs.expect("ask", False, True)
    action(page._build_menu([three.steps, three.plain]), "מחיקה...").trigger()  # "cancel"
    assert stored_ids(ctx) == {three.steps, three.plain, three.done}
    action(page._build_menu([three.steps, three.plain]), "מחיקה...").trigger()
    assert stored_ids(ctx) == {three.done}
    assert all(name == "ask" for name, _args, _kwargs in dialogs.calls)


def test_the_folder_item_of_a_project_task_is_called_open_the_project_folder(ctx, three, qtbot, monkeypatch):
    project_type = next(t["id"] for t in ctx.repo.list_items("task_type") if t["catalog"] == "engineering_project")
    project = add_task(ctx, "פרויקט הנדסי", folder="D:\\Data\\פרויקט", type_id=project_type)
    page = make_page(ctx, qtbot)
    assert menu_texts(page._build_menu([project]))[4] == widgets.PROJECT_FOLDER_TEXT == "פתח תיקיית פרויקט"
    assert action(page._build_menu([project]), widgets.PROJECT_FOLDER_TEXT).isEnabled()
    assert "פתיחת התיקייה המשויכת" in menu_texts(page._build_menu([three.plain]))  # an ordinary task
    assert widgets.PROJECT_FOLDER_TEXT not in menu_texts(page._build_menu([three.plain]))
    assert widgets.PROJECT_FOLDER_TEXT not in menu_texts(page._build_menu([project, three.plain]))  # several tasks
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    action(page._build_menu([project]), widgets.PROJECT_FOLDER_TEXT).trigger()
    assert opened == ["D:\\Data\\פרויקט"]


def open_menus(page) -> list[QMenu]:
    return [m for m in page.findChildren(QMenu) if m.isVisible() and m is not page.columns_menu]


def test_context_menu_opens_for_the_clicked_row(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    show(page, qtbot)
    page.table.select_id(three.steps)
    page.table.context_requested.emit(three.plain, page.mapToGlobal(QPoint(50, 50)))  # right click on another row
    assert page.table.selected_ids() == [three.plain]  # that row is selected first
    [menu] = open_menus(page)
    assert menu_texts(menu)[0] == "עריכה" and action(menu, "פתיחת התיקייה המשויכת").isEnabled()
    menu.close()
    page.table.selectAll()
    page.table.context_requested.emit(three.done, page.mapToGlobal(QPoint(50, 50)))  # inside the selection
    assert page.table.selected_ids() == [three.steps, three.plain, three.done]  # the selection stays
    [menu] = open_menus(page)
    assert not action(menu, "עריכה").isEnabled()  # three tasks
    menu.close()
    page.hide()


def test_context_menu_key_on_the_table(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    show(page, qtbot)
    seen = []
    page.table.context_requested.connect(lambda task_id, pos: seen.append(task_id))
    page.table.select_id(three.done)
    QApplication.sendEvent(page.table, QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, QPoint(), QPoint()))  # the menu key
    assert seen == [three.done]
    page.hide()


def test_open_folder_uses_the_helper_and_never_checks_the_path_here(ctx, three, qtbot, monkeypatch):
    opened, checked = [], []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append((parent, path)))
    for name in ("isdir", "exists", "isfile", "islink"):
        real = getattr(os.path, name)
        monkeypatch.setattr(os.path, name, lambda p, _r=real: checked.append(p) or _r(p))
    real_scandir = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p=".": checked.append(p) or real_scandir(p))
    page = make_page(ctx, qtbot)
    action(page._build_menu([three.plain]), "פתיחת התיקייה המשויכת").trigger()
    page.open_folder(three.steps)  # no folder: nothing happens
    assert opened == [(page, "D:\\Data\\תיקייה")]
    assert "D:\\Data\\תיקייה" not in checked


def test_a_folder_that_is_a_dead_network_path_is_never_touched_by_the_page(ctx, qtbot, monkeypatch):
    unc = "\\\\no-such-server\\share\\תיקייה"
    task = add_task(ctx, "ברשת", folder=unc)
    seen = []
    monkeypatch.setattr(widgets, "run_in_worker", lambda fn, *a, **kw: seen.append((fn.__name__, a)))
    page = make_page(ctx, qtbot)
    page.open_folder(task)
    assert seen == [("_folder_status", (unc,))]  # only a worker would look at it
    for timer in page.findChildren(QTimer):  # the helper's 8-second timer: no worker will ever answer it here,
        timer.stop()  # and left running it would report a timeout inside some later test


# ------------------------------------------------------------------------------------------------ columns


def test_columns_menu_changes_and_saves_the_visible_columns(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    titles = {key: title for key, title, *_ in COLUMNS}
    assert [a.text() for a in page.columns_menu.actions()] == [title for _key, title, *_ in COLUMNS]
    before = page.table.visible_columns()
    shown = next(key for key in before if key not in ("id", "title"))  # whatever the table shows by default
    hidden = next(key for key, *_ in COLUMNS if key not in before)
    action(page.columns_menu, titles[shown]).setChecked(False)
    action(page.columns_menu, titles[hidden]).setChecked(True)
    after = page.table.visible_columns()
    assert shown not in after and hidden in after
    saved = json.loads((ctx.workspace.folder / "workspace.json").read_text(encoding="utf-8"))
    assert saved["task_columns"] == after

    again = make_page(ctx, qtbot)  # a new page in the same session
    assert again.table.visible_columns() == after
    reopened = workspace.open_workspace(str(ctx.workspace.folder))  # a new session: read from the file
    try:
        assert reopened.prefs["task_columns"] == after
    finally:
        reopened.close()


def test_the_menu_shows_the_current_columns_when_it_opens(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    page.table.set_visible_columns(["id", "title"])  # changed from outside
    page.columns_menu.aboutToShow.emit()
    assert [a.isChecked() for a in page.columns_menu.actions()][:2] == [True, True]
    assert sum(a.isChecked() for a in page.columns_menu.actions()) == 2


def test_the_last_column_cannot_be_switched_off(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    actions = page.columns_menu.actions()
    for a in actions[1:]:
        a.setChecked(False)
    assert page.table.visible_columns() == ["id"]
    assert not actions[0].isEnabled()  # greyed out: it is the last one
    assert all(a.isEnabled() for a in actions[1:])
    actions[1].setChecked(True)
    assert actions[0].isEnabled() and page.table.visible_columns() == ["id", "title"]


def test_the_menu_stays_open_while_columns_are_toggled(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    show(page, qtbot)
    menu = page.columns_menu
    menu.popup(page.mapToGlobal(QPoint(300, 100)))
    qtbot.waitExposed(menu)
    first, second = menu.actions()[3], menu.actions()[4]  # "נושא" and "נותן המשימה": both hidden by default
    for a in (first, second):
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(a).center())
    assert menu.isVisible()
    assert first.isChecked() and second.isChecked() and {"subject", "issuer"} <= set(page.table.visible_columns())
    menu.close()
    page.hide()


def test_a_damaged_column_list_in_the_preferences_is_ignored(ctx, three, qtbot):
    ctx.workspace.prefs["task_columns"] = ["id", ["x"], 5, "no-such-column", None]
    page = make_page(ctx, qtbot)
    assert page.table.visible_columns() == ["id"]
    ctx.workspace.prefs["task_columns"] = [["x"]]
    assert make_page(ctx, qtbot).table.visible_columns() == [key for key, _t, shown, _c in COLUMNS if shown]


def test_columns_saved_before_the_organisation_fields_were_removed_are_ignored(ctx, three, qtbot):
    ctx.workspace.prefs["task_columns"] = ["id", "title", "branch", "department", "group", "status"]
    page = make_page(ctx, qtbot)
    assert page.table.visible_columns() == ["id", "title", "status"]
    for removed in ("ענף", "מחלקה", "קבוצה"):
        assert removed not in menu_texts(page.columns_menu)
    ctx.workspace.prefs["task_columns"] = ["branch", "department", "group"]  # nothing valid is left: the defaults
    assert make_page(ctx, qtbot).table.visible_columns() == [key for key, _t, shown, _c in COLUMNS if shown]


def test_a_failure_to_save_the_columns_is_reported(ctx, three, qtbot, dialogs, monkeypatch):
    page = make_page(ctx, qtbot)

    def refuse():
        raise UserError("לא ניתן לשמור את העדפות סביבת העבודה")

    monkeypatch.setattr(ctx.workspace, "save_prefs", refuse)
    dialogs.expect("error")
    action(page.columns_menu, "סוג משימה").setChecked(True)  # hidden by default
    assert "העדפות" in dialogs.texts("error")[0]
    assert "type" in page.table.visible_columns()  # the change itself still applies


# ------------------------------------------------------------------------------------------------ export


def test_export_button_exports_the_filtered_tasks(ctx, three, qtbot, monkeypatch):
    calls = []
    fake = types.ModuleType("manager_ist.ui.excel_ui")
    fake.export_tasks_dialog = lambda c, parent, filtered: calls.append((c, parent, filtered))
    monkeypatch.setitem(sys.modules, "manager_ist.ui.excel_ui", fake)
    page = make_page(ctx, qtbot)
    page.export_button.click()
    assert calls == [(ctx, page, True)]


def test_the_context_menu_exports_the_selected_tasks(ctx, three, qtbot, monkeypatch):
    calls = []
    fake = types.ModuleType("manager_ist.ui.excel_ui")
    fake.export_selected_dialog = lambda c, parent, rows: calls.append((c, parent, [r.id for r in rows]))
    monkeypatch.setitem(sys.modules, "manager_ist.ui.excel_ui", fake)
    page = make_page(ctx, qtbot)
    action(page._build_menu([three.plain]), "ייצוא ל־Excel...").trigger()
    several = page._build_menu([three.steps, three.plain])
    assert action(several, "ייצוא ל־Excel...").isEnabled()  # it works for one task and for many
    action(several, "ייצוא ל־Excel...").trigger()
    assert calls == [(ctx, page, [three.plain]), (ctx, page, [three.steps, three.plain])]


def test_the_page_does_not_load_the_excel_code_until_it_is_needed():
    code = (
        "import sys, manager_ist.ui.tasks_page\n"
        "assert 'manager_ist.ui.excel_ui' not in sys.modules and 'openpyxl' not in sys.modules"
    )
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(ROOT)}
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True, capture_output=True, timeout=60)


# ------------------------------------------------------------------------------------------------ size and text


def test_five_thousand_rows_stay_responsive(ctx, qtbot):
    n = 5000
    status = status_id(ctx, "in_progress")
    rows = [(f"משימה מספר {i} של בדיקת עומס", status, "2026-12-01T09:00:00", "2026-12-01T09:00:00",
             f"2026-{1 + i % 12:02d}-{1 + i % 27:02d}") for i in range(n)]  # fmt: skip
    with ctx.workspace.conn:
        ctx.workspace.conn.executemany(
            "INSERT INTO task (title, status_id, created_at, updated_at, current_due) VALUES (?, ?, ?, ?, ?)", rows
        )
    ctx.refresh()

    def timed(label, limit, fn):
        start = time.perf_counter()
        fn()
        QApplication.processEvents()
        elapsed = time.perf_counter() - start
        assert elapsed < limit, f"{label} took {elapsed:.2f} s"

    holder = []
    timed("opening the page", 4, lambda: holder.append(make_page(ctx, qtbot)))
    page = holder[0]
    assert page.count_label.text() == f"{n} משימות מתוך {n}"
    timed("a data change", 2, ctx.refresh)
    timed("a search", 1.5, lambda: ctx.filters.set(text="מספר 49"))
    assert 0 < len(shown_ids(page)) < n
    timed("clearing the search", 1.5, ctx.filters.reset)
    timed("sorting", 2, lambda: page.table.horizontalHeader().setSortIndicator(1, Qt.SortOrder.DescendingOrder))
    page.table.selectAll()
    assert len(page.table.selected_ids()) == n
    timed("selecting a column set", 1, lambda: page.table.set_visible_columns(["id", "title", "due"]))


def test_archiving_thousands_of_selected_tasks_in_one_step(ctx, qtbot, dialogs):
    status = status_id(ctx, "in_progress")
    rows = [(f"משימה {i}", status, "2026-12-01T09:00:00", "2026-12-01T09:00:00") for i in range(3000)]
    with ctx.workspace.conn:
        ctx.workspace.conn.executemany("INSERT INTO task (title, status_id, created_at, updated_at) VALUES (?, ?, ?, ?)", rows)
    ctx.refresh()
    page = make_page(ctx, qtbot)
    page.table.selectAll()
    dialogs.expect("ask", True)
    start = time.perf_counter()
    page.set_archived(page.table.selected_ids(), True)
    assert time.perf_counter() - start < 8
    assert "3000 משימות" in dialogs.texts("ask")[0]
    assert ctx.workspace.conn.execute("SELECT COUNT(*) FROM task WHERE archived_at IS NOT NULL").fetchone()[0] == 3000


def test_no_stray_latin_letters_on_the_page(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    texts = [label.text() for label in page.findChildren(QLabel)]
    texts += [button.text() for button in page.findChildren(QAbstractButton)]
    texts += [a.text() for a in page.columns_menu.actions()]
    pop_up(page.add_button)
    texts += [a.text().replace("Excel", "") for a in page.add_menu.actions()]  # the product names are allowed
    texts += [page.search.placeholderText(), page.count_label.text()]
    texts += [page.table.model().headerData(i, Qt.Orientation.Horizontal) for i in range(page.table.model().columnCount())]
    for menu in (page._build_menu([three.steps]), page._build_menu([three.steps, three.plain])):
        texts += [t.replace("Excel", "").replace("Outlook", "") for t in menu_texts(menu)]  # the product names are allowed
    assert [t for t in texts if t and re.search("[A-Za-z]", t)] == []


def test_the_top_bar_controls_are_comfortable_to_hit(ctx, three, qtbot):
    page = make_page(ctx, qtbot)
    show(page, qtbot, (1366, 768))
    for control in (page.search, page.add_button, page.columns_button, page.export_button):
        assert control.height() >= 28, control
    assert page.add_button.text() == f"הוספת משימה {MENU_MARK}" and page.export_button.text() == "ייצוא משימות מסוננות"
    assert page.add_button.accessibleName() == "הוספת משימה" and page.add_button.menu() is not None
    assert page.archive_toggle.text() == "הצג ארכיון" and page.columns_button.text() == f"עמודות {MENU_MARK}"
    page.hide()


def test_the_page_works_with_the_demo_workspace(demo_ctx, qtbot, dialogs):
    page = make_page(demo_ctx, qtbot)
    shown = len(shown_ids(page))
    assert shown == sum(1 for r in demo_ctx.tasks() if not r.archived) > 50
    assert page.count_label.text() == f"{shown} משימות מתוך {shown}"
    task = next(r for r in demo_ctx.tasks() if r.is_open and r.steps_total > r.steps_done and not r.archived)
    dialogs.expect("choose", 0)
    page.mark_done([task.id])
    assert demo_ctx.repo.get_task(task.id)["completed_date"] == date.today().isoformat()


def test_buttons_under_the_table_act_on_the_selected_tasks(ctx, three, qtbot, dialogs):
    """Marking done and archiving used to exist only in the context menu and the Delete key (QA finding)."""
    page = make_page(ctx, qtbot)
    assert not page.done_button.isEnabled() and not page.archive_button.isEnabled()  # nothing selected
    page.table.select_id(three.plain)
    assert page.done_button.isEnabled() and page.archive_button.isEnabled()
    page.done_button.click()
    ctx.refresh()  # (the page redraws itself one event-loop turn after a write)
    assert ctx.repo.get_task(three.plain)["status_id"] == status_id(ctx, "done")
    assert not page.done_button.isEnabled()  # nothing open is selected any more

    dialogs.expect("ask", True, True)
    page.archive_button.click()
    ctx.refresh()
    assert [r.archived for r in ctx.tasks() if r.id == three.plain] == [True]
    page.archive_toggle.setChecked(True)  # archived tasks are listed now
    page.table.select_id(three.plain)
    assert page.archive_button.text() == "שחזור מארכיון"
    page.archive_button.click()
    assert [r.archived for r in ctx.tasks() if r.id == three.plain] == [False]


def test_an_empty_workspace_says_how_to_start(ctx, qtbot):
    from manager_ist.ui.task_table import EMPTY_TEXT, FIRST_USE_TEXT

    page = make_page(ctx, qtbot)
    assert page.table.empty_label.text() == FIRST_USE_TEXT
    add_task(ctx, "המשימה הראשונה")
    ctx.filters.set(text="אין כזה")
    assert page.table.empty_label.text() == EMPTY_TEXT  # tasks exist, the filters hide them
