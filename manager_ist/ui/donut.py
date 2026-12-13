"""DonutChart: a ring chart drawn with QPainter, with a legend next to it.

Hovering a slice (or its legend row, or tabbing to the row) highlights both; the tooltip reads
"label: N משימות (P%)". Colours come from a fixed palette in a colour-blind friendly order; "לא מוגדר" and
"אחרים" are always grey. `Dot` and `ElidedLabel` are small widgets shared with the dashboard.
"""

from __future__ import annotations

import math
from bisect import bisect_right

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QToolTip, QVBoxLayout, QWidget

from manager_ist.logic import Slice
from manager_ist.ui.app import COLORS, theme_name
from manager_ist.ui.widgets import one_line

PALETTE = [
    "#0072B2", "#E69F00", "#009E73", "#CC79A7", "#56B4E9",
    "#D55E00", "#B8A800", "#6A4C93", "#8D5A3B", "#264653",
]  # fmt: skip
# The same hues, lighter: the dark ones of PALETTE would melt into a dark card.
PALETTE_DARK = [
    "#4DA3E0", "#F2B33D", "#2EC4A0", "#E39BC4", "#7CC4F2",
    "#F0814A", "#D4C93A", "#A98BD6", "#C4906A", "#6FA8BC",
]  # fmt: skip
GREY = "#98A2B3"
EMPTY_TEXT = "אין משימות התואמות את המסננים"
FIRST_USE_TEXT = "אין משימות עדיין"
NOTHING_FOR_USER_TEXT = "אין משימות להצגה"  # a logged-in user sees only some of the tasks
_GROW = 3  # the hovered slice gets this much thicker on each side
_MARGIN = _GROW + 2
_GAP_DEGREES = 1.2  # white space between neighbouring slices


# ------------------------------------------------------------------------------------------------ texts


def count_text(n: int) -> str:
    """'משימה אחת', '5 משימות'."""
    return "משימה אחת" if n == 1 else f"{n} משימות"


def percent_text(percent: float) -> str:
    """'33.3%', '50%': at most one decimal. A non-empty slice never shows as 0%."""
    if 0 < percent < 0.05:
        # A left-to-right mark, not `ltr`: the tooltip is a plain label whose direction is that of its first strong
        # letter, and the right-to-left marks of `ltr` would break "Alpha: משימה אחת (<0.1%)" in a Latin-first label.
        return "\N{LEFT-TO-RIGHT MARK}<0.1%"
    return f"{percent:.1f}".removesuffix(".0") + "%"


def tooltip_text(piece: Slice) -> str:
    """'label: N משימות (P%)'."""
    return f"{piece.label}: {count_text(piece.count)} ({percent_text(piece.percent)})"


# ------------------------------------------------------------------------------------------------ geometry


def slice_edges(counts: list[int]) -> list[float]:
    """End angle of every slice in degrees, clockwise from 12 o'clock; the last one is exactly 360."""
    total = sum(counts)
    edges, so_far = [], 0
    for count in counts:
        so_far += count
        edges.append(360.0 * so_far / total)
    return edges


def slice_at_angle(counts: list[int], angle: float) -> int | None:
    """Index of the slice that contains the angle (degrees clockwise from 12 o'clock); None without slices."""
    if sum(counts) <= 0:
        return None
    return min(bisect_right(slice_edges(counts), angle % 360), len(counts) - 1)


def clickable(piece: Slice) -> bool:
    """A slice of one category can be turned into a filter; "לא מוגדר" and the merged "אחרים" cannot."""
    return isinstance(piece.key, int)


def slice_colors(slices: list[Slice]) -> list[str]:
    """Palette colours in order of size; unassigned tasks and the merged tail are grey."""
    palette = PALETTE_DARK if theme_name() == "dark" else PALETTE
    colors, used = [], 0
    for piece in slices:
        if piece.key is None or piece.key == "others":
            colors.append(GREY)
        else:
            colors.append(palette[used % len(palette)])
            used += 1
    return colors


# ------------------------------------------------------------------------------------------------ small widgets


class Dot(QWidget):
    """A small filled circle. Always shown next to a text, never as the only carrier of a meaning."""

    def __init__(self, color: str, size: int = 10, parent: QWidget | None = None):
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedSize(size, size)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(self.rect())


