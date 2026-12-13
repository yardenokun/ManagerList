"""Small shared widgets and helpers: LTR text, nullable date field, search box, Hebrew message boxes,
file pickers, background work and "open folder in Explorer".

Message boxes and file pickers are called as `widgets.say(...)`, `widgets.pick_folder(...)` (through the module,
not `from ... import`) so tests can replace them; a real modal box would hang a test run forever.
"""

from __future__ import annotations

import itertools
import os
import re
import stat
import threading

import shiboken6
from PySide6.QtCore import QDate, QEvent, QEventLoop, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QCalendarWidget,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from manager_ist import APP_NAME, logic, workspace
from manager_ist.repo import UserError
from manager_ist.ui.app import icon

# ------------------------------------------------------------------------------------------------ LTR text

_RLM = "\N{RIGHT-TO-LEFT MARK}"
_LRE = "\N{LEFT-TO-RIGHT EMBEDDING}"
_PDF = "\N{POP DIRECTIONAL FORMATTING}"
_BIDI_CONTROLS = re.compile("[\u202a-\u202e\u2066-\u2069]")  # embeddings, overrides, isolates: never kept in a text
# Menu buttons end with this mark. A glyph that Segoe UI has: the small triangle U+25BE has none, and the first
# such glyph costs the same font search as the isolates (see `ltr`). tests/ui/test_glyphs.py guards both.
MENU_MARK = "\N{BLACK DOWN-POINTING TRIANGLE}"


def ltr(text) -> str:
    """`text` as a left-to-right run inside Hebrew text, so that a path, file name, number or id keeps its order:
    a left-to-right embedding (U+202A ... U+202C) padded with right-to-left marks (U+200F) on both sides. The
    padding is needed (a number placed after a bare embedding lands on the wrong side) and so is the embedding
    and not an isolate: Segoe UI has no glyph for the isolate characters U+2066-U+2069, and the first of them
    makes Windows search every installed font, about 0.5 s and 57 MB at the first window (up to 2 s with a throttled CPU).
    Controls of the text itself that could leave the run open or close it early are dropped. For display only:
    never store, copy or export the wrapper characters."""
    return f"{_RLM}{_LRE}{_BIDI_CONTROLS.sub('', str(text))}{_PDF}{_RLM}"


def path_text(path: str) -> str:
    """A path as shown in a list or a tooltip, in the same order whatever the direction around it: a left-to-right
    run (see `ltr`) with a left-to-right mark after every backslash, which keeps consecutive Hebrew folder and file
    names in their order (the bidi rules would reverse them). For display only: never store or copy it."""
    return ltr(path.replace("\\", "\\\u200e"))


class LtrLabel(QLabel):
    """Read-only path / file name / id shown left to right, on the start (right) edge next to Hebrew labels.
    A value that does not fit is shortened in the middle (the layout never grows because of it) and the full
    value is the tooltip. `text()` always returns the full value as given."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self._full = ""
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        # AlignAbsolute: "right" stays the right edge whatever the first letter of the text is.
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setTextFormat(Qt.TextFormat.PlainText)  # a value such as "a<b>x</b>" is drawn exactly as given
        self.setText(text)

    def text(self) -> str:
        return self._full

    def clear(self) -> None:
        self.setText("")

    def setText(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._shorten()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._shorten()

    def _shorten(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle, self.width())
        super().setText(shown)


class LtrLineEdit(QLineEdit):
    """Input for paths and ids: typed and shown left to right, text starts at the left edge."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)


# ------------------------------------------------------------------------------------------------ date field

# The minimum date stands for "no date" (shown as the special value text). The range is as wide as Qt's date
# field allows, because spreadsheets use dates like 31/12/9999 and a save must give every stored date back.
_EMPTY = QDate(100, 1, 1)
_LAST = QDate(9999, 12, 31)


