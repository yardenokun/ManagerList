"""The window "דוח משימות לאדם": the open tasks one person has to do, in the order of his priorities.

The user picks a person; the table shows his tasks (he is the responsible person or one of the additional
participants) by the due date, then the priority, then the rank of the task giver, unless he saved an order of his
own. A row is dragged to another place with the mouse (or moved with the right-click menu or Alt+Up / Alt+Down);
"שמירת הסדר" keeps the order for this person, "ברירת מחדל" forgets it, and "ייצוא ל־Excel..." writes the file
(a worker thread, like every export). The rules of the order are in report.py.
"""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from manager_ist import logic, report
from manager_ist.repo import UserError
from manager_ist.ui import excel_ui, widgets
from manager_ist.ui.app import COLORS, icon
from manager_ist.ui.context import AppContext
from manager_ist.ui.settings_lists import caption, labelled, make_cell, make_table

NO_PERSON = "בחירת אדם..."
HINT = (
    "גררו שורה למקום אחר, או לחצו עליה בכפתור הימני ובחרו הזזה למעלה או למטה. "
    "הסדר נשמר לאדם הזה בלחיצה על שמירת הסדר."
)
# widths of the columns of the table; the column of the task (1) takes the rest
_WIDTHS = {0: 56, 2: 100, 3: 80, 4: 90, 5: 110, 6: 110, 7: 100, 8: 80}
_SCROLL_STEP = 24  # pixels per mouse move while a row is dragged above or below the table
_LEFT = Qt.MouseButton.LeftButton


class RowDrag(QObject):
    """Lets the user drag a row of a table to another place (an event filter on the table's viewport).

    A left button that went down on a row and moved by the drag distance starts the drag; a line shows where the
    row will land (above the row under the mouse when going up, below it when going down); `moved(source,
    target)` is sent when the button is released, and the row takes the place of the one under the mouse. The
    table itself is not touched: whoever listens redraws it. The press and the release still reach the table, so a
    click selects a row as usual."""

    moved = Signal(int, int)

    def __init__(self, table: QTableWidget):
        super().__init__(table)
        self.table = table
        self.source: int | None = None  # the row the left button went down on
        self.start = QPoint()
        self.dragging = False
        self.line = QFrame(table.viewport())  # where the row will land
        self.line.setFixedHeight(2)
        self.line.setStyleSheet(f"background: {COLORS['accent']};")
        self.line.hide()
        table.viewport().installEventFilter(self)

    def target_row(self, y: int) -> int:
        """The row under the height `y` of the viewport; above the first row it is the first, below the last the last."""
        row = self.table.rowAt(y)
        return row if row >= 0 else 0 if y < 0 else self.table.rowCount() - 1

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == _LEFT:
            self.start = event.position().toPoint()
            row = self.table.rowAt(self.start.y())
            self.source = row if row >= 0 else None
        elif kind == QEvent.Type.MouseMove and self.source is not None and event.buttons() & _LEFT:
            point = event.position().toPoint()
            if (
                not self.dragging
                and (point - self.start).manhattanLength() >= QApplication.startDragDistance()
            ):
                self.dragging = True
                self.table.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            if self.dragging:
                self._follow(point.y())
                return True  # the table does not extend its selection while a row is carried
        elif kind == QEvent.Type.MouseButtonRelease and event.button() == _LEFT:
            if self.dragging:
                self.moved.emit(self.source, self.target_row(event.position().toPoint().y()))
            self.source, self.dragging = None, False
            self.line.hide()
            self.table.viewport().unsetCursor()
        return False

    def _follow(self, y: int) -> None:
        """Scrolls when the mouse is above or below the table, then shows the line at the row under the mouse."""
        bar = self.table.verticalScrollBar()
        if y < 0 or y > self.table.viewport().height():
            bar.setValue(bar.value() + (_SCROLL_STEP if y > 0 else -_SCROLL_STEP))
        target = self.target_row(y)
        if target == self.source:
            self.line.hide()
            return
        rect = self.table.visualRect(self.table.model().index(target, 0))
        edge = rect.top() if target < self.source else rect.bottom() + 1
        self.line.setGeometry(0, edge - 1, self.table.viewport().width(), 2)
        self.line.show()
        self.line.raise_()


