"""TaskDialog: add a task or edit an existing one (spec section 12).

What may be saved is decided by Repo.save_task; the dialog shows its UserError under the form and stays open. The
dialog's own logic is convenience only: the fields the owner made required (REQUIRED), defaults, fields that fill
themselves in, and the steps list with the documents of each step. The form is on one side and the steps are always
visible beside it, with a splitter between them that can be dragged. A new task starts with the steps of its type:
the stages of its guide, or the automatic default steps set in the settings (the suggested ones are picked in "התאמת
שלבים"). On saving a NEW task that has a folder, a step of the type with a folder name or formats gets the question
about making its folder with the ready formats (`type_folders`, `_make_type_folders`); the menu of a step asks the
same for an existing task.

The form, in the owner's order. Always visible (`_essentials`): the name, the type, the subject, the subtopic, the
responsible person, the due date (תג"ב), the priority, the status and the folder; beside the status "כל כמה זמן" (a
number and a unit) for a recurring status, in the place of the note about the original due date. The button "למחזור
הבא" of a saved recurring task is at the other end of the row of the buttons from Save. In tabs below it: the description
(`_description_tab`), the people (`_people_tab`: issuer, enterer, additional participants) and the dates
(`_dates_tab`: start, original due, completion), then the updates of the task (`updates_tab.py`: a journal that is
written at once, so the dirty check of the form and its save and cancel do not concern it; the stored steps keep their
ids through the form, so that the updates stay with their steps). The columns notes, project and received date are not
on the form: the repository does not write them, so a task saved here keeps what it has stored.
"""

from __future__ import annotations

import html
import ntpath
import os
from itertools import pairwise

from PySide6.QtCore import QPointF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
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
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QSplitterHandle,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from manager_ist import catalog, cycles, folders, formats, logic
from manager_ist.repo import UserError, recurrence_of
from manager_ist.ui import folders_dialog, type_folders, widgets
from manager_ist.ui.app import COLORS, DEADLINE_COLORS, icon
from manager_ist.ui.settings_lists import make_tool_button
from manager_ist.ui.steps_editor import ROW_HEIGHT, STEP_ID, StepsEditor, guide_steps
from manager_ist.ui.updates_tab import UpdatesTab
from manager_ist.ui.widgets import MENU_MARK, LtrLineEdit, NullableDateEdit, SearchBox, ltr

ARCHIVED = " (בארכיון)"
UPDATES_TITLE = "עדכונים"
UNSAVED = "יש שינויים שלא נשמרו. לסגור את החלון ולוותר עליהם?"
PENDING = "יש עדכון שנכתב ולא נוסף. לסגור בלי להוסיף אותו?"
UNSAVED_AND_PENDING = "יש שינויים שלא נשמרו ועדכון שנכתב ולא נוסף. לסגור את החלון ולוותר עליהם?"
SAVED = "המשימה נשמרה"
SAVED_MS = 3000  # how long that message stays
NO_CHOICE = "ללא"
OPEN_TEXT = "פתיחה"  # the button that opens the folder (a task of the project type: widgets.PROJECT_FOLDER_TEXT)
OTHER_PERSON = "אחר..."  # the last entry of the responsible list: opens a box to type a new person
ADD_PERSON = "add-person"  # its item data (a person's data is an id)
# How many of the folders found in a chosen folder the question lists. Besides them it has four lines (the heading,
# "ועוד N", a blank line, the question) and one spare: a box over widgets.MAX_LINES lines cuts its text, and the question
# is the last line.
LISTED = widgets.MAX_LINES - 5

# task column -> Hebrew label and the list the choices come from (a lookup table of the repo, or "person")
CHOICES = {
    "type_id": ("סוג משימה", "task_type"),
    "subject_id": ("נושא", "subject"),
    "issuer_id": ("נותן המשימה", "person"),
    "enterer_id": ("מזין המשימה", "person"),
    "responsible_id": ("אחראי משימה", "person"),
    "priority_id": ("עדיפות", "priority"),
    "status_id": ("סטטוס", "status"),
}
DATES = {
    "start_date": "תאריך התחלה",
    "original_due": "מועד יעד מקורי",
    "current_due": logic.DUE_LABEL,
    "completed_date": "תאריך השלמה",
}
LABELS = {
    **{field: label for field, (label, _source) in CHOICES.items()}, **DATES, "subtopic_id": "תת־נושא", "title": "שם המשימה"
}
# The fields the owner made required (a star by the label). Saving without one of them is refused here, in the form
# (not by the repository, so that the Excel import is not bound by it); a new task starts with a status chosen.
REQUIRED = ("title", "type_id", "responsible_id", "priority_id", "status_id")
# what "save and add another" keeps for the next task of the same series
KEPT = (
    "type_id", "subject_id", "subtopic_id", "issuer_id", "enterer_id", "responsible_id", "priority_id",
    "recurrence_every", "recurrence_unit",
)  # fmt: skip
CYCLE_LABEL = "כל כמה זמן"  # the cycle of a recurring task: a number and a unit
# what the next-cycle button needs unchanged in the form: it moves the STORED due date
NOT_SAVED_FOR_CYCLE = f"השינויים בסטטוס, ב{logic.DUE_LABEL} או ב{CYCLE_LABEL} לא נשמרו. יש לשמור לפני המעבר למחזור הבא"
STORED_FOR_CYCLE = ("status_id", "current_due", "recurrence_every", "recurrence_unit")


