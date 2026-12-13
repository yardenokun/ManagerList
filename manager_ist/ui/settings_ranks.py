"""The settings section "דרגות נותני משימה": the rank of each person who may give tasks.

A table of the active people with a small box "דרגה" in each row. 1 is the most senior rank; the same number may
be given to several people; an empty box means no rank (the person comes after everyone who has one). Every edit
is saved at once, like in the other sections; one the repository refuses is shown in red and the box shows the
stored rank again.
"""

from __future__ import annotations

from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import QAbstractItemView, QLineEdit, QVBoxLayout, QWidget

from manager_ist.repo import MAX_RANK
from manager_ist.ui.settings_lists import ErrorLine, caption, make_cell, make_table

RANK_WIDTH = 120
NO_PEOPLE = "אין עדיין אנשים. אפשר להוסיף אותם בסעיף אנשים."
RULE_ON = (
    "הדרגה משפיעה על סדר הרשימה הדחופה, אחרי העדיפות, ועל סדר המשימות בדוח האישי כשהמועד והעדיפות שווים."
)
RULE_OFF = (
    'הכלל "דרגת נותן המשימה" אינו מסומן בסעיף כללי דחיפות, ולכן הדרגה עדיין אינה משפיעה על הרשימה הדחופה. '
    "היא משפיעה על סדר המשימות בדוח האישי."
)


class RanksSection(QWidget):
    """The people with a rank box each. Rebuilt only when the list of people changes, so that a user who tabs
    from box to box keeps the focus while every save refreshes the page."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.repo = ctx.repo
        self.error = ErrorLine()
        self.table = make_table(["שם", "דרגה"], fixed={1: RANK_WIDTH})
        self.table.setAccessibleName("דרגות נותני משימה")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.boxes: dict[int, QLineEdit] = {}  # person id -> the rank box of his row
        self.note = caption("")
        self._shown: list[tuple[int, str]] = []  # (id, name) of the rows of the table
        self._ranks: dict[int, int | None] = {}  # person id -> the rank that is stored
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.note)
        layout.addWidget(self.error)
        self.reload()

    def _make_box(self, person_id: int, name: str) -> QLineEdit:
        box = QLineEdit()
        box.setAccessibleName(f"דרגה של {name}")
        box.setPlaceholderText("ללא")
        box.setAlignment(Qt.AlignmentFlag.AlignCenter)  # digits: the edge is set by hand (DESIGN section 7)
        box.setMaxLength(len(str(MAX_RANK)))
        box.setValidator(QRegularExpressionValidator(QRegularExpression("[0-9]*"), box))
        box.editingFinished.connect(lambda: self._edited(person_id, box))
        return box

    def reload(self) -> None:
        """Shows the stored ranks; the rows are made again only when the people are not the same."""
        people = self.repo.list_people()
        shown = [(p["id"], p["name"]) for p in people]
        if shown != self._shown:
            self._shown = shown
            self.boxes.clear()
            self.table.setRowCount(len(people))
            for row, (person_id, name) in enumerate(shown):
                self.table.setItem(row, 0, make_cell(name))
                self.boxes[person_id] = self._make_box(person_id, name)
                self.table.setCellWidget(row, 1, self.boxes[person_id])
        self._ranks = {p["id"]: p["issuer_rank"] for p in people}
        for person_id, rank in self._ranks.items():
            box, text = self.boxes[person_id], "" if rank is None else str(rank)
            if box.text() != text:
                box.setText(text)
        if not people:
            self.note.setText(NO_PEOPLE)
        else:
            self.note.setText(RULE_ON if "issuer_rank" in self.repo.urgency_rules() else RULE_OFF)

    def _edited(self, person_id: int, box: QLineEdit) -> None:
        """The box lost the focus or got Enter: saves the rank when it is not the stored one (leaving a box
        alone changes nothing, and the repository refuses 0). A box of a row that was made again is ignored."""
        if self.boxes.get(person_id) is not box:
            return
        rank = int(box.text()) if box.text() else None
        with self.error.guard(undo=self.reload):
            if rank == self._ranks.get(person_id):
                self.reload()  # the text "007" is shown as "7"
            else:
                self.repo.set_issuer_rank(person_id, rank)
