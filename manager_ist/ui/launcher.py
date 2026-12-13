"""The workspace launcher: the first screen of every start.

Remembered workspaces are plain text here. Nothing about them is checked, opened or listed while this window is
built or shown (spec section 8); only an explicit click on an entry, "open" or "create" touches the file system,
and the check of a chosen folder runs in a worker thread so a dead network drive cannot freeze the window.
"""

from __future__ import annotations

import os
import traceback

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from manager_ist import APP_NAME, db, excel, logic, workspace
from manager_ist.repo import UserError
from manager_ist.ui import login_dialog, widgets
from manager_ist.ui.app import COLORS, icon, resource_path, theme_name, toggle_theme
from manager_ist.ui.widgets import LtrLabel, LtrLineEdit, ltr

PATH_ROLE = Qt.ItemDataRole.UserRole
BACKUP_FILTER = "קובצי גיבוי (*.db)"


def _confirm_warnings(parent: QWidget, path: str, question: str) -> bool:
    """Shows the path warnings (network drive, cloud-synced folder). True when there are none or the user
    insists; the default answer is to cancel."""
    warnings = workspace.path_warnings(path)
    if not warnings:
        return True
    text = f"{ltr(path)}\n\n" + "\n\n".join(warnings) + f"\n\n{question}"
    return widgets.ask(parent, text, yes="המשך בכל זאת", no="ביטול")


