"""Preparing a message in Outlook (manager_ist/ui/mail_ui.py and the entry of the tasks page).

Windows is never asked to open anything real: `mail_ui.open_file` is replaced by a recorder and the temporary
folder by a folder of the test. Opening the draft in Outlook itself was NOT tested (no Outlook on the development
PC); what is tested is the file that Windows is handed."""

from __future__ import annotations

import email
import email.policy
import os
import subprocess
import sys
import threading
import types
from datetime import date, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

import manager_ist.ui
from manager_ist import excel, logic
from manager_ist.ui import mail_ui
from manager_ist.ui.tasks_page import TasksPage

ROOT = Path(__file__).resolve().parents[2]
SEND = "שליחת משימה ב־Outlook..."


def use_temp_folder(monkeypatch, folder: Path) -> None:
    """Only mail_ui sees another temporary folder: openpyxl keeps working files in the real one."""
    monkeypatch.setattr(mail_ui, "tempfile", types.SimpleNamespace(gettempdir=lambda: str(folder)))


@pytest.fixture
def outbox(tmp_path, monkeypatch):
    """The temporary folder of the test and the list of files that Windows was asked to open."""
    folder = tmp_path / "temp"
    folder.mkdir()
    use_temp_folder(monkeypatch, folder)
    box = types.SimpleNamespace(folder=folder, opened=[])
    monkeypatch.setattr(mail_ui, "open_file", lambda path: box.opened.append(path) or True)
    return box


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


# ------------------------------------------------------------------------------------------------ sending tasks


def test_one_task_becomes_a_draft_file_that_windows_is_asked_to_open(ctx, two, outbox, tmp_path):
    first, _ = two
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, first))
    (path,) = outbox.opened
    assert Path(path).parent == outbox.folder and [p.name for p in outbox.folder.iterdir()] == [Path(path).name]
    assert Path(path).name.startswith("Manager-ist-") and path.endswith("-1.eml")
    msg, attachment = read(path)
    assert msg["X-Unsent"] == "1" and msg["Subject"] == "משימה: יישור קרן" and str(msg["To"]) == ""
    assert attachment.get_filename() == "יישור קרן.xlsx" and titles_in(attachment, tmp_path) == ["יישור קרן"]
    plain = msg.get_body(("plain",)).get_content()
    assert "משימה: יישור קרן" in plain and "[x] הכנה" in plain and "[ ] ביצוע" in plain
    assert 'מועד יעד (תג"ב): 20/12/2026' in plain
    assert "&#10003; הכנה" in msg.get_body(("html",)).get_content()


def test_several_tasks_make_one_draft_called_tasks(ctx, two, outbox, tmp_path):
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, *two))
    msg, attachment = read(outbox.opened[0])
    assert msg["Subject"] == "2 משימות" and attachment.get_filename() == "משימות.xlsx"
    assert titles_in(attachment, tmp_path) == ["יישור קרן", "כיול מד הספק"]


def test_an_archived_task_can_be_sent_too(ctx, two, outbox, tmp_path):
    first, _ = two
    ctx.repo.set_task_archived(first, True)
    ctx.refresh()
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, first))
    assert titles_in(read(outbox.opened[0])[1], tmp_path) == ["יישור קרן"]


def test_the_attachment_is_named_after_a_title_that_may_not_be_a_file_name(ctx, outbox):
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, add_task(ctx, 'דוח: <סופי> "גרסה" 2/3?')))
    assert read(outbox.opened[0])[1].get_filename() == "דוח סופי גרסה 2 3.xlsx"
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, add_task(ctx, "???")))
    assert read(outbox.opened[1])[1].get_filename() == "משימות.xlsx"  # nothing usable is left of the title


def test_a_title_in_hostile_text_cannot_reach_the_message_headers(ctx, outbox):
    add_task(ctx, "שורה\r\nBcc: x@example.com\r\n\r\nגוף")
    mail_ui.send_tasks_dialog(ctx, None, [ctx.tasks()[-1]])
    msg, _ = read(outbox.opened[0])
    assert msg["Bcc"] is None and msg["Subject"].startswith("משימה: שורה")


def test_nothing_is_prepared_for_no_task(ctx, outbox):
    mail_ui.send_tasks_dialog(ctx, None, [])
    mail_ui.send_today_dialog(ctx, None, [], [], date(2026, 12, 13))
    assert outbox.opened == [] and list(outbox.folder.iterdir()) == []


def test_the_workbook_and_the_file_are_made_in_a_worker_thread(ctx, two, outbox, monkeypatch):
    threads = []
    for owner, name in ((mail_ui, "write_draft"), (excel, "tasks_workbook_bytes"), (mail_ui.mailing, "build_eml")):
        real = getattr(owner, name)

        def spy(*args, _real=real, _name=name):
            threads.append((_name, threading.current_thread() is threading.main_thread()))
            return _real(*args)

        monkeypatch.setattr(owner, name, spy)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, *two))
    assert sorted(threads) == [("build_eml", False), ("tasks_workbook_bytes", False), ("write_draft", False)]


# ------------------------------------------------------------------------------------------------ the file


