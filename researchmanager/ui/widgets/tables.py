"""Small helpers for item views in this right-to-left application."""

from __future__ import annotations

from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QTableWidget

_FLAGS = QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows


def select_row(table: QTableWidget, row: int) -> None:
    """Make *row* current and selected.

    Never call ``QTableView.selectRow`` in this application: under a right-to-left layout Qt computes the
    target column at x = viewport width (one pixel out of range), gets an invalid index and silently clears the
    selection and the current row. ``setCurrentCell`` with explicit flags is unaffected.
    """
    if 0 <= row < table.rowCount():
        table.setCurrentCell(row, 0, _FLAGS)


def selected_row(table: QTableWidget) -> int | None:
    rows = table.selectionModel().selectedRows()
    if rows:
        return rows[0].row()
    row = table.currentRow()
    return row if row >= 0 else None
