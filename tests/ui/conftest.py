"""Fixtures for the UI tests: an AppContext on a synthetic workspace, and message boxes / file pickers that can
never block the test run.

Run with QT_QPA_PLATFORM=offscreen (set here as a default). A real modal box or native file dialog waits for a
human forever, so `dialogs` (autouse) replaces every helper of manager_ist.ui.widgets by a recorder that
FAILS the test unless the test said what to answer.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The offscreen platform finds no fonts of its own (every glyph would be a box, text widths would be wrong).
_FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
if os.path.isdir(_FONTS):
    os.environ.setdefault("QT_QPA_FONTDIR", _FONTS)

import re  # noqa: E402

import pytest  # noqa: E402
import shiboken6  # noqa: E402
from PySide6.QtCore import QEvent, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton,
    QApplication,
    QComboBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QTabBar,
    QWidget,
)

from manager_ist import APP_NAME  # noqa: E402
from manager_ist.ui import stage_picker, widgets  # noqa: E402
from manager_ist.ui.app import apply_theme, configure_application  # noqa: E402
from manager_ist.ui.context import AppContext  # noqa: E402

HELPERS = (
    "say", "ask", "error", "choose", "ask_text", "pick_folder", "pick_open_file", "pick_open_files", "pick_save_file",
    "pick_one",
)  # fmt: skip


class Dialogs:
    """Stands in for the message boxes and file pickers.

        dialogs.expect("ask", True)        # the next ask() answers True
        dialogs.expect("ask_text", "דנה")  # the next ask_text() answers with that text (None = cancelled)
        dialogs.expect("pick_folder", r"C:\\x", None)   # two pickers: first a path, then "cancelled"
        dialogs.expect("say")              # say() / error() return nothing but must be allowed
        dialogs.calls                      # [(name, args, kwargs)] without the parent argument
        dialogs.texts("error")             # the message texts shown so far
    """

    def __init__(self, monkeypatch):
        self.calls: list[tuple[str, tuple, dict]] = []
        self._answers: dict[str, list] = {name: [] for name in HELPERS}
        for name in HELPERS:
            monkeypatch.setattr(widgets, name, self._recorder(name))

    def expect(self, name: str, *answers) -> None:
        self._answers[name].extend(answers or [None])

    def queued(self, name: str) -> int:
        """How many answers of `name` are waiting to be used."""
        return len(self._answers[name])

    def texts(self, name: str) -> list[str]:
        return [args[0] for n, args, _ in self.calls if n == name]

    def _recorder(self, name: str):
        def record(parent, *args, **kwargs):
            self.calls.append((name, args, kwargs))
            if not self._answers[name]:
                pytest.fail(f"unexpected call of widgets.{name}{args!r}")
            return self._answers[name].pop(0)

        return record


@pytest.fixture(autouse=True)
def dialogs(monkeypatch):
    return Dialogs(monkeypatch)


class Picker:
    """Stands in for the stage picker, a modal dialog too: `picker.answer(entries)` is what its next opening
    returns (the entries the task is to have; None = cancelled); an opening the test did not expect fails it.
    `picker.opened` lists (catalog, present refs)."""

    def __init__(self, monkeypatch):
        self.opened: list[tuple[str, set[str]]] = []
        self._answers: list[list] = []
        monkeypatch.setattr(stage_picker, "choose", self._choose)

    def answer(self, *answers: list | None) -> None:
        self._answers.extend(answers)

    def _choose(self, parent, catalog_key: str, present: set[str]) -> list | None:
        self.opened.append((catalog_key, set(present)))
        if not self._answers:
            pytest.fail(f"unexpected stage picker of {catalog_key}")
        return self._answers.pop(0)


@pytest.fixture(autouse=True)
def picker(monkeypatch):
    return Picker(monkeypatch)


FOLDER_QUESTION = "למשימה אין תיקייה"


@pytest.fixture(autouse=True)
def folder_asked(dialogs, monkeypatch) -> list[str]:
    """Most tests save a task without a folder. The task dialog then asks whether it has one: the
    question answers "no folder" and is listed here, unless the test queued its own answer with
    dialogs.expect("choose", ...)."""
    asked: list[str] = []
    recorded = widgets.choose

    def choose(parent, text, *args, **kwargs):
        if text.startswith(FOLDER_QUESTION) and not dialogs.queued("choose"):
            asked.append(text)
            return 2  # "אין תיקייה"
        return recorded(parent, text, *args, **kwargs)

    monkeypatch.setattr(widgets, "choose", choose)
    return asked


@pytest.fixture
def all_required():
    """Ask for it to keep the owner's real list of required fields in the task dialog (task_dialog.REQUIRED)."""