class FixedClock:
    @staticmethod
    def now():
        return datetime(2026, 12, 13, 10, 15, 0)


def test_a_file_that_exists_is_never_overwritten(ctx, two, outbox, monkeypatch):
    monkeypatch.setattr(mail_ui, "datetime", FixedClock)
    for number in (1, 2):
        (outbox.folder / f"Manager-ist-20261213-101500-{number}.eml").write_bytes(b"older %d" % number)
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    assert [Path(p).name for p in outbox.opened] == ["Manager-ist-20261213-101500-3.eml"]
    assert (outbox.folder / "Manager-ist-20261213-101500-1.eml").read_bytes() == b"older 1"
    assert (outbox.folder / "Manager-ist-20261213-101500-2.eml").read_bytes() == b"older 2"


def test_every_draft_has_its_own_file_and_a_legal_windows_name(ctx, two, outbox):
    for _ in range(3):
        mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, *two))
    names = [Path(p).name for p in outbox.opened]
    assert len(set(names)) == 3 and sorted(p.name for p in outbox.folder.iterdir()) == sorted(names)
    assert not any(set('<>:"/\\|?*') & set(name) for name in names)


def test_a_temporary_folder_that_cannot_be_written_is_explained(ctx, two, outbox, monkeypatch, dialogs, tmp_path):
    missing = tmp_path / "אין תיקייה"
    use_temp_folder(monkeypatch, missing)
    dialogs.expect("error")
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    (text,) = dialogs.texts("error")
    assert "לא ניתן לכתוב את קובץ ההודעה" in text and mail_ui.ltr(str(missing)) in text
    assert outbox.opened == [] and not missing.exists()


def test_an_unexpected_failure_gives_a_hebrew_message_with_details_and_opens_nothing(ctx, two, outbox, monkeypatch, dialogs):
    def boom(_rows):
        raise RuntimeError("openpyxl exploded")

    monkeypatch.setattr(excel, "tasks_workbook_bytes", boom)
    dialogs.expect("error")
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    ((_, (text, details), _),) = dialogs.calls
    assert text.startswith("הכנת ההודעה נכשלה") and "openpyxl exploded" in details
    assert outbox.opened == [] and list(outbox.folder.iterdir()) == []


def test_when_windows_cannot_open_the_draft_the_user_is_told_where_it_is(ctx, two, outbox, monkeypatch, dialogs):
    monkeypatch.setattr(mail_ui, "open_file", lambda path: False)
    dialogs.expect("error")
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, two[0]))
    (text,) = dialogs.texts("error")
    (written,) = outbox.folder.iterdir()
    assert mail_ui.ltr(str(written)) in text and "בעצמכם" in text and written.stat().st_size > 1000


def test_the_file_is_opened_through_the_desktop_services_as_a_local_file_url(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda url: asked.append(url) or True))
    target = tmp_path / "הודעה # 1.eml"
    assert mail_ui.open_file(str(target)) is True
    assert len(asked) == 1 and isinstance(asked[0], QUrl) and asked[0].isLocalFile()
    assert Path(asked[0].toLocalFile()) == target


# ------------------------------------------------------------------------------------------------ the "today" window


def test_the_today_message_has_both_lists_and_a_workbook_of_all_the_tasks(ctx, outbox, tmp_path):
    late = add_task(ctx, "באיחור", current_due="2026-12-10")
    today = add_task(ctx, "להיום", current_due="2026-12-13")
    more = add_task(ctx, "חשובה נוספת")
    mail_ui.send_today_dialog(ctx, None, rows_of(ctx, late, today), rows_of(ctx, more), date(2026, 12, 13))
    msg, attachment = read(outbox.opened[0])
    assert msg["Subject"] == "משימות להיום - 13/12/2026"
    assert attachment.get_filename() == "משימות להיום 2026-12-13.xlsx"
    assert titles_in(attachment, tmp_path) == ["באיחור", "להיום", "חשובה נוספת"]
    plain = msg.get_body(("plain",)).get_content()
    assert plain.index("1. באיחור") < plain.index("2. להיום") < plain.index("משימות חשובות נוספות") < plain.index("1. חשובה נוספת")


def test_only_the_fillers_are_enough(ctx, outbox, tmp_path):
    more = add_task(ctx, "חשובה נוספת")
    mail_ui.send_today_dialog(ctx, None, [], rows_of(ctx, more), date(2026, 12, 13))
    assert titles_in(read(outbox.opened[0])[1], tmp_path) == ["חשובה נוספת"]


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
    action(page._build_menu([two[1]]), SEND).trigger()
    (path,) = outbox.opened
    msg, attachment = read(path)
    assert msg["Subject"] == "משימה: כיול מד הספק" and titles_in(attachment, tmp_path) == ["כיול מד הספק"]
    action(page._build_menu(list(two)), SEND).trigger()
    assert read(outbox.opened[1])[0]["Subject"] == "2 משימות"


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
    mail_ui.send_tasks_dialog(ctx, None, rows_of(ctx, add_task(ctx, title)))
    assert read(outbox.opened[0])[1].get_filename() == f"{logic.safe_folder_name(title, 60)}.xlsx"
