"""A draft message for Outlook (manager_ist/ui/mail_ui.py and the entry of the tasks page).

Version 1.1.2: the program opens no file. The save dialog and the box that follows it are answered by the `dialogs`
fixture, `os.startfile` and `QDesktopServices.openUrl` fail the test that calls them, and the folder of the draft
is opened (and only on request) through a recorder. Opening a draft in Outlook itself was NOT tested (no Outlook
on the development PC); what is tested is the file that the user is given."""

from __future__ import annotations

import email
import email.policy
import os
import subprocess
import sys
import threading
import types
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtGui import QDesktopServices

import manager_ist.ui
from manager_ist import excel, logic
from manager_ist.ui import mail_ui, widgets
from manager_ist.ui.tasks_page import TasksPage

ROOT = Path(__file__).resolve().parents[2]
SEND = "שמירת טיוטה ל־Outlook..."


@pytest.fixture
def outbox(tmp_path, monkeypatch, dialogs):
    """The folder where the user saves drafts, and the folders the program was asked to show in Explorer."""
    folder = tmp_path / "טיוטות"
    folder.mkdir()
    box = types.SimpleNamespace(folder=folder, shown=[], dialogs=dialogs)
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: box.shown.append(path))

    def never(*_args, **_kwargs):
        pytest.fail("a file was opened by the program")

    monkeypatch.setattr(os, "startfile", never, raising=False)
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(never))
    return box


def save(box, name: str = "טיוטה.eml", then: int = 1) -> str:
    """The user's next draft: the save dialog answers with `name` in the folder of the test, and the box that says
    where the draft is answers `then` (0: "פתיחת התיקייה", 1: "סגירה"). Returns the path."""
    path = str(box.folder / name)
    box.dialogs.expect("pick_save_file", path)
    box.dialogs.expect("choose", then)
    return path


def add_task(ctx, title: str, steps=(), **fields) -> int:
    task_id = ctx.repo.save_task({"title": title, **fields}, [], [{"title": t, "done": d} for t, d in steps])
    ctx.refresh()
    return task_id


def rows_of(ctx, *ids):
    return [r for r in ctx.tasks() if r.id in ids]


def read(path: str):
    """The draft file as the standard library reads it, and the workbook rows of its attachment."""
    msg = email.message_from_bytes(Path(path).read_bytes(), policy=email.policy.default)
    (attachment,) = list(msg.iter_attachments())
    return msg, attachment


def titles_in(attachment, tmp_path: Path) -> list[str]:
    target = tmp_path / "attached.xlsx"
    target.write_bytes(attachment.get_content())
    headers, rows = excel.read_workbook(target)[excel.TASKS_SHEET]
    column = headers.index("שם המשימה")
    return [r[column] for r in rows]


@pytest.fixture
def two(ctx):
    first = add_task(ctx, "יישור קרן", [("הכנה", True), ("ביצוע", False)], current_due="2026-12-20")
    second = add_task(ctx, "כיול מד הספק")
    return first, second


# ------------------------------------------------------------------------------------------------ saving a draft


def test_one_task_becomes_a_draft_file_saved_where_the_user_chose_and_never_opened(ctx, two, outbox, tmp_path):
    first, _ = two
    path = save(outbox, "הודעה למנהל.eml")
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, first))
    assert [p.name for p in outbox.folder.iterdir()] == ["הודעה למנהל.eml"]  # no half-made file is left beside it
    msg, attachment = read(path)
    assert msg["X-Unsent"] == "1" and msg["Subject"] == "משימה: יישור קרן" and str(msg["To"]) == ""
    assert attachment.get_filename() == "יישור קרן.xlsx" and titles_in(attachment, tmp_path) == ["יישור קרן"]
    plain = msg.get_body(("plain",)).get_content()
    assert "משימה: יישור קרן" in plain and "[x] הכנה" in plain and "[ ] ביצוע" in plain
    assert 'מועד יעד (תג"ב): 20/12/2026' in plain
    assert "&#10003; הכנה" in msg.get_body(("html",)).get_content()
    assert outbox.shown == []  # not even the folder: only on request


def test_the_save_dialog_proposes_the_name_of_the_task_and_the_draft_type(ctx, two, outbox):
    save(outbox)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    (call,) = [c for c in outbox.dialogs.calls if c[0] == "pick_save_file"]
    assert call[1] == ("שמירת טיוטת הודעה", mail_ui.DRAFT_FILTER, "יישור קרן.eml") and "*.eml" in mail_ui.DRAFT_FILTER


def test_the_box_after_the_save_tells_where_the_draft_is_and_that_nothing_was_sent_or_opened(ctx, two, outbox):
    path = save(outbox)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    (text,) = outbox.dialogs.texts("choose")
    assert mail_ui.ltr(path) in text and "לא שלחה דבר ולא פתחה את הקובץ" in text
    (call,) = [c for c in outbox.dialogs.calls if c[0] == "choose"]
    assert call[1][1] == ["פתיחת התיקייה", "סגירה"]


