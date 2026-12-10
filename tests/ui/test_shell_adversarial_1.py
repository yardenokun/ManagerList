"""Adversarial tests (lens 1: behaviour and robustness) for the application shell: AppContext, shared widgets,
launcher and main.py. They drive the screens like a hurried, hostile user: failing disks, odd names, repeated
clicks, stale data, very long text.

Every real modal box is driven through the `modal` watchdog fixture; everything else uses the recorders of the
autouse `dialogs` fixture, so none of these tests can hang the run.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import types
from datetime import date
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDateEdit, QDialog, QLabel

import main as main_module
from researchmanager import workspace
from researchmanager.repo import UserError
from researchmanager.ui import context as context_module
from researchmanager.ui import widgets
from researchmanager.ui.context import AppContext
from researchmanager.ui.launcher import CreateDialog, LauncherWindow
from researchmanager.ui.widgets import LtrLabel, NullableDateEdit, SearchBox, ltr

# The real helpers: the autouse `dialogs` fixture replaces the module attributes during every test.
real_say, real_error, real_choose = widgets.say, widgets.error, widgets.choose
real_pick_save_file = widgets.pick_save_file


@pytest.fixture
def launcher(qtbot):
    window = LauncherWindow()
    qtbot.addWidget(window)
    window.show()
    return window


def make_workspace(parent: Path, name: str) -> str:
    created = workspace.create_workspace(str(parent), name)
    created.close()
    return str(created.folder)


def write_recents(entries: list[dict]) -> None:
    path = workspace.app_data_dir() / "app_settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"recents": entries}, ensure_ascii=False), encoding="utf-8")


def drawn_like_plain_text(label: QLabel, text: str) -> bool:
    """True when `label` takes as much room as the same text in a QLabel that never reads markup."""
    plain = QLabel()
    plain.setTextFormat(Qt.TextFormat.PlainText)
    plain.setFont(label.font())
    plain.setText(text)
    return QLabel.sizeHint(label) == plain.sizeHint()


# ------------------------------------------------------------------------------------------ app.py


def test_theme_resources_load_from_an_install_folder_with_odd_characters(qapp, monkeypatch, tmp_path):
    """The packaged folder may live under spaces, Hebrew, # % & ' in its path: the stylesheet's image urls (drop-down
    and spin-box arrows) must still resolve."""
    import shutil

    from PySide6.QtWidgets import QComboBox

    from researchmanager.ui import app as app_module

    def render():
        box = QComboBox()
        box.addItem("x")
        box.resize(160, 32)
        box.show()
        qapp.processEvents()
        image = box.grab().toImage()
        box.close()
        return image

    reference = render()
    root = tmp_path / "תיקייה # % & ' x"
    shutil.copytree(app_module.resource_path(""), root / "researchmanager" / "resources")
    monkeypatch.setattr(sys, "_MEIPASS", str(root), raising=False)
    try:
        qapp.setStyleSheet(app_module.stylesheet())
        assert render() == reference
    finally:
        monkeypatch.undo()
        qapp.setStyleSheet(app_module.stylesheet())


def test_configuring_the_application_twice_keeps_one_gc_timer(qapp):
    from PySide6.QtCore import QTimer

    from researchmanager.ui.app import configure_application

    def timers() -> int:
        return len([t for t in qapp.findChildren(QTimer) if t.interval() == 2000])

    before = timers()
    configure_application(qapp)
    assert timers() == before == 1
    assert qapp.layoutDirection() == Qt.LayoutDirection.RightToLeft


# ------------------------------------------------------------------------------------------ AppContext


def test_a_workbook_flag_that_cannot_be_saved_does_not_make_a_committed_write_fail(ws, monkeypatch, qtbot):
    """workspace.json is not authoritative (Workspace.__init__ ignores a failed save). When it cannot be written
    (antivirus or cloud-sync lock) a repository write that was already committed must not raise, and the pages
    must still be told about the change."""
    ws.prefs["workbook"]["stale"] = False  # as after a workbook refresh
    ctx = AppContext(ws)
    try:

        def refuse() -> None:
            raise UserError("לא ניתן לשמור את העדפות סביבת העבודה")

        monkeypatch.setattr(ws, "save_prefs", refuse)
        with qtbot.waitSignal(ctx.data_changed, timeout=2000):
            ws.repo.add_item("branch", "סניף חדש")  # must not raise
        assert [b["name"] for b in ws.repo.list_items("branch")] == ["סניף חדש"]
    finally:
        ctx.repo.on_change = None
        ctx.deleteLater()


def test_a_task_saved_while_the_workbook_flag_cannot_be_written_closes_the_dialog(ctx, monkeypatch):
    """The task dialog treats a UserError from save_task as "not saved" and stays open: after the task WAS
    committed the user would press save again and get a duplicate."""
    from researchmanager.ui.task_dialog import TaskDialog

    ctx.workspace.prefs["workbook"]["stale"] = False
    monkeypatch.setattr(ctx.workspace, "save_prefs", lambda: (_ for _ in ()).throw(UserError("לא ניתן לשמור")))
    dialog = TaskDialog(ctx, None)
    dialog.title.setText("משימה חדשה")
    dialog._save(add_another=False)
    assert len(ctx.repo.all_tasks(date.today())) == 1
    assert dialog.result() == QDialog.DialogCode.Accepted, dialog.message.text()
    dialog.deleteLater()


def test_cached_rows_follow_the_real_date_when_the_midnight_timer_never_fires(ctx, monkeypatch):
    """A laptop that sleeps through midnight (or a changed system clock) delivers no timer event: today() moves on
    but tasks() must not keep deadline states computed for yesterday."""

    class FakeDate(date):
        current = date(2026, 12, 10)

        @classmethod
        def today(cls):
            return cls.current

    monkeypatch.setattr(context_module, "date", FakeDate)
    ctx.repo.save_task({"title": "משימה", "current_due": "2026-12-11"}, [], [])
    assert ctx.tasks()[0].deadline == "soon"
    FakeDate.current = date(2026, 12, 13)
    assert ctx.today() == date(2026, 12, 13)
    assert ctx.tasks()[0].deadline == "overdue"


def test_set_today_none_goes_back_to_the_real_date(ctx):
    ctx.set_today(date(2001, 1, 1))
    assert ctx.today() == date(2001, 1, 1)
    ctx.set_today(None)
    assert ctx.today() == date.today()


def test_500_tasks_are_listed_filtered_and_refreshed_quickly(ctx, qtbot):
    for i in range(500):
        ctx.repo.save_task({"title": f"משימה ת{i} שׁלום ךםןףץ"}, [], [])
    qtbot.wait(50)
    assert len(ctx.tasks()) == 500
    ctx.filters.set(text="שלום")  # niqqud and final letters are ignored by the search
    assert len(ctx.filtered()) == 500
    for text in ("1", "12", "123", "", "משימה ת5"):
        ctx.filters.set(text=text)
        ctx.filtered()
    ctx.filters.set(text="ת499")
    assert [t.title.split()[1] for t in ctx.filtered()] == ["ת499"]


def test_a_slot_that_writes_inside_data_changed_does_not_loop_forever(ctx, qtbot):
    """Pages sometimes write while redrawing: one write gives one more data_changed, not an endless storm."""
    seen = []

    def on_changed() -> None:
        seen.append(1)
        if len(seen) == 1:
            ctx.repo.set_setting("urgent_limit", "9")

    ctx.data_changed.connect(on_changed)
    ctx.repo.set_setting("urgent_limit", "8")
    qtbot.wait(300)
    assert len(seen) == 2


# ------------------------------------------------------------------------------------------ widgets: text


def test_ltr_label_clear_really_clears_the_value(qtbot):
    label = LtrLabel(r"C:\x\y")
    qtbot.addWidget(label)
    label.clear()
    assert label.text() == ""
    assert QLabel.text(label) == ""


def test_ltr_label_shows_a_value_literally_not_as_html(qtbot):
    """A value such as a<b>x</b> must be drawn as given (QLabel's automatic format would swallow the tags)."""
    text = "a<b>bold</b>&c"
    label = LtrLabel(text)
    qtbot.addWidget(label)
    label.show()
    assert drawn_like_plain_text(label, text)


def test_ltr_label_with_marks_newlines_and_a_huge_value_survives(qtbot):
    value = "\u200f\u200e\u202b" + "א" * 5000 + "\n" + "C:\\" + "x" * 5000 + ltr("y")
    label = LtrLabel(value)
    qtbot.addWidget(label)
    label.resize(300, 24)
    label.show()
    label.resize(120, 24)
    assert label.text() == value
    assert label.width() <= 300


# ------------------------------------------------------------------------------------------ widgets: dates


@pytest.mark.xfail(
    strict=False,
    reason="spec gap: a wheel turn over an unfocused empty date field puts today's date in it (Qt default)",
)
def test_date_field_ignores_the_mouse_wheel_when_it_is_not_focused(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    field.show()
    edit = field.findChild(QDateEdit)
    assert field.date_iso() is None
    event = QWheelEvent(
        QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
    )  # fmt: skip
    QApplication.sendEvent(edit, event)
    assert field.date_iso() is None


def test_date_field_garbage_values_empty_it_without_raising(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    for value in ("", "   ", "0000-00-00", "2026-02-30", "32/13/2026", "abc", "2026-12-10; DROP"):
        field.set_date_iso("2026-12-10")
        field.set_date_iso(value)
        assert field.date_iso() is None, value
    field.set_date_iso("2024-02-29")
    assert field.date_iso() == "2024-02-29"
    field.set_date_iso("10.12.2026")
    assert field.date_iso() == "2026-12-10"


def test_date_field_edge_keys_never_crash_and_leave_a_valid_value(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    field.show()
    field.setFocus()
    for key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace, Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp,
                Qt.Key.Key_PageDown, Qt.Key.Key_Escape, Qt.Key.Key_Home, Qt.Key.Key_End):  # fmt: skip
        QTest.keyClick(field.focusProxy(), key)
    assert field.date_iso() is None or len(field.date_iso()) == 10


# ------------------------------------------------------------------------------------------ widgets: search


def test_search_box_enter_then_waiting_gives_exactly_one_signal(qtbot):
    box = SearchBox()
    qtbot.addWidget(box)
    seen = []
    box.text_changed.connect(seen.append)
    box.show()
    for char in "abc":
        QTest.keyClick(box, char)
    QTest.keyClick(box, Qt.Key.Key_Return)
    qtbot.wait(450)
    assert seen == ["abc"]


def test_search_box_100_rapid_changes_give_one_signal_with_the_last_text(qtbot):
    box = SearchBox()
    qtbot.addWidget(box)
    seen = []
    box.text_changed.connect(seen.append)
    for i in range(100):
        box.setText(f"ש{i}")
    qtbot.wait(450)
    assert seen == ["ש99"]


def test_search_box_deleted_while_the_timer_runs_is_harmless(qtbot):
    box = SearchBox()
    seen = []
    box.text_changed.connect(seen.append)
    box.setText("x")
    box.deleteLater()
    qtbot.wait(400)
    assert seen == []


# ------------------------------------------------------------------------------------------ pickers


def test_pick_save_file_adds_the_extension_to_a_name_with_dots(monkeypatch):
    """"דוח 10.12" has no .xlsx extension (Windows would call ".12" its extension): the filter's is added."""
    monkeypatch.setattr(
        widgets.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (r"C:/x/דוח 10.12", ""))
    )
    assert real_pick_save_file(None, "t", "Excel (*.xlsx)", "a.xlsx").endswith("10.12.xlsx")


# ------------------------------------------------------------------------------------------ workers


def test_a_callback_that_raises_does_not_break_the_next_job(qtbot):
    results = []
    with qtbot.capture_exceptions() as exceptions:

        def boom(_value) -> None:
            raise ValueError("callback failed")

        widgets.run_in_worker(lambda: 1, on_done=boom, on_error=results.append)
        qtbot.wait(200)
    assert len(exceptions) == 1
    widgets.run_in_worker(lambda: 2, on_done=results.append, on_error=results.append)
    qtbot.waitUntil(lambda: results == [2], timeout=3000)


def test_500_jobs_each_get_exactly_one_answer(qtbot):
    answers = []
    for i in range(500):
        widgets.run_in_worker(lambda i=i: i * 2, on_done=answers.append, on_error=answers.append)
    qtbot.waitUntil(lambda: len(answers) == 500, timeout=20000)
    assert sorted(answers) == [i * 2 for i in range(500)]
    assert widgets._mailbox.jobs == {}


def test_open_folder_with_no_parent_still_reports_the_timeout(qtbot, monkeypatch, dialogs):
    dialogs.expect("error")
    release = threading.Event()
    monkeypatch.setattr(widgets, "FOLDER_TIMEOUT_MS", 80)
    monkeypatch.setattr(widgets, "_folder_status", lambda path: (release.wait(3), "ok")[1])
    widgets.open_folder_in_explorer(None, r"C:\x")
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=3000)
    release.set()
    qtbot.wait(200)
    assert len(dialogs.calls) == 1


@pytest.mark.parametrize(
    "path", ["", "   ", "a\x00b", "C:\\" + "x" * 400, "\u2066C:\\x\u2069", "%USERPROFILE%", "\\\\no-such-server\\s"]
)
def test_open_folder_hostile_paths_give_a_message_never_a_crash(qtbot, monkeypatch, dialogs, path):
    dialogs.expect("error")
    opened = []
    monkeypatch.setattr(widgets.os, "startfile", lambda p: opened.append(p), raising=False)
    widgets.open_folder_in_explorer(None, path)
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=25000)
    assert opened == []
    assert "Traceback" not in dialogs.calls[0][1][0]


