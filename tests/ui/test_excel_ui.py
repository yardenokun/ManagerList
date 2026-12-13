"""The Excel dialogs and the import wizard (manager_ist/ui/excel_ui.py).

Message boxes and file pickers are replaced by the `dialogs` fixture (a real modal box would hang the run).
"""

from __future__ import annotations

import os
import re
import threading
from contextlib import contextmanager
from datetime import date, datetime

import pytest
from openpyxl import Workbook, load_workbook
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QWidget

from manager_ist import excel
from manager_ist.repo import UserError
from manager_ist.ui import excel_ui
from manager_ist.ui import widgets
from manager_ist.ui.widgets import ltr

MAIN_THREAD = threading.main_thread()
HEBREW_RE = re.compile("[א-ת]")


def make_book(path, sheets: dict[str, list[list]]) -> str:
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    book.save(path)
    return str(path)


HEADERS = ["שם המשימה", "אחראי משימה", "מועד יעד נוכחי", "סטטוס", "עדיפות", "פרויקט", "הערות", "עמודה מיותרת"]
SAMPLE = [
    HEADERS,
    ["יישור קרן", "דנה אלון", datetime(2026, 12, 31), "בתהליך", "גבוה", "פרויקט חומרים", "", "x"],  # row 2: duplicate
    ["כיול מד הספק", "יואב ברק", "15/01/2027", "בתהליך", "גבוה", "פרויקט חומרים", "", ""],  # row 3: ok
    ["", "דנה אלון", None, None, None, None, "אין שם", None],  # row 4: error
    ["משימה עם תאריך שגוי", None, "מחר", "בבדיקה", None, None, None, None],  # row 5: error, two problems
    ["משימה תקינה אחרת", "נועה לוי", None, None, "בינוני", "פרויקט חדש", "הערה", None],  # row 6: ok
]


@contextmanager
def excel_has_the_file_open(monkeypatch):
    """Replacing a file fails with PermissionError, as when Excel has it open. The patch lives in a context
    because monkeypatch.undo() would also undo the patches of the `dialogs` fixture."""
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(PermissionError()))
        yield


def add_task(repo, title="משימה", **fields):
    return repo.save_task({"title": title, **fields}, [], [])


def titles(repo):
    return [t.title for t in repo.all_tasks(date(2026, 12, 10))]


@pytest.fixture
def sample_ctx(ctx):
    """A workspace that already holds the task that row 2 of SAMPLE duplicates."""
    dana = ctx.repo.add_person("דנה אלון")
    add_task(ctx.repo, "יישור קרן", responsible_id=dana, current_due="2026-12-31")
    return ctx


@pytest.fixture
def sample_file(tmp_path):
    return make_book(tmp_path / "משימות לייבוא.xlsx", {"משימות": SAMPLE})


def open_wizard(ctx, path, project=False) -> excel_ui.ImportWizard:
    wizard = excel_ui.ImportWizard(ctx.repo, None, project, path)
    wizard.load_file(path)
    return wizard


def to_preview(wizard) -> None:
    wizard.next_button.click()
    wizard.next_button.click()
    assert wizard.pages.currentIndex() == 2


def table_rows(wizard) -> list[list[str]]:
    return [
        [wizard.table.item(r, c).text() for c in range(wizard.table.columnCount())]
        for r in range(wizard.table.rowCount())
    ]


# ------------------------------------------------------------------------------------------------ _in_worker


def test_run_and_wait_runs_off_the_gui_thread_and_returns_the_result(qapp):
    seen = []

    def work(a, b):
        seen.append(threading.current_thread())
        return a + b

    assert widgets.run_and_wait(None, work, 2, 3) == 5
    assert seen[0] is not MAIN_THREAD


def test_run_and_wait_reraises_and_always_restores_window_and_cursor(qapp):
    window = QWidget()
    window.show()

    def fail():
        assert not window.isEnabled() and QApplication.overrideCursor() is not None  # busy while it runs
        raise ValueError("בעיה")

    with pytest.raises(ValueError, match="בעיה"):
        widgets.run_and_wait(window, fail)
    assert window.isEnabled() and QApplication.overrideCursor() is None
    assert widgets.run_and_wait(window, lambda: "ok") == "ok"
    assert window.isEnabled() and QApplication.overrideCursor() is None
    window.setEnabled(False)  # a window that was disabled before stays disabled
    widgets.run_and_wait(window, lambda: None)
    assert not window.isEnabled()
    window.close()


def test_a_window_waiting_for_a_worker_cannot_be_closed_until_it_is_done(qapp):
    window = QWidget()
    window.show()
    release, closed = threading.Event(), []

    def try_to_close():
        closed.append(window.close())  # the title bar's X
        release.set()

    QTimer.singleShot(50, try_to_close)
    widgets.run_and_wait(window, lambda: release.wait(5))
    assert closed == [False] and window.isVisible()
    assert window.close() is True  # the guard is gone with the wait


# ------------------------------------------------------------------------------------------------ export


@pytest.fixture
def tasks_ctx(ctx):
    add_task(ctx.repo, "ראשונה", current_due="2026-12-31")
    add_task(ctx.repo, "שנייה")
    archived = add_task(ctx.repo, "בארכיון")
    ctx.repo.set_task_archived(archived, True)
    return ctx


def exported_titles(path):
    sheet = load_workbook(path)["משימות"]
    return [sheet.cell(r, 2).value for r in range(2, sheet.max_row + 1)]


