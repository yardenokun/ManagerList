"""TaskDialog: add a task or edit an existing one (spec section 12).

What may be saved is decided by Repo.save_task; the dialog shows its UserError under the form and stays open.
The dialog's own logic is convenience only: defaults, fields that fill themselves in, and the steps list with the
documents of each step. The form (title, essentials, tabs) is on one side and the steps are always visible beside it.
"""

from __future__ import annotations

import os
from itertools import pairwise

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from manager_ist import logic
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.app import COLORS, DEADLINE_COLORS, icon
from manager_ist.ui.settings_lists import make_tool_button
from manager_ist.ui.widgets import LtrLineEdit, NullableDateEdit, SearchBox, ltr

ARCHIVED = " (בארכיון)"
SAVED = "המשימה נשמרה"
SAVED_MS = 3000  # how long that message stays
NO_CHOICE = "ללא"
OTHER_PERSON = "אחר..."  # the last entry of the responsible list: opens a box to type a new person
ADD_PERSON = "add-person"  # its item data (a person's data is an id)

# task column -> Hebrew label and the list the choices come from (a lookup table of the repo, or "person")
CHOICES = {
    "type_id": ("סוג משימה", "task_type"),
    "subject_id": ("נושא", "subject"),
    "project_id": ("פרויקט", "project"),
    "issuer_id": ("נותן המשימה", "person"),
    "enterer_id": ("מזין המשימה", "person"),
    "responsible_id": ("אחראי משימה", "person"),
    "priority_id": ("עדיפות", "priority"),
    "status_id": ("סטטוס", "status"),
}
DATES = {
    "received_date": "תאריך קבלת המשימה",
    "start_date": "תאריך התחלה",
    "original_due": "מועד יעד מקורי",
    "current_due": "מועד יעד נוכחי",
    "completed_date": "תאריך השלמה",
}
ROW_HEIGHT = 28  # list rows (steps, people): a comfortable click target
LABELS = {**{field: label for field, (label, _source) in CHOICES.items()}, **DATES, "subtopic_id": "תת־נושא"}
# what "save and add another" keeps for the next task of the same series
KEPT = (
    "type_id", "subject_id", "subtopic_id", "project_id", "issuer_id", "enterer_id", "responsible_id",
    "priority_id",
)  # fmt: skip


def _button(text: str, icon_name: str | None = None, primary: bool = False) -> QPushButton:
    button = QPushButton(text)
    if icon_name:
        button.setIcon(icon(icon_name, COLORS["accent_text"] if primary else None))
    if primary:
        button.setObjectName("primary")
    return button


def _text_box(height: int = 0) -> QPlainTextEdit:
    box = QPlainTextEdit()
    box.setTabChangesFocus(True)  # Tab moves on instead of typing a tab character
    if height:
        box.setMinimumHeight(height)
    return box


def _set_items(
    combo: QComboBox, items: list[dict], selected: int | None, optional: bool = True, other: bool = False
) -> None:
    """Choices of a combo box: the active items, plus the selected one when it is archived (marked).

    `other` adds the last entry "אחר..." (data ADD_PERSON) for typing a new person."""
    combo.blockSignals(True)
    combo.clear()
    if optional:
        combo.addItem(NO_CHOICE, None)
    for item in items:
        if not item["archived"] or item["id"] == selected:
            combo.addItem(item["name"] + (ARCHIVED if item["archived"] else ""), item["id"])
    if other:
        combo.addItem(OTHER_PERSON, ADD_PERSON)
    combo.setCurrentIndex(max(combo.findData(selected), 0))
    combo.view().setMinimumWidth(combo.view().sizeHintForColumn(0) + 32)  # the list may be wider than the box
    combo.blockSignals(False)


# ------------------------------------------------------------------------------------------------ steps

DOCUMENTS = Qt.ItemDataRole.UserRole  # what a step item carries besides its title: its documents and folders
LOCATION = Qt.ItemDataRole.UserRole  # what a document item carries: the stored path (its text is for display)


def _marker(has_documents: bool) -> QIcon:
    """The icon that marks a step with documents. The other steps get a blank one of the same size, so every title
    starts at the same place; the marker keeps its colour on the selected row."""
    if not has_documents:
        blank = QPixmap(48, 48)  # the size of icon(): 24 px at twice the resolution
        blank.fill(Qt.GlobalColor.transparent)
        blank.setDevicePixelRatio(2)
        return QIcon(blank)
    marker = QIcon(icon("file"))  # a copy: icon() hands out one shared object
    marker.addPixmap(marker.pixmap(QSize(24, 24), 2.0), QIcon.Mode.Selected)
    return marker


