"""The editors of the settings page that work on lists of items.

`ListEditor` is the one editor behind people, task types, subjects, subtopics, statuses and priorities (add, rename,
reorder, archive, delete); `SubjectsSection` puts the subjects next to the subtopics of the selected one;
`StepsSection` edits the default steps of a task type.

Every edit is written to the repository at once. An edit the repository refuses (`UserError`: empty or duplicate
name, a rule that must stay true, ...) is shown in red under the editor and the widget shows the stored value again.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import pairwise

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.app import COLORS, icon

START = Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter  # the right edge in this RTL application
ROW_HEIGHT = 36
MIN_COLUMN = 100  # no column of a list shrinks below this; the table scrolls sideways instead
USAGE_WIDTH = 150  # 'בשימוש ב־13 משימות' with its cell padding
COMBO_PADDING = 60  # drop-down arrow, combo padding and border, plus the table cell padding around it
DELETE_TEXT = "מחיקה..."  # the tool button and the menu item that delete the selected item
HINT = "לחיצה כפולה על שם מאפשרת לשנות אותו. כל שינוי נשמר מיד."
EMPTY_HINT = "אין עדיין פריטים ברשימה. אפשר להוסיף את הראשון בשדה שמעל הטבלה."
NO_SUBJECT_HINT = "יש לבחור נושא כדי לערוך את תתי־הנושאים שלו."
STEPS_NOTE = "שינוי ברירות המחדל אינו משנה משימות שכבר נוצרו. לחיצה כפולה על שלב מאפשרת לשנות אותו."
NO_TYPE_HINT = "אין סוגי משימות פעילים. אפשר להוסיף סוג בסעיף סוגי משימות."
STEPS_EMPTY = "לסוג משימה זה אין עדיין שלבי ברירת מחדל. אפשר להוסיף את הראשון בשדה שמעל הטבלה. "


def tasks_using(count: int, what: str = "בפריט") -> str:
    """'יש 3 משימות שמשתמשות בפריט' for the question before deleting (`what` is the thing they use)."""
    return f"יש משימה אחת שמשתמשת {what}" if count == 1 else f"יש {count} משימות שמשתמשות {what}"


def usage_text(count: int) -> str:
    """'בשימוש ב־3 משימות' for the usage column and for the question before archiving."""
    if count == 0:
        return "לא בשימוש"
    return "בשימוש במשימה אחת" if count == 1 else f"בשימוש ב־{count} משימות"


# ------------------------------------------------------------------------------------------------ small pieces


class ErrorLine(QLabel):
    """A red line for an edit the repository refused. It is hidden while there is nothing to report."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("error")
        self.setWordWrap(True)
        self.hide()

    @contextmanager
    def guard(self, undo: Callable[[], None] | None = None):
        """Wraps one edit. A UserError raised inside is shown here instead of propagating, and `undo` (usually
        the reload of the widget) then runs so that the widget shows the stored value again."""
        self.hide()
        try:
            yield
        except UserError as e:
            self.setText(str(e))
            self.show()
            if undo:
                QTimer.singleShot(0, self, undo)


def make_table(headers: list[str], fixed: dict[int, int] | None = None) -> QTableWidget:
    """A table in the look of the settings: whole rows are selected, headers are on the right. The columns in
    `fixed` (column -> width) keep their width, the others share the rest."""
    fixed = fixed or {}
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    header = table.horizontalHeader()
    header.setDefaultAlignment(START)
    header.setHighlightSections(False)
    for column in range(len(headers)):
        fixed_width = column in fixed
        header.setSectionResizeMode(
            column, QHeaderView.ResizeMode.Fixed if fixed_width else QHeaderView.ResizeMode.Stretch
        )
        if fixed_width:
            table.setColumnWidth(column, fixed[column])
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(
        QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
    )
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setWordWrap(False)
    table.findChild(QAbstractButton).setToolTip("בחירת כל השורות")  # Qt's select-all corner button
    return table


def make_cell(text: str, editable: bool = False, muted: bool = False) -> QTableWidgetItem:
    """A table cell on the right edge; `muted` shows it in the secondary text colour (archived items)."""
    cell = QTableWidgetItem(text)
    flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
    cell.setFlags(flags | Qt.ItemFlag.ItemIsEditable if editable else flags)
    cell.setTextAlignment(START)
    if muted:
        cell.setForeground(QBrush(QColor(COLORS["muted"])))
    return cell


