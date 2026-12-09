"""Debounced search field. Emits normalized-later text; matching itself is done by the caller."""

from __future__ import annotations

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QLineEdit, QWidget

from researchmanager.i18n import t
from researchmanager.ui import icons

DEBOUNCE_MS = 200


class SearchBox(QLineEdit):
    """``query_changed(str)`` fires once typing pauses (or at once on clear / Enter / ``flush``)."""

    query_changed = Signal(str)

    def __init__(self, placeholder: str | None = None, parent: QWidget | None = None, *, debounce_ms: int = DEBOUNCE_MS) -> None:
        super().__init__(parent)
        self.setPlaceholderText(placeholder or t("widgets.search_placeholder"))
        self.setAccessibleName(t("widgets.search_accessible"))
        self.setClearButtonEnabled(True)
        self.setMinimumWidth(220)
        self._search_action = self.addAction(icons.icon("search", size=18), QLineEdit.ActionPosition.LeadingPosition)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(debounce_ms)
        self._timer.timeout.connect(self._emit)
        self.textChanged.connect(self._on_text)
        self.returnPressed.connect(self.flush)

    def _on_text(self, text: str) -> None:
        if not text:
            self.flush()
        else:
            self._timer.start()

    def _emit(self) -> None:
        self.query_changed.emit(self.text())

    def flush(self) -> None:
        """Emit the current text right now (tests and Enter use this)."""
        self._timer.stop()
        self._emit()

    def refresh_icons(self) -> None:
        self._search_action.setIcon(icons.icon("search", size=18))