class _DateEdit(QDateEdit):
    """QDateEdit that treats the minimum date as "empty": the first step or digit typed starts from today."""

    def stepBy(self, steps: int) -> None:
        if self.date() == _EMPTY:
            self.setDate(QDate.currentDate())
        else:
            super().stepBy(steps)

    def wheelEvent(self, event) -> None:
        # Scrolling a form must not change a date the user is not editing.
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()

    def keyPressEvent(self, event) -> None:
        if self.date() == _EMPTY and event.text().isdigit():
            self.setDate(QDate.currentDate())
            self.setSelectedSection(QDateTimeEdit.Section.DaySection)
        super().keyPressEvent(event)


class NullableDateEdit(QWidget):
    """dd/MM/yyyy date field with a calendar popup (weeks start on Sunday) that can also be empty."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._edit = _DateEdit()
        # Under a right-to-left layout Qt shows the sections reversed ("2026/12/09"). The field is forced
        # left-to-right BEFORE the format is set; the calendar popup stays right-to-left.
        self._edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self._edit.setDisplayFormat("dd/MM/yyyy")
        self._edit.setDateRange(_EMPTY, _LAST)
        self._edit.setSpecialValueText("ללא תאריך")
        self._edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._edit.setCalendarPopup(True)
        calendar = self._edit.calendarWidget()
        calendar.setFirstDayOfWeek(Qt.DayOfWeek.Sunday)
        calendar.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        calendar.installEventFilter(self)
        self._edit.setDate(_EMPTY)
        self._edit.dateChanged.connect(lambda _date: self.changed.emit())
        self._clear = QToolButton()
        self._clear.setIcon(icon("x"))
        self._clear.setToolTip("ניקוי התאריך")
        self._clear.clicked.connect(lambda: self.set_date_iso(None))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._edit, 1)
        layout.addWidget(self._clear)
        self.setFocusProxy(self._edit)

    def date_iso(self) -> str | None:
        """The chosen date as 'YYYY-MM-DD', or None when the field is empty."""
        date = self._edit.date()
        return None if date == _EMPTY else date.toString("yyyy-MM-dd")

    def set_date_iso(self, value: str | None) -> None:
        """Shows the date (anything logic.parse_date reads); None or an unreadable value empties the field."""
        parsed = logic.parse_date(value)
        date = QDate(parsed.year, parsed.month, parsed.day) if parsed else _EMPTY
        self._edit.setDate(date if _EMPTY < date <= _LAST else _EMPTY)

    def eventFilter(self, obj, event):
        # An empty field would open its calendar on January 1900: open on today's month instead.
        if event.type() == QEvent.Type.Show and self.date_iso() is None:
            self._edit.calendarWidget().showToday()
        return super().eventFilter(obj, event)


# ------------------------------------------------------------------------------------------------ search box


class SearchBox(QLineEdit):
    """Search field with an icon and a clear button. `text_changed(str)` fires 250 ms after typing stops, and at
    once on Enter or when the field is cleared."""

    text_changed = Signal(str)
    DELAY_MS = 250

    def __init__(self, parent: QWidget | None = None, placeholder: str = "חיפוש..."):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)
        self.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self.DELAY_MS)
        self._timer.timeout.connect(self._emit)
        self.textChanged.connect(lambda text: self._emit() if not text else self._timer.start())
        self.returnPressed.connect(self._emit)

    def _emit(self) -> None:
        self._timer.stop()
        self.text_changed.emit(self.text())

    def pending(self) -> bool:
        """True while typed text has not been sent yet (a program-made change must not overwrite it)."""
        return self._timer.isActive()

    def show_text(self, text: str) -> None:
        """Shows text that the program set (not typed): nothing is waiting to be sent afterwards."""
        self.setText(text)
        self._timer.stop()

    def flush(self) -> None:
        """Sends the typed text now if it is still waiting."""
        if self.pending():
            self._emit()


# ------------------------------------------------------------------------------------------------ message boxes


MAX_LINES = 15  # a longer message would grow taller than the screen and push its buttons out of reach


def _box(parent, kind, text: str, title: str, details: str | None = None) -> QMessageBox:
    lines = text.split("\n")
    if len(lines) > MAX_LINES:  # the first lines stay visible, the whole text is behind "show details"
        details = "\n\n".join(part for part in (text, details) if part)
        text = "\n".join(lines[:MAX_LINES]) + "\n..."
    box = QMessageBox(kind, title or APP_NAME, text, QMessageBox.StandardButton.NoButton, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)  # user text (names, paths) is never read as HTML
    if details:
        box.setDetailedText(details)
    return box


def _button(box: QMessageBox, text: str, role, primary: bool = False):
    button = box.addButton(text, role)
    if primary:
        button.setObjectName("primary")
        box.setDefaultButton(button)
    return button


def say(parent, text: str, title: str = "") -> None:
    """Information box with one button."""
    box = _box(parent, QMessageBox.Icon.Information, text, title)
    _button(box, "אישור", QMessageBox.ButtonRole.AcceptRole, primary=True)
    box.exec()


def ask(parent, text: str, yes: str = "כן", no: str = "לא", default_yes: bool = False) -> bool:
    """Yes/no question. Enter answers the default (No unless default_yes); Esc and closing answer No."""
    box = _box(parent, QMessageBox.Icon.Question, text, "")
    yes_button = _button(box, yes, QMessageBox.ButtonRole.YesRole, primary=default_yes)
    no_button = _button(box, no, QMessageBox.ButtonRole.NoRole, primary=not default_yes)
    box.setEscapeButton(no_button)
    box.exec()
    return box.clickedButton() is yes_button


def error(parent, text: str, details: str | None = None) -> None:
    """Error box; `details` (technical text) is behind an expandable "show details" button."""
    box = _box(parent, QMessageBox.Icon.Critical, text, "שגיאה", details)
    _button(box, "סגירה", QMessageBox.ButtonRole.AcceptRole, primary=True)
    box.exec()


def choose(parent, text: str, buttons: list[str], default: int = 0) -> int | None:
    """Question with custom buttons; returns the index of the one pressed, or None for Esc / closing."""
    box = _box(parent, QMessageBox.Icon.Question, text, "")
    made = [_button(box, label, QMessageBox.ButtonRole.ActionRole, primary=i == default) for i, label in enumerate(buttons)]
    # QMessageBox only reacts to Esc when it has a cancel button: add one that is never shown.
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    cancel.hide()
    box.setEscapeButton(cancel)
    box.exec()
    return made.index(box.clickedButton()) if box.clickedButton() in made else None


def ask_text(parent, title: str, label: str, text: str = "") -> str | None:
    """Small box asking for one line of text, which starts as `text`. Returns it stripped, or None when cancelled
    (OK needs some text)."""
    box = QInputDialog(parent)
    box.setWindowTitle(title)
    box.setLabelText(label)
    box.setTextValue(text)
    box.setOkButtonText("אישור")
    box.setCancelButtonText("ביטול")
    box.setWindowFlags(box.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
    box.setMinimumWidth(360)
    ok = box.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
    ok.setObjectName("primary")
    ok.setEnabled(bool(text.strip()))
    box.textValueChanged.connect(lambda value: ok.setEnabled(bool(value.strip())))
    if box.exec() != QDialog.DialogCode.Accepted:
        return None
    return box.textValue().strip() or None


def pick_one(parent, title: str, label: str, items: list[str], ok: str = "אישור") -> int | None:
    """Small box with a drop-down list of `items`: returns the index of the chosen one, or None when cancelled."""
    box = QInputDialog(parent)
    box.setWindowTitle(title)
    box.setLabelText(label)
    box.setComboBoxItems(items)
    box.setOkButtonText(ok)
    box.setCancelButtonText("ביטול")
    box.setWindowFlags(box.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
    box.setMinimumWidth(360)
    box.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).setObjectName("primary")
    if box.exec() != QDialog.DialogCode.Accepted:
        return None
    return box.findChild(QComboBox).currentIndex()


# ------------------------------------------------------------------------------------------------ file pickers


def pick_folder(parent, title: str, start: str | None = None) -> str | None:
    """Native folder dialog. It always opens in a safe local folder, never in Qt's remembered one."""
    path = QFileDialog.getExistingDirectory(parent, title, workspace.safe_start_dir(start))
    return os.path.normpath(path) if path else None