def test_export_all_skips_archived_tasks_and_says_where_the_file_is(tasks_ctx, dialogs, tmp_path):
    target = str(tmp_path / "out.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    excel_ui.export_tasks_dialog(tasks_ctx, None, filtered=False)
    assert exported_titles(target) == ["ראשונה", "שנייה"]
    title, name_filter, default_name = dialogs.calls[0][1][:3]
    assert "xlsx" in name_filter and default_name == f"משימות {date.today():%Y-%m-%d}.xlsx"
    assert ltr(target) in dialogs.texts("say")[0]


def test_export_filtered_writes_only_the_filtered_tasks(tasks_ctx, dialogs, tmp_path):
    tasks_ctx.filters.set(text="שנייה")
    target = str(tmp_path / "filtered.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    excel_ui.export_tasks_dialog(tasks_ctx, None, filtered=True)
    assert exported_titles(target) == ["שנייה"]
    assert "מסוננות" in dialogs.calls[0][1][2]


def test_export_selected_writes_just_those_tasks_even_an_archived_one(tasks_ctx, dialogs, tmp_path):
    archived = next(t for t in tasks_ctx.tasks() if t.archived)
    target = str(tmp_path / "one.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    excel_ui.export_selected_dialog(tasks_ctx, None, [archived])
    assert exported_titles(target) == ["בארכיון"]
    assert dialogs.calls[0][1][2] == "בארכיון.xlsx"  # one task is offered under its own title
    assert ltr(target) in dialogs.texts("say")[0] and "מספר המשימות: 1" in dialogs.texts("say")[0]


def test_export_selected_of_several_tasks_is_named_for_the_selection(tasks_ctx, dialogs, tmp_path):
    target = str(tmp_path / "some.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    excel_ui.export_selected_dialog(tasks_ctx, None, [t for t in tasks_ctx.tasks() if not t.archived])
    assert exported_titles(target) == ["ראשונה", "שנייה"]
    assert dialogs.calls[0][1][2] == f"משימות שנבחרו {date.today():%Y-%m-%d}.xlsx"


def test_export_selected_with_a_title_that_is_not_a_file_name_still_offers_a_name(ctx, dialogs):
    task_id = add_task(ctx.repo, "???")
    ctx.refresh()
    dialogs.expect("pick_save_file", None)
    excel_ui.export_selected_dialog(ctx, None, [t for t in ctx.tasks() if t.id == task_id])
    assert dialogs.calls[0][1][2] == f"משימות שנבחרו {date.today():%Y-%m-%d}.xlsx"


def test_export_selected_of_nothing_asks_for_no_file(ctx, dialogs):
    excel_ui.export_selected_dialog(ctx, None, [])
    assert dialogs.calls == []


def test_export_with_nothing_to_export_says_so_and_asks_for_no_file(ctx, dialogs):
    dialogs.expect("say", None, None)
    excel_ui.export_tasks_dialog(ctx, None, filtered=False)
    add_task(ctx.repo, "משימה")
    ctx.filters.set(text="לא קיים")
    excel_ui.export_tasks_dialog(ctx, None, filtered=True)
    assert len(dialogs.texts("say")) == 2 and "pick_save_file" not in [c[0] for c in dialogs.calls]


def test_cancelling_the_save_dialog_does_nothing(tasks_ctx, dialogs, tmp_path):
    dialogs.expect("pick_save_file", None)
    excel_ui.export_tasks_dialog(tasks_ctx, None, filtered=False)
    assert [c[0] for c in dialogs.calls] == ["pick_save_file"]


def test_the_file_is_written_in_a_worker_thread_and_the_rows_are_gathered_on_the_gui_thread(
    tasks_ctx, dialogs, tmp_path, monkeypatch
):
    threads = {}
    write, gather = excel.write_tasks_workbook, excel.export_rows
    monkeypatch.setattr(
        excel, "write_tasks_workbook", lambda *a: (threads.setdefault("write", threading.current_thread()), write(*a))
    )
    monkeypatch.setattr(
        excel, "export_rows", lambda *a: (threads.setdefault("gather", threading.current_thread()), gather(*a))[1]
    )
    dialogs.expect("pick_save_file", str(tmp_path / "t.xlsx"))
    dialogs.expect("say")
    excel_ui.export_tasks_dialog(tasks_ctx, None, filtered=False)
    assert threads["gather"] is MAIN_THREAD and threads["write"] is not MAIN_THREAD


def test_export_to_a_file_open_in_excel_explains_and_loses_nothing(tasks_ctx, dialogs, tmp_path, monkeypatch):
    target = str(tmp_path / "open.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("error")
    with excel_has_the_file_open(monkeypatch):
        excel_ui.export_tasks_dialog(tasks_ctx, None, filtered=False)
    [message] = dialogs.texts("error")
    assert ltr(target) in message and "Excel" in message and "לא נפגעו" in message
    assert not os.path.exists(target) and not os.path.exists(target + ".partial")
    assert titles(tasks_ctx.repo) == ["ראשונה", "שנייה", "בארכיון"]


def test_export_to_a_missing_folder_shows_the_hebrew_message(tasks_ctx, dialogs, tmp_path):
    dialogs.expect("pick_save_file", str(tmp_path / "אין" / "x.xlsx"))
    dialogs.expect("error")
    excel_ui.export_tasks_dialog(tasks_ctx, None, filtered=False)
    assert "לא ניתן לכתוב את הקובץ" in dialogs.texts("error")[0]


# ------------------------------------------------------------------------------------------------ refresh


def test_refresh_writes_the_workbook_and_marks_it_current(tasks_ctx, dialogs):
    ws = tasks_ctx.workspace
    assert ws.prefs["workbook"]["stale"] is True
    dialogs.expect("say")
    excel_ui.refresh_workbook_dialog(tasks_ctx, None)
    assert ws.prefs["workbook"]["stale"] is False and ltr(ws.workbook_path) in dialogs.texts("say")[0]
    assert exported_titles(ws.workbook_path) == ["ראשונה", "שנייה", "בארכיון"]  # the workbook has every task
    add_task(tasks_ctx.repo, "עוד אחת")  # a later change makes it stale again (AppContext does this)
    assert ws.prefs["workbook"]["stale"] is True


def test_refresh_while_excel_has_the_file_open_keeps_the_data_and_the_stale_flag(tasks_ctx, dialogs, monkeypatch):
    ws = tasks_ctx.workspace
    dialogs.expect("say")
    excel_ui.refresh_workbook_dialog(tasks_ctx, None)
    add_task(tasks_ctx.repo, "נשמרה בכל זאת")
    dialogs.expect("error")
    with excel_has_the_file_open(monkeypatch):
        excel_ui.refresh_workbook_dialog(tasks_ctx, None)
    assert dialogs.texts("error") == ["חוברת העבודה פתוחה ב־Excel. הנתונים נשמרו; סגרו את הקובץ ורעננו שוב"]
    assert ws.prefs["workbook"]["stale"] is True
    assert "נשמרה בכל זאת" in titles(tasks_ctx.repo) and "נשמרה בכל זאת" not in exported_titles(ws.workbook_path)
    dialogs.expect("say")
    excel_ui.refresh_workbook_dialog(tasks_ctx, None)  # Excel closed: the retry works
    assert "נשמרה בכל זאת" in exported_titles(ws.workbook_path) and ws.prefs["workbook"]["stale"] is False


def changed_outside(ctx, dialogs):
    """A refreshed workbook that someone then edits in Excel."""
    dialogs.expect("say")
    excel_ui.refresh_workbook_dialog(ctx, None)
    path = ctx.workspace.workbook_path
    make_book(path, {"משימות": [["שם המשימה"], ["שורה שנוספה ב־Excel"]]})
    return path, path.read_bytes()


def test_refresh_of_a_workbook_changed_outside_asks_and_cancel_is_the_default(tasks_ctx, dialogs):
    path, edited = changed_outside(tasks_ctx, dialogs)
    dialogs.expect("choose", 2)
    excel_ui.refresh_workbook_dialog(tasks_ctx, None)
    text, buttons = dialogs.calls[-1][1][:2]
    assert buttons == ["ייבוא השינויים", "דריסה", "ביטול"] and dialogs.calls[-1][2]["default"] == 2
    assert "שונתה מחוץ ליישום" in text
    assert path.read_bytes() == edited  # cancelled: the file is untouched
    dialogs.expect("choose", None)  # Esc
    excel_ui.refresh_workbook_dialog(tasks_ctx, None)
    assert path.read_bytes() == edited and len(dialogs.texts("say")) == 1


def test_overwriting_a_workbook_changed_outside_needs_the_explicit_choice(tasks_ctx, dialogs):
    path, edited = changed_outside(tasks_ctx, dialogs)
    dialogs.expect("choose", 1)
    dialogs.expect("say")
    excel_ui.refresh_workbook_dialog(tasks_ctx, None)
    assert exported_titles(path) == ["ראשונה", "שנייה", "בארכיון"]
    assert tasks_ctx.workspace.prefs["workbook"]["stale"] is False


def test_overwrite_of_a_locked_file_still_reports_the_lock(tasks_ctx, dialogs, monkeypatch):
    path, edited = changed_outside(tasks_ctx, dialogs)
    dialogs.expect("choose", 1)
    dialogs.expect("error")
    with excel_has_the_file_open(monkeypatch):
        excel_ui.refresh_workbook_dialog(tasks_ctx, None)
    assert "פתוחה ב־Excel" in dialogs.texts("error")[0] and path.read_bytes() == edited


def test_importing_the_changes_opens_the_wizard_on_the_workbook(tasks_ctx, dialogs, monkeypatch):
    path, edited = changed_outside(tasks_ctx, dialogs)
    opened = []
    monkeypatch.setattr(excel_ui.ImportWizard, "exec", lambda self: opened.append((self.path, self.project)) or 0)
    dialogs.expect("choose", 0)
    excel_ui.refresh_workbook_dialog(tasks_ctx, None)
    assert opened == [(str(path), False)] and path.read_bytes() == edited


# ------------------------------------------------------------------------------------------------ template


def test_save_template_lists_the_statuses_and_priorities_of_this_workspace(ctx, dialogs, tmp_path):
    ctx.repo.add_item("status", "ממתין לאישור יו״ר", kind="waiting")
    target = str(tmp_path / "תבנית.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    excel_ui.save_import_template_dialog(ctx, None)
    book = load_workbook(target)
    assert book.sheetnames == ["הוראות", "פרויקט", "משימות"]
    text = "\n".join(str(c.value) for c in book["הוראות"]["A"] if c.value)
    assert "ממתין לאישור יו״ר" in text and "מיידי" in text
    assert dialogs.calls[0][1][2] == "תבנית ייבוא פרויקט.xlsx" and ltr(target) in dialogs.texts("say")[0]


def test_save_template_cancelled_or_locked(ctx, dialogs, tmp_path, monkeypatch):
    dialogs.expect("pick_save_file", None, str(tmp_path / "x.xlsx"))
    excel_ui.save_import_template_dialog(ctx, None)
    dialogs.expect("error")
    with excel_has_the_file_open(monkeypatch):
        excel_ui.save_import_template_dialog(ctx, None)
    assert "Excel" in dialogs.texts("error")[0]


def test_save_tasks_template_writes_a_template_the_import_reads(ctx, dialogs, tmp_path):
    ctx.repo.add_item("status", "ממתין לאישור יו״ר", kind="waiting")
    target = str(tmp_path / "רשימה.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    excel_ui.save_tasks_template_dialog(ctx, None)
    sheets = excel.read_workbook(target)
    assert list(sheets) == ["הוראות", "משימות"]
    assert sheets["משימות"][0] == [header for _, header in excel.IMPORT_FIELDS] and sheets["משימות"][1] == []
    assert "ממתין לאישור יו״ר" in "\n".join(row[0] for row in sheets["הוראות"][1] if row)
    title, name_filter, name = dialogs.calls[0][1]
    assert name == "תבנית רשימת משימות.xlsx" and "לרשימת משימות" in title and name_filter == excel_ui.EXCEL_FILTER
    assert ltr(target) in dialogs.texts("say")[0]


def test_save_tasks_template_cancelled_or_locked(ctx, dialogs, tmp_path, monkeypatch):
    dialogs.expect("pick_save_file", None, str(tmp_path / "x.xlsx"))
    excel_ui.save_tasks_template_dialog(ctx, None)
    assert not (tmp_path / "x.xlsx").exists()
    dialogs.expect("error")
    with excel_has_the_file_open(monkeypatch):
        excel_ui.save_tasks_template_dialog(ctx, None)
    assert "Excel" in dialogs.texts("error")[0] and not (tmp_path / "x.xlsx").exists()


# ------------------------------------------------------------------------------------------------ the wizard: steps


def test_the_wizard_walks_through_file_mapping_and_preview(sample_ctx, sample_file, dialogs):
    wizard = open_wizard(sample_ctx, sample_file)
    assert wizard.pages.currentIndex() == 0 and wizard.next_button.isEnabled()
    assert wizard.file_label.text() == sample_file
    assert [wizard.sheet_combo.itemText(i) for i in range(wizard.sheet_combo.count())] == ["משימות"]
    assert (wizard.back_button.isHidden(), wizard.import_button.isHidden()) == (True, True)

    wizard.next_button.click()  # -> columns
    assert wizard.pages.currentIndex() == 1 and not wizard.back_button.isHidden()
    combo = wizard.combos["title"]
    assert combo.currentData() == 0 and combo.currentText() == "שם המשימה"
    assert wizard.combos["status"].currentData() == 3 and wizard.combos["notes"].currentData() == 6
    assert wizard.combos["description"].currentData() is None  # nothing guessed for the missing columns
    assert [wizard.combos["title"].itemText(i) for i in range(wizard.combos["title"].count())][:2] == [
        "— ללא —", "שם המשימה",
    ]  # fmt: skip

    wizard.next_button.click()  # -> preview
    assert wizard.pages.currentIndex() == 2 and not wizard.import_button.isHidden()
    assert wizard.next_button.isHidden()
    rows = table_rows(wizard)
    assert [(r[0], r[1]) for r in rows] == [
        ("2", "כפילות"), ("4", "שגיאה"), ("5", "שגיאה"), ("3", "תקין"), ("6", "תקין"),
    ]  # fmt: skip  # problems first, each with its row number in the file
    assert "כבר קיימת" in rows[0][3] and rows[1][3] == "שם המשימה חסר"
    assert "מחר" in rows[2][3] and "בבדיקה" in rows[2][3]  # both problems of row 5
    assert rows[3][2] == "כיול מד הספק" and rows[3][3] == ""
    expected = {"כפילות": "#FFEDD5", "שגיאה": "#FDE8E6", "תקין": "#E3F4EC"}
    for r, row in enumerate(rows):
        assert wizard.table.item(r, 1).background().color().name().upper() == expected[row[1]]


def test_the_summary_counts_rows_and_lists_what_will_be_created(sample_ctx, sample_file):
    wizard = open_wizard(sample_ctx, sample_file)
    to_preview(wizard)
    text = wizard.summary.text()
    assert "שורות בקובץ: 5 (תקינות: 2, כפילויות: 1, שגיאות: 2)" in text
    assert "ייובאו 2 משימות" in text and "לא ייובאו" in text
    assert "אנשים (2): יואב ברק, נועה לוי" in text and "פרויקטים (2): פרויקט חומרים, פרויקט חדש" in text
    assert wizard.skip_radio.isChecked() and not wizard.import_radio.isChecked()  # skipping is the default


def test_nothing_is_written_until_the_import_is_approved(sample_ctx, sample_file, dialogs):
    wizard = open_wizard(sample_ctx, sample_file)
    to_preview(wizard)
    assert not wizard.approve.isChecked() and not wizard.import_button.isEnabled()
    wizard.import_button.click()  # a disabled button does nothing
    assert titles(sample_ctx.repo) == ["יישור קרן"] and wizard.result() != QDialog.DialogCode.Accepted
    wizard.approve.setChecked(True)
    assert wizard.import_button.isEnabled()
    wizard.approve.setChecked(False)
    assert not wizard.import_button.isEnabled()
    assert [p["name"] for p in sample_ctx.repo.list_people()] == ["דנה אלון"]


def test_approving_and_importing_creates_the_tasks_in_one_step(sample_ctx, sample_file, dialogs):
    wizard = open_wizard(sample_ctx, sample_file)
    to_preview(wizard)
    wizard.approve.setChecked(True)
    dialogs.expect("say")
    wizard.import_button.click()
    assert titles(sample_ctx.repo) == ["יישור קרן", "כיול מד הספק", "משימה תקינה אחרת"]
    assert wizard.result() == QDialog.DialogCode.Accepted
    message = dialogs.texts("say")[0]
    assert "נוצרו 2 משימות" in message and "כפילויות שדולגו: 1" in message and "שורות עם שגיאות שדולגו: 2" in message
    assert "אנשים (2)" in message
    assert {p["name"] for p in sample_ctx.repo.list_people()} == {"דנה אלון", "יואב ברק", "נועה לוי"}
    imported = {t.title: t for t in sample_ctx.repo.all_tasks(date(2026, 12, 10))}["כיול מד הספק"]
    assert (imported.current_due, imported.status_name, imported.priority_name) == ("2027-01-15", "בתהליך", "גבוה")


def test_duplicates_can_be_imported_on_request_and_the_approval_is_asked_again(sample_ctx, sample_file, dialogs):
    wizard = open_wizard(sample_ctx, sample_file)
    to_preview(wizard)
    wizard.approve.setChecked(True)
    wizard.import_radio.setChecked(True)
    assert not wizard.approve.isChecked() and not wizard.import_button.isEnabled()  # the plan changed
    assert "ייובאו 3 משימות" in wizard.summary.text() and "פרויקט חומרים" in wizard.summary.text()
    wizard.approve.setChecked(True)
    dialogs.expect("say")
    wizard.import_button.click()
    assert titles(sample_ctx.repo).count("יישור קרן") == 2
    assert "כפילויות שדולגו" not in dialogs.texts("say")[0]


def test_when_only_errors_are_left_there_is_nothing_to_approve(ctx, tmp_path):
    path = make_book(tmp_path / "e.xlsx", {"משימות": [["שם המשימה", "סטטוס"], ["א", "לא קיים"], ["", "בתהליך"]]})
    wizard = open_wizard(ctx, path)
    to_preview(wizard)
    assert "אין שורות שניתן לייבא" in wizard.summary.text()
    wizard.approve.setChecked(True)
    assert not wizard.import_button.isEnabled()


def test_the_user_can_change_the_mapping(ctx, dialogs, tmp_path):
    path = make_book(tmp_path / "m.xlsx", {"משימות": [["כותרת", "הערות"], ["א", "ב"], ["ג", "ד"]]})
    wizard = open_wizard(ctx, path)
    wizard.next_button.click()
    assert wizard.combos["title"].currentData() is None  # "כותרת" is not one of our headers
    dialogs.expect("say")
    wizard.next_button.click()  # no title column: refused, stays on this page
    assert wizard.pages.currentIndex() == 1 and dialogs.texts("say") == ["יש לבחור את העמודה של שם המשימה."]
    wizard.combos["title"].setCurrentIndex(wizard.combos["title"].findData(0))
    wizard.combos["description"].setCurrentIndex(wizard.combos["description"].findData(1))
    wizard.combos["notes"].setCurrentIndex(0)  # "הערות" was detected: switch it off
    wizard.next_button.click()
    assert [r[2] for r in table_rows(wizard)] == ["א", "ג"]
    wizard.approve.setChecked(True)
    dialogs.expect("say")
    wizard.import_button.click()
    task = ctx.repo.get_task(1)
    assert (task["title"], task["description"], task["notes"]) == ("א", "ב", "")


def test_going_back_and_forward_rechecks_the_rows_and_asks_for_approval_again(sample_ctx, sample_file):
    wizard = open_wizard(sample_ctx, sample_file)
    to_preview(wizard)
    assert "תקינות: 2, כפילויות: 1, שגיאות: 2" in wizard.summary.text()
    wizard.approve.setChecked(True)
    wizard.back_button.click()
    assert wizard.pages.currentIndex() == 1
    wizard.combos["current_due"].setCurrentIndex(0)  # without the due date, row 2 is no longer a duplicate
    wizard.next_button.click()
    assert not wizard.approve.isChecked() and "תקינות: 3, כפילויות: 0, שגיאות: 2" in wizard.summary.text()
    wizard.back_button.click()
    wizard.back_button.click()
    assert wizard.pages.currentIndex() == 0 and wizard.back_button.isHidden()


def test_the_sheet_can_be_chosen(ctx, dialogs, tmp_path):
    path = make_book(
        tmp_path / "s.xlsx",
        {"סיכום": [["x"], [1]], "גיליון אחר": [["שם המשימה"], ["ב"]], "משימות": [["שם המשימה"], ["א"]]},
    )
    wizard = open_wizard(ctx, path)
    assert wizard.sheet_combo.currentText() == "משימות"  # the sheet with our name is preselected
    wizard.sheet_combo.setCurrentText("גיליון אחר")
    to_preview(wizard)
    assert [r[2] for r in table_rows(wizard)] == ["ב"]


def test_a_sheet_without_headers_or_without_rows_cannot_be_continued_with(ctx, dialogs, tmp_path):
    path = make_book(
        tmp_path / "s.xlsx", {"ריק": [], "רק כותרות": [["שם המשימה"]], "רגיל": [["שם המשימה"], ["א"]]}
    )
    wizard = open_wizard(ctx, path)
    dialogs.expect("say", None, None)
    wizard.sheet_combo.setCurrentText("ריק")
    wizard.next_button.click()
    wizard.sheet_combo.setCurrentText("רק כותרות")
    wizard.next_button.click()
    assert wizard.pages.currentIndex() == 0 and len(dialogs.texts("say")) == 2
    assert "כותרות" in dialogs.texts("say")[0] and "שורות נתונים" in dialogs.texts("say")[1]
    wizard.sheet_combo.setCurrentText("רגיל")
    wizard.next_button.click()
    assert wizard.pages.currentIndex() == 1


def test_an_unreadable_file_is_explained_and_another_can_be_chosen(ctx, dialogs, sample_file, tmp_path):
    broken = tmp_path / "שבור.xlsx"
    broken.write_text("לא קובץ אקסל", encoding="utf-8")
    dialogs.expect("error")
    wizard = open_wizard(ctx, str(broken))
    assert HEBREW_RE.search(dialogs.texts("error")[0]) and not wizard.next_button.isEnabled()
    assert wizard.sheet_combo.count() == 0 and wizard.file_label.text() == str(broken)
    dialogs.expect("pick_open_file", None, sample_file)
    wizard.choose_file()  # cancelled picker: nothing changes
    assert not wizard.next_button.isEnabled()
    wizard.choose_file()
    assert wizard.next_button.isEnabled() and wizard.file_label.text() == sample_file


def test_a_commit_that_fails_leaves_the_wizard_open_and_the_database_unchanged(sample_ctx, sample_file, dialogs, monkeypatch):
    wizard = open_wizard(sample_ctx, sample_file)
    to_preview(wizard)
    wizard.approve.setChecked(True)

    def refuse(*_args):
        raise UserError("מסד הנתונים נעול")

    monkeypatch.setattr(excel, "commit_import", refuse)
    dialogs.expect("error")
    wizard.import_button.click()
    message = dialogs.texts("error")[0]
    assert "ולא נשמר דבר" in message and "מסד הנתונים נעול" in message
    assert wizard.result() != QDialog.DialogCode.Accepted and titles(sample_ctx.repo) == ["יישור קרן"]


def test_the_preview_is_limited_but_the_import_covers_every_valid_row(ctx, dialogs, tmp_path):
    rows = [["שם המשימה", "הערות"]] + [[f"משימה {i}", None] for i in range(600)] + [[None, "אין שם"]]
    path = make_book(tmp_path / "big.xlsx", {"משימות": rows})
    wizard = open_wizard(ctx, path)
    to_preview(wizard)
    assert wizard.table.rowCount() == excel_ui.ImportWizard.PREVIEW_ROWS
    assert table_rows(wizard)[0][:2] == ["602", "שגיאה"]  # the problem comes first although it is last
    assert "500 מתוך 601" in wizard.preview_note.text()
    wizard.approve.setChecked(True)
    dialogs.expect("say")
    wizard.import_button.click()
    assert len(titles(ctx.repo)) == 600


def test_reading_runs_in_a_worker_and_checking_and_saving_on_the_gui_thread(sample_ctx, sample_file, dialogs, monkeypatch):
    threads = {}
    for name in ("read_workbook", "validate_rows", "commit_import"):
        original = getattr(excel, name)
        monkeypatch.setattr(
            excel,
            name,
            lambda *a, _n=name, _f=original: (threads.setdefault(_n, threading.current_thread()), _f(*a))[1],
        )
    wizard = open_wizard(sample_ctx, sample_file)
    to_preview(wizard)
    wizard.approve.setChecked(True)
    dialogs.expect("say")
    wizard.import_button.click()
    assert threads["read_workbook"] is not MAIN_THREAD
    assert threads["validate_rows"] is MAIN_THREAD and threads["commit_import"] is MAIN_THREAD


def test_every_page_of_the_wizard_is_hebrew(sample_ctx, sample_file, latin_leftovers):
    wizard = open_wizard(sample_ctx, sample_file)
    leftovers = []
    for page in range(3):
        leftovers += [t for t in latin_leftovers(wizard) if re.search("[A-Za-z]", t.replace("Excel", "").replace("Outlook", ""))]
        if page < 2:
            wizard.next_button.click()
    assert leftovers == []  # "Excel" is the one product name allowed
    assert wizard.windowTitle() == "ייבוא משימות מ־Excel"


@pytest.mark.parametrize("project", [False, True])
def test_the_wizard_has_the_window_buttons_and_can_be_resized(ctx, sample_file, qtbot, project):
    """DESIGN section 7 (user requirement): minimize, maximize and close buttons; freely resizable."""
    wizard = excel_ui.ImportWizard(ctx.repo, None, project, sample_file)
    qtbot.addWidget(wizard)
    flags = wizard.windowFlags()
    for hint in (
        Qt.WindowType.WindowMinMaxButtonsHint,
        Qt.WindowType.WindowCloseButtonHint,
        Qt.WindowType.WindowTitleHint,
        Qt.WindowType.WindowSystemMenuHint,
    ):
        assert flags & hint, hint
    assert not flags & Qt.WindowType.FramelessWindowHint
    assert wizard.maximumWidth() > 16000 and wizard.maximumHeight() > 16000  # no fixed or maximum size
    wizard.show()
    for page in range(3):
        wizard._go(page)
        assert wizard.minimumSizeHint().width() <= 1100 and wizard.minimumSizeHint().height() <= 680
    for width, height in ((1366, 768), (1100, 700), (1920, 1080)):
        wizard.resize(width, height)
        assert (wizard.width(), wizard.height()) == (width, height)
    wizard.resize(1, 1)  # the layout keeps the content readable: the window stops at its minimum size
    assert wizard.width() >= wizard.minimumSizeHint().width() - 1 and wizard.height() >= 400
    wizard.showMaximized()
    assert wizard.isMaximized()


@pytest.mark.parametrize("project", [False, True])
def test_the_wizard_is_fitted_to_the_screen_when_it_is_fully_built(ctx, sample_file, qtbot, monkeypatch, project):
    """A 920x620 window must not be left under the taskbar of a small screen: the last step of the constructor."""
    seen = []
    monkeypatch.setattr(
        widgets, "fit_to_screen", lambda window: seen.append((window, window.pages.count(), window.heading.text()))
    )
    wizard = excel_ui.ImportWizard(ctx.repo, None, project, sample_file)
    qtbot.addWidget(wizard)
    assert seen == [(wizard, 3, excel_ui.ImportWizard.STEPS[0])]


# ------------------------------------------------------------------------------------------------ the project wizard


def fill_template(tmp_path, project="פרויקט נחל", folder="D:\\Projects\\Nahal", tasks=("הקמת מודל", "אימות מודל")):
    path = tmp_path / "project.xlsx"
    excel.write_project_template(str(path))
    book = load_workbook(path)
    book["פרויקט"].append([project, folder])
    headers = [c.value for c in book["משימות"][1]]
    for title in tasks:
        book["משימות"].append([title if h == "שם המשימה" else None for h in headers])
    book.save(path)
    return str(path)


def test_the_project_wizard_imports_the_template_with_its_folder(ctx, dialogs, tmp_path):
    path = fill_template(tmp_path)
    wizard = open_wizard(ctx, path, project=True)
    assert wizard.windowTitle() == "ייבוא פרויקט מ־Excel" and wizard.sheet_row.isHidden()
    assert "פרויקט נחל" in wizard.file_info.text() and ltr("D:\\Projects\\Nahal") in wizard.file_info.text()
    wizard.next_button.click()
    assert "project" not in wizard.combos  # the project comes from its own sheet
    wizard.next_button.click()
    assert "פרויקט: פרויקט נחל" in wizard.summary.text() and "פרויקטים (1): פרויקט נחל" in wizard.summary.text()
    wizard.approve.setChecked(True)
    dialogs.expect("say")
    wizard.import_button.click()
    [project] = ctx.repo.list_items("project")
    assert (project["name"], project["folder"]) == ("פרויקט נחל", "D:\\Projects\\Nahal")
    assert {t.project_name for t in ctx.repo.all_tasks(date(2026, 12, 10))} == {"פרויקט נחל"}
    assert "נוצרו 2 משימות" in dialogs.texts("say")[0]


def test_the_project_wizard_refuses_files_that_are_not_templates(ctx, dialogs, sample_file, tmp_path):
    dialogs.expect("error", None, None)
    wizard = open_wizard(ctx, sample_file, project=True)
    assert "תבנית" in dialogs.texts("error")[0] and not wizard.next_button.isEnabled()
    nameless = fill_template(tmp_path, project="")
    wizard = open_wizard(ctx, nameless, project=True)
    assert "שם הפרויקט" in dialogs.texts("error")[1] and not wizard.next_button.isEnabled()


# ------------------------------------------------------------------------------------------------ the add menu

ADD_MENU = ["משימה חדשה", "העלאת רשימת משימות מקובץ Excel…", "הורדת תבנית לרשימת משימות…"]


@pytest.fixture
def edits(ctx, monkeypatch):
    """Records the calls of ctx.edit_task instead of opening the dialog."""
    calls = []
    monkeypatch.setattr(ctx, "edit_task", lambda task_id=None, parent=None: calls.append((task_id, parent)) or False)
    return calls


def test_the_add_menu_fills_the_menu_of_the_caller_with_a_new_task_a_list_from_excel_and_its_template(ctx, qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    mine = QMenu(parent)
    assert excel_ui.add_task_menu(ctx, parent, mine) is mine
    assert [a.text() for a in mine.actions()] == ADD_MENU
    assert all(not a.icon().isNull() for a in mine.actions())
    assert ADD_MENU[1:] == [excel_ui.IMPORT_TASKS_TEXT, excel_ui.TASKS_TEMPLATE_TEXT]


def test_the_add_menu_texts_are_hebrew_but_for_the_word_excel(ctx, qtbot):
    menu = excel_ui.add_task_menu(ctx, None, QMenu())
    allowed = [a.text().replace("Excel", "").replace("Outlook", "") for a in menu.actions()]  # the product names
    assert [t for t in allowed if re.search("[A-Za-z]", t)] == []


def test_new_task_opens_the_dialog_once_with_the_parent(ctx, edits, dialogs, qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    menu = excel_ui.add_task_menu(ctx, parent, QMenu(parent))
    menu.actions()[0].trigger()
    assert edits == [(None, parent)] and dialogs.calls == []


def test_the_excel_action_asks_for_the_file_and_a_cancelled_picker_does_nothing(
    ctx, edits, dialogs, sample_file, monkeypatch
):
    opened = []
    monkeypatch.setattr(excel_ui.ImportWizard, "exec", lambda self: opened.append((self.path, self.project)) or 0)
    menu = excel_ui.add_task_menu(ctx, None, QMenu())
    dialogs.expect("pick_open_file", None, sample_file)
    menu.actions()[1].trigger()
    assert [name for name, *_ in dialogs.calls] == ["pick_open_file"] and opened == []  # cancelled: nothing opens
    menu.actions()[1].trigger()
    assert opened == [(sample_file, False)] and edits == []


def test_the_template_action_saves_a_template_with_the_headers_of_the_import(ctx, edits, dialogs, tmp_path):
    target = str(tmp_path / "תבנית.xlsx")
    menu = excel_ui.add_task_menu(ctx, None, QMenu())
    dialogs.expect("pick_save_file", None, target)
    dialogs.expect("say")
    menu.actions()[2].trigger()
    assert not (tmp_path / "תבנית.xlsx").exists()  # cancelled: no file
    menu.actions()[2].trigger()
    headers, rows = excel.read_workbook(target)["משימות"]
    assert headers == [header for _, header in excel.IMPORT_FIELDS] and rows == [] and edits == []


def test_the_wizard_selects_the_tasks_sheet_of_the_template(ctx, tmp_path):
    """The template starts with the instruction sheet: the wizard must not offer that as the data."""
    path = tmp_path / "tasks.xlsx"
    excel.write_tasks_template(str(path))
    book = load_workbook(path)
    book["משימות"].append(["משימה מהתבנית"])
    book.save(path)
    wizard = open_wizard(ctx, str(path))
    assert [wizard.sheet_combo.itemText(i) for i in range(wizard.sheet_combo.count())] == ["הוראות", "משימות"]
    assert wizard.sheet_combo.currentText() == "משימות"
    to_preview(wizard)
    assert [r[2] for r in table_rows(wizard)] == ["משימה מהתבנית"]


# ------------------------------------------------------------------------------------------------ entry points


def test_the_import_dialogs_open_the_wizard_on_the_chosen_file(ctx, dialogs, sample_file, monkeypatch):
    opened = []
    monkeypatch.setattr(excel_ui.ImportWizard, "exec", lambda self: opened.append((self.path, self.project)) or 0)
    dialogs.expect("pick_open_file", sample_file, None, sample_file)
    excel_ui.import_tasks_dialog(ctx, None)
    excel_ui.import_tasks_dialog(ctx, None)  # cancelled: no wizard
    excel_ui.import_project_dialog(ctx, None)
    assert opened == [(sample_file, False), (sample_file, True)]


def test_the_real_wizard_reads_the_file_when_it_opens(sample_ctx, sample_file, dialogs, modal, qtbot):
    dialogs.expect("pick_open_file", sample_file)
    dialogs.expect("say")

    def drive(dialog):
        qtbot.waitUntil(lambda: dialog.next_button.isEnabled(), timeout=5000)
        dialog.next_button.click()
        dialog.next_button.click()
        dialog.approve.setChecked(True)
        dialog.import_button.click()

    modal(drive)
    excel_ui.import_tasks_dialog(sample_ctx, None)
    assert titles(sample_ctx.repo) == ["יישור קרן", "כיול מד הספק", "משימה תקינה אחרת"]


def test_cancelling_the_real_wizard_changes_nothing(sample_ctx, sample_file, dialogs, modal, qtbot):
    dialogs.expect("pick_open_file", sample_file)

    def drive(dialog):
        qtbot.waitUntil(lambda: dialog.next_button.isEnabled(), timeout=5000)
        dialog.next_button.click()
        dialog.next_button.click()
        dialog.approve.setChecked(True)
        dialog.reject()

    modal(drive)
    excel_ui.import_tasks_dialog(sample_ctx, None)
    assert titles(sample_ctx.repo) == ["יישור קרן"]


def test_a_closed_wizard_does_not_stay_behind_as_a_hidden_child_of_its_page(ctx, sample_file, modal, qtbot):
    """Every import used to leave the wizard (about 270 widgets and its rows) behind for the life of the page."""
    parent = QWidget()
    qtbot.addWidget(parent)

    def read_the_file_then_cancel(dialog):
        qtbot.waitUntil(lambda: dialog.next_button.isEnabled(), timeout=5000)
        dialog.reject()

    def open_and_cancel() -> None:
        modal(read_the_file_then_cancel)
        excel_ui.ImportWizard(ctx.repo, parent, False, sample_file).exec()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # what the event loop does next

    open_and_cancel()  # the first one also makes what is made only once
    before = len(QApplication.allWidgets())
    for _ in range(4):
        open_and_cancel()
    assert len(QApplication.allWidgets()) <= before + 3
    assert parent.findChildren(excel_ui.ImportWizard) == []


def test_enter_goes_to_the_next_step_and_never_reopens_the_file_picker(ctx, sample_file, qtbot):
    """Found by the QA pass: the default button of step 1 was 'choose another file'."""
    from PySide6.QtTest import QTest

    wizard = open_wizard(ctx, sample_file)
    qtbot.addWidget(wizard)
    wizard.show()
    assert wizard.next_button.isDefault() and not wizard.import_button.isDefault()
    QTest.keyClick(wizard.sheet_combo, Qt.Key.Key_Return)
    assert wizard.pages.currentIndex() == 1
    wizard.next_button.click()
    assert wizard.import_button.isDefault() and wizard.pages.currentIndex() == 2