class CreateDialog(QDialog):
    """Parent folder and name of a new workspace. Problems are shown inside the dialog, which stays open."""

    TITLE, ACTION = "יצירת מנהל משימות חדש", "יצירה"
    QUESTION = "ליצור את סביבת העבודה כאן בכל זאת?"  # asked when the place is a network or cloud folder

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setWindowTitle(self.TITLE)
        self.setMinimumWidth(580)
        self.created: workspace.Workspace | None = None  # set when the workspace was created
        self.folder = LtrLineEdit(workspace.safe_start_dir(None))
        self.name = QLineEdit()
        self.name.setPlaceholderText("למשל: משימות הצוות")
        self.target = LtrLabel()
        self.problem = QLabel()
        self.problem.setObjectName("error")
        self.problem.setTextFormat(Qt.TextFormat.PlainText)
        self.problem.setWordWrap(True)
        self.problem.hide()
        browse = QPushButton("עיון...")
        browse.clicked.connect(self._browse)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(browse)
        form = QFormLayout()
        form.setSpacing(12)
        form.addRow("תיקיית אב:", folder_row)
        form.addRow("שם סביבת העבודה:", self.name)
        form.addRow("תיווצר בתיקייה:", self.target)
        buttons = QDialogButtonBox()
        create = buttons.addButton(self.ACTION, QDialogButtonBox.ButtonRole.AcceptRole)
        create.setObjectName("primary")
        create.setDefault(True)
        buttons.addButton("ביטול", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addLayout(form)
        layout.addWidget(self.problem)
        layout.addStretch(1)  # a larger window gives the extra room to the empty space, not to the message
        layout.addWidget(buttons)
        self.folder.textChanged.connect(self._update_target)
        self.name.textChanged.connect(self._update_target)
        self.name.setFocus()

    def _browse(self) -> None:
        chosen = widgets.pick_folder(self, "בחירת תיקיית אב", self.folder.text().strip() or None)
        if chosen:
            self.folder.setText(chosen)

    def _update_target(self) -> None:
        folder, name = self.folder.text().strip(), self.name.text().strip()
        self.target.setText(os.path.join(folder, name) if folder and name else "")
        self.problem.hide()

    def accept(self) -> None:
        folder, name = self.folder.text().strip(), self.name.text().strip()
        if not folder or not name:
            self._show_problem("יש לבחור תיקיית אב ולהזין שם לסביבת העבודה")
            return
        if not _confirm_warnings(self, os.path.join(folder, name), self.QUESTION):
            return
        try:
            # the file-system questions about the chosen place (a dead network drive can take minutes) go to a
            # worker thread; the dialog stays painted. Only then the creation itself runs.
            checked = widgets.run_and_wait(self, workspace.check_new_workspace, folder, name)
            self.created = self._make(folder, name, checked)
        except UserError as e:
            self._show_problem(str(e))
            return
        self._create_workbook()
        super().accept()

    def _make(self, folder: str, name: str, checked: tuple) -> workspace.Workspace:
        """Creates and opens the new workspace (the quick work of a new, empty database, here on the GUI thread)."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return workspace.create_workspace(folder, name, checked)
        finally:
            QApplication.restoreOverrideCursor()

    def _create_workbook(self) -> None:
        """The new workspace gets its (still empty) Excel workbook at once. The folder is new or was empty, so no
        file is overwritten. Excel file work runs in a worker thread; a failure is reported but does not undo the
        workspace: the workbook can be created later from the export menu."""
        try:
            widgets.run_and_wait(self, excel.refresh_workbook, self.created, [])
        except (UserError, OSError) as e:
            widgets.error(
                self,
                f"סביבת העבודה נוצרה, אבל חוברת האקסל שלה לא נוצרה: {e}\n\n"
                "אפשר ליצור אותה בהמשך דרך תפריט הייצוא, בפעולה ״רענון חוברת העבודה״.",
            )

    def _show_problem(self, text: str) -> None:
        self.problem.setText(text)
        self.problem.show()


class RestoreDialog(CreateDialog):
    """Restore from a backup: what the file holds, then the parent folder and the name of the NEW workspace.

    Reading, copying and checking the backup run in a worker thread. The backup, and the workspace it came from,
    are never changed: the new workspace is a copy in a new folder.
    """

    TITLE, ACTION = "שחזור מגיבוי", "שחזור"
    QUESTION = "לשחזר את סביבת העבודה כאן בכל זאת?"

    def __init__(self, backup: workspace.BackupInfo, parent: QWidget | None = None):
        super().__init__(parent)
        self.backup = backup
        self.name.setText(logic.safe_folder_name(f"{backup.name} משוחזר", 80))
        self.layout().insertWidget(0, self._summary())

    def _summary(self) -> QWidget:
        """The card that says what the backup holds (the user's own text is shown as typed)."""
        backup = self.backup
        tasks = "אין משימות" if not backup.tasks else "משימה אחת" if backup.tasks == 1 else f"{backup.tasks} משימות"
        if backup.archived:
            tasks += f", מהן {backup.archived} בארכיון"
        details = [
            ("קובץ הגיבוי:", LtrLabel(str(backup.path))),
            ("השם בגיבוי:", self._value(backup.name or "ללא שם")),
            ("מספר משימות:", self._value(tasks)),
            ("תאריך הקובץ:", self._value(f"‏{backup.modified:%d/%m/%Y %H:%M}" if backup.modified else "לא ידוע")),
        ]
        note = "תיווצר סביבת עבודה חדשה בתיקייה חדשה, עם עותק של הגיבוי. הגיבוי עצמו וסביבת העבודה שממנה נלקח לא ישתנו."
        if backup.version < db.USER_VERSION:
            details.append(("גרסת מבנה:", self._value(f"{backup.version} (הנוכחית: {db.USER_VERSION})")))
            note += (
                " גרסת המבנה של הגיבוי ישנה, ולכן היא תעודכן כשסביבת העבודה החדשה תיפתח; עותק של המצב הקודם יישמר "
                "בתיקיית backups שלה."
            )
        if backup.formats:
            note += (
                " קבצי הפורמטים של השלבים אינם נשמרים בגיבוי (רק שמותיהם): כדי שיהיו זמינים, יש להעתיק את תיקיית "
                "פורמטים מסביבת העבודה המקורית אל התיקייה החדשה."
            )
        form = QFormLayout()
        form.setSpacing(8)
        for label, value in details:
            form.addRow(label, value)
        note = QLabel(note)
        note.setObjectName("muted")
        note.setWordWrap(True)
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.addLayout(form)
        layout.addWidget(note)
        return card

    @staticmethod
    def _value(text: str) -> QLabel:
        label = QLabel(widgets.one_line(text))
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter)
        return label

    def _make(self, folder: str, name: str, checked: tuple) -> workspace.Workspace:
        widgets.run_and_wait(self, workspace.restore_backup, self.backup.path, checked)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return workspace.open_restored(checked)
        finally:
            QApplication.restoreOverrideCursor()

    def _create_workbook(self) -> None:
        """A restored workspace gets no empty workbook (it would not match the tasks): "רענון חוברת העבודה" makes it."""


def _recent_row(entry: dict, on_remove) -> QWidget:
    """One remembered workspace: name, path (left to right) and the fixed status text 'not checked'."""
    name = QLabel(entry["name"])
    name.setTextFormat(Qt.TextFormat.PlainText)  # a workspace called "<b>x</b>" is listed as typed
    name.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter)
    name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    font = name.font()
    font.setBold(True)
    name.setFont(font)
    path = LtrLabel(entry["path"])
    path.setObjectName("muted")
    status = QLabel("לא נבדק")
    status.setObjectName("chip")
    remove = QToolButton()
    remove.setIcon(icon("x"))
    remove.setToolTip("הסרה מהרשימה")
    remove.clicked.connect(on_remove)
    for label in (name, path, status):  # a click on the text selects / opens the row (the path label would eat it)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    texts = QVBoxLayout()
    texts.setSpacing(2)
    texts.addWidget(name)
    texts.addWidget(path)
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(8, 6, 8, 6)
    layout.setSpacing(8)
    layout.addLayout(texts, 1)
    layout.addWidget(status, 0, Qt.AlignmentFlag.AlignVCenter)
    layout.addWidget(remove, 0, Qt.AlignmentFlag.AlignVCenter)
    return row