# ------------------------------------------------------------------------------------------ message boxes


def test_a_very_long_message_keeps_the_buttons_reachable(modal):
    """A long error text must not make the box taller than the screen (buttons off-screen, unreachable by mouse)."""
    seen = {}

    def inspect(box) -> None:
        screen = box.screen().availableGeometry()
        ok = next(b for b in box.buttons() if b.text() == "סגירה")
        seen.update(
            box_height=box.height(),
            screen_height=screen.height(),
            button_bottom=ok.mapToGlobal(ok.rect().bottomLeft()).y(),
            screen_bottom=screen.bottom(),
        )
        ok.click()

    modal(inspect)
    real_error(None, "\n".join(f"שורה {i}: ערך לא תקין" for i in range(400)))
    assert seen["box_height"] <= seen["screen_height"], seen
    assert seen["button_bottom"] <= seen["screen_bottom"], seen


def test_message_boxes_show_marks_and_markup_literally(modal):
    seen = {}

    def inspect(box) -> None:
        seen["text"] = box.text()
        box.buttons()[0].click()

    modal(inspect)
    text = "\u200f<i>x</i> \u202b& \u2066C:\\a\u2069\n" + "ב" * 3000
    real_say(None, text)
    assert seen["text"] == text


def test_choose_pressed_twice_returns_once(modal):
    def inspect(box) -> None:
        button = next(b for b in box.buttons() if b.text() == "השלם הכול")
        button.click()
        button.click()  # a hurried double click on a dialog that is already closing

    modal(inspect)
    assert real_choose(None, "שאלה", ["השלם הכול", "השאר", "ביטול"]) == 0


