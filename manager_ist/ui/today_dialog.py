"""TodayDialog: the window "משימות להיום", which opens once a day when a workspace is opened.

A plain table: first the open tasks that are due today or earlier (also by a step), then, when they are fewer than
`today.MINIMUM`, the most urgent others, set apart by a line of their own and drawn muted. The window does not block
the program: the user can work in the main window while it is open. What it lists comes from `today.today_tasks`; a
double click on a task opens it for editing.

Below the table: a tick box that switches the window off (it is kept in the workspace preferences), "אני" (whose
tasks are listed; hidden when a user is logged in, who is "me"), the button "הכנת הודעה להעתקה" and "סגירה". The
same switch and the same "אני" are in the settings (`settings_today.py`), which can also open the window on demand;
both places follow the preferences, so they never disagree.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from manager_ist import logic, today
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.app import COLORS, DEADLINE_COLORS, icon
from manager_ist.ui.context import AppContext
from manager_ist.ui.settings_lists import caption, labelled, make_cell, make_table

NAME = "todayWindow"  # its object name: the main window finds it to close it with the workspace
TITLE = "משימות להיום"
HEADERS = ["שם המשימה", "סטטוס", logic.DUE_LABEL, "אחראי משימה", "מועד השלב הבא"]
FIXED = {1: 120, 2: 140, 3: 130, 4: 130}  # the name of the task takes the rest
SWITCH_TEXT = "להציג חלון זה בכל פתיחה של סביבת העבודה"
OTHERS_TEXT = "משימות חשובות נוספות"
NO_ONE = "ללא"
ME_LABEL = "אני:"
COPY_TEXT = "הכנת הודעה להעתקה"
NOTHING = "אין משימות להצגה"


def open_once_a_day(ctx: AppContext, parent: QWidget | None = None) -> TodayDialog | None:
    """Opens the window when it is switched on, has not opened today yet and has something to show; writes down that
    it opened today. Returns it, or None when it did not open. The window does not block: `show`, not `exec`."""
    day = ctx.today()
    if not today.should_show_now(ctx.workspace.prefs, day):
        return None
    window = TodayDialog(ctx, parent)
    if not (window.due or window.fillers):
        window.deleteLater()  # nothing to remind of: it does not open, and today is not used up
        return None
    try:
        ctx.set_pref(today.PREF_LAST_SHOWN, day.isoformat())
    except UserError:
        pass  # workspace.json cannot be written: the window opens anyway, and may open again at the next opening
    window.show()
    return window


def open_now(ctx: AppContext, parent: QWidget | None = None) -> TodayDialog:
    """Opens the window on request: even when it is switched off, has already opened today or has nothing to show,
    and without writing down that it opened. A window that is already open only comes to the front."""
    for window in QApplication.topLevelWidgets():
        if isinstance(window, TodayDialog) and window.ctx is ctx:
            window.reload()
            window.raise_()
            window.activateWindow()
            return window
    window = TodayDialog(ctx, parent)
    window.show()
    return window


def me_person_id(ctx: AppContext) -> int | None:
    """The person whose tasks are listed: the logged-in user, else the one chosen in the settings (saved in the
    workspace). A saved person who is no longer among the active people is no one: everybody's tasks show."""
    if ctx.me_person_id() is not None:
        return ctx.me_person_id()
    saved = today.me_id(ctx.workspace.prefs)
    return saved if saved in {person["id"] for person in ctx.repo.list_people()} else None


