"""The shared-folder probe dialog: choices and validation, the run in a worker thread, stop and close, the report.

`probe.run` is replaced by a fast fake (it belongs to another module and writes to real folders); everything the dialog
does around it is real: widgets, worker thread, queue and timer.
"""

from __future__ import annotations

import builtins
import os
import re
import threading
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from manager_ist import probe, workspace
from manager_ist.ui import probe_dialog, widgets
from manager_ist.ui.probe_dialog import ProbeDialog
from manager_ist.ui.widgets import LtrLineEdit, ltr

SENTENCE = "הבדיקה כותבת קבצי בדיקה קטנים בתיקייה שבחרת."
REPORT = "דוח בדיקה\nשורה שנייה עם נתיב ⁦\\\\server\\share⁩\nשורה אחרונה"


class FakeRun:
    """Stands in for probe.run: records how it was called and from which thread, reports progress lines and returns
    a Hebrew report. `gates` (a list of events) holds the next runs until the test releases them."""

    def __init__(self, monkeypatch):
        self.calls: list[dict] = []
        self.threads: list[threading.Thread] = []
        self.reports = [REPORT]
        self.lines = ["כותב קובץ 1", "כותב קובץ 2"]
        self.gates: list[threading.Event] = []
        self.stopped: list[bool] = []  # per finished run: was the cancel event set when it was released
        self.failure: Exception | None = None
        monkeypatch.setattr(probe, "run", self)

    def hold(self) -> threading.Event:
        gate = threading.Event()
        self.gates.append(gate)
        return gate

    def __call__(self, folder, scratch="", suites=(1,), *, role="start", seconds=120, progress=None, cancel=None):
        self.calls.append(
            {"folder": folder, "scratch": scratch, "suites": suites, "role": role, "seconds": seconds,
             "progress": progress, "cancel": cancel}
        )  # fmt: skip
        self.threads.append(threading.current_thread())
        gate = self.gates.pop(0) if self.gates else None
        for line in self.lines:
            progress(line)
        if gate is not None:
            assert gate.wait(10), "the test never released the run"
        self.stopped.append(cancel.is_set())
        if self.failure is not None:
            raise self.failure
        return self.reports.pop(0) if len(self.reports) > 1 else self.reports[0]


@pytest.fixture
def fake(monkeypatch) -> FakeRun:
    return FakeRun(monkeypatch)


@pytest.fixture
def dialog(qtbot, fake):
    window = ProbeDialog()
    qtbot.addWidget(window)
    window.show()
    return window


def button(root, text: str) -> QPushButton:
    return next(b for b in root.findChildren(QPushButton) if b.text() == text)


def finish(qtbot, window: ProbeDialog) -> None:
    """Waits until the run is over (the inputs are usable again)."""
    qtbot.waitUntil(window.run_button.isEnabled, timeout=5000)


def run_suite_1(qtbot, window: ProbeDialog, folder: str = r"\\server\share\board") -> None:
    window.folder.setText(folder)
    button(window, "הרצה").click()
    finish(qtbot, window)


def release_and_drain(qtbot, gate: threading.Event) -> None:
    """Lets a held run return and waits until its result has been delivered (and dropped or shown)."""
    gate.set()
    qtbot.waitUntil(lambda: widgets._mailbox.jobs == {}, timeout=5000)
    qtbot.wait(50)


# ------------------------------------------------------------------------------------------ look and defaults


def test_the_dialog_explains_what_it_writes_and_what_it_does_not_touch(dialog):
    intro = next(w for w in dialog.findChildren(QLabel) if SENTENCE in w.text())
    assert intro.wordWrap() and intro.text().startswith(SENTENCE)
    assert "אינה משנה ואינה מוחקת קבצים קיימים" in intro.text()
    assert "קריאות הקבצים הרגילות" in intro.text() and "הגדרות השיתוף" in intro.text() and "אינטרנט" in intro.text()
    assert "לשמור" in intro.text() and "דוח" in intro.text()


