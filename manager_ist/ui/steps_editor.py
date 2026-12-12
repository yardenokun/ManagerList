"""StepsEditor: the execution steps of a task, each with its own documents and folders (beside the task form).

Steps are added ("+ שלב" opens a new one for typing), chosen from the catalog of the task type, ticked off, renamed
in place, removed and reordered. The cross-cutting folders of a catalog are listed after the steps in a group of their
own that folds: they are never ticked and never counted in the progress. The card under the list belongs to the
selected row: what the guide asks for in it, and its documents. Only locations are kept: no file is read, copied or
looked up (a path may lie on a share that is gone).
"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from manager_ist import catalog, logic
from manager_ist.ui import stage_picker, widgets
from manager_ist.ui.app import COLORS, icon
from manager_ist.ui.settings_lists import make_tool_button
from manager_ist.ui.stage_picker import CHEVRON, HEADER, KIND, NOTE, REF, ROW_HEIGHT, EntryDelegate, header_item

DOCUMENTS = Qt.ItemDataRole.UserRole  # what a row carries besides its title: its documents and folders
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


class StepsEditor(QWidget):
    """The steps of a task with their documents; see the module docstring."""

    changed = Signal()  # the user changed the steps or the documents of a step

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.touched = False  # True once the user has changed the list by hand
        self.status_kind = "not_started"  # a task without steps has binary progress: it follows the status
        self.catalog_key = ""  # the catalog of the task type ("" = it has none)
        self.folders_open = False  # the group of cross-cutting folders starts folded
        self._about_first = True  # the card shows what the guide asks for, until the user picks the documents tab

        heading = QLabel("שלבי ביצוע")
        heading.setObjectName("subheading")
        self.progress_label = QLabel()
        self.progress_label.setObjectName("muted")
        self.add_button = QPushButton(icon("plus"), "שלב")
        self.add_button.setObjectName("flat")
        self.add_button.setToolTip("הוספת שלב חדש")
        self.add_button.setAccessibleName("הוספת שלב")
        self.add_button.clicked.connect(self.add)
        self.pick_button = QPushButton(icon("checklist"), "בחירת שלבים ותיקיות…")
        self.pick_button.setToolTip("בחירת שלבים ותיקיות מהמדריך של סוג המשימה")
        self.pick_button.clicked.connect(self.pick)
        self.pick_button.hide()

        self.list = QListWidget()
        self.list.setAccessibleName("שלבי ביצוע")
        self.list.setItemDelegate(EntryDelegate(self.list))
        self.list.setEditTriggers(QListWidget.EditTrigger.DoubleClicked | QListWidget.EditTrigger.EditKeyPressed)
        self.list.itemChanged.connect(lambda _item: self._edited())  # ticked or renamed
        self.list.currentRowChanged.connect(lambda _row: self._show_selected())
        self.list.itemClicked.connect(self._clicked)
        self.list.installEventFilter(self)
        self.list.itemDelegate().closeEditor.connect(lambda *_: QTimer.singleShot(0, self, self._drop_blank))
        self.up_button = make_tool_button("arrow-up", "הזזת השלב למעלה", lambda: self.move(-1))
        self.down_button = make_tool_button("arrow-down", "הזזת השלב למטה", lambda: self.move(1))
        self.remove_button = make_tool_button("trash", "הסרת השלב", self.remove)

        self.hint = QLabel()
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeading)
        self.card_title = QLabel()
        self.card_title.setStyleSheet("font-weight: 600;")
        self.card_english = QLabel()
        self.card_english.setObjectName("muted")
        self.about = QTextBrowser()
        self.about.setAccessibleName("מה המדריך מבקש בשלב הנבחר")
        self.about.setStyleSheet("QTextBrowser { border: none; background: transparent; }")
        self.documents = QListWidget()  # a path is shown left to right, shortened in the middle when it is long
        self.documents.setAccessibleName("מסמכים ותיקיות של השלב הנבחר")
        self.documents.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.documents.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.documents.currentRowChanged.connect(self._update_buttons)
        self.documents.itemDoubleClicked.connect(self.open_document)
        menu = QMenu(self)
        self.add_documents_action = menu.addAction(icon("file"), "מסמכים…")
        self.add_documents_action.triggered.connect(self._pick_documents)
        self.add_folder_action = menu.addAction(icon("folder"), "תיקייה…")
        self.add_folder_action.triggered.connect(self._pick_folder)
        self.add_document_button = QToolButton()
        self.add_document_button.setText("הוספה")
        self.add_document_button.setIcon(icon("plus"))
        self.add_document_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.add_document_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.add_document_button.setMenu(menu)
        self.add_document_button.setAccessibleName("הוספת מסמכים או תיקייה לשלב")
        self.open_document_button = make_tool_button(
            "folder-open", "פותח את התיקייה, או את התיקייה שבה נמצא המסמך",
            lambda: self.open_document(self.documents.currentItem()),
        )  # fmt: skip
        self.open_document_button.setAccessibleName("פתיחה")
        self.remove_document_button = make_tool_button(
            "trash", "מסיר את הקישור בלבד. המסמך או התיקייה עצמם לא נמחקים", self.remove_document
        )
        self.remove_document_button.setAccessibleName("הסרה מהשלב")
        self.card_tabs = QTabWidget()  # inside the card: no frame of its own, a line under the tabs
        self.card_tabs.setStyleSheet(f"QTabWidget::pane {{ border: none; border-top: 1px solid {COLORS['border']}; }}")
        self.card_tabs.addTab(self.about, "מה נדרש בשלב")
        self.card_tabs.addTab(self._documents_page(), "")
        self.card_tabs.tabBarClicked.connect(lambda index: setattr(self, "_about_first", index == 0))

        head = QHBoxLayout()
        head.addWidget(heading)
        head.addStretch(1)
        head.addWidget(self.add_button)
        head.addWidget(self.pick_button)
        tools = QHBoxLayout()
        for button in (self.up_button, self.down_button, self.remove_button):
            tools.addWidget(button)
        tools.addStretch(1)
        tools.addWidget(self.progress_label)  # under the list it counts
        title_row = QHBoxLayout()
        title_row.addWidget(self.card_title, 1)
        title_row.addWidget(self.card_english)
        self.card = QFrame()
        self.card.setObjectName("card")
        card = QVBoxLayout(self.card)
        card.setContentsMargins(12, 10, 12, 10)
        card.setSpacing(6)
        card.addWidget(self.hint)
        card.addLayout(title_row)
        card.addWidget(self.card_tabs, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(head)
        layout.addWidget(self.list, 1)
        layout.addLayout(tools)
        layout.addWidget(self.card, 1)
        self._show_selected()

    def _documents_page(self) -> QWidget:
        page = QWidget()
        bar = QHBoxLayout()
        for button in (self.add_document_button, self.open_document_button, self.remove_document_button):
            bar.addWidget(button)
        bar.addStretch(1)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(6)
        layout.addLayout(bar)
        layout.addWidget(self.documents, 1)
        return page

    # ------------------------------------------------------------------------------------------------ the rows

    def steps(self) -> list[dict]:
        """[{"title", "done", "documents", "kind", "ref"}] in display order: the steps, then the cross-cutting folders
        (blank titles left out)."""
        out = []
        for item in self._rows():
            if item.text().strip():
                kind = item.data(KIND)
                done = kind == "step" and item.checkState() == Qt.CheckState.Checked
                out.append({"title": item.text().strip(), "done": done, "documents": self._documents_of(item),
                            "kind": kind, "ref": item.data(REF) or ""})  # fmt: skip
        return out

    def refs(self) -> set[str]:
        """The catalog entries the task has already."""
        return {item.data(REF) for item in self._rows() if item.data(REF)}

    def set_steps(self, steps: list[dict]) -> None:
        """Replaces the list (not a change made by the user), folds the folders and selects the first step."""
        self.list.blockSignals(True)
        self.list.clear()
        folders = [step for step in steps if step.get("kind") == "folder"]
        for step in steps:
            if step.get("kind") != "folder":
                self.list.addItem(self._item(step["title"], step.get("done", False), step.get("documents", []),
                                             "step", step.get("ref", "")))  # fmt: skip
        if folders:
            self.list.addItem(header_item(FOLDERS))
        for step in folders:
            self.list.addItem(self._item(step["title"], False, step.get("documents", []), "folder", step.get("ref", "")))
        self.folders_open = False
        self.list.blockSignals(False)
        self._refresh()
        self.list.setCurrentRow(0)  # no row yet: nothing happens
        self._show_selected()

    def set_status_kind(self, kind: str) -> None:
        self.status_kind = kind
        self._refresh()

    def set_catalog(self, key: str) -> None:
        """The catalog of the chosen task type ("" = none): it decides whether stages can be picked."""
        self.catalog_key = key
        self.pick_button.setVisible(bool(key))
        self._show_selected()

    def append_missing(self, titles: list[str]) -> None:
        """Adds the titles that are not among the steps yet (the default steps of the task type)."""
        have = {logic.norm(step["title"]) for step in self.steps() if step["kind"] == "step"}
        new = [title for title in titles if logic.norm(title) not in have]
        for title in new:
            self.list.insertItem(self._block("step")[1], self._item(title, False, [], "step", ""))
        if new:
            self._edited()

    def add_entries(self, entries: list[catalog.Entry]) -> None:
        """Adds stages and folders chosen from the catalog, each where it belongs in the order of the guide (a
        step typed by hand keeps its place). They get no deadline: only the task has one."""
        if not entries:
            return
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
        """Opens the stage picker of the task type's catalog and adds what was chosen."""
        self.commit_edit()
        self.add_entries(stage_picker.choose(self, self.catalog_key, self.refs()))

    def remove(self) -> None:
        item = self._current()
        if item is not None:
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
    def _item(title: str, done: bool, documents: list[str], kind: str, ref: str) -> QListWidgetItem:
        item = QListWidgetItem(title)
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable
        if kind == "step":  # a folder is never done: it has no tick box
            item.setFlags(flags | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if done else Qt.CheckState.Unchecked)
        else:
            item.setFlags(flags)
        item.setData(KIND, kind)
        item.setData(REF, ref or "")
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

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Space or Enter on the group title folds or unfolds it."""
        keys = (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if watched is self.list and event.type() == QEvent.Type.KeyPress and event.key() in keys:
            current = self.list.currentItem()
            if current is not None and current.data(KIND) == HEADER:
                self.toggle_folders()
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

    def remove_document(self) -> None:
        """Unlinks the selected document or folder from the selected row (the file itself stays where it is)."""
        item, row = self._current(), self.documents.currentRow()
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
        """The card of the selected row: its title, what the guide asks for in it and its documents."""
        item = self._current()
        entry = catalog.entry(item.data(REF)) if item is not None else None
        self.hint.setVisible(item is None)
        self.hint.setText(
            "יש לבחור שלב כדי לצרף לו מסמכים ותיקיות" if self._rows()
            else "אפשר לבחור שלבים ותיקיות מהמדריך של סוג המשימה, או להוסיף שלב" if self.catalog_key
            else "יש להוסיף שלב כדי לצרף לו מסמכים ותיקיות"
        )  # fmt: skip
        for widget in (self.card_title, self.card_english, self.card_tabs):
            widget.setVisible(item is not None)
        self.card_english.setText(widgets.ltr(entry.english) if entry is not None else "")
        self.card_tabs.setTabVisible(0, entry is not None)
        if entry is not None:
            self.card_tabs.setTabText(0, "מה שומרים בה" if entry.folder else "מה נדרש בשלב")
            self.about.setHtml(stage_picker.details(item.data(REF), full=False))
            self.card_tabs.setCurrentIndex(0 if self._about_first else 1)
        self._show_documents()
        self._refresh()

    def _show_documents(self) -> None:
        """Lists the documents of the selected row, as the locations that were saved (nothing is looked up)."""
        documents = self._documents_of(self._current())
        self.documents.clear()
        for path in documents:
            row = QListWidgetItem(widgets.path_text(path))
            row.setData(LOCATION, path)
            row.setToolTip(widgets.path_text(path))
            row.setSizeHint(QSize(0, ROW_HEIGHT))
            self.documents.addItem(row)
        self.card_tabs.setTabText(1, f"מסמכים ותיקיות ({len(documents)})")
        self._update_buttons()

    def _edited(self) -> None:
        self.touched = True
        self._refresh()
        self.changed.emit()

    def _refresh(self) -> None:
        """The progress (of the steps only), the group title and the folded rows, the card title, the buttons."""
        steps = [step for step in self.steps() if step["kind"] == "step"]
        done = sum(step["done"] for step in steps)
        percent = logic.progress(done, len(steps), self.status_kind)
        if steps:
            self.progress_label.setText(f"הושלמו {done} מתוך {len(steps)} ({percent}%)")
        else:
            self.progress_label.setText(f"אין שלבים: התקדמות לפי הסטטוס ({percent}%)")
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
            self.card_title.setText(item.text().strip() or NEW_STEP)
        self._update_buttons()

    def _update_buttons(self, *_) -> None:
        item = self._current()
        row = self.list.row(item) if item is not None else -1
        first, end = self._block(item.data(KIND)) if item is not None else (0, 0)
        self.remove_button.setEnabled(item is not None)
        self.up_button.setEnabled(item is not None and row - 1 >= first)
        self.down_button.setEnabled(item is not None and row + 1 < end)
        self.add_document_button.setEnabled(item is not None)
        for button in (self.open_document_button, self.remove_document_button):
            button.setEnabled(self.documents.currentRow() >= 0)