# ------------------------------------------------------------------------------------------ launcher: recents


def test_hostile_recents_render_without_crash_and_stay_text(launcher):
    write_recents(
        [
            {"name": "ש" * 3000, "path": "C:\\" + "d" * 3000, "last_opened": ""},
            {"name": "\u200f\u200e\u202b\u2066x\u2069", "path": "\u202eC:\\evil\u202c", "last_opened": ""},
            {"name": "a\nb", "path": "C:\\a\nb", "last_opened": ""},
            {"name": "", "path": "", "last_opened": ""},
            {"name": "<b>bold</b> & <script>", "path": "C:\\x", "last_opened": ""},
        ]
    )
    launcher.reload_recents()
    assert launcher.recent_list.count() == 5
    heights = [launcher.recent_list.item(i).sizeHint().height() for i in range(5)]
    assert max(heights) < 200, heights  # a hostile name never makes one row swallow the list
    launcher.resize(1100, 700)
    assert launcher.width() == 1100


def test_a_workspace_name_with_markup_is_listed_as_typed(launcher):
    """The remembered name comes from the workspace database; <b>x</b> in it must not turn into bold text."""
    name = "<b>x</b> & <i>y</i>"
    write_recents([{"name": name, "path": r"C:\a", "last_opened": ""}])
    launcher.reload_recents()
    row = launcher.recent_list.itemWidget(launcher.recent_list.item(0))
    label = next(w for w in row.findChildren(QLabel) if not isinstance(w, LtrLabel) and w.text() != "לא נבדק")
    assert label.text() == name
    assert drawn_like_plain_text(label, name)