def test_default_state(dialog):
    assert dialog.windowTitle() == "בדיקת תיקייה משותפת"
    assert dialog.checks[1].isChecked() and dialog.checks[1].isEnabled()
    for n in (2, 3, 4):
        assert not dialog.checks[n].isChecked() and not dialog.checks[n].isEnabled()
    assert [dialog.checks[n].text() for n in (1, 2, 3, 4)] == [f"בדיקה {n}: {name}" for n, name in probe.SUITE_NAMES.items()]
    assert dialog.folder.text() == "" and dialog.scratch.text() == ""
    assert dialog.problem.isHidden() and dialog.busy.isHidden()
    assert button(dialog, "הרצה").objectName() == "primary" and button(dialog, "הרצה").isEnabled()
    assert not button(dialog, "עצירה").isEnabled()
    assert not button(dialog, "שמירת הדוח...").isEnabled() and not button(dialog, "העתקה ללוח").isEnabled()
    assert button(dialog, "סגירה").isEnabled()
    assert dialog.report.isReadOnly() and dialog.report.toPlainText() == "" and dialog.report.placeholderText()
    assert (dialog.seconds.minimum(), dialog.seconds.maximum(), dialog.seconds.value()) == (10, 3600, 120)
    assert dialog.seconds.suffix() == " שניות"
    assert [(dialog.role.itemText(i), dialog.role.itemData(i)) for i in range(2)] == [
        ("מתחיל (מחשב 1)", "start"), ("עונה (מחשב 2)", "answer"),
    ]  # fmt: skip
    assert not dialog.role.isEnabled() and not dialog.seconds.isEnabled()  # their suites are not ticked


def test_enter_in_a_path_field_never_starts_a_run(qtbot, dialog, fake):
    """No button is the dialog's default, so Enter in a path field never starts writing files."""
    dialog.folder.setText(r"\\server\share\board")
    dialog.scratch.setText(r"D:\ניסוי")
    for edit in (dialog.folder, dialog.scratch):
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QTest.keyClick(edit, key)
    assert dialog.busy.isHidden() and dialog.run_button.isEnabled() and dialog.status.text() == ""
    qtbot.wait(100)  # a worker that had been started would have called probe.run by now
    assert fake.calls == []
    assert not any(b.isDefault() or b.autoDefault() for b in dialog.findChildren(QPushButton))


def test_each_suite_says_what_it_writes_and_how_long_it_takes(dialog):
    texts = [w.text() for w in dialog.findChildren(QLabel) if w.objectName() == "muted" and w.text()]
    assert len(texts) == 4
    assert any("_probe" in t and "כמה שניות" in t for t in texts)
    assert any("_probe" in t and "מנסה למחוק" in t and "מוקשחת" in t and "מנהל מערכת" in t for t in texts)  # not "cleans up"
    assert any("2,000" in t and "דקה" in t for t in texts)
    assert any("שני מחשבים" in t and "כמתחיל" in t and "כעונה" in t and "10 דקות" in t for t in texts)
    assert any("בכל שנייה" in t and "כבל הרשת" in t and "אחרי דקה" in t for t in texts)


def test_the_two_path_fields_are_left_to_right_and_labelled(dialog):
    labels = {w.text() for w in dialog.findChildren(QLabel)}
    assert "תיקיית הלוח (בדיקת הרשאות):" in labels
    assert "תיקיית ניסוי עם הרשאת שינוי מלאה (לבדיקות 2-4; הבדיקה מנקה אחריה):" in labels
    for edit in (dialog.folder, dialog.scratch):
        assert isinstance(edit, LtrLineEdit) and edit.layoutDirection() == Qt.LayoutDirection.LeftToRight
        assert edit.accessibleName()
    assert len([b for b in dialog.findChildren(QPushButton) if b.text() == "עיון..."]) == 2


def test_the_dialog_is_hebrew_right_to_left(dialog, latin_leftovers):
    assert dialog.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert dialog.report.layoutDirection() == Qt.LayoutDirection.RightToLeft
    dialog.problem.setText("הודעה")
    # "Windows" is a product name, like Excel in the other dialogs
    assert [t for t in latin_leftovers(dialog) if re.search("[A-Za-z]", t.replace("Windows", ""))] == []


