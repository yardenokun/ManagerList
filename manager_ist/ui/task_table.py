"""TaskTable: the sortable task list used on the dashboard (compact) and on the tasks page (full).

The table only shows rows it is given (`set_rows`); which rows, and what happens on double click or on the
context menu, is decided by the page that owns it.
"""

from __future__ import annotations

import html

from PySide6.QtCore import (
    QAbstractTableModel,
    QCollator,
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QLocale,
    QModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QBrush, QColor, QContextMenuEvent, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QStyle,
    QStyledItemDelegate,
    QTableView,
    QToolTip,
)

from manager_ist.logic import DEADLINE_CLOSED, DUE_LABEL, TaskRow, fmt_date, parse_date
from manager_ist.ui.app import COLORS, DEADLINE_COLORS, icon
from manager_ist.ui.widgets import ltr, one_line

# (key, Hebrew title, visible by default in the full table, visible by default in the compact table).
# The order of this list is the order of the columns. The default columns of the full table are the ones that fit
# without scrolling on a 1366 px wide screen (about 1110 px of table, the deadline traffic light included); the
# type, subject, issuer and enterer columns are one click away in the column chooser.
COLUMNS = [
    ("id", "מספר משימה", True, True),
    ("title", "שם המשימה", True, True),
    ("type", "סוג משימה", False, False),
    ("subject", "נושא", False, False),
    ("issuer", "נותן המשימה", False, False),
    ("enterer", "מזין המשימה", False, False),
    ("responsible", "אחראי משימה", True, True),
    ("due", DUE_LABEL, True, True),
    ("days_left", "ימים שנותרו", True, False),
    ("priority", "עדיפות", True, False),
    ("status", "סטטוס", True, True),
    ("progress", "התקדמות", True, False),
    ("deadline", "מצב מועד יעד", True, True),
]
_KEYS = [c[0] for c in COLUMNS]
_TITLE = _KEYS.index("title")
_WIDTHS = {  # wide enough for the bold header text plus the sort arrow
    "id": 100, "type": 100, "subject": 110, "issuer": 110, "enterer": 110, "responsible": 110, "due": 128,
    "days_left": 100, "priority": 76, "status": 84, "progress": 110, "deadline": 150,
}  # fmt: skip
_MIN_TITLE_WIDTH = 180
_ROW_HEIGHT = {False: 32, True: 26}
EMPTY_TEXT = "אין משימות להצגה"
FIRST_USE_TEXT = "אין משימות עדיין. אפשר להוסיף משימה בכפתור ״הוספת משימה״ או לייבא רשימה מקובץ אקסל."
# a logged-in user whose view holds no task: the workspace may well have tasks that are not his to see
NOTHING_FOR_USER_TEXT = "אין משימות להצגה. מוצגות רק משימות היחידה שלכם ומשימות שאתם קשורים אליהן."
ARCHIVED = " (בארכיון)"  # added to the title of an archived task, which is also drawn in grey

# Text columns: the TaskRow attribute that holds the text.
_TEXT_ATTR = {
    "title": "title", "type": "type_name", "subject": "subject_name", "issuer": "issuer_name",
    "enterer": "enterer_name", "responsible": "responsible_name", "priority": "priority_name",
    "status": "status_name",
}  # fmt: skip

_PROGRESS_ROLE = Qt.ItemDataRole.UserRole  # the number 0..100 of a progress cell, nothing for other cells
_BAR_HEIGHT = 6
_PERCENT_WIDTH = 44  # room for "100%" next to the bar
_MIN_BAR = 16  # a column dragged narrower than this shows the percentage only
_DOT = 12

RECURRING_TEXT = "משימה מחזורית: "  # the tooltip of the title of a recurring task, before its cycle

_collator = QCollator(QLocale("he_IL"))
_collator.setNumericMode(True)  # "משימה 9" before "משימה 10"
_collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
_dots: dict[str, QIcon] = {}
_cycle_icons: list[QIcon] = []  # the mark of a recurring task (made on first use, once)


def _text(row: TaskRow, key: str) -> str:
    """The text of a text column as one line: line breaks of an imported Excel cell become spaces and bidi
    controls that could reverse the rest of the cell are dropped."""
    return one_line(getattr(row, _TEXT_ATTR[key]))


def _cell_text(row: TaskRow, key: str) -> str:
    if key == "title":
        return _text(row, key) + (ARCHIVED if row.archived else "")
    if key == "id":
        return str(row.id)
    if key == "due":
        return fmt_date(row.current_due)
    if key == "days_left":
        return "" if row.days_left is None else ltr(str(row.days_left))  # left to right: "-3" must not read "3-"
    if key == "progress":
        return f"{row.progress}%"
    if key == "deadline":
        return row.deadline_label
    return _text(row, key)


