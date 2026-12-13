"""The workspace launcher: inert recents, create / open / import flows, busy state and cancel, error messages."""

from __future__ import annotations

import ast
import builtins
import hashlib
import os
import shutil
import sqlite3
import threading
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QToolButton

from manager_ist import db, excel, workspace
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.app import COLORS, icon
from manager_ist.ui.launcher import CreateDialog, LauncherWindow, RestoreDialog
from manager_ist.ui.widgets import LtrLabel, ltr

LAUNCHER_SOURCE = Path(__file__).resolve().parents[2] / "manager_ist" / "ui" / "launcher.py"


# ------------------------------------------------------------------------------------------ helpers


@pytest.fixture
def launcher(qtbot):
    window = LauncherWindow()
    qtbot.addWidget(window)
    window.show()
    return window


def make_workspace(parent: Path, name: str) -> str:
    """Creates and closes a workspace; returns its folder."""
    created = workspace.create_workspace(str(parent), name)
    created.close()
    return str(created.folder)


def remember(parent: Path, name: str) -> str:
    folder = make_workspace(parent, name)
    workspace.add_recent(name, folder)
    return folder


def rows(window: LauncherWindow) -> list[dict]:
    """What the recents list shows: name, path and status of every row."""
    shown = []
    for i in range(window.recent_list.count()):
        widget = window.recent_list.itemWidget(window.recent_list.item(i))
        labels = [w for w in widget.findChildren(QLabel)]
        path = next(w for w in labels if isinstance(w, LtrLabel))
        name, status = [w for w in labels if not isinstance(w, LtrLabel)]
        shown.append({"name": name.text(), "path": path.text(), "status": status.text()})
    return shown


def button(root, text: str) -> QPushButton:
    return next(b for b in root.findChildren(QPushButton) if b.text() == text)


def open_signal(qtbot, window):
    return qtbot.waitSignal(window.workspace_opened, timeout=5000)


class GatedCheck:
    """Replaces workspace.check_workspace: records the thread and waits at a gate before the real check."""

    def __init__(self, monkeypatch):
        self.real = workspace.check_workspace
        self.threads: list[threading.Thread] = []
        self.paths: list[str] = []
        self.gates: dict[str, threading.Event] = {}
        monkeypatch.setattr(workspace, "check_workspace", self)

    def hold(self, path: str) -> threading.Event:
        self.gates[path] = threading.Event()
        return self.gates[path]

    def __call__(self, folder: str) -> None:
        self.threads.append(threading.current_thread())
        self.paths.append(folder)
        gate = self.gates.get(folder)
        if gate is not None:
            gate.wait(10)
        self.real(folder)


# ------------------------------------------------------------------------------------------ inert recents


BANNED_QT = {
    "QFileInfo", "QDir", "QCompleter", "QFileSystemModel", "QFileIconProvider", "QFileSystemWatcher", "QFileDialog",
    "QStandardPaths", "QStorageInfo",
}  # fmt: skip


def test_launcher_source_has_no_filesystem_api():
    """The launcher module only joins path text; every file-system touch is in workspace.py / widgets.py."""
    tree = ast.parse(LAUNCHER_SOURCE.read_text(encoding="utf-8"))
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            modules = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            problems += [m for m in modules if m.split(".")[0] in {"pathlib", "shutil", "glob", "subprocess", "socket"}]
        if isinstance(node, ast.Name) and node.id in BANNED_QT | {"open"}:
            problems.append(node.id)
        if isinstance(node, ast.Attribute):
            if node.attr in BANNED_QT:
                problems.append(node.attr)
            if isinstance(node.value, ast.Name) and node.value.id == "os" and node.attr != "path":
                problems.append(f"os.{node.attr}")
            if isinstance(node.value, ast.Attribute) and ast.unparse(node.value) == "os.path" and node.attr != "join":
                problems.append(f"os.path.{node.attr}")
    assert problems == []


def test_construction_show_and_clear_never_touch_a_remembered_path(qtbot, monkeypatch, dialogs):
    marker = "REMEMBERED-X7"
    paths = [rf"\\{marker}\share\ws", rf"Z:\{marker}\ws", rf"C:\{marker}\מחקר # % & ; = +"]
    for n, path in enumerate(paths):
        workspace.add_recent(f"סביבה {n}", path)

    touched, threads = [], []

    def guard(owner, name):
        original = getattr(owner, name)

        def wrapper(*args, **kwargs):
            if any(marker in str(a) for a in (*args, *kwargs.values())):
                touched.append((name, args))
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper, raising=False)

    for name in ("stat", "lstat", "scandir", "listdir", "access", "walk", "startfile"):
        guard(os, name)
    for name in ("exists", "isdir", "isfile", "islink", "lexists", "realpath", "getsize", "getmtime", "samefile"):
        guard(os.path, name)
    for name in ("stat", "lstat", "exists", "is_dir", "is_file", "resolve", "iterdir", "open", "glob", "rglob"):
        guard(Path, name)
    guard(builtins, "open")
    real_start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda self: (threads.append(self), real_start(self))[1])
    monkeypatch.setattr(widgets, "run_in_worker", lambda *a, **k: pytest.fail("a worker was started"))

    window = LauncherWindow()  # construction
    qtbot.addWidget(window)
    window.show()  # show
    qtbot.wait(50)
    assert [r["path"] for r in rows(window)] == paths[::-1]
    window.hide()
    window.show()
    QTest.keyClick(window.recent_list, Qt.Key.Key_Down)
    QTest.keyClick(window.recent_list, Qt.Key.Key_Up)
    qtbot.mouseClick(window.recent_list.itemWidget(window.recent_list.item(0)).findChild(QToolButton), Qt.MouseButton.LeftButton)
    assert len(rows(window)) == 2  # one entry removed
    dialogs.expect("ask", True)
    qtbot.mouseClick(window.clear_button, Qt.MouseButton.LeftButton)  # clear
    assert rows(window) == [] and workspace.load_recents() == []
    assert touched == [] and threads == []


# ------------------------------------------------------------------------------------------ look


def test_launcher_shows_the_actions_the_owner_asked_for_in_hebrew(launcher, latin_leftovers):
    assert launcher.windowTitle() == "מנהל-יסט"
    texts = {b.text() for b in launcher.findChildren(QPushButton)}
    # the two actions in the owner's words, the folder probe, and clearing the recents; no import button (the owner:
    # not needed here)
    assert {"יצירת מנהל משימות חדש", "פתיחת מנהל משימות קיים", "שחזור מגיבוי...", "בדיקת תיקייה משותפת", "ניקוי הרשימה"} <= texts
    assert not any("ייבוא" in text for text in texts) and not hasattr(launcher, "import_button")
    labels = {w.text() for w in launcher.findChildren(QLabel)}
    assert {"מנהל-יסט", "סביבות עבודה אחרונות"} <= labels
    assert latin_leftovers(launcher) == []
    assert launcher.layoutDirection() == Qt.LayoutDirection.RightToLeft


def test_launcher_says_it_is_general_task_management_that_stays_on_this_computer(launcher):
    labels = {w.text() for w in launcher.findChildren(QLabel)}
    assert "ניהול משימות ופרויקטים" in labels
    assert "הנתונים נשמרים במחשב זה בלבד. התוכנה אינה מתחברת לאינטרנט." in labels
    shown = " ".join(labels | {b.text() for b in launcher.findChildren(QPushButton)})
    assert "מחקר" not in shown and "ResearchManager" not in shown  # not only research, and no Latin product name
    assert launcher.recent_list.parentWidget().findChild(QLabel, "subheading").text() == "סביבות עבודה אחרונות"


def test_the_app_icon_is_shown_big_next_to_the_product_name(launcher):
    logo = next(w for w in launcher.findChildren(QLabel) if not w.pixmap().isNull())
    name = next(w for w in launcher.findChildren(QLabel) if w.text() == "מנהל-יסט")
    assert logo.pixmap().width() >= 128 and logo.pixmap().height() >= 128
    logo_box, name_box = (QRect(w.mapTo(launcher, QPoint(0, 0)), w.size()) for w in (logo, name))
    assert logo_box.center().x() > name_box.center().x()  # right-to-left: the icon is on the right of the name
    assert logo_box.top() <= name_box.center().y() <= logo_box.bottom()  # on the same row
    assert logo_box.right() <= launcher.width() and logo_box.top() >= 0