def test_window_buttons_minimum_size_and_resizing(dialog, qapp):
    flags = dialog.windowFlags()
    for flag in (
        Qt.WindowType.Window, Qt.WindowType.WindowTitleHint, Qt.WindowType.WindowSystemMenuHint,
        Qt.WindowType.WindowMinMaxButtonsHint, Qt.WindowType.WindowCloseButtonHint,
    ):  # fmt: skip
        assert flags & flag
    assert not flags & Qt.WindowType.FramelessWindowHint
    assert dialog.minimumWidth() >= 760 and dialog.minimumHeight() >= 600
    assert dialog.maximumWidth() > 16000 and dialog.maximumHeight() > 16000
    for size in ((1366, 768), (1100, 700), (1920, 1080)):
        dialog.resize(*size)
        qapp.processEvents()
        assert (dialog.width(), dialog.height()) == size
    assert dialog.folder.width() > 800  # the fields stretch with the window
    dialog.tabs.setCurrentWidget(dialog.report_page)
    qapp.processEvents()
    assert dialog.report.height() > 600 and dialog.report.width() > 1000  # and so does the report


def test_nothing_is_cut_off_at_the_smallest_size(dialog, qapp):
    """The options may scroll in a small window; the tabs, the buttons and the status line stay in view."""
    dialog.resize(dialog.minimumSize())
    qapp.processEvents()
    assert (dialog.width(), dialog.height()) == (dialog.minimumWidth(), dialog.minimumHeight())
    for page in (dialog.tabs.widget(0), dialog.report_page):
        dialog.tabs.setCurrentWidget(page)
        qapp.processEvents()
        for widget in (dialog.tabs, dialog.run_button, dialog.stop_button, dialog.status, button(dialog, "סגירה")):
            box = widget.rect().translated(widget.mapTo(dialog, widget.rect().topLeft()))
            assert dialog.rect().contains(box), widget.objectName() or type(widget).__name__
    assert dialog.report.height() > 200  # the report is never squeezed into a few lines


def test_there_is_a_settings_tab_and_a_report_tab(dialog):
    assert [dialog.tabs.tabText(i) for i in range(2)] == ["הגדרות", "דוח"]
    assert dialog.tabs.currentIndex() == 0 and dialog.tabs.widget(1) is dialog.report_page
    assert dialog.save_button.parentWidget() is dialog.report_page  # the report's own buttons


