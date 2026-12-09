"""ClassificationPage: placeholder until implemented (replaced wholesale by the real page)."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from researchmanager.core import workspace as ws
from researchmanager.i18n import t


class ClassificationPage(QWidget):
    def __init__(self, controller, session: ws.WorkspaceSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.controller = controller
        self.session = session
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel(t("nav.classification"))
        title.setObjectName("heading")
        layout.addWidget(title)
        note = QLabel(t("common.coming_soon"))
        note.setObjectName("muted")
        layout.addWidget(note)
        layout.addStretch(1)