def test_actions_are_on_the_right_and_recents_on_the_left(launcher):
    centre = lambda w: w.mapTo(launcher, w.rect().center()).x()  # noqa: E731
    assert centre(launcher.create_button) > centre(launcher.recent_list.parentWidget())
    assert launcher.create_button.x() < launcher.create_button.parentWidget().width()


@pytest.mark.parametrize("size", [(1100, 680), (1366, 768), (800, 560)])
def test_nothing_is_clipped_or_outside_the_window(qtbot, size):
    for n in range(10):
        workspace.add_recent(f"סביבת עבודה מספר {n} עם שם ארוך מאוד שממשיך", rf"C:\Very\Long\Path\Number{n}\to\a\workspace")
    window = LauncherWindow()
    qtbot.addWidget(window)
    window.resize(*size)
    window.show()
    qtbot.wait(30)
    inside = window.rect()
    for button_ in (window.create_button, window.open_button, window.restore_button, window.probe_button, window.clear_button):
        top_left = button_.mapTo(window, QPoint(0, 0))
        assert inside.contains(top_left) and inside.contains(top_left + QPoint(button_.width(), button_.height()))
        need = button_.fontMetrics().horizontalAdvance(button_.text()) + button_.iconSize().width()
        assert need <= button_.width(), button_.text()
    assert window.recent_list.count() == 10 and window.recent_list.height() > 100
    assert window.minimumSize().width() <= 800 and window.minimumSize().height() <= 560


def test_the_probe_tile_is_in_the_actions_card_with_an_icon(launcher):
    tile = launcher.probe_button
    assert tile.text() == "בדיקת תיקייה משותפת" and tile.objectName() == "tile"
    assert not tile.icon().isNull() and tile.parentWidget() is launcher.create_button.parentWidget()
    assert tile.y() > launcher.open_button.y() > launcher.create_button.y()  # below the two workspace actions


def test_launcher_starts_neutral_with_nothing_selected_to_open(launcher, dialogs):
    assert launcher.busy.isHidden() and launcher.content.isEnabled()
    assert launcher.recent_list.isHidden() and not launcher.empty_label.isHidden()
    assert not launcher.clear_button.isEnabled()
    assert launcher.empty_label.text() == "עדיין אין סביבות עבודה אחרונות"
    assert dialogs.calls == []


# ------------------------------------------------------------------------------------------ recents list


def test_recents_show_name_path_and_the_fixed_status(qtbot, launcher):
    entries = [
        ("מחקר ראשי", r"D:\Research\מחקר ראשי"),
        ("Lab מעבדה 2026", r"C:\Users\yarde\Manager-ist\Lab"),
        ("שם עם סימנים # % & ; = +", r"E:\a # b\c%d&e;f=g+h"),
    ]
    for name, path in entries:
        workspace.add_recent(name, path)
    launcher.reload_recents()
    assert rows(launcher) == [{"name": n, "path": p, "status": "לא נבדק"} for n, p in reversed(entries)]
    widget = launcher.recent_list.itemWidget(launcher.recent_list.item(0))
    path_label = next(w for w in widget.findChildren(QLabel) if isinstance(w, LtrLabel))
    assert path_label.layoutDirection() == Qt.LayoutDirection.LeftToRight
    wrapper = "\N{RIGHT-TO-LEFT MARK}\N{LEFT-TO-RIGHT EMBEDDING}\N{POP DIRECTIONAL FORMATTING}"
    assert not any(c in path_label.text() for c in wrapper)  # display wrapping only: nothing stored
    assert launcher.recent_list.currentRow() == 0  # Enter works at once
    assert not launcher.clear_button.isHidden() and launcher.clear_button.isEnabled()
    assert launcher.recent_list.isVisible() and launcher.empty_label.isHidden()


def test_a_workspace_name_with_markup_is_listed_exactly_as_typed(launcher):
    workspace.add_recent("<b>x</b> & <i>y</i>", r"C:\a")
    launcher.reload_recents()
    assert rows(launcher)[0]["name"] == "<b>x</b> & <i>y</i>"
    widget = launcher.recent_list.itemWidget(launcher.recent_list.item(0))
    name = next(w for w in widget.findChildren(QLabel) if not isinstance(w, LtrLabel) and w.text() != "לא נבדק")
    assert name.textFormat() == Qt.TextFormat.PlainText


def test_recents_are_reloaded_when_the_launcher_is_shown_again(qtbot, launcher):
    launcher.hide()
    workspace.add_recent("חדשה", r"C:\new")
    launcher.show()
    assert [r["name"] for r in rows(launcher)] == ["חדשה"]


def test_ten_recents_are_all_listed(qtbot, launcher):
    for n in range(12):
        workspace.add_recent(f"סביבה {n}", rf"C:\w{n}")
    launcher.reload_recents()
    assert launcher.recent_list.count() == workspace.MAX_RECENTS == 10


def test_remove_one_entry_keeps_the_others_and_the_selection(qtbot, launcher):
    for n in range(4):
        workspace.add_recent(f"סביבה {n}", rf"C:\w{n}")  # list order: 3, 2, 1, 0
    launcher.reload_recents()
    launcher.recent_list.setCurrentRow(2)  # "סביבה 1"
    remove = launcher.recent_list.itemWidget(launcher.recent_list.item(0)).findChild(QToolButton)
    qtbot.mouseClick(remove, Qt.MouseButton.LeftButton)  # removes "סביבה 3"
    assert [r["name"] for r in rows(launcher)] == ["סביבה 2", "סביבה 1", "סביבה 0"]
    assert [r["name"] for r in workspace.load_recents()] == ["סביבה 2", "סביבה 1", "סביבה 0"]
    current = launcher.recent_list.currentItem()
    assert current.data(Qt.ItemDataRole.UserRole) == r"C:\w1"  # the same entry is still selected


def test_remove_needs_no_confirmation_and_deletes_nothing_on_disk(qtbot, launcher, tmp_path, dialogs):
    folder = remember(tmp_path, "נשארת")
    launcher.reload_recents()
    qtbot.mouseClick(launcher.recent_list.itemWidget(launcher.recent_list.item(0)).findChild(QToolButton), Qt.MouseButton.LeftButton)
    assert rows(launcher) == [] and (Path(folder) / "workspace.db").is_file() and dialogs.calls == []
    assert launcher.recent_list.isHidden() and not launcher.empty_label.isHidden()


def test_delete_key_removes_the_selected_entry(qtbot, launcher):
    for n in range(3):
        workspace.add_recent(f"סביבה {n}", rf"C:\w{n}")
    launcher.reload_recents()
    launcher.recent_list.setCurrentRow(1)
    launcher.recent_list.setFocus()
    QTest.keyClick(launcher.recent_list, Qt.Key.Key_Delete)
    assert [r["name"] for r in rows(launcher)] == ["סביבה 2", "סביבה 0"]
    assert launcher.recent_list.currentRow() == 1


def test_clear_history_asks_first(qtbot, launcher, dialogs):
    for n in range(3):
        workspace.add_recent(f"סביבה {n}", rf"C:\w{n}")
    launcher.reload_recents()
    dialogs.expect("ask", False)
    qtbot.mouseClick(launcher.clear_button, Qt.MouseButton.LeftButton)
    assert len(rows(launcher)) == 3 and len(workspace.load_recents()) == 3  # "no" keeps everything
    dialogs.expect("ask", True)
    qtbot.mouseClick(launcher.clear_button, Qt.MouseButton.LeftButton)
    assert rows(launcher) == [] and workspace.load_recents() == []
    assert not launcher.clear_button.isEnabled() and not launcher.empty_label.isHidden()
    text, kwargs = dialogs.calls[0][1][0], dialogs.calls[0][2]
    assert "התיקיות עצמן לא יימחקו" in text and kwargs.get("default_yes", False) is False


# ------------------------------------------------------------------------------------------ create