def test_the_report_starts_at_the_right_edge(qtbot, dialog, qapp):
    """A Hebrew report is right-aligned, not flush left (the default of a text box under right-to-left)."""
    dialog.report.setPlainText("שלום")
    dialog.tabs.setCurrentWidget(dialog.report_page)
    qapp.processEvents()
    image = dialog.report.viewport().grab().toImage()
    background = image.pixelColor(image.width() // 2, image.height() - 2)
    ink = [x for x in range(image.width()) for y in range(30) if image.pixelColor(x, y) != background]
    assert ink and min(ink) > image.width() * 0.8


# ------------------------------------------------------------------------------------------ choices


def test_typing_a_network_path_works_and_names_the_trial_folder(dialog, type_text):
    typed = r"\\fileserver\team\ניסוי"
    type_text(dialog.scratch, typed)
    assert dialog.scratch.text() == typed
    for n in (2, 3, 4):
        assert dialog.checks[n].isEnabled() and not dialog.checks[n].isChecked()  # enabled, never ticked for the user


def test_the_heavy_suites_follow_the_trial_folder(dialog):
    dialog.scratch.setText(r"D:\ניסוי")
    dialog.checks[3].setChecked(True)
    dialog.checks[4].setChecked(True)
    assert dialog.role.isEnabled() and dialog.seconds.isEnabled()
    dialog.checks[3].setChecked(False)
    assert not dialog.role.isEnabled() and dialog.seconds.isEnabled()
    dialog.scratch.setText("   ")  # blank counts as empty: the suites are switched off again
    for n in (2, 3, 4):
        assert not dialog.checks[n].isChecked() and not dialog.checks[n].isEnabled()
    assert not dialog.seconds.isEnabled()
    assert dialog.checks[1].isChecked()


def test_browse_fills_the_field_and_starts_where_it_points(qtbot, dialog, dialogs):
    dialogs.expect("pick_folder", r"\\server\share\board", None, r"E:\ניסוי")
    qtbot.mouseClick(dialog.folder_browse, Qt.MouseButton.LeftButton)
    assert dialog.folder.text() == r"\\server\share\board"
    qtbot.mouseClick(dialog.folder_browse, Qt.MouseButton.LeftButton)  # cancelled: unchanged
    assert dialog.folder.text() == r"\\server\share\board"
    qtbot.mouseClick(dialog.scratch_browse, Qt.MouseButton.LeftButton)
    assert dialog.scratch.text() == r"E:\ניסוי" and dialog.checks[2].isEnabled()
    assert [args for _name, args, _kw in dialogs.calls] == [
        ("בחירת תיקיית הלוח", None),
        ("בחירת תיקיית הלוח", r"\\server\share\board"),
        ("בחירת תיקיית ניסוי", None),
    ]  # the start folder is the field's text, or nothing


# ------------------------------------------------------------------------------------------ validation


def test_nothing_ticked_is_refused_inside_the_dialog(dialog, fake, dialogs):
    dialog.checks[1].setChecked(False)
    button(dialog, "הרצה").click()
    assert not dialog.problem.isHidden() and "לפחות בדיקה אחת" in dialog.problem.text()
    assert dialog.problem.objectName() == "error"
    assert fake.calls == [] and dialogs.calls == [] and dialog.run_button.isEnabled()
    dialog.checks[1].setChecked(True)  # a change hides the old message
    assert dialog.problem.isHidden()


@pytest.mark.parametrize("typed", ["", "   ", '""'])
def test_suite_1_needs_the_board_folder(dialog, fake, dialogs, typed):
    dialog.folder.setText(typed)
    button(dialog, "הרצה").click()
    assert "תיקיית הלוח" in dialog.problem.text() and not dialog.problem.isHidden()
    assert fake.calls == [] and dialogs.calls == [] and dialog.busy.isHidden()
    dialog.folder.setText(r"C:\x")
    assert dialog.problem.isHidden()


@pytest.mark.parametrize(
    ("folder", "scratch"),
    [
        (r"\\server\share\board", r"\\server\share\board"),
        (r"\\SERVER\Share\Board", r"\\server\share\board\\"),
        (r"C:\data\board", "C:/data/Board/"),
        (r"C:\data\board", r"C:\data\x\..\board"),
        (r"C:\data\board", r'  "C:\data\board"  '),
    ],
)
def test_the_trial_folder_must_differ_from_the_board_folder(dialog, fake, dialogs, folder, scratch):
    dialog.scratch.setText(scratch)
    dialog.folder.setText(folder)
    dialog.checks[2].setChecked(True)
    button(dialog, "הרצה").click()
    assert "שונה מתיקיית הלוח" in dialog.problem.text() and not dialog.problem.isHidden()
    assert fake.calls == [] and dialogs.calls == []  # not even the confirmation question
    assert dialog.run_button.isEnabled() and dialog.busy.isHidden()


def test_the_same_text_in_both_fields_is_harmless_when_only_suite_1_runs(qtbot, dialog, fake):
    dialog.scratch.setText(r"C:\same")
    run_suite_1(qtbot, dialog, r"C:\same")
    assert fake.calls[0]["suites"] == (1,) and dialog.problem.isHidden()


def test_the_validation_never_asks_the_file_system_and_nothing_is_remembered(dialog, fake, monkeypatch, app_data):
    marker = "PROBE-X7"
    touched = []

    def guard(owner, name):
        original = getattr(owner, name)

        def wrapper(*args, **kwargs):
            if any(marker in str(a) for a in (*args, *kwargs.values())):
                touched.append((name, args))
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper, raising=False)

    for name in ("stat", "lstat", "scandir", "listdir", "access", "walk", "startfile", "mkdir"):
        guard(os, name)
    for name in ("exists", "isdir", "isfile", "islink", "lexists", "realpath", "getsize", "samefile"):
        guard(os.path, name)
    for name in ("stat", "exists", "is_dir", "is_file", "resolve", "iterdir", "open", "glob", "mkdir"):
        guard(Path, name)
    guard(builtins, "open")
    board, trial = rf"\\{marker}\share\board", rf"Z:\{marker}\trial"
    dialog.folder.setText(board)
    dialog.scratch.setText(board)
    dialog.checks[2].setChecked(True)
    button(dialog, "הרצה").click()  # refused: the same folder
    dialog.scratch.setText(trial)
    dialog.checks[2].setChecked(False)
    dialog.checks[1].setChecked(False)
    button(dialog, "הרצה").click()  # refused: no suite
    dialog.checks[1].setChecked(True)
    dialog.folder.setText("")
    button(dialog, "הרצה").click()  # refused: no board folder
    assert touched == [] and fake.calls == []
    assert workspace.load_recents() == [] and list(app_data.iterdir()) == []


