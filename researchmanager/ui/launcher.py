"""Neutral workspace selector shown at every start.

INERT RECENTS (spec section 4): remembered paths are plain strings. This module never stats, resolves, opens,
enumerates, previews, thumbnails or validates them, starts no workers at construction, and creates no completer,
file-system model, icon provider or watcher. The state column is the fixed text "לא נבדק". Only an explicit
Open/Create/Import/Restore action (handled in flows.py) touches a path, and only the path that was chosen.
tests/test_static_bans.py enforces the banned API list for this module.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAction, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from researchmanager import __version__, app_paths
from researchmanager import settings as settings_mod
from researchmanager.core import workspace as ws
from researchmanager.i18n import fmt_iso_datetime, ltr, t
from researchmanager.services import pathsafety
from researchmanager.ui import dialogs, flows, icons
from researchmanager.ui.dialogs import LtrLabel, LtrLineEdit
from researchmanager.ui.widgets.tables import select_row, selected_row

PATH_ROLE = Qt.ItemDataRole.UserRole
TRANSIENT_ROLE = Qt.ItemDataRole.UserRole + 1


class CreateDialog(QDialog):
    """Name + local folder. Shows the exact file that will be created; classification is purely lexical."""

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle(t("create.title"))
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        hint = QLabel(t("create.hint"))
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        layout.addWidget(hint)
        form = QFormLayout()
        form.setSpacing(12)
        from PySide6.QtWidgets import QLineEdit

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(t("create.name_placeholder"))
        form.addRow(t("create.name"), self.name_edit)
        folder_row = QHBoxLayout()
        self.folder_edit = LtrLineEdit(str(app_paths.default_workspace_dir()))
        folder_row.addWidget(self.folder_edit, 1)
        browse = QPushButton(t("common.browse"))
        browse.clicked.connect(self._browse)
        folder_row.addWidget(browse)
        form.addRow(t("create.folder"), folder_row)
        self.full_path = LtrLabel("")
        form.addRow(t("create.full_path"), self.full_path)
        layout.addLayout(form)
        self.problem = QLabel("")
        self.problem.setWordWrap(True)
        layout.addWidget(self.problem)
        self.buttons = QDialogButtonBox()
        self.ok_button = self.buttons.addButton(t("launcher.create"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok_button.setObjectName("primary")
        self.buttons.addButton(t("common.cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.name_edit.textChanged.connect(self._update)
        self.folder_edit.textChanged.connect(self._update)
        self._update()

    def _browse(self) -> None:
        chosen = dialogs.pick_directory(self, self.controller.settings, "workspace", t("create.folder"))
        self.controller.save_settings()
        if chosen:
            self.folder_edit.setText(chosen)

    def target_path(self) -> str:
        return str(ws.default_workspace_file(self.folder_edit.text().strip(), self.name_edit.text()))

    def _update(self) -> None:
        name, folder = self.name_edit.text().strip(), self.folder_edit.text().strip()
        problem = ""
        valid = bool(name and folder)
        if name and folder:
            path = self.target_path()
            self.full_path.setText(path)
            classification = pathsafety.classify_path(folder)
            if not classification.ok:
                valid = False
                problem = t(
                    f"error.{classification.error_code}",
                    drive=folder[:1],
                )
            elif classification.path_class is pathsafety.PathClass.REMOVABLE:
                problem = t("pathwarn.removable")
        else:
            self.full_path.setText("")
        self.problem.setText(problem)
        self.ok_button.setEnabled(valid)

    def _accept(self) -> None:
        if not self.name_edit.text().strip():
            dialogs.warn(self, t("create.name_required"))
            return
        if not self.folder_edit.text().strip():
            dialogs.warn(self, t("create.folder_required"))
            return
        if dialogs.confirm(
            self, t("create.confirm", path=self.target_path()), yes=t("launcher.create"), default_yes=True
        ):
            self.accept()


class OpenPathDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("openpath.title"))
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(t("openpath.label")))
        self.path_edit = LtrLineEdit()
        layout.addWidget(self.path_edit)
        self.read_only = QCheckBox(t("openpath.read_only"))
        layout.addWidget(self.read_only)
        buttons = QDialogButtonBox()
        self.ok_button = buttons.addButton(t("launcher.open_selected"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok_button.setObjectName("primary")
        self.ok_button.setEnabled(False)
        buttons.addButton(t("common.cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.path_edit.textChanged.connect(lambda text: self.ok_button.setEnabled(bool(text.strip())))

    def value(self) -> tuple[str, bool]:
        return self.path_edit.text().strip().strip('"'), self.read_only.isChecked()


class SettingsDialog(QDialog):
    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QLineEdit

        self.controller = controller
        self.setWindowTitle(t("settings.title"))
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        form = QFormLayout()
        form.setSpacing(12)
        self.theme = QComboBox()
        self.theme.addItem(t("settings.theme_light"), "light")
        self.theme.addItem(t("settings.theme_dark"), "dark")
        self.theme.setCurrentIndex(max(0, self.theme.findData(controller.settings.theme)))
        form.addRow(t("settings.theme"), self.theme)
        self.actor = QLineEdit(controller.settings.actor_label)
        self.actor.setPlaceholderText(t("settings.actor_placeholder"))
        form.addRow(t("settings.actor"), self.actor)
        layout.addLayout(form)
        hint = QLabel(t("settings.actor_hint"))
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addWidget(QLabel(t("settings.local_dir")))
        layout.addWidget(LtrLabel(str(app_paths.local_app_dir())))
        buttons = QDialogButtonBox()
        ok = buttons.addButton(t("common.save"), QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        buttons.addButton(t("common.cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _save(self) -> None:
        s = self.controller.settings
        s.theme = str(self.theme.currentData())
        s.actor_label = self.actor.text().strip()
        try:
            self.controller.save_settings(raise_errors=True)
        except Exception as exc:  # noqa: BLE001
            dialogs.show_error(self, exc)
            return
        self.controller.apply_theme()
        self.accept()


class LauncherWindow(QWidget):
    def __init__(self, controller, preselect_path: str | None = None) -> None:
        super().__init__()
        self.controller = controller
        self._preselect = preselect_path
        self.setWindowTitle(t("launcher.window_title"))
        self.resize(1040, 660)
        self.setMinimumSize(860, 560)
        self.setObjectName("page")
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 24)
        root.setSpacing(16)

        header = QVBoxLayout()
        title = QLabel(t("app.title"))
        title.setObjectName("heading")
        header.addWidget(title)
        subtitle = QLabel(t("app.subtitle"))
        subtitle.setObjectName("muted")
        header.addWidget(subtitle)
        root.addLayout(header)
        intro = QLabel(t("launcher.intro"))
        intro.setWordWrap(True)
        intro.setObjectName("muted")
        root.addWidget(intro)

        content = QHBoxLayout()
        content.setSpacing(16)
        root.addLayout(content, 1)
        content.addWidget(self._build_actions(), 0)
        content.addWidget(self._build_recents(), 1)

        footer = QHBoxLayout()
        version = QLabel(t("app.version", version=__version__))
        version.setObjectName("muted")
        footer.addWidget(version)
        footer.addStretch(1)
        exit_button = QPushButton(t("launcher.exit"))
        exit_button.clicked.connect(self.close)
        footer.addWidget(exit_button)
        root.addLayout(footer)

        controller.recents_changed.connect(self.refresh_recents)
        self.refresh_recents()
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self.table, activated=self._remove_selected)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self.table, activated=self._open_selected)
        QShortcut(QKeySequence(Qt.Key.Key_Enter), self.table, activated=self._open_selected)

    # ------------------------------------------------------------------ construction
    def _build_actions(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(280)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        specs = [
            ("launcher.create", "folder-plus", self._create, True),
            ("launcher.open", "folder-open", self._open_file, False),
            ("launcher.open_path", "link", self._open_by_path, False),
            ("launcher.import", "download", self._import, False),
            ("launcher.restore", "restore", self._restore, False),
        ]
        for key, icon_name, handler, primary in specs:
            button = QPushButton(t(key))
            button.setIcon(icons.icon(icon_name, size=20, color="#FFFFFF" if primary else None, active="#FFFFFF" if primary else None))
            if primary:
                button.setObjectName("primary")
            button.clicked.connect(handler)
            button.setMinimumHeight(40)
            layout.addWidget(button)
        layout.addStretch(1)
        settings_button = QPushButton(t("launcher.settings"))
        settings_button.setIcon(icons.icon("settings", size=20))
        settings_button.clicked.connect(self._settings)
        layout.addWidget(settings_button)
        return card

    def _build_recents(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        title = QLabel(t("launcher.recent_title"))
        title.setObjectName("subheading")
        layout.addWidget(title)
        hint = QLabel(t("launcher.recent_hint"))
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.preselect_note = QLabel(t("launcher.preselected"))
        self.preselect_note.setWordWrap(True)
        self.preselect_note.hide()
        layout.addWidget(self.preselect_note)

        self.stack = QStackedWidget()
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            [t("launcher.col_name"), t("launcher.col_path"), t("launcher.col_last_opened"), t("launcher.col_state")]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 160)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.itemDoubleClicked.connect(lambda _item: self._open_selected())
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.stack.addWidget(self.table)
        self.empty = QLabel(t("launcher.recent_empty"))
        self.empty.setObjectName("muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.stack.addWidget(self.empty)
        layout.addWidget(self.stack, 1)

        row = QHBoxLayout()
        self.open_button = QPushButton(t("launcher.open_selected"))
        self.open_button.setObjectName("primary")
        self.open_button.clicked.connect(self._open_selected)
        row.addWidget(self.open_button)
        self.open_ro_button = QPushButton(t("launcher.open_selected_ro"))
        self.open_ro_button.clicked.connect(lambda: self._open_selected(read_only=True))
        row.addWidget(self.open_ro_button)
        self.remove_button = QPushButton(t("launcher.remove_recent"))
        self.remove_button.clicked.connect(self._remove_selected)
        row.addWidget(self.remove_button)
        row.addStretch(1)
        self.clear_button = QPushButton(t("launcher.clear_history"))
        self.clear_button.clicked.connect(self._clear_history)
        row.addWidget(self.clear_button)
        layout.addLayout(row)
        return card

    # ------------------------------------------------------------------ recents (inert strings only)
    def refresh_recents(self) -> None:
        recents = self.controller.settings.recents
        rows: list[tuple[str, str, str, bool]] = []
        if self._preselect:
            rows.append((os.path.splitext(os.path.basename(self._preselect))[0], self._preselect, "", True))
        rows.extend((r.name, r.path, fmt_iso_datetime(r.last_opened) if r.last_opened else "", False) for r in recents)
        self.table.setRowCount(len(rows))
        for index, (name, path, opened, transient) in enumerate(rows):
            name_item = QTableWidgetItem(name)
            name_item.setData(PATH_ROLE, path)
            name_item.setData(TRANSIENT_ROLE, transient)
            path_item = QTableWidgetItem(ltr(path))
            path_item.setToolTip(ltr(path))
            path_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            state_item = QTableWidgetItem(t("launcher.state_unchecked"))
            for column, item in enumerate((name_item, path_item, QTableWidgetItem(opened), state_item)):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(index, column, item)
        self.preselect_note.setVisible(bool(self._preselect))
        self.stack.setCurrentIndex(0 if rows else 1)
        if rows:
            select_row(self.table, 0)
        self._update_buttons()
        self.clear_button.setEnabled(bool(recents) or bool(self.controller.settings.last_dirs))

    def _selected_row(self) -> int | None:
        return selected_row(self.table)

    def select_row(self, row: int) -> None:
        select_row(self.table, row)

    def _selected(self) -> tuple[str, bool] | None:
        row = self._selected_row()
        if row is None or self.table.item(row, 0) is None:
            return None
        item = self.table.item(row, 0)
        return str(item.data(PATH_ROLE)), bool(item.data(TRANSIENT_ROLE))

    def _selected_path(self) -> str | None:
        sel = self._selected()
        return sel[0] if sel else None

    def _update_buttons(self) -> None:
        has = self._selected() is not None
        sel = self._selected()
        self.open_button.setEnabled(has)
        self.open_ro_button.setEnabled(has)
        self.remove_button.setEnabled(has and not (sel and sel[1]))

    # ------------------------------------------------------------------ actions
    def _open_selected(self, *, read_only: bool = False) -> None:
        path = self._selected_path()
        if path:
            self.controller.opener.open_path(path, read_only=read_only, parent=self)

    def _remove_selected(self) -> None:
        sel = self._selected()
        if not sel or sel[1]:
            return
        path = sel[0]
        name = self.table.item(self._selected_row() or 0, 0).text()
        if dialogs.confirm(self, t("launcher.remove_confirm", name=name), yes=t("common.remove")):
            settings_mod.remove_recent(self.controller.settings, path)
            self.controller.save_settings()
            self.refresh_recents()

    def _clear_history(self) -> None:
        if dialogs.confirm(self, t("launcher.clear_confirm"), yes=t("launcher.clear_history")):
            settings_mod.clear_history(self.controller.settings)
            self._preselect = None
            self.controller.save_settings()
            self.refresh_recents()

    def _context_menu(self, pos: QPoint) -> None:
        if self._selected() is None:
            return
        menu = QMenu(self)
        open_action = QAction(t("launcher.open_selected"), menu)
        open_action.triggered.connect(lambda: self._open_selected())
        menu.addAction(open_action)
        ro_action = QAction(t("launcher.open_selected_ro"), menu)
        ro_action.triggered.connect(lambda: self._open_selected(read_only=True))
        menu.addAction(ro_action)
        copy_action = QAction(t("common.copy_path"), menu)
        copy_action.triggered.connect(self._copy_path)
        menu.addAction(copy_action)
        remove_action = QAction(t("launcher.remove_recent"), menu)
        remove_action.triggered.connect(self._remove_selected)
        menu.addAction(remove_action)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _copy_path(self) -> None:
        path = self._selected_path()
        if path:
            QGuiApplication.clipboard().setText(path)  # raw value: no bidi isolates in the clipboard

    def _create(self) -> None:
        dialog = CreateDialog(self.controller, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.controller.opener.create(dialog.target_path(), dialog.name_edit.text().strip(), self)

    def _open_file(self) -> None:
        path = dialogs.pick_open_file(
            self, self.controller.settings, "workspace", t("open.choose_ws_file"), t("open.file_filter")
        )
        self.controller.save_settings()
        if path:
            self.controller.opener.open_path(path, read_only=False, parent=self)

    def _open_by_path(self) -> None:
        dialog = OpenPathDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            path, read_only = dialog.value()
            if path:
                self.controller.opener.open_path(path, read_only=read_only, parent=self)

    def _import(self, source: str | None = None) -> None:
        flows.import_snapshot(self.controller, self, source if isinstance(source, str) else None)

    def _restore(self) -> None:
        flows.restore_backup(self.controller, self)

    def _settings(self) -> None:
        SettingsDialog(self.controller, self).exec()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self.controller.on_launcher_closed()
        super().closeEvent(event)
