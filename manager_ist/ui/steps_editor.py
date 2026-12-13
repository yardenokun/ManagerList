"""StepsEditor: the execution steps of a task, each with its own documents and folders (beside the task form).

It is kept plain on purpose (the owner asked for few buttons): "+ שלב" adds a step, "התאמת שלבים" (a task type with a
guide) chooses its stages and folders, a tick marks a step done. Renaming, moving and removing are in the menu of the
right mouse button, and Delete removes too; nothing is removed without a question. The cross-cutting folders of a
guide are listed after the steps in a group of their own that folds: they are never ticked and never counted in the
progress. Under the list: the documents of the selected row. Only locations are kept: no file is read, copied or
looked up (a path may lie on a share that is gone).

Each step has a due date and a done date (days, no hour), set under the list for the selected step. Ticking a step
sets its done date to today unless it has one; unticking clears it. The row shows the date at its end. A step also
carries `type_step_id` (the default step of the task type it came from), which the user never sees: it is only
passed through, so that opening a task and saving it keeps everything the repository stored.
"""

from __future__ import annotations

import os
from datetime import date
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QApplication,
    QPushButton,
    QStyle,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from manager_ist import catalog, logic
from manager_ist.ui import stage_picker, widgets
from manager_ist.ui.app import COLORS, icon
from manager_ist.ui.stage_picker import (
    BADGE,
    CHEVRON,
    GAP,
    HEADER,
    KIND,
    NOTE,
    REF,
    ROW_HEIGHT,
    EntryDelegate,
    _small,
    header_item,
)
from manager_ist.ui.widgets import NullableDateEdit

if TYPE_CHECKING:
    from manager_ist.folders import Link

DOCUMENTS = Qt.ItemDataRole.UserRole  # what a row carries besides its title: its documents and folders
# the other things a row carries (numbers far from the ones of stage_picker, so that no one takes the same)
DUE = Qt.ItemDataRole.UserRole + 30  # the due day of a step (ISO text), None for none
DONE_ON = Qt.ItemDataRole.UserRole + 31  # the day a step was done (ISO text), None for none
TYPE_STEP = Qt.ItemDataRole.UserRole + 32  # the default step of the task type it was made from (an id), None for none
TICKED = Qt.ItemDataRole.UserRole + 33  # whether the step was done when last looked at: tells a tick from a rename
LOCATION = Qt.ItemDataRole.UserRole  # what a document item carries: the stored path (its text is for display)
FOLDERS = "תיקיות רוחביות"
FOLDERS_NOTE = "לא נספרות בהתקדמות"
NEW_STEP = "שלב חדש"


def _marker(name: str | None) -> QIcon:
    """The icon at the start of a row: a document on a step with documents, a folder on a cross-cutting folder, a
    blank of the same size on the other steps (so every title starts at the same place). It keeps its colour on the
    selected row."""
    if name is None:
        blank = QPixmap(48, 48)  # the size of icon(): 24 px at twice the resolution
        blank.fill(Qt.GlobalColor.transparent)
        blank.setDevicePixelRatio(2)
        return QIcon(blank)
    marker = QIcon(icon(name))  # a copy: icon() hands out one shared object
    marker.addPixmap(marker.pixmap(QSize(24, 24), 2.0), QIcon.Mode.Selected)
    return marker


def guide_steps(catalog_key: str) -> list[dict]:
    """The stages of a guide as the steps of a task: what a new task of its type starts with (no folder)."""
    entries = catalog.CATALOGS[catalog_key].entries
    return [{"title": catalog.title(entry), "kind": "step", "ref": catalog.reference(catalog_key, entry)}
            for entry in entries if not entry.folder]  # fmt: skip


