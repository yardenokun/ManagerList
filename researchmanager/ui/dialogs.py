"""Hebrew message boxes, busy dialog and explicit-start-directory file dialogs.

File dialogs here are the ONLY place that opens QFileDialog. Each call needs an explicit start directory:
remembered directories are used only if they classify as a local fixed drive lexically/by drive letter
(no I/O on the directory itself). Otherwise browsing starts at a known local location.
The native Windows dialog is used (no Qt sidebar/history restored from the shared QtProject registry key).
"""

from __future__ import annotations

import os

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager import app_paths
from researchmanager import settings as settings_mod
from researchmanager.errors import RMError
from researchmanager.i18n import t
from researchmanager.services import pathsafety
from researchmanager.ui.workers import Job

STILL_WORKING_MS = 8000


# --------------------------------------------------------------------------- message boxes


def _box(parent: QWidget | None, icon: QMessageBox.Icon, title: str, text: str) -> QMessageBox:
    box = QMessageBox(parent)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(text)
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return box


def info(parent: QWidget | None, text: str, *, title: str | None = None) -> None:
    box = _box(parent, QMessageBox.Icon.Information, title or t("common.info_title"), text)
    box.addButton(t("common.ok"), QMessageBox.ButtonRole.AcceptRole)
    box.exec()


def warn(parent: QWidget | None, text: str, *, title: str | None = None) -> None:
    box = _box(parent, QMessageBox.Icon.Warning, title or t("common.warning_title"), text)
    box.addButton(t("common.ok"), QMessageBox.ButtonRole.AcceptRole)
    box.exec()


def confirm(
    parent: QWidget | None,
    text: str,
    *,
    title: str | None = None,
    yes: str | None = None,
    no: str | None = None,
    default_yes: bool = False,
) -> bool:
    box = _box(parent, QMessageBox.Icon.Question, title or t("common.confirm_title"), text)
    yes_btn = box.addButton(yes or t("common.yes"), QMessageBox.ButtonRole.YesRole)
    no_btn = box.addButton(no or t("common.no"), QMessageBox.ButtonRole.NoRole)
    box.setDefaultButton(yes_btn if default_yes else no_btn)
    box.setEscapeButton(no_btn)
    box.exec()
    return box.clickedButton() is yes_btn


