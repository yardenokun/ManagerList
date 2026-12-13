"""The settings section "שלבי ברירת מחדל": the default steps of a task type, and what hangs on each of them.

A step is added to every new task of its type ("אוטומטי") or only offered in "התאמת שלבים" ("מוצע"). It may have a
folder name and formats: files and folders that are copied into the formats library of the workspace
(`step_formats.attach`, in a worker thread) and into the folder of a task when the user asks for it. Every edit is
saved at once with `Repo.set_type_step_rows`; the steps keep their formats and the links of the tasks made from them
while they are renamed, moved or changed, and tasks that exist keep their own steps. An edit the repository refuses is
shown in red under the type chooser, and the table shows the stored value again. Taking a format off a step removes
its row only: the copy in the library is never deleted.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from manager_ist import step_formats
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.app import icon
from manager_ist.ui.settings_lists import ErrorLine, caption, labelled, make_button, make_cell, make_table, make_tool_button
from manager_ist.ui.widgets import MENU_MARK

NEW_TYPE = "new"  # the data of the last entry of the type chooser
NEW_TYPE_TEXT = "סוג חדש..."
NO_TYPES_TEXT = "אין סוג משימה פעיל"
MODES = (("אוטומטי", "auto"), ("מוצע", "suggested"))
MODE_TIP = "אוטומטי: השלב נוסף לכל משימה חדשה מהסוג. מוצע: השלב מוצע ב\"התאמת שלבים\" ונוסף רק אם מסמנים אותו"
STEPS_NOTE = "שינוי ברירות המחדל אינו משנה משימות שכבר נוצרו. לחיצה כפולה על שלב מאפשרת לשנות אותו."
FORMATS_NOTE = (
    "פורמטים הם קבצים ותיקיות שמועתקים לספריית הפורמטים של סביבת העבודה, ונוספים לתיקייה של השלב בשמירת משימה "
    "חדשה אם בוחרים ליצור אותה. לחיצה כפולה על פורמט פותחת אותו, ובלחיצה על הכפתור הימני אפשר לפתוח את התיקייה."
)
NO_TYPE_HINT = "אין סוגי משימות פעילים. אפשר להוסיף סוג בבחירת הסוג שלמעלה או בסעיף סוגי משימות."
STEPS_EMPTY = "לסוג משימה זה אין עדיין שלבי ברירת מחדל. אפשר להוסיף את הראשון בשדה שמעל הטבלה. "
STEP_REQUIRED = "שם השלב הוא שדה חובה"
FOLDER_TIP = "השם של התיקייה שתיווצר לשלב בתוך תיקיית המשימה. בלי שם, התיקייה לוקחת את שם השלב"
COLUMNS = ("מס׳", "שלב", "הוספה למשימה", "שם תיקייה", "פורמטים")
TITLE, MODE, FOLDER, FORMATS = 1, 2, 3, 4  # the columns


def formats_text(count: int) -> str:
    """'אין', 'פורמט אחד', '3 פורמטים'."""
    return "אין" if count == 0 else "פורמט אחד" if count == 1 else f"{count} פורמטים"


class StepsSection(QWidget):
    """The ordered default steps of one task type, with the formats of the selected step under the table."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.repo = ctx.repo
        self.workspace_folder = ctx.workspace.folder
        self._rows: list[dict] = []  # the steps shown (`Repo.type_step_rows`)
        self._shown_type: int | None = None  # the type shown; None when there is none
        self._wanted_type: int | None = None  # type to show after the next redraw (a new one, or the one before)
        self._wanted_row: int | None = None  # row to select after the next redraw (-1 = none)
        self.error = ErrorLine()
        self.type_combo = QComboBox()
        self.type_combo.setAccessibleName("סוג משימה")
        self.type_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.type_combo.setMinimumContentsLength(14)
        self.type_combo.currentIndexChanged.connect(self._type_changed)
        self.step_edit = QLineEdit()
        self.step_edit.setPlaceholderText("שם השלב החדש")
        self.step_edit.setAccessibleName("שם השלב החדש")
        self.step_edit.returnPressed.connect(self._add_clicked)
        self.add_button = make_button("הוספה", "plus", self._add_clicked, primary=True)
        self.table = make_table(list(COLUMNS), fixed={0: 60, MODE: 150, FORMATS: 120})
        self.table.setAccessibleName("שלבי ברירת המחדל")
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.itemChanged.connect(self._edited)
        self.up_button = make_tool_button("arrow-up", "הזזה למעלה", lambda: self._move_clicked(-1))
        self.down_button = make_tool_button("arrow-down", "הזזה למטה", lambda: self._move_clicked(1))
        self.remove_button = make_button("הסרת השלב", "trash", self._remove_clicked)
        self.formats_title = QLabel()
        self.formats_title.setObjectName("subheading")
        self.formats = QListWidget()
        self.formats.setAccessibleName("הפורמטים של השלב")
        self.formats.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # paths read from left to right
        self.formats.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.formats.itemDoubleClicked.connect(lambda _item: self._open_format(folder=False))
        self.formats.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.formats.customContextMenuRequested.connect(self._show_formats_menu)
        self.formats.itemSelectionChanged.connect(self._update_buttons)
        menu = QMenu(self)
        menu.addAction(icon("file"), "קובץ...").triggered.connect(lambda: self._attach(folder=False))
        menu.addAction(icon("folder"), "תיקייה...").triggered.connect(lambda: self._attach(folder=True))
        self.add_format_button = QPushButton(f"הוספת פורמט...  {MENU_MARK}")
        self.add_format_button.setMenu(menu)
        self.add_format_button.setStyleSheet("QPushButton::menu-indicator { image: none; width: 0px; }")
        self.add_format_button.setToolTip("צירוף קובץ או תיקייה לשלב: הם מועתקים לספריית הפורמטים")
        self.remove_format_button = make_button("הסרת פורמט", "trash", self._remove_format)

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
        format_tools = QHBoxLayout()
        format_tools.addWidget(self.add_format_button)
        format_tools.addWidget(self.remove_format_button)
        format_tools.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(top)
        layout.addLayout(add_row)
        layout.addWidget(self.error)
        layout.addWidget(self.table, 3)
        layout.addLayout(tools)
        layout.addWidget(self.formats_title)
        layout.addWidget(self.formats, 2)
        layout.addLayout(format_tools)
        self.hint = caption(STEPS_NOTE)
        layout.addWidget(self.hint)
        layout.addWidget(caption(FORMATS_NOTE))
        self.reload()

    # ---- showing --------------------------------------------------------------------------------------

    def reload(self) -> None:
        """Redraws from the repository: the chooser of the type, then the steps of the type shown."""
        wanted = self._wanted_type if self._wanted_type is not None else self._shown_type
        self._wanted_type = None
        types = self.repo.list_items("task_type")
        choices = [(t["name"], t["id"]) for t in types] or [(NO_TYPES_TEXT, None)]
        self.type_combo.blockSignals(True)
        self.type_combo.clear()
        for text, data in (*choices, (NEW_TYPE_TEXT, NEW_TYPE)):
            self.type_combo.addItem(text, data)
        self.type_combo.setCurrentIndex(max(0, self.type_combo.findData(wanted)))
        self.type_combo.blockSignals(False)
        self._shown_type = self.type_combo.currentData()
        self._show_steps()

    def _type_changed(self, _index: int) -> None:
        data = self.type_combo.currentData()
        if data == NEW_TYPE:  # not inside the combo's own signal: its list is still closing
            QTimer.singleShot(0, self, self._new_type)
            return
        self._shown_type = data
        self._wanted_row = -1  # another type: no step is selected
        self._show_steps()

    def _new_type(self) -> None:
        """The last entry of the chooser: asks for the name of a new task type and shows it. A refusal or a cancel
        shows the type that was shown."""
        name = widgets.ask_text(self, "סוג משימה חדש", "שם סוג המשימה:")
        with self.error.guard():
            if name:
                self._wanted_type = self.repo.add_item("task_type", name)
                self._wanted_row = -1
        self.reload()

    def _show_steps(self) -> None:
        type_id = self._shown_type
        self._rows = self.repo.type_step_rows(type_id) if type_id is not None else []
        keep = self._wanted_row if self._wanted_row is not None else self.table.currentRow()
        self._wanted_row = None
        for widget in (self.step_edit, self.add_button, self.table):
            widget.setEnabled(type_id is not None)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._rows))
        for row, step in enumerate(self._rows):
            self.table.setItem(row, 0, make_cell(str(row + 1)))
            self.table.setItem(row, TITLE, make_cell(step["title"], editable=True))
            self.table.setCellWidget(row, MODE, self._mode_box(step))
            self.table.setItem(row, FOLDER, make_cell(step["folder_name"], editable=True))
            self.table.item(row, FOLDER).setToolTip(FOLDER_TIP)
            self.table.setItem(row, FORMATS, make_cell(formats_text(len(step["formats"]))))
        self.table.blockSignals(False)
        if type_id is None:
            self.hint.setText(NO_TYPE_HINT)
        else:
            self.hint.setText(STEPS_NOTE if self._rows else STEPS_EMPTY + STEPS_NOTE)
        if 0 <= keep < len(self._rows):
            self.table.setCurrentCell(keep, 0)  # never selectRow: it selects nothing in a right-to-left table
        self._selection_changed()

    def _mode_box(self, step: dict) -> QComboBox:
        box = QComboBox()
        box.setAccessibleName("הוספה למשימה")
        box.setToolTip(MODE_TIP)
        for text, data in MODES:
            box.addItem(text, data)
        box.setCurrentIndex(box.findData(step["mode"]))
        box.currentIndexChanged.connect(lambda _index: self._mode_changed(step["id"], box.currentData()))
        return box

    def _current(self) -> dict | None:
        row = self.table.currentRow()
        return self._rows[row] if 0 <= row < len(self._rows) and self.table.selectedItems() else None

    def _selection_changed(self) -> None:
        """Under the table: the formats of the selected step."""
        step = self._current()
        self.formats.clear()
        for found in step["formats"] if step else []:
            item = QListWidgetItem(widgets.path_text(found["rel_path"]))
            item.setData(Qt.ItemDataRole.UserRole, found["id"])
            item.setToolTip(widgets.path_text(found["rel_path"]))
            self.formats.addItem(item)
        self.formats_title.setText(f'פורמטים של השלב "{step["title"]}"' if step else "פורמטים של השלב (יש לבחור שלב)")
        self._update_buttons()

    def _update_buttons(self) -> None:
        row, count = self.table.currentRow(), self.table.rowCount()
        chosen = self._current() is not None
        self.up_button.setEnabled(chosen and row > 0)
        self.down_button.setEnabled(chosen and row < count - 1)
        self.remove_button.setEnabled(chosen)
        self.add_format_button.setEnabled(chosen)
        self.formats.setEnabled(chosen)
        self.remove_format_button.setEnabled(chosen and self.formats.currentItem() is not None)

    # ---- editing the steps ----------------------------------------------------------------------------

    def _store(self, rows: list[dict], select: int) -> None:
        """Saves the whole list of steps (`rows` as `Repo.set_type_step_rows` takes them); a step that is left out is
        deleted."""
        self.repo.set_type_step_rows(self._shown_type, rows)
        self._wanted_row = select

    def _step_rows(self) -> list[dict]:
        """The steps as stored now, as the rows that `_store` saves."""
        return [{key: step[key] for key in ("id", "title", "mode", "folder_name")} for step in self.repo.type_step_rows(
            self._shown_type)]  # fmt: skip

    def _add_clicked(self) -> None:
        with self.error.guard():
            title = self.step_edit.text().strip()
            if not title:
                raise UserError(STEP_REQUIRED)
            rows = self._step_rows()
            self._store([*rows, {"title": title}], select=len(rows))
            self.step_edit.clear()
        self.step_edit.setFocus()

    def _edited(self, cell: QTableWidgetItem) -> None:
        """A step was renamed, or its folder name changed."""
        if cell.column() not in (TITLE, FOLDER):
            return
        with self.error.guard(undo=self._show_steps):
            rows = self._step_rows()
            if cell.column() == TITLE:
                if not cell.text().strip():
                    raise UserError(STEP_REQUIRED)
                rows[cell.row()]["title"] = cell.text().strip()
            else:
                rows[cell.row()]["folder_name"] = cell.text()
            self._store(rows, select=cell.row())

    def _mode_changed(self, step_id: int, mode: str) -> None:
        with self.error.guard(undo=self._show_steps):
            rows = self._step_rows()
            row = next(number for number, step in enumerate(rows) if step["id"] == step_id)
            rows[row]["mode"] = mode
            self._store(rows, select=row)

    def _move_clicked(self, delta: int) -> None:
        row = self.table.currentRow()
        with self.error.guard():
            rows = self._step_rows()
            rows[row], rows[row + delta] = rows[row + delta], rows[row]
            self._store(rows, select=row + delta)

    def _remove_clicked(self) -> None:
        """Removes the selected step from the type, after a question. What was made from it before stays."""
        step, row = self._current(), self.table.currentRow()
        if step is None:
            return
        question = f'להסיר את השלב "{step["title"]}" מסוג המשימה?\n'
        if step["formats"]:
            question += f"יוסרו גם הקישורים לפורמטים של השלב ({formats_text(len(step['formats']))}). הקבצים לא יימחקו.\n"
        question += "משימות שכבר נוצרו לא ישתנו."
        if not widgets.ask(self, question, yes="הסרה", no="ביטול"):
            return
        with self.error.guard():
            rows = self._step_rows()
            del rows[row]
            self._store(rows, select=min(row, len(rows) - 1))

    # ---- the formats of the selected step -------------------------------------------------------------

    def _attach(self, folder: bool) -> None:
        """"הוספת פורמט...": picks a file or a folder, copies it into the library in a worker thread and attaches the
        copy to the step. Nothing is attached when the copy fails (the message says what happened)."""
        step = self._current()
        if step is None:
            return
        source = (widgets.pick_folder(self, "בחירת תיקיית פורמטים") if folder
                  else widgets.pick_open_file(self, "בחירת קובץ פורמט", "כל הקבצים (*.*)"))  # fmt: skip
        if not source:
            return
        with self.error.guard():
            copy = widgets.run_and_wait(
                self, step_formats.attach, self.workspace_folder, self.type_combo.currentText(), step["title"], source
            )
            self.repo.add_step_format(step["id"], copy)
            self._wanted_row = self.table.currentRow()

    def _format_path(self) -> str:
        """The full path in the library of the selected format; "" (and a message) when it has none."""
        item = self.formats.currentItem()
        step = self._current()
        found = step["formats"][self.formats.row(item)] if item is not None and step is not None else None
        path = step_formats.format_path(self.workspace_folder, found["rel_path"]) if found else ""
        if found and not path:
            widgets.error(self, "נתיב הפורמט אינו תקין")
        return path

    def _open_format(self, folder: bool) -> None:
        """Opens the selected format (the file itself) or the folder that holds it."""
        if path := self._format_path():
            (widgets.open_folder_in_explorer if folder else widgets.open_file)(self, path)

    def _show_formats_menu(self, pos) -> None:
        """The menu of the right mouse button on a format: open it, open its folder, take it off the step."""
        if self.formats.itemAt(pos) is None:
            return
        self.formats.setCurrentItem(self.formats.itemAt(pos))
        menu = QMenu(self)
        menu.addAction(icon("file"), "פתיחת הקובץ", lambda: self._open_format(folder=False))
        menu.addAction(icon("folder-open"), "פתיחת התיקייה", lambda: self._open_format(folder=True))
        menu.addSeparator()
        menu.addAction(icon("trash"), "הסרת פורמט", self._remove_format)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.formats.viewport().mapToGlobal(pos))

    def _remove_format(self) -> None:
        """Takes the selected format off the step, after a question. The copy in the library stays."""
        step, item = self._current(), self.formats.currentItem()
        if step is None or item is None:
            return
        found = step["formats"][self.formats.row(item)]
        question = (
            f'להסיר את הפורמט {widgets.ltr(found["rel_path"])} מהשלב "{step["title"]}"?\n'
            "רק הקישור ייעלם, הקובץ בתיקיית הפורמטים לא יימחק."
        )
        if widgets.ask(self, question, yes="הסרה", no="ביטול"):
            with self.error.guard(undo=self._show_steps):
                self.repo.remove_step_format(found["id"])
                self._wanted_row = self.table.currentRow()