def test_keys_on_an_empty_launcher_do_nothing(qtbot, launcher):
    launcher.recent_list.setFocus()
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Delete, Qt.Key.Key_Escape, Qt.Key.Key_Down):
        QTest.keyClick(launcher, key)
        QTest.keyClick(launcher.recent_list, key)
    assert launcher.recent_list.count() == 0 and launcher.empty_label.isVisible()
    assert launcher.content.isEnabled() and launcher.busy.isHidden()


def test_deleting_every_entry_with_the_keyboard_ends_in_the_empty_state(qtbot, launcher, tmp_path):
    for i in range(3):
        workspace.add_recent(f"w{i}", str(tmp_path / f"w{i}"))
    launcher.reload_recents()
    launcher.recent_list.setCurrentRow(1)
    launcher.recent_list.setFocus()
    QTest.keyClick(launcher.recent_list, Qt.Key.Key_Delete)
    assert launcher.recent_list.count() == 2
    assert launcher.recent_list.currentRow() in (0, 1)  # a neighbour stays selected
    for _ in range(4):  # the last presses find nothing left and must not raise
        QTest.keyClick(launcher.recent_list, Qt.Key.Key_Delete)
    assert launcher.recent_list.count() == 0 and launcher.empty_label.isVisible()
    assert workspace.load_recents() == []