def make_button(text: str, icon_name: str, slot: Callable[[], None], primary: bool = False) -> QPushButton:
    """A push button with an icon; `slot` is called without arguments."""
    button = QPushButton(text)
    button.setIcon(icon(icon_name, COLORS["accent_text"] if primary else None))
    if primary:
        button.setObjectName("primary")
    button.clicked.connect(lambda _checked=False: slot())
    return button


def make_tool_button(icon_name: str, tooltip: str, slot: Callable[[], None]) -> QToolButton:
    """A small icon-only button (it takes little room, so editors can sit side by side)."""
    button = QToolButton()
    button.setIcon(icon(icon_name))
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.clicked.connect(lambda _checked=False: slot())
    return button


def labelled(text: str, field: QWidget) -> QLabel:
    """A label that names `field`: clicking it focuses the field and a screen reader reads it with the field."""
    label = QLabel(text)
    label.setBuddy(field)
    return label


def caption(text: str) -> QLabel:
    """A small muted line of explanation."""
    label = QLabel(text)
    label.setObjectName("muted")
    label.setWordWrap(True)
    return label


def _fill_combo(combo: QComboBox, choices: list[tuple[str, object]], value: object) -> None:
    """Fills a combo box and selects `value`. Its width does not depend on the longest choice."""
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(6)
    combo.clear()
    for text, data in choices:
        combo.addItem(text, data)
    combo.setCurrentIndex(max(0, combo.findData(value)))
    combo.setToolTip(combo.currentText())  # a long name is cut in a narrow cell
    combo.view().setMinimumWidth(combo.view().sizeHintForColumn(0) + 32)  # the drop-down may be wider than the box


def _escape_clears(field: QLineEdit) -> None:
    shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), field)
    shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
    shortcut.activated.connect(field.clear)


class FolderField(QWidget):
    """The path of a folder (always left to right) with a browse button and a button that opens the folder."""

    committed = Signal(str)  # the text was edited (Enter or focus lost) or a folder was picked

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.edit = widgets.LtrLineEdit()
        self.edit.setPlaceholderText("ללא תיקייה")
        self.edit.setAccessibleName("תיקייה")
        self.edit.editingFinished.connect(lambda: self.committed.emit(self.edit.text()))
        self.edit.textChanged.connect(lambda text: self.open_button.setEnabled(bool(text.strip())))
        self.browse_button = QToolButton()
        self.browse_button.setIcon(icon("folder"))
        self.browse_button.setToolTip("בחירת תיקייה...")
        self.browse_button.setAccessibleName("בחירת תיקייה")
        self.browse_button.clicked.connect(self._browse)
        self.open_button = QToolButton()
        self.open_button.setIcon(icon("external-link"))
        self.open_button.setToolTip("פתיחת התיקייה בסייר הקבצים")
        self.open_button.setAccessibleName("פתיחת התיקייה")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(lambda: widgets.open_folder_in_explorer(self, self.text()))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.edit, 1)
        layout.addWidget(self.browse_button)
        layout.addWidget(self.open_button)

    def text(self) -> str:
        return self.edit.text().strip()

    def setText(self, text: str) -> None:
        self.edit.setText(text)

    def _browse(self) -> None:
        path = widgets.pick_folder(self, "בחירת תיקייה", self.text() or None)
        if path:
            self.edit.setText(path)
            self.committed.emit(path)


# ------------------------------------------------------------------------------------------------ list editor


@dataclass(frozen=True)
class Column:
    """An extra column of a ListEditor: a combo box in every row. `key` is the repo field (also the keyword of add
    and update); `choices(current)` gives [(text, value)]. A choice that is more than one repo field (the status
    kind "recurring" is a kind AND a flag) says so with `read` (the choice of an item) and `write` (the fields of
    a choice); both default to the field `key`."""

    key: str
    title: str
    choices: Callable[[object], list[tuple[str, object]]]
    read: Callable[[dict], object] | None = None
    write: Callable[[object], dict] | None = None

    def value_of(self, item: dict) -> object:
        return self.read(item) if self.read else item[self.key]

    def fields_for(self, value: object) -> dict:
        return self.write(value) if self.write else {self.key: value}


