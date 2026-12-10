"""``FlowLayout``: a row of controls that wraps to the next row when the width runs out.

The designer is embedded in a page next to a 210 px sidebar, so at the smallest supported window the room for it is
well under 700 px. Rows of buttons laid out in a plain ``QHBoxLayout`` set the *minimum* width of everything above
them; this layout instead needs only the width of its widest control and grows in height when it has to wrap
(``heightForWidth``). Controls keep their natural size, so nothing is clipped or shrunk below a usable hit target.

* The first control sits at the start edge: the right edge in this right-to-left application (the layout follows the
  layout direction of the widget it belongs to, so the same code reads correctly in a left-to-right test widget).
* ``add_stretch()`` puts a flexible gap in the row: a group of controls after it is pushed to the far edge, and the gap
  collapses to the normal spacing when the row is full. A gap at the end or beginning of a wrapped row is harmless.
* ``insert_widget(index, widget)`` places a control among the existing ones (the designer's lists add their "extra"
  buttons between the standard ones and the move arrows).

Pure layout code: no text, no state besides the items.
"""

from __future__ import annotations

from PySide6.QtCore import QMargins, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QLayoutItem, QSizePolicy, QSpacerItem, QWidget, QWidgetItem

DEFAULT_SPACING = 6


class FlowLayout(QLayout):
    """Wrapping row layout, see the module docstring."""

    def __init__(self, parent: QWidget | None = None, *, spacing: int = DEFAULT_SPACING) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setSpacing(spacing)
        self.setContentsMargins(QMargins(0, 0, 0, 0))

    # ------------------------------------------------------------------ QLayout interface
    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802 - Qt override
        self._items.append(item)
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 - Qt override
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 - Qt override
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            self.invalidate()
            return item
        return None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802 - Qt override
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt override
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt override
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 - Qt override
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt override
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    # ------------------------------------------------------------------ additions
    def add_widget(self, widget: QWidget) -> None:
        self.addWidget(widget)

    def insert_widget(self, index: int, widget: QWidget) -> None:
        """Place ``widget`` before the item at ``index`` (``index`` past the end appends)."""
        self.addChildWidget(widget)
        self._items.insert(max(0, min(index, len(self._items))), QWidgetItem(widget))
        self.invalidate()

    def add_stretch(self) -> None:
        """A flexible gap: it takes the room left in its row (none when the row is full)."""
        self.addItem(QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum))

    # ------------------------------------------------------------------ arrangement
    def _right_to_left(self) -> bool:
        widget = self.parentWidget()
        return widget is not None and widget.layoutDirection() == Qt.LayoutDirection.RightToLeft

    @staticmethod
    def _is_gap(item: QLayoutItem) -> bool:
        return item.spacerItem() is not None

    def _rows(self, available: int) -> list[list[QLayoutItem]]:
        """Split the visible items into rows no wider than ``available`` (a single wider item gets a row alone)."""
        spacing = max(self.spacing(), 0)
        rows: list[list[QLayoutItem]] = [[]]
        used = 0
        follows_widget = False  # the previous item of the row is a control: spacing goes between the two
        for item in self._items:
            if self._is_gap(item):  # a spacer reports itself "empty": look at it first
                rows[-1].append(item)  # it adds no width of its own: the groups it separates keep their spacing
                continue
            if item.isEmpty():  # a hidden control takes no room
                continue
            width = item.sizeHint().width()
            needed = width + (spacing if follows_widget else 0)
            if any(not self._is_gap(i) for i in rows[-1]) and used + needed > available:
                rows.append([])
                used, needed = 0, width
            rows[-1].append(item)
            used += needed
            follows_widget = True
        return [row for row in rows if row]

    def _row_geometry(self, row: list[QLayoutItem], available: int) -> tuple[list[tuple[QLayoutItem, int, int]], int]:
        """Controls of one row as (item, offset from the start edge, width) and the height of the row."""
        spacing = max(self.spacing(), 0)
        controls = [item for item in row if not self._is_gap(item)]
        gaps = [item for item in row if self._is_gap(item)]
        used = sum(item.sizeHint().width() for item in controls) + spacing * max(len(controls) - 1, 0)
        extra = max(available - used, 0) // len(gaps) if gaps else 0
        placed: list[tuple[QLayoutItem, int, int]] = []
        offset = 0
        follows_widget = False
        for item in row:
            if self._is_gap(item):
                offset += extra
                continue
            offset += spacing if follows_widget else 0
            width = item.sizeHint().width()
            placed.append((item, offset, width))
            offset += width
            follows_widget = True
        return placed, max((item.sizeHint().height() for item in controls), default=0)

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        """Lay the rows out inside ``rect`` (or only measure them); returns the height they need."""
        margins = self.contentsMargins()
        inner = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        spacing = max(self.spacing(), 0)
        rtl = self._right_to_left()
        y = inner.y()
        rows = self._rows(inner.width())
        for number, row in enumerate(rows):
            placed, height = self._row_geometry(row, inner.width())
            if apply:
                for item, offset, width in placed:
                    left = inner.right() + 1 - offset - width if rtl else inner.x() + offset
                    top = y + (height - item.sizeHint().height()) // 2
                    item.setGeometry(QRect(left, top, width, item.sizeHint().height()))
            y += height + (spacing if number < len(rows) - 1 else 0)
        return y - inner.y() + margins.top() + margins.bottom()


__all__ = ["FlowLayout"]
