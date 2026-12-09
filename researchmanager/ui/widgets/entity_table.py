"""Read-only table of entities (people, projects, tasks, types ...) with stable ids, Hebrew sorting and filtering.

* Rows are identified by the entity ``id`` (kept in the first cell), never by row number, so sorting, filtering and
  refreshes never lose track of the selection.
* Text sorts with ``QCollator(he_IL)`` in numeric mode; numbers/dates sort by value; missing values sort last.
* ``apply_filter`` matches a niqqud-insensitive, final-letter-folded needle against every displayed cell.
* Never uses ``QTableView.selectRow`` (invalid column under RTL): selection goes through ``select_row``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QCollator, QItemSelectionModel, QLocale, QPoint, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QMenu,
    QStackedLayout,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from researchmanager.core import store
from researchmanager.i18n import fmt_iso_date, fmt_iso_datetime, fmt_num, fmt_pct, ltr, t
from researchmanager.ui.widgets.empty_state import EmptyState
from researchmanager.ui.widgets.tables import select_row

ID_ROLE = Qt.ItemDataRole.UserRole
KINDS = ("text", "number", "percent", "date", "datetime", "ltr", "bool")

_collator: QCollator | None = None


def collator() -> QCollator:
    """Hebrew collation, numeric aware ("משימה 2" before "משימה 10"). Created lazily on first use."""
    global _collator
    if _collator is None:
        _collator = QCollator(QLocale("he_IL"))
        _collator.setNumericMode(True)
    return _collator


@dataclass(frozen=True)
class Column:
    """One table column. ``title`` is already translated.

    ``formatter(value, row) -> str`` overrides the default display for the kind. ``decorate(row, item)`` may set an
    icon, foreground or tooltip on the finished cell (pair colours with text/icons, never colour alone).
    ``sort_value(value, row)`` overrides the sort key. ``stretch`` columns take the remaining width.
    """

    key: str
    title: str
    kind: str = "text"
    width: int | None = None
    stretch: bool = False
    formatter: Callable[[Any, Mapping[str, Any]], str] | None = None
    decorate: Callable[[Mapping[str, Any], QTableWidgetItem], None] | None = None
    sort_value: Callable[[Any, Mapping[str, Any]], Any] | None = None

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown column kind {self.kind!r}")


def _get(row: Mapping[str, Any], key: str) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def display_text(column: Column, value: Any, row: Mapping[str, Any]) -> str:
    if column.formatter is not None:
        return column.formatter(value, row)
    if value is None or value == "":
        return ""
    kind = column.kind
    if kind == "number":
        return fmt_num(value, 0 if float(value).is_integer() else 2)
    if kind == "percent":
        return fmt_pct(float(value))
    if kind == "date":
        return fmt_iso_date(str(value))
    if kind == "datetime":
        return fmt_iso_datetime(str(value))
    if kind == "ltr":
        return ltr(value)
    if kind == "bool":
        return t("common.yes") if value else t("common.no")
    return str(value)


def _sort_key(column: Column, value: Any, row: Mapping[str, Any]) -> tuple[int, Any]:
    if column.sort_value is not None:
        value = column.sort_value(value, row)
    if value is None or value == "":
        return (1, "")
    if column.kind in ("number", "percent"):
        return (0, float(value))
    if column.kind == "bool":
        return (0, 1 if value else 0)
    return (0, str(value))


class _Item(QTableWidgetItem):
    """Cell whose ordering comes from a precomputed key (Hebrew collation for text)."""

    def __init__(self, text: str, key: tuple[int, Any]) -> None:
        super().__init__(text)
        self.sort_key = key

    def __lt__(self, other: QTableWidgetItem) -> bool:
        a = self.sort_key
        b = getattr(other, "sort_key", None)
        if b is None:
            return super().__lt__(other)
        if a[0] != b[0]:
            return a[0] < b[0]
        if isinstance(a[1], str):
            return collator().compare(a[1], str(b[1])) < 0
        return a[1] < b[1]


class EntityTable(QTableWidget):
    """Single/extended-selection, read-only table keyed by entity id."""

    row_activated = Signal(int)  # id (double click / Enter)
    current_id_changed = Signal(object)  # id or None
    context_requested = Signal(object, QPoint)  # id or None, global position

    def __init__(
        self,
        columns: Sequence[Column],
        *,
        multi: bool = False,
        accessible_name: str = "",
        default_sort: tuple[str, Qt.SortOrder] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """*default_sort* = (column key, order). Without it rows keep the order the caller supplied until the user
        clicks a header (no misleading sort arrow)."""
        super().__init__(0, len(columns), parent)
        self.columns = list(columns)
        self._rows: dict[int, Mapping[str, Any]] = {}
        self._search: dict[int, str] = {}
        self._filter_needle = ""
        self.setHorizontalHeaderLabels([c.title for c in self.columns])
        if accessible_name:
            self.setAccessibleName(accessible_name)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection if multi else QAbstractItemView.SelectionMode.SingleSelection
        )
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header = self.horizontalHeader()
        header.setHighlightSections(False)
        header.setSortIndicatorShown(True)
        header.setSectionsClickable(True)
        for index, column in enumerate(self.columns):
            if column.stretch:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
            elif column.width:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.Fixed)
                self.setColumnWidth(index, column.width)
            else:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
        if not any(c.stretch for c in self.columns) and self.columns:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.setSortingEnabled(True)
        if default_sort is not None:
            keys = [c.key for c in self.columns]
            self.sortItems(keys.index(default_sort[0]), default_sort[1])
        self.customContextMenuRequested.connect(self._on_context)
        self.itemDoubleClicked.connect(self._on_double_click)
        self.itemSelectionChanged.connect(lambda: self.current_id_changed.emit(self.current_id()))

    # ------------------------------------------------------------------ data
    def set_rows(self, rows: Iterable[Mapping[str, Any]], *, id_key: str = "id") -> None:
        """Replace the contents, keeping the selected ids (and the sort) where those rows still exist."""
        keep = self.selected_ids()
        current = self.current_id()
        header = self.horizontalHeader()
        sort_col, sort_order = header.sortIndicatorSection(), header.sortIndicatorOrder()
        self.blockSignals(True)
        self.setSortingEnabled(False)
        self.clearContents()
        self._rows = {}
        self._search = {}
        data = list(rows)
        self.setRowCount(len(data))
        for r, row in enumerate(data):
            row_id = int(row[id_key])
            self._rows[row_id] = row
            parts = []
            for c, column in enumerate(self.columns):
                value = _get(row, column.key)
                text = display_text(column, value, row)
                item = _Item(text, _sort_key(column, value, row))
                item.setData(ID_ROLE, row_id)
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if column.decorate is not None:
                    column.decorate(row, item)
                self.setItem(r, c, item)
                parts.append(text)
            self._search[row_id] = store.norm(" ".join(parts))
        self.setSortingEnabled(True)
        if 0 <= sort_col < self.columnCount():
            self.sortItems(sort_col, sort_order)
        self.blockSignals(False)
        self.apply_filter(self._filter_needle, raw=True)
        restored = False
        for row_id in keep:
            restored = self.select_id(row_id, extend=restored) or restored
        if not restored and current is not None:
            self.select_id(current)
        self.current_id_changed.emit(self.current_id())

    def total_count(self) -> int:
        return len(self._rows)

    def visible_count(self) -> int:
        return sum(1 for r in range(self.rowCount()) if not self.isRowHidden(r))

    def row_data(self, row_id: int) -> Mapping[str, Any] | None:
        return self._rows.get(row_id)

    def ids(self, *, visible_only: bool = True) -> list[int]:
        out = []
        for r in range(self.rowCount()):
            if visible_only and self.isRowHidden(r):
                continue
            out.append(self.row_id_at(r))
        return out

    def row_id_at(self, row: int) -> int:
        item = self.item(row, 0)
        return int(item.data(ID_ROLE)) if item is not None else -1

    def row_of(self, row_id: int) -> int | None:
        for r in range(self.rowCount()):
            if self.row_id_at(r) == row_id:
                return r
        return None

    # ------------------------------------------------------------------ selection
    def current_id(self) -> int | None:
        rows = self.selectionModel().selectedRows()
        return self.row_id_at(rows[0].row()) if rows else None

    def selected_ids(self) -> list[int]:
        return [self.row_id_at(i.row()) for i in self.selectionModel().selectedRows()]

    def select_id(self, row_id: int, *, extend: bool = False) -> bool:
        row = self.row_of(row_id)
        if row is None or self.isRowHidden(row):
            return False
        if extend and self.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection:
            self.setCurrentCell(row, 0, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        else:
            select_row(self, row)
        return True

    def select_first(self) -> None:
        for r in range(self.rowCount()):
            if not self.isRowHidden(r):
                select_row(self, r)
                return

    # ------------------------------------------------------------------ filtering
    def apply_filter(self, text: str, *, raw: bool = False) -> int:
        """Hide rows whose cells do not contain every word of *text*; returns the number of visible rows."""
        needle = text if raw else store.norm(text)
        self._filter_needle = needle
        words = needle.split()
        shown = 0
        for r in range(self.rowCount()):
            haystack = self._search.get(self.row_id_at(r), "")
            visible = all(w in haystack for w in words)
            self.setRowHidden(r, not visible)
            shown += visible
        return shown

    def filter_text(self) -> str:
        return self._filter_needle

    # ------------------------------------------------------------------ events
    def _on_double_click(self, item: QTableWidgetItem) -> None:
        self.row_activated.emit(int(item.data(ID_ROLE)))

    def _on_context(self, pos: QPoint) -> None:
        item = self.itemAt(pos)
        row_id = int(item.data(ID_ROLE)) if item is not None else None
        if item is not None and row_id not in self.selected_ids():
            self.select_id(row_id)
        self.context_requested.emit(row_id, self.viewport().mapToGlobal(pos))

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            row_id = self.current_id()
            if row_id is not None:
                self.row_activated.emit(row_id)
                return
        super().keyPressEvent(event)


def popup_menu(parent: QWidget, pos: QPoint, entries: Sequence[tuple[str, Callable[[], None], bool] | None]) -> QMenu:
    """Show a context menu at *pos*. ``entries``: (label, callback, enabled) or ``None`` for a separator.

    Returns the menu (non-blocking tests can call ``menu.actions()``); it is shown with ``exec``.
    """
    menu = build_menu(parent, entries)
    menu.exec(pos)
    return menu


def build_menu(parent: QWidget, entries: Sequence[tuple[str, Callable[[], None], bool] | None]) -> QMenu:
    menu = QMenu(parent)
    for entry in entries:
        if entry is None:
            menu.addSeparator()
            continue
        label, callback, enabled = entry
        action = menu.addAction(label)
        action.setEnabled(enabled)
        action.triggered.connect(lambda _checked=False, cb=callback: cb())
    return menu


class EntityView(QWidget):
    """EntityTable plus the right placeholder: "nothing yet" (with an optional action) or "no matches"."""

    row_activated = Signal(int)
    current_id_changed = Signal(object)
    context_requested = Signal(object, QPoint)
    empty_action_clicked = Signal()

    def __init__(
        self,
        columns: Sequence[Column],
        *,
        empty_title: str,
        empty_hint: str = "",
        empty_action: str = "",
        multi: bool = False,
        accessible_name: str = "",
        empty_icon: str = "circle-dashed",
        default_sort: tuple[str, Qt.SortOrder] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._empty_texts = (empty_title, empty_hint, empty_action)
        self._empty_icon = empty_icon
        self.table = EntityTable(columns, multi=multi, accessible_name=accessible_name, default_sort=default_sort)
        self.empty = EmptyState(*self._empty_texts, icon_name=empty_icon)
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.addWidget(self.table)
        self._stack.addWidget(self.empty)
        self.table.row_activated.connect(self.row_activated)
        self.table.current_id_changed.connect(self.current_id_changed)
        self.table.context_requested.connect(self.context_requested)
        self.empty.action_clicked.connect(self._on_empty_action)
        self._showing_no_results = False
        self._update_view()

    # --- forwarded API
    def set_rows(self, rows: Iterable[Mapping[str, Any]], *, id_key: str = "id") -> None:
        self.table.set_rows(rows, id_key=id_key)
        self._update_view()

    def apply_filter(self, text: str) -> int:
        shown = self.table.apply_filter(text)
        self._update_view()
        return shown

    def clear_filter(self) -> None:
        self.apply_filter("")

    def set_empty_action_enabled(self, enabled: bool) -> None:
        self.empty.set_action_enabled(enabled)

    def current_id(self) -> int | None:
        return self.table.current_id()

    def selected_ids(self) -> list[int]:
        return self.table.selected_ids()

    def select_id(self, row_id: int) -> bool:
        return self.table.select_id(row_id)

    def showing_placeholder(self) -> bool:
        return self._stack.currentWidget() is self.empty

    def showing_no_results(self) -> bool:
        return self.showing_placeholder() and self._showing_no_results

    # --- internals
    def _update_view(self) -> None:
        total = self.table.total_count()
        if total == 0:
            self._showing_no_results = False
            self.empty.set_texts(*self._empty_texts)
            self.empty.set_icon_name(self._empty_icon)
            self._stack.setCurrentWidget(self.empty)
        elif self.table.visible_count() == 0:
            self._showing_no_results = True
            self.empty.set_texts(t("widgets.no_results"), t("widgets.no_results_hint"), t("widgets.clear_search"))
            self.empty.set_icon_name("search")
            self._stack.setCurrentWidget(self.empty)
        else:
            self._showing_no_results = False
            self._stack.setCurrentWidget(self.table)

    def _on_empty_action(self) -> None:
        if self._showing_no_results:
            self.clear_filter()
            self.empty_action_clicked.emit()  # lets the page also clear its search box
        else:
            self.empty_action_clicked.emit()