@pytest.fixture(autouse=True)
def only_the_title_is_required(request, monkeypatch):
    """The task dialog refuses to save without its required fields (type, responsible, priority and status besides the
    name), and a refused save leaves the modal dialog open. Most tests save a task with a title only, so unless a test
    asks for `all_required` the list is cut to the title (the repository itself requires nothing else)."""
    if "all_required" not in request.fixturenames:
        from manager_ist.ui import task_dialog  # not at the top: most UI tests never open the dialog

        monkeypatch.setattr(task_dialog, "REQUIRED", ("title",))


@pytest.fixture(autouse=True)
def the_today_window_stays_closed(monkeypatch):
    """The window "משימות להיום" opens by itself a moment after a main window does. It must not appear in the tests
    that build one: the moment is put far away (a test of the window itself sets main_window.TODAY_DELAY_MS)."""
    from manager_ist.ui import main_window  # not at the top: most UI tests never build the main window

    monkeypatch.setattr(main_window, "TODAY_DELAY_MS", 10**9)


@pytest.fixture(autouse=True)
def windows_ignore_the_screen(monkeypatch):
    """The offscreen screen is 800x600: the real `widgets.fit_to_screen` would maximize or shrink almost every
    window and change the geometry that the tests of the dialogs expect. The tests of fit_to_screen itself
    (test_windows.py) put the real one back and give the windows a screen of their own."""
    monkeypatch.setattr(widgets, "fit_to_screen", lambda window: None)


@pytest.fixture(scope="session", autouse=True)
def configured_app(qapp):
    """The real Hebrew RTL theme, as in the application."""
    configure_application(qapp)
    return qapp


@pytest.fixture(autouse=True)
def light_theme(configured_app):
    """The colour tokens are module state: a test that switches the theme must not leak it into the next one."""
    yield
    apply_theme(configured_app, "light")


@pytest.fixture
def modal(qapp):
    """Drives the next modal dialog: `modal(fn)` calls fn(dialog) as soon as a dialog is open (and exec() is
    running). A watchdog rejects a dialog that fn leaves open, so a test cannot hang."""

    def drive(fn) -> None:
        state = {"tries": 0}

        def poll() -> None:
            dialog = QApplication.activeModalWidget()
            if dialog is None:
                state["tries"] += 1
                if state["tries"] < 200:
                    QTimer.singleShot(10, poll)
                return
            QTimer.singleShot(3000, lambda: dialog.reject() if shiboken6.isValid(dialog) and dialog.isVisible() else None)
            try:
                fn(dialog)
            except BaseException:
                dialog.reject()
                raise

        QTimer.singleShot(0, poll)

    return drive


@pytest.fixture
def type_text():
    """`type_text(widget, "שלום 12")` types like a user (one key press per character). QTest.keyClicks is not
    usable for Hebrew: the process crashes (or types the wrong character)."""

    def type_(widget: QWidget, text: str) -> None:
        for char in text:
            for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                QApplication.sendEvent(widget, QKeyEvent(kind, 0, Qt.KeyboardModifier.NoModifier, char))

    return type_


@pytest.fixture
def latin_leftovers():
    """`latin_leftovers(widget)` -> the texts in a widget tree that contain Latin letters although they are not
    the product name, a path or an id (values shown through ltr() / LtrLabel / LtrLineEdit are exempt, and so are
    the tags of a rich-text tooltip)."""
    isolated = re.compile("\N{LEFT-TO-RIGHT EMBEDDING}.*?\N{POP DIRECTIONAL FORMATTING}", re.S)  # what ltr() makes
    tags = re.compile("<[^>]*>")

    def texts(w: QWidget) -> list[str]:
        found = [w.toolTip(), w.accessibleName()]
        if w.isWindow():
            found.append(w.windowTitle())
        if isinstance(w, (QLabel, QAbstractButton)):
            found.append(w.text())
        if isinstance(w, QLineEdit):
            found.append(w.placeholderText())
        if isinstance(w, QGroupBox):
            found.append(w.title())
        if isinstance(w, QTabBar):
            found += [w.tabText(i) for i in range(w.count())]
        if isinstance(w, QComboBox):
            found += [w.itemText(i) for i in range(w.count())]
        return found

    def check(widget: QWidget) -> list[str]:
        leftovers = []
        for w in [widget, *widget.findChildren(QWidget)]:
            if isinstance(w, (widgets.LtrLabel, widgets.LtrLineEdit)):
                continue
            for text in texts(w):
                bare = tags.sub("", isolated.sub("", text)).replace(APP_NAME, "")
                if re.search("[A-Za-z]", bare):
                    leftovers.append(text)
        return leftovers

    return check


@pytest.fixture
def ctx(ws):
    context = AppContext(ws)
    yield context
    context.deleteLater()


@pytest.fixture
def demo_ctx(demo_ws):
    context = AppContext(demo_ws)
    yield context
    context.deleteLater()