# ------------------------------------------------------------------------------------------ confirmation


@pytest.mark.parametrize("suites", [(2,), (3,), (4,), (1, 2), (2, 3, 4)])
def test_a_heavy_suite_asks_once_and_cancel_runs_nothing(dialog, fake, dialogs, suites):
    trial = r"\\server\share\ניסוי"
    dialog.folder.setText(r"\\server\share\board")
    dialog.scratch.setText(trial)
    for n in (1, 2, 3, 4):
        dialog.checks[n].setChecked(n in suites)
    dialogs.expect("ask", False)
    button(dialog, "הרצה").click()
    (text,) = dialogs.texts("ask")
    kwargs = dialogs.calls[0][2]
    assert ltr(trial) in text and "קבצים קטנים רבים" in text and "ימחקו" in text
    assert kwargs["yes"] == "הרצה" and kwargs["no"] == "ביטול" and kwargs.get("default_yes", False) is False
    assert fake.calls == [] and dialog.run_button.isEnabled() and dialog.busy.isHidden()


@pytest.mark.parametrize("suites", [(2,), (3,), (4,), (1, 2), (2, 3, 4)])
def test_confirming_runs_those_suites_with_both_folders(qtbot, dialog, fake, dialogs, suites):
    dialog.folder.setText(r"\\server\share\board")
    dialog.scratch.setText(r'"\\server\share\ניסוי"')  # as pasted from "copy as path"
    for n in (1, 2, 3, 4):
        dialog.checks[n].setChecked(n in suites)
    dialog.role.setCurrentIndex(1)
    dialog.seconds.setValue(45)
    dialogs.expect("ask", True)
    button(dialog, "הרצה").click()
    finish(qtbot, dialog)
    (call,) = fake.calls
    assert (call["folder"], call["scratch"], call["suites"]) == (r"\\server\share\board", r"\\server\share\ניסוי", suites)
    assert (call["role"], call["seconds"]) == ("answer", 45)
    assert len(dialogs.texts("ask")) == 1


def test_suite_1_alone_asks_nothing(qtbot, dialog, fake, dialogs):
    run_suite_1(qtbot, dialog)
    assert dialogs.calls == [] and len(fake.calls) == 1


# ------------------------------------------------------------------------------------------ a run


def test_a_run_goes_to_a_worker_thread_and_shows_the_report(qtbot, dialog, fake, dialogs):
    run_suite_1(qtbot, dialog, r'  \\server\share\board  ')
    (call,) = fake.calls
    assert (call["folder"], call["scratch"], call["suites"]) == (r"\\server\share\board", "", (1,))
    assert (call["role"], call["seconds"]) == ("start", 120)
    assert callable(call["progress"]) and isinstance(call["cancel"], threading.Event) and not call["cancel"].is_set()
    assert fake.threads[0] is not threading.main_thread()  # rule 3: the file system is never touched here
    assert dialog.report.toPlainText() == REPORT and dialog.report_text == REPORT
    assert dialog.tabs.currentWidget() is dialog.report_page  # the report is brought to the front
    assert dialog.save_button.isEnabled() and dialog.copy_button.isEnabled()
    assert dialog.status.text() == "הבדיקה הסתיימה." and dialog.busy.isHidden() and not dialog.stop_button.isEnabled()
    assert dialog.folder.isEnabled() and dialog.checks[1].isEnabled() and dialog.problem.isHidden()
    assert dialogs.calls == [] and QApplication.overrideCursor() is None


