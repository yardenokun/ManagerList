"""ResearchManager: shows the workspace launcher, then the main window of the workspace that was opened."""

import importlib.util
import sys
import traceback

from PySide6.QtWidgets import QApplication

from researchmanager.ui.app import configure_application
from researchmanager.ui.launcher import LauncherWindow

_open_windows = []  # a top-level widget is deleted as soon as Python forgets it


def open_main_window(launcher, workspace) -> None:
    """Replaces the launcher by the main window of `workspace`; the launcher returns when the workspace is closed."""
    from researchmanager.ui.context import AppContext
    from researchmanager.ui.main_window import MainWindow

    window = MainWindow(AppContext(workspace))
    _open_windows.append(window)

    def back_to_launcher() -> None:
        _open_windows.remove(window)
        launcher.show()

    window.workspace_closed.connect(back_to_launcher)
    launcher.hide()
    window.show()


def show_unexpected_error(kind, value, tb) -> None:
    """A mistake in the program must not pass silently (the packaged application has no console)."""
    from researchmanager.ui import widgets

    text = "אירעה שגיאה בלתי צפויה. מומלץ לסגור את סביבת העבודה ולהפעיל את התוכנה מחדש."
    widgets.error(None, text, details="".join(traceback.format_exception(kind, value, tb)))


def main() -> int:
    args = sys.argv[1:]
    if "--self-test" in args and importlib.util.find_spec("researchmanager.selftest"):
        from researchmanager import selftest

        return selftest.run(args[args.index("--self-test-out") + 1] if "--self-test-out" in args else None)

    app = QApplication(sys.argv)
    configure_application(app)
    sys.excepthook = show_unexpected_error
    launcher = LauncherWindow()
    launcher.workspace_opened.connect(lambda workspace: open_main_window(launcher, workspace))
    launcher.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
