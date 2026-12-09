"""Workspace overview: identity, mode, actions (backup / duplicate / archive) and recent activity."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import workspace as ws
from researchmanager.i18n import fmt_iso_datetime, has_key, t
from researchmanager.ui import dialogs, flows, icons
from researchmanager.ui.dialogs import LtrLabel, StartLabel


def operation_label(operation: str) -> str:
    key = f"audit.op.{operation}"
    return t(key) if has_key(key) else t("audit.op.unknown")


class OverviewPage(QWidget):
    def __init__(self, controller, session: ws.WorkspaceSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.controller = controller
        self.session = session
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel(t("overview.title"))
        title.setObjectName("heading")
        root.addWidget(title)

        top = QHBoxLayout()
        top.setSpacing(16)
        root.addLayout(top)
        top.addWidget(self._build_details(), 3)
        top.addWidget(self._build_actions(), 2)

        activity_title = QLabel(t("overview.recent_activity"))
        activity_title.setObjectName("subheading")
        root.addWidget(activity_title)
        self.activity = QTableWidget(0, 4)
        self.activity.setHorizontalHeaderLabels(
            [t("overview.col_time"), t("overview.col_actor"), t("overview.col_operation"), t("overview.col_details")]
        )
        self.activity.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.activity.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.activity.setAlternatingRowColors(True)
        self.activity.verticalHeader().hide()
        header = self.activity.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.activity, 1)
        self.refresh()

    def _build_details(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        form = QFormLayout(card)
        form.setContentsMargins(16, 16, 16, 16)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        self.name_label = StartLabel()
        self.name_label.setObjectName("subheading")
        self.path_label = LtrLabel()
        self.uid_label = LtrLabel()
        self.schema_label = StartLabel()
        self.created_label = StartLabel()
        self.mode_label = StartLabel()
        self.origin_label = StartLabel()
        for key, widget in (
            ("overview.name", self.name_label),
            ("overview.path", self.path_label),
            ("overview.uid", self.uid_label),
            ("overview.schema", self.schema_label),
            ("overview.created", self.created_label),
            ("overview.mode", self.mode_label),
            ("overview.origin", self.origin_label),
        ):
            form.addRow(t(key), widget)
        return card

    def _build_actions(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        heading = QLabel(t("overview.actions"))
        heading.setObjectName("subheading")
        layout.addWidget(heading)
        self.backup_button = QPushButton(t("overview.backup"))
        self.backup_button.setIcon(icons.icon("device-floppy", size=20))
        self.backup_button.clicked.connect(lambda: flows.backup_workspace(self.controller, self.session, self))
        self.duplicate_button = QPushButton(t("overview.duplicate"))
        self.duplicate_button.setIcon(icons.icon("copy", size=20))
        self.duplicate_button.clicked.connect(lambda: flows.duplicate_workspace(self.controller, self.session, self))
        self.archive_button = QPushButton()
        self.archive_button.setIcon(icons.icon("archive", size=20))
        self.archive_button.clicked.connect(self._toggle_archive)
        for button in (self.backup_button, self.duplicate_button, self.archive_button):
            button.setMinimumHeight(38)
            layout.addWidget(button)
        self.ro_hint = QLabel(t("overview.ro_action_hint"))
        self.ro_hint.setObjectName("muted")
        self.ro_hint.setWordWrap(True)
        layout.addWidget(self.ro_hint)
        layout.addStretch(1)
        return card

    def refresh(self) -> None:
        info = self.session.info
        self.name_label.setText(info.name)
        self.path_label.setText(str(self.session.path))
        self.uid_label.setText(info.uid)
        self.schema_label.setText(str(info.schema_version))
        self.created_label.setText(fmt_iso_datetime(info.created_at))
        self.mode_label.setText(t("overview.mode_ro") if self.session.read_only else t("overview.mode_rw"))
        self.origin_label.setText(t(f"origin.{info.origin}") if has_key(f"origin.{info.origin}") else t("common.unknown"))
        read_only = self.session.read_only
        for button in (self.backup_button, self.duplicate_button, self.archive_button):
            button.setEnabled(not read_only)
            button.setToolTip(t("overview.ro_action_hint") if read_only else "")
        self.ro_hint.setVisible(read_only)
        self.archive_button.setText(t("overview.unarchive") if info.archived else t("overview.archive"))
        rows = ws.recent_activity(self.session, 50)
        self.activity.setRowCount(len(rows))
        for index, row in enumerate(rows):
            cells = (
                fmt_iso_datetime(row["occurred_at"]),
                row["actor_label"],
                operation_label(row["operation"]),
                row["reason"] or "",
            )
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.activity.setItem(index, column, item)

    def _toggle_archive(self) -> None:
        archived = self.session.info.archived
        if not archived and not dialogs.confirm(self, t("overview.archive_confirm"), yes=t("overview.archive")):
            return
        try:
            ws.set_archived(self.session, not archived)
        except Exception as exc:  # noqa: BLE001
            dialogs.show_error(self, exc)
            return
        self.refresh()
        self.window().refresh_banner()  # type: ignore[attr-defined]