def _operations(repo, table: str, scope: Callable[[], int | None] | None):
    """The repo calls behind one kind of list as (list, add, change, archive, move). `move` is None for people,
    who are kept in alphabetical order. `scope` tells which subject's subtopics are edited."""
    if table == "person":
        return repo.list_people, repo.add_person, repo.update_person, repo.set_person_archived, None
    if table == "subtopic":
        return (
            lambda archived: repo.list_subtopics(scope(), archived),
            lambda name: repo.add_subtopic(scope(), name),
            repo.update_subtopic,
            repo.set_subtopic_archived,
            repo.move_subtopic,
        )
    return (
        lambda archived: repo.list_items(table, archived),
        lambda name, **extras: repo.add_item(table, name, **extras),
        lambda item_id, **fields: repo.update_item(table, item_id, **fields),
        lambda item_id, flag: repo.set_archived(table, item_id, flag),
        lambda item_id, delta: repo.move_item(table, item_id, delta),
    )


class ListEditor(QWidget):
    """Add, rename, reorder, archive, restore and delete the items of one list, with how many tasks use each.

    `table` is a lookup table of the repo ("status", "priority", ...), "person" or "subtopic"; `title`
    names the list for screen readers. `columns` are the extra fields of an item. `scope()` gives the subject
    whose subtopics are listed (None = no subject chosen: the editor is disabled).
    """

    selected = Signal(object)  # id of the selected item, None when nothing is selected; fires only on a change

    def __init__(
        self,
        ctx,
        table: str,
        title: str,
        placeholder: str,
        columns: tuple[Column, ...] = (),
        scope: Callable[[], int | None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.repo = ctx.repo
        self.source = table
        self.columns = columns
        self._scope = scope
        self._list, self._add, self._change, self._archive, self._move = _operations(ctx.repo, table, scope)
        self._items: list[dict] = []
        self._wanted: int | None = None  # item to select after the next reload (a new or an edited item)
        self._last_selected: int | None = None
        self._state_column = 2 + len(columns)  # columns: name, extras..., usage, state

        self.error = ErrorLine()
        self.table = make_table(
            ["שם", *(c.title for c in columns), "שימוש", "מצב"],
            fixed={
                **{i: MIN_COLUMN + 20 for i in range(1, len(columns) + 1)},
                self._state_column - 1: USAGE_WIDTH,
                self._state_column: MIN_COLUMN,
            },
        )
        self.table.setAccessibleName(title)
        self.table.horizontalHeader().setMinimumSectionSize(MIN_COLUMN)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.itemChanged.connect(self._renamed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_menu)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(self._build_add_row(placeholder))
        layout.addWidget(self.error)
        layout.addWidget(self.table, 1)
        layout.addLayout(self._build_tools())
        self.hint = caption(HINT)
        layout.addWidget(self.hint)
        self.reload()

    def _build_add_row(self, placeholder: str) -> QGridLayout:
        """Captions above the fields (when there are extra fields), the add button at the end."""
        row = QGridLayout()
        row.setHorizontalSpacing(8)
        row.setVerticalSpacing(4)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(placeholder)
        self.name_edit.setAccessibleName(placeholder)
        self.name_edit.returnPressed.connect(self._add_clicked)
        _escape_clears(self.name_edit)
        self.inputs: dict[str, QComboBox] = {}  # extra field -> its input in the add row
        fields = [("שם", self.name_edit)]
        for column in self.columns:
            self.inputs[column.key] = QComboBox()
            self.inputs[column.key].setAccessibleName(column.title)
            fields.append((column.title, self.inputs[column.key]))
        for position, (title, field) in enumerate(fields):
            if self.columns:
                row.addWidget(caption(title), 0, position)
            row.addWidget(field, 1, position)
            row.setColumnStretch(position, 3 if field is self.name_edit else 2)
        self.add_button = make_button("הוספה", "plus", self._add_clicked, primary=True)
        row.addWidget(self.add_button, 1, len(fields))
        return row

    def _build_tools(self) -> QHBoxLayout:
        tools = QHBoxLayout()
        self.up_button = make_tool_button("arrow-up", "הזזה למעלה", lambda: self._move_clicked(-1))
        self.down_button = make_tool_button("arrow-down", "הזזה למטה", lambda: self._move_clicked(1))
        self.archive_button = make_button("", "archive", self._archive_clicked)
        self.delete_button = make_tool_button("trash", DELETE_TEXT, self._delete_clicked)
        self.show_archived = QCheckBox("הצג בארכיון")
        self.show_archived.setMinimumHeight(28)
        self.show_archived.toggled.connect(lambda _checked: self.reload())
        for button in (self.up_button, self.down_button):
            button.setVisible(self._move is not None)
            tools.addWidget(button)
        tools.addWidget(self.archive_button)
        tools.addWidget(self.delete_button)
        tools.addStretch(1)
        tools.addWidget(self.show_archived)
        return tools

    # ---- showing --------------------------------------------------------------------------------------

    def current_item(self) -> dict | None:
        row = self.table.currentRow()
        return self._items[row] if 0 <= row < len(self._items) and self.table.selectedItems() else None

    def current_id(self) -> int | None:
        item = self.current_item()
        return item["id"] if item else None

    def reload(self) -> None:
        """Redraws the table from the repository. The selected item (or the one just added or edited) stays
        selected; the add row keeps what the user typed."""
        keep = self._wanted if self._wanted is not None else self.current_id()
        self._wanted = None
        usable = self._scope is None or self._scope() is not None
        self.setEnabled(usable)
        archived_too = self.show_archived.isChecked()
        self._items = self._list(archived_too) if usable else []
        for column in self.columns:
            combo = self.inputs[column.key]
            _fill_combo(combo, column.choices(None), combo.currentData())
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._items))
        usage = self.repo.usage_counts(self.source) if self._items else {}  # one query for the whole list
        for row, item in enumerate(self._items):
            self._fill_row(row, item, usage.get(item["id"], 0))
        self.table.setColumnHidden(self._state_column, not archived_too)
        self.table.blockSignals(False)
        self._fit_combo_columns()
        self._set_tab_order()
        self.hint.setText(HINT if self._items else EMPTY_HINT if usable else NO_SUBJECT_HINT)
        for row, item in enumerate(self._items):
            if item["id"] == keep:
                self.table.setCurrentCell(row, 0)  # never selectRow: it selects nothing in a right-to-left table
        self._selection_changed()

    def _fill_row(self, row: int, item: dict, used: int) -> None:
        archived = bool(item["archived"])
        self.table.setItem(row, 0, make_cell(item["name"], editable=True, muted=archived))
        for number, column in enumerate(self.columns, 1):
            self.table.setCellWidget(row, number, self._extra_widget(item, column))
        self.table.setItem(row, self._state_column - 1, make_cell(usage_text(used), muted=archived))
        self.table.setItem(row, self._state_column, make_cell("בארכיון" if archived else "פעיל", muted=archived))

    def _extra_widget(self, item: dict, column: Column) -> QComboBox:
        """The editor of one extra field of one row. It saves when the user changes it."""
        widget = QComboBox()
        widget.setAccessibleName(column.title)
        value = column.value_of(item)
        _fill_combo(widget, column.choices(value), value)
        widget.currentIndexChanged.connect(lambda _index: self._extra_edited(item, column, widget))
        return widget

    def _fit_combo_columns(self) -> None:
        """Each combo column is as wide as the longest name shown in it, so that no name is cut."""
        metrics = self.table.fontMetrics()
        for number in range(1, len(self.columns) + 1):
            shown = [self.table.cellWidget(row, number).currentText() for row in range(len(self._items))]
            widest = max((metrics.horizontalAdvance(text) for text in shown), default=0)
            self.table.setColumnWidth(number, max(MIN_COLUMN + 20, widest + COMBO_PADDING))

    def _set_tab_order(self) -> None:
        """Tab goes through the fields above the table, the table, the editors inside its rows, then the buttons
        below it (Qt would visit the rows last, because the row editors are created after the buttons)."""
        cells = [
            self.table.cellWidget(row, number)
            for row in range(len(self._items))
            for number in range(1, 1 + len(self.columns))
        ]
        stops = [self.name_edit, *self.inputs.values(), self.add_button, self.table, *cells]
        stops += [self.up_button, self.down_button, self.archive_button, self.delete_button, self.show_archived]
        for before, after in pairwise(stops):
            QWidget.setTabOrder(before, after)

    def _selection_changed(self) -> None:
        item = self.current_item()
        peers = [i for i in self._items if item and i["archived"] == item["archived"]]
        restore = item is not None and bool(item["archived"])
        self.up_button.setEnabled(item is not None and item is not peers[0])
        self.down_button.setEnabled(item is not None and item is not peers[-1])
        self.archive_button.setEnabled(item is not None)
        self.delete_button.setEnabled(item is not None)
        self.archive_button.setText("שחזור" if restore else "לארכיון")
        self.archive_button.setToolTip("שחזור מהארכיון" if restore else "העברה לארכיון")
        self.archive_button.setIcon(icon("restore" if restore else "archive"))
        current = self.current_id()
        if current != self._last_selected:
            self._last_selected = current
            self.selected.emit(current)

    # ---- editing --------------------------------------------------------------------------------------

    def _add_clicked(self) -> None:
        extras = {}
        for column in self.columns:
            extras |= column.fields_for(self.inputs[column.key].currentData())
        with self.error.guard():
            self._wanted = self._add(self.name_edit.text(), **extras)
            self.name_edit.clear()
        self.name_edit.setFocus()

    def _renamed(self, cell: QTableWidgetItem) -> None:
        if cell.column() != 0:
            return
        item = self._items[cell.row()]
        with self.error.guard(undo=self.reload):
            self._wanted = item["id"]
            self._change(item["id"], name=cell.text())

    def _extra_edited(self, item: dict, column: Column, widget: QComboBox) -> None:
        value = widget.currentData()
        if value == column.value_of(item):
            return
        with self.error.guard(undo=self.reload):
            self._wanted = item["id"]
            self._change(item["id"], **column.fields_for(value))

    def _archive_clicked(self) -> None:
        item = self.current_item()
        if item is None:
            return
        archive = not item["archived"]
        with self.error.guard(undo=self.reload):
            if archive:
                used = self.repo.usage_count(self.source, item["id"])
                question = (
                    f'הפריט "{item["name"]}" {usage_text(used)}.\n'
                    "הוא יישאר במשימות הקיימות, אך לא יוצע לבחירה במשימות חדשות.\n\nלהעביר אותו לארכיון?"
                )
                if used and not widgets.ask(self, question, yes="העברה לארכיון", no="ביטול"):
                    return
            self._wanted = item["id"]
            self._archive(item["id"], archive)

    def _move_clicked(self, delta: int) -> None:
        item = self.current_item()
        if item is None:
            return
        with self.error.guard():
            self._wanted = item["id"]
            self._move(item["id"], delta)

    def _show_menu(self, pos) -> None:
        """The menu of the right mouse button on a row: archive or restore it, delete it."""
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        self.table.setCurrentCell(row, 0)  # never selectRow: it selects nothing in a right-to-left table
        menu = QMenu(self)
        menu.addAction(self.archive_button.icon(), self.archive_button.toolTip(), self._archive_clicked)
        menu.addAction(self.delete_button.icon(), DELETE_TEXT, self._delete_clicked)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.table.viewport().mapToGlobal(pos))

    def _delete_clicked(self) -> None:
        """Deletes the selected item for good, after a question that says what goes with it and that it cannot be
        undone. A status that tasks use asks which status they move to (a task cannot be without one)."""
        item = self.current_item()
        if item is None:
            return
        with self.error.guard(undo=self.reload):
            self.repo.ensure_deletable(self.source, item["id"])  # the refusal comes before any question
            used = self.repo.usage_count(self.source, item["id"])
            moved_to = None
            if self.source == "status" and used:
                moved_to = self._status_to_move_to(item, used)
                if moved_to is None:
                    return
            elif not widgets.ask(self, self._delete_question(item, used), yes="מחיקה לצמיתות", no="ביטול"):
                return
            self._wanted = None
            self.repo.delete_item(self.source, item["id"], moved_to)

    def _status_to_move_to(self, item: dict, used: int) -> int | None:
        """The id of the active status that the tasks of the deleted status move to; None when cancelled."""
        others = [s for s in self.repo.list_items("status") if s["id"] != item["id"]]
        if not others:
            raise UserError("אין סטטוס פעיל אחר שאליו אפשר להעביר את המשימות")
        what = f'בסטטוס "{item["name"]}"'
        index = widgets.pick_one(
            self, "מחיקת סטטוס",
            f"{tasks_using(used, what)}. משימה חייבת להיות בסטטוס.\n"
            "הסטטוס יימחק לצמיתות, ואי אפשר לבטל את המחיקה.\n\nלאיזה סטטוס להעביר את המשימות?",
            [s["name"] for s in others], ok="מחיקה והעברה",
        )  # fmt: skip
        return None if index is None else others[index]["id"]

    def _delete_question(self, item: dict, used: int) -> str:
        """What goes with the item, in words: the tasks that lose it and whatever else is deleted with it."""
        lines = [f'למחוק לצמיתות את "{item["name"]}"?']
        if used:
            lines.append(f"{tasks_using(used)}. בכל משימה כזאת השדה יישאר ריק.")
        if self.source == "subject":
            subtopics = len(self.repo.list_subtopics(item["id"], include_archived=True))
            if subtopics:
                lines.append(f"יימחקו גם {subtopics} תתי־נושאים של הנושא, והמשימות יישארו בלי תת־נושא.")
        elif self.source == "task_type":
            steps = len(self.repo.type_steps(item["id"]))
            if steps:
                lines.append(f"יימחקו גם {steps} שלבי ברירת המחדל שלו. קבצי הפורמטים שהועתקו אינם נמחקים.")
        elif self.source == "person" and used:
            lines.append("האדם יוסר גם מהמשתתפים הנוספים של המשימות.")
        kept = "הפריט יישאר במשימות הקיימות" if used else "הפריט יישאר ברשימה"
        lines.append(f"אי אפשר לבטל את המחיקה. אפשר להעביר לארכיון במקום: {kept}, ולא יוצע לבחירה חדשה.")
        return "\n".join(lines)


