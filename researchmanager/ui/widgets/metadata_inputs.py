"""Typed input widgets shared by the generated form (``metadata_form``) and the field editor (``field_dialog``).

* ``NumberInput``: a number that can be EMPTY (an empty field is "no value", never a silent 0), with the unit shown
  next to it. The text is parsed strictly like the service does (``-12``, ``3.5``; no thousands separators); text that
  is not a number is kept as typed and reported by ``is_valid()`` so a form can say so instead of dropping it.
* ``BoolInput``: yes / no radio buttons plus a clear button. A checkbox cannot tell "no" from "not answered", and a
  required Boolean must be answered explicitly, so the control has three states: unanswered, yes, no.
* ``MultiChoiceInput``: a checkable list of options (several may be ticked); archived options are shown dimmed.
* ``DateInput``: the shared ``NullableDateEdit`` plus two things the generated form and the field editor need: the
  Tab key is never trapped by an empty date, and a stored date the picker cannot display (outside 1900-2200) is
  kept and shown instead of being silently emptied.

Everything here is Qt-only (no database, no services): values go in and out as plain Python values.

Keyboard and accessibility rules of this module: every focusable part either carries its own visible text or gets a
name from its owner (``set_accessible_name`` / ``set_accessible_context``); the check boxes and radio buttons are at
least ``MIN_TARGET`` pixels high; the scroll area inside ``MultiChoiceInput`` is not a Tab stop.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from PySide6.QtCore import QDate, QEvent, QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QKeyEvent, QPainter, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager.i18n import fmt_iso_date, ltr, t
from researchmanager.ui import icons, theme
from researchmanager.ui.widgets.pickers import NullableDateEdit

NUMBER_RE = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")
ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
CHIP_SIZE = 14
MAX_VISIBLE_OPTIONS = 6
OPTION_ROW_HEIGHT = 30
MIN_TARGET = 28  # the UI bar: every control is at least this many pixels high
SCROLLBAR_GAP = 8  # breathing room between a vertical scroll bar and the content next to it


# ======================================================================================================== helpers


def parse_number(text: str) -> tuple[bool, float | None]:
    """``(valid, value)``: blank is valid and means "no value"; anything that is not a finite number is invalid."""
    cleaned = text.strip()
    if not cleaned:
        return True, None
    if not NUMBER_RE.fullmatch(cleaned):
        return False, None
    try:
        number = float(cleaned)
    except (OverflowError, ValueError):
        return False, None
    return (True, number) if math.isfinite(number) else (False, None)


def format_number(value: float | int) -> str:
    """Plain decimal text of a number without an exponent (``12``, ``3.5``, ``0.0000001``)."""
    number = float(value)
    if number.is_integer() and abs(number) < 1e15:
        return str(int(number))
    text = repr(number)
    return format(Decimal(text), "f") if "e" in text.lower() else text


def chip_icon(color: str | None) -> QIcon:
    """A small rounded colour chip (blank, but the same size, without a colour so rows stay aligned)."""
    pixmap = QPixmap(CHIP_SIZE, CHIP_SIZE)
    pixmap.fill(Qt.GlobalColor.transparent)
    if color:
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(color))
        painter.setPen(QColor(theme.current().border))
        painter.drawRoundedRect(1, 1, CHIP_SIZE - 2, CHIP_SIZE - 2, 4, 4)
        painter.end()
    return QIcon(pixmap)


def option_label(label: str, archived: bool) -> str:
    """The text of an option; archived ones say so ("בארכיון") instead of relying on dimming alone."""
    return t("metaform.archived_label", label=label) if archived else label


def dim_style() -> str:
    """Style sheet that dims a widget (archived options): the theme's muted text colour."""
    return f"color: {theme.current().muted};"


def disabled_input_css() -> str:
    """Style sheet that makes DISABLED inputs look disabled. The application palette sets every colour role for every
    colour group, so Qt draws a disabled line edit exactly like an enabled one; read-only forms and the "linked later"
    resource field would look editable. A tinted fill and muted text tell the truth in both themes."""
    th = theme.current()
    return (
        "QLineEdit:disabled, QPlainTextEdit:disabled, QComboBox:disabled, QDateEdit:disabled "
        f"{{ background: {th.surface_alt}; color: {th.muted}; border: 1px solid {th.border}; }}\n"
        f"QCheckBox:disabled, QRadioButton:disabled {{ color: {th.muted}; }}"
    )


