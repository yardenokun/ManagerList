"""User flows that connect dialogs to core operations running in worker threads.

Every operation here starts from an explicit user action (Create / Open / Import / Restore / Backup / Duplicate).
Blocking disk work runs through the WorkerHub behind a cancellable busy dialog; the GUI thread never waits on
the disk. Results that arrive after cancel/abandon or a workspace switch are discarded (``on_stale``).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from researchmanager import BACKUP_EXT, WORKSPACE_EXT
from researchmanager import settings as settings_mod
from researchmanager.core import workspace as ws
from researchmanager.errors import Cancelled, WorkspaceError
from researchmanager.i18n import fmt_bytes, fmt_iso_datetime, ltr, t
from researchmanager.services import backup as bk
from researchmanager.services import pathsafety
from researchmanager.ui import dialogs
from researchmanager.ui.workers import JobContext

if TYPE_CHECKING:
    from researchmanager.ui.app import AppController


@dataclass
class Outcome:
    status: str  # ok | error | cancelled | abandoned | busy
    value: object = None
    error: BaseException | None = None


def run_with_busy(
    controller: AppController,
    parent: QWidget | None,
    message: str,
    fn: Callable[[JobContext], object],
    *,
    pool: str = "io",
    determinate: bool = False,
    key: str | None = None,
    on_stale: Callable[[object], None] | None = None,
) -> Outcome:
    """Run *fn* in a worker behind a modal busy dialog; returns when it finished, failed or was abandoned."""
    box: dict[str, object] = {}
    dlg = dialogs.BusyDialog(parent, message, determinate=determinate)

    def _done(value: object) -> None:
        box["v"] = value
        dlg.finish()

    def _error(exc: BaseException) -> None:
        box["e"] = exc
        dlg.finish()

    job = controller.hub.submit(
        fn, pool=pool, on_done=_done, on_error=_error, on_progress=dlg.set_progress, on_stale=on_stale, key=key
    )
    if job is None:
        return Outcome("busy")
    dlg.bind(job)
    dlg.start_timer()
    dlg.exec()
    if dlg.abandoned:
        return Outcome("abandoned")
    if "e" in box:
        exc = box["e"]
        assert isinstance(exc, BaseException)  # noqa: S101
        return Outcome("cancelled" if isinstance(exc, Cancelled) else "error", error=exc)
    if job.token.cancelled:
        if on_stale is not None and "v" in box:
            on_stale(box["v"])  # e.g. close a session that opened after the user pressed cancel
        return Outcome("cancelled")
    return Outcome("ok", value=box.get("v"))


def _report(parent: QWidget | None, outcome: Outcome) -> None:
    if outcome.status == "error" and outcome.error is not None:
        dialogs.show_error(parent, outcome.error)
    elif outcome.status == "busy":
        dialogs.info(parent, t("common.working"))


def _close_stale_session(value: object) -> None:
    close = getattr(value, "close", None)
    if callable(close):
        close()


# --------------------------------------------------------------------------- open / create


class WorkspaceOpener(QObject):
    """Explicit Create/Open flows. Emits ``opened(session)`` once a session is ready."""

    opened = Signal(object)
    import_requested = Signal(str)

    def __init__(self, controller: AppController) -> None:
        super().__init__(controller)
        self.controller = controller

    # ------------------------------------------------------------------ open
    def open_path(self, path: str, *, read_only: bool, parent: QWidget | None) -> None:
        controller = self.controller
        out = run_with_busy(
            controller, parent, t("launcher.checking"), lambda ctx: ws.inspect_workspace(path), key="open"
        )
        if out.status != "ok":
            if out.status == "error":
                self._explain_failure(parent, path, out.error)
            else:
                _report(parent, out)
            return
        inspection = out.value
        assert isinstance(inspection, ws.Inspection)  # noqa: S101
        info = inspection.info
        want_ro = read_only
        allow_migration = False

        if inspection.must_be_read_only:
            dialogs.info(parent, t("open.newer_text"))
            want_ro = True
        elif inspection.verdict is ws.Verdict.NEEDS_MIGRATION and not want_ro:
            backup = ws.planned_migration_backup(path, inspection)
            from_v = info.schema_version if info else 0
            choice = dialogs.choose(
                parent,
                t("open.migrate_text", from_v=from_v, to_v=inspection.latest_version, backup=str(backup)),
                [(t("open.migrate_ok"), "migrate"), (t("open.migrate_ro"), "ro")],
                title=t("open.migrate_title"),
            )
            if choice is None:
                return
            want_ro = choice == "ro"
            allow_migration = choice == "migrate"
        if info is not None and info.archived and not want_ro:
            choice = dialogs.choose(
                parent,
                t("open.archived_text"),
                [(t("open.open_ro"), "ro"), (t("open.open_rw"), "rw")],
            )
            if choice is None:
                return
            want_ro = choice == "ro"
        if not want_ro and inspection.locked:
            choice = dialogs.choose(parent, t("open.locked_text"), [(t("open.open_ro"), "ro")])
            if choice is None:
                return
            want_ro = True
        self._do_open(path, want_ro, allow_migration, parent)

    def _do_open(self, path: str, read_only: bool, allow_migration: bool, parent: QWidget | None) -> None:
        controller = self.controller
        actor = controller.settings.effective_actor()
        out = run_with_busy(
            controller,
            parent,
            t("launcher.opening"),
            lambda ctx: ws.open_workspace(
                path, read_only=read_only, actor=actor, allow_migration=allow_migration, progress=ctx.progress
            ),
            pool="db_bg",
            determinate=allow_migration,
            key="open",
            on_stale=_close_stale_session,
        )
        if out.status == "error":
            error = out.error
            if isinstance(error, WorkspaceError) and error.code in ("locked", "dir_not_writable") and not read_only:
                text = t("open.locked_text") if error.code == "locked" else t("open.dir_ro_text")
                if dialogs.choose(parent, text, [(t("open.open_ro"), "ro")]) == "ro":
                    self._do_open(path, True, False, parent)
                return
            self._explain_failure(parent, path, error)
            return
        if out.status != "ok":
            _report(parent, out)
            return
        session = out.value
        assert isinstance(session, ws.WorkspaceSession)  # noqa: S101
        session.adopt_thread()
        controller.hub.bump_epoch()
        settings_mod.add_recent(
            controller.settings, name=session.info.name or Path(path).stem, path=path, workspace_uid=session.info.uid
        )
        controller.save_settings()
        self.opened.emit(session)

    def _explain_failure(self, parent: QWidget | None, path: str, error: BaseException | None) -> None:
        if not isinstance(error, WorkspaceError):
            dialogs.show_error(parent, error or t("error.unexpected"))
            return
        text = error.user_message()
        options: list[tuple[str, object]] = []
        if error.code in ("unsafe_network", "unsafe_sync"):
            options.append((t("open.offer_import"), "import"))
        in_recents = any(
            os.path.normcase(os.path.normpath(r.path)) == os.path.normcase(os.path.normpath(path))
            for r in self.controller.settings.recents
        )
        if in_recents and error.code in ("not_found", "access_denied", "drive_missing", "io"):
            options.append((t("launcher.remove_recent"), "remove"))
        if not options:
            dialogs.show_error(parent, error)
            return
        choice = dialogs.choose(parent, text, options, title=t("common.error_title"), cancel_label=t("common.close"))
        if choice == "import":
            self.import_requested.emit(path)
        elif choice == "remove":
            settings_mod.remove_recent(self.controller.settings, path)
            self.controller.save_settings()
            self.controller.recents_changed.emit()

    # ------------------------------------------------------------------ create
    def create(self, path: str, name: str, parent: QWidget | None) -> None:
        controller = self.controller
        actor = controller.settings.effective_actor()
        out = run_with_busy(
            controller,
            parent,
            t("create.working"),
            lambda ctx: ws.create_workspace(path, name, actor=actor, make_parents=True),
            key="create",
        )
        if out.status != "ok":
            _report(parent, out)
            return
        self.open_path(path, read_only=False, parent=parent)


# --------------------------------------------------------------------------- backup / duplicate


def backup_workspace(controller: AppController, session: ws.WorkspaceSession, parent: QWidget | None) -> None:
    if session.read_only:
        dialogs.info(parent, t("error.read_only"))
        return
    default = bk.default_backup_name(session.info.name or "workspace")
    dest = dialogs.pick_save_file(
        parent, controller.settings, "backup", t("backup.choose_dest"), default, f"{t('open.backup_filter')}"
    )
    controller.save_settings()
    if not dest:
        return
    if not dest.lower().endswith(BACKUP_EXT):
        dest += BACKUP_EXT
    src = str(session.path)
    actor = session.actor
    out = run_with_busy(
        controller,
        parent,
        t("backup.working"),
        lambda ctx: bk.copy_workspace(
            src, dest, kind=bk.CopyKind.BACKUP, actor=actor, progress=ctx.progress, cancel=ctx.cancel
        ),
        pool="db_bg",
        determinate=True,
        key=f"backup:{session.info.uid}",
    )
    if out.status != "ok":
        _report(parent, out)
        return
    ws.record_backup(session, os.path.basename(dest))
    dialogs.info(parent, t("backup.done", path=dest), title=t("backup.title"))


def duplicate_workspace(controller: AppController, session: ws.WorkspaceSession, parent: QWidget | None) -> None:
    if session.read_only:
        dialogs.info(parent, t("error.read_only"))
        return
    new_name = t("duplicate.default_name", name=session.info.name)
    default = pathsafety.safe_file_stem(new_name) + WORKSPACE_EXT
    dest = dialogs.pick_save_file(
        parent, controller.settings, "workspace", t("duplicate.choose_dest"), default, t("open.file_filter")
    )
    controller.save_settings()
    if not dest:
        return
    if not dest.lower().endswith(WORKSPACE_EXT):
        dest += WORKSPACE_EXT
    src, actor = str(session.path), session.actor
    out = run_with_busy(
        controller,
        parent,
        t("backup.working"),
        lambda ctx: bk.copy_workspace(
            src, dest, kind=bk.CopyKind.DUPLICATE, new_name=new_name, actor=actor,
            progress=ctx.progress, cancel=ctx.cancel,
        ),
        pool="db_bg",
        determinate=True,
        key=f"duplicate:{session.info.uid}",
    )
    if out.status != "ok":
        _report(parent, out)
        return
    dialogs.info(parent, t("duplicate.done", path=dest), title=t("duplicate.title"))


# --------------------------------------------------------------------------- restore / import


class _RestoreDialog(QDialog):
    def __init__(self, parent: QWidget | None, summary: bk.Summary) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("restore.title"))
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        label = QLabel(
            t(
                "restore.preview",
                name=summary.name,
                uid=ltr(summary.uid),
                created=fmt_iso_datetime(summary.created_at),
                schema=summary.schema_version,
                size=fmt_bytes(summary.size),
            )
        )
        label.setWordWrap(True)
        layout.addWidget(label)
        self.keep_uid = QCheckBox(t("restore.keep_uid"))
        self.keep_uid.setChecked(True)
        layout.addWidget(self.keep_uid)
        buttons = QDialogButtonBox()
        ok = buttons.addButton(t("restore.title"), QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        buttons.addButton(t("common.cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def _after_copy(controller: AppController, parent: QWidget | None, message: str, result: bk.CopyResult) -> None:
    choice = dialogs.choose(
        parent, message, [(t("flow.open_it"), "open")], title=t("common.info_title"), cancel_label=t("common.close")
    )
    if choice == "open":
        controller.opener.open_path(str(result.path), read_only=False, parent=parent)


def restore_backup(controller: AppController, parent: QWidget | None) -> None:
    source = dialogs.pick_open_file(
        parent, controller.settings, "restore", t("restore.choose_file"), t("open.backup_filter")
    )
    controller.save_settings()
    if not source:
        return
    out = run_with_busy(controller, parent, t("launcher.checking"), lambda ctx: bk.read_summary(source))
    if out.status != "ok":
        if out.status == "error":
            dialogs.show_error(parent, out.error or t("error.unexpected"))
        return
    summary = out.value
    assert isinstance(summary, bk.Summary)  # noqa: S101
    dialog = _RestoreDialog(parent, summary)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    keep_uid = dialog.keep_uid.isChecked()
    default = pathsafety.safe_file_stem(summary.name or "workspace") + WORKSPACE_EXT
    dest = dialogs.pick_save_file(
        parent, controller.settings, "workspace", t("restore.choose_dest"), default, t("open.file_filter")
    )
    controller.save_settings()
    if not dest:
        return
    if not dest.lower().endswith(WORKSPACE_EXT):
        dest += WORKSPACE_EXT
    actor = controller.settings.effective_actor()
    out = run_with_busy(
        controller,
        parent,
        t("restore.working"),
        lambda ctx: bk.copy_workspace(
            source, dest, kind=bk.CopyKind.RESTORE, new_uid=not keep_uid, actor=actor,
            progress=ctx.progress, cancel=ctx.cancel,
        ),
        pool="db_bg",
        determinate=True,
        key="restore",
    )
    if out.status != "ok":
        _report(parent, out)
        return
    result = out.value
    assert isinstance(result, bk.CopyResult)  # noqa: S101
    _after_copy(controller, parent, t("restore.done", path=str(result.path)), result)


def import_snapshot(controller: AppController, parent: QWidget | None, source: str | None = None) -> None:
    if source is None:
        source = dialogs.pick_open_file(
            parent, controller.settings, "import", t("import.choose_file"), t("open.file_filter")
        )
        controller.save_settings()
        if not source:
            return
    if not dialogs.confirm(parent, t("import.explain"), title=t("import.title"), yes=t("common.next"), default_yes=True):
        return
    out = run_with_busy(controller, parent, t("launcher.checking"), lambda ctx: bk.read_summary(source))
    if out.status != "ok":
        if out.status == "error":
            dialogs.show_error(parent, out.error or t("error.unexpected"))
        return
    summary = out.value
    assert isinstance(summary, bk.Summary)  # noqa: S101
    default = pathsafety.safe_file_stem(summary.name or "workspace") + WORKSPACE_EXT
    dest = dialogs.pick_save_file(
        parent, controller.settings, "workspace", t("import.choose_dest"), default, t("open.file_filter")
    )
    controller.save_settings()
    if not dest:
        return
    if not dest.lower().endswith(WORKSPACE_EXT):
        dest += WORKSPACE_EXT
    actor = controller.settings.effective_actor()
    out = run_with_busy(
        controller,
        parent,
        t("import.working"),
        lambda ctx: bk.copy_workspace(
            source, dest, kind=bk.CopyKind.IMPORT_SNAPSHOT, actor=actor, progress=ctx.progress, cancel=ctx.cancel
        ),
        pool="db_bg",
        determinate=True,
        key="import",
    )
    if out.status != "ok":
        _report(parent, out)
        return
    result = out.value
    assert isinstance(result, bk.CopyResult)  # noqa: S101
    _after_copy(controller, parent, t("import.done", path=str(result.path)), result)