@pytest.fixture
def create_dialog(qtbot, tmp_path):
    dialog = CreateDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.folder.setText(str(tmp_path))
    return dialog


def test_create_dialog_defaults(qtbot):
    dialog = CreateDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.windowTitle() == "יצירת מנהל משימות חדש"
    assert dialog.folder.text() == str(Path.home()) and dialog.name.text() == ""
    assert dialog.problem.isHidden() and dialog.target.text() == ""
    assert dialog.folder.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert button(dialog, "יצירה").isDefault() and button(dialog, "יצירה").objectName() == "primary"
    assert dialog.name.hasFocus() or dialog.focusWidget() is dialog.name


def test_create_dialog_can_be_minimized_maximized_and_resized(create_dialog):
    flags = create_dialog.windowFlags()
    assert flags & Qt.WindowType.WindowMinMaxButtonsHint and flags & Qt.WindowType.WindowCloseButtonHint
    assert not flags & Qt.WindowType.FramelessWindowHint
    assert create_dialog.maximumWidth() > 16000 and create_dialog.maximumHeight() > 16000
    create_dialog.resize(1400, 900)
    assert create_dialog.folder.width() > 800  # the fields stretch with the window


def test_create_dialog_shows_where_the_workspace_will_be_created(create_dialog, tmp_path, type_text):
    type_text(create_dialog.name, "מחקר חדש")
    assert create_dialog.target.text() == os.path.join(str(tmp_path), "מחקר חדש")
    create_dialog.folder.setText("")
    assert create_dialog.target.text() == ""


def test_create_succeeds_and_returns_the_open_workspace(qtbot, create_dialog, tmp_path, dialogs):
    create_dialog.name.setText("מעבדה")
    qtbot.mouseClick(button(create_dialog, "יצירה"), Qt.MouseButton.LeftButton)
    created = create_dialog.created
    assert create_dialog.result() == QDialog.DialogCode.Accepted and not create_dialog.isVisible()
    assert created is not None and created.name == "מעבדה" and created.folder == tmp_path / "מעבדה"
    assert (tmp_path / "מעבדה" / "workspace.db").is_file()
    assert created.repo.list_items("status")  # a usable, configured workspace
    assert QApplication.overrideCursor() is None and dialogs.calls == []
    created.close()


def test_the_place_of_a_new_workspace_is_checked_in_a_worker_thread(create_dialog, monkeypatch):
    """Rule 3 of CLAUDE.md: questions to the file system about a chosen path never run on the GUI thread."""
    seen = []
    real = workspace.check_new_workspace

    def spy(*args):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(*args)

    monkeypatch.setattr(workspace, "check_new_workspace", spy)
    create_dialog.name.setText("בדיקת חוט")
    create_dialog.accept()
    assert seen == [False]
    create_dialog.created.close()


def test_a_new_workspace_gets_its_empty_workbook_at_once(create_dialog, tmp_path, dialogs):
    create_dialog.name.setText("עם חוברת")
    create_dialog.accept()
    created = create_dialog.created
    book = tmp_path / "עם חוברת" / "מנהל-יסט.xlsx"
    assert book.is_file() and created.workbook_path == book
    assert not (tmp_path / "עם חוברת" / "מנהל-יסט.xlsx.partial").exists()
    assert created.prefs["workbook"]["stale"] is False  # it matches the (empty) database
    sheets = excel.read_workbook(book)
    assert set(sheets) == {excel.TASKS_SHEET, excel.SUMMARY_SHEET}
    headers, rows = sheets[excel.TASKS_SHEET]
    assert headers == [header for _key, header in excel.TASK_COLUMNS] and rows == []
    assert dialogs.calls == []  # nothing to tell the user
    created.close()


def test_the_first_refresh_after_creation_is_not_a_change_from_outside(create_dialog, qtbot):
    """The signature recorded at creation lets the later refresh overwrite the file it wrote itself."""
    create_dialog.name.setText("ריענון ראשון")
    create_dialog.accept()
    created = create_dialog.created
    created.repo.add_item("subject", "נושא חדש")
    excel.refresh_workbook(created, excel.export_rows(created.repo, []))  # does not raise
    assert created.prefs["workbook"]["stale"] is False
    created.close()


def test_the_new_workbook_is_written_in_a_worker_thread(create_dialog, monkeypatch):
    """Rule 3 of CLAUDE.md: Excel file work never runs on the GUI thread."""
    seen = []
    real = excel.write_tasks_workbook

    def spy(*args):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(*args)

    monkeypatch.setattr(excel, "write_tasks_workbook", spy)
    create_dialog.name.setText("חוט לחוברת")
    create_dialog.accept()
    assert seen == [False]
    create_dialog.created.close()


def test_a_workbook_that_cannot_be_written_is_reported_and_the_workspace_still_opens(
    create_dialog, tmp_path, monkeypatch, dialogs
):
    def refuse(*_args):
        raise excel.UserError("הקובץ חסום לכתיבה")

    monkeypatch.setattr(excel, "write_tasks_workbook", refuse)
    dialogs.expect("error")
    create_dialog.name.setText("בלי חוברת")
    create_dialog.accept()
    created = create_dialog.created
    assert created is not None and create_dialog.result() == QDialog.DialogCode.Accepted
    assert (tmp_path / "בלי חוברת" / "workspace.db").is_file()
    assert not (tmp_path / "בלי חוברת" / "מנהל-יסט.xlsx").exists()
    [message] = dialogs.texts("error")
    assert "הקובץ חסום לכתיבה" in message and "רענון חוברת העבודה" in message
    assert created.prefs["workbook"]["stale"] is True  # so the stale button of the main window offers a refresh
    created.close()


def test_create_with_a_hostile_looking_name_and_an_empty_existing_folder(qtbot, create_dialog, tmp_path):
    (tmp_path / "מחקר # % & ; = + 1").mkdir()  # an existing EMPTY folder is fine
    create_dialog.name.setText("  מחקר # % & ; = + 1  ")  # surrounding spaces are trimmed
    create_dialog.accept()
    assert create_dialog.created is not None and create_dialog.created.folder == tmp_path / "מחקר # % & ; = + 1"
    create_dialog.created.close()


def test_enter_in_the_name_field_creates(qtbot, create_dialog, tmp_path, type_text):
    type_text(create_dialog.name, "בעזרת מקלדת")
    QTest.keyClick(create_dialog.name, Qt.Key.Key_Return)
    assert create_dialog.created is not None and (tmp_path / "בעזרת מקלדת" / "workspace.db").is_file()
    create_dialog.created.close()


def test_escape_cancels_and_creates_nothing(qtbot, create_dialog, tmp_path):
    create_dialog.name.setText("לא ייווצר")
    QTest.keyClick(create_dialog, Qt.Key.Key_Escape)
    assert create_dialog.result() == QDialog.DialogCode.Rejected and create_dialog.created is None
    assert not (tmp_path / "לא ייווצר").exists()


@pytest.mark.parametrize(
    ("folder", "name"), [("", "שם"), ("{tmp}", ""), ("{tmp}", "   "), ("   ", "שם")], ids=["no-folder", "no-name", "blank-name", "blank-folder"]
)
def test_create_needs_a_folder_and_a_name(create_dialog, tmp_path, dialogs, folder, name):
    create_dialog.folder.setText(folder.format(tmp=tmp_path))
    create_dialog.name.setText(name)
    create_dialog.accept()
    assert create_dialog.isVisible() and create_dialog.created is None
    assert not create_dialog.problem.isHidden() and "יש לבחור תיקיית אב ולהזין שם" in create_dialog.problem.text()
    assert dialogs.calls == [] and sorted(p.name for p in tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("א:ב", "אינו יכול להכיל"), ("שם?", "אינו יכול להכיל"), ("שם.", "אינו יכול להסתיים בנקודה"), ("CON", "שמור למערכת"),
        ("nul.txt", "שמור למערכת"),
    ],
)  # fmt: skip
def test_invalid_names_are_explained_inside_the_dialog(create_dialog, tmp_path, dialogs, name, message):
    create_dialog.name.setText(name)
    create_dialog.accept()
    assert create_dialog.isVisible() and create_dialog.created is None
    assert message in create_dialog.problem.text() and not create_dialog.problem.isHidden()
    assert dialogs.calls == [] and QApplication.overrideCursor() is None
    create_dialog.name.setText(name + "x")  # editing hides the old message
    assert create_dialog.problem.isHidden()