class _StepDelegate(EntryDelegate):
    """The rows of the steps: a step with a date shows it at the end of its row ("עד 20/06/2026"; a done step: "בוצע
    15/06/2026"), after its title and before the "?" of a catalog row."""

    @staticmethod
    def _note(index) -> str:
        if index.data(KIND) != "step":
            return ""
        if index.data(TICKED):
            day = logic.fmt_date(index.data(DONE_ON))
            return f"בוצע {day}" if day else ""
        day = logic.fmt_date(index.data(DUE))
        return f"עד {day}" if day else ""

    def _reserve(self, option: QStyleOptionViewItem, index) -> int:
        """The width at the end of the row that the date (and the "?") take: the title is shortened to leave it."""
        note = self._note(index)
        if not note:
            return 0
        badge = catalog.entry(index.data(REF) or "") is not None
        return QFontMetrics(_small(option.font)).horizontalAdvance(note) + 2 * GAP + (BADGE + GAP if badge else 0)

    def initStyleOption(self, option: QStyleOptionViewItem, index) -> None:
        super().initStyleOption(option, index)
        reserve = self._reserve(option, index)
        if reserve:
            style = option.widget.style() if option.widget is not None else QApplication.style()
            room = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, option.widget).width()
            option.text = option.fontMetrics.elidedText(option.text, Qt.TextElideMode.ElideRight, room - reserve)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        super().paint(painter, option, index)
        note = self._note(index)
        if not note:
            return
        font = _small(option.font)
        width = QFontMetrics(font).horizontalAdvance(note) + 1
        rect = option.rect  # laid out from left to right, then mirrored for a right-to-left list
        badge = catalog.entry(index.data(REF) or "") is not None
        end = rect.right() - GAP - (BADGE + GAP if badge else 0)
        place = QStyle.visualRect(option.direction, rect, QRect(end - width + 1, rect.top(), width, rect.height()))
        painter.save()
        painter.setFont(font)
        painter.setPen(QColor(COLORS["muted"]))
        painter.drawText(place, Qt.AlignmentFlag.AlignCenter, note)
        painter.restore()