def test_while_running_the_inputs_are_off_and_the_progress_line_is_shown(qtbot, dialog, fake, dialogs):
    dialog.scratch.setText(r"D:\ניסוי")
    dialog.checks[4].setChecked(True)
    dialog.folder.setText(r"\\server\share\board")
    gate = fake.hold()
    dialogs.expect("ask", True)
    button(dialog, "הרצה").click()
    assert not dialog.run_button.isEnabled() and dialog.stop_button.isEnabled() and not dialog.busy.isHidden()
    for widget in (dialog.folder, dialog.scratch, dialog.folder_browse, dialog.scratch_browse, dialog.checks[1],
                   dialog.checks[2], dialog.role, dialog.seconds):  # fmt: skip
        assert not widget.isEnabled()
    assert not dialog.save_button.isEnabled() and dialog.report.toPlainText() == ""
    assert dialog.busy.minimum() == dialog.busy.maximum() == 0  # the busy kind of bar
    qtbot.waitUntil(lambda: dialog.status.text() == "כותב קובץ 2", timeout=3000)  # only the newest line is shown
    release_and_drain(qtbot, gate)
    assert dialog.report.toPlainText() == REPORT and dialog.run_button.isEnabled()
    assert dialog.checks[4].isEnabled() and dialog.seconds.isEnabled()


def test_a_second_run_replaces_the_first_report(qtbot, dialog, fake):
    fake.reports = ["דוח ראשון", "דוח שני"]
    run_suite_1(qtbot, dialog)
    assert dialog.report.toPlainText() == "דוח ראשון"
    button(dialog, "הרצה").click()
    assert dialog.report.toPlainText() == "" and not dialog.copy_button.isEnabled()  # cleared when the run starts
    finish(qtbot, dialog)
    assert dialog.report.toPlainText() == "דוח שני" and len(fake.calls) == 2


def test_a_failed_run_is_reported_and_the_dialog_stays_usable(qtbot, dialog, fake, dialogs):
    fake.failure = RuntimeError("השרת אינו מגיב")
    dialogs.expect("error")
    run_suite_1(qtbot, dialog)
    assert dialogs.texts("error") == ["הבדיקה נכשלה"]
    assert "RuntimeError" in dialogs.calls[0][2]["details"] and "השרת אינו מגיב" in dialogs.calls[0][2]["details"]
    assert dialog.report.toPlainText() == "" and not dialog.save_button.isEnabled()
    assert dialog.tabs.currentIndex() == 0  # nothing to show: the settings stay in front
    assert dialog.status.text() == "הבדיקה נכשלה." and dialog.busy.isHidden() and dialog.folder.isEnabled()
    fake.failure = None
    button(dialog, "הרצה").click()
    finish(qtbot, dialog)
    assert dialog.report.toPlainText() == REPORT and len(dialogs.texts("error")) == 1


def test_stop_asks_the_worker_to_stop_and_the_partial_report_still_arrives(qtbot, dialog, fake):
    gate = fake.hold()
    dialog.folder.setText(r"\\server\share\board")
    button(dialog, "הרצה").click()
    qtbot.waitUntil(lambda: bool(fake.calls))
    cancel = fake.calls[0]["cancel"]
    button(dialog, "עצירה").click()
    assert cancel.is_set() and not dialog.stop_button.isEnabled() and not dialog.run_button.isEnabled()
    assert "עוצר" in dialog.status.text() and not dialog.busy.isHidden()
    qtbot.wait(450)  # the timer ticks: a progress line must not replace the message
    assert "עוצר" in dialog.status.text()
    release_and_drain(qtbot, gate)
    assert fake.stopped == [True]
    assert dialog.report.toPlainText() == REPORT and dialog.copy_button.isEnabled()
    assert "נעצרה" in dialog.status.text() and dialog.run_button.isEnabled() and dialog.busy.isHidden()