def pick_open_file(parent, title: str, name_filter: str, start: str | None = None) -> str | None:
    """Native open-file dialog (`name_filter` like 'Excel (*.xlsx)'), started in a safe local folder."""
    path, _ = QFileDialog.getOpenFileName(parent, title, workspace.safe_start_dir(start), name_filter)
    return os.path.normpath(path) if path else None


def pick_open_files(parent, title: str, name_filter: str, start: str | None = None) -> list[str]:
    """Native open-file dialog that lets several files be chosen; an empty list when it is cancelled."""
    paths, _ = QFileDialog.getOpenFileNames(parent, title, workspace.safe_start_dir(start), name_filter)
    return [os.path.normpath(path) for path in paths]


def pick_save_file(parent, title: str, name_filter: str, default_name: str, start: str | None = None) -> str | None:
    """Native save dialog proposing `default_name`; the extension of the filter is added when the name lacks it."""
    initial = os.path.join(workspace.safe_start_dir(start), default_name)
    path, _ = QFileDialog.getSaveFileName(parent, title, initial, name_filter)
    if not path:
        return None
    suffixes = re.findall(r"\*(\.\w+)", name_filter)
    if suffixes and not path.lower().endswith(tuple(suffixes)):  # "דוח 10.12" has no real extension
        path += suffixes[0]
    return os.path.normpath(path)


