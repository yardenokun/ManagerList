"""Small input widgets shared by every editor: nullable ISO date, data-bound combo box."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import QComboBox, QDateEdit, QHBoxLayout, QToolButton, QWidget

from researchmanager.i18n import t
from researchmanager.ui import icons

DATE_FORMAT = "dd/MM/yyyy"
_MIN_DATE = QDate(1900, 1, 1)
_MAX_DATE = QDate(2200, 12, 31)


class NullableDateEdit(QWidget):
    """Date field that can be empty. Value in/out is an ISO ``YYYY-MM-DD`` string or ``None``.

    Empty shows "ללא תאריך" (the minimum date acts as the empty marker, so 01/01/1900 is not selectable).
    """

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.edit = QDateEdit()
        # Qt reverses the sections of a QDateTimeEdit under an RTL layout ("2026/12/09"). The field is forced to LTR
        # *before* the format is set so it reads dd/MM/yyyy as the spec requires; the calendar popup stays RTL.
        self.edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.edit.setProperty("rm_ltr", True)
        self.edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.edit.setCalendarPopup(True)
        self.edit.setDisplayFormat(DATE_FORMAT)
        self.edit.setDateRange(_MIN_DATE, _MAX_DATE)
        self.edit.setSpecialValueText(t("common.no_date"))
        self.edit.setAccessibleName(t("widgets.pick_date"))
        self.edit.setDate(_MIN_DATE)
        self.edit.dateChanged.connect(lambda _d: self.changed.emit())
        layout.addWidget(self.edit, 1)
        self.clear_button = QToolButton()
        self.clear_button.setIcon(icons.icon("x", size=16))
        self.clear_button.setToolTip(t("widgets.clear_date"))
        self.clear_button.setAccessibleName(t("widgets.clear_date"))
        self.clear_button.setAutoRaise(True)
        self.clear_button.clicked.connect(self.clear)
        layout.addWidget(self.clear_button)
        self.setFocusProxy(self.edit)

    def date_iso(self) -> str | None:
        date = self.edit.date()
        return None if date == _MIN_DATE else date.toString("yyyy-MM-dd")

    def set_date_iso(self, iso: str | None) -> None:
        date = QDate.fromString(iso[:10], "yyyy-MM-dd") if iso else QDate()
        self.edit.setDate(date if date.isValid() and date > _MIN_DATE else _MIN_DATE)

    def clear(self) -> None:
        self.edit.setDate(_MIN_DATE)

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802 - Qt override
        super().setEnabled(enabled)
        self.clear_button.setEnabled(enabled)


class ChoiceCombo(QComboBox):
    """Combo box whose items carry a Python value (id, key ...). Optionally starts with a "none" entry."""

    value_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None, *, allow_none: bool = False, none_text: str | None = None) -> None:
        super().__init__(parent)
        self._allow_none = allow_none
        self._none_text = none_text
        self.currentIndexChanged.connect(lambda _i: self.value_changed.emit(self.value()))

    def set_items(self, items: Sequence[tuple[str, Any]], *, keep: bool = True) -> None:
        previous = self.value() if keep else None
        self.blockSignals(True)
        self.clear()
        if self._allow_none:
            self.addItem(self._none_text or t("widgets.none_option"), None)
        for label, value in items:
            self.addItem(label, value)
        self.blockSignals(False)
        self.set_value(previous)

    def value(self) -> Any:
        index = self.currentIndex()
        return self.itemData(index) if index >= 0 else None

    def set_value(self, value: Any) -> bool:
        """Select the item carrying *value* (``None`` selects the "none" entry, or the first item). True if found."""
        for index in range(self.count()):
            if self.itemData(index) == value:
                self.setCurrentIndex(index)
                return True
        self.setCurrentIndex(0 if self.count() else -1)
        return False