def choose(
    parent: QWidget | None,
    text: str,
    options: list[tuple[str, object]],
    *,
    title: str | None = None,
    default: int = 0,
    cancel_value: object = None,
    cancel_label: str | None = None,
) -> object:
    """Show custom Hebrew buttons; returns the chosen value, or *cancel_value* for the cancel button/Esc."""
    box = _box(parent, QMessageBox.Icon.Question, title or t("common.confirm_title"), text)
    buttons = []
    for label, value in options:
        buttons.append((box.addButton(label, QMessageBox.ButtonRole.ActionRole), value))
    cancel_btn = box.addButton(cancel_label or t("common.cancel"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(buttons[default][0])
    box.setEscapeButton(cancel_btn)
    box.exec()
    clicked = box.clickedButton()
    for button, value in buttons:
        if clicked is button:
            return value
    return cancel_value


def show_error(parent: QWidget | None, error: BaseException | str, *, title: str | None = None) -> None:
    """Hebrew error with optional technical details; never a raw traceback."""
    if isinstance(error, RMError):
        text = error.user_message()
        detail = error.detail or ""
    elif isinstance(error, str):
        text, detail = error, ""
    else:
        text = t("error.unexpected")
        detail = f"{type(error).__name__}: {error}"
    box = _box(parent, QMessageBox.Icon.Warning, title or t("common.error_title"), text)
    box.addButton(t("common.ok"), QMessageBox.ButtonRole.AcceptRole)
    if detail:
        box.setDetailedText(detail)
    box.exec()


# --------------------------------------------------------------------------- busy dialog


class BusyDialog(QDialog):
    """Modal progress dialog with Cancel; offers 'stop waiting' if the operation takes too long."""

    def __init__(self, parent: QWidget | None, message: str, *, determinate: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("common.working"))
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self.setMinimumWidth(420)
        self._job: Job | None = None
        self.abandoned = False
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        self._label = QLabel(message)
        self._label.setWordWrap(True)
        layout.addWidget(self._label)
        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        if determinate:
            self._bar.setRange(0, 100)
        else:
            self._bar.setRange(0, 0)
        layout.addWidget(self._bar)
        self._slow = QLabel(t("common.still_working"))
        self._slow.setObjectName("muted")
        self._slow.setWordWrap(True)
        self._slow.hide()
        layout.addWidget(self._slow)
        row = QHBoxLayout()
        row.addStretch(1)
        self._cancel = QPushButton(t("common.cancel"))
        self._cancel.clicked.connect(self._on_cancel)
        row.addWidget(self._cancel)
        self._abandon = QPushButton(t("common.abandon"))
        self._abandon.clicked.connect(self._on_abandon)
        self._abandon.hide()
        row.addWidget(self._abandon)
        layout.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._show_slow)

    def bind(self, job: Job | None) -> None:
        self._job = job

    def start_timer(self) -> None:
        self._timer.start(STILL_WORKING_MS)

    def set_progress(self, done: int, total: int) -> None:
        if total > 0 and self._bar.maximum() > 0:
            self._bar.setValue(int(done * 100 / total))

    def _show_slow(self) -> None:
        self._slow.show()
        self._abandon.show()

    def _on_cancel(self) -> None:
        self._cancel.setEnabled(False)
        if self._job is not None:
            self._job.cancel()

    def _on_abandon(self) -> None:
        self.abandoned = True
        if self._job is not None:
            self._job.abandon()
        self.reject()

    def finish(self) -> None:
        self._timer.stop()
        if self.isVisible():
            self.accept()

    def reject(self) -> None:  # Esc behaves like Cancel; it never silently drops a running job
        if self.abandoned:
            super().reject()
        else:
            self._on_cancel()


# --------------------------------------------------------------------------- widgets


class LtrLineEdit(QLineEdit):
    """Editor for paths, ids and e-mail addresses: left-to-right, no completer."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.setProperty("rm_ltr", True)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)


class StartLabel(QLabel):
    """Label that is always start-aligned (right edge in this RTL application), whatever its content.

    Qt decides AlignLeading from the first strong character of plain text, so digit-only or Latin-only values
    would otherwise jump to the left edge next to Hebrew values.
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt override
        super().setText(text)
        horizontal = Qt.AlignmentFlag.AlignLeft if _is_rtl(text) else Qt.AlignmentFlag.AlignRight
        self.setAlignment(horizontal | Qt.AlignmentFlag.AlignVCenter)


def _is_rtl(text: str) -> bool:
    """Qt's rule for plain text: the first strong (letter) character decides; digits/punctuation are neutral."""
    for ch in text:
        if "\u0590" <= ch <= "\u08ff":
            return True
        if ch.isalpha():
            return False
    return False


class LtrLabel(QLabel):
    """Read-only display of a path/id: LTR paragraph direction; the raw value stays copy-safe."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.setProperty("rm_ltr", True)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setWordWrap(True)


# --------------------------------------------------------------------------- file dialogs


def start_dir(settings: settings_mod.Settings, kind: str) -> str:
    """A safe starting directory for a native file dialog.

    The remembered directory is used only if its *drive* is a local fixed drive (checked lexically and via
    the drive letter's device mapping). The directory itself is not touched.
    """
    remembered = settings.last_dirs.get(kind) or settings.last_dirs.get("workspace")
    if remembered:
        classification = pathsafety.classify_path(remembered)
        if classification.path_class is pathsafety.PathClass.LOCAL:
            return remembered
    default = app_paths.default_workspace_dir()
    if os.path.isdir(default):
        return str(default)
    return str(app_paths.user_home())


def _remember(settings: settings_mod.Settings, kind: str, chosen: str, *, is_dir: bool) -> None:
    directory = chosen if is_dir else os.path.dirname(chosen)
    settings_mod.remember_dir(settings, kind, directory)


def pick_open_file(
    parent: QWidget | None, settings: settings_mod.Settings, kind: str, title: str, name_filter: str
) -> str | None:
    path, _ = QFileDialog.getOpenFileName(
        parent, title, start_dir(settings, kind), f"{name_filter};;{t('common.all_files')} (*.*)",
        "", QFileDialog.Option.DontResolveSymlinks,
    )
    if not path:
        return None
    path = os.path.normpath(path)
    _remember(settings, kind, path, is_dir=False)
    return path


def pick_save_file(
    parent: QWidget | None,
    settings: settings_mod.Settings,
    kind: str,
    title: str,
    default_name: str,
    name_filter: str,
) -> str | None:
    initial = os.path.join(start_dir(settings, kind), default_name)
    path, _ = QFileDialog.getSaveFileName(
        parent, title, initial, name_filter, "",
        QFileDialog.Option.DontResolveSymlinks | QFileDialog.Option.DontConfirmOverwrite,
    )
    if not path:
        return None
    path = os.path.normpath(path)
    _remember(settings, kind, path, is_dir=False)
    return path


def pick_directory(parent: QWidget | None, settings: settings_mod.Settings, kind: str, title: str) -> str | None:
    path = QFileDialog.getExistingDirectory(
        parent, title, start_dir(settings, kind),
        QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks,
    )
    if not path:
        return None
    path = os.path.normpath(path)
    _remember(settings, kind, path, is_dir=True)
    return path