class ElidedLabel(QLabel):
    """One line of plain text (never read as markup) that is cut with '…' instead of making its layout wider;
    the tooltip then shows it all. text() returns the full text as it was given."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
        )
        self._full = ""
        self.setText(text)

    def text(self) -> str:
        return self._full

    def setText(self, text: str) -> None:
        self._full = text
        self._elide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._elide()

    def _elide(self) -> None:
        line = one_line(self._full)
        shown = self.fontMetrics().elidedText(line, Qt.TextElideMode.ElideRight, self.width())
        super().setText(shown)
        self.setToolTip(line if shown != line else "")


# ------------------------------------------------------------------------------------------------ the ring


class _Ring(QWidget):
    """The painted ring. Knows the geometry, hit-testing and tooltips; the legend is the chart's business."""

    hovered = Signal(object)  # index of the slice under the mouse, or None
    clicked = Signal(int)  # index of the slice the left button was released on

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(160, 160)
        self.setMaximumWidth(400)
        self.setAccessibleName("תרשים התפלגות")
        self.slices: list[Slice] = []
        self.colors: list[str] = []
        self.total = 0
        self.hover: int | None = None
        self.empty_text = EMPTY_TEXT  # the dashboard says something else while the workspace has no tasks

    def sizeHint(self) -> QSize:
        return QSize(210, 210)

    def set_slices(self, slices: list[Slice], total: int) -> None:
        self.slices, self.total, self.hover = slices, total, None
        self.colors = slice_colors(slices)
        self.setAccessibleDescription("; ".join(tooltip_text(s) for s in slices) or self.empty_text)
        self.update()

    def set_hover(self, index: int | None) -> None:
        if index != self.hover:
            self.hover = index
            self.update()

    def geometry_of_ring(self) -> tuple[QPointF, float, float]:
        """Centre, outer radius and thickness of the ring."""
        outer = min(self.width(), self.height()) / 2 - _MARGIN
        return QPointF(self.width() / 2, self.height() / 2), outer, max(16.0, outer * 0.28)

    def slice_at(self, pos: QPointF) -> int | None:
        """The slice under a point of this widget (a little tolerance for the thicker hovered ring)."""
        centre, outer, thickness = self.geometry_of_ring()
        dx, dy = pos.x() - centre.x(), pos.y() - centre.y()
        if not outer - thickness - _GROW <= math.hypot(dx, dy) <= outer + _GROW:
            return None
        return slice_at_angle([s.count for s in self.slices], math.degrees(math.atan2(dx, -dy)))

    def tooltip_at(self, pos: QPointF) -> str:
        index = self.slice_at(pos)
        return "" if index is None else tooltip_text(self.slices[index])

    # ---- events ---------------------------------------------------------------------------------------

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            text = self.tooltip_at(QPointF(event.pos()))
            if text:
                QToolTip.showText(event.globalPos(), text, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def mouseMoveEvent(self, event) -> None:
        index = self.slice_at(event.position())
        if index != self.hover:
            self.set_hover(index)
            self.hovered.emit(index)
        pointing = index is not None and clickable(self.slices[index])
        self.setCursor(Qt.CursorShape.PointingHandCursor if pointing else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event) -> None:
        event.accept()  # a widget that ignores the press does not get the release of the same click

    def mouseReleaseEvent(self, event) -> None:
        index = self.slice_at(event.position())
        if event.button() == Qt.MouseButton.LeftButton and index is not None:
            self.clicked.emit(index)

    def leaveEvent(self, event) -> None:
        self.unsetCursor()
        if self.hover is not None:
            self.set_hover(None)
            self.hovered.emit(None)
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        centre, outer, thickness = self.geometry_of_ring()
        middle = outer - thickness / 2
        circle = QRectF(centre.x() - middle, centre.y() - middle, 2 * middle, 2 * middle)
        hole = QRectF(0, 0, 1.5 * (outer - thickness), 1.5 * (outer - thickness))  # where the text goes
        hole.moveCenter(centre)
        if not self.slices:
            self._arc(painter, circle, 0, 360, COLORS["border"], thickness)
            painter.setPen(QColor(COLORS["muted"]))
            # a no-break space keeps "את" with the word after it when the message wraps
            message = self.empty_text.replace("את ", "את\u00a0")
            painter.drawText(hole, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, message)
            return
        start = 0.0
        for i, end in enumerate(slice_edges([s.count for s in self.slices])):
            gap = min(_GAP_DEGREES, (end - start) / 3) if len(self.slices) > 1 else 0
            width = thickness + 2 * _GROW if i == self.hover else thickness
            self._arc(painter, circle, start + gap / 2, end - start - gap, self.colors[i], width)
            start = end
        self._draw_total(painter, hole)

    @staticmethod
    def _arc(painter: QPainter, circle: QRectF, start: float, span: float, color: str, width: float) -> None:
        pen = QPen(QColor(color), width)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(pen)
        # Qt counts angles counter-clockwise from 3 o'clock in 1/16 degrees; ours run clockwise from 12.
        painter.drawArc(circle, round((90 - start) * 16), round(-span * 16))

    def _draw_total(self, painter: QPainter, hole: QRectF) -> None:
        """The number of tasks in big letters in the middle of the ring, with a caption under it."""
        font = QFont(self.font())
        font.setPixelSize(round(max(16, min(34, hole.width() * 0.3))))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["text"]))
        upper = hole.adjusted(0, 0, 0, -hole.height() * 0.5 + 2)
        painter.drawText(upper, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, str(self.total))
        painter.setFont(self.font())
        painter.setPen(QColor(COLORS["muted"]))
        lower = hole.adjusted(0, hole.height() * 0.5 + 2, 0, 0)
        painter.drawText(
            lower,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            "משימה" if self.total == 1 else "משימות",
        )