# ------------------------------------------------------------------------------------------------ subjects


class SubjectsSection(QWidget):
    """The subjects on one side and the subtopics of the selected subject on the other."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.subjects = ListEditor(ctx, "subject", "נושאים", "שם הנושא החדש")
        self.subtopics = ListEditor(ctx, "subtopic", "תתי־נושאים", "שם תת־הנושא החדש", scope=self.subjects.current_id)
        self.subtopics_title = QLabel()
        self.subtopics_title.setWordWrap(True)
        subjects_title = QLabel("נושאים")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        for title, editor in ((subjects_title, self.subjects), (self.subtopics_title, self.subtopics)):
            title.setObjectName("subheading")
            column = QVBoxLayout()
            column.setSpacing(8)
            column.addWidget(title)
            column.addWidget(editor, 1)
            layout.addLayout(column, 1)
        self.subjects.selected.connect(lambda _id: self.reload_subtopics())
        self.reload_subtopics()

    def reload(self) -> None:
        self.subjects.reload()
        self.reload_subtopics()

    def reload_subtopics(self) -> None:
        subject = self.subjects.current_item()
        self.subtopics_title.setText(f'תתי־נושאים של "{subject["name"]}"' if subject else "תתי־נושאים (יש לבחור נושא)")
        self.subtopics.reload()


# ------------------------------------------------------------------------------------------------ default steps


class StepsSection(QWidget):
    """The ordered default steps of one task type. Each edit is saved at once with repo.set_type_steps; tasks that
    already exist keep their own steps."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.repo = ctx.repo
        self._wanted_row: int | None = None  # row to select after the next redraw (-1 = none)
        self.error = ErrorLine()
        self.type_combo = QComboBox()
        self.type_combo.currentIndexChanged.connect(self._type_changed)
        self.step_edit = QLineEdit()
        self.step_edit.setPlaceholderText("שם השלב החדש")
        self.step_edit.setAccessibleName("שם השלב החדש")
        self.step_edit.returnPressed.connect(self._add_clicked)
        _escape_clears(self.step_edit)
        self.add_button = make_button("הוספה", "plus", self._add_clicked, primary=True)
        self.table = make_table(["מס׳", "שלב"], fixed={0: 60})
        self.table.setAccessibleName("שלבי ברירת המחדל")
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemChanged.connect(self._renamed)
        self.up_button = make_tool_button("arrow-up", "הזזה למעלה", lambda: self._move_clicked(-1))
        self.down_button = make_tool_button("arrow-down", "הזזה למטה", lambda: self._move_clicked(1))
        self.remove_button = make_button("הסרת השלב", "trash", self._remove_clicked)

        top = QHBoxLayout()
        top.addWidget(labelled("סוג משימה:", self.type_combo))
        top.addWidget(self.type_combo, 1)
        top.addStretch(2)
        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        add_row.addWidget(self.step_edit, 1)
        add_row.addWidget(self.add_button)
        tools = QHBoxLayout()
        for button in (self.up_button, self.down_button, self.remove_button):
            tools.addWidget(button)
        tools.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(top)
        layout.addLayout(add_row)
        layout.addWidget(self.error)
        layout.addWidget(self.table, 1)
        layout.addLayout(tools)
        self.hint = caption(STEPS_NOTE)
        layout.addWidget(self.hint)
        self.reload()

    def reload(self) -> None:
        types = self.repo.list_items("task_type")
        self.type_combo.blockSignals(True)
        _fill_combo(self.type_combo, [(t["name"], t["id"]) for t in types], self.type_combo.currentData())
        self.type_combo.blockSignals(False)
        self._show_steps()

    def _type_id(self) -> int | None:
        return self.type_combo.currentData()

    def _type_changed(self, _index: int) -> None:
        self._wanted_row = -1  # another type: no step is selected
        self._show_steps()

    def _show_steps(self) -> None:
        type_id = self._type_id()
        titles = self.repo.type_steps(type_id) if type_id is not None else []
        keep = self._wanted_row if self._wanted_row is not None else self.table.currentRow()
        self._wanted_row = None
        for widget in (self.type_combo, self.step_edit, self.add_button, self.table):
            widget.setEnabled(type_id is not None)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.setRowCount(len(titles))
        for row, title in enumerate(titles):
            self.table.setItem(row, 0, make_cell(str(row + 1)))
            self.table.setItem(row, 1, make_cell(title, editable=True))
        self.table.blockSignals(False)
        if type_id is None:
            self.hint.setText(NO_TYPE_HINT)
        else:
            self.hint.setText(STEPS_NOTE if titles else STEPS_EMPTY + STEPS_NOTE)
        if 0 <= keep < len(titles):
            self.table.setCurrentCell(keep, 0)
        self._update_buttons()

    def _update_buttons(self) -> None:
        row, count = self.table.currentRow(), self.table.rowCount()
        chosen = 0 <= row < count and bool(self.table.selectedItems())
        self.up_button.setEnabled(chosen and row > 0)
        self.down_button.setEnabled(chosen and row < count - 1)
        self.remove_button.setEnabled(chosen)

    def _store(self, titles: list[str], select: int) -> None:
        self.repo.set_type_steps(self._type_id(), titles)
        self._wanted_row = select

    def _add_clicked(self) -> None:
        with self.error.guard():
            title = self.step_edit.text().strip()
            if not title:
                raise UserError("שם השלב הוא שדה חובה")
            titles = self.repo.type_steps(self._type_id())
            self._store([*titles, title], select=len(titles))
            self.step_edit.clear()
        self.step_edit.setFocus()

    def _renamed(self, cell: QTableWidgetItem) -> None:
        if cell.column() != 1:
            return
        with self.error.guard(undo=self._show_steps):
            title = cell.text().strip()
            if not title:
                raise UserError("שם השלב הוא שדה חובה")
            titles = self.repo.type_steps(self._type_id())
            titles[cell.row()] = title
            self._store(titles, select=cell.row())

    def _move_clicked(self, delta: int) -> None:
        row = self.table.currentRow()
        with self.error.guard():
            titles = self.repo.type_steps(self._type_id())
            titles[row], titles[row + delta] = titles[row + delta], titles[row]
            self._store(titles, select=row + delta)

    def _remove_clicked(self) -> None:
        row = self.table.currentRow()
        with self.error.guard():
            titles = self.repo.type_steps(self._type_id())
            del titles[row]
            self._store(titles, select=min(row, len(titles) - 1))