def test_recents_file_with_wrong_types_is_survived(launcher):
    path = workspace.app_data_dir() / "app_settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    for text in (
        '{"recents": "x"}',
        '{"recents": [1, null, {"name": 3, "path": []}]}',
        "[]",
        "",
        "\ufeff{}",
        '{"recents": {}}',
    ):
        path.write_text(text, encoding="utf-8")
        launcher.reload_recents()
        assert launcher.recent_list.count() == 0 and launcher.empty_label.isVisible()


# ------------------------------------------------------------------------------------------ launcher: opening


def test_activating_a_recent_twice_quickly_opens_it_once(qtbot, launcher, tmp_path):
    folder = make_workspace(tmp_path, "מעבדה")
    workspace.add_recent("מעבדה", folder)
    launcher.reload_recents()
    opened = []
    launcher.workspace_opened.connect(opened.append)
    item = launcher.recent_list.item(0)
    launcher.recent_list.itemActivated.emit(item)
    launcher.recent_list.itemActivated.emit(item)  # double click followed by Enter
    qtbot.waitUntil(lambda: len(opened) >= 1, timeout=5000)
    qtbot.wait(400)
    assert len(opened) == 1
    opened[0].close()


def test_a_database_that_fails_after_the_check_gives_a_hebrew_message_not_a_crash(
    qtbot, launcher, tmp_path, dialogs
):
    """check_workspace passes (header and quick_check are fine) but the schema is damaged: opening must end in a
    clear message and an idle launcher, not in an exception out of the slot (the generic crash box)."""
    folder = make_workspace(tmp_path, "פגום")
    conn = sqlite3.connect(Path(folder) / "workspace.db")
    conn.execute("DROP TABLE setting")
    conn.commit()
    conn.close()
    dialogs.expect("error")
    opened = []
    launcher.workspace_opened.connect(opened.append)
    with qtbot.capture_exceptions() as exceptions:
        launcher._open_folder(folder)
        qtbot.waitUntil(lambda: bool(dialogs.calls) or bool(opened) or bool(exceptions), timeout=5000)
        qtbot.wait(200)
    assert exceptions == [], exceptions
    assert opened == []
    assert "Traceback" not in dialogs.calls[0][1][0] and "sqlite" not in dialogs.calls[0][1][0].lower()
    assert launcher.content.isEnabled() and launcher.busy.isHidden()


