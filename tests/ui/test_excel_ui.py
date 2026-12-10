"""The Excel dialogs and the import wizard (researchmanager/ui/excel_ui.py).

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
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from researchmanager import excel, workspace
from researchmanager.repo import UserError
from researchmanager.ui import excel_ui
from researchmanager.ui import widgets
from researchmanager.ui.widgets import ltr
from researchmanager.workspace import create_workspace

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


HEADERS = ["שם המשימה", "אחראי משימה", "מועד יעד נוכחי", "סטטוס", "עדיפות", "ענף", "הערות", "עמודה מיותרת"]
SAMPLE = [
    HEADERS,
    ["יישור קרן", "דנה אלון", datetime(2026, 12, 31), "בתהליך", "גבוהה", "ענף חומרים", "", "x"],  # row 2: duplicate
    ["כיול מד הספק", "יואב ברק", "15/01/2027", "בתהליך", "גבוהה", "ענף חומרים", "", ""],  # row 3: ok
    ["", "דנה אלון", None, None, None, None, "אין שם", None],  # row 4: error
    ["משימה עם תאריך שגוי", None, "מחר", "בבדיקה", None, None, None, None],  # row 5: error, two problems
    ["משימה תקינה אחרת", "נועה לוי", None, None, "רגילה", "ענף חדש", "הערה", None],  # row 6: ok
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


def task_status_id(repo, kind):
    return next(s["id"] for s in repo.list_items("status") if s["kind"] == kind)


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
    assert "ממתין לאישור יו״ר" in text and "קריטית" in text
    assert dialogs.calls[0][1][2] == "תבנית ייבוא פרויקט.xlsx" and ltr(target) in dialogs.texts("say")[0]


def test_save_template_cancelled_or_locked(ctx, dialogs, tmp_path, monkeypatch):
    dialogs.expect("pick_save_file", None, str(tmp_path / "x.xlsx"))
    excel_ui.save_import_template_dialog(ctx, None)
    dialogs.expect("error")
    with excel_has_the_file_open(monkeypatch):
        excel_ui.save_import_template_dialog(ctx, None)
    assert "Excel" in dialogs.texts("error")[0]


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
    expected = {"כפילות": "#FFF3D1", "שגיאה": "#FDE8E6", "תקין": "#E3F4EC"}
    for r, row in enumerate(rows):
        assert wizard.table.item(r, 1).background().color().name().upper() == expected[row[1]]


def test_the_summary_counts_rows_and_lists_what_will_be_created(sample_ctx, sample_file):
    wizard = open_wizard(sample_ctx, sample_file)
    to_preview(wizard)
    text = wizard.summary.text()
    assert "שורות בקובץ: 5 (תקינות: 2, כפילויות: 1, שגיאות: 2)" in text
    assert "ייובאו 2 משימות" in text and "לא ייובאו" in text
    assert "אנשים (2): יואב ברק, נועה לוי" in text and "ענפים (2): ענף חומרים, ענף חדש" in text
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
    assert (imported.current_due, imported.status_name, imported.priority_name) == ("2027-01-15", "בתהליך", "גבוהה")


def test_duplicates_can_be_imported_on_request_and_the_approval_is_asked_again(sample_ctx, sample_file, dialogs):
    wizard = open_wizard(sample_ctx, sample_file)
    to_preview(wizard)
    wizard.approve.setChecked(True)
    wizard.import_radio.setChecked(True)
    assert not wizard.approve.isChecked() and not wizard.import_button.isEnabled()  # the plan changed
    assert "ייובאו 3 משימות" in wizard.summary.text() and "ענף חומרים" in wizard.summary.text()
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
        leftovers += [t for t in latin_leftovers(wizard) if re.search("[A-Za-z]", t.replace("Excel", ""))]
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


# ------------------------------------------------------------------------------------------------ from the launcher


@pytest.fixture
def project_file(tmp_path):
    return fill_template(tmp_path)


def fake_wizard(monkeypatch, accept: bool):
    """Replaces the wizard's exec(): optionally walks through it like a user and imports."""

    def run(self):
        self.load_file(self.path)
        if accept:
            self.next_button.click()
            self.next_button.click()
            self.approve.setChecked(True)
            self.import_button.click()
            return QDialog.DialogCode.Accepted
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(excel_ui.ImportWizard, "exec", run)


def new_workspace_in(tmp_path, monkeypatch) -> list:
    """Replaces the create dialog: it creates 'חדשה' under tmp_path and accepts. Returns the created workspaces."""
    created = []

    def run(self):
        self.created = create_workspace(str(tmp_path), "חדשה")
        created.append(self.created)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(excel_ui.CreateDialog, "exec", run)
    return created


def test_the_launcher_asks_where_to_import_and_cancel_is_the_default(dialogs):
    dialogs.expect("choose", None, 2)
    assert excel_ui.import_project_from_launcher(None) is None
    assert excel_ui.import_project_from_launcher(None) is None
    text, buttons = dialogs.calls[0][1][:2]
    assert buttons == ["סביבת עבודה חדשה", "סביבת עבודה קיימת", "ביטול"] and dialogs.calls[0][2]["default"] == 2


def test_import_project_into_a_new_workspace(dialogs, project_file, tmp_path, monkeypatch):
    new_workspace_in(tmp_path, monkeypatch)
    fake_wizard(monkeypatch, accept=True)
    dialogs.expect("choose", 0)
    dialogs.expect("pick_open_file", project_file)
    dialogs.expect("say")
    opened = excel_ui.import_project_from_launcher(None)
    try:
        assert opened is not None and opened.name == "חדשה"
        assert [p["name"] for p in opened.repo.list_items("project")] == ["פרויקט נחל"]
        assert len(opened.repo.all_tasks(date.today())) == 2
        opened.repo.add_item("branch", "ענף")  # still open and usable; later writes keep the workbook flag right
        assert opened.prefs["workbook"]["stale"] is True
    finally:
        opened.close()