# ------------------------------------------------------------------------------------------ closing

CLOSE_WAYS = ["close button", "reject", "escape", "title bar"]


def close_by(dialog: ProbeDialog, how: str) -> None:
    if how == "close button":
        button(dialog, "סגירה").click()
    elif how == "reject":
        dialog.reject()
    elif how == "escape":
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    else:
        dialog.close()


def start_held_run(qtbot, dialog: ProbeDialog, fake: FakeRun) -> threading.Event:
    """Starts suite 1 and leaves it running until the returned gate is set."""
    gate = fake.hold()
    dialog.folder.setText(r"\\server\share\board")
    button(dialog, "הרצה").click()
    qtbot.waitUntil(lambda: bool(fake.calls))
    return gate


@pytest.mark.parametrize("how", CLOSE_WAYS)
def test_closing_while_running_asks_then_cancels_and_drops_the_late_result(qtbot, dialog, fake, dialogs, how):
    gate = start_held_run(qtbot, dialog, fake)
    cancel = fake.calls[0]["cancel"]
    dialogs.expect("ask", True)
    with qtbot.capture_exceptions() as exceptions:
        close_by(dialog, how)
        assert cancel.is_set() and not dialog.isVisible()
        release_and_drain(qtbot, gate)  # the result arrives for a dialog that is closed (not destroyed)
    (text,) = dialogs.texts("ask")
    kwargs = dialogs.calls[0][2]
    assert "עדיין רצה" in text and "הדוח לא יישמר" in text
    assert kwargs["yes"] == "עצירה וסגירה" and kwargs["no"] == "המשך הבדיקה" and kwargs.get("default_yes", False) is False
    assert exceptions == [] and [name for name, _args, _kw in dialogs.calls] == ["ask"]
    assert dialog.report.toPlainText() == "" and dialog.report_text == ""  # the late report was not taken
    assert not dialog.save_button.isEnabled()


@pytest.mark.parametrize("how", CLOSE_WAYS)
def test_answering_no_to_the_close_question_keeps_the_run_going(qtbot, dialog, fake, dialogs, how):
    gate = start_held_run(qtbot, dialog, fake)
    cancel = fake.calls[0]["cancel"]
    dialogs.expect("ask", False)
    close_by(dialog, how)
    assert len(dialogs.texts("ask")) == 1
    assert dialog.isVisible() and not cancel.is_set()  # the title bar's close is ignored, not just delayed
    assert not dialog.run_button.isEnabled() and dialog.stop_button.isEnabled() and not dialog.busy.isHidden()
    release_and_drain(qtbot, gate)
    assert fake.stopped == [False] and dialog.report.toPlainText() == REPORT and dialog.copy_button.isEnabled()
    assert dialog.status.text() == "הבדיקה הסתיימה." and dialog.run_button.isEnabled()


def test_closing_when_the_run_ends_while_the_question_is_open(qtbot, dialog, fake, monkeypatch):
    """The question is modal but the worker goes on: if its report arrives meanwhile, closing still works."""
    gate = start_held_run(qtbot, dialog, fake)

    def the_run_ends_meanwhile(parent, text, **kwargs):
        gate.set()
        qtbot.waitUntil(lambda: dialog.report.toPlainText() == REPORT, timeout=5000)
        return True

    monkeypatch.setattr(widgets, "ask", the_run_ends_meanwhile)
    with qtbot.capture_exceptions() as exceptions:
        dialog.reject()
    assert exceptions == [] and not dialog.isVisible()


def test_closing_an_idle_dialog_asks_nothing(qtbot, dialog, dialogs):
    run_suite_1(qtbot, dialog)  # even with a finished report on screen
    dialog.reject()
    assert dialogs.calls == [] and not dialog.isVisible()