def test_a_recent_that_is_a_file_or_blank_gets_a_clear_message(qtbot, launcher, tmp_path, dialogs):
    some_file = tmp_path / "a.txt"
    some_file.write_text("x", encoding="utf-8")
    for path in (str(some_file), "C:\\no\\such\\folder\\\u2066x"):
        dialogs.expect("error")
        write_recents([{"name": "n", "path": path, "last_opened": ""}])
        launcher.reload_recents()
        before = len(dialogs.calls)
        launcher.recent_list.itemActivated.emit(launcher.recent_list.item(0))
        qtbot.waitUntil(lambda: len(dialogs.calls) > before, timeout=5000)
        assert launcher.content.isEnabled()
        assert "Traceback" not in dialogs.calls[-1][1][0]
    assert not any(c[0] == "ask" for c in dialogs.calls)


def test_escape_while_busy_then_opening_again_still_works(qtbot, launcher, tmp_path, monkeypatch):
    folder = make_workspace(tmp_path, "ש")
    gate = threading.Event()
    real = workspace.check_workspace

    def slow(path):
        gate.wait(5)
        return real(path)

    monkeypatch.setattr(workspace, "check_workspace", slow)
    opened = []
    launcher.workspace_opened.connect(opened.append)
    launcher._open_folder(folder)
    assert launcher.busy.isVisible() and not launcher.content.isEnabled()
    QTest.keyClick(launcher, Qt.Key.Key_Escape)
    assert launcher.content.isEnabled()
    monkeypatch.setattr(workspace, "check_workspace", real)
    launcher._open_folder(folder)
    gate.set()
    qtbot.waitUntil(lambda: len(opened) == 1, timeout=5000)
    qtbot.wait(300)
    assert len(opened) == 1
    opened[0].close()


def test_closing_the_launcher_while_checking_drops_the_result(qtbot, tmp_path, monkeypatch):
    folder = make_workspace(tmp_path, "ש")
    gate = threading.Event()
    real = workspace.check_workspace
    monkeypatch.setattr(workspace, "check_workspace", lambda p: (gate.wait(5), real(p))[1])
    window = LauncherWindow()
    opened = []
    window.workspace_opened.connect(opened.append)
    window.show()
    window._open_folder(folder)
    window.deleteLater()
    qtbot.waitUntil(lambda: not shiboken6.isValid(window), timeout=3000)
    gate.set()
    qtbot.wait(400)
    assert opened == []


# ------------------------------------------------------------------------------------------ launcher: create


def test_create_dialog_has_minimize_maximize_and_close_buttons(qtbot):
    """DESIGN section 7 (user requirement): every dialog has the standard title-bar buttons and can be resized."""
    dialog = CreateDialog()
    qtbot.addWidget(dialog)
    flags = dialog.windowFlags()
    for hint in (
        Qt.WindowType.WindowMinMaxButtonsHint,
        Qt.WindowType.WindowCloseButtonHint,
        Qt.WindowType.WindowTitleHint,
        Qt.WindowType.WindowSystemMenuHint,
    ):
        assert flags & hint, hint
    assert not flags & Qt.WindowType.FramelessWindowHint
    assert dialog.maximumWidth() > 16000 and dialog.maximumHeight() > 16000  # freely resizable


def test_launcher_window_has_minimize_maximize_and_close_buttons(launcher):
    flags = launcher.windowFlags()
    assert flags & Qt.WindowType.WindowMinMaxButtonsHint and flags & Qt.WindowType.WindowCloseButtonHint
    assert not flags & Qt.WindowType.FramelessWindowHint
    launcher.resize(1920, 1080)
    assert launcher.width() == 1920


def test_names_with_direction_marks_create_a_workspace_that_opens_again(qtbot, tmp_path):
    for name in ("ניסוי\u200f", "\u200eLab \u05d0", "\u2067מעבדה\u2069"):
        dialog = CreateDialog()
        qtbot.addWidget(dialog)
        dialog.folder.setText(str(tmp_path))
        dialog.name.setText(name)
        dialog.accept()
        assert dialog.created is not None, name
        shown_name, folder = dialog.created.name, str(dialog.created.folder)
        dialog.created.close()
        workspace.check_workspace(folder)  # it is a normal workspace again
        assert shown_name == name.strip()


