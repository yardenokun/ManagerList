"""Qt setup and theme: RTL, Hebrew Qt strings, resource paths, colours, stylesheet, icons."""

from __future__ import annotations

import gc
import importlib.util
import re
import sqlite3
import sys
import types
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QLocale, Qt, QTimer, Signal, qInstallMessageHandler
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QToolButton,
    QWidget,
)

from manager_ist import logic, workspace
from manager_ist.ui import app, widgets
from manager_ist.ui.app import COLORS, DEADLINE_COLORS, configure_application, icon, resource_path, stylesheet

ROOT = Path(__file__).resolve().parents[2]
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def luminance(color: str) -> float:
    def channel(value: int) -> float:
        v = value / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    c = QColor(color)
    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + 0.0722 * channel(c.blue())


def contrast(foreground: str, background: str) -> float:
    a, b = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (a + 0.05) / (b + 0.05)


# ------------------------------------------------------------------------------------------ Qt setup


def test_application_is_rtl_hebrew_segoe_10pt(qapp):
    assert qapp.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert QLocale().language() == QLocale.Language.Hebrew
    assert qapp.font().family() == "Segoe UI"
    assert qapp.font().pointSize() == 10
    assert not qapp.windowIcon().isNull()


def test_fusion_style_is_requested(monkeypatch, qapp):
    styles = []
    monkeypatch.setattr(qapp, "setStyle", styles.append)
    configure_application(qapp)
    assert styles == ["Fusion"]


def test_qt_roll_and_fade_effects_are_switched_off(monkeypatch, qapp):
    """The offscreen platform reports every effect as off whatever was asked, so the test records the requests."""
    requests = []
    monkeypatch.setattr(qapp, "setEffectEnabled", lambda effect, enable=True: requests.append((effect, enable)))
    configure_application(qapp)
    asked = {Qt.UIEffect.UI_AnimateMenu, Qt.UIEffect.UI_FadeMenu, Qt.UIEffect.UI_AnimateCombo,
             Qt.UIEffect.UI_AnimateTooltip, Qt.UIEffect.UI_FadeTooltip}  # fmt: skip
    assert {effect for effect, enable in requests if not enable} == asked
    assert not [effect for effect, enable in requests if enable]  # nothing is switched on


def test_qt_strings_are_hebrew(qapp):
    translate = QCoreApplication.translate
    assert translate("QPlatformTheme", "OK") == "אישור"  # from qtbase_he.qm
    assert translate("QWidgetTextControl", "Select All") == "בחר הכל"
    assert translate("QPlatformTheme", "Yes") == "כן"  # from the gap translator
    assert translate("QPlatformTheme", "No") == "לא"
    assert translate("QDialogButtonBox", "Cancel") == "ביטול"
    assert translate("QMessageBox", "Show Details...") == "הצג פרטים…"


def test_unknown_qt_strings_are_not_blanked(qapp):
    """The gap translator must answer None (not "") for strings it does not know, or every Qt string goes blank."""
    assert app._GapTranslator().translate("Nobody", "Never translated") is None
    assert QCoreApplication.translate("Nobody", "Never translated") == "Never translated"


def test_garbage_collection_runs_on_the_gui_thread_only(qapp):
    assert not gc.isenabled()
    timers = [t for t in qapp.findChildren(QTimer) if t.interval() == 2000 and t.isActive()]
    assert len(timers) == 1
    configure_application(qapp)  # configuring again does not add a second timer
    assert len([t for t in qapp.findChildren(QTimer) if t.interval() == 2000]) == 1


# ------------------------------------------------------------------------------------------ resources


def test_resource_paths_from_source():
    for name in ("qt_translations/qtbase_he.qm", "theme/arrow-down-light.svg", "icons/search.svg", "app.ico"):
        assert resource_path(name).is_file(), name
    assert resource_path("icons") == ROOT / "manager_ist" / "resources" / "icons"