# ------------------------------------------------------------------------------------------------ background work


class _Mailbox(QObject):
    """The one long-lived QObject that brings results back to the GUI thread. Workers only emit its signal
    (Qt queues the call); no Qt object is ever created or destroyed in a worker thread."""

    arrived = Signal(int, object, object)  # job id, result, exception

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.jobs: dict[int, tuple] = {}  # job id -> (on_done, on_error, parent); touched on the GUI thread only
        self.arrived.connect(self._deliver)

    @Slot(int, object, object)
    def _deliver(self, job: int, result, exc) -> None:
        on_done, on_error, parent = self.jobs.pop(job)
        if parent is not None and not shiboken6.isValid(parent):
            return  # the window that asked is gone: drop the result
        if exc is not None:
            on_error(exc)
        else:
            on_done(result)


_mailbox: _Mailbox | None = None
_job_ids = itertools.count()


def _work(mailbox: _Mailbox, job: int, fn, args) -> None:
    result, exc = None, None
    try:
        result = fn(*args)
    except Exception as e:
        exc = e
    try:
        mailbox.arrived.emit(job, result, exc)
    except RuntimeError:
        pass  # the application is shutting down


def run_in_worker(fn, *args, on_done, on_error, parent=None) -> None:
    """Runs fn(*args) in a thread; calls on_done(result) or on_error(exception) on the GUI thread.

    Call it from the GUI thread. `fn` must not touch Qt objects or the sqlite connection. When `parent` (a
    widget) has been destroyed before the work finishes, the result is dropped silently.
    """
    global _mailbox
    if _mailbox is None:
        _mailbox = _Mailbox(QApplication.instance())
    job = next(_job_ids)
    _mailbox.jobs[job] = (on_done, on_error, parent)
    threading.Thread(target=_work, args=(_mailbox, job, fn, args), daemon=True).start()


def one_line(text: str) -> str:
    """User text for a one-line label: line breaks and runs of spaces become one space, and bidi controls that
    could reverse the rest of the line (a name with an unclosed override) are dropped."""
    return " ".join(_BIDI_CONTROLS.sub("", text).split())


