"""Controls of the people area that the shared theme does not style well enough on its own.

Everything here is local to the People page and the person editor (the shared ``theme.py`` is not touched): the
areas that need the same fixes later can import these pieces, and the theme owner can fold them into the theme.

* ``ContrastCheckBox`` - a check box with a visible boundary (the stock Fusion indicator is 1.7:1 in the light theme
  and 1.1:1 in the dark one) and a visible keyboard focus ring, painted from the theme's own colours.
* ``TokenLabel`` - a value without spaces (e-mail address, phone number, identifier). A stock word-wrapping label
  cannot break such a value, so it forces its whole card to scroll sideways; this one wraps at any character.
* ``local_rules`` - style-sheet rules for a page or dialog: a keyboard focus ring that stays visible on the filled
  primary buttons, a shaded read-only field, a visible table focus frame, splitter handle and table-row padding that
  does not change when a row is selected.
* ``literal_markup`` - user text made safe for the places where Qt guesses "is this HTML?" (tooltips, message boxes).
"""

from __future__ import annotations

import html

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFocusEvent,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QCheckBox, QLabel, QStyle, QStyleOptionButton, QStylePainter, QWidget

from researchmanager.i18n import t
from researchmanager.ui import theme
from researchmanager.ui.dialogs import StartLabel
from researchmanager.ui.widgets.entity_table import build_menu

CONTROL_HEIGHT = 28  # the smallest hit target of any control
INDICATOR = 18  # side of the check box square
INDICATOR_INSET = 4  # room around the square for the focus ring
LABEL_GAP = 8
TOKEN_MIN_CHARS = 4  # a token label never asks for more than this many characters of width to stay laid out


def literal_markup(text: str) -> str:
    """*text* as rich text that shows exactly the characters typed: Qt renders any tooltip or message box whose first
    line "looks like HTML" as HTML, so user text (a name such as ``<b>x</b>``) must be escaped and its line breaks
    kept. The result always counts as rich text, so Qt never has to guess."""
    return f'<div dir="rtl" style="white-space: pre-wrap;">{html.escape(text, quote=False)}</div>'


# ------------------------------------------------------------------------------------------------ check box


