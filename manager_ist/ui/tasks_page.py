"""TasksPage: the full task table with search, filters, column choice and the row actions (spec section 17)."""

from __future__ import annotations

import importlib

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget

from manager_ist.logic import TaskRow
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.app import COLORS, icon
from manager_ist.ui.filters import FilterPanel
from manager_ist.ui.task_table import COLUMNS, EMPTY_TEXT, FIRST_USE_TEXT, NOTHING_FOR_USER_TEXT, TaskTable
from manager_ist.ui.widgets import MENU_MARK, SearchBox


class _ColumnMenu(QMenu):
    """A menu whose checkable entries toggle without closing it, so several columns can be changed in one go."""

    def mouseReleaseEvent(self, event) -> None:
        action = self.actionAt(event.position().toPoint())
        if action is not None and action.isCheckable() and action.isEnabled():
            action.trigger()
        else:
            super().mouseReleaseEvent(event)


# the drop-down arrow is part of the button text (the style would draw its own at the wrong edge)
NO_MENU_ARROW_QSS = "QPushButton::menu-indicator { image: none; width: 0px; }"


def _count_text(shown: int, total: int) -> str:
    return f"{'משימה אחת' if shown == 1 else f'{shown} משימות'} מתוך {total}"


def _open_steps_text(count: int) -> str:
    return "שלב אחד שלא הושלם" if count == 1 else f"{count} שלבים שלא הושלמו"