# ------------------------------------------------------------------------------------------------ legend row


class _Row(QWidget):
    """One legend line: colour dot, label, count, percent. Focusable, so a keyboard user can walk the legend."""

    hovered = Signal(object)  # this row's index while the mouse or the keyboard focus is on it, else None
    activated = Signal(int)  # this row's index: clicked, or Enter / Space pressed on it

    def __init__(self, index: int, piece: Slice, color: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.index = index
        self.highlighted = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if clickable(piece):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(28)
        text = tooltip_text(piece)
        self.setToolTip(text)
        self.setAccessibleName(text)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(8)
        count, percent = QLabel(str(piece.count)), QLabel(percent_text(piece.percent))
        count.setMinimumWidth(36)
        percent.setMinimumWidth(52)
        for label in (count, percent):  # numbers sit at the right edge of their own column
            label.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
            )
        for part in (Dot(color), ElidedLabel(piece.label), count, percent):
            layout.addWidget(part, 1 if isinstance(part, ElidedLabel) else 0)
            # the row itself gets the mouse (hover) and the tooltip, wherever the pointer is on it
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_highlight(self, on: bool) -> None:
        self.highlighted = on
        self.update()

    def enterEvent(self, event) -> None:
        self.hovered.emit(self.index)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.hovered.emit(None)
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:
        self.hovered.emit(self.index)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self.hovered.emit(None)
        super().focusOutEvent(event)

    def mousePressEvent(self, event) -> None:
        event.accept()  # a widget that ignores the press does not get the release of the same click

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.activated.emit(self.index)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activated.emit(self.index)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(COLORS["surface_alt"]) if self.highlighted else Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(COLORS["accent"]), 1) if self.hasFocus() else Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)


# ------------------------------------------------------------------------------------------------ the chart


class DonutChart(QWidget):
    """Ring chart with legend. `set_slices(slices, total)` shows what logic.distribution() returned.

    `slice_activated` carries the Slice that was clicked (on the ring or on its legend row, or Enter / Space on
    the row), but only when it stands for one category (see `clickable`)."""

    slice_activated = Signal(object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.ring = _Ring()
        self.rows: list[_Row] = []
        # the highlighted slice: the mouse is over it or over its legend row, or the row has the keyboard focus
        self.hover: int | None = None
        self.ring.hovered.connect(self.set_hover)
        self.ring.clicked.connect(self._activate)
        self._legend_box = QWidget()
        self._legend_box.setMinimumWidth(250)  # enough for a short label; longer ones are elided
        self._legend_box.setMaximumWidth(440)
        self._legend = QVBoxLayout(self._legend_box)
        self._legend.setContentsMargins(0, 0, 0, 0)
        self._legend.setSpacing(2)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.addStretch(1)  # with room to spare, the ring and its legend stay together in the middle
        layout.addWidget(self.ring, 20)
        layout.addWidget(self._legend_box, 20, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)

    def set_slices(self, slices: list[Slice], total: int) -> None:
        """Replaces the chart's content. `total` (the tasks shown in the middle) is the sum of the counts."""
        for row in self.rows:
            row.setParent(None)  # leaves the layout at once; deleted by the event loop
            row.deleteLater()
        self.ring.set_slices(slices, total)
        self._legend_box.setVisible(bool(slices))
        self.hover = None
        self.rows = [_Row(i, s, c) for i, (s, c) in enumerate(zip(slices, self.ring.colors, strict=True))]
        for row in self.rows:
            row.hovered.connect(self.set_hover)
            row.activated.connect(self._activate)
            self._legend.addWidget(row)

    def _activate(self, index: int) -> None:
        if 0 <= index < len(self.ring.slices) and clickable(self.ring.slices[index]):
            self.slice_activated.emit(self.ring.slices[index])

    def set_hover(self, index: int | None) -> None:
        """Highlights one slice and its legend row together; None removes the highlight."""
        self.hover = index
        self.ring.set_hover(index)
        for row in self.rows:
            row.set_highlight(row.index == index)
