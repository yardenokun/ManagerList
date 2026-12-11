"""מנהל-יסט (Manager-ist): shows the workspace launcher, then the main window of the workspace that was opened."""

import contextlib
import sys
import traceback

from PySide6.QtWidgets import QApplication

from manager_ist.workspace import load_theme
from manager_ist.ui import widgets
from manager_ist.ui.app import configure_application
from manager_ist.ui.context import AppContext
from manager_ist.ui.launcher import LauncherWindow

_open_windows = []  # a top-level widget is deleted as soon as Python forgets it
_reporting = False  # an error box is open


def open_main_window(launcher, workspace) -> None:
    """Swaps the launcher for the maximized main window; a window that cannot be built closes the workspace."""
    from manager_ist.ui.main_window import MainWindow  # loaded when the first workspace is opened
    try:
        window = MainWindow(AppContext(workspace))
    except Exception:
        with contextlib.suppress(Exception):  # a failing backup must not hide the original error
            workspace.close()
        raise
    _open_windows.append(window)

    def back_to_launcher() -> None:
        _open_windows.remove(window)
        launcher.show()

    window.workspace_closed.connect(back_to_launcher)
    launcher.hide()
    window.showMaximized()


def show_unexpected_error(kind, value, tb) -> None:
    """Shows a mistake in the program (the packaged app has no console), one box at a time: the box's own
    event loop would otherwise stack a new box on top of it for every repeated error."""
    global _reporting
    if _reporting:
        return
    _reporting = True
    try:
        text = "אירעה שגיאה בלתי צפויה. מומלץ לסגור את סביבת העבודה ולהפעיל את התוכנה מחדש."
        widgets.error(None, text, details="".join(traceback.format_exception(kind, value, tb)))
    finally:
        _reporting = False


def main() -> int:
    args = sys.argv[1:]
    if "--self-test" in args:  # headless check of the built EXE, before any window exists
        from manager_ist.selftest import run

        out = args.index("--self-test-out") + 1 if "--self-test-out" in args else len(args)
        return run(args[out] if out < len(args) else None)
    if any(arg.split("=", 1)[0] == "--probe" for arg in args):  # the probe, no window; also `--probe=FOLDER`
        from manager_ist.probe import run_cli

        return run_cli(args)
    app = QApplication(sys.argv)
    configure_application(app, load_theme())
    sys.excepthook = show_unexpected_error
    launcher = LauncherWindow()
    launcher.workspace_opened.connect(lambda workspace: open_main_window(launcher, workspace))
    launcher.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