def test_create_dialog_accept_twice_creates_once(qtbot, tmp_path):
    dialog = CreateDialog()
    qtbot.addWidget(dialog)
    dialog.folder.setText(str(tmp_path))
    dialog.name.setText("פעמיים")
    dialog.accept()
    first = dialog.created
    assert first is not None
    dialog.accept()  # a second Enter while the dialog is closing
    assert dialog.created is first
    first.close()


def test_create_dialog_enter_on_empty_fields_shows_the_problem_and_stays_open(qtbot):
    dialog = CreateDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.folder.clear()
    QTest.keyClick(dialog.name, Qt.Key.Key_Return)
    assert dialog.isVisible() and dialog.problem.isVisible() and dialog.created is None
    QTest.keyClick(dialog.name, Qt.Key.Key_Escape)
    assert not dialog.isVisible()


def test_create_in_the_launcher_remembers_the_new_workspace(qtbot, launcher, tmp_path, modal):
    opened = []
    launcher.workspace_opened.connect(opened.append)

    def fill(dialog) -> None:
        dialog.folder.setText(str(tmp_path))
        dialog.name.setText("חדש")
        dialog.accept()

    modal(fill)
    launcher.create_workspace()
    assert len(opened) == 1
    assert workspace.load_recents()[0]["name"] == "חדש"
    opened[0].close()


# ------------------------------------------------------------------------------------------ main.py


def test_an_error_while_the_error_box_is_open_does_not_pile_up_dialogs(monkeypatch):
    """A slot that fails again and again (a paint event, a timer) must not stack error boxes without end: each box
    runs its own event loop, which triggers the same failure again."""
    depth = {"now": 0, "max": 0}

    def fake_error(parent, text, details=None):
        depth["now"] += 1
        depth["max"] = max(depth["max"], depth["now"])
        if depth["now"] < 20:
            try:
                raise RuntimeError("again")
            except RuntimeError:
                main_module.show_unexpected_error(*sys.exc_info())  # what sys.excepthook does in the box's loop
        depth["now"] -= 1

    monkeypatch.setattr(widgets, "error", fake_error)
    try:
        raise RuntimeError("first")
    except RuntimeError:
        main_module.show_unexpected_error(*sys.exc_info())
    assert depth["max"] <= 1, depth


def test_self_test_out_without_a_file_name_does_not_crash(monkeypatch):
    import importlib.machinery

    fake = types.ModuleType("researchmanager.selftest")
    fake.run = lambda out: 0
    fake.__spec__ = importlib.machinery.ModuleSpec("researchmanager.selftest", None)
    monkeypatch.setitem(sys.modules, "researchmanager.selftest", fake)
    monkeypatch.setattr(sys, "argv", ["main.py", "--self-test", "--self-test-out"])
    assert isinstance(main_module.main(), int)


def test_a_failing_main_window_leaves_the_launcher_and_closes_the_workspace(qtbot, ws, monkeypatch):
    """If the main window cannot be built the workspace must not stay open behind the launcher."""
    import researchmanager.ui.main_window as mw

    class Broken:
        def __init__(self, ctx):
            raise RuntimeError("cannot build the pages")

    monkeypatch.setattr(mw, "MainWindow", Broken)
    launcher = LauncherWindow()
    qtbot.addWidget(launcher)
    launcher.show()
    with pytest.raises(RuntimeError):
        main_module.open_main_window(launcher, ws)
    assert launcher.isVisible()
    with pytest.raises(sqlite3.ProgrammingError):
        ws.conn.execute("SELECT 1")  # closed: nothing is left open behind the launcher


# ------------------------------------------------------------------------------------------ dates outside 1900..2200


def test_opening_and_saving_a_task_never_loses_a_far_date(ctx):
    """Spreadsheets often use 31/12/9999 (or a year before 1900) as "no real deadline". The database accepts such a
    date, so the date field must show it and give it back: a save without any change must not null it."""
    from researchmanager.ui.task_dialog import TaskDialog

    task_id = ctx.repo.save_task({"title": "משימה", "current_due": "9999-12-31"}, [], [])
    assert ctx.repo.get_task(task_id)["current_due"] == "9999-12-31"
    dialog = TaskDialog(ctx, task_id)
    dialog._save(add_another=False)
    assert ctx.repo.get_task(task_id)["current_due"] == "9999-12-31"
    dialog.deleteLater()
