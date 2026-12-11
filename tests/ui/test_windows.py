"""The window rule (DESIGN.md section 7): every window and dialog has the minimize / maximize / close buttons and
can be resized freely. Static checks cover every dialog class of the program; runtime checks cover the windows
that can be built without a dialog flow."""

import ast
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QWidget

from manager_ist.ui.context import AppContext
from manager_ist.ui.launcher import CreateDialog, LauncherWindow
from manager_ist.ui.main_window import MainWindow
from manager_ist.ui.task_dialog import TaskDialog

SOURCES = sorted((Path(__file__).resolve().parents[2] / "manager_ist").rglob("*.py"))
SIZES = ((1100, 680), (1366, 768), (1920, 1080))
UNBOUNDED = 16777215  # QWIDGETSIZE_MAX


def window_classes():
    """(file, class node, source text) of every class that derives from QDialog."""
    found = []
    for path in SOURCES:
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ClassDef) and any(
                isinstance(base, ast.Name) and base.id == "QDialog" for base in node.bases
            ):
                found.append((path, node, ast.get_source_segment(text, node)))
    return found


# The id function gives the source text the id "source": by default the whole class would become part of the test id,
# which pytest puts in an environment variable, and Windows refuses one longer than 32,767 characters.
def test_the_program_has_dialog_classes_to_check():
    assert {node.name for _, node, _ in window_classes()} >= {"TaskDialog", "CreateDialog", "ImportWizard"}


@pytest.mark.parametrize("path, node, source", window_classes(), ids=lambda v: getattr(v, "name", "source"))
def test_every_dialog_class_asks_for_minimize_and_maximize(path, node, source):
    assert "WindowMinMaxButtonsHint" in source, f"{node.name} ({path.name}) must set WindowMinMaxButtonsHint"


@pytest.mark.parametrize("path, node, source", window_classes(), ids=lambda v: getattr(v, "name", "source"))
def test_no_dialog_class_has_a_fixed_size(path, node, source):
    for forbidden in ("self.setFixedSize(", "self.setMaximumSize(", "self.setFixedWidth(", "self.setFixedHeight("):
        assert forbidden not in source, f"{node.name} must stay freely resizable ({forbidden})"


def assert_has_title_bar_buttons(window: QWidget) -> None:
    flags = window.windowFlags()
    assert flags & Qt.WindowType.WindowMinimizeButtonHint
    assert flags & Qt.WindowType.WindowMaximizeButtonHint
    assert not flags & Qt.WindowType.MSWindowsFixedSizeDialogHint
    assert window.maximumWidth() == UNBOUNDED and window.maximumHeight() == UNBOUNDED, "capped size"


def assert_scales(window: QWidget, qapp) -> None:
    """The window accepts every size from a small laptop to full HD and its content fills it."""
    window.show()
    assert window.minimumSizeHint().width() <= SIZES[0][0], "the window cannot get small enough"
    for width, height in SIZES:
        window.resize(width, height)
        qapp.processEvents()
        assert (window.width(), window.height()) == (width, height)
        for child in window.findChildren(QWidget):
            assert child.width() >= 0 and child.height() >= 0


def test_main_window_has_the_buttons_and_scales(demo_ctx, qapp):
    window = MainWindow(demo_ctx)
    try:
        assert_has_title_bar_buttons(window)
        assert_scales(window, qapp)
    finally:
        window.close_workspace()


def test_closing_the_workspace_stops_the_redraws_and_the_typed_search_that_were_waiting(demo_ctx, qapp):
    """Found by a full test run: a redraw (next turn) or a search typed 250 ms ago ran on the closed database."""
    window = MainWindow(demo_ctx)
    window.show()
    window.search.setText("אחראי")  # typed: it is sent to the filters after 250 ms
    demo_ctx.filters.set(month=5)  # the dashboard redraws at the next turn
    window.close_workspace()
    time.sleep(0.3)  # longer than the search delay
    qapp.processEvents()  # whatever is due runs now; pytest-qt fails the test when it raises in the event loop
    assert demo_ctx.filters.value.text == ""  # the typed text never arrived


def test_task_dialog_has_the_buttons_and_scales(ctx, qapp):
    dialog = TaskDialog(ctx, None, None)
    try:
        assert isinstance(dialog, QDialog)
        assert_has_title_bar_buttons(dialog)
        assert_scales(dialog, qapp)
    finally:
        dialog.reject()


def test_launcher_and_its_create_dialog_have_the_buttons_and_scale(qapp):
    launcher = LauncherWindow()
    create = CreateDialog(launcher)
    try:
        for window in (launcher, create):
            assert_has_title_bar_buttons(window)
            assert_scales(window, qapp)
    finally:
        create.reject()
        launcher.close()


def test_the_window_close_button_ends_the_program_but_the_sidebar_button_returns_to_the_launcher(ws, demo_ws):
    """Found by the QA pass: the X of the main window used to bring the launcher back, so the program never ended."""
    for workspace, expected in ((ws, [1]), (demo_ws, [])):
        context = AppContext(workspace)  # not the fixtures: closing the window deletes its context
        window = MainWindow(context)
        returned = []
        window.workspace_closed.connect(lambda: returned.append(1))
        window.show()
        if expected:
            window.close_workspace()  # the "close workspace" button of the sidebar
        else:
            window.close()  # the X of the title bar
        assert returned == expected and not window.isVisible()
        with pytest.raises(Exception, match="closed"):
            context.workspace.conn.execute("SELECT 1")  # either way the workspace was closed (backup made)