def test_the_folder_of_the_draft_is_shown_only_when_the_user_asks_for_it(ctx, two, outbox):
    path = save(outbox, then=0)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    assert outbox.shown == [path]  # the path of the draft: Explorer shows the folder that holds it, not the file
    save(outbox, "שנייה.eml", then=None)  # Esc on the box: nothing is shown
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    assert outbox.shown == [path]


def test_several_tasks_make_one_draft_called_tasks(ctx, two, outbox, tmp_path):
    path = save(outbox)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, *two))
    msg, attachment = read(path)
    assert msg["Subject"] == "2 משימות" and attachment.get_filename() == "משימות.xlsx"
    assert titles_in(attachment, tmp_path) == ["יישור קרן", "כיול מד הספק"]


def test_an_archived_task_can_be_sent_too(ctx, two, outbox, tmp_path):
    first, _ = two
    ctx.repo.set_task_archived(first, True)
    ctx.refresh()
    path = save(outbox)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, first))
    assert titles_in(read(path)[1], tmp_path) == ["יישור קרן"]


def test_the_attachment_is_named_after_a_title_that_may_not_be_a_file_name(ctx, outbox):
    first = save(outbox, "א.eml")
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, add_task(ctx, 'דוח: <סופי> "גרסה" 2/3?')))
    assert read(first)[1].get_filename() == "דוח סופי גרסה 2 3.xlsx"
    second = save(outbox, "ב.eml")
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, add_task(ctx, "???")))
    assert read(second)[1].get_filename() == "משימות.xlsx"  # nothing usable is left of the title


def test_a_title_in_hostile_text_cannot_reach_the_message_headers(ctx, outbox):
    add_task(ctx, "שורה\r\nBcc: x@example.com\r\n\r\nגוף")
    path = save(outbox)
    mail_ui.send_tasks_dialog(ctx, None, [ctx.tasks()[-1]])
    msg, _ = read(path)
    assert msg["Bcc"] is None and msg["Subject"].startswith("משימה: שורה")


def test_nothing_is_prepared_for_no_task(ctx, outbox):
    mail_ui.send_tasks_dialog(ctx, None, [])
    mail_ui.send_today_dialog(ctx, None, [], [], date(2026, 12, 13))
    assert outbox.dialogs.calls == [] and list(outbox.folder.iterdir()) == []  # not even asked where to save


def test_the_workbook_and_the_file_are_made_in_a_worker_thread(ctx, two, outbox, monkeypatch):
    threads = []
    for owner, name in ((mail_ui, "write_draft"), (excel, "tasks_workbook_bytes"), (mail_ui.mailing, "build_eml")):
        real = getattr(owner, name)

        def spy(*args, _real=real, _name=name):
            threads.append((_name, threading.current_thread() is threading.main_thread()))
            return _real(*args)

        monkeypatch.setattr(owner, name, spy)
    save(outbox)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, *two))
    assert sorted(threads) == [("build_eml", False), ("tasks_workbook_bytes", False), ("write_draft", False)]


# ------------------------------------------------------------------------------------------------ the file


def test_cancelling_the_save_dialog_prepares_and_writes_nothing(ctx, two, outbox, monkeypatch):
    monkeypatch.setattr(excel, "export_rows", lambda *a: pytest.fail("the workbook was built for nothing"))
    outbox.dialogs.expect("pick_save_file", None)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, *two))
    assert [name for name, *_ in outbox.dialogs.calls] == ["pick_save_file"] and list(outbox.folder.iterdir()) == []


def test_a_file_the_user_chose_to_replace_is_replaced_whole_and_nothing_else_is_touched(ctx, two, outbox):
    other = outbox.folder / "אחר.eml"
    other.write_bytes(b"another")
    older = outbox.folder / "טיוטה.eml"
    older.write_bytes(b"older draft")  # the save dialog asked about this one and the user said yes
    path = save(outbox)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    assert read(path)[0]["Subject"] == "משימה: יישור קרן" and other.read_bytes() == b"another"
    assert sorted(p.name for p in outbox.folder.iterdir()) == ["אחר.eml", "טיוטה.eml"]


def test_a_folder_that_cannot_be_written_is_explained_and_no_box_says_it_was_saved(ctx, two, outbox, tmp_path):
    missing = tmp_path / "אין תיקייה" / "טיוטה.eml"
    outbox.dialogs.expect("pick_save_file", str(missing))
    outbox.dialogs.expect("error")
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    (text,) = outbox.dialogs.texts("error")
    assert "לא ניתן לכתוב את קובץ ההודעה" in text and mail_ui.ltr(str(missing)) in text
    assert outbox.dialogs.texts("choose") == [] and not missing.parent.exists() and outbox.shown == []


def test_an_unexpected_failure_gives_a_hebrew_message_with_details_and_writes_nothing(ctx, two, outbox, monkeypatch):
    def boom(_rows):
        raise RuntimeError("openpyxl exploded")

    monkeypatch.setattr(excel, "tasks_workbook_bytes", boom)
    outbox.dialogs.expect("pick_save_file", str(outbox.folder / "טיוטה.eml"))
    outbox.dialogs.expect("error")
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    ((_, (text, details), _),) = [c for c in outbox.dialogs.calls if c[0] == "error"]
    assert text.startswith("הכנת ההודעה נכשלה") and "openpyxl exploded" in details
    assert outbox.dialogs.texts("choose") == [] and list(outbox.folder.iterdir()) == []