def scrollbar_margins() -> tuple[int, int, int, int]:
    """``(left, top, right, bottom)`` contents margins that keep scrolled content off the vertical scroll bar.

    In a right-to-left scroll area the bar is on the LEFT edge, in a left-to-right one on the right. (Layout
    margins are physical: they are not mirrored with the layout direction.)"""
    if QGuiApplication.layoutDirection() == Qt.LayoutDirection.RightToLeft:
        return SCROLLBAR_GAP, 0, 0, 0
    return 0, 0, SCROLLBAR_GAP, 0


def ensure_hit_target(*widgets: QWidget) -> None:
    """Give check boxes and radio buttons the minimum height of a control (they are 20-25 px tall by default)."""
    for widget in widgets:
        widget.setMinimumHeight(max(widget.minimumHeight(), MIN_TARGET))


# ======================================================================================================== numbers


class NumberInput(QWidget):
    """Optional number with an optional unit label next to it. ``value()`` is ``None`` when empty (or invalid)."""

    value_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None, *, unit: str | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.edit = QLineEdit()
        # Digits and a leading minus read left-to-right: under an RTL paragraph "-5" would render as "5-".
        self.edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.edit.setProperty("rm_ltr", True)
        self.edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.edit.setMinimumWidth(110)
        self.edit.setMaximumWidth(240)
        self.edit.textChanged.connect(lambda _text: self.value_changed.emit(self.value()))
        row.addWidget(self.edit, 1)
        self.unit_label = QLabel()
        self.unit_label.setTextFormat(Qt.TextFormat.PlainText)  # the unit is user-defined text
        self.unit_label.setObjectName("muted")
        row.addWidget(self.unit_label)
        row.addStretch(1)
        self.setFocusProxy(self.edit)
        self.set_unit(unit)

    def set_accessible_name(self, name: str) -> None:
        """Name the input for a screen reader (the focusable part is the inner line edit)."""
        self.edit.setAccessibleName(name)

    def set_unit(self, unit: str | None) -> None:
        text = (unit or "").strip()
        self.unit_label.setText(ltr(text) if text else "")
        self.unit_label.setVisible(bool(text))

    def text(self) -> str:
        return self.edit.text()

    def is_valid(self) -> bool:
        """True when the field is empty or holds a number."""
        return parse_number(self.edit.text())[0]

    def value(self) -> float | None:
        return parse_number(self.edit.text())[1]

    def set_value(self, value: float | int | None) -> None:
        self.edit.setText("" if value is None else format_number(value))

    def clear(self) -> None:
        self.edit.clear()


# ======================================================================================================== yes / no


class BoolInput(QWidget):
    """Unanswered / yes / no. ``value()`` is ``None``, ``True`` or ``False``."""

    value_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        self.yes_button = QRadioButton(t("common.yes"))
        self.no_button = QRadioButton(t("common.no"))
        ensure_hit_target(self.yes_button, self.no_button)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.addButton(self.yes_button)
        self._group.addButton(self.no_button)
        self.clear_button = QToolButton()
        self.clear_button.setIcon(icons.icon("x", size=16))
        self.clear_button.setToolTip(t("metaform.bool_clear"))
        self.clear_button.setAccessibleName(t("metaform.bool_clear"))
        self.clear_button.setAutoRaise(True)
        self.clear_button.clicked.connect(self.clear)
        self._last: bool | None = None
        for widget in (self.yes_button, self.no_button):
            widget.toggled.connect(self._on_toggled)
            row.addWidget(widget)
        row.addWidget(self.clear_button)
        row.addStretch(1)
        self.setFocusProxy(self.yes_button)

    def set_accessible_context(self, question: str) -> None:
        """Name the buttons "<question>: כן" / "<question>: לא": each keeps its visible answer in its name."""
        for button in (self.yes_button, self.no_button):
            button.setAccessibleName(f"{question}: {button.text()}")

    def _on_toggled(self, _checked: bool) -> None:
        """Switching yes -> no toggles both buttons: report the change once, not once per button."""
        value = self.value()
        if value != self._last:
            self._last = value
            self.value_changed.emit(value)

    def value(self) -> bool | None:
        if self.yes_button.isChecked():
            return True
        return False if self.no_button.isChecked() else None

    def set_value(self, value: bool | None) -> None:
        if value is None:
            self.clear()
        elif value:
            self.yes_button.setChecked(True)
        else:
            self.no_button.setChecked(True)

    def clear(self) -> None:
        """Back to "not answered" (an exclusive group cannot be unchecked while it is exclusive)."""
        self._group.setExclusive(False)
        self.yes_button.setChecked(False)
        self.no_button.setChecked(False)
        self._group.setExclusive(True)