class LauncherWindow(QWidget):
    """Create or open a workspace, or reopen a recent one. Emits `workspace_opened(Workspace)`."""

    workspace_opened = Signal(object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)
        self.resize(1100, 700)
        self.setMinimumSize(800, 560)
        self._check_id = 0  # the folder check in progress; cancelling changes it, so a late result is ignored

        logo = QLabel()
        logo.setPixmap(QIcon(str(resource_path("app.ico"))).pixmap(128, 128))
        title = QLabel(APP_NAME)
        title.setObjectName("title")
        subtitle = QLabel("ניהול משימות ופרויקטים")
        subtitle.setObjectName("muted")
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute  # always the right edge, as in Hebrew
        title.setAlignment(right)
        subtitle.setAlignment(right)
        names = QVBoxLayout()
        names.addStretch(1)
        names.addWidget(title)
        names.addWidget(subtitle)
        names.addStretch(1)
        header = QHBoxLayout()
        header.setSpacing(16)
        header.addStretch(1)
        header.addWidget(logo)  # right-to-left: the icon is on the right, the name next to it
        header.addLayout(names)
        header.addStretch(1)
        self.theme_button = QPushButton()
        self.theme_button.setObjectName("flat")
        self.theme_button.setToolTip("מעבר בין צבעי התוכנה הבהירים לאפור כהה")
        self.theme_button.clicked.connect(self._switch_theme)
        header.addWidget(self.theme_button, 0, Qt.AlignmentFlag.AlignTop)
        footer = QLabel("הנתונים נשמרים במחשב זה בלבד. התוכנה אינה מתחברת לאינטרנט.")
        footer.setObjectName("muted")
        footer.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self.content = QWidget()  # everything the busy state disables
        cards = QHBoxLayout(self.content)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(16)
        cards.addWidget(self._actions_card())
        cards.addWidget(self._recents_card(), 1)

        self.busy = QFrame()
        self.busy.setObjectName("card")
        self.busy.hide()
        bar = QProgressBar()
        bar.setRange(0, 0)  # busy indicator
        cancel = QPushButton("ביטול")
        cancel.clicked.connect(self.cancel_check)
        busy_row = QHBoxLayout(self.busy)
        busy_row.setContentsMargins(16, 12, 16, 12)
        busy_row.addWidget(QLabel("בודק את התיקייה..."))
        busy_row.addWidget(bar, 1)
        busy_row.addWidget(cancel)

        column = QWidget()
        column.setMaximumWidth(1000)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.addLayout(header)
        layout.addSpacing(8)
        layout.addWidget(self.content, 1)
        layout.addWidget(self.busy)
        layout.addWidget(footer)
        centered = QHBoxLayout()  # the column grows with the window up to its maximum width
        centered.addStretch(1)
        centered.addWidget(column, 10)
        centered.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(32, 24, 32, 16)
        outer.addStretch(1)
        outer.addLayout(centered, 10)
        outer.addStretch(1)

        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.cancel_check)
        delete = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.recent_list)
        delete.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete.activated.connect(self._remove_selected)
        self.refresh_theme()
        widgets.fit_to_screen(self)

    # ------------------------------------------------------------------ building

    def _actions_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(340)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        heading = QLabel("התחלה")
        heading.setObjectName("subheading")
        layout.addWidget(heading)
        self.create_button = self._tile("יצירת מנהל משימות חדש", "folder-plus", self.create_workspace)
        self.open_button = self._tile("פתיחת מנהל משימות קיים", "folder-open", self.open_existing)
        self.restore_button = self._tile("שחזור מגיבוי...", "restore", self.restore_backup)
        self.probe_button = self._tile("בדיקת תיקייה משותפת", "server", self.probe_folder)
        for button in (self.create_button, self.open_button, self.restore_button, self.probe_button):
            layout.addWidget(button)
        layout.addStretch(1)
        return card

    @staticmethod
    def _tile(text: str, icon_name: str, handler) -> QPushButton:
        tile = QPushButton(text)
        tile.setObjectName("tile")
        tile.setIcon(icon(icon_name, COLORS["accent"]))
        tile.setProperty("icon_name", icon_name)  # to draw it again when the theme changes
        tile.clicked.connect(handler)
        return tile

    def _recents_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        self.recent_list = QListWidget()
        self.recent_list.itemActivated.connect(lambda item: self._open_folder(item.data(PATH_ROLE)))
        self.empty_label = QLabel("עדיין אין סביבות עבודה אחרונות")
        self.empty_label.setObjectName("muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.clear_button = QPushButton("ניקוי הרשימה")
        self.clear_button.setObjectName("flat")
        self.clear_button.clicked.connect(self._clear_history)
        heading = QLabel("סביבות עבודה אחרונות")
        heading.setObjectName("subheading")
        header = QHBoxLayout()
        header.addWidget(heading, 1)
        header.addWidget(self.clear_button)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        layout.addLayout(header)
        layout.addWidget(self.recent_list, 1)
        layout.addWidget(self.empty_label, 1)
        return card

    # ------------------------------------------------------------------ recents (text only)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._theme != theme_name():
            self.refresh_theme()  # the theme was switched in the window of a workspace
        self.reload_recents()  # after a workspace was closed the list has changed

    def _switch_theme(self) -> None:
        toggle_theme(QApplication.instance())
        self.refresh_theme()

    def refresh_theme(self) -> None:
        """Draws the icons again in the colours of the current theme (the stylesheet changes by itself)."""
        self._theme = theme_name()
        dark = self._theme == "dark"
        self.theme_button.setText("מצב בהיר" if dark else "מצב כהה")
        self.theme_button.setIcon(icon("sun" if dark else "moon", COLORS["muted"]))
        for tile in (self.create_button, self.open_button, self.restore_button, self.probe_button):
            tile.setIcon(icon(tile.property("icon_name"), COLORS["accent"]))
        self.reload_recents()  # the remove buttons of the rows

    def reload_recents(self) -> None:
        """Redraws the remembered workspaces from the settings file, keeping the selected entry selected.
        Pure text: nothing is checked."""
        current = self.recent_list.currentItem()
        kept_path = current.data(PATH_ROLE) if current else None
        kept_row = max(self.recent_list.currentRow(), 0)
        self.recent_list.clear()
        recents = workspace.load_recents()
        for entry in recents:
            item = QListWidgetItem()
            item.setData(PATH_ROLE, entry["path"])
            item.setToolTip(entry["path"])
            row = _recent_row(entry, lambda _checked=False, p=entry["path"]: self._remove_recent(p))
            item.setSizeHint(row.sizeHint())
            self.recent_list.addItem(item)
            self.recent_list.setItemWidget(item, row)
        if recents:
            paths = [entry["path"] for entry in recents]
            self.recent_list.setCurrentRow(paths.index(kept_path) if kept_path in paths else min(kept_row, len(paths) - 1))
        self.recent_list.setVisible(bool(recents))
        self.empty_label.setVisible(not recents)
        self.clear_button.setEnabled(bool(recents))

    def _remove_recent(self, path: str) -> None:
        workspace.remove_recent(path)
        self.reload_recents()

    def _remove_selected(self) -> None:
        item = self.recent_list.currentItem()
        if item is not None:
            self._remove_recent(item.data(PATH_ROLE))

    def _clear_history(self) -> None:
        if widgets.ask(self, "להסיר את כל הרשימה? התיקיות עצמן לא יימחקו.", yes="ניקוי הרשימה", no="ביטול"):
            workspace.clear_recents()
            self.reload_recents()

    # ------------------------------------------------------------------ the four actions

    def create_workspace(self) -> None:
        dialog = CreateDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._opened(dialog.created)

    def open_existing(self) -> None:
        folder = widgets.pick_folder(self, "בחירת תיקיית סביבת עבודה")
        if folder:
            self._open_folder(folder)

    def restore_backup(self) -> None:
        """Choose a backup file, look into it (worker thread) and ask where the new workspace goes. The file dialog
        starts in the backups folder of the last workspace: its path is only passed on as text (a network drive is
        replaced by the user's folder, as in every dialog), the folder itself is not touched here."""
        recents = workspace.load_recents()
        start = os.path.join(recents[0]["path"], workspace.BACKUP_DIR) if recents else None
        path = widgets.pick_open_file(self, "בחירת קובץ גיבוי", BACKUP_FILTER, start)
        if not path:
            return
        try:
            backup = widgets.run_and_wait(self, workspace.read_backup, path)
        except UserError as e:
            widgets.error(self, f"{e}\n\n{ltr(path)}")
            return
        dialog = RestoreDialog(backup, self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()  # a closed dialog is not kept as a hidden child of the launcher
        if accepted:
            self._opened(dialog.created)

    def probe_folder(self) -> None:
        """The shared-folder probe: it touches the file system only when the user runs it inside its own dialog."""
        from manager_ist.ui.probe_dialog import ProbeDialog

        dialog = ProbeDialog(self)
        dialog.exec()
        dialog.deleteLater()  # a closed probe is not kept as a hidden child of the launcher

    def _open_folder(self, path: str) -> None:
        """Checks the folder in a worker thread (busy bar, cancellable), then opens it on the GUI thread."""
        if not _confirm_warnings(self, path, "לפתוח את סביבת העבודה בכל זאת?"):
            return
        self._set_busy(True)
        self._check_id += 1
        check = self._check_id
        widgets.run_in_worker(
            workspace.check_workspace,
            path,
            on_done=lambda _result: self._check_done(check, path),
            on_error=lambda exc: self._check_failed(check, exc),
            parent=self,
        )

    def _check_done(self, check: int, path: str) -> None:
        if check != self._check_id:
            return  # cancelled meanwhile
        self._set_busy(False)
        try:
            opened = workspace.open_workspace(path)
        except Exception as e:  # a UserError, or something unexpected: the user always gets a message
            self._report(e)
            return
        self._opened(opened)

    def _check_failed(self, check: int, exc: Exception) -> None:
        if check != self._check_id:
            return
        self._set_busy(False)
        self._report(exc)

    def _report(self, exc: Exception) -> None:
        """A UserError has its own Hebrew text; anything else gets a general message with the technical details."""
        if isinstance(exc, UserError):
            widgets.error(self, str(exc))
        else:
            details = "".join(traceback.format_exception(exc))
            widgets.error(self, "לא ניתן לפתוח את סביבת העבודה שנבחרה", details=details)

    def cancel_check(self) -> None:
        """Stops waiting for the folder check; its result, if it ever arrives, is ignored."""
        if not self.busy.isHidden():
            self._check_id += 1
            self._set_busy(False)

    def _set_busy(self, busy: bool) -> None:
        self.content.setEnabled(not busy)
        self.busy.setVisible(busy)

    def _opened(self, opened: workspace.Workspace) -> None:
        """Remembers a workspace that was created or opened and hands it over."""
        try:
            name = opened.name  # the first read of the database: a damaged one fails here, after every check
        except Exception as e:
            opened.close()
            self._report(e)
            return
        workspace.add_recent(name, str(opened.folder))
        if opened.upgrade_copy:
            widgets.say(
                self,
                "סביבת העבודה עודכנה לגרסה הנוכחית של התוכנה. עותק של המצב הקודם נשמר בתיקיית backups "
                f"בשם {widgets.ltr(opened.upgrade_copy.name)} (הוא אינו ברשימת הגיבויים בהגדרות, ולא יימחק). "
                "גרסאות ישנות של התוכנה לא יוכלו עוד לפתוח את סביבת העבודה.",
            )
        if not login_dialog.log_in(opened, self):  # with codes, nothing of the workspace shows before one is typed
            opened.close()
            return
        self.workspace_opened.emit(opened)