class PersonReportDialog(QDialog):
    """Pick a person, put his tasks in order, save the order, write the Excel file. Modal."""

    def __init__(self, ctx: AppContext, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.person_id: int | None = None  # nobody is chosen when the window opens
        self.rows: list[logic.TaskRow] = []  # the tasks of that person in the order shown
        self.saved = False  # an order of his own is saved
        self.dirty = False  # the order shown was changed and not saved
        self.setWindowTitle("דוח משימות לאדם")
        self.setWindowFlags(  # minimize, maximize and close buttons, freely resizable (DESIGN section 7)
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setMinimumSize(900, 480)
        self.resize(1040, 600)

        self.person_combo = QComboBox()
        self.person_combo.setAccessibleName("אדם")
        self.person_combo.setMinimumWidth(260)
        self.person_combo.addItem(NO_PERSON, None)
        for person in ctx.repo.list_people():
            self.person_combo.addItem(person["name"], person["id"])
        self.person_combo.currentIndexChanged.connect(self._person_changed)
        self.table = make_table([header for _key, header in report.COLUMNS], fixed=_WIDTHS)
        self.table.setAccessibleName("משימות האדם")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.drag = RowDrag(self.table)
        queued = Qt.ConnectionType.QueuedConnection  # the table is redrawn after the release was handled
        self.drag.moved.connect(self._move, queued)
        self.up_action = self._make_action("הזזה למעלה", "arrow-up", "Alt+Up", -1)
        self.down_action = self._make_action("הזזה למטה", "arrow-down", "Alt+Down", 1)
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.save_button = self._make_button("שמירת הסדר", "device-floppy", self._save)
        self.default_button = self._make_button("ברירת מחדל", "restore", self._reset)
        self.export_button = self._make_button("ייצוא ל־Excel...", "file-export", self._export, primary=True)
        close = self._make_button("סגירה", None, self.reject)

        top = QHBoxLayout()
        top.addWidget(labelled("אדם:", self.person_combo))
        top.addWidget(self.person_combo)
        top.addStretch(1)
        buttons = QHBoxLayout()
        for button in (self.export_button, self.save_button, self.default_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addLayout(top)
        layout.addWidget(caption(HINT))
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        self._fill()
        widgets.fit_to_screen(self)

    def _make_button(self, text: str, icon_name: str | None, slot, primary: bool = False) -> QPushButton:
        button = QPushButton(text)
        button.setAutoDefault(False)  # Enter in the table must not export or save
        if icon_name:
            button.setIcon(icon(icon_name, COLORS["accent_text"] if primary else None))
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(lambda _checked=False: slot())
        return button

    def _make_action(self, text: str, icon_name: str, keys: str, delta: int) -> QAction:
        """A move of the selected row by one place: in the right-click menu and on a key of the table."""
        action = QAction(icon(icon_name), text, self.table)
        action.setShortcut(QKeySequence(keys))
        action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        action.setShortcutVisibleInContextMenu(False)  # the key names are Latin: the menu says what it does
        action.triggered.connect(lambda _checked=False: self._move_selected(delta))
        self.table.addAction(action)
        return action

    # ------------------------------------------------------------------ the person and his tasks

    def _person_changed(self) -> None:
        person_id = self.person_combo.currentData()
        if person_id == self.person_id:
            return
        if not self._may_leave():
            self._show_person(self.person_id)  # stays with the person whose order is not saved
            return
        self.person_id = person_id
        self.saved = self.dirty = False
        self.rows = []
        if person_id is not None:
            repo = self.ctx.repo
            mine = report.person_tasks(self.ctx.tasks(), repo.task_participants(), person_id)
            order = repo.person_task_order(person_id)
            self.rows, self.saved = report.ordered(mine, order), bool(order)
        self._fill()

    def _show_person(self, person_id: int | None) -> None:
        self.person_combo.blockSignals(True)
        self.person_combo.setCurrentIndex(max(0, self.person_combo.findData(person_id)))
        self.person_combo.blockSignals(False)

    def _person_name(self) -> str:
        return self.person_combo.currentText() if self.person_id is not None else ""

    def _fill(self, select: int | None = None) -> None:
        """Draws the table and the line under it from `self.rows`, and sets the buttons."""
        self.table.setRowCount(len(self.rows))
        for row, line in enumerate(report.report_rows(self.rows)):
            for column, (key, _header) in enumerate(report.COLUMNS):
                value = line[key]
                text = logic.fmt_date(value) if isinstance(value, date) else str(value or "")
                cell = make_cell(text)
                cell.setToolTip(text)
                self.table.setItem(row, column, cell)
        if select is not None:
            self.table.setCurrentCell(
                select, 0
            )  # never selectRow: it selects nothing in a right-to-left table
        self.status.setText(self._status_text())
        self._sync_buttons()

    def _status_text(self) -> str:
        if self.person_id is None:
            return "בחרו אדם כדי לראות את המשימות שהוא צריך לבצע."
        if not self.rows:
            return "אין משימות פתוחות לאדם הזה" + ("." if self.ctx.sees_everything() else " בתצוגה שלך.")
        if self.dirty:
            order = "הסדר שונה ולא נשמר"
        else:
            order = "הסדר שנשמר" if self.saved else 'הסדר לפי מועד היעד (תג"ב)'
        return f"{excel_ui._count_tasks(len(self.rows))} פתוחות. {order}."

    def _sync_buttons(self) -> None:
        row = self.table.currentRow() if self.table.selectedItems() else -1
        self.up_action.setEnabled(row > 0)
        self.down_action.setEnabled(0 <= row < len(self.rows) - 1)
        self.save_button.setEnabled(self.dirty)
        self.default_button.setEnabled(self.saved or self.dirty)
        self.export_button.setEnabled(bool(self.rows))

    # ------------------------------------------------------------------ the order

    def _move(self, source: int, target: int) -> None:
        """Puts the task of row `source` in row `target`; the tasks between them shift by one."""
        if source == target or not (0 <= source < len(self.rows) and 0 <= target < len(self.rows)):
            return
        self.rows.insert(target, self.rows.pop(source))
        self.dirty = True
        self._fill(select=target)

    def _move_selected(self, delta: int) -> None:
        if self.table.selectedItems():
            row = self.table.currentRow()
            self._move(row, row + delta)

    def _build_menu(self) -> QMenu:
        menu = QMenu(self.table)
        menu.addAction(self.up_action)
        menu.addAction(self.down_action)
        return menu

    def _context_menu(self, point: QPoint) -> None:
        row = self.table.rowAt(point.y())
        if row < 0:
            return
        self.table.setCurrentCell(row, 0)
        menu = self._build_menu()
        menu.exec(self.table.viewport().mapToGlobal(point))
        menu.deleteLater()

    def _save(self) -> bool:
        """Keeps the order shown for this person. False (after saying why) when it could not be saved. The places
        of tasks that this user does not see (the view of his unit) stay as they were, after the shown ones."""
        repo = self.ctx.repo
        seen = {row.id for row in self.ctx.tasks()}
        unseen = [task_id for task_id in repo.person_task_order(self.person_id) if task_id not in seen]
        try:
            repo.set_person_task_order(self.person_id, [r.id for r in self.rows] + unseen)
        except UserError as problem:
            widgets.error(self, str(problem))
            return False
        self.saved, self.dirty = True, False
        self._fill(select=self.table.currentRow() if self.table.selectedItems() else None)
        return True

    def _reset(self) -> None:
        """Back to the default order. Forgets the order that was saved (the question says so first)."""
        what = "הסדר ששמרתם לאדם הזה יימחק" if self.saved else "השינויים בסדר, שלא נשמרו, יבוטלו"
        if not widgets.ask(
            self,
            f'{what}, והמשימות יסודרו לפי מועד היעד (תג"ב), העדיפות ודרגת נותן המשימה. להמשיך?',
            yes="חזרה לברירת מחדל",
            no="ביטול",
        ):
            return
        try:
            self.ctx.repo.reset_person_task_order(self.person_id)
        except UserError as problem:
            widgets.error(self, str(problem))
            return
        self.rows = report.default_order(self.rows)
        self.saved = self.dirty = False
        self._fill()

    def _may_leave(self) -> bool:
        """True when nothing would be lost: the order is saved, or the user said to leave it unsaved."""
        if not self.dirty:
            return True
        choice = widgets.choose(
            self, "הסדר של המשימות שונה ולא נשמר. לשמור אותו?", ["שמירה", "ללא שמירה", "חזרה"], default=0
        )
        return self._save() if choice == 0 else choice == 1

    def reject(self) -> None:
        """Closing (the button, Esc or the title bar's X) asks first when the order shown is not saved."""
        if self._may_leave():
            super().reject()

    # ------------------------------------------------------------------ the file

    def _export(self) -> None:
        name, day = self._person_name(), self.ctx.today()
        file_name = f"דוח משימות {logic.safe_folder_name(name, 40)} {day:%Y-%m-%d}".replace("  ", " ")
        path = widgets.pick_save_file(
            self, "ייצוא דוח משימות ל־Excel", excel_ui.EXCEL_FILTER, f"{file_name}.xlsx"
        )
        if path and excel_ui._write_file(self, path, report.write_person_report, name, self.rows, day):
            widgets.say(self, f"הקובץ נשמר:\n{widgets.ltr(path)}\n\nמספר המשימות: {len(self.rows)}")


def open_dialog(ctx: AppContext, parent: QWidget | None) -> None:
    """Opens the window "דוח משימות לאדם" and waits until it is closed."""
    dialog = PersonReportDialog(ctx, parent)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