class TasksPage(QWidget):
    """Search, filters and the table of tasks. Double click or Enter edits a task, the context menu (or the
    menu key) offers the other actions, Delete archives (the menu's "מחיקה..." deletes for good). The page redraws itself when the data or the shared
    filters change (when it is next shown, if it is hidden at that moment) and keeps the selected tasks
    selected."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self._stale = False  # something changed while the page was hidden: it is redrawn when it is shown
        self.search = SearchBox(placeholder="חיפוש משימות...")
        self.search.setMaximumWidth(420)
        self.add_button = QPushButton(icon("plus", COLORS["accent_text"]), f"הוספת משימה {MENU_MARK}")
        self.add_button.setObjectName("primary")
        self.add_button.setAccessibleName("הוספת משימה")
        self.add_button.setStyleSheet(NO_MENU_ARROW_QSS)
        self.done_button = QPushButton(icon("circle-check"), "סימון כהושלמה")
        self.cycle_button = QPushButton(icon("refresh"), "למחזור הבא")  # shown for one recurring task only
        self.cycle_button.setToolTip("מעביר את מועד היעד מחזור אחד קדימה, אחרי שאלה")
        self.archive_button = QPushButton(icon("archive"), "העברה לארכיון")
        self.archive_toggle = QCheckBox("הצג ארכיון")
        self.empty_archive_button = QPushButton(icon("trash"), "ריקון הארכיון...")  # shown with the archive only
        self.empty_archive_button.setObjectName("flat")
        self.columns_button = QPushButton(icon("columns"), f"עמודות {MENU_MARK}")
        self.columns_button.setStyleSheet(NO_MENU_ARROW_QSS)
        self.export_button = QPushButton(icon("file-export"), "ייצוא משימות מסוננות")
        self.filter_panel = FilterPanel(ctx)
        self.table = TaskTable()
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")

        self.columns_menu = _ColumnMenu(self)
        self._column_actions = {}
        for key, title, *_ in COLUMNS:
            action = self.columns_menu.addAction(title)
            action.setCheckable(True)
            action.toggled.connect(self._columns_chosen)
            self._column_actions[key] = action
        self.columns_button.setMenu(self.columns_menu)
        self.add_menu = QMenu(self)  # filled when it first opens: until then the Excel code is not loaded
        self.add_menu.aboutToShow.connect(self._fill_add_menu)
        self.add_button.setMenu(self.add_menu)
        self._apply_column_pref()
        ctx.prefs_changed.connect(self._apply_column_pref)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self.add_button)
        bar.addWidget(self.search, 1)
        bar.addStretch(1)
        bar.addWidget(self.empty_archive_button)
        bar.addWidget(self.archive_toggle)
        bar.addWidget(self.columns_button)
        bar.addWidget(self.export_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(12)
        layout.addLayout(bar)
        layout.addWidget(self.filter_panel)
        layout.addWidget(self.table, 1)
        footer = QHBoxLayout()  # what can be done with the selected tasks, and how many tasks there are
        footer.setSpacing(8)
        footer.addWidget(self.done_button)
        footer.addWidget(self.cycle_button)
        footer.addWidget(self.archive_button)
        footer.addStretch(1)
        footer.addWidget(self.count_label)
        layout.addLayout(footer)

        self.export_button.clicked.connect(self._export)
        self.done_button.clicked.connect(lambda: self.mark_done(self.table.selected_ids()))
        self.cycle_button.clicked.connect(lambda: self.next_cycle(self.table.selected_ids()[0]))
        self.archive_button.clicked.connect(self._archive_selected)
        self.empty_archive_button.clicked.connect(self.empty_archive)
        self.table.selection_changed.connect(self._update_selection_buttons)
        self.archive_toggle.toggled.connect(lambda _checked: self.refresh())
        self.columns_menu.aboutToShow.connect(self._update_column_actions)
        self.search.text_changed.connect(lambda text: ctx.filters.set(text=text))
        self.table.task_activated.connect(self.edit_task)
        self.table.context_requested.connect(self._show_menu)
        delete = QShortcut(QKeySequence.StandardKey.Delete, self.table)
        delete.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete.activated.connect(lambda: self.set_archived(self.table.selected_ids(), True))
        ctx.filters.changed.connect(self._filters_changed)
        ctx.data_changed.connect(self._data_changed)
        self.refresh()

    # ---- showing the tasks ------------------------------------------------------------------------------

    def _data_changed(self) -> None:
        """The data or the shared filters changed: a page nobody sees only notes it; it redraws when shown."""
        if self.isVisible():
            self.refresh()
        else:
            self._stale = True

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._stale:
            self.refresh()

    def refresh(self) -> None:
        """Shows the tasks that match the shared filters (the selected tasks stay selected)."""
        self._stale = False
        show_archived = self.archive_toggle.isChecked()
        rows = self.ctx.filtered(show_archived)
        self.table.set_rows(rows)
        total = sum(1 for r in self.ctx.tasks() if show_archived or not r.archived)
        self.empty_archive_button.setVisible(show_archived)
        self.empty_archive_button.setEnabled(any(r.archived for r in self.ctx.tasks()))
        self.count_label.setText(_count_text(len(rows), total))
        nothing_yet = NOTHING_FOR_USER_TEXT if self.ctx.user is not None else FIRST_USE_TEXT
        self.table.set_empty_text(EMPTY_TEXT if total else nothing_yet)
        self._update_selection_buttons()

    def _update_selection_buttons(self) -> None:
        """The buttons under the table act on the selected tasks (the context menu offers the same); "למחזור הבא"
        is shown when one recurring task is selected."""
        rows = self._rows(self.table.selected_ids())
        restoring = bool(rows) and all(r.archived for r in rows)
        self.done_button.setEnabled(any(r.is_open for r in rows))
        recurring = rows[0] if len(rows) == 1 and rows[0].recurring else None
        self.cycle_button.setVisible(recurring is not None)
        self.cycle_button.setEnabled(recurring is not None and recurring.is_open and not recurring.archived)
        self.archive_button.setEnabled(bool(rows))
        self.archive_button.setText("שחזור מארכיון" if restoring else "העברה לארכיון")
        self.archive_button.setIcon(icon("restore" if restoring else "archive"))

    def _archive_selected(self) -> None:
        ids = self.table.selected_ids()
        rows = self._rows(ids)
        self.set_archived(ids, not (bool(rows) and all(r.archived for r in rows)))

    def _filters_changed(self) -> None:
        """The shared filters changed (here, in the filter panel or in the header): mirror the search text."""
        text = self.ctx.filters.value.text
        if self.search.text() != text:
            self.search.setText(text)
        self._data_changed()

    def _fill_add_menu(self) -> None:
        """Gives the menu of the add button its actions (a new task, tasks from Excel, the Excel template)."""
        if self.add_menu.isEmpty():
            excel_ui = importlib.import_module("manager_ist.ui.excel_ui")
            excel_ui.add_task_menu(self.ctx, self, self.add_menu)

    # ---- columns ----------------------------------------------------------------------------------------

    def _update_column_actions(self) -> None:
        """Ticks the visible columns; the last visible column cannot be switched off."""
        visible = self.table.visible_columns()
        for key, action in self._column_actions.items():
            action.blockSignals(True)
            action.setChecked(key in visible)
            action.setEnabled(not (key in visible and len(visible) == 1))
            action.blockSignals(False)

    def _apply_column_pref(self) -> None:
        """Show the columns saved in the workspace (the settings page may have changed them)."""
        saved = [key for key in self.ctx.workspace.prefs.get("task_columns", []) if isinstance(key, str)]
        if saved and set(saved) != set(self.table.visible_columns()):
            self.table.set_visible_columns(saved)
        self._update_column_actions()

    def _columns_chosen(self) -> None:
        keys = [key for key, action in self._column_actions.items() if action.isChecked()]
        self.table.set_visible_columns(keys)
        self._update_column_actions()
        try:
            self.ctx.set_pref("task_columns", self.table.visible_columns())
        except UserError as error:
            widgets.error(self, str(error))

    # ---- actions on tasks -------------------------------------------------------------------------------

    def _rows(self, ids: list[int]) -> list[TaskRow]:
        by_id = {row.id: row for row in self.ctx.tasks()}
        return [by_id[i] for i in ids if i in by_id]

    def edit_task(self, task_id: int) -> None:
        self.ctx.edit_task(task_id, self)

    def _export(self) -> None:
        # imported when needed: the Excel code (openpyxl) is not loaded until the first export
        excel_ui = importlib.import_module("manager_ist.ui.excel_ui")
        excel_ui.export_tasks_dialog(self.ctx, self, filtered=True)

    def export_selected(self, ids: list[int]) -> None:
        excel_ui = importlib.import_module("manager_ist.ui.excel_ui")
        excel_ui.export_selected_dialog(self.ctx, self, self._rows(ids))

    def show_assignment_text(self, ids: list[int]) -> None:
        """Shows the message of "הכנת הודעה להעתקה..." with the tasks, ready to copy (nothing is sent or opened)."""
        from manager_ist.ui import assignment_dialog  # imported when needed; written as an import so the build finds the module
        assignment_dialog.show_tasks_text(self.ctx, self, self._rows(ids))

    def next_cycle(self, task_id: int) -> None:
        """"למחזור הבא": asks, then moves the due date of the recurring task one cycle on."""
        self.ctx.next_cycle(task_id, self)

    def mark_done(self, ids: list[int]) -> None:
        """Marks the open tasks among `ids` as completed; asks once what to do with unfinished steps."""
        rows = [r for r in self._rows(ids) if r.is_open]
        if not rows:
            return
        unfinished = [r for r in rows if r.steps_done < r.steps_total]
        finish_steps = False
        if unfinished:
            if len(rows) == 1:
                intro = f"במשימה יש {_open_steps_text(unfinished[0].steps_total - unfinished[0].steps_done)}."
            else:
                intro = f"ב־{len(unfinished)} מהמשימות שנבחרו יש שלבים שלא הושלמו."
            question = f"{intro}\nלהשלים גם את כל השלבים?"
            answer = widgets.choose(self, question, ["השלם הכול", "השאר את השלבים", "ביטול"])
            if answer not in (0, 1):
                return
            finish_steps = answer == 0
        repo = self.ctx.repo
        try:
            with repo.transaction():  # all or nothing
                for row in rows:
                    if finish_steps and row.steps_done < row.steps_total:
                        for step in repo.get_task(row.id)["steps"]:
                            repo.set_step_done(step["id"], True, self.ctx.today())
                    repo.set_task_done(row.id)
        except UserError as error:
            widgets.error(self, str(error))

    def set_archived(self, ids: list[int], archive: bool) -> None:
        """Moves the tasks among `ids` to the archive (or back) after a confirmation."""
        rows = [r for r in self._rows(ids) if r.archived != archive]
        if not rows:
            return
        if len(rows) == 1:
            what = f'את המשימה "{rows[0].title[:60]}"'
        else:
            what = f"{len(rows)} משימות"
        if archive:
            question = f"להעביר {what} לארכיון?\nהמשימות יוסתרו מהרשימות ומהסיכומים, ואפשר לשחזר אותן בכל עת."
        else:
            question = f"לשחזר {what} מהארכיון?"
        if not widgets.ask(self, question, yes="העברה לארכיון" if archive else "שחזור", no="ביטול"):
            return
        repo = self.ctx.repo
        try:
            with repo.transaction():
                for row in rows:
                    repo.set_task_archived(row.id, archive)
        except UserError as error:
            widgets.error(self, str(error))

    def delete(self, ids: list[int], whole_archive: bool = False) -> None:
        """Deletes the tasks among `ids` for good (archived or not), after a confirmation that says it cannot be
        undone. Only the tasks, their steps and their updates go: the files and folders they point to are never touched."""
        rows = self._rows(ids)
        if not rows:
            return
        if whole_archive:
            what = f"את כל המשימות שבארכיון ({len(rows)})"
        elif len(rows) == 1:
            what = f'את המשימה "{rows[0].title[:60]}"'
        else:
            what = f"{len(rows)} משימות"
        question = (
            f"למחוק לצמיתות {what}?\n"
            "המחיקה כוללת את השלבים, את העדכונים ואת מיקומי המסמכים של המשימות, ואי אפשר לבטל אותה.\n"
            "קבצים ותיקיות בדיסק לא יימחקו. אם צריך עותק, אפשר לייצא את המשימות ל־Excel לפני כן."
        )
        if not all(r.archived for r in rows):
            question += "\nאפשר להעביר לארכיון במקום למחוק: מהארכיון אפשר לשחזר."
        if not widgets.ask(self, question, yes="מחיקה לצמיתות", no="ביטול"):
            return
        try:
            self.ctx.repo.delete_tasks([r.id for r in rows])
        except UserError as error:
            widgets.error(self, str(error))

    def empty_archive(self) -> None:
        """Deletes every archived task for good (also the ones the filters hide), after a confirmation."""
        self.delete([r.id for r in self.ctx.tasks() if r.archived], whole_archive=True)

    def open_folder(self, task_id: int) -> None:
        """Opens the task's linked folder in Explorer (checked in a worker thread, never here)."""
        for row in self._rows([task_id]):
            if row.folder.strip():
                widgets.open_folder_in_explorer(self, row.folder.strip())

    # ---- context menu -----------------------------------------------------------------------------------

    def _show_menu(self, task_id: int, pos) -> None:
        ids = self.table.selected_ids()
        if task_id not in ids:
            self.table.select_id(task_id)
            ids = [task_id]
        menu = self._build_menu(ids)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(pos)

    def _build_menu(self, ids: list[int]) -> QMenu:
        """The context menu for these tasks (what is not possible for them is disabled)."""
        rows = self._rows(ids)
        single = len(rows) == 1
        all_archived = bool(rows) and all(r.archived for r in rows)
        menu = QMenu(self)
        edit = menu.addAction(icon("pencil"), "עריכה")
        edit.setEnabled(single)
        edit.triggered.connect(lambda: self.edit_task(ids[0]))
        done = menu.addAction(icon("circle-check"), "סימון כהושלמה")
        done.setEnabled(any(r.is_open for r in rows))
        done.triggered.connect(lambda: self.mark_done(ids))
        if single and rows[0].recurring:
            cycle = menu.addAction(icon("refresh"), "למחזור הבא")
            cycle.setEnabled(rows[0].is_open and not rows[0].archived)
            cycle.triggered.connect(lambda: self.next_cycle(ids[0]))
        if all_archived:
            archive = menu.addAction(icon("restore"), "שחזור מארכיון")
        else:
            archive = menu.addAction(icon("archive"), "העברה לארכיון")
        archive.triggered.connect(lambda: self.set_archived(ids, not all_archived))
        delete = menu.addAction(icon("trash"), "מחיקה...")
        delete.triggered.connect(lambda: self.delete(ids))
        is_project = single and rows[0].type_id in self.ctx.repo.project_type_ids()
        open_text = widgets.PROJECT_FOLDER_TEXT if is_project else "פתיחת התיקייה המשויכת"
        folder = menu.addAction(icon("folder-open"), open_text)
        folder.setEnabled(single and bool(rows[0].folder.strip()))
        folder.triggered.connect(lambda: self.open_folder(ids[0]))
        export = menu.addAction(icon("file-export"), "ייצוא ל־Excel...")
        export.triggered.connect(lambda: self.export_selected(ids))
        assignment = menu.addAction(icon("copy"), "הכנת הודעה להעתקה...")
        assignment.setEnabled(bool(rows))
        assignment.triggered.connect(lambda: self.show_assignment_text(ids))
        return menu