class ContrastCheckBox(QCheckBox):
    """A check box that is legible in both themes (boundary >= 3:1 against the page) and shows keyboard focus.

    The indicator and the focus ring are painted here from ``theme.current()`` (so a theme switch needs only a
    repaint); the label is drawn by the style as for any check box. The ring appears when focus arrives by keyboard
    (or from code), never after a mouse click, like ``:focus-visible`` on the web.
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._ring = False
        self.setMinimumHeight(CONTROL_HEIGHT)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        metrics = self.fontMetrics()
        width = 2 * INDICATOR_INSET + INDICATOR + LABEL_GAP + metrics.horizontalAdvance(self.text())
        return QSize(width, max(CONTROL_HEIGHT, metrics.height() + 8))

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return self.sizeHint()

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self._ring = event.reason() != Qt.FocusReason.MouseFocusReason
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self._ring = False
        super().focusOutEvent(event)
        self.update()

    def _indicator_rect(self) -> QRect:
        top = (self.height() - INDICATOR) // 2
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            return QRect(self.width() - INDICATOR_INSET - INDICATOR, top, INDICATOR, INDICATOR)
        return QRect(INDICATOR_INSET, top, INDICATOR, INDICATOR)

    def _label_rect(self) -> QRect:
        reserved = INDICATOR_INSET + INDICATOR + LABEL_GAP
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            return QRect(INDICATOR_INSET, 0, self.width() - reserved - INDICATOR_INSET, self.height())
        return QRect(reserved, 0, self.width() - reserved - INDICATOR_INSET, self.height())

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QStylePainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_indicator(painter)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.rect = self._label_rect()
        option.state &= ~QStyle.StateFlag.State_HasFocus  # the ring below replaces the style's faint frame
        painter.drawControl(QStyle.ControlElement.CE_CheckBoxLabel, option)
        if self._ring and self.isEnabled():
            self._paint_ring(painter)

    def _paint_indicator(self, painter: QPainter) -> None:
        th = theme.current()
        box = QRectF(self._indicator_rect()).adjusted(1, 1, -1, -1)  # the 2 px stroke stays inside the square
        painter.save()
        if not self.isEnabled():
            painter.setOpacity(0.55)
        checked = self.isChecked()
        edge = th.accent if checked else th.muted
        painter.setPen(QPen(QColor(edge), 2))
        painter.setBrush(QColor(th.accent if checked else th.surface))
        painter.drawRoundedRect(box, 4, 4)
        if checked:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(QColor(th.accent_text), 2.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPath(_tick(box))
        painter.restore()

    def _paint_ring(self, painter: QPainter) -> None:
        painter.save()
        painter.setPen(QPen(QColor(theme.current().accent), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
        painter.restore()


def _tick(box: QRectF) -> QPainterPath:
    """The check mark inside *box*."""
    path = QPainterPath()
    path.moveTo(QPointF(box.left() + box.width() * 0.24, box.top() + box.height() * 0.52))
    path.lineTo(QPointF(box.left() + box.width() * 0.43, box.top() + box.height() * 0.71))
    path.lineTo(QPointF(box.left() + box.width() * 0.77, box.top() + box.height() * 0.31))
    return path


# ------------------------------------------------------------------------------------------------ token label


def break_anywhere(text: str, advance, width: int) -> list[str]:
    """Split *text* into the fewest lines that each fit *width* pixels (at least one character per line).
    ``advance(s)`` is the pixel width of *s* (``QFontMetrics.horizontalAdvance``)."""
    if not text:
        return [""]
    lines: list[str] = []
    start, total = 0, len(text)
    while start < total:
        if advance(text[start:]) <= width:
            lines.append(text[start:])
            break
        low, high = 1, total - start - 1
        while low < high:
            middle = (low + high + 1) // 2
            if advance(text[start : start + middle]) <= width:
                low = middle
            else:
                high = middle - 1
        lines.append(text[start : start + low])
        start += low
    return lines


class TokenLabel(StartLabel):
    """A single long token (e-mail address, phone number, identifier) shown start-aligned and left-to-right.

    It wraps at any character, so it can never widen the card it sits in. The text is not selectable with the
    mouse (a wrapped selection would copy the wrap points); the context menu copies the value exactly.
    ``copy_text`` is that value (None while the label only shows a "not set" note).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self.setWordWrap(True)  # makes layouts and checks use heightForWidth
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("rm_ltr", True)
        self.copy_text: str | None = None

    def _lines(self, width: int) -> list[str]:
        return break_anywhere(self.text(), self.fontMetrics().horizontalAdvance, max(width, 1))

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt override
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt override
        return len(self._lines(width)) * self.fontMetrics().lineSpacing()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        wide = min(self.fontMetrics().horizontalAdvance(self.text()) + 1, 320)
        return QSize(wide, self.heightForWidth(wide))

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        metrics = self.fontMetrics()
        return QSize(metrics.horizontalAdvance("0") * TOKEN_MIN_CHARS, metrics.lineSpacing())

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        spacing = self.fontMetrics().lineSpacing()
        align = QStyle.visualAlignment(self.layoutDirection(), Qt.AlignmentFlag.AlignLeft)
        flags = int(align | Qt.AlignmentFlag.AlignVCenter) | int(Qt.TextFlag.TextSingleLine)
        flags |= int(Qt.TextFlag.TextForceLeftToRight)  # a break inside a token must not reorder its punctuation
        for index, line in enumerate(self._lines(self.width())):
            painter.drawText(QRect(0, index * spacing, self.width(), spacing), flags, line)

    def copy_value(self) -> bool:
        """Put the value on the clipboard as typed (no isolate characters). False when there is none."""
        if not self.copy_text:
            return False
        QGuiApplication.clipboard().setText(self.copy_text)
        return True

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802 - Qt override
        menu = build_menu(self, [(t("people.detail.copy"), self.copy_value, bool(self.copy_text))])
        menu.exec(event.globalPos())
        menu.deleteLater()


# ------------------------------------------------------------------------------------------------ style sheet


def local_rules(th: theme.Theme) -> str:
    """Style-sheet rules for a People page or person editor, in the colours of theme *th*.

    * A focused primary button grows a 2 px ring in the text colour OUTSIDE its fill (the button keeps 2 px of
      margin for it): the theme's own ring is the accent colour, which is the very colour of the fill.
    * Table rows keep their padding when selected (the theme's selected rule has none, which moves and truncates
      the text), the focused table gets an accent frame, and the splitter handle is a visible line.
    * Read-only inputs are shaded, so a viewer is told apart from a form that can be typed into.
    """
    return f"""
QPushButton#primary {{ margin: 2px; padding: 6px 14px; }}
QPushButton#primary:focus {{ margin: 0; padding: 7px 15px; border: 2px solid {th.text}; }}
QTableWidget::item, QTableWidget::item:selected {{ padding: 4px 8px; }}
QTableWidget:focus {{ border: 1px solid {th.accent}; }}
QSplitter::handle:horizontal {{ background: transparent; }}
QSplitter::handle:horizontal:hover {{ background: {th.border}; }}
QLineEdit:read-only, QPlainTextEdit:read-only {{ background: {th.surface_alt}; }}
"""
