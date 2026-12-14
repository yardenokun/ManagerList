"""The box of "הכנת הודעה להעתקה..." (manager_ist/ui/assignment_dialog.py and the entry of the tasks page).

Version 1.1.3: the program writes no file and opens nothing. It only builds a short plain-text message and shows
it in a read-only box with a copy button; the test checks the text through the box itself and through the Qt
clipboard, never a file on disk. The dialog's own `exec()` is replaced so a test never blocks on the modal loop;
the box's own behaviour (the text, the copy button, the close button) is tested on an instance shown with
`.show()`, as other dialogs of this program are (see tests/ui/test_probe_dialog.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import types
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QPlainTextEdit

import manager_ist.ui
from manager_ist.ui import assignment_dialog
from manager_ist.ui.tasks_page import TasksPage

ROOT = Path(__file__).resolve().parents[2]
SEND = "הכנת הודעה להעתקה..."


def add_task(ctx, title: str, steps=(), **fields) -> int:
    task_id = ctx.repo.save_task({"title": title, **fields}, [], [{"title": t, "done": d} for t, d in steps])
    ctx.refresh()
    return task_id


def rows_of(ctx, *ids):
    return [r for r in ctx.tasks() if r.id in ids]


def close_button(dialog):
    return dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)


@pytest.fixture
def two(ctx):
    first = add_task(ctx, "יישור קרן", [("הכנה", True), ("ביצוע", False)], current_due="2026-12-20")
    second = add_task(ctx, "כיול מד הספק")
    return first, second


@pytest.fixture
def opened(monkeypatch):
    """The `_TextDialog` instances that `show_tasks_text` / `show_today_text` built, without ever entering the
    modal loop (`exec` is replaced): `opened` is the list of dialogs, in the order they were shown."""
    shown: list = []
    monkeypatch.setattr(assignment_dialog._TextDialog, "exec", lambda self: shown.append(self) or 0)
    return shown


# ------------------------------------------------------------------------------------------------ the text that is shown


def test_one_task_shows_its_title_steps_and_due_date(ctx, two, opened):
    first, _ = two
    assignment_dialog.show_tasks_text(ctx, None, rows_of(ctx, first))
    (dialog,) = opened
    assert 'המשימה "יישור קרן" ניתנה לך' in dialog._text
    assert "1. הכנה" in dialog._text and "2. ביצוע" in dialog._text and 'תג"ב: 20/12/2026' in dialog._text


def test_an_archived_task_can_be_shown_too(ctx, two, opened):
    first, _ = two
    ctx.repo.set_task_archived(first, True)
    ctx.refresh()
    assignment_dialog.show_tasks_text(ctx, None, rows_of(ctx, first))
    assert "יישור קרן" in opened[0]._text


def test_several_tasks_share_one_greeting_and_closing(ctx, two, opened):
    assignment_dialog.show_tasks_text(ctx, None, rows_of(ctx, *two))
    (dialog,) = opened
    assert dialog._text.count("שלום,") == 1 and dialog._text.count("בהצלחה :)") == 1
    assert "יישור קרן" in dialog._text and "כיול מד הספק" in dialog._text


def test_the_today_window_lists_the_due_and_the_filler_tasks(ctx, opened):
    late = add_task(ctx, "באיחור", current_due="2026-12-10")
    more = add_task(ctx, "חשובה נוספת")
    assignment_dialog.show_today_text(ctx, None, rows_of(ctx, late), rows_of(ctx, more), date(2026, 12, 13))
    (dialog,) = opened
    assert dialog._text.index('"באיחור"') < dialog._text.index('"חשובה נוספת"')


def test_nothing_is_shown_for_no_task(ctx, opened):
    assignment_dialog.show_tasks_text(ctx, None, [])
    assignment_dialog.show_today_text(ctx, None, [], [], date(2026, 12, 13))
    assert opened == []


# ------------------------------------------------------------------------------------------------ the box itself


def test_the_box_is_read_only_and_right_to_left(qtbot):
    dialog = assignment_dialog._TextDialog(None, "טקסט לדוגמה")
    qtbot.addWidget(dialog)
    dialog.show()
    box = dialog.findChild(QPlainTextEdit)
    assert box.isReadOnly() and box.toPlainText() == "טקסט לדוגמה"
    assert box.layoutDirection() == Qt.LayoutDirection.RightToLeft


def test_the_copy_button_puts_the_text_on_the_clipboard_and_relabels_itself(qtbot):
    dialog = assignment_dialog._TextDialog(None, "טקסט לדוגמה")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.clipboard().setText("אחר")
    dialog.copy_button.click()
    assert QApplication.clipboard().text() == "טקסט לדוגמה"
    assert dialog.copy_button.text() == assignment_dialog.COPIED_TEXT


def test_the_close_button_closes_the_box_without_touching_the_clipboard(qtbot):
    dialog = assignment_dialog._TextDialog(None, "טקסט לדוגמה")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.clipboard().setText("לפני")
    close_button(dialog).click()
    assert not dialog.isVisible() and QApplication.clipboard().text() == "לפני"


def test_the_module_writes_no_file_and_opens_nothing():
    source = (ROOT / "manager_ist" / "ui" / "assignment_dialog.py").read_text(encoding="utf-8")
    for word in ("startfile", "openUrl", "QDesktopServices", "tempfile", "pick_save_file", "write_draft", "open("):
        assert word not in source, word


# ------------------------------------------------------------------------------------------------ the entry of the tasks page


def action(menu, text):
    return next(a for a in menu.actions() if a.text() == text)


def make_page(ctx, qtbot) -> TasksPage:
    page = TasksPage(ctx)
    qtbot.addWidget(page)
    page.show()
    return page


def test_the_context_menu_offers_the_action_for_one_task_and_for_many(ctx, two, qtbot):
    page = make_page(ctx, qtbot)
    for ids in ([two[0]], list(two)):
        entry = action(page._build_menu(ids), SEND)
        assert entry.isEnabled() and not entry.icon().isNull()
    assert [a.text() for a in page._build_menu(list(two)).actions()][-2:] == ["ייצוא ל־Excel...", SEND]


def test_the_menu_entry_opens_the_box_for_the_selected_tasks(ctx, two, qtbot, opened):
    page = make_page(ctx, qtbot)
    action(page._build_menu([two[1]]), SEND).trigger()
    assert "כיול מד הספק" in opened[0]._text
    action(page._build_menu(list(two)), SEND).trigger()
    assert "יישור קרן" in opened[1]._text and "כיול מד הספק" in opened[1]._text


def test_the_menu_entry_passes_the_selected_rows_to_the_dialog(ctx, two, qtbot, monkeypatch):
    calls = []
    fake = types.ModuleType("manager_ist.ui.assignment_dialog")
    fake.show_tasks_text = lambda c, parent, rows: calls.append((c, parent, [r.id for r in rows]))
    monkeypatch.setattr(manager_ist.ui, "assignment_dialog", fake)  # what `from manager_ist.ui import assignment_dialog` finds
    page = make_page(ctx, qtbot)
    action(page._build_menu(list(two)), SEND).trigger()
    assert calls == [(ctx, page, list(two))]


def test_neither_the_page_nor_the_main_window_loads_the_dialog_code_until_it_is_needed():
    code = (
        "import sys, manager_ist.ui.tasks_page, manager_ist.ui.main_window\n"
        "assert 'manager_ist.ui.assignment_dialog' not in sys.modules\n"
        "assert 'manager_ist.assignment_text' not in sys.modules\n"
    )
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(ROOT)}
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True, capture_output=True, timeout=60)
