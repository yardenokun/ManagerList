"""A message to copy, for handing a task to whoever will do it: "הכנת הודעה להעתקה..." of the tasks page and the
button of the "today" window.

The program sends nothing, writes no file and starts no other program: it builds a short plain-text message
(`manager_ist/assignment_text.py`) and shows it in a read-only box with a button that copies it to the clipboard.
The user pastes it himself wherever he needs it (chat, a mail program, anywhere). Building the text is pure, fast
string work on data already in memory, so it runs on the GUI thread: no worker thread, no file, nothing to wait for.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from manager_ist import assignment_text
from manager_ist.logic import TaskRow
from manager_ist.ui.context import AppContext
from manager_ist.ui.widgets import fit_to_screen

TITLE = "הודעה להעתקה"
COPY_TEXT = "העתקה ללוח"
COPIED_TEXT = "הועתק"
CLOSE_TEXT = "סגירה"


class _TextDialog(QDialog):
    """A read-only box with `text`, right-aligned, and the buttons "העתקה ללוח" and "סגירה". Nothing here reads or
    writes a file; `text` only ever goes to the Qt clipboard."""

    def __init__(self, parent, text: str) -> None:
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)  # DESIGN section 7
        self.setWindowTitle(TITLE)
        self._text = text
        box = QPlainTextEdit(text)
        box.setReadOnly(True)
        box.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        option = box.document().defaultTextOption()
        option.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute)  # starts at the right edge
        box.document().setDefaultTextOption(option)
        box.setAccessibleName(TITLE)
        self.copy_button = QPushButton(COPY_TEXT)
        self.copy_button.setObjectName("primary")
        self.copy_button.setAutoDefault(False)
        self.copy_button.clicked.connect(self._copy)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.button(QDialogButtonBox.StandardButton.Close).setText(CLOSE_TEXT)
        close.rejected.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(close)
        buttons.addStretch(1)
        buttons.addWidget(self.copy_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(box, 1)
        layout.addLayout(buttons)
        self.resize(520, 420)
        fit_to_screen(self)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self._text)
        self.copy_button.setText(COPIED_TEXT)


def show_tasks_text(ctx: AppContext, parent, rows: list[TaskRow]) -> None:
    """Shows the message of "הכנת הודעה להעתקה..." for these tasks (archived ones too): the title, steps, issuer
    and due date of each, ready to copy. Nothing happens for an empty selection."""
    if not rows:
        return
    steps = {row.id: ctx.repo.get_task(row.id)["steps"] for row in rows}
    _TextDialog(parent, assignment_text.tasks_text(rows, steps)).exec()


def show_today_text(ctx: AppContext, parent, due: list[TaskRow], fillers: list[TaskRow], day) -> None:
    """Shows the message of the "today" window's "הכנת הודעה להעתקה": the tasks due today or overdue, then the
    other important ones. Nothing happens when the window has no task to show."""
    rows = [*due, *fillers]
    if not rows:
        return
    steps = {row.id: ctx.repo.get_task(row.id)["steps"] for row in rows}
    _TextDialog(parent, assignment_text.today_text(due, fillers, steps, day)).exec()