class TodayDialog(QDialog):
    """The tasks of today (`due`), then the most urgent others (`fillers`); see the module docstring."""

    def __init__(self, ctx: AppContext, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.due: list[logic.TaskRow] = []
        self.fillers: list[logic.TaskRow] = []
        self.setObjectName(NAME)
        self.setWindowTitle(TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)  # a closed window stops listening to the data
        self.setWindowFlags(  # minimize, maximize and close buttons, freely resizable (DESIGN section 7)
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setMinimumSize(800, 440)
        self.resize(980, 560)

        day = ctx.today()
        self.heading = QLabel(f"{TITLE} · יום {logic.weekday_name(day)}, {logic.fmt_date(day)}")
        self.heading.setObjectName("heading")
        self.status = caption("")
        self.table = make_table(HEADERS, fixed=FIXED)
        self.table.setAccessibleName(TITLE)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemActivated.connect(self._open)  # a double click or Enter

        prefs = ctx.workspace.prefs
        self.switch_box = QCheckBox(SWITCH_TEXT)
        self.switch_box.setChecked(bool(prefs.get(today.PREF_ENABLED, True)))
        self.switch_box.toggled.connect(self._switched)
        self.me_combo = QComboBox()
        self.me_combo.setAccessibleName(ME_LABEL)
        self.me_combo.setMinimumWidth(180)
        self.me_combo.addItem(NO_ONE, None)
        for person in ctx.repo.list_people():
            self.me_combo.addItem(person["name"], person["id"])
        self.me_combo.setCurrentIndex(max(0, self.me_combo.findData(self._me())))
        self.me_combo.currentIndexChanged.connect(self._me_chosen)
        self.me_label = labelled(ME_LABEL, self.me_combo)
        for widget in (self.me_label, self.me_combo):
            widget.setVisible(ctx.me_person_id() is None)  # a logged-in user is "me"
        self.copy_button = QPushButton(icon("copy"), COPY_TEXT)
        self.copy_button.clicked.connect(self._show_assignment_text)
        self.close_button = QPushButton("סגירה")
        self.close_button.clicked.connect(self.close)

        options = QHBoxLayout()
        options.addWidget(self.switch_box)
        options.addStretch(1)
        options.addWidget(self.me_label)
        options.addWidget(self.me_combo)
        buttons = QHBoxLayout()
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self.heading)
        layout.addWidget(self.status)
        layout.addWidget(self.table, 1)
        layout.addLayout(options)
        layout.addLayout(buttons)
        self.reload()
        ctx.data_changed.connect(self.reload)
        ctx.prefs_changed.connect(self._prefs_changed)  # the settings can switch it and choose "me" too
        widgets.fit_to_screen(self)

    # ------------------------------------------------------------------------------------------ what it lists

    def _me(self) -> int | None:
        return me_person_id(self.ctx)

    def _prefs_changed(self) -> None:
        """The switch or "me" was changed elsewhere (the settings): shows the same here, without saving again."""
        for widget in (self.switch_box, self.me_combo):
            widget.blockSignals(True)
        self.switch_box.setChecked(bool(self.ctx.workspace.prefs.get(today.PREF_ENABLED, True)))
        self.me_combo.setCurrentIndex(max(0, self.me_combo.findData(self._me())))
        for widget in (self.switch_box, self.me_combo):
            widget.blockSignals(False)
        self.reload()

    def reload(self) -> None:
        """Lists the tasks again (the data changed, or "me" did)."""
        ctx = self.ctx
        me = self._me()
        self.due, self.fillers = today.today_tasks(
            ctx.tasks(), ctx.today(), ctx.repo.task_participants(), me, rules=ctx.repo.urgency_rules()
        )
        self.table.clearSpans()
        self.table.setRowCount(len(self.due) + (len(self.fillers) + 1 if self.fillers else 0))
        for line, row in enumerate(self.due):
            self._fill_row(line, row, muted=False)
        if self.fillers:
            line = len(self.due)
            separator = make_cell(OTHERS_TEXT)
            separator.setFlags(Qt.ItemFlag.ItemIsEnabled)  # not a task: it cannot be selected or opened
            font = QFont(separator.font())
            font.setBold(True)
            separator.setFont(font)
            separator.setForeground(QBrush(QColor(COLORS["muted"])))
            self.table.setItem(line, 0, separator)
            self.table.setSpan(line, 0, 1, len(HEADERS))
            for offset, row in enumerate(self.fillers, start=1):
                self._fill_row(line + offset, row, muted=True)
        self.copy_button.setEnabled(bool(self.due or self.fillers))
        owner = next((p["name"] for p in ctx.repo.list_people() if p["id"] == me), "")
        whose = f" של {owner}" if owner else ""
        self.status.setText(f"משימות{whose} שהגיע מועד היעד שלהן: {len(self.due)}" if self.due else NOTHING)

    def _fill_row(self, line: int, row: logic.TaskRow, muted: bool) -> None:
        step_due = logic.parse_date(row.next_step_due)
        reason = step_due is not None and step_due <= self.ctx.today()  # the task is here because of a step
        texts = (
            widgets.one_line(row.title), widgets.one_line(row.status_name), logic.fmt_date(row.current_due),
            widgets.one_line(row.responsible_name), logic.fmt_date(row.next_step_due) if reason else "",
        )  # fmt: skip
        for column, text in enumerate(texts):
            cell = make_cell(text, muted=muted)
            cell.setToolTip(text)
            if column == 2 and not muted:
                cell.setForeground(QBrush(QColor(DEADLINE_COLORS[row.deadline][1])))  # overdue shows in red
                cell.setToolTip(row.deadline_label)
            self.table.setItem(line, column, cell)
        self.table.item(line, 0).setData(Qt.ItemDataRole.UserRole, row.id)

    # ------------------------------------------------------------------------------------------ what it does

    def _open(self, item: QTableWidgetItem) -> None:
        """Opens the task of the row for editing."""
        task_id = self.table.item(item.row(), 0).data(Qt.ItemDataRole.UserRole)
        if task_id is not None:
            self.ctx.edit_task(task_id, self)

    def _switched(self, checked: bool) -> None:
        self._save(today.PREF_ENABLED, checked)

    def _me_chosen(self) -> None:
        self._save(today.PREF_ME, self.me_combo.currentData())  # the preference signal lists the tasks again

    def _save(self, key: str, value) -> None:
        try:
            self.ctx.set_pref(key, value)
        except UserError as error:
            widgets.error(self, str(error))

    def _show_assignment_text(self) -> None:
        """Shows the message of "הכנת הודעה להעתקה" with the tasks of the window, ready to copy."""
        from manager_ist.ui import assignment_dialog  # imported when needed; written as an import so the build finds the module

        assignment_dialog.show_today_text(self.ctx, self, self.due, self.fillers, self.ctx.today())