class StepsEditor(QWidget):
    """The steps of a task with their documents; see the module docstring."""

    changed = Signal()  # the user changed the steps or the documents of a step

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.touched = False  # True once the user has changed the list by hand
        self.status_kind = "not_started"  # a task without steps has binary progress: it follows the status
        self.folders_open = False  # the group of cross-cutting folders starts folded
        self.today = date.today  # what a tick writes as the day the step was done (the dialog gives the pretend day)
        self._showing = False  # True while the dates of the selected step are put in their fields

        heading = QLabel("שלבי ביצוע")
        heading.setObjectName("subheading")
        self.progress_label = QLabel()  # after the heading: how many steps are done
        self.progress_label.setObjectName("muted")
        self.add_button = QPushButton(icon("plus"), "שלב")
        self.add_button.setObjectName("flat")
        self.add_button.setToolTip("הוספת שלב חדש")
        self.add_button.setAccessibleName("הוספת שלב")
        self.add_button.clicked.connect(self.add)
        self.pick_button = QPushButton(icon("checklist"), "התאמת שלבים")
        self.pick_button.setObjectName("flat")
        self.pick_button.clicked.connect(self.pick)
        self.copy_action = QAction(icon("copy"), "העתק שלבי ברירת מחדל של סוג המשימה", self)  # the dialog does it
        self.set_catalog("")  # the guide of the task type ("" = it has none)

        self.list = QListWidget()
        self.list.setAccessibleName("שלבי ביצוע")
        self.list.setItemDelegate(_StepDelegate(self.list))
        self.list.setEditTriggers(QListWidget.EditTrigger.DoubleClicked | QListWidget.EditTrigger.EditKeyPressed)
        self.list.itemChanged.connect(self._item_changed)  # ticked or renamed
        self.list.currentRowChanged.connect(lambda _row: self._show_selected())
        self.list.itemClicked.connect(self._clicked)
        self.list.itemDelegate().closeEditor.connect(lambda *_: QTimer.singleShot(0, self, self._drop_blank))
        self.hint = QLabel()  # under an empty list: where the progress comes from
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)

        self.area_title = QLabel()
        self.area_title.setStyleSheet("font-weight: 600;")
        self.area_title.setWordWrap(True)  # a long step name takes two lines instead of widening the column
        self.documents = QListWidget()  # a path is shown left to right, shortened in the middle when it is long
        self.documents.setAccessibleName("מסמכים ותיקיות של השלב הנבחר")
        self.documents.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.documents.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.documents.itemDoubleClicked.connect(self.open_document)
        menu = QMenu(self)
        self.add_documents_action = menu.addAction(icon("file"), "מסמכים…")
        self.add_documents_action.triggered.connect(self._pick_documents)
        self.add_folder_action = menu.addAction(icon("folder"), "תיקייה…")
        self.add_folder_action.triggered.connect(self._pick_folder)
        self.add_document_button = QToolButton()
        self.add_document_button.setText("מסמך או תיקייה")
        self.add_document_button.setIcon(icon("plus"))
        self.add_document_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.add_document_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.add_document_button.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        self.add_document_button.setMenu(menu)
        self.add_document_button.setAccessibleName("הוספת מסמכים או תיקייה לשלב")
        for view in (self.list, self.documents):  # keys and the menu of the right mouse button
            view.installEventFilter(self)
            view.viewport().installEventFilter(self)

        head = QHBoxLayout()
        head.addWidget(heading)
        head.addWidget(self.progress_label)
        head.addStretch(1)
        head.addWidget(self.add_button)
        head.addWidget(self.pick_button)
        top = QHBoxLayout()
        top.addWidget(self.area_title, 1)
        top.addWidget(self.add_document_button)
        self.due_edit, self.done_edit = NullableDateEdit(), NullableDateEdit()
        self.due_edit.setAccessibleName("מועד יעד של השלב")
        self.done_edit.setAccessibleName("תאריך ביצוע של השלב")
        self.due_edit.changed.connect(lambda: self._date_edited(DUE, self.due_edit))
        self.done_edit.changed.connect(lambda: self._date_edited(DONE_ON, self.done_edit))
        self.dates_row = QWidget()  # the dates of the selected step (a folder has none)
        dates = QHBoxLayout(self.dates_row)
        dates.setContentsMargins(0, 0, 0, 0)
        for text, edit in (("יעד", self.due_edit), ("בוצע", self.done_edit)):  # short captions: the column must fit 1000 px
            label = QLabel(text)
            label.setBuddy(edit)
            dates.addWidget(label)
            dates.addWidget(edit, 1)
        self.area = QFrame()  # the documents of the selected row; hidden while no row is selected
        self.area.setObjectName("card")
        area = QVBoxLayout(self.area)
        area.setContentsMargins(12, 10, 12, 10)
        area.setSpacing(6)
        area.addLayout(top)
        area.addWidget(self.dates_row)
        area.addWidget(self.documents, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(head)
        layout.addWidget(self.list, 3)
        layout.addWidget(self.hint)
        layout.addWidget(self.area, 2)
        self._show_selected()

    # ------------------------------------------------------------------------------------------------ the rows

    def steps(self) -> list[dict]:
        """[{"title", "done", "documents", "kind", "ref", "type_step_id", "due_date", "done_date"}] in display order:
        the steps, then the cross-cutting folders (blank titles left out). A folder has no dates, and a step that is
        not done has no done date."""
        out = []
        for item in self._rows():
            if item.text().strip():
                kind = item.data(KIND)
                done = kind == "step" and item.checkState() == Qt.CheckState.Checked
                out.append({"title": item.text().strip(), "done": done, "documents": self._documents_of(item),
                            "kind": kind, "ref": item.data(REF) or "", "type_step_id": item.data(TYPE_STEP),
                            "due_date": item.data(DUE) if kind == "step" else None,
                            "done_date": item.data(DONE_ON) if done else None})  # fmt: skip
        return out

    def refs(self) -> set[str]:
        """The catalog entries the task has already."""
        return {item.data(REF) for item in self._rows() if item.data(REF)}

    def set_steps(self, steps: list[dict]) -> None:
        """Replaces the list (not a change made by the user) and folds the folders; no row is selected."""
        self.list.blockSignals(True)
        self.list.clear()
        folders = [step for step in steps if step.get("kind") == "folder"]
        for step in steps:
            if step.get("kind") != "folder":
                self.list.addItem(self._item(step["title"], step.get("done", False), step.get("documents", []),
                                             "step", step.get("ref", ""), step))  # fmt: skip
        if folders:
            self.list.addItem(header_item(FOLDERS))
        for step in folders:
            self.list.addItem(self._item(step["title"], False, step.get("documents", []), "folder",
                                         step.get("ref", ""), step))  # fmt: skip
        self.folders_open = False
        self.list.blockSignals(False)
        self._show_selected()

    def set_status_kind(self, kind: str) -> None:
        self.status_kind = kind
        self._refresh()

    def set_catalog(self, key: str) -> None:
        """The guide of the chosen task type ("" = none). Without one "התאמת שלבים" is greyed (it stays in its place)
        and copying the default steps is open; with one it is the other way round."""
        self.catalog_key = key
        self.pick_button.setEnabled(bool(key))
        self.pick_button.setToolTip("בחירת השלבים והתיקיות של המשימה מהמדריך של סוג המשימה" if key
                                    else "זמין לסוג משימה עם מדריך שלבים, למשל ניהול פרויקט")  # fmt: skip
        self.copy_action.setEnabled(not key)

    def append_missing(self, titles: list[str]) -> None:
        """Adds the titles that are not among the steps yet (the default steps of the task type)."""
        have = {logic.norm(step["title"]) for step in self.steps() if step["kind"] == "step"}
        new = [title for title in titles if logic.norm(title) not in have]
        for title in new:
            self.list.insertItem(self._block("step")[1], self._item(title, False, [], "step", ""))
        if new:
            self._edited()

    def add_entries(self, entries: list[catalog.Entry]) -> list[QListWidgetItem]:
        """Adds stages and folders chosen from the catalog, each where it belongs in the order of the guide (a
        step typed by hand keeps its place); returns their rows. They get no deadline: only the task has one."""
        if not entries:
            return []
        self.commit_edit()
        added = []
        for entry in entries:
            kind = "folder" if entry.folder else "step"
            if kind == "folder" and self._header_row() < 0:
                self.list.addItem(header_item(FOLDERS))
            ref = catalog.reference(self.catalog_key, entry)
            item = self._item(catalog.title(entry), False, [], kind, ref)
            self.list.insertItem(self._place_of(entry, kind), item)
            added.append(item)
        self.folders_open = self.folders_open or any(entry.folder for entry in entries)
        self._edited()
        self.list.setCurrentItem(added[0])
        return added

    def add(self) -> None:
        """A new step at the end of the steps, open for typing its name (left empty, it goes away again)."""
        self.commit_edit()
        item = self._item("", False, [], "step", "")
        self.list.blockSignals(True)
        self.list.insertItem(self._block("step")[1], item)
        self.list.blockSignals(False)
        self.list.setCurrentItem(item)
        self.list.editItem(item)

    def commit_edit(self) -> None:
        """Ends the typing of a name that is still open and keeps what was typed (before saving or closing)."""
        editor = self.list.indexWidget(self.list.currentIndex())
        if editor is not None:
            self.list.commitData(editor)
            self.list.closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)
        self._drop_blank()

    def pick(self) -> None:
        """Opens "התאמת שלבים": what is ticked there is what the task has. What was unticked leaves the task after a
        question (answered "no": nothing changes); what was ticked anew is added where the guide puts it."""
        self.commit_edit()
        chosen = stage_picker.choose(self, self.catalog_key, self.refs())
        if chosen is None:
            return
        wanted = {catalog.reference(self.catalog_key, entry) for entry in chosen}
        mine = [item for item in self._rows() if (item.data(REF) or "").startswith(f"{self.catalog_key}/")]
        leaving = [item for item in mine if item.data(REF) not in wanted]
        if leaving:
            if not self._confirm_removal(leaving):
                return
            self._take(leaving)
        present = self.refs()
        self.add_entries([entry for entry in chosen if catalog.reference(self.catalog_key, entry) not in present])

    def remove(self) -> None:
        """Takes the selected step or folder out of the task, after a question."""
        item = self._current()
        if item is not None and self._confirm_removal([item]):
            self._take([item])

    def _confirm_removal(self, items: list[QListWidgetItem]) -> bool:
        """Asks before steps or folders leave the task, so that none is removed by a slip of the hand."""
        folders = sum(item.data(KIND) == "folder" for item in items)
        if len(items) == 1:
            text = f'להסיר מהמשימה את {"התיקייה" if folders else "השלב"} "{items[0].text().strip() or NEW_STEP}"?'
        else:
            noun = "התיקיות" if folders == len(items) else "השלבים והתיקיות" if folders else "השלבים"
            text = f"להסיר מהמשימה את {noun} האלה?\n" + "\n".join(f"• {item.text().strip() or NEW_STEP}" for item in items)
        if any(self._documents_of(item) for item in items):
            text += "\n\nיוסרו גם הקישורים למסמכים ולתיקיות שצורפו. הקבצים עצמם לא נמחקים."
        return widgets.ask(self, text, yes="הסרה", no="ביטול")

    def _take(self, items: list[QListWidgetItem]) -> None:
        for item in items:
            self.list.takeItem(self.list.row(item))
        self._tidy_header()
        self._edited()

    def move(self, delta: int) -> None:
        """Moves the selected row up or down among the rows of its own kind (steps or folders)."""
        item = self._current()
        if item is None:
            return
        row = self.list.row(item)
        first, end = self._block(item.data(KIND))
        if not first <= row + delta < end:
            return
        self.list.blockSignals(True)
        self.list.insertItem(row + delta, self.list.takeItem(row))
        self.list.blockSignals(False)
        self.list.setCurrentRow(row + delta)
        self._edited()

    def toggle_folders(self) -> None:
        """Folds or unfolds the group of cross-cutting folders."""
        self.folders_open = not self.folders_open
        current = self.list.currentItem()
        if not self.folders_open and current is not None and current.data(KIND) == "folder":
            self.list.setCurrentRow(self._header_row())  # a folded row cannot stay selected
        self._refresh()

    @staticmethod
    def _item(
        title: str, done: bool, documents: list[str], kind: str, ref: str, stored: dict | None = None
    ) -> QListWidgetItem:
        """A row. `stored` is the step as the repository gave it: its dates and `type_step_id` come along."""
        stored = stored or {}
        item = QListWidgetItem(title)
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable
        if kind == "step":  # a folder is never done: it has no tick box
            item.setFlags(flags | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if done else Qt.CheckState.Unchecked)
        else:
            item.setFlags(flags)
        item.setData(KIND, kind)
        item.setData(REF, ref or "")
        item.setData(TYPE_STEP, stored.get("type_step_id"))
        item.setData(TICKED, done and kind == "step")
        item.setData(DUE, logic.iso(stored.get("due_date")) if kind == "step" else None)
        item.setData(DONE_ON, logic.iso(stored.get("done_date")) if done and kind == "step" else None)
        item.setSizeHint(QSize(0, ROW_HEIGHT))
        StepsEditor._set_documents(item, documents)
        return item

    def _rows(self) -> list[QListWidgetItem]:
        """Every step and folder (not the group title)."""
        rows = (self.list.item(row) for row in range(self.list.count()))
        return [item for item in rows if item.data(KIND) != HEADER]

    def _current(self) -> QListWidgetItem | None:
        """The selected step or folder; None when there is none (or the group title is current)."""
        item = self.list.currentItem()
        return item if item is not None and item.data(KIND) != HEADER and not item.isHidden() else None

    def _header_row(self) -> int:
        """The row of the folders' group title; -1 when the task has no folders."""
        return next((row for row in range(self.list.count()) if self.list.item(row).data(KIND) == HEADER), -1)

    def _block(self, kind: str) -> tuple[int, int]:
        """The rows [first, end) that hold the steps, or the folders."""
        header = self._header_row()
        if kind == "folder":
            return header + 1, self.list.count()
        return 0, header if header >= 0 else self.list.count()

    def _place_of(self, entry: catalog.Entry, kind: str) -> int:
        """Where a chosen entry goes: before the first row of its kind from the same catalog with a higher number."""
        first, end = self._block(kind)
        for row in range(first, end):
            ref = self.list.item(row).data(REF) or ""
            other = catalog.entry(ref) if ref.startswith(f"{self.catalog_key}/") else None
            if other is not None and other.code > entry.code:
                return row
        return end

    def _tidy_header(self) -> None:
        """The group title goes away with the last folder."""
        header = self._header_row()
        if header >= 0 and header == self.list.count() - 1:
            self.list.takeItem(header)

    def _drop_blank(self) -> None:
        """A row whose name was left empty (a new step nobody typed) is removed, unless it holds documents."""
        for item in self._rows():
            if not item.text().strip() and not self._documents_of(item):
                self.list.takeItem(self.list.row(item))
        self._refresh()
        self._show_selected()

    def _clicked(self, item: QListWidgetItem) -> None:
        if item.data(KIND) == HEADER:
            self.toggle_folders()

    def steps_menu(self, item: QListWidgetItem | None) -> QMenu:
        """The menu of the right mouse button on a row: rename, move within its kind, remove, and copying the default
        steps of the type (greyed for a type with a guide; below the rows it is offered only when it works)."""
        menu = QMenu(self)
        on_row = item is not None and item.data(KIND) != HEADER
        if not on_row and not self.copy_action.isEnabled():
            return menu
        if on_row:
            self.list.setCurrentItem(item)
            row, (first, end) = self.list.row(item), self._block(item.data(KIND))
            folder = item.data(KIND) == "folder"
            for name, text, enabled, slot in (
                ("pencil", "שינוי שם", True, lambda: self.list.editItem(item)),
                ("arrow-up", "הזזה למעלה", row - 1 >= first, lambda: self.move(-1)),
                ("arrow-down", "הזזה למטה", row + 1 < end, lambda: self.move(1)),
                ("trash", "הסרת התיקייה" if folder else "הסרת השלב", True, self.remove),
            ):
                action = menu.addAction(icon(name), text)
                action.setEnabled(enabled)
                action.triggered.connect(slot)
            menu.insertSeparator(menu.actions()[-1])
            menu.addSeparator()
        menu.addAction(self.copy_action)
        return menu

    def documents_menu(self, item: QListWidgetItem | None) -> QMenu:
        """The menu of the right mouse button on a document: open its folder, or unlink it."""
        menu = QMenu(self)
        if item is not None:
            self.documents.setCurrentItem(item)
            menu.addAction(icon("folder-open"), "פתיחת התיקייה").triggered.connect(lambda: self.open_document(item))
            menu.addAction(icon("trash"), "הסרה מהשלב").triggered.connect(self.remove_document)
        return menu

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """The two lists: the right mouse button (or the menu key) opens the menu of the row; Delete removes, after
        a question; Space or Enter on the group title folds or unfolds it; Enter on a document opens its folder."""
        views = {self.list: self.list, self.list.viewport(): self.list,
                 self.documents: self.documents, self.documents.viewport(): self.documents}  # fmt: skip
        view = views.get(watched)
        if view is not None and event.type() == QEvent.Type.ContextMenu:
            item = view.itemAt(event.pos()) if watched is view.viewport() else view.currentItem()
            menu = self.steps_menu(item) if view is self.list else self.documents_menu(item)
            if not menu.isEmpty():
                menu.exec(event.globalPos())
            menu.deleteLater()
            return True
        if watched in (self.list, self.documents) and event.type() == QEvent.Type.KeyPress:
            key, enter = event.key(), event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            current = self.list.currentItem()
            if watched is self.list and current is not None and current.data(KIND) == HEADER:
                if enter or key == Qt.Key.Key_Space:
                    self.toggle_folders()
                    return True
            elif key == Qt.Key.Key_Delete:
                self.remove() if watched is self.list else self.remove_document()
                return True
            elif watched is self.documents and enter:
                self.open_document(self.documents.currentItem())
                return True
        return super().eventFilter(watched, event)

    # ------------------------------------------------------------------------------ documents of the selected row

    @staticmethod
    def _documents_of(item: QListWidgetItem | None) -> list[str]:
        return list(item.data(DOCUMENTS) or []) if item is not None else []

    @staticmethod
    def _set_documents(item: QListWidgetItem, documents: list[str]) -> None:
        """Stores the documents of a row; a step that has some shows a document icon, a folder always its own."""
        folder = item.data(KIND) == "folder"
        item.setData(DOCUMENTS, documents)
        item.setIcon(_marker("folder" if folder else "file" if documents else None))
        where = "בתיקייה" if folder else "בשלב"
        item.setToolTip(f"מסמכים ותיקיות {where}: {len(documents)}" if documents else "")

    def add_documents(self, paths: list[str]) -> None:
        """Links documents or folders to the selected row; one that is linked already is not added twice."""
        item = self._current()
        if item is None:
            return
        before = self._documents_of(item)
        after = logic.clean_paths(before + paths)
        if after != before:
            self._store(item, after, select=len(after) - 1)

    def link(self, index: int, paths: list[str]) -> None:
        """Links folders to the step at `index` of steps(), without selecting it (the folders made for it)."""
        item = [row for row in self._rows() if row.text().strip()][index]
        before = self._documents_of(item)
        after = logic.clean_paths(before + paths)
        if after != before:
            self._store(item, after)

    def adopt(self, links: list[Link]) -> None:
        """Links the folders found inside a project folder to their steps. A folder that belongs to no step yet gets
        one: the stage of the guide it is numbered after, or a step typed by hand named like the folder."""
        self.commit_edit()
        rows = [item for item in self._rows() if item.text().strip()]  # before steps are added: the indexes stay valid
        for found in links:
            if found.index >= 0:
                item = rows[found.index]
            elif catalog.entry(found.ref) is not None:
                item = self.add_entries([catalog.entry(found.ref)])[0]
            else:
                item = self._item(found.title, False, [], "step", "")
                self.list.insertItem(self._block("step")[1], item)
            self._store(item, logic.clean_paths(self._documents_of(item) + [found.found.path]))

    def remove_document(self) -> None:
        """Unlinks the selected document or folder from the selected row, after a question (the file itself stays
        where it is)."""
        item, row = self._current(), self.documents.currentRow()
        if item is None or row < 0:
            return
        documents = self._documents_of(item)
        name = os.path.basename(documents[row].rstrip("\\/")) or documents[row]
        if widgets.ask(self, f"להסיר את הקישור אל {widgets.ltr(name)}?\nהקובץ או התיקייה עצמם לא נמחקים.",
                       yes="הסרה", no="ביטול"):  # fmt: skip
            del documents[row]
            self._store(item, documents, select=min(row, len(documents) - 1))

    def open_document(self, item: QListWidgetItem | None) -> None:
        """Shows the folder of a listed document (or the folder itself) in Explorer; a file is never opened."""
        if item is not None:
            widgets.open_folder_in_explorer(self, item.data(LOCATION))

    def _store(self, item: QListWidgetItem, documents: list[str], select: int = -1) -> None:
        self.list.blockSignals(True)  # one change, not one per property
        self._set_documents(item, documents)
        self.list.blockSignals(False)
        self._show_documents()
        if item is self._current():
            self.documents.setCurrentRow(select)
        self._edited()

    def _start_folder(self) -> str | None:
        """Where a picker starts: the folder of the document added last to this row."""
        documents = self._documents_of(self._current())
        return os.path.dirname(documents[-1]) if documents else None

    def _pick_documents(self) -> None:
        self.add_documents(widgets.pick_open_files(self, "בחירת מסמכים לשלב", "כל הקבצים (*.*)", self._start_folder()))

    def _pick_folder(self) -> None:
        path = widgets.pick_folder(self, "בחירת תיקייה לשלב", self._start_folder())
        if path:
            self.add_documents([path])

    # ------------------------------------------------------------------------------------------------ showing

    def _show_selected(self) -> None:
        """Under the list: the documents of the selected step or folder (nothing while none is selected)."""
        self.area.setVisible(self._current() is not None)
        self._show_documents()
        self._show_dates()
        self._refresh()

    def _show_dates(self) -> None:
        """The due date and the done date of the selected step (the done date only while it is done)."""
        item = self._current()
        step = item is not None and item.data(KIND) == "step"
        self.dates_row.setVisible(step)
        if step:
            self._showing = True
            self.due_edit.set_date_iso(item.data(DUE))
            self.done_edit.set_date_iso(item.data(DONE_ON))
            self.done_edit.setEnabled(bool(item.data(TICKED)))
            self._showing = False

    def _date_edited(self, role: Qt.ItemDataRole, edit: NullableDateEdit) -> None:
        """The user changed a date of the selected step."""
        item = self._current()
        if self._showing or item is None or item.data(role) == edit.date_iso():
            return
        self.list.blockSignals(True)
        item.setData(role, edit.date_iso())
        self.list.blockSignals(False)
        self._edited()

    def _item_changed(self, item: QListWidgetItem) -> None:
        """A step was ticked or renamed. A tick sets the day it was done, unless it has one; taking it away clears
        that day."""
        done = item.data(KIND) == "step" and item.checkState() == Qt.CheckState.Checked
        if done != bool(item.data(TICKED)):
            self.list.blockSignals(True)
            item.setData(TICKED, done)
            if not done:
                item.setData(DONE_ON, None)
            elif not item.data(DONE_ON):
                item.setData(DONE_ON, self.today().isoformat())
            self.list.blockSignals(False)
            if item is self._current():
                self._show_dates()
        self._edited()

    def _show_documents(self) -> None:
        """Lists the documents of the selected row, as the locations that were saved (nothing is looked up)."""
        self.documents.clear()
        for path in self._documents_of(self._current()):
            row = QListWidgetItem(widgets.path_text(path))
            row.setData(LOCATION, path)
            row.setToolTip(widgets.path_text(path))
            row.setSizeHint(QSize(0, ROW_HEIGHT))
            self.documents.addItem(row)

    def _edited(self) -> None:
        self.touched = True
        self._refresh()
        self.changed.emit()

    def _refresh(self) -> None:
        """The progress (of the steps only), the group title and the folded rows, the title of the documents."""
        steps = [step for step in self.steps() if step["kind"] == "step"]
        done = sum(step["done"] for step in steps)
        percent = logic.progress(done, len(steps), self.status_kind)
        self.progress_label.setText(f"\u200f· {done}/{len(steps)}" if steps else "")  # the mark: the dot comes first
        self.progress_label.setToolTip(f"הושלמו {done} מתוך {len(steps)} ({percent}%)" if steps else "")
        self.hint.setText(f"אין שלבים: ההתקדמות נקבעת לפי הסטטוס ({percent}%)")
        self.hint.setVisible(not self._rows())
        header = self._header_row()
        if header >= 0:
            title = self.list.item(header)
            folders = self.list.count() - header - 1
            self.list.blockSignals(True)  # the title is an item too: changing it is not a change of the steps
            title.setText(f"{FOLDERS} ({folders})")
            title.setData(NOTE, FOLDERS_NOTE)
            title.setData(CHEVRON, "chevron-down" if self.folders_open else "chevron-left")
            state = "פתוחה" if self.folders_open else "מקופלת"
            title.setData(Qt.ItemDataRole.AccessibleTextRole, f"{FOLDERS} ({folders}), {FOLDERS_NOTE}, הקבוצה {state}")
            self.list.blockSignals(False)
            for row in range(header + 1, self.list.count()):
                self.list.item(row).setHidden(not self.folders_open)
        item = self._current()
        if item is not None:
            self.area_title.setText(f"מסמכים · {item.text().strip() or NEW_STEP}")
