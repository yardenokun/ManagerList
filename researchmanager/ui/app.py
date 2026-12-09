"""Application bootstrap and controller: launcher <-> main window lifecycle, settings, workers, theme."""

from __future__ import annotations

import gc
import logging
import os
import sys

from PySide6.QtCore import QLibraryInfo, QLocale, QObject, Qt, QTimer, QTranslator, Signal
from PySide6.QtGui import QFont, QFontDatabase, QIcon
from PySide6.QtWidgets import QApplication

from researchmanager import APP_NAME, app_paths, logging_setup
from researchmanager import settings as settings_mod
from researchmanager.core import workspace as ws
from researchmanager.errors import RMError
from researchmanager.i18n import t
from researchmanager.i18n.qt_gaps import HebrewGapTranslator
from researchmanager.ui import dialogs, icons, theme
from researchmanager.ui.flows import WorkspaceOpener
from researchmanager.ui.launcher import LauncherWindow
from researchmanager.ui.main_window import MainWindow
from researchmanager.ui.workers import WorkerHub

log = logging.getLogger(__name__)

UI_FONT_FAMILIES = ["Segoe UI", "Noto Sans Hebrew", "Noto Sans", "Arial"]
HEBREW_LOCALE = QLocale(QLocale.Language.Hebrew, QLocale.Country.Israel)


def configure_application(app: QApplication) -> list[QTranslator]:
    """RTL layout, Hebrew locale, Qt translators and fonts. Returns translators (keep them referenced)."""
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(t("app.title"))
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    QLocale.setDefault(HEBREW_LOCALE)
    translators: list[QTranslator] = []
    qt_he = QTranslator(app)
    # The bundled copy first (identical file, shipped with the app so it never depends on where a frozen build
    # puts Qt's own translations); Qt's translations folder is only a fallback for development setups.
    for folder in (str(app_paths.resources_dir() / "qt_translations"), QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        if qt_he.load(HEBREW_LOCALE, "qtbase", "_", folder):
            app.installTranslator(qt_he)
            translators.append(qt_he)
            break
    gaps = HebrewGapTranslator(app)
    app.installTranslator(gaps)
    translators.append(gaps)
    for font_file in sorted(app_paths.fonts_dir().glob("*.ttf")):
        QFontDatabase.addApplicationFont(str(font_file))
    font = QFont()
    font.setFamilies(UI_FONT_FAMILIES)
    font.setPointSize(10)
    app.setFont(font)
    app.setWindowIcon(QIcon(str(app_paths.resources_dir() / "app.ico")))
    app.setProperty("rm_translators", translators)
    install_gui_thread_gc(app)
    return translators


GC_INTERVAL_MS = 2000


def install_gui_thread_gc(app: QApplication) -> None:
    """Run Python's cyclic garbage collector on the GUI thread only.

    Automatic collection triggers inside whichever thread allocates, including pool threads; a cycle holding a
    Qt object (dialog, signal source...) would then be destroyed off the GUI thread, which crashes Qt. Collecting
    from a GUI-thread timer keeps every Qt object's destruction on its own thread.
    """
    if app.property("rm_gc_timer") is not None:
        return
    gc.disable()
    timer = QTimer(app)
    timer.setInterval(GC_INTERVAL_MS)
    timer.timeout.connect(gc.collect)
    timer.start()
    app.setProperty("rm_gc_timer", timer)


class AppController(QObject):
    recents_changed = Signal()
    theme_changed = Signal()

    def __init__(self, app: QApplication, settings: settings_mod.Settings, startup_path: str | None = None) -> None:
        super().__init__(app)
        self.app = app
        self.settings = settings
        self.startup_path = startup_path
        self.hub = WorkerHub(self)
        self.opener = WorkspaceOpener(self)
        self.opener.opened.connect(self._on_opened)
        self.opener.import_requested.connect(self._on_import_requested)
        self.launcher: LauncherWindow | None = None
        self.main: MainWindow | None = None
        self.session: ws.WorkspaceSession | None = None
        self._quitting = False

    # ------------------------------------------------------------------ settings / theme
    def save_settings(self, *, raise_errors: bool = False) -> None:
        try:
            settings_mod.save(self.settings)
        except RMError:
            log.exception("could not save settings")
            if raise_errors:
                raise

    def apply_theme(self) -> None:
        theme.apply_theme(self.app, self.settings.theme)
        icons.clear_cache()
        self.theme_changed.emit()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self.apply_theme()
        if self.settings.recovered_from_corruption:
            self.show_launcher()
            dialogs.info(self.launcher, t("launcher.settings_recovered"))
        else:
            self.show_launcher()

    def show_launcher(self) -> None:
        self.launcher = LauncherWindow(self, preselect_path=self.startup_path)
        self.startup_path = None
        self.launcher.show()
        self.launcher.raise_()
        self.launcher.activateWindow()

    def _on_opened(self, session: ws.WorkspaceSession) -> None:
        self.session = session
        launcher, self.launcher = self.launcher, None
        self.main = MainWindow(self, session)
        self.main.show()
        if launcher is not None:
            launcher.blockSignals(True)
            launcher.hide()
            launcher.deleteLater()

    def _on_import_requested(self, path: str) -> None:
        from researchmanager.ui import flows

        flows.import_snapshot(self, self.launcher, path)

    def close_workspace(self) -> None:
        """Close the open workspace and return to the neutral launcher."""
        main, self.main = self.main, None
        self.hub.bump_epoch()
        if self.session is not None:
            self.session.close()
            self.session = None
        if main is not None:
            main.blockSignals(True)
            self.settings.window["main_geometry"] = bytes(main.saveGeometry().toBase64().data()).decode("ascii")
            self.save_settings()
            main.hide()
            main.deleteLater()
        self.show_launcher()

    def on_main_window_closed(self) -> None:
        """The main window's X button: leave the application (closing the workspace cleanly)."""
        self.save_settings()
        self.quit()

    def on_launcher_closed(self) -> None:
        if self.main is None:
            self.quit()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self.hub.bump_epoch()
        if self.session is not None:
            self.session.close()
            self.session = None
        self.app.quit()


def run(argv: list[str]) -> int:
    logging_setup.setup_logging()
    app = QApplication(argv)
    configure_application(app)
    settings = settings_mod.load()
    startup_path = next((a for a in argv[1:] if a.lower().endswith(".rmdb")), None)
    controller = AppController(app, settings, startup_path)

    def _on_unhandled(exc: BaseException) -> None:
        dialogs.show_error(app.activeWindow(), exc)

    logging_setup.install_excepthook(_on_unhandled)
    controller.start()
    code = app.exec()
    clean = controller.hub.shutdown(timeout_ms=3000)
    logging.shutdown()
    if not clean:
        os._exit(code)  # threads stuck in a blocking OS call must not hang the exit
    return code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(run(sys.argv))
