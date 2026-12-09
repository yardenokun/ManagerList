"""Centered placeholder shown instead of an empty table or list ("nothing here yet" / "no matches")."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from researchmanager.ui import icons


class EmptyState(QWidget):
    """Icon, title, optional hint and optional primary action. All texts are passed in already translated."""

    action_clicked = Signal()

    def __init__(
        self,
        title: str = "",
        hint: str = "",
        action_text: str = "",
        *,
        icon_name: str = "circle-dashed",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 32, 24, 32)
        layout.setSpacing(10)
        layout.addStretch(1)
        self.icon_label = QLabel()
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.icon_label)
        self.title_label = QLabel()
        self.title_label.setObjectName("subheading")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        self.hint_label = QLabel()
        self.hint_label.setObjectName("muted")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.hint_label)
        self.action_button = QPushButton()
        self.action_button.setObjectName("primary")
        self.action_button.clicked.connect(self.action_clicked)
        layout.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(2)
        self.set_texts(title, hint, action_text)
        self.refresh_icon()

    def set_texts(self, title: str, hint: str = "", action_text: str = "") -> None:
        self.title_label.setText(title)
        self.hint_label.setText(hint)
        self.hint_label.setVisible(bool(hint))
        self.action_button.setText(action_text)
        self.action_button.setVisible(bool(action_text))

    def set_icon_name(self, name: str) -> None:
        self._icon_name = name
        self.refresh_icon()

    def refresh_icon(self) -> None:
        self.icon_label.setPixmap(icons.icon(self._icon_name, size=48).pixmap(48, 48))

    def set_action_enabled(self, enabled: bool) -> None:
        self.action_button.setEnabled(enabled)