def test_resource_paths_in_a_pyinstaller_bundle(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert resource_path("icons/x.svg") == tmp_path / "manager_ist" / "resources" / "icons" / "x.svg"


# ------------------------------------------------------------------------------------------ colours


def test_tokens_are_hex_colours():
    assert all(HEX.match(value) for value in COLORS.values())
    for triple in DEADLINE_COLORS.values():
        assert len(triple) == 3 and all(HEX.match(value) for value in triple)


def test_every_deadline_state_has_colours():
    states = {logic.DEADLINE_NONE, logic.DEADLINE_OK, logic.DEADLINE_SOON, logic.DEADLINE_OVERDUE, logic.DEADLINE_CLOSED}
    assert set(DEADLINE_COLORS) == states
    traffic_dots = {DEADLINE_COLORS[s][0] for s in (logic.DEADLINE_OK, logic.DEADLINE_SOON, logic.DEADLINE_OVERDUE)}
    assert len(traffic_dots) == 3  # green, yellow and red are distinct


def test_text_is_readable_on_its_background():
    for state, (_dot, text, soft) in DEADLINE_COLORS.items():
        assert contrast(text, soft) >= 4.5, state
    for foreground, background in (
        ("text", "surface"), ("text", "bg"), ("muted", "surface"), ("muted", "bg"), ("accent_text", "accent"),
        ("accent_text", "accent_hover"), ("danger", "surface"), ("danger", "danger_soft"), ("accent", "surface"),
    ):  # fmt: skip
        assert contrast(COLORS[foreground], COLORS[background]) >= 4.5, (foreground, background)
    assert contrast(COLORS["disabled"], COLORS["bg"]) >= 3  # disabled controls stay legible


# ------------------------------------------------------------------------------------------ stylesheet


def test_stylesheet_is_complete_and_parses(qapp):
    qss = stylesheet()
    assert "$" not in qss and "None" not in qss
    for selector in (
        "QFrame#card", "QLabel#heading", "QPushButton#primary", "QPushButton#danger", "QPushButton#flat", "QToolButton",
        "QLineEdit", "QComboBox", "QTableView", "QHeaderView::section", "QTabBar::tab", "QScrollBar", "QToolTip",
        "QMenu", "QGroupBox", "QCheckBox",
    ):  # fmt: skip
        assert selector in qss, selector
    for name in ("theme/arrow-down-light.svg", "icons/chevron-up.svg"):
        assert resource_path(name).as_posix() in qss
    messages = []
    qInstallMessageHandler(lambda _kind, _context, message: messages.append(message))
    try:
        probe = QWidget()
        probe.setStyleSheet(qss)
        probe.ensurePolished()
    finally:
        qInstallMessageHandler(None)
    assert not [m for m in messages if "stylesheet" in m.lower() or "parse" in m.lower()], messages


@pytest.mark.parametrize("make", [QPushButton, QLineEdit, QComboBox, QDateEdit, QToolButton])
def test_controls_are_at_least_28px_high(qtbot, make):
    control = make()
    qtbot.addWidget(control)
    control.ensurePolished()
    assert control.sizeHint().height() >= 28


def test_primary_button_uses_the_accent_colour(qtbot):
    button = QPushButton("שמירה")
    button.setObjectName("primary")
    qtbot.addWidget(button)
    button.resize(button.sizeHint())
    button.show()
    image = button.grab().toImage()
    assert QColor(image.pixelColor(image.width() // 2, 4)).name().upper() == COLORS["accent"]


# ------------------------------------------------------------------------------------------ icons


def test_icon_is_tinted_and_cached(qapp):
    red = icon("x", "#FF0000")
    assert icon("x", "#FF0000") is red
    assert icon("x") is not red
    image = red.pixmap(24, 24).toImage()
    visible = [image.pixelColor(x, y) for x in range(24) for y in range(24) if image.pixelColor(x, y).alpha() > 200]
    assert visible and all(c.red() > 200 and c.green() < 60 for c in visible)
    default = icon("x").pixmap(24, 24).toImage()
    pixels = [default.pixelColor(x, y) for x in range(24) for y in range(24) if default.pixelColor(x, y).alpha() > 200]
    assert QColor(COLORS["muted"]).red() in {c.red() for c in pixels}


def test_every_bundled_icon_renders(qapp):
    names = sorted(p.stem for p in (ROOT / "manager_ist" / "resources" / "icons").glob("*.svg"))
    assert names
    for name in names:
        assert any(
            icon(name, "#000000").pixmap(24, 24).toImage().pixelColor(x, y).alpha() > 0
            for x in range(24)
            for y in range(24)
        ), name


def test_every_icon_used_by_the_ui_exists():
    used = set()
    for path in (ROOT / "manager_ist" / "ui").glob("*.py"):
        used |= set(re.findall(r"""\bicon\(\s*["']([a-z0-9-]+)["']""", path.read_text(encoding="utf-8")))
    assert used, "no icon() calls found"
    missing = sorted(name for name in used if not resource_path(f"icons/{name}.svg").is_file())
    assert not missing, missing


# ------------------------------------------------------------------------------------------ main.py


@pytest.fixture
def main_module():
    spec = importlib.util.spec_from_file_location("rm_main", ROOT / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def fake_main_window(monkeypatch):
    """The real MainWindow belongs to another module: a stand-in with the same constructor and signal."""

    class FakeMainWindow(QMainWindow):
        workspace_closed = Signal()

        def __init__(self, ctx):
            super().__init__()
            self.ctx = ctx

    module = types.ModuleType("manager_ist.ui.main_window")
    module.MainWindow = FakeMainWindow
    monkeypatch.setitem(sys.modules, "manager_ist.ui.main_window", module)
    return FakeMainWindow


def test_main_py_stays_small(main_module):
    assert len((ROOT / "main.py").read_text(encoding="utf-8").splitlines()) < 75


def test_opening_a_workspace_swaps_the_launcher_for_the_main_window(qtbot, ws, main_module, fake_main_window):
    launcher = QWidget()
    qtbot.addWidget(launcher)
    launcher.show()
    main_module.open_main_window(launcher, ws)
    (window,) = main_module._open_windows
    assert isinstance(window, fake_main_window) and window.isVisible() and not launcher.isVisible()
    assert window.isMaximized()  # a workspace opens in a maximized window
    assert window.ctx.workspace is ws and window.ctx.repo is ws.repo  # an AppContext on that workspace
    window.workspace_closed.emit()  # the main window reports that the workspace was closed
    assert launcher.isVisible() and main_module._open_windows == []
    main_module.open_main_window(launcher, ws)  # and a workspace can be opened again
    assert len(main_module._open_windows) == 1 and not launcher.isVisible()
    main_module._open_windows[0].close()


def test_a_window_that_cannot_be_built_closes_the_workspace_and_keeps_the_launcher(qtbot, ws, main_module, monkeypatch):
    class Broken:
        def __init__(self, ctx):
            raise RuntimeError("cannot build the pages")

    module = types.ModuleType("manager_ist.ui.main_window")
    module.MainWindow = Broken
    monkeypatch.setitem(sys.modules, "manager_ist.ui.main_window", module)
    launcher = QWidget()
    qtbot.addWidget(launcher)
    launcher.show()
    with pytest.raises(RuntimeError, match="cannot build"):
        main_module.open_main_window(launcher, ws)
    assert launcher.isVisible() and main_module._open_windows == []
    with pytest.raises(sqlite3.ProgrammingError):
        ws.conn.execute("SELECT 1")  # closed again: nothing stays open behind the launcher


def test_unexpected_errors_are_shown_in_hebrew_with_details(main_module, dialogs):
    dialogs.expect("error")
    try:
        raise ValueError("secret detail")
    except ValueError:
        main_module.show_unexpected_error(*sys.exc_info())
    text, kwargs = dialogs.calls[0][1][0], dialogs.calls[0][2]
    assert "שגיאה בלתי צפויה" in text and "secret detail" not in text
    assert "ValueError: secret detail" in kwargs["details"]


def test_errors_that_repeat_inside_the_error_box_do_not_stack_boxes(main_module, monkeypatch):
    shown = []

    def box(parent, text, details=None):  # the box's own event loop hits the same error again
        shown.append(text)
        try:
            raise RuntimeError("again")
        except RuntimeError:
            main_module.show_unexpected_error(*sys.exc_info())

    monkeypatch.setattr(widgets, "error", box)
    for _ in range(2):  # and the guard is released afterwards
        try:
            raise RuntimeError("first")
        except RuntimeError:
            main_module.show_unexpected_error(*sys.exc_info())
    assert len(shown) == 2


class FakeApplication:
    exec_result = 7

    def __init__(self, argv):
        self.argv = argv

    def exec(self):
        return self.exec_result


class FakeLauncher:
    instance = None

    def __init__(self):
        FakeLauncher.instance = self
        self.opened_callbacks, self.shown = [], 0
        self.workspace_opened = types.SimpleNamespace(connect=self.opened_callbacks.append)

    def show(self):
        self.shown += 1


@pytest.fixture
def themes_asked_for():
    """The theme that main() passed to configure_application, one entry per call."""
    return []


@pytest.fixture
def gui_stubs(monkeypatch, main_module, themes_asked_for):
    """main() without a second QApplication: stand-ins for the application, its set-up and the launcher."""
    configured = []
    monkeypatch.setattr(main_module, "QApplication", FakeApplication)
    monkeypatch.setattr(
        main_module, "configure_application", lambda app, theme: (configured.append(app), themes_asked_for.append(theme))
    )
    monkeypatch.setattr(main_module, "LauncherWindow", FakeLauncher)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # main() replaces it: restore afterwards
    return configured


def test_main_shows_the_launcher_and_runs_the_event_loop(monkeypatch, main_module, gui_stubs):
    monkeypatch.setattr(sys, "argv", ["main.py"])
    assert main_module.main() == 7
    assert gui_stubs and isinstance(gui_stubs[0], FakeApplication) and gui_stubs[0].argv == ["main.py"]
    assert FakeLauncher.instance.shown == 1 and len(FakeLauncher.instance.opened_callbacks) == 1
    assert sys.excepthook is main_module.show_unexpected_error


def test_main_starts_in_the_remembered_theme(monkeypatch, main_module, gui_stubs, themes_asked_for):
    monkeypatch.setattr(sys, "argv", ["main.py"])
    main_module.main()
    assert themes_asked_for == ["light"]  # nothing remembered yet
    workspace.save_theme("dark")
    main_module.main()
    assert themes_asked_for == ["light", "dark"]


def test_main_opens_the_main_window_when_the_launcher_reports_a_workspace(
    qtbot, monkeypatch, ws, main_module, gui_stubs, fake_main_window
):
    monkeypatch.setattr(sys, "argv", ["main.py"])
    main_module.main()
    launcher = FakeLauncher.instance
    launcher.hide = lambda: setattr(launcher, "hidden", True)
    launcher.opened_callbacks[0](ws)
    (window,) = main_module._open_windows
    assert launcher.hidden and window.ctx.workspace is ws
    window.close()


def test_self_test_flag_hands_over_to_the_selftest_module(monkeypatch, main_module, gui_stubs):
    calls = []
    module = types.ModuleType("manager_ist.selftest")
    module.run = lambda out: (calls.append(out), 3)[1]
    monkeypatch.setitem(sys.modules, "manager_ist.selftest", module)
    monkeypatch.setattr(sys, "argv", ["main.py", "--self-test", "--self-test-out", "report.txt"])
    assert main_module.main() == 3 and calls == ["report.txt"] and not gui_stubs  # no window was created
    monkeypatch.setattr(sys, "argv", ["main.py", "--self-test"])
    main_module.main()
    assert calls == ["report.txt", None]
    monkeypatch.setattr(sys, "argv", ["main.py", "--self-test", "--self-test-out"])  # the file name is missing
    assert main_module.main() == 3 and calls[-1] is None


def test_probe_flag_hands_over_to_the_probe_module_before_any_window(monkeypatch, main_module, gui_stubs):
    calls = []
    module = types.ModuleType("manager_ist.probe")
    module.run_cli = lambda args: (calls.append(args), 2)[1]
    monkeypatch.setitem(sys.modules, "manager_ist.probe", module)
    for argv in (["--probe", "board", "--suites", "1"], ["--probe=board", "--suites", "1"]):  # argparse takes both
        monkeypatch.setattr(sys, "argv", ["main.py", *argv])
        assert main_module.main() == 2 and calls[-1] == argv and not gui_stubs  # no window and no QApplication
    assert len(calls) == 2


def test_an_option_that_only_looks_like_probe_does_not_hand_over(monkeypatch, main_module, gui_stubs):
    calls = []
    module = types.ModuleType("manager_ist.probe")
    module.run_cli = lambda args: (calls.append(args), 2)[1]
    monkeypatch.setitem(sys.modules, "manager_ist.probe", module)
    monkeypatch.setattr(sys, "argv", ["main.py", "--probes=board"])
    assert main_module.main() == 7 and calls == [] and gui_stubs  # the launcher started, not the probe