def _sort_value(row: TaskRow, key: str):
    """What the column is sorted by; None = empty (always listed last).

    Priority and status follow the order configured in Settings, and the deadline column follows the days
    left (overdue first), because alphabetical order of those texts is not useful.
    """
    if key == "id":
        return row.id
    if key == "due":
        return parse_date(row.current_due)
    if key in ("days_left", "deadline"):
        return row.days_left
    if key == "progress":
        return row.progress
    if key == "priority":
        return None if row.priority_id is None else row.priority_rank
    if key == "status":
        return row.status_rank
    text = _text(row, key)
    return _collator.sortKey(text) if text else None


def _sorted(rows: list[TaskRow], key: str, descending: bool) -> list[TaskRow]:
    """Rows by task number, then by the column; equal values stay in task-number order."""
    keyed = [(_sort_value(r, key), r) for r in sorted(rows, key=lambda r: r.id)]
    present = [p for p in keyed if p[0] is not None]
    present.sort(key=lambda p: p[0], reverse=descending)
    return [r for _, r in present] + [r for v, r in keyed if v is None]


def _dot(state: str) -> QIcon:
    """Small filled circle in the colour of a deadline state (drawn once per colour)."""
    color = DEADLINE_COLORS[state][0]
    if color not in _dots:
        scale = 2  # crisp on high-DPI screens
        pixmap = QPixmap(_DOT * scale, _DOT * scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(scale, scale, (_DOT - 2) * scale, (_DOT - 2) * scale)
        painter.end()
        icon = QIcon(pixmap)
        icon.addPixmap(pixmap, QIcon.Mode.Selected)  # without this Qt tints the dot of a selected row pale
        _dots[color] = icon
    return _dots[color]


def _cycle_icon() -> QIcon:
    """The arrows that mark a recurring task, in the same colour on a selected row."""
    if not _cycle_icons:
        mark = QIcon(icon("refresh"))  # a copy: icon() hands out one shared object
        mark.addPixmap(mark.pixmap(QSize(_DOT, _DOT), 2.0), QIcon.Mode.Selected)
        _cycle_icons.append(mark)
    return _cycle_icons[0]


class _Model(QAbstractTableModel):
    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.rows: list[TaskRow] = []

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section][1]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, key = self.rows[index.row()], _KEYS[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return _cell_text(row, key)
        if role == Qt.ItemDataRole.ForegroundRole and row.archived:
            return QBrush(QColor(COLORS["muted"]))  # an archived task is greyed out, whatever its deadline
        if key == "title" and row.recurring:  # recognisable at a glance; the tooltip says how often
            if role == Qt.ItemDataRole.DecorationRole:
                return _cycle_icon()
            if role == Qt.ItemDataRole.ToolTipRole:  # rich text, so that the text of a task is never read as HTML
                return f"<div>{html.escape(_text(row, key))}<br>{html.escape(RECURRING_TEXT + row.recurrence_text)}</div>"
        if key == "deadline":
            if role == Qt.ItemDataRole.DecorationRole:
                return _dot(DEADLINE_CLOSED if row.archived else row.deadline)
            if role == Qt.ItemDataRole.ForegroundRole:
                return QBrush(QColor(DEADLINE_COLORS[row.deadline][1]))
        if key == "progress":
            if role == _PROGRESS_ROLE:
                return row.progress
            if role == Qt.ItemDataRole.TextAlignmentRole:
                # the trailing edge (left in RTL): the bar takes the leading edge
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            if role == Qt.ItemDataRole.ToolTipRole:
                if row.steps_total == 1:
                    return "השלב היחיד הושלם" if row.steps_done else "השלב היחיד טרם הושלם"
                if row.steps_total:
                    return f"{row.steps_done} מתוך {row.steps_total} שלבים הושלמו"
                return "אין שלבים במשימה"
        return None


class _Delegate(QStyledItemDelegate):
    """Draws the slim bar of the progress column, a focus mark, and a tooltip for text that does not fit."""

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        colour = index.data(Qt.ItemDataRole.ForegroundRole)
        if colour is not None:  # the text of a selected row keeps its deadline colour
            option.palette.setBrush(QPalette.ColorRole.HighlightedText, colour)

    def paint(self, painter, option, index) -> None:
        super().paint(painter, option, index)
        if option.state & QStyle.StateFlag.State_HasFocus and not self.parent().selectionModel().hasSelection():
            # the stylesheet hides Qt's own focus frame; with nothing selected this is the only sign of the focus
            painter.save()
            painter.setPen(QPen(QColor(COLORS["accent"]), 2))
            painter.drawRect(option.rect.adjusted(1, 1, -2, -2))
            painter.restore()
        percent = index.data(_PROGRESS_ROLE)
        if percent is None:
            return
        # Laid out left-to-right, then mirrored for the layout direction: the bar grows from the right.
        cell = option.rect
        x, w = cell.left() + 8, cell.width() - 16 - _PERCENT_WIDTH
        if w < _MIN_BAR:
            return
        y = cell.top() + (cell.height() - _BAR_HEIGHT) // 2
        track = QStyle.visualRect(option.direction, cell, QRect(x, y, w, _BAR_HEIGHT))
        fill = QStyle.visualRect(option.direction, cell, QRect(x, y, w * percent // 100, _BAR_HEIGHT))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["border"]))
        painter.drawRoundedRect(track, _BAR_HEIGHT / 2, _BAR_HEIGHT / 2)
        archived = index.data(Qt.ItemDataRole.ForegroundRole) is not None  # only archived rows set a colour here
        painter.setBrush(QColor(COLORS["disabled" if archived else "accent"]))
        painter.drawRoundedRect(fill, _BAR_HEIGHT / 2, _BAR_HEIGHT / 2)
        painter.restore()

    def helpEvent(self, event, view, option, index) -> bool:
        text = index.data(Qt.ItemDataRole.DisplayRole)
        if event.type() == QEvent.Type.ToolTip and not index.data(Qt.ItemDataRole.ToolTipRole) and text:
            if option.fontMetrics.horizontalAdvance(text) + _DOT + 24 > option.rect.width():
                # shown as rich text, so that the text of a task ("H<sub>2</sub>O", "a &lt; b") is never read as HTML
                QToolTip.showText(event.globalPos(), f"<div>{html.escape(text)}</div>", view, option.rect)
                return True
        return super().helpEvent(event, view, option, index)


class TaskTable(QTableView):
    """Task list with sortable columns, a row selection and an empty-state text."""

    task_activated = Signal(int)  # double click or Enter on a row: the task number
    selection_changed = Signal()
    context_requested = Signal(int, QPoint)  # task number and the global position for the menu

    def __init__(self, parent=None, compact: bool = False) -> None:
        super().__init__(parent)
        self.setAccessibleName("טבלת משימות")
        self._model = _Model(self)
        self._row_of: dict[int, int] = {}  # task id -> row number
        self.setModel(self._model)
        self.setItemDelegate(_Delegate(self))
        self.setIconSize(QSize(_DOT, _DOT))
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

        rows = self.verticalHeader()
        rows.hide()
        rows.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        rows.setDefaultSectionSize(_ROW_HEIGHT[compact])
        header = self.horizontalHeader()
        # leading edge = the right edge in this right-to-left application
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter)
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicatorClearable(True)  # a third click returns to task-number order
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        header.sortIndicatorChanged.connect(self._sort_changed)
        for i, key in enumerate(_KEYS):
            if key != "title":
                header.resizeSection(i, _WIDTHS[key])
        self._sort = ("id", False)
        self._compact = compact
        self.set_visible_columns([c[0] for c in COLUMNS if c[3 if compact else 2]])

        self.selectionModel().selectionChanged.connect(self.selection_changed)
        self.activated.connect(self._activated)
        self.empty_label = QLabel(EMPTY_TEXT, self.viewport())
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setStyleSheet(f"color: {COLORS['muted']}; background: transparent; font-size: 11pt;")
        self.set_rows([])

    # ---- rows -----------------------------------------------------------------------------------------

    def set_rows(self, rows: list[TaskRow]) -> None:
        """Show these rows in the current sort order. The selection (by task number) and the scroll position stay."""
        selected, current = self.selected_ids(), self.current_id()
        scroll = self.verticalScrollBar().value()
        selection_model = self.selectionModel()
        selection_model.blockSignals(True)
        self._model.beginResetModel()
        self._model.rows = _sorted(rows, *self._sort)
        self._row_of = {r.id: i for i, r in enumerate(self._model.rows)}
        self._model.endResetModel()
        self._select(selected, current)
        selection_model.blockSignals(False)
        self.verticalScrollBar().setValue(scroll)
        self.empty_label.setVisible(not rows)
        if set(self.selected_ids()) != set(selected):  # the same tasks in another order are not a change
            self.selection_changed.emit()

    def set_empty_text(self, text: str) -> None:
        """What to say while no row is shown (callers say something else when the workspace has no tasks yet)."""
        self.empty_label.setText(text)

    def _select(self, ids: list[int], current: int | None) -> None:
        """Select the rows of these task numbers (those still in the table) and make `current` the current row."""
        rows = sorted(self._row_of[i] for i in ids if i in self._row_of)
        last = len(COLUMNS) - 1
        picked = QItemSelection()
        start = 0
        for k, row in enumerate(rows):
            if k + 1 == len(rows) or rows[k + 1] != row + 1:  # the end of a run of neighbouring rows
                picked.select(self._model.index(rows[start], 0), self._model.index(row, last))
                start = k + 1
        self.selectionModel().select(picked, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        if current in self._row_of:
            self.selectionModel().setCurrentIndex(
                self._index(self._row_of[current]), QItemSelectionModel.SelectionFlag.NoUpdate
            )

    def _index(self, row: int) -> QModelIndex:
        """Index of a row in its first visible column (a hidden column would confuse scrolling)."""
        column = next(i for i in range(len(COLUMNS)) if not self.isColumnHidden(i))
        return self._model.index(row, column)

    def selected_ids(self) -> list[int]:
        """Task numbers of the selected rows, in display order."""
        ranges = self.selectionModel().selection()  # whole rows only: the table selects rows
        rows = sorted({row for r in ranges for row in range(r.top(), r.bottom() + 1)})
        return [self._model.rows[row].id for row in rows]

    def current_id(self) -> int | None:
        """Task number of the row with the keyboard focus, None when there is none."""
        index = self.currentIndex()
        return self._model.rows[index.row()].id if index.isValid() else None

    def select_id(self, task_id: int) -> None:
        """Select only this task and scroll to it; does nothing when it is not in the table."""
        if task_id in self._row_of:
            index = self._index(self._row_of[task_id])
            flags = QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
            self.selectionModel().setCurrentIndex(index, flags)
            self.scrollTo(index)

    # ---- columns and sorting --------------------------------------------------------------------------

    def set_visible_columns(self, keys: list[str]) -> None:
        """Show exactly these columns (always in the fixed column order). Unknown keys are ignored; if none
        is left the defaults are shown."""
        wanted = set(keys) & set(_KEYS)
        if not wanted:
            wanted = {c[0] for c in COLUMNS if c[3 if self._compact else 2]}
        for i, key in enumerate(_KEYS):
            self.setColumnHidden(i, key not in wanted)
        current = self.currentIndex()
        if current.isValid() and self.isColumnHidden(current.column()):
            # Arrow keys and the menu key need a current cell in a column that is shown.
            self.selectionModel().setCurrentIndex(
                self._index(current.row()), QItemSelectionModel.SelectionFlag.NoUpdate
            )
        header = self.horizontalHeader()
        if header.sortIndicatorSection() >= 0 and self.isColumnHidden(header.sortIndicatorSection()):
            header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)  # back to task-number order
        self._fit_title()

    def visible_columns(self) -> list[str]:
        return [key for i, key in enumerate(_KEYS) if not self.isColumnHidden(i)]

    def _sort_changed(self, column: int, order: Qt.SortOrder) -> None:
        self._sort = (_KEYS[column], order == Qt.SortOrder.DescendingOrder) if column >= 0 else ("id", False)
        self.set_rows(self._model.rows)
        if self.currentIndex().isValid():
            self.scrollTo(self._index(self.currentIndex().row()))

    def _fit_title(self) -> None:
        """The title column takes the width the other visible columns leave free (at least 180 px)."""
        others = sum(
            self.columnWidth(i) for i in range(len(COLUMNS)) if i != _TITLE and not self.isColumnHidden(i)
        )
        self.setColumnWidth(_TITLE, max(_MIN_TITLE_WIDTH, self.viewport().width() - others))

    # ---- events ---------------------------------------------------------------------------------------

    def viewportEvent(self, event) -> bool:
        """Keep the title column and the empty-state label fitted whenever the visible area changes size."""
        handled = super().viewportEvent(event)
        if event.type() == QEvent.Type.Resize:
            self._fit_title()
            self.empty_label.setGeometry(self.viewport().rect())
        return handled

    def _activated(self, index: QModelIndex) -> None:
        self.task_activated.emit(self._model.rows[index.row()].id)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        """Right click (on a row) or the menu key (on the current row) asks the page for a context menu."""
        if event.reason() == QContextMenuEvent.Reason.Keyboard:
            index = self.currentIndex()
            pos = self.visualRect(index).center() if index.isValid() else QPoint()
            global_pos = self.viewport().mapToGlobal(pos)
        else:
            index = self.indexAt(event.pos())
            global_pos = event.globalPos()
        if index.isValid():
            self.context_requested.emit(self._model.rows[index.row()].id, global_pos)
