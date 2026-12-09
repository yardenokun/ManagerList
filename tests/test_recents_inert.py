"""Spec section 4: remembered paths are inert strings.

Proof layers (all must hold):
 1. Python-level guard (audit hook + patched os/ntpath/nt probes): zero touches of any remembered path while the
    launcher is constructed, shown, refreshed, cleared, and while entries are removed.
 2. Unreachable-UNC timing: a path on 192.0.2.1 (TEST-NET-1, never routable) is remembered; any native probe of it
    (including from Qt) would block for many seconds. The launcher must be shown in well under that.
 3. Object census: no QCompleter / QFileSystemModel / QFileIconProvider / QFileSystemWatcher exists.
 4. No thread or worker is started.
 5. Positive control: explicit actions DO touch the chosen path, so the guard is not vacuous.
"""

from __future__ import annotations

import threading
import time

import pytest
from PySide6.QtCore import QFileSystemWatcher, QObject, QThreadPool
from PySide6.QtWidgets import QApplication, QCompleter, QFileIconProvider, QFileSystemModel

from researchmanager import settings as st
from researchmanager.core import workspace as ws
from researchmanager.errors import WorkspaceError
from researchmanager.services import pathsafety
from researchmanager.ui import dialogs
from researchmanager.ui.launcher import LauncherWindow

UNC = r"\\192.0.2.1\share\SENTINEL_UNC\ws.rmdb"
MISSING_DRIVE = r"Q:\SENTINEL_MISSING\ws.rmdb"
FILE_SENTINEL = "SENTINEL_FILE_ONLY"


@pytest.fixture
def remembered(controller, tmp_path):
    sentinel_file = tmp_path / f"{FILE_SENTINEL}.rmdb"
    sentinel_file.write_bytes(b"not a workspace")
    real = tmp_path / "SENTINEL_REAL.rmdb"
    ws.create_workspace(real, "אמיתית", actor="t")
    for name, path in (
        ("רשת", UNC),
        ("כונן חסר", MISSING_DRIVE),
        ("קובץ", str(sentinel_file)),
        ("אמיתית", str(real)),
    ):
        st.add_recent(controller.settings, name=name, path=path)
    return {"unc": UNC, "missing": MISSING_DRIVE, "file": str(sentinel_file), "real": str(real)}


MARKERS = ("192.0.2.1", "SENTINEL_UNC", "SENTINEL_MISSING", FILE_SENTINEL, "SENTINEL_REAL")


def census(app: QApplication):
    banned = (QCompleter, QFileSystemModel, QFileIconProvider, QFileSystemWatcher)
    found = []
    for widget in app.allWidgets():
        found += [type(c).__name__ for c in widget.findChildren(QObject) if isinstance(c, banned)]
        if isinstance(widget, banned):
            found.append(type(widget).__name__)
    return found


def test_launcher_startup_touches_nothing_remembered(controller, remembered, fs_guard, rtl_app):
    fs_guard.arm(*MARKERS)
    threads_before = threading.active_count()
    started = time.monotonic()

    launcher = LauncherWindow(controller)
    launcher.show()
    for _ in range(5):
        rtl_app.processEvents()
    elapsed = time.monotonic() - started

    assert fs_guard.touches == []
    assert elapsed < 1.5, f"launcher took {elapsed:.2f}s - something probably touched the unreachable share"
    assert launcher.table.rowCount() == 4
    states = {launcher.table.item(r, 3).text() for r in range(launcher.table.rowCount())}
    assert states == {"לא נבדק"}
    assert census(rtl_app) == []
    assert threading.active_count() == threads_before
    assert controller.hub.active_count == 0
    assert QThreadPool.globalInstance().activeThreadCount() == 0
    assert all(pool.activeThreadCount() == 0 for pool in controller.hub.pools.values())
    launcher.close()


def test_selecting_refreshing_and_context_actions_touch_nothing(controller, remembered, fs_guard, rtl_app, monkeypatch):
    fs_guard.arm(*MARKERS)
    launcher = LauncherWindow(controller)
    launcher.show()
    for row in range(launcher.table.rowCount()):
        launcher.select_row(row)
        rtl_app.processEvents()
    launcher.refresh_recents()
    launcher._copy_path()
    assert fs_guard.touches == []
    launcher.close()


def test_remove_and_clear_history_do_not_contact_targets(controller, remembered, fs_guard, rtl_app, monkeypatch):
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    launcher = LauncherWindow(controller)
    launcher.show()
    rtl_app.processEvents()
    fs_guard.arm(*MARKERS)
    launcher.select_row(0)
    launcher._remove_selected()
    assert launcher.table.rowCount() == 3
    launcher._clear_history()
    assert launcher.table.rowCount() == 0
    assert controller.settings.recents == [] and controller.settings.last_dirs == {}
    assert fs_guard.touches == []
    assert launcher.stack.currentWidget() is launcher.empty
    launcher.close()


def test_activating_a_network_recent_is_refused_before_any_io(controller, remembered, fs_guard, rtl_app, monkeypatch):
    seen = {}

    def fake_choose(parent, text, options, **kw):
        seen["text"], seen["options"] = text, [label for label, _ in options]
        return None

    monkeypatch.setattr(dialogs, "choose", fake_choose)
    monkeypatch.setattr(dialogs, "show_error", lambda *a, **k: seen.setdefault("error", True))
    fs_guard.arm(*MARKERS)
    started = time.monotonic()
    controller.opener.open_path(UNC, read_only=False, parent=None)
    assert time.monotonic() - started < 3
    assert fs_guard.touches == []
    assert "כונן רשת" in seen["text"] or "תיקייה משותפת" in seen["text"]
    assert "ייבוא עותק לתיקייה מקומית" in seen["options"]


def test_positive_control_guard_detects_real_access(controller, remembered, fs_guard):
    """If these did not register, the zero-touch assertions above would prove nothing."""
    fs_guard.arm(*MARKERS)
    with pytest.raises(WorkspaceError):  # the guard blocks the read; the core wraps the OSError
        ws.inspect_workspace(remembered["real"])  # an explicit open reads the header
    assert any(api == "open" for api, _ in fs_guard.touches)
    fs_guard.touches.clear()
    import os

    with pytest.raises(OSError):
        os.path.exists(remembered["file"])
    with pytest.raises(OSError):
        os.stat(remembered["missing"])
    assert {api for api, _ in fs_guard.touches} >= {"ntpath.exists", "os.stat"}


def test_classification_of_a_selected_path_asks_only_about_the_drive(monkeypatch):
    calls = []

    class Recorder:
        def query_dos_device(self, device):
            calls.append(device)
            return r"\Device\HarddiskVolume3"

        def drive_type(self, root):
            calls.append(root)
            return pathsafety.DRIVE_FIXED

    pathsafety.set_win_for_tests(Recorder())
    try:
        pathsafety.classify_path(r"C:\private\project\SENTINEL\x.rmdb", sync_roots=[])
    finally:
        pathsafety.set_win_for_tests(None)
    assert calls and all(len(c) <= 3 for c in calls)