def _button(text: str, icon_name: str | None = None, primary: bool = False) -> QPushButton:
    button = QPushButton(text)
    if icon_name:
        button.setIcon(icon(icon_name, COLORS["accent_text"] if primary else None))
    if primary:
        button.setObjectName("primary")
    return button


def _required_text(label: str) -> str:
    """The label of a required field with a red star (rich text)."""
    return f'{html.escape(label)} <span style="color:{COLORS["danger"]}">*</span>'


def _inspect(workspace_folder, plan, *args) -> tuple[list, list, str]:
    """Worker thread: the formats library (made with its starter files the first time), the folders that would be
    made for the task (`plan(*args, library)`: folders.plan or folders.plan_type_steps), what is on disk already, and
    the text of the library's failure ("" when it was made or was there)."""
    failure = ""
    try:
        library = formats.ensure_library(workspace_folder)
    except OSError as exc:  # a workspace that cannot be written to: the folders are made without ready formats
        library, failure = formats.library_dir(workspace_folder), str(exc) or type(exc).__name__
    items = plan(*args, str(library))
    return items, folders.look(items), failure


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


class _Grip(QSplitterHandle):
    """The handle between the form and the steps: three dots show that it can be dragged."""

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["disabled"]))
        centre = QPointF(self.rect().center())
        for offset in (-6, 0, 6):
            painter.drawEllipse(centre + QPointF(0.5, offset), 1.5, 1.5)


