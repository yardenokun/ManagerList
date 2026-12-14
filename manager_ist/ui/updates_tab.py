"""UpdatesTab: the updates of a task, a dated journal in the task form (the tab "עדכונים").

An update is a line of free text with a day that belongs to the task as a whole or to one of its steps ("הנתונים
הגיעו", "ממתין לאישור"). It is not the status of the task (that is a fixed list). The owner wants one list ordered by
date and the same updates grouped by step, so that steps that run in parallel can be compared at a glance: two views
of the same updates (`Repo.task_updates`), "לפי תאריך" (a table, the newest day first) and "לפי שלב" (the whole task,
then every step of the form in order, also a step with no update, then the steps that were removed), and "הצג" narrows
both to the whole task or to one step.

The updates are a journal and not a field of the form: every addition, edit and deletion is written at once, whatever
the dialog's save or cancel does later (the add button's tip says so). A task that is not saved yet has no updates, so
adding is switched off until it is saved (a line says so). The steps to choose from are the steps the form has now
(`set_steps`); one that is not stored yet has no id and cannot hold an update. The update of a step that was removed
keeps its old title: "<title> (שלב שהוסר)", and stays with it (the repository does not move an update back to the whole
task). Text that was typed in the box and not added yet is not an update: the form asks `has_pending` before it closes
and `add_pending` before it saves, so that nothing typed is lost.

Only the open view is filled (the other one when it is chosen), and a refill keeps the current row and the scroll
position (a new update becomes the current row and is shown). A row is edited by a double click or Enter, and the menu
of the right mouse button (or the menu key) has "עריכה..." and "מחיקה..."; Delete deletes, after a question.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSize, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from manager_ist import logic
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.app import COLORS, icon
from manager_ist.ui.settings_lists import START, ErrorLine, caption, labelled, make_cell, make_table
from manager_ist.ui.widgets import NullableDateEdit

WHOLE_TASK = "המשימה כולה"
REMOVED = " (שלב שהוסר)"
SAVED_AT_ONCE = "עדכונים נשמרים מיד, גם אם תבטל את שינויי הטופס"
SAVE_FIRST = "אפשר להוסיף עדכונים אחרי שמירת המשימה"
NOT_SAVED_TIP = "יופיע כאן אחרי שמירת המשימה"
PLACEHOLDER = "מה המצב? (למשל: הנתונים הגיעו, ממתין לאישור)"
NO_DAY = "יש לבחור תאריך לעדכון"
SHOW_ALL = "הכל"
ALL = "all"  # the filter that shows every update (the other filters are what `_key` gives)
NOT_STORED = -1  # the data of a step of the form that has no id yet
ID = Qt.ItemDataRole.UserRole  # what a row carries: the id of its update
LAST_TEXT = 80  # how much of an update the question before deleting it quotes
ROW_PADDING = 6  # the room a row of the tree has above and below its text
GROUP_HEIGHT = 26  # the height of the title of a group of the tree


def _count_text(count: int) -> str:
    return "אין עדכונים" if not count else "עדכון אחד" if count == 1 else f"{count} עדכונים"


def _key(update: dict):
    """What groups the updates and what the filter chooses: None (the whole task), the id of its step, or for the update
    of a removed step its heading (such a step has no id any more)."""
    if update["step_removed"]:
        return f"{update['step']}{REMOVED}"
    return update["step_id"]


class _WrapDelegate(QStyledItemDelegate):
    """A tree does not wrap the text of its rows: this makes a row as tall as its text wrapped to the width of its
    column, with some room above and below. The tab lays the tree out again when its width changes."""

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        shown = QStyleOptionViewItem(option)
        self.initStyleOption(shown, index)
        shown.features |= QStyleOptionViewItem.ViewItemFeature.WrapText
        shown.rect.setWidth(shown.widget.columnWidth(index.column()))
        shown.rect.setHeight(1)  # an empty rectangle would not limit the width
        size = shown.widget.style().sizeFromContents(QStyle.ContentsType.CT_ItemViewItem, shown, QSize(), shown.widget)
        return QSize(size.width(), size.height() + ROW_PADDING)


class _EditDialog(QDialog):
    """The small form of "עריכה...": the day, what the update belongs to, and its text. OK needs both a day and a text."""

    def __init__(self, tab: UpdatesTab, update: dict):
        super().__init__(tab)
        self.setWindowTitle("עריכת עדכון")
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setMinimumWidth(440)
        self.day_edit = NullableDateEdit()
        self.day_edit.setAccessibleName("תאריך העדכון")
        self.day_edit.set_date_iso(update["day"])
        self.step_combo = QComboBox()
        self.step_combo.setAccessibleName("שייך ל")
        tab.fill_choices(self.step_combo, update)
        self.text_edit = QPlainTextEdit(update["text"])
        self.text_edit.setAccessibleName("העדכון")
        self.text_edit.setTabChangesFocus(True)
        self.text_edit.setMinimumHeight(80)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText("אישור")
        self.ok_button.setObjectName("primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("ביטול")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        grid = QGridLayout(self)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        for row, (text, field) in enumerate(
            (("תאריך", self.day_edit), ("שייך ל", self.step_combo), ("העדכון", self.text_edit))
        ):
            top = field is self.text_edit  # the label of a multi-line box sits at its top
            grid.addWidget(labelled(text, field), row, 0, Qt.AlignmentFlag.AlignTop if top else Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(field, row, 1)
        grid.addWidget(buttons, 3, 0, 1, 2)
        self.day_edit.changed.connect(self._check)
        self.text_edit.textChanged.connect(self._check)
        self._check()

    def _check(self) -> None:
        self.ok_button.setEnabled(bool(self.text_edit.toPlainText().strip()) and self.day_edit.date_iso() is not None)


class UpdatesTab(QWidget):
    """The updates of one task; see the module docstring. `load` says which task, `set_steps` which steps it has now."""

    counted = Signal(int)  # how many updates the task has (after loading and after every change)

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx, self.repo = ctx, ctx.repo
        self.task_id: int | None = None
        self.steps: list[dict] = []  # the steps of the form (kind "step"): "title" and, once stored, "id"
        self._titles: dict[int, str] = {}  # the title the form gives each stored step (a rename not saved yet shows)
        self._updates: list[dict] = []
        self._rows: dict[int, object] = {}  # the row of each update in the open view: a table item or a tree item

        self.step_combo = QComboBox()
        self.step_combo.setAccessibleName("שייך ל")
        self.step_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.step_combo.setMinimumContentsLength(8)
        self.day_edit = NullableDateEdit()
        self.day_edit.setAccessibleName("תאריך העדכון")
        self.text = QLineEdit()
        self.text.setAccessibleName("העדכון")
        self.text.setPlaceholderText(PLACEHOLDER)
        self.text.returnPressed.connect(self.add)
        self.add_button = QPushButton(icon("plus", COLORS["accent_text"]), "הוספה")
        self.add_button.setObjectName("primary")
        self.add_button.clicked.connect(lambda _checked=False: self.add())
        self.note = caption("")
        self.error = ErrorLine()

        self.by_date_button, self.by_step_button = QToolButton(), QToolButton()
        views = QButtonGroup(self)
        for button, text in ((self.by_date_button, "לפי תאריך"), (self.by_step_button, "לפי שלב")):
            button.setText(text)
            button.setCheckable(True)
            button.setStyleSheet("padding: 2px 12px;")
            views.addButton(button)
        self.by_date_button.setChecked(True)
        self.by_step_button.toggled.connect(self._show_view)
        self.filter_combo = QComboBox()
        self.filter_combo.setAccessibleName("הצג")
        self.filter_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.filter_combo.setMinimumContentsLength(8)
        self.filter_combo.currentIndexChanged.connect(self._fill)
        self.count_label = caption("")
        self.count_label.setWordWrap(False)

        self.table = make_table(["תאריך", "שייך ל", "העדכון"], fixed={0: 100, 1: 150})
        self.table.setAccessibleName("עדכונים לפי תאריך")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(True)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tree = QTreeWidget()
        self.tree.setAccessibleName("עדכונים לפי שלב")
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setWordWrap(True)
        self.tree.setIndentation(16)
        self.tree.setColumnWidth(0, 120)
        self.tree.setItemDelegateForColumn(1, _WrapDelegate(self.tree))
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.header().sectionResized.connect(lambda *_: self.tree.scheduleDelayedItemsLayout())
        self.pages = QStackedWidget()
        self.pages.addWidget(self.table)
        self.pages.addWidget(self.tree)
        self.table.itemActivated.connect(self._activated)  # a double click or Enter
        self.tree.itemActivated.connect(lambda item, _column: self._activated(item))
        self._views = {self.table: self.table, self.table.viewport(): self.table,
                       self.tree: self.tree, self.tree.viewport(): self.tree}  # fmt: skip
        for watched in self._views:  # the menu of the right mouse button and Delete
            watched.installEventFilter(self)

        where = QHBoxLayout()  # what the update is about and its day; below it the text has the whole width
        where.addWidget(labelled("שייך ל", self.step_combo))
        where.addWidget(self.step_combo, 1)
        where.addWidget(labelled("תאריך", self.day_edit))
        where.addWidget(self.day_edit, 1)
        writing = QHBoxLayout()
        writing.addWidget(self.text, 1)
        writing.addWidget(self.add_button)
        viewing = QHBoxLayout()
        viewing.addWidget(self.by_date_button)
        viewing.addWidget(self.by_step_button)
        viewing.addWidget(labelled("הצג", self.filter_combo))
        viewing.addWidget(self.filter_combo, 1)
        viewing.addStretch(1)
        viewing.addWidget(self.count_label)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)  # the list needs every line the form leaves it
        layout.setSpacing(6)
        layout.addLayout(where)
        layout.addLayout(writing)
        layout.addWidget(self.note)
        layout.addWidget(self.error)
        layout.addLayout(viewing)
        layout.addWidget(self.pages, 1)
        self.set_steps([])
        self.load(None)

    # ------------------------------------------------------------------------------------------------ what it shows

    def load(self, task_id: int | None) -> None:
        """Shows the updates of this task (None: a task that is not saved yet, which has none and takes none)."""
        self.task_id = task_id
        self.error.hide()
        self.text.clear()
        self.day_edit.set_date_iso(self.ctx.today().isoformat())
        for widget in (self.step_combo, self.day_edit, self.text, self.add_button):
            widget.setEnabled(task_id is not None)
        for widget in (self.text, self.add_button):
            widget.setToolTip("" if task_id is None else SAVED_AT_ONCE)
        self.note.setText(SAVE_FIRST)  # the line is only for a task that is not saved yet: no room is wasted otherwise
        self.note.setVisible(task_id is None)
        self._reload()

    def set_steps(self, steps: list[dict]) -> None:
        """The steps the form has now, as `StepsEditor.steps()` gives them (a folder is not a step): what "שייך ל" offers
        and what the groups are. The choice in "שייך ל" and in "הצג" stays when it is still there."""
        self.steps = [step for step in steps if step["kind"] == "step"]
        self._titles = {step["id"]: step["title"] for step in self.steps if "id" in step}
        chosen = self.step_combo.currentData()
        self.fill_choices(self.step_combo)
        self.step_combo.setCurrentIndex(max(self.step_combo.findData(chosen), 0))
        self._fill_filter()
        self._fill()

    def select_step(self, step_id: int | None) -> None:
        """Presets "שייך ל" to this stored step (None: the whole task); a step the form does not have changes nothing."""
        index = self.step_combo.findData(step_id)
        if index >= 0 and self.step_combo.model().item(index).isEnabled():
            self.step_combo.setCurrentIndex(index)

    def focus_chain(self) -> list[QWidget]:
        """The widgets in the order Tab visits them."""
        return [self.step_combo, self.day_edit, self.text, self.add_button, self.by_date_button,
                self.by_step_button, self.filter_combo, self.table, self.tree]  # fmt: skip

    def fill_choices(self, combo: QComboBox, update: dict | None = None) -> None:
        """The choices of "שייך ל": the whole task, then the steps of the form (a step that is not stored yet is greyed:
        it cannot hold an update before the task is saved). For the update being edited its own step is chosen; when the
        form has dropped that step (not saved yet) it is offered too, and for the update of a removed step that step takes
        the place of the whole task (it cannot go back to it)."""
        combo.clear()
        removed = update is not None and update["step_removed"]
        combo.addItem(self._where(update) if removed else WHOLE_TASK, None)
        for step in self.steps:
            combo.addItem(step["title"], step.get("id", NOT_STORED))
            if "id" not in step:
                combo.model().item(combo.count() - 1).setEnabled(False)
                combo.setItemData(combo.count() - 1, NOT_SAVED_TIP, Qt.ItemDataRole.ToolTipRole)
        if update is not None and update["step_id"] is not None and update["step_id"] not in self._titles:
            combo.addItem(update["step"], update["step_id"])
            combo.setCurrentIndex(combo.count() - 1)
        elif update is not None:
            combo.setCurrentIndex(max(combo.findData(update["step_id"]), 0))
        combo.view().setMinimumWidth(combo.view().sizeHintForColumn(0) + 32)  # the list may be wider than the box

    def _where(self, update: dict) -> str:
        """What the update belongs to, as the table says it."""
        if update["step_id"] is None and not update["step_removed"]:
            return WHOLE_TASK
        return self._titles.get(update["step_id"], update["step"]) + (REMOVED if update["step_removed"] else "")

    def _groups(self) -> list[tuple[object, str]]:
        """(`_key`, title) of every group of "לפי שלב": the whole task, the steps of the form in order, then the other
        steps the updates name (removed ones)."""
        groups = [(None, WHOLE_TASK)] + [(step.get("id", NOT_STORED), step["title"]) for step in self.steps]
        known = {key for key, _title in groups}
        for update in self._updates:
            if _key(update) not in known:
                known.add(_key(update))
                groups.append((_key(update), self._where(update)))
        return groups

    def _reload(self, select: int | None = None) -> None:
        """Reads the updates again and shows them; `select` is the update that becomes the current row."""
        self._updates = self.repo.task_updates(self.task_id) if self.task_id is not None else []
        self._fill_filter()
        self._fill(select=select)
        self.counted.emit(len(self._updates))

    def _fill_filter(self) -> None:
        """"הצג": everything, the whole task and every step that can have updates; what was chosen stays if it is there."""
        chosen = ALL if self.filter_combo.currentIndex() < 0 else self.filter_combo.currentData()
        self.filter_combo.blockSignals(True)
        self.filter_combo.clear()
        self.filter_combo.addItem(SHOW_ALL, ALL)
        for key, title in self._groups():
            if key != NOT_STORED:
                self.filter_combo.addItem(title, key)
        self.filter_combo.setCurrentIndex(max(self.filter_combo.findData(chosen), 0))
        self.filter_combo.view().setMinimumWidth(self.filter_combo.view().sizeHintForColumn(0) + 32)
        self.filter_combo.blockSignals(False)

    def _shown(self) -> list[dict]:
        """The updates the filter lets through, in the order the repository gave."""
        wanted = self.filter_combo.currentData()
        return [update for update in self._updates if wanted == ALL or _key(update) == wanted]

    def _show_view(self) -> None:
        """Opens the other view; the update that was current stays current in it."""
        current = self._id_of(self.pages.currentWidget().currentItem())
        self.pages.setCurrentWidget(self._open_view())
        self._fill(select=current)

    def _open_view(self) -> QTableWidget | QTreeWidget:
        return self.tree if self.by_step_button.isChecked() else self.table

    @staticmethod
    def _id_of(item) -> int | None:
        """The id of the update a row of either view stands for (None for a group title, or no row)."""
        if item is None:
            return None
        return item.data(ID) if isinstance(item, QTableWidgetItem) else item.data(0, ID)

    def _fill(self, *_, select: int | None = None) -> None:
        """Counts the shown updates and lists them in the open view. The current row and the scroll position stay
        (a refill must not throw the user to the top or move the highlight to another update); `select` is the
        update that becomes the current row instead, and is brought into view."""
        view = self._open_view()
        keep, scroll = select or self._id_of(view.currentItem()), view.verticalScrollBar().value()
        shown = self._shown()
        self.count_label.setText(_count_text(len(shown)))
        self._rows = {}
        if view is self.tree:
            self._fill_tree(shown)
        else:
            self._fill_table(shown)
        view.verticalScrollBar().setValue(scroll)
        if keep in self._rows:
            view.setCurrentItem(self._rows[keep])
            view.scrollToItem(self._rows[keep])

    def _fill_table(self, shown: list[dict]) -> None:
        self.table.setRowCount(0)  # also drops the current row, which would stay on a row number
        self.table.setRowCount(len(shown))
        for line, update in enumerate(shown):
            texts = (logic.fmt_date(update["day"]), self._where(update), update["text"])
            for column, text in enumerate(texts):
                cell = make_cell(text, muted=column == 1 and _key(update) is None)
                cell.setData(ID, update["id"])
                self.table.setItem(line, column, cell)
            self._rows[update["id"]] = self.table.item(line, 0)

    def _fill_tree(self, shown: list[dict]) -> None:
        """Every group of the filter, open: the whole task, every step (also one with no update), the removed steps."""
        wanted = self.filter_combo.currentData()
        bold = QFont(self.tree.font())
        bold.setBold(True)
        self.tree.clear()
        for key, title in self._groups():
            if wanted != ALL and key != wanted:
                continue
            rows = [update for update in shown if _key(update) == key]
            last = f", האחרון {logic.fmt_date(rows[0]['day'])}" if rows else ""
            group = QTreeWidgetItem([f"{title} · {_count_text(len(rows))}{last}"])
            group.setFont(0, bold)
            group.setSizeHint(0, QSize(0, GROUP_HEIGHT))
            self.tree.addTopLevelItem(group)
            group.setFirstColumnSpanned(True)
            for update in rows:
                child = QTreeWidgetItem([logic.fmt_date(update["day"]), update["text"]])
                child.setData(0, ID, update["id"])
                for column in (0, 1):
                    child.setTextAlignment(column, START)
                group.addChild(child)
                self._rows[update["id"]] = child
            group.setExpanded(True)

    # ------------------------------------------------------------------------------------------------ what it does

    def add(self) -> bool:
        """Adds the update of the boxes above (the text is cleared, the day and the choice stay; a line break that was
        pasted becomes a space). True when it was added; False when the repository refused it (the red line says why)."""
        added = False
        with self.error.guard():
            if self.day_edit.date_iso() is None:
                raise UserError(NO_DAY)
            text = " ".join(self.text.text().splitlines())
            update_id = self.repo.add_update(self.task_id, text, self.day_edit.date_iso(), self.step_combo.currentData())
            self.text.clear()
            self._reload(select=update_id)
            added = True
        self.text.setFocus()
        return added

    def has_pending(self) -> bool:
        """True while the box holds text that was not added yet."""
        return bool(self.text.text().strip())

    def add_pending(self) -> bool:
        """Adds the text that waits in the box, if there is some. True when nothing was waiting or it was added; False
        when it could not be added (the red line says why and the text stays)."""
        return not self.has_pending() or self.add()

    def edit(self, update: dict) -> None:
        """Opens the small form of an update and saves what was changed."""
        form = _EditDialog(self, update)
        accepted = form.exec() == QDialog.DialogCode.Accepted
        changed = form.text_edit.toPlainText(), form.day_edit.date_iso(), form.step_combo.currentData()
        form.deleteLater()  # it is a child of the tab: it would stay there for ever
        if not accepted:
            return
        with self.error.guard():
            self.repo.change_update(update["id"], *changed)
        self._reload(select=update["id"])  # also after a refusal: the row may be out of date

    def delete(self, update: dict) -> None:
        """Deletes an update after a question (the default answer is "ביטול")."""
        text = widgets.one_line(update["text"])
        quote = text if len(text) <= LAST_TEXT else text[:LAST_TEXT] + "..."
        if widgets.ask(self, f"למחוק את העדכון מתאריך {logic.fmt_date(update['day'])}?\n\n{quote}", yes="מחיקה", no="ביטול"):
            with self.error.guard():
                self.repo.delete_update(update["id"])
            self._reload()  # also after a refusal: the update may be gone already

    def row_menu(self, update: dict) -> QMenu:
        """The menu of a row: edit and delete."""
        menu = QMenu(self)
        menu.addAction(icon("pencil"), "עריכה...").triggered.connect(lambda: self.edit(update))
        menu.addAction(icon("trash"), "מחיקה...").triggered.connect(lambda: self.delete(update))
        return menu

    def _update_of(self, item) -> dict | None:
        """The update a row of either view stands for (None for the title of a group)."""
        update_id = self._id_of(item)
        return next((update for update in self._updates if update["id"] == update_id), None)

    def _activated(self, item) -> None:
        update = self._update_of(item)
        if update is not None:
            self.edit(update)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """The right mouse button (or the menu key) opens the menu of the row; Delete deletes, after a question."""
        if watched is self.tree.viewport() and event.type() == QEvent.Type.Resize:
            self.tree.scheduleDelayedItemsLayout()  # the rows are as tall as their text wrapped to the new width
        view = self._views.get(watched)
        if view is not None and event.type() == QEvent.Type.ContextMenu:
            item = view.itemAt(event.pos()) if watched is view.viewport() else view.currentItem()
            update = self._update_of(item)
            if update is not None:
                view.setCurrentItem(item)
                menu = self.row_menu(update)
                menu.exec(event.globalPos())
                menu.deleteLater()
            return True
        if view is not None and watched is view and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Delete:
            update = self._update_of(view.currentItem())
            if update is not None:
                self.delete(update)
            return True
        return super().eventFilter(watched, event)
