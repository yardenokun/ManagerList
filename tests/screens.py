"""Registry of every screen (page, window, dialog) so the localization walker can cover all of them.

A coverage test fails when a QWidget subclass is added to researchmanager.ui without being registered here
(or explicitly exempted as a building block). Factories receive a ScreenEnv and return a widget.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from researchmanager.core import workspace as ws
from researchmanager.services import backup as bk
from researchmanager.ui import dialogs
from researchmanager.ui.launcher import CreateDialog, LauncherWindow, OpenPathDialog, SettingsDialog
from researchmanager.ui.main_window import MainWindow
from researchmanager.ui.pages.overview import OverviewPage
from researchmanager import settings as st


@dataclass
class ScreenEnv:
    controller: object
    workspace: Path
    sessions: list


def _session(env: ScreenEnv, read_only: bool = False):
    s = ws.open_workspace(env.workspace, read_only=read_only, actor="דנה כהן")
    env.sessions.append(s)
    return s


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