def test_missing_parent_folder_and_non_empty_target_are_explained(create_dialog, tmp_path):
    create_dialog.folder.setText(str(tmp_path / "אין כזו"))
    create_dialog.name.setText("שם")
    create_dialog.accept()
    assert "אינה קיימת" in create_dialog.problem.text() and create_dialog.created is None
    taken = tmp_path / "תפוסה"
    taken.mkdir()
    (taken / "קובץ.txt").write_text("x", encoding="utf-8")
    create_dialog.folder.setText(str(tmp_path))
    create_dialog.name.setText("תפוסה")
    create_dialog.accept()
    assert "כבר קיים" in create_dialog.problem.text() and create_dialog.isVisible()
    assert (taken / "קובץ.txt").read_text(encoding="utf-8") == "x"  # nothing was touched
    assert not (taken / "workspace.db").exists()


def test_the_dialog_stays_usable_after_an_error(create_dialog, tmp_path):
    create_dialog.name.setText("א:ב")
    create_dialog.accept()
    create_dialog.name.setText("תקין")
    create_dialog.accept()
    assert create_dialog.created is not None and create_dialog.result() == QDialog.DialogCode.Accepted
    create_dialog.created.close()


def test_cloud_folder_warning_defaults_to_cancel(create_dialog, tmp_path, dialogs):
    synced = tmp_path / "OneDrive - מעבדה"
    synced.mkdir()
    create_dialog.folder.setText(str(synced))
    create_dialog.name.setText("בענן")
    dialogs.expect("ask", False)
    create_dialog.accept()
    assert create_dialog.created is None and create_dialog.isVisible() and not (synced / "בענן").exists()
    text, kwargs = dialogs.calls[0][1][0], dialogs.calls[0][2]
    assert ltr(os.path.join(str(synced), "בענן")) in text and "סנכרון" in text
    assert kwargs.get("default_yes", False) is False and kwargs["yes"] == "המשך בכל זאת" and kwargs["no"] == "ביטול"
    dialogs.expect("ask", True)  # the user insists
    create_dialog.accept()
    assert create_dialog.created is not None and (synced / "בענן" / "workspace.db").is_file()
    create_dialog.created.close()


def test_no_warning_no_question(create_dialog, tmp_path, dialogs):
    create_dialog.name.setText("רגיל")
    create_dialog.accept()
    assert dialogs.calls == []
    create_dialog.created.close()


def test_browse_fills_the_folder_field(qtbot, create_dialog, tmp_path, dialogs):
    other = tmp_path / "אחרת"
    other.mkdir()
    dialogs.expect("pick_folder", str(other), None)
    qtbot.mouseClick(button(create_dialog, "עיון..."), Qt.MouseButton.LeftButton)
    assert create_dialog.folder.text() == str(other)
    assert dialogs.calls[0][1] == ("בחירת תיקיית אב", str(tmp_path))  # starts where the field points
    qtbot.mouseClick(button(create_dialog, "עיון..."), Qt.MouseButton.LeftButton)  # cancelled: unchanged
    assert create_dialog.folder.text() == str(other)
    assert dialogs.calls[1][1] == ("בחירת תיקיית אב", str(other))


def test_create_dialog_has_no_english(create_dialog, latin_leftovers):
    create_dialog._show_problem("הודעה")
    assert latin_leftovers(create_dialog) == []


def test_create_flow_through_the_launcher(qtbot, launcher, tmp_path, modal):
    def fill(dialog):
        dialog.folder.setText(str(tmp_path))
        dialog.name.setText("מעבדת כהן # 1")
        QTest.keyClick(dialog.name, Qt.Key.Key_Return)

    modal(fill)
    with open_signal(qtbot, launcher) as opened:
        qtbot.mouseClick(launcher.create_button, Qt.MouseButton.LeftButton)
    (created,) = opened.args
    try:
        assert created.folder == tmp_path / "מעבדת כהן # 1" and created.name == "מעבדת כהן # 1"
        assert workspace.load_recents()[0] == {
            "name": "מעבדת כהן # 1", "path": str(created.folder), "last_opened": workspace.load_recents()[0]["last_opened"],
        }  # fmt: skip
    finally:
        created.close()


def test_cancelled_create_dialog_opens_nothing(qtbot, launcher, tmp_path, modal):
    modal(lambda dialog: dialog.reject())
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        qtbot.mouseClick(launcher.create_button, Qt.MouseButton.LeftButton)
    assert workspace.load_recents() == [] and list(tmp_path.iterdir()) == []


# ------------------------------------------------------------------------------------------ restore from a backup


def snapshot_of(folder: Path) -> dict[str, tuple[str, int]]:
    """Every file below `folder` with its hash and modification time: what a restore must not change."""
    return {
        str(path.relative_to(folder)): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def backup(tmp_path):
    """A backup file of a workspace of three tasks (one archived); the source workspace is closed."""
    (tmp_path / "מקור").mkdir()
    source = workspace.create_workspace(str(tmp_path / "מקור"), "מעבדה")
    for title in ("ראשונה", "שנייה", "שלישית"):
        source.repo.save_task({"title": title}, [], [])
    source.repo.set_task_archived(source.repo.all_tasks(date.today())[-1].id, True)
    path = workspace.backup_now(source)
    source.close()
    return path


@pytest.fixture
def target(tmp_path):
    """The parent folder where the restored workspace is to be made."""
    folder = tmp_path / "יעד"
    folder.mkdir()
    return folder


def old_backup_file(version_1_folder: Path) -> Path:
    """A backup file of schema version 1 (a copy of the database of the frozen version-1 workspace)."""
    path = version_1_folder / "backups" / "ישן.db"
    shutil.copyfile(version_1_folder / "workspace.db", path)
    return path


def restore_flow(qtbot, launcher, dialogs, modal, path, fn=None) -> None:
    """The user clicks the tile and chooses `path`; `fn(dialog)` drives the dialog (None: the user cancels)."""
    dialogs.expect("pick_open_file", str(path))
    modal(fn or (lambda dialog: dialog.reject()))
    qtbot.mouseClick(launcher.restore_button, Qt.MouseButton.LeftButton)


def fill(parent: Path, name: str | None = None):
    def fn(dialog):
        dialog.folder.setText(str(parent))
        if name is not None:
            dialog.name.setText(name)
        dialog.accept()

    return fn


def test_the_restore_tile_is_in_the_actions_card_between_open_and_probe(launcher):
    tile = launcher.restore_button
    assert tile.text() == "שחזור מגיבוי..." and tile.objectName() == "tile" and not tile.icon().isNull()
    assert tile.parentWidget() is launcher.create_button.parentWidget()
    assert launcher.open_button.y() < tile.y() < launcher.probe_button.y()


def test_the_restore_tile_icon_follows_the_theme(launcher, light_theme):
    launcher._switch_theme()
    drawn = launcher.restore_button.icon().pixmap(24, 24).toImage()
    assert drawn == icon("restore", COLORS["accent"]).pixmap(24, 24).toImage()


def test_the_file_picker_starts_in_the_backups_folder_of_the_last_workspace_and_only_after_the_click(
    qtbot, launcher, dialogs, monkeypatch, tmp_path
):
    marker = "REMEMBERED-X7"
    path = rf"C:\{marker}\ws # %"  # remembered text: it is never looked at, not even by the picker's start
    workspace.add_recent("אחרונה", path)
    touched = []
    for name in ("stat", "lstat", "scandir", "listdir", "access", "walk"):
        original = getattr(os, name)

        def guard(*args, _original=original, _name=name, **kwargs):
            if any(marker in str(a) for a in (*args, *kwargs.values())):
                touched.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(os, name, guard)
    launcher.reload_recents()
    assert dialogs.calls == []  # nothing is asked before the click
    dialogs.expect("pick_open_file", None)
    qtbot.mouseClick(launcher.restore_button, Qt.MouseButton.LeftButton)
    assert dialogs.calls == [
        ("pick_open_file", ("בחירת קובץ גיבוי", "קובצי גיבוי (*.db)", os.path.join(path, "backups")), {})
    ]
    assert touched == []


def test_the_file_picker_has_no_start_folder_without_a_remembered_workspace(qtbot, launcher, dialogs):
    dialogs.expect("pick_open_file", None)
    qtbot.mouseClick(launcher.restore_button, Qt.MouseButton.LeftButton)
    assert dialogs.calls == [("pick_open_file", ("בחירת קובץ גיבוי", "קובצי גיבוי (*.db)", None), {})]


def test_a_cancelled_file_picker_does_nothing(qtbot, launcher, dialogs, monkeypatch, backup, tmp_path):
    monkeypatch.setattr(workspace, "read_backup", lambda path: pytest.fail("a backup was read"))
    before = snapshot_of(tmp_path)
    dialogs.expect("pick_open_file", None)
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        qtbot.mouseClick(launcher.restore_button, Qt.MouseButton.LeftButton)
    assert QApplication.activeModalWidget() is None and launcher.busy.isHidden() and launcher.content.isEnabled()
    assert workspace.load_recents() == [] and snapshot_of(tmp_path) == before and not launcher.findChildren(QDialog)


def damaged(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:4096] + b"\0" * 8192)


