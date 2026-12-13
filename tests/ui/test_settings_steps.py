"""The settings section "שלבי ברירת מחדל" of the type builder: the mode, the folder name and the formats of a default
step, the chooser with its "new type" entry, attaching a file or a folder (copied into the formats library in a worker
thread), opening and removing a format. Real repository and real files in tmp_path; the pickers, the questions and the
Explorer calls are patched (see conftest)."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QLabel, QMenu

from manager_ist import formats, step_formats
from manager_ist.ui import settings_steps, widgets
from manager_ist.ui.settings_steps import NEW_TYPE_TEXT, StepsSection

TYPE = "מחקר"
RENAMED = "הגדרת השאלה - ערוך"


@pytest.fixture
def section(ctx, qtbot):
    section = StepsSection(ctx)
    qtbot.addWidget(section)
    ctx.data_changed.connect(section.reload)  # the settings page does this for every section
    section.resize(860, 560)
    section.show()
    return section


@pytest.fixture
def research(ctx):
    """A task type with four default steps, as (type id, step ids)."""
    type_id = ctx.repo.add_item("task_type", TYPE)
    ids = ctx.repo.set_type_step_rows(type_id, [
        {"title": "הגדרת השאלה", "mode": "auto"},
        {"title": "איסוף חומר", "mode": "auto", "folder_name": "חומרים"},
        {"title": "סקירת ספרות", "mode": "suggested", "folder_name": "ספרות"},
        {"title": "כתיבת דוח", "mode": "suggested"},
    ])  # fmt: skip
    return type_id, ids


def show(section, qtbot, name: str = TYPE) -> None:
    section.reload()
    section.type_combo.setCurrentIndex(section.type_combo.findText(name))
    qtbot.wait(5)


def settle(qtbot) -> None:
    qtbot.wait(5)  # the repository's refresh signal, and the redraw after a refused edit


def cell(section, row: int, column: int) -> str:
    return section.table.item(row, column).text()


def mode_of(section, row: int) -> str:
    return section.table.cellWidget(row, settings_steps.MODE).currentData()


def shown_error(section) -> str | None:
    return None if section.error.isHidden() else section.error.text()


def rows(ctx, type_id: int) -> list[dict]:
    return ctx.repo.type_step_rows(type_id)


@pytest.fixture
def source(tmp_path):
    """A file to attach, and a folder with a file inside it."""
    folder = tmp_path / "מקורות"
    (folder / "דוגמאות").mkdir(parents=True)
    (folder / "תבנית דוח.docx").write_bytes(b"template")
    (folder / "דוגמאות" / "דוגמה 1.xlsx").write_bytes(b"sheet")
    return folder


def library_of(ctx):
    return formats.library_dir(ctx.workspace.folder)


# ------------------------------------------------------------------------------------------------ the table


def test_the_table_shows_the_mode_the_folder_name_and_the_number_of_formats(ctx, section, qtbot, research):
    _type_id, ids = research
    ctx.repo.add_step_format(ids[1], "מחקר\\איסוף חומר\\א.docx")
    ctx.repo.add_step_format(ids[1], "מחקר\\איסוף חומר\\ב.docx")
    ctx.repo.add_step_format(ids[2], "מחקר\\סקירת ספרות\\ג.docx")
    show(section, qtbot)
    assert [cell(section, row, settings_steps.TITLE) for row in range(4)] == [
        "הגדרת השאלה", "איסוף חומר", "סקירת ספרות", "כתיבת דוח",
    ]
    assert [mode_of(section, row) for row in range(4)] == ["auto", "auto", "suggested", "suggested"]
    assert [section.table.cellWidget(row, settings_steps.MODE).currentText() for row in range(4)] == [
        "אוטומטי", "אוטומטי", "מוצע", "מוצע",
    ]
    assert [cell(section, row, settings_steps.FOLDER) for row in range(4)] == ["", "חומרים", "ספרות", ""]
    assert [cell(section, row, settings_steps.FORMATS) for row in range(4)] == ["אין", "2 פורמטים", "פורמט אחד", "אין"]
    assert "אינו משנה משימות שכבר נוצרו" in " ".join(label.text() for label in section.findChildren(QLabel))


def test_the_formats_of_the_selected_step_are_listed_under_the_table(ctx, section, qtbot, research):
    _type_id, ids = research
    ctx.repo.add_step_format(ids[1], "מחקר\\איסוף חומר\\א.docx")
    ctx.repo.add_step_format(ids[1], "מחקר\\איסוף חומר\\תיקיית דוגמאות")
    show(section, qtbot)
    assert section.formats_title.text() == "פורמטים של השלב (יש לבחור שלב)" and not section.add_format_button.isEnabled()
    section.table.setCurrentCell(1, 0)
    assert section.formats_title.text() == 'פורמטים של השלב "איסוף חומר"'
    assert section.formats.count() == 2 and section.add_format_button.isEnabled()
    assert not section.remove_format_button.isEnabled()  # no format is chosen
    section.formats.setCurrentRow(0)
    assert section.remove_format_button.isEnabled()
    section.table.setCurrentCell(0, 0)
    assert section.formats.count() == 0


# ------------------------------------------------------------------------------------------------ editing


def test_changing_the_mode_is_saved_and_changes_nothing_else(ctx, section, qtbot, research):
    type_id, ids = research
    before = rows(ctx, type_id)
    show(section, qtbot)
    section.table.cellWidget(0, settings_steps.MODE).setCurrentIndex(1)  # מוצע
    settle(qtbot)
    after = rows(ctx, type_id)
    assert [r["mode"] for r in after] == ["suggested", "auto", "suggested", "suggested"]
    assert [(r["id"], r["title"], r["folder_name"]) for r in after] == [
        (r["id"], r["title"], r["folder_name"]) for r in before
    ]
    assert mode_of(section, 0) == "suggested" and shown_error(section) is None


def test_the_folder_name_is_saved_and_a_name_windows_cannot_use_is_refused(ctx, section, qtbot, research):
    type_id, ids = research
    show(section, qtbot)
    section.table.item(0, settings_steps.FOLDER).setText("  נתונים   גולמיים ")
    settle(qtbot)
    assert rows(ctx, type_id)[0]["folder_name"] == "נתונים גולמיים" and shown_error(section) is None
    section.table.item(3, settings_steps.FOLDER).setText("דוח: סופי?")
    settle(qtbot)
    assert "שם התיקייה אינו יכול להכיל" in shown_error(section)
    assert rows(ctx, type_id)[3]["folder_name"] == ""
    assert cell(section, 3, settings_steps.FOLDER) == ""  # the cell shows the stored name again
    section.table.item(1, settings_steps.FOLDER).setText("")
    settle(qtbot)
    assert rows(ctx, type_id)[1]["folder_name"] == "" and shown_error(section) is None


def test_renaming_and_moving_a_step_keep_its_formats_and_the_tasks_made_from_it(ctx, section, qtbot, research):
    type_id, ids = research
    ctx.repo.add_step_format(ids[0], "מחקר\\הגדרת השאלה\\טופס.docx")
    task = ctx.repo.save_task({"title": "מחקר חדש", "type_id": type_id}, [], [{"title": "הגדרת השאלה", "type_step_id": ids[0]}])
    show(section, qtbot)
    section.table.item(0, settings_steps.TITLE).setText(RENAMED)
    settle(qtbot)
    section.table.setCurrentCell(0, 0)
    section.down_button.click()
    settle(qtbot)
    moved = rows(ctx, type_id)
    assert [r["id"] for r in moved][:2] == [ids[1], ids[0]] and moved[1]["title"] == RENAMED
    assert [f["rel_path"] for f in moved[1]["formats"]] == ["מחקר\\הגדרת השאלה\\טופס.docx"]
    assert ctx.repo.get_task(task)["steps"][0]["type_step_id"] == ids[0]  # the task still knows its step
    assert section.table.currentRow() == 1 and cell(section, 1, settings_steps.FORMATS) == "פורמט אחד"


def test_a_new_step_is_automatic_and_has_no_folder(ctx, section, qtbot, research):
    type_id, _ids = research
    show(section, qtbot)
    section.step_edit.setText("סיכום")
    section.add_button.click()
    settle(qtbot)
    new = rows(ctx, type_id)[-1]
    assert (new["title"], new["mode"], new["folder_name"], new["formats"]) == ("סיכום", "auto", "", [])
    assert section.table.currentRow() == 4


def test_removing_a_step_asks_and_names_what_goes_with_it(ctx, section, qtbot, research, dialogs):
    type_id, ids = research
    ctx.repo.add_step_format(ids[1], "מחקר\\איסוף חומר\\א.docx")
    ctx.repo.add_step_format(ids[1], "מחקר\\איסוף חומר\\ב.docx")
    show(section, qtbot)
    section.table.setCurrentCell(1, 0)
    dialogs.expect("ask", False, True)
    section.remove_button.click()
    section.remove_button.click()
    settle(qtbot)
    first, second = dialogs.texts("ask")
    assert first == second and 'להסיר את השלב "איסוף חומר"' in first
    assert "2 פורמטים" in first and "הקבצים לא יימחקו" in first and "משימות שכבר נוצרו לא ישתנו" in first
    assert [r["title"] for r in rows(ctx, type_id)] == ["הגדרת השאלה", "סקירת ספרות", "כתיבת דוח"]
    assert ctx.repo.conn.execute("SELECT COUNT(*) FROM type_step_format").fetchone()[0] == 0


# ------------------------------------------------------------------------------------------------ the chooser


def test_the_chooser_ends_with_an_entry_that_makes_a_new_type(ctx, section, qtbot, research, dialogs):
    combo = section.type_combo
    assert [combo.itemText(i) for i in range(combo.count())][-1] == NEW_TYPE_TEXT and TYPE in [
        combo.itemText(i) for i in range(combo.count())
    ]
    show(section, qtbot)
    dialogs.expect("ask_text", "  בדיקות מעבדה ")
    combo.setCurrentIndex(combo.findText(NEW_TYPE_TEXT))
    qtbot.waitUntil(lambda: combo.currentText() == "בדיקות מעבדה", timeout=2000)
    new = next(t for t in ctx.repo.list_items("task_type") if t["name"] == "בדיקות מעבדה")
    assert section._shown_type == new["id"] and section.table.rowCount() == 0 and section.add_button.isEnabled()
    section.step_edit.setText("שלב ראשון")
    section.add_button.click()
    settle(qtbot)
    assert [r["title"] for r in rows(ctx, new["id"])] == ["שלב ראשון"]  # steps can be added to it at once


def test_a_new_type_that_is_cancelled_or_refused_leaves_the_shown_type(ctx, section, qtbot, research, dialogs):
    combo = section.type_combo
    show(section, qtbot)
    types = len(ctx.repo.list_items("task_type"))
    dialogs.expect("ask_text", None, TYPE)
    combo.setCurrentIndex(combo.findText(NEW_TYPE_TEXT))
    qtbot.waitUntil(lambda: dialogs.queued("ask_text") == 1, timeout=2000)
    settle(qtbot)
    assert combo.currentText() == TYPE and shown_error(section) is None
    combo.setCurrentIndex(combo.findText(NEW_TYPE_TEXT))
    qtbot.waitUntil(lambda: dialogs.queued("ask_text") == 0, timeout=2000)
    settle(qtbot)
    assert combo.currentText() == TYPE and shown_error(section) == "שם זה כבר קיים"  # a type of that name exists
    assert len(ctx.repo.list_items("task_type")) == types


def test_with_no_active_type_the_chooser_still_offers_a_new_one(ctx, section, qtbot):
    for item in ctx.repo.list_items("task_type"):
        ctx.repo.set_archived("task_type", item["id"], True)
    settle(qtbot)
    section.reload()
    combo = section.type_combo
    assert [combo.itemText(i) for i in range(combo.count())] == [settings_steps.NO_TYPES_TEXT, NEW_TYPE_TEXT]
    assert not section.add_button.isEnabled() and section.table.rowCount() == 0
    assert "אין סוגי משימות פעילים" in section.hint.text()


# ------------------------------------------------------------------------------------------------ formats


def test_adding_a_file_copies_it_into_the_library_and_attaches_the_copy(ctx, section, qtbot, research, dialogs, source):
    type_id, ids = research
    show(section, qtbot)
    section.table.setCurrentCell(3, 0)
    dialogs.expect("pick_open_file", str(source / "תבנית דוח.docx"))
    section._attach(folder=False)
    settle(qtbot)
    attached = rows(ctx, type_id)[3]["formats"]
    assert [f["rel_path"] for f in attached] == [f"{TYPE}\\כתיבת דוח\\תבנית דוח.docx"]
    copy = library_of(ctx) / TYPE / "כתיבת דוח" / "תבנית דוח.docx"
    assert copy.read_bytes() == b"template" and (source / "תבנית דוח.docx").exists()  # a copy, the original stays
    assert shown_error(section) is None and section.table.currentRow() == 3
    assert cell(section, 3, settings_steps.FORMATS) == "פורמט אחד" and section.formats.count() == 1
    dialogs.expect("pick_open_file", str(source / "תבנית דוח.docx"))
    section._attach(folder=False)  # the same file again: a second copy under a free name, never an overwrite
    settle(qtbot)
    assert [f["rel_path"] for f in rows(ctx, type_id)[3]["formats"]][1] == f"{TYPE}\\כתיבת דוח\\תבנית דוח-2.docx"


def test_adding_a_folder_copies_what_is_in_it(ctx, section, qtbot, research, dialogs, source):
    type_id, _ids = research
    show(section, qtbot)
    section.table.setCurrentCell(2, 0)
    dialogs.expect("pick_folder", str(source / "דוגמאות"))
    section._attach(folder=True)
    settle(qtbot)
    assert [f["rel_path"] for f in rows(ctx, type_id)[2]["formats"]] == [f"{TYPE}\\סקירת ספרות\\דוגמאות"]
    assert (library_of(ctx) / TYPE / "סקירת ספרות" / "דוגמאות" / "דוגמה 1.xlsx").read_bytes() == b"sheet"


def test_the_attach_button_is_a_menu_of_a_file_and_a_folder(section, research, qtbot):
    show(section, qtbot)
    menu = section.add_format_button.menu()
    assert section.add_format_button.text().startswith("הוספת פורמט...")
    assert [a.text() for a in menu.actions()] == ["קובץ...", "תיקייה..."]


def test_cancelling_the_picker_attaches_nothing(ctx, section, qtbot, research, dialogs):
    type_id, _ids = research
    show(section, qtbot)
    section.table.setCurrentCell(0, 0)
    dialogs.expect("pick_open_file", None)
    section._attach(folder=False)
    settle(qtbot)
    assert rows(ctx, type_id)[0]["formats"] == [] and not library_of(ctx).exists()


def test_a_format_that_cannot_be_copied_says_why_and_attaches_nothing(ctx, section, qtbot, research, dialogs, tmp_path):
    type_id, _ids = research
    show(section, qtbot)
    section.table.setCurrentCell(0, 0)
    dialogs.expect("pick_open_file", str(tmp_path / "לא קיים.docx"))
    section._attach(folder=False)
    settle(qtbot)
    assert shown_error(section) and rows(ctx, type_id)[0]["formats"] == []
    formats.ensure_library(ctx.workspace.folder)
    inside = next(path for path in library_of(ctx).rglob("*") if path.is_file())
    dialogs.expect("pick_open_file", str(inside))  # a file of the library itself cannot be a format
    section._attach(folder=False)
    settle(qtbot)
    assert shown_error(section) and rows(ctx, type_id)[0]["formats"] == []


def test_a_format_is_opened_by_a_double_click_or_from_its_menu(ctx, section, qtbot, research, monkeypatch):
    type_id, ids = research
    rel = "מחקר\\כתיבת דוח\\תבנית.docx"
    ctx.repo.add_step_format(ids[3], rel)
    opened: list[tuple[str, str]] = []
    monkeypatch.setattr(widgets, "open_file", lambda parent, path: opened.append(("file", path)))
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(("folder", path)))
    show(section, qtbot)
    section.table.setCurrentCell(3, 0)
    section.formats.setCurrentRow(0)
    full = step_formats.format_path(ctx.workspace.folder, rel)
    section.formats.itemDoubleClicked.emit(section.formats.item(0))
    section._open_format(folder=True)
    assert opened == [("file", full), ("folder", full)]


def test_the_menu_of_a_format_opens_the_file_its_folder_or_removes_it(ctx, section, qtbot, research, monkeypatch):
    _type_id, ids = research
    ctx.repo.add_step_format(ids[3], "מחקר\\כתיבת דוח\\תבנית.docx")
    shown: list[list[str]] = []

    class Menu(QMenu):
        def popup(self, *_args):
            shown.append([a.text() for a in self.actions() if not a.isSeparator()])

    monkeypatch.setattr(settings_steps, "QMenu", Menu)
    show(section, qtbot)
    section.table.setCurrentCell(3, 0)
    section._show_formats_menu(section.formats.visualItemRect(section.formats.item(0)).center())
    assert shown == [["פתיחת הקובץ", "פתיחת התיקייה", "הסרת פורמט"]]
    shown.clear()
    section._show_formats_menu(section.formats.viewport().rect().bottomRight())  # empty space: no menu
    assert shown == []


def test_a_path_that_is_not_clean_is_not_opened(ctx, section, qtbot, research, dialogs, monkeypatch):
    _type_id, ids = research
    ctx.repo.add_step_format(ids[3], "מחקר\\כתיבת דוח\\תבנית.docx")
    with ctx.repo.conn:
        ctx.repo.conn.execute("UPDATE type_step_format SET rel_path = ?", ("..\\..\\x.exe",))  # edited by hand
    monkeypatch.setattr(widgets, "open_file", lambda *a: pytest.fail("opened a path outside the library"))
    dialogs.expect("error")
    show(section, qtbot)
    section.table.setCurrentCell(3, 0)
    section.formats.setCurrentRow(0)
    section._open_format(folder=False)
    assert dialogs.texts("error") == ["נתיב הפורמט אינו תקין"]


def test_removing_a_format_asks_and_never_deletes_the_file(ctx, section, qtbot, research, dialogs, source):
    type_id, ids = research
    show(section, qtbot)
    section.table.setCurrentCell(3, 0)
    dialogs.expect("pick_open_file", str(source / "תבנית דוח.docx"))
    section._attach(folder=False)
    settle(qtbot)
    copy = library_of(ctx) / TYPE / "כתיבת דוח" / "תבנית דוח.docx"
    section.table.setCurrentCell(3, 0)
    section.formats.setCurrentRow(0)
    dialogs.expect("ask", False, True)
    section.remove_format_button.click()  # "ביטול": the format stays
    assert len(rows(ctx, type_id)[3]["formats"]) == 1
    section.remove_format_button.click()
    settle(qtbot)
    question = dialogs.texts("ask")[0]
    assert 'מהשלב "כתיבת דוח"' in question and "רק הקישור ייעלם" in question and "לא יימחק" in question
    assert rows(ctx, type_id)[3]["formats"] == [] and copy.read_bytes() == b"template"  # the copy is still there
    assert cell(section, 3, settings_steps.FORMATS) == "אין" and section.formats.count() == 0


def test_the_section_texts_are_hebrew(section, research, qtbot, latin_leftovers):
    show(section, qtbot)
    section.table.setCurrentCell(1, 0)
    assert latin_leftovers(section) == []