def test_a_late_result_of_a_closed_run_does_not_leak_into_the_next_run(qtbot, dialog, fake, dialogs):
    fake.reports = ["דוח שנסגר", "דוח חדש"]
    first = start_held_run(qtbot, dialog, fake)
    dialogs.expect("ask", True)
    dialog.reject()
    dialog.show()  # opened again: it is idle and usable
    assert dialog.run_button.isEnabled() and dialog.busy.isHidden()
    second = fake.hold()
    button(dialog, "הרצה").click()
    qtbot.waitUntil(lambda: len(fake.calls) == 2)
    first.set()  # the first run returns while the second is still going
    qtbot.waitUntil(lambda: len(fake.stopped) == 1)
    qtbot.wait(100)
    assert dialog.report.toPlainText() == "" and not dialog.run_button.isEnabled()  # still waiting for the second
    release_and_drain(qtbot, second)
    assert dialog.report.toPlainText() == "דוח חדש" and fake.stopped == [True, False]


def test_a_result_for_a_destroyed_dialog_is_dropped(qtbot, fake, dialogs):
    gate = fake.hold()
    window = ProbeDialog()
    window.folder.setText(r"\\server\share\board")
    window.show()
    button(window, "הרצה").click()
    qtbot.waitUntil(lambda: bool(fake.calls))
    dialogs.expect("ask", True)
    with qtbot.capture_exceptions() as exceptions:
        window.reject()
        shiboken6.delete(window)  # the launcher deletes a closed probe dialog (deleteLater) while the worker runs on
        release_and_drain(qtbot, gate)
    assert exceptions == []


# ------------------------------------------------------------------------------------------ save and copy


def finished_dialog(qtbot, window: ProbeDialog, fake: FakeRun, report: str = REPORT) -> None:
    fake.reports = [report]
    run_suite_1(qtbot, window)


def test_save_writes_the_report_with_a_byte_order_mark_off_the_gui_thread(qtbot, dialog, fake, dialogs, tmp_path, monkeypatch):
    finished_dialog(qtbot, dialog, fake)
    seen = []
    real = probe_dialog._write_report
    monkeypatch.setattr(probe_dialog, "_write_report", lambda *a: (seen.append(threading.current_thread()), real(*a))[1])
    target = tmp_path / "דוח.txt"
    dialogs.expect("pick_save_file", str(target))
    button(dialog, "שמירת הדוח...").click()
    assert target.read_bytes().startswith(b"\xef\xbb\xbf")
    assert target.read_text(encoding="utf-8-sig") == REPORT
    assert seen and seen[0] is not threading.main_thread()
    (_name, args, _kw) = dialogs.calls[0]
    assert args[:2] == ("שמירת הדוח", "טקסט (*.txt)")
    assert re.fullmatch(r"דוח-בדיקת-תיקייה-\d{8}-\d{4}\.txt", args[2])
    assert ltr(str(target)) in dialog.status.text() and QApplication.overrideCursor() is None


def test_cancelled_save_writes_nothing(qtbot, dialog, fake, dialogs, tmp_path):
    finished_dialog(qtbot, dialog, fake)
    dialogs.expect("pick_save_file", None)
    button(dialog, "שמירת הדוח...").click()
    assert list(tmp_path.iterdir()) == [] and dialogs.texts("error") == []


def test_a_save_that_fails_is_reported_and_the_report_stays(qtbot, dialog, fake, dialogs, tmp_path):
    finished_dialog(qtbot, dialog, fake)
    missing = tmp_path / "אין כזו" / "דוח.txt"
    dialogs.expect("pick_save_file", str(missing))
    dialogs.expect("error")
    button(dialog, "שמירת הדוח...").click()
    (message,) = dialogs.texts("error")
    assert ltr(str(missing)) in message and dialogs.calls[-1][2]["details"]
    assert dialog.report.toPlainText() == REPORT and dialog.save_button.isEnabled() and dialog.isEnabled()
    assert not missing.exists() and QApplication.overrideCursor() is None


def test_copy_puts_the_report_on_the_clipboard(qtbot, dialog, fake):
    finished_dialog(qtbot, dialog, fake)
    QApplication.clipboard().setText("אחר")
    button(dialog, "העתקה ללוח").click()
    assert QApplication.clipboard().text() == REPORT
    assert "הועתק" in dialog.status.text()