class StepsEditor(QWidget):
    """The execution steps of a task, each with its own documents and folders.

    Steps are ticked off, renamed in place, added, removed and reordered. The lower list belongs to the selected
    step. Only locations are kept: no file is read, copied or looked up (a path may lie on a share that is gone).
    """

    changed = Signal()  # the user changed the steps or the documents of a step

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.touched = False  # True once the user has changed the list by hand
        self.status_kind = "not_started"  # a task without steps has binary progress: it follows the status
        self.progress_label = QLabel()
        self.new_step = QLineEdit()
        self.new_step.setPlaceholderText("שלב חדש...")
        self.new_step.returnPressed.connect(self.add)
        self.list = QListWidget()
        self.list.setEditTriggers(QListWidget.EditTrigger.DoubleClicked | QListWidget.EditTrigger.EditKeyPressed)
        self.list.itemChanged.connect(lambda _item: self._edited())  # ticked or renamed
        self.list.currentRowChanged.connect(lambda _row: self._show_documents())
        self.add_button = _button("הוספה", "plus")
        self.add_button.clicked.connect(self.add)
        self.remove_button = make_tool_button("trash", "הסרת השלב", self.remove)
        self.up_button = make_tool_button("arrow-up", "הזזת השלב למעלה", lambda: self.move(-1))
        self.down_button = make_tool_button("arrow-down", "הזזת השלב למטה", lambda: self.move(1))

        self.list.setAccessibleName("שלבי ביצוע")
        self.documents_label = QLabel()
        self.documents = QListWidget()  # a path is shown left to right, shortened in the middle when it is long
        self.documents.setAccessibleName("מסמכים ותיקיות של השלב הנבחר")
        self.documents.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.documents.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.documents.currentRowChanged.connect(self._update_buttons)
        self.documents.itemDoubleClicked.connect(self.open_document)
        self.add_document_button = _button("הוספת מסמכים", "file")
        self.add_document_button.clicked.connect(self._pick_documents)
        self.add_folder_button = _button("הוספת תיקייה", "folder")
        self.add_folder_button.clicked.connect(self._pick_folder)
        self.open_document_button = _button("פתיחה", "folder-open")
        self.open_document_button.setToolTip("פותח את התיקייה, או את התיקייה שבה נמצא המסמך")
        self.open_document_button.clicked.connect(lambda: self.open_document(self.documents.currentItem()))
        self.remove_document_button = _button("הסרה מהשלב", "trash")
        self.remove_document_button.setToolTip("מסיר את הקישור בלבד. המסמך או התיקייה עצמם לא נמחקים")
        self.remove_document_button.clicked.connect(self.remove_document)

        heading = QLabel("שלבי ביצוע")
        heading.setObjectName("subheading")
        title_row = QHBoxLayout()
        title_row.addWidget(heading)
        title_row.addStretch(1)
        title_row.addWidget(self.progress_label)
        add_row = QHBoxLayout()
        add_row.addWidget(self.new_step, 1)
        add_row.addWidget(self.add_button)
        side = QVBoxLayout()
        for button in (self.remove_button, self.up_button, self.down_button):
            side.addWidget(button)
        side.addStretch(1)
        steps_row = QHBoxLayout()
        steps_row.addWidget(self.list, 1)
        steps_row.addLayout(side)
        buttons = QGridLayout()
        for index, button in enumerate(
            (self.add_document_button, self.add_folder_button, self.open_document_button, self.remove_document_button)
        ):
            buttons.addWidget(button, index // 2, index % 2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(title_row)
        layout.addLayout(add_row)
        layout.addLayout(steps_row, 3)
        layout.addWidget(self.documents_label)
        layout.addWidget(self.documents, 2)
        layout.addLayout(buttons)
        self._refresh()
        self._show_documents()

    def steps(self) -> list[dict]:
        """[{"title", "done", "documents"}] in display order (blank titles left out)."""
        out = []
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.text().strip():
                done = item.checkState() == Qt.CheckState.Checked
                out.append({"title": item.text().strip(), "done": done, "documents": self._documents_of(item)})
        return out

    def set_steps(self, steps: list[dict]) -> None:
        """Replaces the list (not a change made by the user) and selects the first step."""
        self.list.blockSignals(True)
        self.list.clear()
        for step in steps:
            self.list.addItem(self._item(step["title"], step.get("done", False), step.get("documents", [])))
        self.list.blockSignals(False)
        self._refresh()
        self.list.setCurrentRow(0)  # no step yet: nothing happens
        self._show_documents()

    def set_status_kind(self, kind: str) -> None:
        self.status_kind = kind
        self._refresh()

    def append_missing(self, titles: list[str]) -> None:
        """Adds the titles that are not in the list yet."""
        have = {logic.norm(step["title"]) for step in self.steps()}
        new = [t for t in titles if logic.norm(t) not in have]
        for title in new:
            self.list.addItem(self._item(title, False, []))
        if new:
            self._edited()

    @staticmethod
    def _item(title: str, done: bool, documents: list[str]) -> QListWidgetItem:
        item = QListWidgetItem(title)
        flags = Qt.ItemFlag
        item.setFlags(flags.ItemIsEnabled | flags.ItemIsSelectable | flags.ItemIsUserCheckable | flags.ItemIsEditable)
        item.setCheckState(Qt.CheckState.Checked if done else Qt.CheckState.Unchecked)
        item.setSizeHint(QSize(0, ROW_HEIGHT))
        StepsEditor._set_documents(item, documents)
        return item

    @staticmethod
    def _documents_of(item: QListWidgetItem) -> list[str]:
        return list(item.data(DOCUMENTS) or [])

    @staticmethod
    def _set_documents(item: QListWidgetItem, documents: list[str]) -> None:
        """Stores the documents of a step; a step that has some shows a document icon."""
        item.setData(DOCUMENTS, documents)
        item.setIcon(_marker(bool(documents)))
        item.setToolTip(f"מסמכים ותיקיות בשלב: {len(documents)}" if documents else "")

    def add(self) -> None:
        title = self.new_step.text().strip()
        if not title:
            return
        self.list.addItem(self._item(title, False, []))
        self.list.setCurrentRow(self.list.count() - 1)
        self.new_step.clear()
        self._edited()

    def remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            self.list.takeItem(row)
            self._edited()

    def move(self, delta: int) -> None:
        row = self.list.currentRow()
        if row < 0 or not 0 <= row + delta < self.list.count():
            return
        self.list.blockSignals(True)
        self.list.insertItem(row + delta, self.list.takeItem(row))
        self.list.blockSignals(False)
        self.list.setCurrentRow(row + delta)
        self._edited()

    # ------------------------------------------------------------------------------ documents of the selected step

    def add_documents(self, paths: list[str]) -> None:
        """Links documents or folders to the selected step; one that is linked already is not added twice."""
        item = self.list.currentItem()
        if item is None:
            return
        before = self._documents_of(item)
        after = logic.clean_paths(before + paths)
        if after != before:
            self._store(item, after, select=len(after) - 1)

    def remove_document(self) -> None:
        """Unlinks the selected document or folder from the selected step (the file itself stays where it is)."""
        item, row = self.list.currentItem(), self.documents.currentRow()
        if item is not None and row >= 0:
            documents = self._documents_of(item)
            del documents[row]
            self._store(item, documents, select=min(row, len(documents) - 1))

    def open_document(self, item: QListWidgetItem | None) -> None:
        """Shows the folder of a listed document (or the folder itself) in Explorer; a file is never opened."""
        if item is not None:
            widgets.open_folder_in_explorer(self, item.data(LOCATION))

    def _store(self, item: QListWidgetItem, documents: list[str], select: int) -> None:
        self.list.blockSignals(True)  # one change, not one per property
        self._set_documents(item, documents)
        self.list.blockSignals(False)
        self._show_documents()
        self.documents.setCurrentRow(select)
        self._edited()

    def _start_folder(self) -> str | None:
        """Where a picker starts: the folder of the document added last to this step."""
        documents = self._documents_of(self.list.currentItem())
        return os.path.dirname(documents[-1]) if documents else None

    def _pick_documents(self) -> None:
        self.add_documents(widgets.pick_open_files(self, "בחירת מסמכים לשלב", "כל הקבצים (*.*)", self._start_folder()))

    def _pick_folder(self) -> None:
        path = widgets.pick_folder(self, "בחירת תיקייה לשלב", self._start_folder())
        if path:
            self.add_documents([path])

    def _show_documents(self) -> None:
        """Lists the documents of the selected step, as the locations that were saved (nothing is looked up)."""
        item = self.list.currentItem()
        self.documents.clear()
        for path in self._documents_of(item) if item is not None else []:
            row = QListWidgetItem(widgets.path_text(path))
            row.setData(LOCATION, path)
            row.setToolTip(widgets.path_text(path))
            row.setSizeHint(QSize(0, ROW_HEIGHT))
            self.documents.addItem(row)
        self._update_buttons()

    def _edited(self) -> None:
        self.touched = True
        self._refresh()
        self.changed.emit()

    def _refresh(self) -> None:
        steps = self.steps()
        done = sum(step["done"] for step in steps)
        percent = logic.progress(done, len(steps), self.status_kind)
        if steps:
            self.progress_label.setText(f"הושלמו {done} מתוך {len(steps)} ({percent}%)")
        else:
            self.progress_label.setText(f"אין שלבים. ההתקדמות נקבעת לפי הסטטוס ({percent}%)")
        self._update_buttons()

    def _update_buttons(self, *_) -> None:
        row, count = self.list.currentRow(), self.list.count()
        self.remove_button.setEnabled(row >= 0)
        self.up_button.setEnabled(row > 0)
        self.down_button.setEnabled(0 <= row < count - 1)
        self.documents_label.setText(
            "מסמכים ותיקיות של השלב הנבחר" if row >= 0
            else "יש לבחור שלב כדי לצרף לו מסמכים ותיקיות" if count
            else "יש להוסיף שלב כדי לצרף לו מסמכים ותיקיות"
        )  # fmt: skip
        for button in (self.add_document_button, self.add_folder_button):
            button.setEnabled(row >= 0)
        for button in (self.open_document_button, self.remove_document_button):
            button.setEnabled(self.documents.currentRow() >= 0)


# ------------------------------------------------------------------------------------------------ dialog


class TaskDialog(QDialog):
    """Modal form for one task: `task_id=None` adds a task, otherwise that task is edited.

    `saved_ids` lists the tasks saved so far (several with "save and add another"). The dialog result is
    Accepted when at least one task was saved.
    """

    def __init__(self, ctx, task_id: int | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx, self.repo, self.task_id = ctx, ctx.repo, task_id
        self.saved_ids: list[int] = []
        self._quiet = True  # True while the form is filled in: the fields do not react to each other
        self._original_follows = False  # the original due date copies the current one until it is set by hand
        self._responsible: int | None = None  # the responsible person chosen last (what "אחר..." falls back to)
        self.setWindowTitle("הוספת משימה" if task_id is None else f"עריכת משימה #{task_id}")
        self.setModal(True)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setMinimumSize(1000, 620)
        self.resize(1100, 680)
        self._statuses = {s["id"]: s for s in self.repo.list_items("status", include_archived=True)}
        self._people = {p["id"]: p for p in self.repo.list_people(include_archived=True)}
        self._build()
        self._load(self.repo.get_task(task_id) if task_id is not None else self._new_task())
        self._initial = self._collect()

    def _build(self) -> None:
        self.title = QLineEdit()
        self.combos = {field: QComboBox() for field in (*CHOICES, "subtopic_id")}
        self.dates = {field: NullableDateEdit() for field in DATES}
        self.description = _text_box(70)
        self.notes = _text_box(120)
        self.folder = LtrLineEdit()
        self.folder.setPlaceholderText("לא נבחרה תיקייה או מסמך")
        self.document_button = _button("בחירת מסמך", "file")
        self.document_button.clicked.connect(self._browse_document)
        self.browse_button = _button("בחירת תיקייה", "folder")
        self.browse_button.clicked.connect(self._browse)
        self.create_folder_button = _button("תיקייה חדשה", "folder-plus")
        self.create_folder_button.clicked.connect(self._create_folder)
        self.open_button = _button("פתיחה", "folder-open")
        self.open_button.setToolTip("פותח את התיקייה, או את התיקייה שבה נמצא המסמך")
        self.open_button.clicked.connect(lambda: widgets.open_folder_in_explorer(self, self.folder.text().strip()))
        self.add_issuer_button = make_tool_button(
            "plus", "הוספת נותן משימה חדש", lambda: self._add_person("issuer_id")
        )
        self.add_enterer_button = make_tool_button(
            "plus", "הוספת מזין משימה חדש", lambda: self._add_person("enterer_id")
        )  # two buttons that look alike: a screen reader must say which field each one adds to
        self.participants = QListWidget()
        self.participant_search = SearchBox(placeholder="חיפוש אדם...")
        self.steps = StepsEditor()
        self.copy_steps = QCheckBox("העתק שלבי ברירת מחדל של סוג המשימה")
        self.copy_steps.setChecked(True)
        self.copy_button = _button("העתק שלבי ברירת מחדל", "copy")
        self.copy_button.clicked.connect(self._copy_default_steps)
        self.due_note = QLabel()
        self.due_note.setObjectName("muted")
        for combo in self.combos.values():
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(10)
        self.combos["subtopic_id"].setToolTip("יש לבחור נושא כדי לבחור תת־נושא")
        self.combos["issuer_id"].setToolTip("מי שנתן את המשימה, למשל מנהל או מפקד")
        self.combos["enterer_id"].setToolTip(
            "מי שהזין את המשימה למערכת. לא בהכרח נותן המשימה, וגם לא בהכרח מי שמבצע אותה"
        )

        self.tabs = QTabWidget()
        self.tabs.addTab(self._details_tab(), "פרטים")
        self.tabs.addTab(self._people_tab(), "אחריות")
        self.tabs.addTab(self._dates_tab(), "תאריכים")
        self.tabs.addTab(self._notes_tab(), "הערות")

        self.message = QLabel()  # error (red), warning (amber) or "saved" (green); never takes extra room
        self.message.setWordWrap(True)
        self.message.setMinimumHeight(22)

        self.save_button = _button("שמירה", "device-floppy", primary=True)
        self.save_button.setToolTip("שמירה (Ctrl+Enter)")
        self.save_more_button = _button("שמירה והוספת משימה נוספת", "copy-plus")
        self.cancel_button = _button("ביטול")
        self.save_button.clicked.connect(lambda: self._save(add_another=False))
        self.save_more_button.clicked.connect(lambda: self._save(add_another=True))
        self.cancel_button.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)  # first in a right-to-left row = the right side: the buttons sit on the left
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.save_more_button)
        buttons.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(12)
        form = QVBoxLayout()  # the right-hand column of this right-to-left window
        form.setSpacing(12)
        form.addLayout(self._essentials())
        form.addWidget(self.tabs, 1)
        columns = QHBoxLayout()
        columns.setSpacing(16)
        columns.addLayout(form, 3)
        columns.addLayout(self._steps_column(), 2)
        layout.addLayout(columns, 1)
        layout.addWidget(self.message)
        layout.addLayout(buttons)
        if self.task_id is not None:  # these exist only for a new task (hidden after they are in the layout)
            self.copy_steps.hide()
            self.save_more_button.hide()
        self._set_tab_order()
        self._connect()

    @staticmethod
    def _grid(parent: QWidget | None = None) -> QGridLayout:
        grid = QGridLayout(parent)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        for column in (1, 3):  # the input columns take the free width, the label columns stay narrow
            grid.setColumnStretch(column, 1)
        return grid

    @staticmethod
    def _pair(grid: QGridLayout, row: int, column: int, label: str, widget: QWidget, span: int = 1) -> None:
        """A label with its input; column 0 is the right-most one in this right-to-left form."""
        caption = QLabel(label)
        caption.setBuddy(widget)
        top = isinstance(widget, QPlainTextEdit)  # the label of a multi-line box sits at its top
        grid.addWidget(caption, row, column, Qt.AlignmentFlag.AlignTop if top else Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(widget, row, column + 1, 1, span)

    def _field(self, grid: QGridLayout, row: int, column: int, field: str) -> None:
        """A combo box or date field of the task, with its Hebrew label."""
        self._pair(grid, row, column, LABELS[field], self.combos.get(field) or self.dates[field])

    def _essentials(self) -> QGridLayout:
        """What is always visible on the form side: title, type, responsible, current due date, priority, status,
        folder or document."""
        grid = self._grid()
        self.title.setAccessibleName("שם המשימה")
        title_label = QLabel(f'שם המשימה <span style="color:{COLORS["danger"]}">*</span>')
        title_label.setTextFormat(Qt.TextFormat.RichText)
        title_label.setBuddy(self.title)
        grid.addWidget(title_label, 0, 0)
        grid.addWidget(self.title, 0, 1, 1, 3)
        self._field(grid, 1, 0, "type_id")
        self._field(grid, 1, 2, "responsible_id")
        self._field(grid, 2, 0, "current_due")
        self._field(grid, 2, 2, "priority_id")
        self._field(grid, 3, 0, "status_id")
        grid.addWidget(self.due_note, 3, 2, 1, 2)
        caption = QLabel("תיקייה או מסמך")
        caption.setBuddy(self.folder)
        folder_buttons = QHBoxLayout()  # under the path: the form column is too narrow for all of them in one row
        for button in (self.document_button, self.browse_button, self.create_folder_button, self.open_button):
            folder_buttons.addWidget(button)
        folder_buttons.addStretch(1)
        grid.addWidget(caption, 4, 0)
        grid.addWidget(self.folder, 4, 1, 1, 3)
        grid.addLayout(folder_buttons, 5, 1, 1, 3)
        return grid

    def _details_tab(self) -> QWidget:
        page = QWidget()
        grid = self._grid(page)
        self._pair(grid, 0, 0, "תיאור המשימה", self.description, span=3)
        self._field(grid, 1, 0, "subject_id")
        self._field(grid, 1, 2, "subtopic_id")
        self._field(grid, 2, 0, "project_id")
        grid.setRowStretch(3, 1)
        return page

    def _people_tab(self) -> QWidget:
        page = QWidget()
        grid = self._grid(page)
        for row, (field, plus) in enumerate(
            (("issuer_id", self.add_issuer_button), ("enterer_id", self.add_enterer_button))
        ):  # the people with a plus button
            caption = QLabel(LABELS[field])
            caption.setBuddy(self.combos[field])
            line = QHBoxLayout()
            line.addWidget(self.combos[field], 1)
            line.addWidget(plus)
            grid.addWidget(caption, row, 0)
            grid.addLayout(line, row, 1, 1, 3)
        self._pair(grid, 2, 0, "משתתפים נוספים", self.participant_search, span=3)
        grid.addWidget(self.participants, 3, 0, 1, 4)
        grid.setRowStretch(3, 1)
        return page

    def _dates_tab(self) -> QWidget:
        page = QWidget()
        grid = self._grid(page)
        self._field(grid, 0, 0, "received_date")
        self._field(grid, 0, 2, "start_date")
        self._field(grid, 1, 0, "original_due")
        self._field(grid, 1, 2, "completed_date")
        hint = QLabel("מועד היעד המקורי נשמר כשמועד היעד הנוכחי מתעדכן. תאריך ההשלמה נקבע רק בסטטוס מסוג הושלם.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        grid.addWidget(hint, 2, 0, 1, 4)
        grid.setRowStretch(3, 1)
        return page

    def _steps_column(self) -> QVBoxLayout:
        """The steps with their documents, always visible, and the way to copy the default steps of the type."""
        column = QVBoxLayout()
        column.setSpacing(8)
        column.addWidget(self.steps, 1)
        column.addWidget(self.copy_steps)
        copy_row = QHBoxLayout()
        copy_row.addWidget(self.copy_button)
        copy_row.addStretch(1)  # first in a right-to-left row = the right side, under the box
        column.addLayout(copy_row)
        return column

    def _notes_tab(self) -> QWidget:
        page = QWidget()
        grid = self._grid(page)
        self._pair(grid, 0, 0, "הערות", self.notes, span=3)
        grid.setRowStretch(1, 1)
        return page

    def _set_tab_order(self) -> None:
        """Tab visits the fields in reading order: right to left, top to bottom, tab by tab."""
        combos, dates, steps = self.combos, self.dates, self.steps
        order = [
            self.title, combos["type_id"], combos["responsible_id"], dates["current_due"], combos["priority_id"],
            combos["status_id"], self.folder, self.document_button, self.browse_button, self.create_folder_button,
            self.open_button, self.tabs,
            self.description, combos["subject_id"], combos["subtopic_id"], combos["project_id"],
            combos["issuer_id"], self.add_issuer_button, combos["enterer_id"], self.add_enterer_button,
            self.participant_search, self.participants,
            dates["received_date"], dates["start_date"], dates["original_due"], dates["completed_date"],
            self.notes,
            steps.new_step, steps.add_button, steps.list, steps.remove_button, steps.up_button, steps.down_button,
            steps.documents, steps.add_document_button, steps.add_folder_button, steps.open_document_button,
            steps.remove_document_button, self.copy_steps, self.copy_button,
            self.save_button, self.save_more_button, self.cancel_button,
        ]  # fmt: skip
        chain = []
        for widget in order:
            if isinstance(widget, NullableDateEdit):  # the field and its clear button, not the container
                chain += [widget.focusProxy(), widget.findChild(QToolButton)]
            else:
                chain.append(widget)
        for first, second in pairwise(chain):
            QWidget.setTabOrder(first, second)

    def _connect(self) -> None:
        for combo in self.combos.values():
            combo.currentIndexChanged.connect(self._edited)
        for edit in self.dates.values():
            edit.changed.connect(self._edited)
        for text_edit in (self.title, self.folder):
            text_edit.textChanged.connect(self._edited)
        for text_edit in (self.description, self.notes):
            text_edit.textChanged.connect(self._edited)
        self.participants.itemChanged.connect(self._edited)
        self.steps.changed.connect(self._edited)
        self.folder.textChanged.connect(lambda text: self.open_button.setEnabled(bool(text.strip())))
        self.participant_search.textChanged.connect(self._filter_participants)
        self.combos["subject_id"].currentIndexChanged.connect(self._subject_changed)
        self.combos["type_id"].currentIndexChanged.connect(self._steps_source_changed)
        self.combos["responsible_id"].currentIndexChanged.connect(self._responsible_changed)
        self.combos["status_id"].currentIndexChanged.connect(self._sync_status)
        self.dates["current_due"].changed.connect(self._due_changed)
        self.dates["original_due"].changed.connect(self._original_changed)
        self.copy_steps.toggled.connect(self._steps_source_changed)

    def _new_task(self) -> dict:
        """What a new task starts with: the first 'not started' status and today as the date it was received."""
        return {"status_id": self._default_status(), "received_date": self.ctx.today().isoformat()}

    def _default_status(self) -> int | None:
        """The first active status of kind 'not started'."""
        wanted = (s["id"] for s in self._statuses.values() if s["kind"] == "not_started" and not s["archived"])
        return next(wanted, None)

    def _load(self, task: dict) -> None:
        """Fills the whole form from `task` (task columns, "participants", "steps"; a missing key = empty)."""
        self._quiet = True
        self.title.setText(task.get("title") or "")
        self.description.setPlainText(task.get("description") or "")
        self.notes.setPlainText(task.get("notes") or "")
        self.folder.setText(task.get("folder") or "")
        self.open_button.setEnabled(bool(self.folder.text().strip()))
        for field, (_label_text, source) in CHOICES.items():
            items = self.repo.list_people(True) if source == "person" else self.repo.list_items(source, True)
            _set_items(
                self.combos[field], items, task.get(field), optional=field != "status_id", other=field == "responsible_id"
            )
        self._responsible = self.combos["responsible_id"].currentData()
        self._fill_subtopics(task.get("subtopic_id"))
        for field, edit in self.dates.items():
            edit.set_date_iso(task.get(field))
        self._fill_participants(task.get("participants", []))
        self.steps.set_steps(task.get("steps", []))
        self.steps.touched = False
        self._original_follows = self.dates["original_due"].date_iso() is None
        self._quiet = False
        self._sync_status()
        if self.task_id is None:
            self._auto_steps()
        self._update_due_note()
        self._show(self._warning(), "warn")

    def _fill_subtopics(self, selected: int | None) -> None:
        """Only the subtopics of the chosen subject are offered."""
        subject = self.combos["subject_id"].currentData()
        items = self.repo.list_subtopics(subject, include_archived=True) if subject is not None else []
        _set_items(self.combos["subtopic_id"], items, selected)
        self.combos["subtopic_id"].setEnabled(subject is not None)

    def _fill_participants(self, selected: list[int]) -> None:
        self.participants.blockSignals(True)
        self.participants.clear()
        for person in self._people.values():
            if person["archived"] and person["id"] not in selected:
                continue
            item = QListWidgetItem(person["name"] + (ARCHIVED if person["archived"] else ""))
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(Qt.ItemDataRole.UserRole, person["id"])
            item.setSizeHint(QSize(0, ROW_HEIGHT))
            item.setCheckState(Qt.CheckState.Checked if person["id"] in selected else Qt.CheckState.Unchecked)
            self.participants.addItem(item)
        self.participants.blockSignals(False)
        self._filter_participants()

    def _filter_participants(self, *_) -> None:
        """Shows the people matching the search; the responsible person is never offered as a participant."""
        wanted = logic.norm(self.participant_search.text())
        responsible = self.combos["responsible_id"].currentData()
        for row in range(self.participants.count()):
            item = self.participants.item(row)
            is_responsible = item.data(Qt.ItemDataRole.UserRole) == responsible
            if is_responsible:
                item.setCheckState(Qt.CheckState.Unchecked)
            item.setHidden(is_responsible or wanted not in logic.norm(item.text()))

    def _edited(self, *_) -> None:
        if not self._quiet:
            self._show(self._warning(), "warn")

    def _subject_changed(self) -> None:
        if not self._quiet:
            self._fill_subtopics(self.combos["subtopic_id"].currentData())

    def _responsible_changed(self) -> None:
        """"אחר..." asks for a new person. People are not listed twice: the responsible person is not offered as
        an additional participant."""
        if self._quiet:
            return
        combo = self.combos["responsible_id"]
        if combo.currentData() == ADD_PERSON:  # not inside the combo's own signal: its list is still closing
            QTimer.singleShot(0, self, lambda: self._add_person("responsible_id"))
        else:
            self._responsible = combo.currentData()
            self._filter_participants()

    def _add_person(self, field: str) -> None:
        """Asks for the name of a new person (responsible: "אחר...", issuer and enterer: the plus button).

        A name that exists already selects that person; a refusal (empty, archived) or a cancel keeps the choice."""
        combo = self.combos[field]
        keep = self._responsible if field == "responsible_id" else combo.currentData()
        name = widgets.ask_text(self, "אדם חדש", "שם האדם:")
        person_id = self._person_named(name) if name else None
        self._refresh_people(field, keep if person_id is None else person_id)
        if person_id is not None:
            self._edited()

    def _person_named(self, name: str) -> int | None:
        """The id of the person called `name` (added when there is none); None, with a message, when refused."""
        wanted = logic.norm(name)
        for person in self._people.values():
            if logic.norm(person["name"]) == wanted:
                if person["archived"]:
                    self._show("האדם הזה נמצא בארכיון. אפשר להחזיר אותו בהגדרות", "error")
                    return None
                return person["id"]
        try:
            return self.repo.add_person(name)
        except UserError as error:
            self._show(str(error), "error")
            return None

    def _refresh_people(self, field: str, selected: int | None) -> None:
        """Reloads every list of people: `field` shows `selected`, the other combo and the ticks keep their choice."""
        _data, ticked, _steps = self._collect()
        self._people = {p["id"]: p for p in self.repo.list_people(include_archived=True)}
        people = list(self._people.values())
        for name in ("issuer_id", "enterer_id", "responsible_id"):
            current = selected if name == field else self.combos[name].currentData()
            _set_items(self.combos[name], people, current, other=name == "responsible_id")
        self._responsible = self.combos["responsible_id"].currentData()
        self._fill_participants(ticked)

    def _sync_status(self) -> None:
        """The completion date exists only for a status of kind 'done' (and starts as today)."""
        if self._quiet:
            return
        kind = self._statuses.get(self.combos["status_id"].currentData(), {}).get("kind", "not_started")
        completed = self.dates["completed_date"]
        completed.setEnabled(kind == "done")
        if kind != "done":
            completed.set_date_iso(None)
        elif completed.date_iso() is None:
            completed.set_date_iso(self.ctx.today().isoformat())
        self.steps.set_status_kind(kind)

    def _due_changed(self) -> None:
        if self._quiet:
            return
        if self._original_follows:
            self._set_original(self.dates["current_due"].date_iso())
        self._update_due_note()

    def _original_changed(self) -> None:
        if not self._quiet:
            self._original_follows = self.dates["original_due"].date_iso() is None
            self._update_due_note()

    def _set_original(self, value: str | None) -> None:
        self._quiet = True
        self.dates["original_due"].set_date_iso(value)
        self._quiet = False

    def _update_due_note(self) -> None:
        current, original = self.dates["current_due"].date_iso(), self.dates["original_due"].date_iso()
        revised = current and original and current != original
        self.due_note.setText(f"מועד יעד מקורי: {ltr(logic.fmt_date(original))}" if revised else "")

    def _warning(self) -> str:
        start, due = self.dates["start_date"].date_iso(), self.dates["current_due"].date_iso()
        return "שימו לב: מועד היעד הנוכחי קודם לתאריך ההתחלה" if start and due and due < start else ""

    def _type_steps(self) -> list[str]:
        type_id = self.combos["type_id"].currentData()
        return self.repo.type_steps(type_id) if type_id is not None else []

    def _auto_steps(self) -> None:
        """A new task with an untouched step list gets the default steps of its type (when the box is ticked)."""
        if not self.steps.touched:
            titles = self._type_steps() if self.copy_steps.isChecked() else []
            self.steps.set_steps([{"title": title, "done": False} for title in titles])

    def _steps_source_changed(self) -> None:
        """The type or the "copy default steps" box changed: only a new task reacts."""
        if not self._quiet and self.task_id is None:
            self._auto_steps()

    def _copy_default_steps(self) -> None:
        """The explicit button: adds the type's default steps that the task does not have yet."""
        if self.combos["type_id"].currentData() is None:
            widgets.say(self, "יש לבחור סוג משימה כדי להעתיק את שלבי ברירת המחדל שלו")
        elif not self._type_steps():
            widgets.say(self, "לסוג המשימה שנבחר אין שלבי ברירת מחדל. אפשר להגדיר אותם בהגדרות")
        else:
            self.steps.append_missing(self._type_steps())

    def _browse(self) -> None:
        path = widgets.pick_folder(self, "בחירת תיקייה משויכת", self.folder.text().strip() or None)
        if path:
            self.folder.setText(path)

    def _browse_document(self) -> None:
        """Links a document: only its location is kept, the file itself is never read, copied or moved."""
        path = widgets.pick_open_file(self, "בחירת מסמך למשימה", "כל הקבצים (*.*)", self.folder.text().strip() or None)
        if path:
            self.folder.setText(path)

    def _create_folder(self) -> bool:
        """Makes a folder named after the task inside a folder the user picks, and links it. True when linked."""
        name = logic.safe_folder_name(self.title.text())
        if not name:
            self._show("יש לתת שם למשימה לפני יצירת תיקייה שלה", "error")
            self.title.setFocus()
            return False
        parent = widgets.pick_folder(self, "בחירת התיקייה שבתוכה תיווצר תיקיית המשימה", self.folder.text().strip() or None)
        if not parent:
            return False
        path = os.path.join(parent, name)
        try:
            widgets.run_and_wait(self, os.makedirs, path, 0o777, True)  # a folder that exists already is just linked
        except OSError as error:
            widgets.error(self, f"לא ניתן ליצור את התיקייה:\n{ltr(path)}", details=str(error))
            return False
        self.folder.setText(path)
        return True

    def _collect(self) -> tuple[dict, list[int], list[dict]]:
        """The form as repo.save_task wants it: (task columns, additional participants, steps)."""
        data = {field: combo.currentData() for field, combo in self.combos.items()}
        data |= {field: edit.date_iso() for field, edit in self.dates.items()}
        data |= {
            "title": self.title.text(),
            "description": self.description.toPlainText(),
            "notes": self.notes.toPlainText(),
            "folder": self.folder.text(),
        }
        if self.task_id is not None:
            data["id"] = self.task_id
        people = [
            item.data(Qt.ItemDataRole.UserRole)
            for item in (self.participants.item(row) for row in range(self.participants.count()))
            if item.checkState() == Qt.CheckState.Checked
        ]
        return data, people, self.steps.steps()

    def _location_chosen(self) -> bool:
        """A task with no folder, document or step documents: asks whether it has documents. Not every task needs
        one. True = go on saving (a document or folder is linked now, or the task has none)."""
        answer = widgets.choose(
            self, "למשימה אין תיקייה או מסמך.\nהאם יש מסמכים למשימה?",
            ["בחירת מסמך...", "יצירת תיקייה למשימה...", "אין מסמכים"], default=2,
        )  # fmt: skip
        if answer == 0:
            self._browse_document()
        elif answer == 1:
            self._create_folder()
        else:
            return answer == 2
        return bool(self.folder.text().strip())

    def _save(self, add_another: bool) -> None:
        self.steps.add()  # a step that was typed but not added yet is not lost
        data, participants, steps = self._collect()
        has_documents = any(step["documents"] for step in steps)
        if data["title"].strip() and not data["folder"].strip() and not has_documents and not self._location_chosen():
            self.folder.setFocus()
            return
        data["folder"] = self.folder.text()  # the prompt may have set it
        try:
            task_id = self.repo.save_task(data, participants, steps)
        except UserError as error:
            self._show(str(error), "error")
            if not data["title"].strip():
                self.title.setFocus()
            return
        self.saved_ids.append(task_id)
        if not add_another:
            self.accept()
            return
        self.cancel_button.setText("סגירה")
        # the next task starts with the context of the series (see KEPT) and nothing else
        self._load({**{field: data[field] for field in KEPT}, "participants": participants,
                    **self._new_task()})  # fmt: skip
        self._initial = self._collect()
        self.tabs.setCurrentIndex(0)
        self.title.setFocus()
        self._show(SAVED, "ok")
        QTimer.singleShot(SAVED_MS, self, self._clear_saved)

    def _show(self, text: str, kind: str) -> None:
        color = {"error": COLORS["danger"], "warn": DEADLINE_COLORS[logic.DEADLINE_SOON][1],
                 "ok": DEADLINE_COLORS[logic.DEADLINE_OK][1]}[kind]  # fmt: skip
        self.message.setStyleSheet(f"color: {color};")
        self.message.setText(text)

    def _clear_saved(self) -> None:
        if self.message.text() == SAVED:
            self.message.setText("")

    def reject(self) -> None:
        """Closes without saving; asks first when the form holds changes."""
        changed = self._collect() != self._initial or bool(self.steps.new_step.text().strip())  # typed, not added
        if changed and not widgets.ask(
            self, "יש שינויים שלא נשמרו. לסגור את החלון ולוותר עליהם?", yes="סגירה ללא שמירה", no="המשך עריכה"
        ):
            return
        if self.saved_ids:
            self.accept()
        else:
            super().reject()

    def keyPressEvent(self, event) -> None:
        """Ctrl+Enter saves. Enter alone never does (it only works on a focused button, which handles it itself)."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self._save(add_another=False)
            event.accept()
            return
        super().keyPressEvent(event)