class _RefuseClose(QObject):
    """Event filter: a window waiting for a worker is not closed (a disabled window still gets the title bar's X)."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Close:
            event.ignore()
            return True
        return False


def run_and_wait(parent, fn, *args):
    """Run fn(*args) in a worker thread and wait for it. The window stays painted but disabled and cannot be
    closed, the cursor busy.

    Returns the result or raises the exception of fn. fn must not touch Qt objects or the sqlite connection.
    """
    loop = QEventLoop()
    outcome: dict = {}

    def stored(key: str):
        def store(value) -> None:
            outcome[key] = value
            loop.quit()

        return store

    window = parent.window() if parent is not None else None
    was_enabled = window.isEnabled() if window is not None else True
    refuse_close = _RefuseClose()
    if window is not None:
        window.setEnabled(False)
        window.installEventFilter(refuse_close)
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        run_in_worker(fn, *args, on_done=stored("result"), on_error=stored("error"))
        loop.exec()
    finally:
        QApplication.restoreOverrideCursor()
        if window is not None:
            window.removeEventFilter(refuse_close)
            window.setEnabled(was_enabled)
    if "error" in outcome:
        raise outcome["error"]
    if "result" not in outcome:
        raise UserError("הפעולה הופסקה")
    return outcome["result"]


# ------------------------------------------------------------------------------------------------ window size

_TITLE_BAR_AND_FRAME = 40  # logical pixels a top-level window needs around its client area, taskbar not counted


def fit_to_screen(window: QWidget) -> None:
    """Keeps a window inside the usable screen (the work area, title bar and frame included).

    A window whose minimum size does not fit starts maximized: Windows ignores the minimum size of a maximized window,
    whereas Qt would leave the Save row of a task dialog under the taskbar on a 1366x768 screen at 125 percent or a
    1920x1080 one at 150 percent. Any other window only has its starting size reduced. The minimum itself is never
    lowered, so the layout is never squeezed on a screen that has room. Call it last in `__init__`, before the first
    show: a state set on a window that is already visible does not resize it.
    """
    available = window.screen().availableGeometry()
    room = available.height() - _TITLE_BAR_AND_FRAME
    smallest = window.minimumSizeHint().expandedTo(window.minimumSize())  # what the layout and the code require
    if smallest.width() > available.width() or smallest.height() > room:
        window.setWindowState(Qt.WindowState.WindowMaximized)
    else:
        window.resize(min(window.width(), available.width()), min(window.height(), room))


# ------------------------------------------------------------------------------------------------ Explorer

FOLDER_TIMEOUT_MS = 8000
PROJECT_FOLDER_TEXT = "פתח תיקיית פרויקט"  # what opening the folder of a task of the project type is called


def _failure_kind(exc: OSError) -> str:
    """'denied' (no permission, or the server wants other credentials), 'missing' (not there) or 'unavailable' (the
    server or the drive does not answer) for a failed file call; `exc` itself is raised for anything else. The Win32
    code decides when there is one: error 53 or 67 arrives as FileNotFoundError, exactly like a missing folder."""
    code = getattr(exc, "winerror", None)
    if code is not None:
        from manager_ist import winfile  # when a failure needs it: the module loads the Win32 libraries

        kind = winfile.classify(code)
        if kind in (winfile.DENIED, winfile.CREDENTIALS):
            return "denied"
        if kind in (winfile.MISSING, winfile.UNAVAILABLE):
            return kind
    elif isinstance(exc, PermissionError):
        return "denied"
    elif isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        return "missing"
    raise exc


def _folder_status(path: str) -> str:
    """'ok' (a folder), 'file' (a document), 'missing', 'denied' or 'unavailable' (see `_failure_kind`); an OSError
    of another kind is raised. May block for a long time on a dead network drive, so workers only."""
    try:
        if not stat.S_ISDIR(os.stat(path).st_mode):
            return "file"
        with os.scandir(path) as entries:
            next(entries, None)
    except OSError as exc:
        return _failure_kind(exc)
    return "ok"


_OPEN_FAILURES = {  # what the user is told for each kind (the path follows)
    "missing": "התיקייה או המסמך לא נמצאו:\n{path}\n\nייתכן שנמחקו, הועברו, ששמם שונה או שהכונן אינו מחובר.",
    "denied": "אין הרשאה לפתוח את התיקייה:\n{path}\n\nהגישה נחסמה. אפשר לפנות למנהל המערכת, או לבדוק שהמחשב מחובר "
              "לשרת עם המשתמש הנכון.",
    "unavailable": "השרת או הכונן אינם זמינים:\n{path}\n\nיש לבדוק שהמחשב מחובר לרשת ושהכונן מחובר, ולנסות שוב.",
}  # fmt: skip


def open_folder_in_explorer(parent, path: str) -> None:
    """Opens a folder in Explorer after checking it in a worker thread, so a dead network drive can never freeze
    the window. For a document (a task may link one) it opens the folder that holds it, never the file itself.
    A path that cannot be opened gets a Hebrew message that tells the three causes apart (no permission, not found,
    the server or drive unavailable); any other failure is shown with its technical text; one that does not answer
    within 8 seconds gets a "still working" message and is not opened later (a late answer that says why it failed
    is still shown: that is the cause the user wants to know). Nothing here raises."""
    _open(parent, path, itself=False)


def open_file(parent, path: str) -> None:
    """Like `open_folder_in_explorer`, but a file is opened itself, with the program Windows has chosen for it (a
    folder is shown in Explorer). Only for the copies of ready formats, which the program keeps in its own library:
    a program or a script (`_PROGRAMS`) is never started, its folder is shown instead."""
    _open(parent, path, itself=True)


_PROGRAMS = (
    ".exe", ".com", ".scr", ".pif", ".msi", ".msp", ".msc", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".vb",
    ".js", ".jse", ".wsf", ".wsh", ".ws", ".sct", ".hta", ".lnk", ".url", ".scf", ".jar", ".reg", ".cpl", ".dll",
    ".sys", ".ocx", ".xll", ".inf", ".chm", ".gadget", ".application", ".appref-ms", ".appx", ".msix",
    ".diagcab", ".library-ms", ".search-ms", ".py", ".pyw",
)  # what opening a file must never start


def _open(parent, path: str, itself: bool) -> None:
    timer = QTimer(parent)
    timer.setSingleShot(True)
    gave_up = False

    def on_timeout() -> None:
        nonlocal gave_up
        gave_up = True
        error(parent, "הפעולה נמשכת זמן רב מהצפוי. ייתכן שהתיקייה נמצאת בכונן רשת שאינו מגיב.\n"
                      "אפשר להמשיך לעבוד, והתיקייה לא תיפתח מאליה.")

    def on_done(status: str) -> None:
        timer.stop()
        if gave_up and status not in _OPEN_FAILURES:
            return  # it answered late: the folder is not opened by itself, as the message said
        if status in _OPEN_FAILURES:
            error(parent, _OPEN_FAILURES[status].format(path=ltr(path)))
        else:
            target = os.path.normpath(path)
            if status == "file" and not (itself and not target.lower().rstrip(". ").endswith(_PROGRAMS)):
                target = os.path.dirname(target)  # a document: the folder that holds it
            try:
                os.startfile(target)  # noqa: S606 - a folder the user chose, or a document of the formats library
            except OSError as exc:
                error(parent, f"לא ניתן לפתוח את התיקייה:\n{ltr(target)}", details=str(exc))

    def on_error(exc: Exception) -> None:
        timer.stop()
        error(parent, f"לא ניתן לבדוק את התיקייה:\n{ltr(path)}", details=repr(exc))

    timer.timeout.connect(on_timeout)
    timer.start(FOLDER_TIMEOUT_MS)
    run_in_worker(_folder_status, path, on_done=on_done, on_error=on_error, parent=parent)
