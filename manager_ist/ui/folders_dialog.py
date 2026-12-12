"""FoldersDialog: the preview shown before the folders of a task are made on disk. No project or step folder is made
before "יצירה" (the formats library next to workspace.db is made once when the preview is prepared, so that it can
list the ready formats).

It lists the project folder and one folder per step with what is there already and what would be added. The user
keeps or clears the tick of each step folder, creates the folders, saves without creating them, or goes back to the
form. Folders and files that exist are never replaced and nothing is deleted; the dialog says so.
"""

from __future__ import annotations

from typing import NamedTuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from manager_ist import folders, logic
from manager_ist.ui import widgets
from manager_ist.ui.app import COLORS, DEADLINE_COLORS
from manager_ist.ui.settings_lists import make_table

CREATE, SKIP = 1, 2  # the results of exec() besides Rejected, which is "back to the form"
STATES = {
    "new": "חדשה",
    "exists": "קיימת, תקושר",
    "file": "בנתיב יש קובץ ולא תיקייה",
    "long": "הנתיב ארוך מדי",
    "error": "לא ניתן לבדוק",
    "blocked": "תיקיית המשימה אינה זמינה",  # a step folder whose project folder cannot be used
}
USABLE = ("new", "exists")  # the states a folder can be made or linked in


def adds_text(adds: tuple[str, ...]) -> str:
    """What would be put in a folder, short: the explanation file and how many ready formats (the names are in the
    tooltip)."""
    readme = any(name in (folders.README_STAGE, folders.README_FOLDER) for name in adds)
    ready = len(adds) - readme
    parts = ["הסבר"] * readme + ["פורמט אחד" if ready == 1 else f"{ready} פורמטים"] * (ready > 0)
    return " + ".join(parts) or "אין מה להוסיף"


class Review(NamedTuple):
    mode: str  # "create", "skip" (save without making folders) or "back" (to the form)
    chosen: frozenset[int]  # Item.index of every folder to make (-1 = the project folder)