class _Splitter(QSplitter):
    def createHandle(self) -> QSplitterHandle:
        return _Grip(self.orientation(), self)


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
        self._types = {t["id"]: t for t in self.repo.list_items("task_type", include_archived=True)}
        self._people = {p["id"]: p for p in self.repo.list_people(include_archived=True)}
        self._build()
        self._load(self.repo.get_task(task_id) if task_id is not None else self._new_task())
        self._initial = self._collect()
        widgets.fit_to_screen(self)

    def _build(self) -> None:
        self._create_fields()
        self._create_folder_controls()
        self._create_people_controls()
        self.tabs = QTabWidget()
        self.tabs.addTab(self._description_tab(), "תיאור")
        self.tabs.addTab(self._people_tab(), "אחריות")
        self.tabs.addTab(self._dates_tab(), "תאריכים")
        self.tabs.addTab(self.updates, UPDATES_TITLE)

        self.message = QLabel()  # error (red), warning (amber) or "saved" (green); never takes extra room
        self.message.setWordWrap(True)
        self.message.setMinimumHeight(22)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(12)
        form_side = QWidget()  # the right-hand side of this right-to-left window
        form = QVBoxLayout(form_side)
        form.setContentsMargins(0, 0, 4, 0)
        form.setSpacing(12)
        form.addLayout(self._essentials())
        form.addWidget(self.tabs, 1)
        self.splitter = _Splitter()
        self.splitter.setHandleWidth(14)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(form_side)
        self.splitter.addWidget(self._steps_column())
        self.splitter.setStretchFactor(0, 3)  # a wider window widens the form more than the steps
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([600, 400])
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self.message)
        layout.addLayout(self._save_buttons())
        if self.task_id is not None:  # the button exists only for a new task (hidden after it is in the layout)
            self.save_more_button.hide()
        self._set_tab_order()
        self._connect()

    def _create_fields(self) -> None:
        """The inputs of the fields of a task (the folder and the people have their own methods below)."""
        self.title = QLineEdit()
        self.title.setAccessibleName("שם המשימה")
        self.combos = {field: QComboBox() for field in (*CHOICES, "subtopic_id")}
        self.dates = {field: NullableDateEdit() for field in DATES}
        self.description = _text_box(70)
        self.steps = StepsEditor()
        self.steps.today = self.ctx.today  # a tick writes the day of the context (the pretend day of a demo)
        self.steps.copy_action.triggered.connect(self._copy_default_steps)
        self.steps.folder_requested.connect(self._type_folder_for)
        self.steps.type_rows = {row["id"]: row for type_id in self._types for row in self.repo.type_step_rows(type_id)}
        self.steps.task_folder = lambda: self.folder.text().strip()
        self.steps.workspace_folder = self.ctx.workspace.folder
        self.updates = UpdatesTab(self.ctx)  # a journal: it writes at once, the form's save and cancel do not touch it
        self.due_note = QLabel()
        self.due_note.setObjectName("muted")
        self._create_cycle_controls()
        for combo in self.combos.values():
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(10)
        self.combos["subtopic_id"].setToolTip("יש לבחור נושא כדי לבחור תת־נושא")
        self.combos["issuer_id"].setToolTip("מי שנתן את המשימה, למשל מנהל או מפקד")
        self.combos["enterer_id"].setToolTip(
            "מי שהזין את המשימה למערכת. לא בהכרח נותן המשימה, וגם לא בהכרח מי שמבצע אותה"
        )

    def _create_cycle_controls(self) -> None:
        """"כל כמה זמן" of a recurring task: a number (blank until typed: a recurring task needs one), a unit, and
        the button "למחזור הבא"."""
        self.cycle_every = QSpinBox()
        self.cycle_every.setRange(0, cycles.MAX_EVERY)
        self.cycle_every.setSpecialValueText(" ")  # 0 is shown as nothing: no cycle chosen yet
        self.cycle_every.setAccessibleName(CYCLE_LABEL)
        self.cycle_every.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.cycle_every.setMinimumWidth(90)
        self.cycle_unit = QComboBox()
        self.cycle_unit.setAccessibleName("יחידת הזמן")
        self.cycle_unit.addItem("", None)
        for unit in cycles.UNITS:
            self.cycle_unit.addItem(cycles.UNIT_LABELS[unit], unit)
        self.next_cycle_button = _button("למחזור הבא", "refresh")
        self.next_cycle_button.setToolTip("מעביר את מועד היעד מחזור אחד קדימה, אחרי שאלה")
        self.next_cycle_button.clicked.connect(self._next_cycle)
        self.cycle_box = QWidget()
        line = QHBoxLayout(self.cycle_box)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(self.cycle_every)
        line.addWidget(self.cycle_unit, 1)

    def _create_folder_controls(self) -> None:
        """The folder of the task: its path, the button that links one, the button that opens it, the folders box."""
        self.folder = LtrLineEdit()
        self.folder.setPlaceholderText("לא נבחרה תיקייה")
        choices = QMenu(self)  # one button for the two ways of linking a folder
        self.browse_action = choices.addAction(icon("folder"), "בחירת תיקייה קיימת…")
        self.browse_action.triggered.connect(self._browse)
        self.create_folder_action = choices.addAction(icon("folder-plus"), "תיקייה חדשה בשם המשימה…")
        self.create_folder_action.triggered.connect(self._create_folder)
        self.choose_button = _button(f"בחירה  {MENU_MARK}")
        self.choose_button.setMenu(choices)
        self.choose_button.setStyleSheet("QPushButton::menu-indicator { image: none; width: 0px; }")  # the menu mark shows it
        self.choose_button.setToolTip("בחירת תיקייה קיימת, או תיקייה חדשה בשם המשימה")
        self.choose_button.setAccessibleName("בחירת תיקייה")
        self.open_button = _button(OPEN_TEXT, "folder-open")  # "פתח תיקיית פרויקט" for a task of the project type
        self.open_button.setToolTip("פותח את התיקייה, או את התיקייה שבה נמצא המסמך")
        self.open_button.clicked.connect(lambda: widgets.open_folder_in_explorer(self, self.folder.text().strip()))
        self.make_folders = QCheckBox("יצירת תיקיות למשימה ולשלבים")
        self.make_folders.setToolTip(
            "בשמירה תוצג תצוגה מקדימה: תיקייה למשימה ובה תיקייה לכל שלב (01_, 02_ ...), עם הסבר על השלב "
            "ופורמטים מוכנים. קבצים קיימים לא נדרסים ושום דבר לא נמחק"
        )

    def _create_people_controls(self) -> None:
        """The plus buttons that add a new person to a list, and the list of the additional participants. The three
        buttons look alike: a screen reader must say which field each one adds to."""
        self.add_issuer_button = make_tool_button(
            "plus", "הוספת נותן משימה חדש", lambda: self._add_person("issuer_id")
        )
        self.add_enterer_button = make_tool_button(
            "plus", "הוספת מזין משימה חדש", lambda: self._add_person("enterer_id")
        )
        self.add_participant_button = make_tool_button(
            "plus", "הוספת משתתף נוסף חדש", lambda: self._add_person("participants")
        )
        self.participants = QListWidget()
        self.participant_search = SearchBox(placeholder="חיפוש אדם...")

    @staticmethod
    def _grid(parent: QWidget | None = None) -> QGridLayout:
        grid = QGridLayout(parent)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        for column in (1, 3):  # the input columns take the free width, the label columns stay narrow
            grid.setColumnStretch(column, 1)
        return grid

    @staticmethod
    def _pair(
        grid: QGridLayout, row: int, column: int, label: str, widget: QWidget, span: int = 1, required: bool = False
    ) -> QLabel:
        """A label with its input (the label is returned); column 0 is the right-most one in this right-to-left
        form. A required field has a red star."""
        caption = QLabel(_required_text(label) if required else label)
        if required:
            caption.setTextFormat(Qt.TextFormat.RichText)
            widget.setAccessibleDescription("שדה חובה")
        caption.setBuddy(widget)
        top = isinstance(widget, QPlainTextEdit)  # the label of a multi-line box sits at its top
        grid.addWidget(caption, row, column, Qt.AlignmentFlag.AlignTop if top else Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(widget, row, column + 1, 1, span)
        return caption

    def _field(self, grid: QGridLayout, row: int, column: int, field: str) -> None:
        """A combo box or date field of the task, with its Hebrew label (and the star when it is required)."""
        widget = self.combos.get(field) or self.dates[field]
        self._pair(grid, row, column, LABELS[field], widget, required=field in REQUIRED)

    def _essentials(self) -> QGridLayout:
        """What is always visible on the form side, in the owner's order, read from the right: the name; the type and
        the subject; the subtopic and the responsible person; the due date and the priority; the status; the folder."""
        grid = self.essentials = self._grid()
        self._pair(grid, 0, 0, LABELS["title"], self.title, span=3, required="title" in REQUIRED)
        self._field(grid, 1, 0, "type_id")
        self._field(grid, 1, 2, "subject_id")
        self._field(grid, 2, 0, "subtopic_id")
        self._field(grid, 2, 2, "responsible_id")
        self._field(grid, 3, 0, "current_due")
        self._field(grid, 3, 2, "priority_id")
        self._field(grid, 4, 0, "status_id")
        grid.addWidget(self.due_note, 4, 2, 1, 2)
        self.cycle_caption = self._pair(grid, 4, 2, CYCLE_LABEL, self.cycle_box, required=True)  # shown instead of the note
        self.cycle_caption.setBuddy(self.cycle_every)
        caption = QLabel("תיקיית המשימה")
        caption.setBuddy(self.folder)
        folder_buttons = QHBoxLayout()  # under the path
        for widget in (self.choose_button, self.open_button, self.make_folders):
            folder_buttons.addWidget(widget)
        folder_buttons.addStretch(1)
        grid.addWidget(caption, 5, 0)
        grid.addWidget(self.folder, 5, 1, 1, 3)
        grid.addLayout(folder_buttons, 6, 1, 1, 3)
        return grid

    def _description_tab(self) -> QWidget:
        page = QWidget()
        grid = self._grid(page)
        self._pair(grid, 0, 0, "תיאור המשימה", self.description, span=3)
        grid.setRowStretch(1, 1)
        return page

    def _people_tab(self) -> QWidget:
        """The issuer and the enterer (a combo box and a plus button each), then the additional participants (a
        search box and a plus button, the people below it)."""
        page = QWidget()
        grid = self._grid(page)
        self._person_line(grid, 0, LABELS["issuer_id"], self.combos["issuer_id"], self.add_issuer_button)
        self._person_line(grid, 1, LABELS["enterer_id"], self.combos["enterer_id"], self.add_enterer_button)
        self._person_line(grid, 2, "משתתפים נוספים", self.participant_search, self.add_participant_button)
        grid.addWidget(self.participants, 3, 0, 1, 4)
        grid.setRowStretch(3, 1)
        return page

    @staticmethod
    def _person_line(grid: QGridLayout, row: int, label: str, widget: QWidget, plus: QToolButton) -> None:
        caption = QLabel(label)
        caption.setBuddy(widget)
        line = QHBoxLayout()
        line.addWidget(widget, 1)
        line.addWidget(plus)
        grid.addWidget(caption, row, 0)
        grid.addLayout(line, row, 1, 1, 3)

    def _dates_tab(self) -> QWidget:
        """The dates that are not the due date: start, original due date, completion (set by the status)."""
        page = QWidget()
        grid = self._grid(page)
        self._field(grid, 0, 0, "start_date")
        self._field(grid, 0, 2, "original_due")
        self._field(grid, 1, 0, "completed_date")
        hint = QLabel(
            f"המועד המקורי נשמר כשמעדכנים את {logic.DUE_LABEL}. תאריך ההשלמה נקבע מעצמו כשהסטטוס הופך להושלם, "
            "ונמחק כשהסטטוס חוזר."
        )
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        grid.addWidget(hint, 2, 0, 1, 4)
        grid.setRowStretch(3, 1)
        return page

    def _steps_column(self) -> QWidget:
        """The steps with their documents, always visible (a little apart from the splitter's grip)."""
        side = QWidget()
        column = QVBoxLayout(side)
        column.setContentsMargins(4, 0, 0, 0)
        column.addWidget(self.steps)
        return side

    def _save_buttons(self) -> QHBoxLayout:
        self.save_button = _button("שמירה", "device-floppy", primary=True)
        self.save_button.setToolTip("שמירה (Ctrl+Enter)")
        self.save_more_button = _button("שמירה והוספת משימה נוספת", "copy-plus")
        self.cancel_button = _button("ביטול")
        self.save_button.clicked.connect(lambda: self._save(add_another=False))
        self.save_more_button.clicked.connect(lambda: self._save(add_another=True))
        self.cancel_button.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addWidget(self.next_cycle_button)  # first in a right-to-left row = the right side
        buttons.addStretch(1)  # the buttons of saving sit on the left
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.save_more_button)
        buttons.addWidget(self.cancel_button)
        return buttons

    def _set_tab_order(self) -> None:
        """Tab visits the fields in reading order: right to left, top to bottom, tab by tab."""
        combos, dates, steps = self.combos, self.dates, self.steps
        order = [
            self.title, combos["type_id"], combos["subject_id"], combos["subtopic_id"], combos["responsible_id"],
            dates["current_due"], combos["priority_id"], combos["status_id"], self.cycle_every, self.cycle_unit,
            self.folder, self.choose_button, self.open_button, self.make_folders, self.tabs, self.description,
            combos["issuer_id"], self.add_issuer_button, combos["enterer_id"], self.add_enterer_button,
            self.participant_search, self.add_participant_button, self.participants,
            dates["start_date"], dates["original_due"], dates["completed_date"], *self.updates.focus_chain(),
            steps.add_button, steps.pick_button, steps.list, steps.add_document_button, steps.documents,
            self.next_cycle_button, self.save_button, self.save_more_button, self.cancel_button,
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
        self.description.textChanged.connect(self._edited)
        self.participants.itemChanged.connect(self._edited)
        self.steps.changed.connect(self._edited)
        self.steps.changed.connect(self._steps_changed)
        self.steps.list.currentItemChanged.connect(self._step_selected)
        self.updates.counted.connect(self._count_updates)
        self.cycle_every.valueChanged.connect(self._edited)
        self.cycle_unit.currentIndexChanged.connect(self._edited)
        self.folder.textChanged.connect(lambda text: self.open_button.setEnabled(bool(text.strip())))
        self.participant_search.textChanged.connect(self._filter_participants)
        self.combos["subject_id"].currentIndexChanged.connect(self._subject_changed)
        self.combos["type_id"].currentIndexChanged.connect(self._type_changed)
        self.combos["responsible_id"].currentIndexChanged.connect(self._responsible_changed)
        self.combos["status_id"].currentIndexChanged.connect(self._sync_status)
        self.dates["current_due"].changed.connect(self._due_changed)
        self.dates["original_due"].changed.connect(self._original_changed)

    def _new_task(self) -> dict:
        """What a new task starts with: the first 'not started' status and, for a logged-in user, himself as the
        enterer (a task he enters must stay in his view); nothing else."""
        task = {"status_id": self._default_status()}
        if (me := self.ctx.me_person_id()) is not None:
            task["enterer_id"] = me
        return task

    def _default_status(self) -> int | None:
        """The first active status of kind 'not started'."""
        wanted = (s["id"] for s in self._statuses.values() if s["kind"] == "not_started" and not s["archived"])
        return next(wanted, None)

    def _load(self, task: dict) -> None:
        """Fills the whole form from `task` (task columns, "participants", "steps"; a missing key = empty)."""
        self._quiet = True
        self.title.setText(task.get("title") or "")
        self.description.setPlainText(task.get("description") or "")
        self.folder.setText(task.get("folder") or "")
        self.make_folders.setChecked(False)  # making folders on disk is asked for again for every task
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
        self.cycle_every.setValue(task.get("recurrence_every") or 0)
        self.cycle_unit.setCurrentIndex(max(0, self.cycle_unit.findData(task.get("recurrence_unit"))))
        self.steps.set_steps(task.get("steps", []))
        self.steps.touched = False
        self._original_follows = self.dates["original_due"].date_iso() is None
        self._quiet = False
        self._sync_status()
        self._show_catalog()
        self._update_open_button()
        if self.task_id is None:
            self._auto_steps()
        self.updates.load(task.get("id"))
        self._steps_changed()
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
        """Asks for the name of a new person (responsible: "אחר...", issuer, enterer and "participants": the plus
        button). The person is chosen in that field (a participant is ticked).

        A name that exists already selects that person; a refusal (empty, archived) or a cancel keeps the choice."""
        combo = self.combos.get(field)  # the additional participants have no combo box
        keep = self._responsible if field == "responsible_id" else combo.currentData() if combo else None
        name = widgets.ask_text(self, "אדם חדש", "שם האדם:")
        person_id = self._person_named(name) if name else None
        self._refresh_people(field, keep if person_id is None else person_id)
        if person_id is not None:
            self._edited()
            if field == "participants" and person_id == self._responsible:
                self._show("האדם הזה הוא האחראי על המשימה, ולכן אינו נוסף כמשתתף", "warn")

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
        """Reloads every list of people: `field` shows `selected` (for "participants": ticks him), the other combos
        and the ticks keep their choice."""
        _data, ticked, _steps = self._collect()
        self._people = {p["id"]: p for p in self.repo.list_people(include_archived=True)}
        people = list(self._people.values())
        for name in ("issuer_id", "enterer_id", "responsible_id"):
            current = selected if name == field else self.combos[name].currentData()
            _set_items(self.combos[name], people, current, other=name == "responsible_id")
        self._responsible = self.combos["responsible_id"].currentData()
        if field == "participants" and selected is not None and selected not in ticked:
            ticked.append(selected)
        self._fill_participants(ticked)

    def _is_recurring(self) -> bool:
        return bool(self._statuses.get(self.combos["status_id"].currentData(), {}).get("recurring"))

    def _sync_status(self) -> None:
        """The completion date exists only for a status of kind 'done' (and starts as today). "כל כמה זמן" is shown
        for a recurring status."""
        if self._quiet:
            return
        recurring = self._is_recurring()
        self.cycle_caption.setVisible(recurring)
        self.cycle_box.setVisible(recurring)
        self.due_note.setVisible(not recurring)  # the cycle takes its place: the original due date is in the dates tab
        self.next_cycle_button.setVisible(recurring and self.task_id is not None)
        self.essentials.invalidate()  # a layout that was never shown does not notice a hidden row by itself
        kind = self._statuses.get(self.combos["status_id"].currentData(), {}).get("kind", "not_started")
        completed = self.dates["completed_date"]
        completed.setEnabled(kind == "done")
        if kind != "done":
            completed.set_date_iso(None)
        elif completed.date_iso() is None:
            completed.set_date_iso(self.ctx.today().isoformat())
        self.steps.set_status_kind(kind)

    def _next_cycle(self) -> None:
        """"למחזור הבא": asks, then moves the saved task one cycle on and shows the new due date. It moves the STORED
        task, so a form that differs from it must be saved first."""
        self.steps.commit_edit()
        data, stored = self._collect()[0], self.repo.get_task(self.task_id)
        if any(data[field] != stored[field] for field in STORED_FOR_CYCLE):
            self._show(NOT_SAVED_FOR_CYCLE, "error")
            return
        if self.ctx.next_cycle(self.task_id, self):
            due = self.repo.get_task(self.task_id)["current_due"]
            self._quiet = True  # the form follows the stored task: it is not an edit
            self.dates["current_due"].set_date_iso(due)
            self._quiet = False
            self._initial[0]["current_due"] = due
            self._update_due_note()
            self._show("", "ok")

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
        return f"שימו לב: {logic.DUE_LABEL} קודם לתאריך ההתחלה" if start and due and due < start else ""

    def _automatic_steps(self) -> list[dict]:
        """The default steps of the chosen type that every new task gets (the suggested ones are only offered)."""
        return [row for row in self.steps.offered if row["mode"] == "auto"]

    def _auto_steps(self) -> None:
        """A new task with an untouched step list gets the steps of its type: the stages of its guide, or the
        automatic default steps set in the settings (each knows the default step it was made from)."""
        if not self.steps.touched:
            key = self.steps.catalog_key
            self.steps.set_steps(guide_steps(key) if key else [
                {"title": row["title"], "type_step_id": row["id"]} for row in self._automatic_steps()
            ])  # fmt: skip

    def _type_changed(self) -> None:
        self._update_open_button()
        if not self._quiet:
            self._show_catalog()
            if self.task_id is None:
                self._auto_steps()
                self._steps_changed()

    def _steps_changed(self) -> None:
        """The updates tab offers the steps the form has now."""
        self.updates.set_steps(self.steps.steps())

    def _step_selected(self, item: QListWidgetItem | None) -> None:
        """A stored step selected in the list of the steps is what the next update is about (the user may choose
        otherwise)."""
        if item is not None and item.data(STEP_ID) is not None:
            self.updates.select_step(item.data(STEP_ID))

    def _count_updates(self, count: int) -> None:
        self.tabs.setTabText(self.tabs.indexOf(self.updates), f"{UPDATES_TITLE} ({count})" if count else UPDATES_TITLE)

    def _update_open_button(self) -> None:
        """The button that opens the folder of a task of the project type says "פתח תיקיית פרויקט"."""
        is_project = self._types.get(self.combos["type_id"].currentData(), {}).get("catalog") == catalog.ENGINEERING
        self.open_button.setText(widgets.PROJECT_FOLDER_TEXT if is_project else OPEN_TEXT)

    def _show_catalog(self) -> None:
        """A type with a guide offers its stages and folders ("התאמת שלבים"); the others their default steps (in the
        menu of the steps, and "התאמת שלבים" too when some of them are only suggested)."""
        type_id = self.combos["type_id"].currentData()
        self.steps.set_catalog(self._types.get(type_id, {}).get("catalog", ""))
        self.steps.set_offered(self.repo.type_step_rows(type_id) if type_id is not None else [])

    def _copy_default_steps(self) -> None:
        """From the menu of the steps: adds the automatic default steps of the type that the task does not have yet."""
        if self.combos["type_id"].currentData() is None:
            widgets.say(self, "יש לבחור סוג משימה כדי להעתיק את שלבי ברירת המחדל שלו")
        elif not self._automatic_steps():
            if self.steps.offered:  # only suggested ones: they are ticked in "התאמת שלבים"
                widgets.say(self, 'כל שלבי ברירת המחדל של סוג המשימה מוצעים בלבד. אפשר לבחור אותם ב"התאמת שלבים"')
            else:
                widgets.say(self, "לסוג המשימה שנבחר אין שלבי ברירת מחדל. אפשר להגדיר אותם בהגדרות")
        else:
            self.steps.append_missing(self._automatic_steps())

    def _browse(self) -> None:
        path = widgets.pick_folder(self, "בחירת תיקייה משויכת", self.folder.text().strip() or None)
        if path:
            self.folder.setText(path)
            self._adopt_folders(path)

    def _adopt_folders(self, path: str) -> None:
        """Folders inside the chosen one that are numbered like steps ("05_רכש") are linked to the steps they belong
        to; a folder that has no step yet can be added as one. Only on the user's choice, in the form: nothing is
        saved until Save."""
        try:
            found = widgets.run_and_wait(self, folders.scan, path)
        except OSError:
            return  # the folder stays linked; "פתיחה" explains a folder that cannot be read
        steps = self.steps.steps()
        linked = {step_index: {ntpath.normcase(d) for d in step["documents"]} for step_index, step in enumerate(steps)}
        anywhere = set().union(*linked.values())  # a folder that has a step already does not get another one
        links = [link for link in folders.adopt(found, steps, self.steps.catalog_key)
                 if ntpath.normcase(link.found.path) not in (linked[link.index] if link.index >= 0 else anywhere)]  # fmt: skip
        if not links:
            return
        shown = [f'• {ltr(link.found.name)}  ←  ' + (f'השלב "{steps[link.index]["title"]}"' if link.index >= 0
                                                       else f'שלב חדש "{link.title}"') for link in links[:LISTED]]  # fmt: skip
        text = "נמצאו בתיקייה תיקיות של שלבים:\n" + "\n".join(shown)
        text += f"\nועוד {len(links) - LISTED}" if len(links) > LISTED else ""
        if any(link.index < 0 for link in links):
            answer = widgets.choose(self, text + "\n\nלקשר אותן לשלבי המשימה?",
                                    ["קישור והוספת השלבים החסרים", "קישור לשלבים הקיימים בלבד", "ללא קישור"])  # fmt: skip
            wanted = links if answer == 0 else [link for link in links if link.index >= 0] if answer == 1 else []
        else:
            wanted = links if widgets.ask(self, text + "\n\nלקשר אותן לשלבים?", yes="קישור", no="ללא קישור") else []
        if wanted:
            self.steps.adopt(wanted)

    def _folder_name(self) -> str:
        """The name of the task's own folder (made from its title); "" after telling the user there is none."""
        name = logic.safe_folder_name(self.title.text())
        if not name:
            self._show("יש לתת שם למשימה לפני יצירת תיקייה שלה", "error")
            self.title.setFocus()
        return name

    def _create_folder(self) -> bool:
        """Makes a folder named after the task inside a folder the user picks, and links it. True when linked."""
        name = self._folder_name()
        if not name:
            return False
        parent = widgets.pick_folder(self, "בחירת התיקייה שבתוכה תיווצר תיקיית המשימה", self.folder.text().strip() or None)
        if not parent:
            return False
        path = os.path.join(parent, name)
        try:
            widgets.run_and_wait(self, os.makedirs, path, 0o777, True)  # a folder that exists already is just linked
        except OSError as error:
            widgets.error(self, f"לא ניתן ליצור את התיקייה:\n{widgets.path_text(path)}", details=str(error))
            return False
        self.folder.setText(path)
        return True

    def _make_folders(self, data: dict, steps: list[dict]) -> bool:
        """The checkbox: shows what would be made, then makes the project folder and a folder for every step, each
        linked to its step. False = stay in the form (the user went back, or something could not be made: Save
        again makes only what is still missing)."""
        project = self.folder.text().strip()
        if not project:
            name = self._folder_name()
            parent = widgets.pick_folder(self, "בחירת התיקייה שבתוכה תיווצר תיקיית המשימה", None) if name else None
            if not parent:
                return False
            project = os.path.join(parent, name)
        type_name = self._types.get(data["type_id"], {}).get("name", "")
        own = {index for index, _row in type_folders.owners(steps, self.steps.type_rows)}  # asked about on their own
        planned = [{**step, "own_folder": index in own} for index, step in enumerate(steps)]
        return self._review_and_create(project, folders.plan, (project, planned, type_name), lambda index: index)

    def _make_type_folders(self, picks: list[tuple[int, dict]]) -> bool:
        """The question about the folders of steps made from default steps of the task type, then the same preview
        and creation as for the numbered folders. `picks` is (index in the steps, default step), the task has a
        folder. False = stay in the form; True = go on (made, or not now)."""
        asked = type_folders.ask(self, picks)
        if asked is None:
            return True
        project = self.folder.text().strip()
        return self._review_and_create(
            project, folders.plan_type_steps, (project, asked), lambda number: picks[number][0]
        )

    def _type_folder_for(self, index: int) -> None:
        """From the menu of a step: makes its folder with its formats now. The task needs a folder first."""
        if not self.folder.text().strip():
            widgets.say(self, "כדי ליצור תיקייה עם הפורמטים צריכה להיות תיקייה למשימה. אפשר לבחור או ליצור אותה "
                              "מתחת לשם המשימה, ואז לנסות שוב")  # fmt: skip
            return
        row = self.steps.type_rows.get(self.steps.steps()[index].get("type_step_id"))
        if row is not None:
            self._make_type_folders([(index, row)])

    def _review_and_create(self, project: str, plan, args: tuple, step_at) -> bool:
        """Shows what `plan(*args, library)` would make in `project` (the folders and the formats that come into
        them), makes what the user ticks, and links each folder to its step (`step_at(item index)` = index in the
        steps). False = stay in the form (the user went back, or something could not be made: the next try makes
        only what is still missing)."""
        where = widgets.path_text(project)
        try:
            items, looks, failure = widgets.run_and_wait(self, _inspect, self.ctx.workspace.folder, plan, *args)
        except ValueError as reason:  # folders.plan: the Hebrew reason is what the user needs
            widgets.error(self, f"לא ניתן להכין את התיקיות.\n{reason}\n\n{where}")
            return False
        except OSError as error:
            widgets.error(self, f"לא ניתן להכין את התיקיות:\n{where}", details=str(error))
            return False
        notice = ""
        if failure:  # the system's text holds the path of the library: its Hebrew folder names must keep their order
            cause = widgets.path_text(widgets.one_line(failure))
            notice = f"ספריית הפורמטים אינה זמינה ({cause}), לכן ייווצרו רק קבצי ההסבר"
        review = folders_dialog.review(self, project, items, looks, notice)
        if review.mode != "create":
            return review.mode == "skip"
        outcomes = widgets.run_and_wait(self, folders.create, items, review.chosen)
        names = {item.index: ltr(item.name) for item in items}
        for outcome in outcomes:
            if outcome.ready and outcome.index < 0:
                self.folder.setText(project)
            elif outcome.ready:
                self.steps.link(step_at(outcome.index), [outcome.path])  # linked even if a file of it failed
        if failed := [outcome for outcome in outcomes if outcome.error]:
            if any(outcome.ready for outcome in outcomes):
                text = "לא הכול נוצר. מה שנוצר קושר למשימה, ובלחיצה נוספת על שמירה ייווצר רק החסר.\n"
                text += "\n".join(f"• {names[o.index]}: {o.error}" for o in failed)
            else:  # create() stops when the project folder fails: that one error says it all
                text = "תיקיית המשימה לא נוצרה, ולכן לא נוצרה שום תיקייה.\n" + "\n".join(o.error for o in failed)
            widgets.error(self, text)
            return False
        if refused := [f"• {names[o.index]}: {text}" for o in outcomes for text in o.refused]:
            widgets.say(self, "קבצי פורמט שלא הועתקו:\n" + "\n".join(refused))
        return True

    def _collect(self) -> tuple[dict, list[int], list[dict]]:
        """The form as repo.save_task wants it: (task columns, additional participants, steps)."""
        data = {field: combo.currentData() for field, combo in self.combos.items()}
        data |= {field: edit.date_iso() for field, edit in self.dates.items()}
        data |= {"title": self.title.text(), "description": self.description.toPlainText(), "folder": self.folder.text()}
        recurring = self._is_recurring()
        data["recurrence_every"] = (self.cycle_every.value() or None) if recurring else None
        data["recurrence_unit"] = self.cycle_unit.currentData() if recurring else None
        if self.task_id is not None:
            data["id"] = self.task_id
        people = [
            item.data(Qt.ItemDataRole.UserRole)
            for item in (self.participants.item(row) for row in range(self.participants.count()))
            if item.checkState() == Qt.CheckState.Checked
        ]
        return data, people, self.steps.steps()

    def _location_chosen(self) -> bool:
        """A task with no folder and no step documents: asks whether it has a folder. Not every task needs one.
        True = go on saving (a folder is linked now, or the task has none)."""
        answer = widgets.choose(
            self, "למשימה אין תיקייה.\nהאם יש תיקייה למשימה?",
            ["בחירת תיקייה קיימת...", "יצירת תיקייה למשימה...", "אין תיקייה"], default=2,
        )  # fmt: skip
        if answer == 0:
            self._browse()
        elif answer == 1:
            self._create_folder()
        else:
            return answer == 2
        return bool(self.folder.text().strip())

    def _missing_required(self, data: dict) -> list[tuple[str, QWidget]]:
        """The required fields (REQUIRED) that are empty, as (Hebrew label, its input) in the order of the form."""
        missing = []
        for field in REQUIRED:
            if field == "title":
                empty, widget = not data["title"].strip(), self.title
            else:
                empty, widget = data[field] is None, self.combos[field]
            if empty:
                missing.append((LABELS[field], widget))
        return missing

    def _save(self, add_another: bool) -> None:
        self.steps.commit_edit()  # a step name still being typed is not lost
        if not self.updates.add_pending():  # nor an update that was typed and not added: it is added now
            self.tabs.setCurrentWidget(self.updates)  # it could not be: nothing is saved, the red line is in the tab
            return
        data, participants, steps = self._collect()
        missing = self._missing_required(data)
        if any(widget is not self.title for _label, widget in missing):  # a missing name alone is the repository's to refuse
            self._show("יש למלא את שדות החובה: " + ", ".join(label for label, _widget in missing), "error")
            missing[0][1].setFocus()
            return
        if self._is_recurring():  # before any question about folders: the repository would refuse it afterwards
            try:
                recurrence_of(data)
            except UserError as error:
                self._show(str(error), "error")
                (self.cycle_every if not data["recurrence_every"] else self.cycle_unit).setFocus()
                return
        if self.make_folders.isChecked() and data["title"].strip():
            if not self._make_folders(data, steps):
                return
            data, participants, steps = self._collect()  # the folders are linked in the form now
        has_documents = any(step["documents"] for step in steps)
        if data["title"].strip() and not data["folder"].strip() and not has_documents and not self._location_chosen():
            self.folder.setFocus()
            return
        data, participants, steps = self._collect()  # the question may have linked a folder and its steps
        picks = type_folders.candidates(steps, self.steps.type_rows, data["folder"]) if self.task_id is None else []
        if picks and data["folder"].strip() and data["title"].strip():  # no folder: nothing is asked
            if not self._make_type_folders(picks):
                return
            data, participants, steps = self._collect()  # the folders are linked in the form now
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
        self._load({**self._new_task(), **{field: data[field] for field in KEPT}, "participants": participants})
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
        """Closes without saving; asks first when the form holds changes or an update was typed and not added (one
        question when both are so)."""
        self.steps.commit_edit()  # a step name still being typed counts as a change
        changed, pending = self._collect() != self._initial, self.updates.has_pending()
        if changed:  # the safe answer is the default of `widgets.ask`: keep editing
            text = UNSAVED_AND_PENDING if pending else UNSAVED
            if not widgets.ask(self, text, yes="סגירה ללא שמירה", no="המשך עריכה"):
                return
        elif pending and not widgets.ask(self, PENDING, yes="סגירה בלי להוסיף", no="חזרה"):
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
