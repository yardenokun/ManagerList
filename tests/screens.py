"""Registry of every screen (page, window, dialog) so the localization walker can cover all of them.

A coverage test fails when a QWidget subclass is added to researchmanager.ui without being registered here
(or explicitly exempted as a building block). Factories receive a ScreenEnv and return a widget.
"""

from __future__ import annotations

from researchmanager.services import backup as bk
from researchmanager.ui import dialogs
from researchmanager.ui.launcher import CreateDialog, LauncherWindow, OpenPathDialog, SettingsDialog
from researchmanager.ui.main_window import MainWindow
from researchmanager.ui.pages.overview import OverviewPage
from researchmanager import settings as st
from screen_env import ScreenEnv, open_session


def _session(env: ScreenEnv, read_only: bool = False):
    return open_session(env, read_only)


def launcher(env):
    for name, path in (("מחלקת מחקר", str(env.workspace)), ("רשת", r"\\192.0.2.1\share\a.rmdb")):
        st.add_recent(env.controller.settings, name=name, path=path)
    return LauncherWindow(env.controller)


def launcher_empty(env):
    return LauncherWindow(env.controller)


def create_dialog(env):
    return CreateDialog(env.controller)


def open_path_dialog(env):
    return OpenPathDialog()


def settings_dialog(env):
    return SettingsDialog(env.controller)


def restore_dialog(env):
    from researchmanager.ui.flows import _RestoreDialog

    return _RestoreDialog(None, bk.Summary(str(env.workspace), "מחלקת מחקר", "a" * 32, "2026-01-01T10:00:00Z", 1, 4096, True, "created"))


def busy_dialog(env):
    d = dialogs.BusyDialog(None, "הפעולה מתבצעת…", determinate=True)
    d._show_slow()
    return d


def main_window(env):
    return MainWindow(env.controller, _session(env))


def main_window_read_only(env):
    return MainWindow(env.controller, _session(env, read_only=True))


def overview_page(env):
    return OverviewPage(env.controller, _session(env))


# class name -> factory. Every researchmanager.ui QWidget subclass must appear here or in EXEMPT.
SCREENS = {
    "LauncherWindow": [launcher, launcher_empty],
    "CreateDialog": [create_dialog],
    "OpenPathDialog": [open_path_dialog],
    "SettingsDialog": [settings_dialog],
    "_RestoreDialog": [restore_dialog],
    "BusyDialog": [busy_dialog],
    "MainWindow": [main_window, main_window_read_only],
    "OverviewPage": [overview_page],
}

# Building blocks without text of their own (they get their text from the screen that uses them).
EXEMPT = {"LtrLabel", "StartLabel", "LtrLineEdit"}

# Smallest size a screen is ever shown at. Pages live inside the main window (minimum 960x600, minus the wide
# sidebar and toolbar), so a page's own minimumSizeHint is not a size users can reach.
MIN_SIZE = {"OverviewPage": (960 - 220, 600 - 90)}


# Per-area registries (each area owns its file, so independent work never edits the same lines).
import screens_classification  # noqa: E402
import screens_flowchart  # noqa: E402
import screens_history  # noqa: E402
import screens_new_item  # noqa: E402
import screens_workflow_panel  # noqa: E402
import screens_people  # noqa: E402
import screens_projects  # noqa: E402
import screens_tasks  # noqa: E402
import screens_widgets  # noqa: E402
import screens_workflow  # noqa: E402
import screens_worktypes  # noqa: E402

for _area in (
    screens_widgets, screens_flowchart, screens_history, screens_new_item, screens_workflow_panel, screens_people, screens_classification, screens_worktypes, screens_projects, screens_tasks,
    screens_workflow,
):
    for _name, _factories in _area.SCREENS.items():
        assert _name not in SCREENS, f"screen {_name} registered twice"
        SCREENS[_name] = _factories
    EXEMPT |= _area.EXEMPT
    MIN_SIZE.update(_area.MIN_SIZE)