class FoldersDialog(QDialog):
    """The preview; see the module docstring. `items` and `looks` are folders.plan() and folders.look() results.
    `notice` is a sentence for the user that stays visible above the table (why something is missing)."""

    def __init__(self, project: str, items: list, looks: list, parent: QWidget | None = None, notice: str = ""):
        super().__init__(parent)
        self.items, self.looks = items, looks
        # The folders above the project folder that do not exist yet are made with it (and counted).
        self.missing_above = looks[0].parents if looks[0].state in USABLE else 0
        self.setWindowTitle("תצוגה מקדימה: יצירת תיקיות")
        self.setModal(True)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setMinimumSize(660, 460)
        self.resize(820, 580)
        heading = QLabel("מה ייווצר")
        heading.setObjectName("subheading")
        place = widgets.LtrLabel(project)
        place.setWordWrap(True)
        note = QLabel("קבצים ותיקיות שכבר קיימים לא יידרסו ושום דבר לא יימחק. אפשר להסיר את הסימון משלב שאין צורך "
                      "בתיקייה עבורו.")  # fmt: skip
        note.setObjectName("muted")
        note.setWordWrap(True)
        self.table = make_table(["תיקייה", "מצב", "ייווצרו בה"], fixed={1: 190})
        self.table.setAccessibleName("התיקיות שייווצרו")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)  # the ticks are the choice
        # With the padding of the program's style sheet Qt draws the tick of a right-to-left cell over its first characters.
        self.table.setStyleSheet("QTableWidget::item { padding: 2px 0px 2px 8px; }")
        lines = []
        if self.missing_above:
            lines.append(f"התיקיות שמעל תיקיית המשימה אינן קיימות וייווצרו גם הן ({self.missing_above})")
        if notice:
            lines.append(notice)
        self.notice = QLabel("\n".join(lines))
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet(f"color: {DEADLINE_COLORS[logic.DEADLINE_SOON][1]};")
        self.notice.setVisible(bool(lines))
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        self.problem = QLabel()
        self.problem.setWordWrap(True)
        self.problem.setStyleSheet(f"color: {COLORS['danger']};")
        self.create_button = QPushButton("יצירה ושמירה")
        self.create_button.setObjectName("primary")
        self.skip_button = QPushButton("שמירה בלי ליצור תיקיות")
        self.back_button = QPushButton("חזרה לעריכה")
        for button in (self.skip_button, self.back_button):
            button.setAutoDefault(False)
        self.create_button.clicked.connect(lambda: self.done(CREATE))
        self.skip_button.clicked.connect(lambda: self.done(SKIP))
        self.back_button.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addWidget(self.create_button)
        buttons.addWidget(self.skip_button)
        buttons.addStretch(1)
        buttons.addWidget(self.back_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        for part in (heading, place, note, self.notice):
            layout.addWidget(part)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.count_label)
        layout.addWidget(self.problem)
        layout.addLayout(buttons)
        self._fill()
        self.table.itemChanged.connect(lambda _item: self._count())
        self._count()
        if self.create_button.isEnabled():
            self.create_button.setFocus()  # Enter creates what is ticked; Tab goes to the ticks
        widgets.fit_to_screen(self)

    def _fill(self) -> None:
        self.table.blockSignals(True)
        project_usable = self.looks[0].state in USABLE  # the project folder comes first
        for item, look in zip(self.items, self.looks, strict=True):
            row = self.table.rowCount()
            self.table.insertRow(row)
            key = look.state if project_usable or item.index < 0 else "blocked"
            usable = key in USABLE
            name = QTableWidgetItem(item.name)
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if item.index >= 0 and usable:  # the project folder is always part of it; a blocked one cannot be ticked
                name.setFlags(flags | Qt.ItemFlag.ItemIsUserCheckable)
            else:
                name.setFlags(flags if usable else Qt.ItemFlag.ItemIsSelectable)
            name.setCheckState(Qt.CheckState.Checked if usable else Qt.CheckState.Unchecked)
            name.setToolTip(widgets.path_text(item.path))
            name.setData(Qt.ItemDataRole.UserRole, item.index)
            state = QTableWidgetItem(look.detail or STATES.get(key, key))
            state.setToolTip(look.detail)  # the whole reason: the cell shows only the start of a long one
            adds = QTableWidgetItem(adds_text(look.adds) if usable else "")
            adds.setToolTip("\n".join(widgets.ltr(name) for name in look.adds))
            for cell in (state, adds):
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable if usable
                              else Qt.ItemFlag.ItemIsSelectable)  # fmt: skip
            for column, cell in enumerate((name, state, adds)):
                self.table.setItem(row, column, cell)
        self.table.blockSignals(False)

    def chosen(self) -> frozenset[int]:
        """Item.index of every folder to make: the ticked step folders and, when it can be used, the project folder."""
        out = set()
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 0)
            if cell.checkState() == Qt.CheckState.Checked:
                out.add(cell.data(Qt.ItemDataRole.UserRole))
        return frozenset(out)

    def _count(self) -> None:
        chosen = self.chosen()
        pairs = zip(self.items, self.looks, strict=True)
        new = sum(look.state == "new" and item.index in chosen for item, look in pairs)
        new += self.missing_above if -1 in chosen else 0
        self.count_label.setText("לא תיווצר תיקייה חדשה" if new == 0 else "תיווצר תיקייה חדשה אחת" if new == 1
                                 else f"ייווצרו {new} תיקיות חדשות")  # fmt: skip
        blocked = self.looks[0].state not in USABLE  # the project folder comes first
        self.problem.setText("תיקיית המשימה אינה ניתנת ליצירה: יש לחזור לעריכה ולבחור תיקייה אחרת" if blocked else "")
        self.create_button.setEnabled(not blocked)


def review(parent: QWidget | None, project: str, items: list, looks: list, notice: str = "") -> Review:
    """Shows the preview and returns what the user decided (the UI tests replace this function)."""
    dialog = FoldersDialog(project, items, looks, parent, notice)
    result = dialog.exec()
    if result == CREATE:
        return Review("create", dialog.chosen())
    return Review("skip" if result == SKIP else "back", frozenset())