def test_cancelling_the_wizard_closes_the_new_workspace_but_tells_where_it_is(dialogs, project_file, tmp_path, monkeypatch):
    created = new_workspace_in(tmp_path, monkeypatch)
    fake_wizard(monkeypatch, accept=False)
    dialogs.expect("choose", 0)
    dialogs.expect("pick_open_file", project_file)
    dialogs.expect("say")
    assert excel_ui.import_project_from_launcher(None) is None
    with pytest.raises(Exception, match="closed database"):
        created[0].conn.execute("SELECT 1")
    assert ltr(created[0].folder) in dialogs.texts("say")[0] and (tmp_path / "חדשה" / "workspace.db").is_file()


def test_cancelling_at_the_file_picker_also_closes_the_new_workspace(dialogs, tmp_path, monkeypatch):
    created = new_workspace_in(tmp_path, monkeypatch)
    dialogs.expect("choose", 0)
    dialogs.expect("pick_open_file", None)
    dialogs.expect("say")
    assert excel_ui.import_project_from_launcher(None) is None
    with pytest.raises(Exception, match="closed database"):
        created[0].conn.execute("SELECT 1")


def test_cancelling_the_create_dialog_stops_everything(dialogs, monkeypatch):
    monkeypatch.setattr(excel_ui.CreateDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    dialogs.expect("choose", 0)
    assert excel_ui.import_project_from_launcher(None) is None
    assert "pick_open_file" not in [c[0] for c in dialogs.calls]


def test_the_real_create_dialog_creates_the_workspace(dialogs, modal, tmp_path):
    def drive(dialog):
        dialog.folder.setText(str(tmp_path))
        dialog.name.setText("מעבדה חדשה")
        dialog.accept()

    modal(drive)
    dialogs.expect("choose", 0)
    dialogs.expect("pick_open_file", None)
    dialogs.expect("say")
    assert excel_ui.import_project_from_launcher(None) is None
    assert (tmp_path / "מעבדה חדשה" / "workspace.db").is_file()


@pytest.fixture
def existing_workspace(tmp_path):
    folder = tmp_path / "קיימת"
    folder.mkdir()
    ws = create_workspace(str(folder), "מעבדה")
    ws.repo.add_item("project", "פרויקט ישן")
    ws.close()
    return str(folder / "מעבדה")


def test_import_project_into_an_existing_workspace(dialogs, project_file, existing_workspace, monkeypatch):
    fake_wizard(monkeypatch, accept=True)
    threads = []
    check = workspace.check_workspace
    monkeypatch.setattr(workspace, "check_workspace", lambda f: (threads.append(threading.current_thread()), check(f))[1])
    dialogs.expect("choose", 1)
    dialogs.expect("pick_folder", existing_workspace)
    dialogs.expect("pick_open_file", project_file)
    dialogs.expect("say")
    opened = excel_ui.import_project_from_launcher(None)
    try:
        assert opened is not None and threads and threads[0] is not MAIN_THREAD  # checked in a worker
        assert {p["name"] for p in opened.repo.list_items("project")} == {"פרויקט ישן", "פרויקט נחל"}
    finally:
        opened.close()


def test_an_existing_folder_that_is_not_a_workspace_is_refused(dialogs, tmp_path):
    plain = tmp_path / "רגילה"
    plain.mkdir()
    dialogs.expect("choose", 1)
    dialogs.expect("pick_folder", str(plain))
    dialogs.expect("error")
    assert excel_ui.import_project_from_launcher(None) is None
    assert "אינה סביבת עבודה" in dialogs.texts("error")[0]
    assert list(plain.iterdir()) == []  # nothing was created in it


def test_cancelling_the_folder_picker_or_the_wizard_leaves_an_existing_workspace_untouched(
    dialogs, project_file, existing_workspace, monkeypatch
):
    dialogs.expect("choose", 1, 1)
    dialogs.expect("pick_folder", None, existing_workspace)
    assert excel_ui.import_project_from_launcher(None) is None
    fake_wizard(monkeypatch, accept=False)
    dialogs.expect("pick_open_file", project_file)
    before = os.path.getsize(os.path.join(existing_workspace, "workspace.db"))
    assert excel_ui.import_project_from_launcher(None) is None  # no "created" message for an existing workspace
    assert os.path.getsize(os.path.join(existing_workspace, "workspace.db")) == before
    assert not any(c[0] == "say" for c in dialogs.calls)


def test_path_warnings_must_be_confirmed_before_an_existing_workspace_is_used(
    dialogs, project_file, existing_workspace, monkeypatch
):
    monkeypatch.setattr(workspace, "path_warnings", lambda path: ["הנתיב בתוך תיקיית סנכרון"])
    dialogs.expect("choose", 1, 1)
    dialogs.expect("pick_folder", existing_workspace, existing_workspace)
    dialogs.expect("ask", False, True)
    assert excel_ui.import_project_from_launcher(None) is None  # refused: nothing is checked or opened
    assert [c[0] for c in dialogs.calls].count("pick_open_file") == 0
    assert ltr(existing_workspace) in dialogs.texts("ask")[0] and "סנכרון" in dialogs.texts("ask")[0]
    fake_wizard(monkeypatch, accept=True)
    dialogs.expect("pick_open_file", project_file)
    dialogs.expect("say")
    opened = excel_ui.import_project_from_launcher(None)  # confirmed
    assert opened is not None
    opened.close()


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