# ======================================================================================================== options


class ChoiceItem(NamedTuple):
    """One option of a ``MultiChoiceInput``: the value it stands for, its label, archived flag and chip colour."""

    value: object
    label: str
    archived: bool = False
    color: str | None = None


class MultiChoiceInput(QWidget):
    """A scrolling list of check boxes. ``values()`` is the tuple of ticked option values in list order."""

    value_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._area = QScrollArea()
        self._area.setWidgetResizable(True)
        self._area.setFrameShape(QFrame.Shape.StyledPanel)
        self._area.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the check boxes are the Tab stops; the frame is not one
        outer.addWidget(self._area)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)  # its height is set from the options
        self._area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._holder = QWidget()
        self._column = QVBoxLayout(self._holder)
        self._column.setContentsMargins(8, 4, 8, 4)
        self._column.setSpacing(0)
        self._column.addStretch(1)
        self._area.setWidget(self._holder)
        self._boxes: list[tuple[object, QCheckBox]] = []
        self._emitting = True
        self._context = ""
        self._fit_height()

    # ------------------------------------------------------------------ content
    def set_choices(self, items: Sequence[ChoiceItem]) -> None:
        """Replace the options; options that are still offered keep their ticked state."""
        keep = set(self.values())
        self._emitting = False
        try:
            for _value, box in self._boxes:
                self._column.removeWidget(box)
                box.setParent(None)
                box.deleteLater()
            self._boxes = []
            for item in items:
                box = QCheckBox(option_label(item.label, item.archived).replace("&", "&&"))
                box.setIcon(chip_icon(item.color))
                box.setMinimumHeight(OPTION_ROW_HEIGHT)
                if item.archived:
                    box.setStyleSheet(dim_style())
                box.setChecked(item.value in keep)
                box.toggled.connect(self._on_toggled)
                self._column.insertWidget(len(self._boxes), box)
                self._boxes.append((item.value, box))
        finally:
            self._emitting = True
        self._fit_height()
        self._relink_tab_order()
        self._apply_names()

    def set_accessible_context(self, question: str) -> None:
        """Name every option "<question>: <option>" (the option text stays in the name)."""
        self._context = question
        self._apply_names()

    def _apply_names(self) -> None:
        for _value, box in self._boxes:
            plain = box.text().replace("&&", "&")  # the '&' of a label is doubled so Qt shows it
            box.setAccessibleName(f"{self._context}: {plain}" if self._context else "")

    def _fit_height(self) -> None:
        rows = min(max(len(self._boxes), 1), MAX_VISIBLE_OPTIONS)
        height = rows * OPTION_ROW_HEIGHT + 12
        self._area.setMinimumHeight(height)
        self._area.setMaximumHeight(height)

    def _relink_tab_order(self) -> None:
        previous: QWidget | None = None
        for _value, box in self._boxes:
            if previous is not None:
                QWidget.setTabOrder(previous, box)
            previous = box
        if self._boxes:
            self.setFocusProxy(self._boxes[0][1])

    # ------------------------------------------------------------------ values
    def values(self) -> tuple[object, ...]:
        return tuple(value for value, box in self._boxes if box.isChecked())

    def set_values(self, values: Iterable[object]) -> None:
        wanted = set(values)
        self._emitting = False
        try:
            for value, box in self._boxes:
                box.setChecked(value in wanted)
        finally:
            self._emitting = True
        self.value_changed.emit(self.values())

    def checkboxes(self) -> list[QCheckBox]:
        return [box for _value, box in self._boxes]

    def _on_toggled(self, _checked: bool) -> None:
        if self._emitting:
            self.value_changed.emit(self.values())


