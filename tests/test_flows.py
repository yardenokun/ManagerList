"""End-to-end UI flows driven through the real AppController, launcher and main window.

Modal dialogs are replaced by a scripted answer queue (and every dialog shown is recorded), so the flows run
exactly as in production apart from the human clicking. Workers, busy dialog, session hand-off and window
switching are all real.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog

from researchmanager import settings as st
from researchmanager.core import workspace as ws
from researchmanager.i18n import t
from researchmanager.services import backup as bk
from researchmanager.ui import dialogs, flows

UNC = r"\\192.0.2.1\share\ws.rmdb"


class Script:
    """Scripted modal-dialog answers + a record of every dialog shown (kind, text, option labels)."""

    def __init__(self, monkeypatch) -> None:
        self.shown: list[tuple[str, str, tuple[str, ...]]] = []
        self.choices: list[object] = []
        self.confirms: list[bool] = []
        self.save_paths: list[str | None] = []
        self.open_paths: list[str | None] = []
        monkeypatch.setattr(dialogs, "choose", self._choose)
        monkeypatch.setattr(dialogs, "confirm", self._confirm)
        monkeypatch.setattr(dialogs, "info", lambda parent, text, **kw: self.shown.append(("info", text, ())))
        monkeypatch.setattr(dialogs, "warn", lambda parent, text, **kw: self.shown.append(("warn", text, ())))
        monkeypatch.setattr(dialogs, "show_error", self._error)
        monkeypatch.setattr(dialogs, "pick_save_file", lambda *a, **k: self.save_paths.pop(0))
        monkeypatch.setattr(dialogs, "pick_open_file", lambda *a, **k: self.open_paths.pop(0))
        monkeypatch.setattr(flows._RestoreDialog, "exec", lambda self: QDialog.DialogCode.Accepted)

    def _choose(self, parent, text, options, **kw):
        self.shown.append(("choose", text, tuple(label for label, _ in options)))
        return self.choices.pop(0) if self.choices else None

    def _confirm(self, parent, text, **kw):
        self.shown.append(("confirm", text, ()))
        return self.confirms.pop(0) if self.confirms else False

    def _error(self, parent, error, **kw):
        text = error.user_message() if hasattr(error, "user_message") else str(error)
        self.shown.append(("error", text, ()))

    def kinds(self) -> list[str]:
        return [k for k, _, _ in self.shown]


@pytest.fixture
def script(monkeypatch):
    return Script(monkeypatch)


@pytest.fixture
def app(controller):
    controller.show_launcher()
    yield controller


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def listing(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def open_rw(app, path: Path, script: Script) -> None:
    app.opener.open_path(str(path), read_only=False, parent=app.launcher)
    assert app.main is not None, script.shown
    assert app.session is not None and not app.session.read_only


# --------------------------------------------------------------------------- create / open


def test_create_then_open_switches_to_main_window_and_remembers_it(app, script, ws_dir):
    path = ws_dir / "חדשה.rmdb"
    launcher = app.launcher
    app.opener.create(str(path), "מחקר חדש", launcher)
    assert path.exists() and ws.inspect_workspace(str(path)).info.name == "מחקר חדש"
    assert app.main is not None and app.session is not None and not app.session.read_only
    assert app.launcher is None  # the launcher was replaced by the main window
    assert app.main.windowTitle() == t("main.window_title", name="מחקר חדש")
    assert [r.path for r in app.settings.recents] == [str(path)]
    assert st.load().recents[0].path == str(path)  # persisted, not only in memory
    assert script.kinds() == []  # no dialogs were needed for the happy path


def test_open_missing_path_creates_nothing_and_offers_removing_the_recent(app, script, ws_dir):
    ghost = ws_dir / "לא קיים.rmdb"
    st.add_recent(app.settings, name="רפאים", path=str(ghost))
    script.choices = ["remove"]
    before = listing(ws_dir)
    app.opener.open_path(str(ghost), read_only=False, parent=app.launcher)
    assert app.main is None and app.session is None
    assert listing(ws_dir) == before  # opening never creates a database
    assert not ghost.exists()
    assert script.kinds() == ["choose"] and t("launcher.remove_recent") in script.shown[0][2]
    assert app.settings.recents == []


def test_open_missing_path_not_in_recents_shows_plain_hebrew_error(app, script, ws_dir):
    app.opener.open_path(str(ws_dir / "אין.rmdb"), read_only=False, parent=app.launcher)
    assert script.kinds() == ["error"] and app.main is None
    assert script.shown[0][1] == t("error.not_found")


def test_open_foreign_file_is_refused_and_left_byte_identical(app, script, ws_dir):
    foreign = ws_dir / "זר.rmdb"
    foreign.write_bytes(b"this is not a sqlite database" * 20)
    digest, before = sha(foreign), listing(ws_dir)
    app.opener.open_path(str(foreign), read_only=False, parent=app.launcher)
    assert app.main is None and script.kinds() == ["error"]
    assert sha(foreign) == digest and listing(ws_dir) == before


def test_read_only_open_changes_nothing_on_disk(app, script, workspace_path):
    digest, mtime, before = sha(workspace_path), workspace_path.stat().st_mtime_ns, listing(workspace_path.parent)
    app.opener.open_path(str(workspace_path), read_only=True, parent=app.launcher)
    assert app.session is not None and app.session.read_only
    assert app.main.banner_label.text() == t("common.read_only_banner")
    assert app.main.badge_action.isVisible()
    assert not app.main.backup_action.isEnabled()
    app.close_workspace()
    assert sha(workspace_path) == digest
    assert workspace_path.stat().st_mtime_ns == mtime
    assert listing(workspace_path.parent) == before  # no lock file, journal, backup or audit write


def test_locked_workspace_offers_read_only_and_opens_read_only(app, script, workspace_path):
    holder = ws.open_workspace(workspace_path, read_only=False, actor="אחר")
    try:
        script.choices = ["ro"]
        app.opener.open_path(str(workspace_path), read_only=False, parent=app.launcher)
        assert app.session is not None and app.session.read_only
        assert script.kinds() == ["choose"] and script.shown[0][1] == t("open.locked_text")
    finally:
        holder.close()


def test_declining_the_read_only_offer_opens_nothing(app, script, workspace_path):
    holder = ws.open_workspace(workspace_path, read_only=False, actor="אחר")
    try:
        script.choices = [None]
        app.opener.open_path(str(workspace_path), read_only=False, parent=app.launcher)
        assert app.main is None and app.session is None and app.launcher is not None
    finally:
        holder.close()


def test_network_path_is_refused_quickly_and_offers_a_local_copy_import(app, script, qtbot):
    script.choices = ["import"]
    requested: list[str] = []
    app.opener.import_requested.disconnect(app._on_import_requested)  # the import itself is covered separately
    app.opener.import_requested.connect(requested.append)
    started = time.monotonic()
    app.opener.open_path(UNC, read_only=False, parent=app.launcher)
    assert time.monotonic() - started < 1.5  # refused lexically: the unreachable host was never contacted
    assert requested == [UNC]
    assert t("open.offer_import") in script.shown[0][2]
    assert app.main is None


# --------------------------------------------------------------------------- backup / restore / duplicate / import


def test_backup_creates_a_verified_rmbak_and_records_it(app, script, workspace_path, ws_dir):
    open_rw(app, workspace_path, script)
    dest = ws_dir / "גיבוי"
    script.save_paths = [str(dest)]
    flows.backup_workspace(app, app.session, app.main)
    backup = Path(str(dest) + ".rmbak")
    assert backup.exists()
    summary = bk.read_summary(str(backup))
    assert summary.name == app.session.info.name and summary.uid == app.session.info.uid
    assert script.kinds() == ["info"] and str(dest) in script.shown[0][1]
    assert not [p for p in ws_dir.iterdir() if ".partial-" in p.name or ".creating-" in p.name]


def test_backup_cancelled_in_file_dialog_does_nothing(app, script, workspace_path, ws_dir):
    open_rw(app, workspace_path, script)
    before = listing(ws_dir)
    script.save_paths = [None]
    flows.backup_workspace(app, app.session, app.main)
    assert listing(ws_dir) == before and script.shown == []


def test_backup_is_unavailable_in_a_read_only_session(app, script, workspace_path, ws_dir):
    app.opener.open_path(str(workspace_path), read_only=True, parent=app.launcher)
    before = listing(ws_dir)
    flows.backup_workspace(app, app.session, app.main)
    assert script.shown[0][1] == t("error.read_only") and listing(ws_dir) == before


def test_duplicate_makes_a_separate_workspace_with_a_new_identity(app, script, workspace_path, ws_dir):
    open_rw(app, workspace_path, script)
    dest = ws_dir / "עותק.rmdb"
    script.save_paths = [str(dest)]
    flows.duplicate_workspace(app, app.session, app.main)
    copy = ws.inspect_workspace(str(dest)).info
    assert copy.uid != app.session.info.uid and dest.exists()
    assert sha(workspace_path) != sha(dest)


def test_restore_from_backup_then_open_it(app, script, workspace_path, ws_dir):
    open_rw(app, workspace_path, script)
    backup = ws_dir / "b.rmbak"
    script.save_paths = [str(backup)]
    flows.backup_workspace(app, app.session, app.main)
    app.close_workspace()
    restored = ws_dir / "משוחזר.rmdb"
    script.open_paths = [str(backup)]
    script.save_paths = [str(restored)]
    script.choices = ["open"]
    flows.restore_backup(app, app.launcher)
    assert restored.exists()
    assert app.session is not None and Path(app.session.path) == restored
    assert app.session.info.name == ws.inspect_workspace(str(workspace_path)).info.name


def test_restore_never_overwrites_an_existing_file(app, script, workspace_path, ws_dir):
    open_rw(app, workspace_path, script)
    backup = ws_dir / "b2.rmbak"
    script.save_paths = [str(backup)]
    flows.backup_workspace(app, app.session, app.main)
    app.close_workspace()
    victim = ws_dir / "קיים.rmdb"
    victim.write_bytes(b"precious")
    script.open_paths = [str(backup)]
    script.save_paths = [str(victim)]
    flows.restore_backup(app, app.launcher)
    assert victim.read_bytes() == b"precious"
    assert "error" in script.kinds()


def test_import_snapshot_opens_as_a_marked_local_copy(app, script, workspace_path, ws_dir):
    dest = ws_dir / "יובא.rmdb"
    script.confirms = [True]
    script.save_paths = [str(dest)]
    script.choices = ["open"]
    flows.import_snapshot(app, app.launcher, str(workspace_path))
    assert dest.exists()
    assert app.session is not None and app.session.info.origin == "imported_snapshot"
    assert app.main.banner_label.text() == t("common.snapshot_banner")
    assert sha(workspace_path) != sha(dest)


# --------------------------------------------------------------------------- close / epoch / quit


def test_close_workspace_returns_to_a_neutral_launcher_and_releases_the_lock(app, script, workspace_path):
    open_rw(app, workspace_path, script)
    epoch = app.hub.epoch
    app.close_workspace()
    assert app.main is None and app.session is None
    assert app.launcher is not None and app.launcher.isVisible()
    assert app.hub.epoch > epoch  # in-flight results from the closed workspace are now stale
    assert ws.inspect_workspace(str(workspace_path)).locked is False
    again = ws.open_workspace(workspace_path, read_only=False, actor="x")  # lock was released: writer can reopen
    again.close()
    statuses = {app.launcher.table.item(r, 3).text() for r in range(app.launcher.table.rowCount())}
    assert statuses == {t("launcher.state_unchecked")}  # recents are again inert strings


def test_new_launcher_after_close_lists_the_just_closed_workspace_as_unchecked(app, script, workspace_path):
    open_rw(app, workspace_path, script)
    app.close_workspace()
    table = app.launcher.table
    assert table.rowCount() == 1 and table.item(0, 1).text().replace("\u2066", "").replace("\u2069", "") == str(
        workspace_path
    )


def test_quit_closes_the_session_cleanly(app, script, workspace_path):
    open_rw(app, workspace_path, script)
    app.quit()
    assert app.session is None
    assert ws.inspect_workspace(str(workspace_path)).locked is False