def foreign(path: Path) -> None:
    path.unlink()
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    conn.close()


def newer(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {db.USER_VERSION + 1}")
    conn.commit()
    conn.close()


def not_sqlite(path: Path) -> None:
    path.write_text("זה לא מסד נתונים", encoding="utf-8")


def empty(path: Path) -> None:
    path.write_bytes(b"")


@pytest.mark.parametrize(
    ("spoil", "message"),
    [
        (damaged, "פגום"),
        (foreign, "שייך לתוכנה אחרת"),
        (newer, "גרסה חדשה יותר"),
        (not_sqlite, "אינו גיבוי תקין"),
        (empty, "אינו גיבוי תקין"),
    ],
)
def test_a_file_that_is_not_a_usable_backup_is_refused_in_hebrew_and_nothing_is_changed(
    qtbot, launcher, dialogs, backup, tmp_path, spoil, message
):
    spoil(backup)
    before = snapshot_of(tmp_path)
    dialogs.expect("pick_open_file", str(backup))
    dialogs.expect("error")
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        qtbot.mouseClick(launcher.restore_button, Qt.MouseButton.LeftButton)
    (text,) = dialogs.texts("error")
    assert message in text and ltr(str(backup)) in text  # it says what is wrong and which file
    assert QApplication.activeModalWidget() is None and not launcher.findChildren(QDialog)
    assert launcher.busy.isHidden() and launcher.content.isEnabled() and workspace.load_recents() == []
    assert snapshot_of(tmp_path) == before  # not even a journal file appeared


def test_a_missing_file_is_refused_in_hebrew(qtbot, launcher, dialogs, tmp_path):
    dialogs.expect("pick_open_file", str(tmp_path / "אין.db"))
    dialogs.expect("error")
    qtbot.mouseClick(launcher.restore_button, Qt.MouseButton.LeftButton)
    assert "הקובץ לא נמצא" in dialogs.texts("error")[0] and list(tmp_path.iterdir()) == []


def test_the_backup_is_read_in_a_worker_thread(qtbot, launcher, dialogs, monkeypatch, backup, modal):
    seen = []
    real = workspace.read_backup

    def spy(path):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(path)

    monkeypatch.setattr(workspace, "read_backup", spy)
    restore_flow(qtbot, launcher, dialogs, modal, backup)  # (cancelled in the dialog)
    assert seen == [False]


def test_restore_dialog_defaults(qtbot, backup):
    dialog = RestoreDialog(workspace.read_backup(backup))
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.windowTitle() == "שחזור מגיבוי" and dialog.name.text() == "מעבדה משוחזר"
    assert dialog.folder.text() == str(Path.home()) and dialog.problem.isHidden()
    assert button(dialog, "שחזור").isDefault() and button(dialog, "שחזור").objectName() == "primary"
    assert not [b for b in dialog.findChildren(QPushButton) if b.text() == "יצירה"]
    flags = dialog.windowFlags()
    assert flags & Qt.WindowType.WindowMinMaxButtonsHint and flags & Qt.WindowType.WindowCloseButtonHint
    assert dialog.folder.layoutDirection() == Qt.LayoutDirection.LeftToRight


def labels_of(dialog) -> list[str]:
    return [w.text() for w in dialog.findChildren(QLabel)]


def test_the_dialog_says_what_the_backup_holds(qtbot, backup):
    info = workspace.read_backup(backup)
    dialog = RestoreDialog(info)
    qtbot.addWidget(dialog)
    dialog.show()
    shown = labels_of(dialog)
    assert str(backup) in shown and "מעבדה" in shown and "3 משימות, מהן 1 בארכיון" in shown
    assert f"‏{info.modified:%d/%m/%Y %H:%M}" in shown
    assert "גרסת מבנה:" not in shown  # the version is only mentioned when it is older
    note = next(t for t in shown if t.startswith("תיווצר סביבת עבודה חדשה"))
    assert "לא ישתנו" in note and "תעודכן" not in note
    assert dialog.windowTitle() == "שחזור מגיבוי"


def test_the_dialog_says_that_the_files_of_the_formats_are_not_in_the_backup(qtbot, backup):
    from dataclasses import replace

    info = workspace.read_backup(backup)
    for formats, said in ((0, False), (3, True)):
        dialog = RestoreDialog(replace(info, formats=formats))
        qtbot.addWidget(dialog)
        note = next(t for t in labels_of(dialog) if t.startswith("תיווצר סביבת עבודה חדשה"))
        assert ("אינם נשמרים בגיבוי" in note) is said
        assert not said or "תיקיית פורמטים" in note


def test_the_dialog_says_when_the_backup_is_of_an_older_version(qtbot, version_1_folder):
    dialog = RestoreDialog(workspace.read_backup(old_backup_file(version_1_folder)))
    qtbot.addWidget(dialog)
    dialog.show()
    shown = labels_of(dialog)
    assert "גרסת מבנה:" in shown and f"1 (הנוכחית: {db.USER_VERSION})" in shown
    assert "משימה אחת" in shown
    note = next(t for t in shown if t.startswith("תיווצר סביבת עבודה חדשה"))
    assert "תעודכן" in note and "backups" in note


@pytest.mark.parametrize("name", ["<b>מודגש</b> & #1", "", "שורה\nשנייה"])
def test_the_name_in_the_backup_is_shown_as_typed(qtbot, backup, name):
    conn = sqlite3.connect(backup)
    conn.execute("UPDATE setting SET value = ? WHERE key = 'workspace_name'", (name,))
    conn.commit()
    conn.close()
    dialog = RestoreDialog(workspace.read_backup(backup))
    qtbot.addWidget(dialog)
    dialog.show()
    shown = labels_of(dialog)
    assert (" ".join(name.split()) or "ללא שם") in shown  # as plain text, on one line
    assert dialog.name.text()  # the proposed name is never empty


def test_restore_dialog_has_no_english_and_fits_a_small_window(qtbot, backup, latin_leftovers):
    dialog = RestoreDialog(workspace.read_backup(backup))
    qtbot.addWidget(dialog)
    dialog.show()
    dialog._show_problem("הודעה")
    assert latin_leftovers(dialog) == []
    assert dialog.sizeHint().width() <= 800 and dialog.sizeHint().height() <= 560
    dialog.resize(1400, 900)
    assert dialog.folder.width() > 800  # the fields stretch with the window


def test_restoring_makes_a_new_workspace_and_opens_it(qtbot, launcher, dialogs, backup, target, tmp_path, modal):
    before = snapshot_of(tmp_path)
    seen = {}

    def look_then_fill(dialog):
        seen.update(type=type(dialog), parent=dialog.parent(), modal=dialog.isModal(), name=dialog.name.text())
        fill(target)(dialog)

    with open_signal(qtbot, launcher) as opened:
        restore_flow(qtbot, launcher, dialogs, modal, backup, look_then_fill)
    (restored,) = opened.args
    try:
        assert seen == {"type": RestoreDialog, "parent": launcher, "modal": True, "name": "מעבדה משוחזר"}
        assert restored.folder == target / "מעבדה משוחזר" and restored.name == "מעבדה משוחזר"
        assert len(restored.repo.all_tasks(date.today())) == 3
        assert (restored.folder / "workspace.db").is_file() and (restored.folder / "backups").is_dir()
        assert not list(restored.folder.glob("*.xlsx")) and not list(restored.folder.glob("*.creating"))
        assert restored.upgrade_copy is None and QApplication.overrideCursor() is None
        assert workspace.load_recents()[0]["path"] == str(restored.folder)
        assert workspace.load_recents()[0]["name"] == "מעבדה משוחזר"
        assert [name for name, _, _ in dialogs.calls] == ["pick_open_file"]  # nothing else was asked or said
        assert {k: v for k, v in snapshot_of(tmp_path).items() if not k.startswith("יעד")} == before  # the original
    finally:
        restored.close()
    assert target.iterdir() and [p.name for p in target.iterdir()] == ["מעבדה משוחזר"]


def test_the_restored_workspace_can_have_the_name_the_user_typed(qtbot, launcher, dialogs, backup, target, modal):
    with open_signal(qtbot, launcher) as opened:
        restore_flow(qtbot, launcher, dialogs, modal, backup, fill(target, "עותק # 2 של המעבדה"))
    (restored,) = opened.args
    try:
        assert restored.folder == target / "עותק # 2 של המעבדה" and restored.name == "עותק # 2 של המעבדה"
    finally:
        restored.close()


def test_the_dialog_is_not_kept_by_the_launcher_after_it_closes(qtbot, launcher, dialogs, backup, target, modal):
    restore_flow(qtbot, launcher, dialogs, modal, backup)  # cancelled
    qtbot.waitUntil(lambda: not launcher.findChildren(QDialog), timeout=3000)
    with open_signal(qtbot, launcher) as opened:
        restore_flow(qtbot, launcher, dialogs, modal, backup, fill(target))
    qtbot.waitUntil(lambda: not launcher.findChildren(QDialog), timeout=3000)
    opened.args[0].close()


def test_a_cancelled_restore_dialog_creates_and_opens_nothing(qtbot, launcher, dialogs, backup, target, tmp_path, modal):
    before = snapshot_of(tmp_path)
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        restore_flow(qtbot, launcher, dialogs, modal, backup)
    assert workspace.load_recents() == [] and list(target.iterdir()) == [] and snapshot_of(tmp_path) == before


def test_an_older_backup_is_upgraded_in_the_new_workspace_and_the_user_is_told(
    qtbot, launcher, dialogs, version_1_folder, target, modal
):
    backup_file = old_backup_file(version_1_folder)
    before = snapshot_of(version_1_folder)
    dialogs.expect("say")
    with open_signal(qtbot, launcher) as opened:
        restore_flow(qtbot, launcher, dialogs, modal, backup_file, fill(target, "משוחזרת"))
    (restored,) = opened.args
    try:
        (text,) = dialogs.texts("say")
        assert "עודכנה" in text and restored.upgrade_copy.name in text and restored.upgrade_copy.is_file()
        assert restored.upgrade_copy.parent == restored.folder / "backups"  # the copy is in the NEW workspace
        assert restored.conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
        assert snapshot_of(version_1_folder) == before  # the old workspace and its backup are untouched
    finally:
        restored.close()


def test_problems_are_shown_in_the_dialog_which_stays_open(qtbot, launcher, dialogs, backup, target, modal):
    (target / "תפוסה").mkdir()
    (target / "תפוסה" / "קובץ.txt").write_text("x", encoding="utf-8")
    states = []

    def drive_dialog(dialog):
        for folder, name in ((str(target), ""), (str(target / "אין"), "א"), (str(target), "א:ב"), (str(target), "תפוסה")):
            dialog.folder.setText(folder)
            dialog.name.setText(name)
            dialog.accept()
            states.append((dialog.isVisible(), dialog.problem.isHidden(), dialog.problem.text()))
        dialog.name.setText("תקין")
        dialog.accept()

    with open_signal(qtbot, launcher) as opened:
        restore_flow(qtbot, launcher, dialogs, modal, backup, drive_dialog)
    try:
        assert all(visible and not hidden and text for visible, hidden, text in states) and len(states) == 4
        assert len({text for *_, text in states}) == 4  # each problem has its own explanation
        assert opened.args[0].folder == target / "תקין" and [p.name for p in target.iterdir()] == ["תפוסה", "תקין"]
    finally:
        opened.args[0].close()


def test_a_restore_that_fails_is_shown_in_the_dialog_and_nothing_is_opened(
    qtbot, launcher, dialogs, backup, target, modal, monkeypatch
):
    def fail(path, checked):
        raise UserError("העותק שנוצר אינו זהה לגיבוי")

    monkeypatch.setattr(workspace, "restore_backup", fail)
    shown = []
    opened_calls = []
    monkeypatch.setattr(workspace, "open_restored", lambda checked: opened_calls.append(checked))

    def drive_dialog(dialog):
        fill(target)(dialog)
        shown.append((dialog.isVisible(), dialog.problem.text()))
        dialog.reject()

    with qtbot.assertNotEmitted(launcher.workspace_opened):
        restore_flow(qtbot, launcher, dialogs, modal, backup, drive_dialog)
    assert shown == [(True, "העותק שנוצר אינו זהה לגיבוי")] and opened_calls == []
    assert workspace.load_recents() == [] and launcher.content.isEnabled() and QApplication.overrideCursor() is None


def test_the_copy_runs_in_a_worker_thread_and_the_database_is_opened_on_the_gui_thread(
    qtbot, launcher, dialogs, backup, target, modal, monkeypatch
):
    seen = {}
    for name in ("check_new_workspace", "restore_backup", "open_restored"):
        real = getattr(workspace, name)

        def spy(*args, _real=real, _name=name):
            seen[_name] = threading.current_thread() is threading.main_thread()
            return _real(*args)

        monkeypatch.setattr(workspace, name, spy)
    with open_signal(qtbot, launcher) as opened:
        restore_flow(qtbot, launcher, dialogs, modal, backup, fill(target))
    opened.args[0].close()
    # the file work is off the GUI thread; the sqlite connection is made (and used) on it
    assert seen == {"check_new_workspace": False, "restore_backup": False, "open_restored": True}


def test_a_cloud_folder_warning_defaults_to_cancel_when_restoring(
    qtbot, launcher, dialogs, backup, tmp_path, modal
):
    synced = tmp_path / "OneDrive - מעבדה"
    synced.mkdir()
    dialogs.expect("ask", False, True)

    def twice(dialog):
        dialog.folder.setText(str(synced))
        dialog.accept()  # asked, answered "cancel"
        assert dialog.isVisible() and list(synced.iterdir()) == [] and dialog.result() != QDialog.DialogCode.Accepted
        dialog.accept()  # asked again, the user insists

    with open_signal(qtbot, launcher) as opened:
        restore_flow(qtbot, launcher, dialogs, modal, backup, twice)
    try:
        text, kwargs = dialogs.calls[1][1][0], dialogs.calls[1][2]
        assert "סנכרון" in text and ltr(str(synced / "מעבדה משוחזר")) in text
        assert kwargs.get("default_yes", False) is False and kwargs["no"] == "ביטול"
        assert opened.args[0].folder == synced / "מעבדה משוחזר"
    finally:
        opened.args[0].close()


# ------------------------------------------------------------------------------------------ probe


def test_the_probe_tile_opens_the_probe_dialog_and_does_nothing_before_the_click(qtbot, launcher, modal, dialogs, monkeypatch):
    from manager_ist.ui.probe_dialog import ProbeDialog

    monkeypatch.setattr(widgets, "run_in_worker", lambda *a, **k: pytest.fail("a worker was started"))
    seen = []

    def look(dialog):
        seen.append((type(dialog), dialog.parent(), dialog.windowTitle(), dialog.isModal()))
        dialog.reject()

    modal(look)
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        qtbot.mouseClick(launcher.probe_button, Qt.MouseButton.LeftButton)
    assert seen == [(ProbeDialog, launcher, "בדיקת תיקייה משותפת", True)]  # opening it runs and writes nothing
    assert dialogs.calls == [] and workspace.load_recents() == []
    assert launcher.isVisible() and launcher.content.isEnabled() and launcher.busy.isHidden()


def test_a_closed_probe_dialog_is_not_kept_by_the_launcher(qtbot, launcher, modal):
    from manager_ist.ui.probe_dialog import ProbeDialog

    modal(lambda dialog: dialog.reject())
    qtbot.mouseClick(launcher.probe_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not launcher.findChildren(ProbeDialog), timeout=3000)  # deleteLater runs at the next turn


# ------------------------------------------------------------------------------------------ open


def open_via_button(qtbot, window, dialogs, path: str) -> None:
    dialogs.expect("pick_folder", path)
    qtbot.mouseClick(window.open_button, Qt.MouseButton.LeftButton)


def test_open_existing_checks_in_a_worker_then_opens(qtbot, launcher, tmp_path, dialogs, monkeypatch):
    folder = make_workspace(tmp_path, "מחקר # % & ; = + קיים")
    check = GatedCheck(monkeypatch)
    release = check.hold(folder)
    open_via_button(qtbot, launcher, dialogs, folder)
    qtbot.waitUntil(lambda: bool(check.threads))
    assert check.threads[0] is not threading.main_thread()  # the slow part is off the GUI thread
    assert not launcher.busy.isHidden() and not launcher.content.isEnabled()  # busy state
    assert "בודק את התיקייה..." in [w.text() for w in launcher.busy.findChildren(QLabel)]
    assert launcher.busy.findChild(QPushButton).text() == "ביטול"
    with open_signal(qtbot, launcher) as opened:
        release.set()
    (opened_ws,) = opened.args
    try:
        assert str(opened_ws.folder) == folder and opened_ws.name == "מחקר # % & ; = + קיים"
        assert launcher.busy.isHidden() and launcher.content.isEnabled()
        assert workspace.load_recents()[0]["path"] == folder
        assert dialogs.calls[0][1][0] == "בחירת תיקיית סביבת עבודה"
    finally:
        opened_ws.close()


def test_opening_an_older_workspace_tells_the_user_that_it_was_updated(qtbot, launcher, version_1_folder, dialogs):
    dialogs.expect("say")  # any other message box would fail the test: a current workspace shows no notice
    with open_signal(qtbot, launcher) as opened:
        open_via_button(qtbot, launcher, dialogs, str(version_1_folder))
    (opened_ws,) = opened.args
    try:
        (text,) = dialogs.texts("say")
        assert "עודכנה" in text and "backups" in text and "גרסאות ישנות" in text
        assert opened_ws.upgrade_copy.name in text and opened_ws.upgrade_copy.is_file()  # it names the copy
        assert opened_ws.conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
    finally:
        opened_ws.close()


def test_picker_cancelled_does_nothing(qtbot, launcher, dialogs, monkeypatch):
    check = GatedCheck(monkeypatch)
    dialogs.expect("pick_folder", None)
    qtbot.mouseClick(launcher.open_button, Qt.MouseButton.LeftButton)
    assert check.paths == [] and launcher.busy.isHidden() and launcher.content.isEnabled()


def test_enter_on_a_recent_entry_opens_it(qtbot, launcher, tmp_path, monkeypatch):
    first, second = remember(tmp_path, "ראשונה"), remember(tmp_path, "שנייה")
    launcher.reload_recents()
    assert launcher.recent_list.currentItem().data(Qt.ItemDataRole.UserRole) == second  # newest first
    launcher.recent_list.setFocus()
    QTest.keyClick(launcher.recent_list, Qt.Key.Key_Down)
    with open_signal(qtbot, launcher) as opened:
        QTest.keyClick(launcher.recent_list, Qt.Key.Key_Return)
    assert str(opened.args[0].folder) == first
    assert [r["path"] for r in workspace.load_recents()] == [first, second]  # the opened one moves to the top
    opened.args[0].close()


def test_double_click_on_a_recent_entry_opens_it(qtbot, launcher, tmp_path):
    folder = remember(tmp_path, "בלחיצה כפולה")
    launcher.reload_recents()
    row = launcher.recent_list.itemWidget(launcher.recent_list.item(0))  # what the user really points at
    path_label = next(w for w in row.findChildren(QLabel) if isinstance(w, LtrLabel))
    point = path_label.mapTo(row, path_label.rect().center())  # on the path text: it must not swallow the click
    qtbot.mouseClick(row, Qt.MouseButton.LeftButton, pos=point)  # (QTest ignores a double click that comes first)
    with open_signal(qtbot, launcher) as opened:
        qtbot.mouseDClick(row, Qt.MouseButton.LeftButton, pos=point)
    assert str(opened.args[0].folder) == folder
    opened.args[0].close()


def test_a_single_click_only_selects(qtbot, launcher, tmp_path, monkeypatch):
    remember(tmp_path, "א")
    remember(tmp_path, "ב")
    launcher.reload_recents()
    check = GatedCheck(monkeypatch)
    row = launcher.recent_list.itemWidget(launcher.recent_list.item(1))
    path_label = next(w for w in row.findChildren(QLabel) if isinstance(w, LtrLabel))
    qtbot.mouseClick(row, Qt.MouseButton.LeftButton, pos=path_label.mapTo(row, path_label.rect().center()))
    qtbot.wait(100)
    assert launcher.recent_list.currentRow() == 1 and check.paths == []


def test_cancel_ignores_a_late_result(qtbot, launcher, tmp_path, dialogs, monkeypatch):
    folder = make_workspace(tmp_path, "תתבטל")
    check = GatedCheck(monkeypatch)
    release = check.hold(folder)
    opened_calls = []
    real_open = workspace.open_workspace
    monkeypatch.setattr(workspace, "open_workspace", lambda f: (opened_calls.append(f), real_open(f))[1])
    open_via_button(qtbot, launcher, dialogs, folder)
    qtbot.waitUntil(lambda: bool(check.threads))
    qtbot.mouseClick(launcher.busy.findChild(QPushButton), Qt.MouseButton.LeftButton)  # cancel
    assert launcher.busy.isHidden() and launcher.content.isEnabled()
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        release.set()
        qtbot.waitUntil(lambda: widgets._mailbox.jobs == {}, timeout=5000)
        qtbot.wait(100)
    assert opened_calls == [] and workspace.load_recents() == [] and dialogs.calls == [("pick_folder", ("בחירת תיקיית סביבת עבודה",), {})]
    assert launcher.busy.isHidden() and launcher.content.isEnabled()


def test_escape_cancels_the_check_but_does_nothing_otherwise(qtbot, launcher, tmp_path, dialogs, monkeypatch):
    QTest.keyClick(launcher, Qt.Key.Key_Escape)
    assert launcher.isVisible() and launcher.busy.isHidden()  # Esc never closes the launcher
    folder = make_workspace(tmp_path, "משהו")
    check = GatedCheck(monkeypatch)
    release = check.hold(folder)
    open_via_button(qtbot, launcher, dialogs, folder)
    qtbot.waitUntil(lambda: bool(check.threads))
    QTest.keyClick(launcher, Qt.Key.Key_Escape)
    assert launcher.busy.isHidden() and launcher.content.isEnabled()
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        release.set()
        qtbot.waitUntil(lambda: widgets._mailbox.jobs == {}, timeout=5000)
        qtbot.wait(100)


def test_a_new_open_after_cancel_is_not_confused_with_the_old_one(qtbot, launcher, tmp_path, dialogs, monkeypatch):
    slow, quick = make_workspace(tmp_path, "איטית"), make_workspace(tmp_path, "מהירה")
    check = GatedCheck(monkeypatch)
    release = check.hold(slow)
    open_via_button(qtbot, launcher, dialogs, slow)
    qtbot.waitUntil(lambda: bool(check.threads))
    launcher.cancel_check()
    with open_signal(qtbot, launcher) as opened:
        open_via_button(qtbot, launcher, dialogs, quick)
    (second,) = opened.args
    assert str(second.folder) == quick
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        release.set()  # the abandoned check finishes now
        qtbot.waitUntil(lambda: widgets._mailbox.jobs == {}, timeout=5000)
        qtbot.wait(100)
    second.close()


def test_cancel_without_a_running_check_changes_nothing(launcher):
    launcher.cancel_check()
    assert launcher.busy.isHidden() and launcher.content.isEnabled()


@pytest.fixture
def broken(tmp_path):
    """Folders that are not usable workspaces, each with the message the user must see."""

    def folder(name: str) -> Path:
        path = tmp_path / name
        path.mkdir()
        return path

    def header(path: Path, application_id: int, user_version: int) -> None:
        conn = sqlite3.connect(path / "workspace.db")
        conn.execute(f"PRAGMA application_id = {application_id}")
        conn.execute(f"PRAGMA user_version = {user_version}")
        conn.execute("CREATE TABLE t (x)")
        conn.commit()
        conn.close()

    empty = folder("ריקה")
    garbage = folder("פגומה")
    (garbage / "workspace.db").write_bytes(b"this is not a database" * 100)
    newer = folder("חדשה")
    header(newer, db.APPLICATION_ID, db.USER_VERSION + 1)
    foreign = folder("זרה")
    header(foreign, 12345, 1)
    return {
        "missing": (str(tmp_path / "לא קיימת"), "התיקייה לא נמצאה"),
        "not a workspace": (str(empty), "אינה סביבת עבודה של"),
        "not sqlite": (str(garbage), "אינו תקין"),
        "newer version": (str(newer), "גרסה חדשה יותר"),
        "other program": (str(foreign), "שייך לתוכנה אחרת"),
    }


@pytest.mark.parametrize("case", ["missing", "not a workspace", "not sqlite", "newer version", "other program"])
def test_unusable_folders_get_a_clear_message_and_stay_in_the_recents(qtbot, launcher, dialogs, broken, case):
    path, message = broken[case]
    workspace.add_recent("שמורה", path)
    launcher.reload_recents()
    dialogs.expect("error")
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        QTest.keyClick(launcher.recent_list, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    assert message in dialogs.texts("error")[0]
    assert launcher.busy.isHidden() and launcher.content.isEnabled()  # the window is usable again
    assert [r["path"] for r in rows(launcher)] == [path]  # still remembered, so the user can fix the folder
    assert [r["path"] for r in workspace.load_recents()] == [path]


def test_nothing_is_created_or_changed_in_a_folder_that_is_not_a_workspace(qtbot, launcher, dialogs, broken):
    path, _ = broken["not a workspace"]
    before = sorted(os.listdir(path))
    dialogs.expect("error")
    open_via_button(qtbot, launcher, dialogs, path)
    qtbot.waitUntil(lambda: bool(dialogs.calls) and len(dialogs.calls) > 1, timeout=5000)
    assert sorted(os.listdir(path)) == before == []


def test_restricted_and_disconnected_folders_have_their_own_messages(qtbot, launcher, dialogs, monkeypatch, tmp_path):
    folder = make_workspace(tmp_path, "מוגנת")
    for failure, message in ((PermissionError(5, "denied"), "אין הרשאה"), (OSError(53, "no network"), "הכונן אינו זמין")):
        monkeypatch.setattr(db, "read_header", lambda path, failure=failure: (_ for _ in ()).throw(failure))
        dialogs.expect("pick_folder", folder)
        dialogs.expect("error")
        qtbot.mouseClick(launcher.open_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: len(dialogs.texts("error")) >= 1, timeout=5000)
        assert message in dialogs.texts("error")[-1]
        assert launcher.busy.isHidden() and launcher.content.isEnabled()
        dialogs.calls.clear()


def test_a_damaged_database_is_reported(qtbot, launcher, dialogs, monkeypatch, tmp_path):
    folder = make_workspace(tmp_path, "פגומה בפנים")
    monkeypatch.setattr(db, "is_intact", lambda path: False)
    dialogs.expect("error")
    open_via_button(qtbot, launcher, dialogs, folder)
    qtbot.waitUntil(lambda: bool(dialogs.texts("error")), timeout=5000)
    assert "פגום" in dialogs.texts("error")[0] and "backups" in dialogs.texts("error")[0]


def test_an_unexpected_failure_shows_a_hebrew_message_with_technical_details(qtbot, launcher, dialogs, monkeypatch, tmp_path):
    def boom(folder):
        raise RuntimeError("שגיאה פנימית")

    monkeypatch.setattr(workspace, "check_workspace", boom)
    dialogs.expect("error")
    open_via_button(qtbot, launcher, dialogs, str(tmp_path))
    qtbot.waitUntil(lambda: bool(dialogs.texts("error")), timeout=5000)
    assert dialogs.texts("error")[0] == "לא ניתן לפתוח את סביבת העבודה שנבחרה"
    assert "RuntimeError" in dialogs.calls[-1][2]["details"] and launcher.content.isEnabled()


def test_a_database_that_fails_after_the_check_is_reported_in_hebrew(qtbot, launcher, dialogs, tmp_path):
    """The header and quick_check are fine but the schema is damaged: no exception may leave the slot."""
    folder = make_workspace(tmp_path, "פגום מבפנים")
    conn = sqlite3.connect(Path(folder) / "workspace.db")
    conn.execute("DROP TABLE setting")
    conn.commit()
    conn.close()
    dialogs.expect("error")
    with qtbot.capture_exceptions() as exceptions, qtbot.assertNotEmitted(launcher.workspace_opened):
        open_via_button(qtbot, launcher, dialogs, folder)
        qtbot.waitUntil(lambda: bool(dialogs.texts("error")), timeout=5000)
    assert exceptions == [] and dialogs.texts("error") == ["לא ניתן לפתוח את סביבת העבודה שנבחרה"]
    assert "no such table" in dialogs.calls[-1][2]["details"]
    assert launcher.busy.isHidden() and launcher.content.isEnabled() and workspace.load_recents() == []


def test_a_folder_that_changes_after_the_check_is_reported_not_crashed(qtbot, launcher, dialogs, monkeypatch, tmp_path):
    folder = make_workspace(tmp_path, "משתנה")
    monkeypatch.setattr(workspace, "open_workspace", lambda f: (_ for _ in ()).throw(UserError("מסד הנתונים נעול")))
    dialogs.expect("error")
    with qtbot.assertNotEmitted(launcher.workspace_opened):
        open_via_button(qtbot, launcher, dialogs, folder)
        qtbot.waitUntil(lambda: bool(dialogs.texts("error")), timeout=5000)
    assert dialogs.texts("error") == ["מסד הנתונים נעול"] and launcher.content.isEnabled()
    assert workspace.load_recents() == []


def test_cloud_folder_warning_before_opening_defaults_to_cancel(qtbot, launcher, dialogs, monkeypatch, tmp_path):
    synced = tmp_path / "Dropbox"
    synced.mkdir()
    folder = make_workspace(synced, "בענן")
    check = GatedCheck(monkeypatch)
    dialogs.expect("ask", False)
    open_via_button(qtbot, launcher, dialogs, folder)
    qtbot.wait(100)
    assert check.paths == [] and launcher.busy.isHidden() and launcher.content.isEnabled()  # nothing was started
    text, kwargs = dialogs.calls[1][1][0], dialogs.calls[1][2]
    assert ltr(folder) in text and "סנכרון" in text and kwargs.get("default_yes", False) is False
    dialogs.expect("ask", True)
    with open_signal(qtbot, launcher) as opened:
        open_via_button(qtbot, launcher, dialogs, folder)
    assert str(opened.args[0].folder) == folder and check.paths[0] == folder
    opened.args[0].close()


def test_network_path_warning_comes_before_any_check(qtbot, launcher, dialogs, monkeypatch):
    check = GatedCheck(monkeypatch)
    dialogs.expect("ask", False)
    open_via_button(qtbot, launcher, dialogs, r"\\server\share\ws")
    qtbot.wait(50)
    assert check.paths == [] and "שיתוף רשת" in dialogs.texts("ask")[0]