def test_the_module_cannot_open_a_file_or_use_the_temporary_folder():
    source = (ROOT / "manager_ist" / "ui" / "mail_ui.py").read_text(encoding="utf-8")
    for word in ("startfile", "openUrl", "QDesktopServices", "tempfile", "gettempdir", "def open_file"):
        assert word not in source, word


# ------------------------------------------------------------------------------------------------ the "today" window


def test_the_today_message_has_both_lists_and_a_workbook_of_all_the_tasks(ctx, outbox, tmp_path):
    late = add_task(ctx, "באיחור", current_due="2026-12-10")
    today = add_task(ctx, "להיום", current_due="2026-12-13")
    more = add_task(ctx, "חשובה נוספת")
    path = save(outbox)
    mail_ui.send_today_dialog(ctx, None, rows_of(ctx, late, today), rows_of(ctx, more), date(2026, 12, 13))
    assert outbox.dialogs.calls[0][1][2] == "משימות להיום 2026-12-13.eml"
    msg, attachment = read(path)
    assert msg["Subject"] == "משימות להיום - 13/12/2026"
    assert attachment.get_filename() == "משימות להיום 2026-12-13.xlsx"
    assert titles_in(attachment, tmp_path) == ["באיחור", "להיום", "חשובה נוספת"]
    plain = msg.get_body(("plain",)).get_content()
    assert plain.index("1. באיחור") < plain.index("2. להיום") < plain.index("משימות חשובות נוספות") < plain.index("1. חשובה נוספת")


def test_only_the_fillers_are_enough(ctx, outbox, tmp_path):
    more = add_task(ctx, "חשובה נוספת")
    path = save(outbox)
    mail_ui.send_today_dialog(ctx, None, [], rows_of(ctx, more), date(2026, 12, 13))
    assert titles_in(read(path)[1], tmp_path) == ["חשובה נוספת"]


# ------------------------------------------------------------------------------------------------ the entry of the tasks page


def action(menu, text):
    return next(a for a in menu.actions() if a.text() == text)


def make_page(ctx, qtbot) -> TasksPage:
    page = TasksPage(ctx)
    qtbot.addWidget(page)
    page.show()
    return page


def test_the_context_menu_offers_sending_for_one_task_and_for_many(ctx, two, qtbot):
    page = make_page(ctx, qtbot)
    for ids in ([two[0]], list(two)):
        entry = action(page._build_menu(ids), SEND)
        assert entry.isEnabled() and not entry.icon().isNull()
    assert [a.text() for a in page._build_menu(list(two)).actions()][-2:] == ["ייצוא ל־Excel...", SEND]


def test_the_menu_entry_prepares_the_message_of_the_selected_tasks_end_to_end(ctx, two, qtbot, outbox, tmp_path):
    page = make_page(ctx, qtbot)
    path = save(outbox, "א.eml")
    action(page._build_menu([two[1]]), SEND).trigger()
    msg, attachment = read(path)
    assert msg["Subject"] == "משימה: כיול מד הספק" and titles_in(attachment, tmp_path) == ["כיול מד הספק"]
    second = save(outbox, "ב.eml")
    action(page._build_menu(list(two)), SEND).trigger()
    assert read(second)[0]["Subject"] == "2 משימות"


def test_the_menu_entry_passes_the_selected_rows_to_the_dialog(ctx, two, qtbot, monkeypatch):
    calls = []
    fake = types.ModuleType("manager_ist.ui.mail_ui")
    fake.send_tasks_dialog = lambda c, parent, rows: calls.append((c, parent, [r.id for r in rows]))
    monkeypatch.setattr(manager_ist.ui, "mail_ui", fake)  # what `from manager_ist.ui import mail_ui` finds
    page = make_page(ctx, qtbot)
    action(page._build_menu(list(two)), SEND).trigger()
    assert calls == [(ctx, page, list(two))]


def test_neither_the_page_nor_the_main_window_loads_the_mail_code_until_it_is_needed():
    code = (
        "import sys, manager_ist.ui.tasks_page, manager_ist.ui.main_window\n"
        "assert 'manager_ist.ui.mail_ui' not in sys.modules and 'manager_ist.mailing' not in sys.modules\n"
        "assert 'openpyxl' not in sys.modules"
    )
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(ROOT)}
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True, capture_output=True, timeout=60)


def test_the_module_logic_is_the_one_that_names_the_file(ctx, outbox):
    """The attachment takes the same safe name as the folder of a task."""
    title = "יישור קרן בשולחן אופטי"
    path = save(outbox)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, add_task(ctx, title)))
    assert read(path)[1].get_filename() == f"{logic.safe_folder_name(title, 60)}.xlsx"