# ======================================================================================================== dates


def _parse_iso(iso: object) -> date | None:
    """The calendar date an ISO ``YYYY-MM-DD`` text (a longer text is cut to its date part) names, else ``None``."""
    if not isinstance(iso, str) or not ISO_DATE_RE.fullmatch(iso[:10]):
        return None
    try:
        return date.fromisoformat(iso[:10])
    except ValueError:
        return None


class DateInput(NullableDateEdit):
    """``NullableDateEdit`` for forms: no Tab trap while empty, and dates the picker cannot show are kept.

    * Qt keeps the Tab key for the section editing of a ``QDateEdit`` and, while the field is empty (the special
      text "ללא תאריך" is shown), has no section to move to: a keyboard user could never leave an empty date field
      forwards. While empty, Tab moves to the next control like it does everywhere else.
    * The picker spans 1900-2200, the service accepts every calendar date. A stored date outside the range is shown
      as the field's text, returned by ``date_iso()`` and survives saving the form; ``clear()`` (or picking
      another date) is the only thing that drops it, so an unrelated edit can never erase a stored value.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kept: str | None = None
        self._setting = False
        self.edit.installEventFilter(self)
        self.edit.dateChanged.connect(self._on_date_changed)

    # --- Tab key
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if watched is self.edit and event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            plain = not (event.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier
                                              | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier))
            if event.key() == Qt.Key.Key_Tab and plain and self._shows_empty():
                return self._focus_next()
        return super().eventFilter(watched, event)

    def _shows_empty(self) -> bool:
        return self.edit.date() == self.edit.minimumDate()

    def _focus_next(self) -> bool:
        """Give the focus to the next control that takes Tab (what Qt does for any other widget)."""
        widget = self.edit.nextInFocusChain()
        while widget is not None and widget is not self.edit:
            takes_tab = bool(widget.focusPolicy() & Qt.FocusPolicy.TabFocus)
            if takes_tab and widget.focusProxy() is None and widget.isVisible() and widget.isEnabled():
                widget.setFocus(Qt.FocusReason.TabFocusReason)
                return True
            widget = widget.nextInFocusChain()
        return False

    # --- value
    def date_iso(self) -> str | None:
        return super().date_iso() or self._kept

    def has_kept_date(self) -> bool:
        """True while a stored date outside the picker's range is held (the field shows its text)."""
        return self._kept is not None

    def set_date_iso(self, iso: str | None) -> None:
        parsed = _parse_iso(iso)
        self._setting = True
        try:
            self._kept = None
            low, high = self.edit.minimumDate(), self.edit.maximumDate()
            shown = QDate(parsed.year, parsed.month, parsed.day) if parsed is not None else QDate()
            if parsed is not None and not low < shown <= high:
                self._kept = parsed.isoformat()  # before the widget changes: its signal handlers already see it
            self.edit.setDate(shown if self._kept is None and shown.isValid() else low)
        finally:
            self._setting = False
        self._show_kept()

    def clear(self) -> None:
        if self._kept is not None:
            self._kept = None
            self._show_kept()
            self.changed.emit()
        else:
            super().clear()

    def _on_date_changed(self, _date: QDate) -> None:
        """The user (or code) picked or cleared a date: a kept date no longer applies."""
        if not self._setting and self._kept is not None:
            self._kept = None
            self._show_kept()

    def _show_kept(self) -> None:
        kept = self._kept
        self.edit.setSpecialValueText(fmt_iso_date(kept) if kept else t("common.no_date"))
        self.edit.setToolTip(t("metaform.date_kept_hint") if kept else "")

    # --- names
    def set_accessible_name(self, name: str) -> None:
        """Name the input (the min / max limits of a field and every form date are told apart by it)."""
        self.edit.setAccessibleName(name)
