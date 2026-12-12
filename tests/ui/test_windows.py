"""The window rule (DESIGN.md section 7): every window and dialog has the minimize / maximize / close buttons and
can be resized freely. Static checks cover every dialog class of the program; runtime checks cover the windows
that can be built without a dialog flow."""

import ast
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QScreen
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from manager_ist import catalog, folders
from manager_ist.ui import widgets
from manager_ist.ui.context import AppContext
from manager_ist.ui.folders_dialog import FoldersDialog
from manager_ist.ui.launcher import CreateDialog, LauncherWindow
from manager_ist.ui.main_window import MainWindow
from manager_ist.ui.probe_dialog import ProbeDialog
from manager_ist.ui.stage_picker import StagePicker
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
        window.show_page(2)  # the settings page is built the first time it is shown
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


# ------------------------------------------------------------------------------------------------ small screens

REAL_FIT_TO_SCREEN = widgets.fit_to_screen  # the autouse fixture of conftest.py replaces it during every test
MAXIMIZED = "maximized"


@pytest.fixture
def screen(monkeypatch):
    """`screen(width, height)`: the real fit_to_screen, on a screen whose usable area (taskbar not counted) is that
    big. Only the windows' own question is answered differently: the offscreen platform keeps its 800x600 screen."""

    def use(width: int, height: int) -> None:
        monkeypatch.setattr(widgets, "fit_to_screen", REAL_FIT_TO_SCREEN)
        monkeypatch.setattr(QScreen, "availableGeometry", lambda self: QRect(0, 0, width, height))

    return use


def folders_preview(ctx, base):
    items = folders.plan(str(base / "פרויקט"), [], "פרויקט הנדסי", str(base / "lib"))
    return FoldersDialog(str(base / "פרויקט"), items, folders.look(items))


# name -> (builds the window, its declared minimum size, its starting size)
FITTED = {
    "task dialog": (lambda ctx, base: TaskDialog(ctx, None, None), (1000, 620), (1100, 680)),
    "stage picker": (lambda ctx, base: StagePicker(catalog.ENGINEERING, set()), (700, 540), (760, 720)),
    "probe dialog": (lambda ctx, base: ProbeDialog(), (760, 600), (900, 700)),
    "folders dialog": (folders_preview, (660, 460), (820, 580)),
    "launcher": (lambda ctx, base: LauncherWindow(), (800, 560), (1100, 700)),
}
# usable screen -> what every window does there: starts MAXIMIZED, or at this size. A window needs 40 pixels for its
# title bar and frame, so the room for its client area is 40 less than the usable height.
ON_SCREEN = {
    (1366, 728): {  # 1366x768 at 100 percent: only the starting heights shrink (to 688)
        "task dialog": (1100, 680), "stage picker": (760, 688), "probe dialog": (900, 688),
        "folders dialog": (820, 580), "launcher": (1100, 688),
    },
    (1093, 574): {  # 1366x768 at 125 percent: whatever needs more than 534 pixels of height starts maximized
        "task dialog": MAXIMIZED, "stage picker": MAXIMIZED, "probe dialog": MAXIMIZED,
        "folders dialog": (820, 534), "launcher": MAXIMIZED,
    },
    (1536, 816): {  # 1920x1080 at 125 percent: nothing changes
        "task dialog": (1100, 680), "stage picker": (760, 720), "probe dialog": (900, 700),
        "folders dialog": (820, 580), "launcher": (1100, 700),
    },
    (900, 900): {  # too narrow for the task dialog's minimum width, width of the others reduced
        "task dialog": MAXIMIZED, "stage picker": (760, 720), "probe dialog": (900, 700),
        "folders dialog": (820, 580), "launcher": (900, 700),
    },
}  # fmt: skip


@pytest.mark.parametrize(
    "size, name",
    [pytest.param(size, name, id=f"{size[0]}x{size[1]}-{name}") for size in ON_SCREEN for name in FITTED],
)
def test_a_window_stays_inside_the_usable_screen(screen, ctx, qtbot, tmp_path, size, name):
    """The Save row of the task dialog and the buttons of the others are never left under the taskbar: a window that
    cannot shrink to the screen starts maximized (Windows ignores a maximized window's minimum), any other one only
    starts smaller. The declared minimum, which the layout needs, is never lowered."""
    build, minimum, _start = FITTED[name]
    screen(*size)
    window = build(ctx, tmp_path)
    qtbot.addWidget(window)
    expected = ON_SCREEN[size][name]
    if expected == MAXIMIZED:
        assert window.isMaximized()
    else:
        assert not window.isMaximized() and (window.width(), window.height()) == expected
    assert (window.minimumWidth(), window.minimumHeight()) == minimum
    assert window.minimumSizeHint().expandedTo(window.minimumSize()) == window.minimumSize()  # nothing is squeezed


def test_the_table_of_windows_matches_the_windows(ctx, qtbot, tmp_path):
    """The table above is not a guess: with no screen limit (the autouse fixture) every window is as it is declared."""
    for name, (build, minimum, start) in FITTED.items():
        window = build(ctx, tmp_path)
        qtbot.addWidget(window)
        assert (window.minimumWidth(), window.minimumHeight()) == minimum, name
        assert (window.width(), window.height()) == start and not window.isMaximized(), name


def test_a_window_that_starts_maximized_is_still_maximized_when_shown(screen, ctx, qtbot):
    screen(1093, 574)
    dialog = TaskDialog(ctx, None, None)
    qtbot.addWidget(dialog)
    dialog.show()  # shown, never exec'd: nothing here can wait for a person
    qtbot.waitExposed(dialog)
    assert dialog.isMaximized()
    dialog.hide()


def test_the_layout_minimum_counts_when_the_window_declares_none(screen, qtbot):
    """The import wizard sets no minimum of its own: what its layout needs is its minimum."""
    screen(1093, 574)
    window = QWidget()
    qtbot.addWidget(window)
    QVBoxLayout(window).addWidget(tall := QWidget())
    tall.setMinimumSize(300, 600)
    window.resize(920, 620)
    widgets.fit_to_screen(window)
    assert window.isMaximized()
    roomy = QWidget()
    qtbot.addWidget(roomy)
    QVBoxLayout(roomy).addWidget(low := QWidget())
    low.setMinimumSize(300, 400)
    roomy.resize(920, 620)
    widgets.fit_to_screen(roomy)
    assert not roomy.isMaximized() and (roomy.width(), roomy.height()) == (920, 534)
