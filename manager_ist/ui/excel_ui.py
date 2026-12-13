"""Dialogs of the Excel features: export, workbook refresh, the two templates, the import wizard and the menu of
the "הוספת משימה" buttons.

Files are read and written in worker threads. `widgets.run_and_wait` waits for one with a busy cursor and the window
disabled, so a slow or dead drive never freezes the screen and nothing else can be started meanwhile. Checking
the rows and saving them (the repository connection) always happens on the GUI thread.
"""

from __future__ import annotations

import contextlib
from collections import Counter
from datetime import date

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QRadioButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from manager_ist import excel, logic
from manager_ist.repo import Repo, UserError
from manager_ist.ui import widgets
from manager_ist.ui.app import COLORS, DEADLINE_COLORS, icon
from manager_ist.ui.context import AppContext
from manager_ist.ui.widgets import LtrLabel, ltr

EXCEL_FILTER = "קובצי Excel (*.xlsx)"
ROW_STATUS_TEXT = {"ok": "תקין", "error": "שגיאה", "duplicate": "כפילות"}


def _row_color(status: str) -> str:
    """Background of a preview row: green for fine, orange for a duplicate, red for a mistake."""
    return {
        "ok": DEADLINE_COLORS[logic.DEADLINE_OK][2],
        "duplicate": DEADLINE_COLORS[logic.DEADLINE_SOON][2],
        "error": COLORS["danger_soft"],
    }[status]


LOOKUP_PLURALS = {
    "person": "אנשים",
    "task_type": "סוגי משימות",
    "subject": "נושאים",
    "subtopic": "תתי־נושאים",
    "project": "פרויקטים",
}


# --------------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------------


def _fail(parent, exc: Exception) -> None:
    """Show a Hebrew UserError as it is; any other file-system error as a generic message with its details."""
    if isinstance(exc, UserError):
        widgets.error(parent, str(exc))
    else:
        widgets.error(parent, "הפעולה נכשלה. אפשר לראות את הפרטים הטכניים בלחיצה על הצגת פרטים", repr(exc))


def _write_file(parent, path: str, fn, *args) -> bool:
    """Run `fn(path, *args)` (a function that writes an Excel file) in a worker. False after showing why not."""
    try:
        widgets.run_and_wait(parent, fn, path, *args)
    except (excel.WorkbookLocked, PermissionError):
        widgets.error(
            parent,
            f"לא ניתן לכתוב את הקובץ:\n{ltr(path)}\n\nייתכן שהוא פתוח ב־Excel או שאין הרשאת כתיבה בתיקייה. "
            "סגרו את הקובץ ונסו שוב. הנתונים ביישום לא נפגעו.",
        )
    except (UserError, OSError) as e:
        _fail(parent, e)
    else:
        return True
    return False


def _count_tasks(n: int) -> str:
    return "משימה אחת" if n == 1 else f"{n} משימות"


def _lookups_text(lookups: dict[str, list[str]]) -> str:
    """One line per kind, e.g. 'אנשים (7): דנה, יואב, מיכל, נועה, אורי ועוד 2' (at most five names are listed)."""
    lines = []
    for table, names in lookups.items():
        more = f" ועוד {len(names) - 5}" if len(names) > 5 else ""
        lines.append(f"{LOOKUP_PLURALS[table]} ({len(names)}): {', '.join(names[:5])}{more}")
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------------
# Export, refresh, template
# --------------------------------------------------------------------------------------------------


def export_tasks_dialog(ctx: AppContext, parent, filtered: bool) -> None:
    """Save the tasks (the filtered ones, or all that are not archived) to an Excel file the user picks."""
    rows = ctx.filtered() if filtered else [t for t in ctx.tasks() if not t.archived]
    if not rows:
        widgets.say(parent, "אין משימות התואמות לסינון הנוכחי" if filtered else "אין משימות לייצוא")
        return
    _export_rows(ctx, parent, rows, f"{'משימות מסוננות' if filtered else 'משימות'} {date.today():%Y-%m-%d}")


def export_selected_dialog(ctx: AppContext, parent, rows: list[logic.TaskRow]) -> None:
    """Save the tasks the user selected (archived ones too: they were asked for by name) to an Excel file, to share
    them. One task is offered under its own title."""
    if not rows:
        return
    one = logic.safe_folder_name(rows[0].title, 60) if len(rows) == 1 else ""
    _export_rows(ctx, parent, rows, one or f"משימות שנבחרו {date.today():%Y-%m-%d}")


def _export_rows(ctx: AppContext, parent, rows: list[logic.TaskRow], name: str) -> None:
    path = widgets.pick_save_file(parent, "ייצוא משימות ל־Excel", EXCEL_FILTER, f"{name}.xlsx")
    if not path:
        return
    data = excel.export_rows(ctx.repo, rows)
    if _write_file(parent, path, excel.write_tasks_workbook, data):
        widgets.say(parent, f"הקובץ נשמר:\n{ltr(path)}\n\nמספר המשימות: {len(rows)}")


WORKBOOK_FOR_ALL_TEXT = (
    "חוברת העבודה כוללת את כל המשימות של סביבת העבודה, ולכן היא מתרעננת רק על ידי ראש הענף של העץ כולו. "
    "רענון שלה מתצוגה חלקית היה מחליף אותה בנתונים חלקיים, ולכן הוא אינו זמין לכם."
)


def refresh_workbook_dialog(ctx: AppContext, parent) -> None:
    """Rewrite the workspace workbook from the database. Never overwrites a workbook changed outside silently.
    A user who is not shown every task (org.py) cannot: the workbook holds all tasks, and would be made from a part."""
    if not ctx.sees_everything():
        widgets.say(parent, WORKBOOK_FOR_ALL_TEXT)
        return
    _refresh(ctx, parent, excel.export_rows(ctx.repo, ctx.tasks()), overwrite=False)


def _refresh(ctx: AppContext, parent, rows: list[dict], overwrite: bool) -> None:
    ws = ctx.workspace
    try:
        widgets.run_and_wait(parent, excel.refresh_workbook, ws, rows, overwrite)
    except excel.WorkbookModifiedExternally:
        choice = widgets.choose(
            parent,
            "החוברת שונתה מחוץ ליישום מאז הרענון האחרון.\n\n"
            "ייבוא השינויים: נפתח אשף הייבוא על הקובץ הקיים, ושום דבר לא נדרס.\n"
            "דריסה: הקובץ יוחלף בנתוני היישום ושינויי ה־Excel ילכו לאיבוד.\n"
            "ביטול: לא ייעשה דבר.",
            ["ייבוא השינויים", "דריסה", "ביטול"],
            default=2,
        )
        if choice == 0:
            ImportWizard(ctx.repo, parent, project=False, path=str(ws.workbook_path)).exec()
        elif choice == 1:
            _refresh(ctx, parent, rows, overwrite=True)
    except excel.WorkbookLocked:
        with contextlib.suppress(UserError):  # workspace.json only remembers the flag; the message matters more
            ws.mark_workbook_stale()
        widgets.error(parent, "חוברת העבודה פתוחה ב־Excel. הנתונים נשמרו; סגרו את הקובץ ורעננו שוב")
    except (UserError, OSError) as e:
        _fail(parent, e)
    else:
        widgets.say(parent, f"חוברת העבודה רועננה:\n{ltr(ws.workbook_path)}")


def _save_template(ctx: AppContext, parent, title: str, name: str, write) -> None:
    """Ask where to save, then write a template with `write` (listing the statuses and priorities of the workspace)."""
    path = widgets.pick_save_file(parent, title, EXCEL_FILTER, name)
    if not path:
        return
    statuses = [s["name"] for s in ctx.repo.list_items("status")]
    priorities = [p["name"] for p in ctx.repo.list_items("priority")]
    if _write_file(parent, path, write, statuses, priorities):
        widgets.say(parent, f"התבנית נשמרה:\n{ltr(path)}")


def save_import_template_dialog(ctx: AppContext, parent) -> None:
    """Save the documented Excel template for importing a project with its tasks."""
    _save_template(
        ctx, parent, "שמירת תבנית לייבוא פרויקט", "תבנית ייבוא פרויקט.xlsx", excel.write_project_template
    )


def save_tasks_template_dialog(ctx: AppContext, parent) -> None:
    """Save the documented Excel template for a list of tasks (the file to fill in and upload)."""
    _save_template(
        ctx, parent, "שמירת תבנית לרשימת משימות", "תבנית רשימת משימות.xlsx", excel.write_tasks_template
    )


IMPORT_TASKS_TEXT = "העלאת רשימת משימות מקובץ Excel…"  # also the item of the "ייבוא" menu
TASKS_TEMPLATE_TEXT = "הורדת תבנית לרשימת משימות…"


def add_task_menu(ctx: AppContext, parent: QWidget, menu: QMenu) -> QMenu:
    """Fills `menu`, the menu of the "הוספת משימה" buttons, with its three actions in this order: a new task, a
    list of tasks from an Excel file, the template of such a list. (A page fills its menu only when it first opens.)"""
    menu.addAction(icon("plus"), "משימה חדשה", lambda: ctx.edit_task(None, parent))
    menu.addAction(icon("file-import"), IMPORT_TASKS_TEXT, lambda: import_tasks_dialog(ctx, parent))
    menu.addAction(icon("file-export"), TASKS_TEMPLATE_TEXT, lambda: save_tasks_template_dialog(ctx, parent))
    return menu


# --------------------------------------------------------------------------------------------------
# The import wizard
# --------------------------------------------------------------------------------------------------


class ImportWizard(QDialog):
    """Three steps: file and sheet, column mapping, preview and approval. Nothing is written before the last.

    `project=True` imports a project template (sheets 'פרויקט' and 'משימות') instead of a task list. Reading
    the file runs in a worker thread; checking and saving the rows run on the GUI thread.
    """

    PREVIEW_ROWS = 500
    STEPS = ("שלב 1 מתוך 3: בחירת הקובץ", "שלב 2 מתוך 3: התאמת העמודות", "שלב 3 מתוך 3: בדיקה ואישור")

    def __init__(self, repo: Repo, parent: QWidget | None, project: bool, path: str):
        super().__init__(parent)
        self.repo, self.project, self.path = repo, project, path
        self.sheets: dict = {}  # sheet name -> (headers, rows) of the chosen file
        self.mapping: dict[str, int | None] = {}
        self.results: list[excel.RowResult] = []
        self.to_import = 0
        self.project_name = self.project_folder = ""
        self.setWindowTitle("ייבוא פרויקט מ־Excel" if project else "ייבוא משימות מ־Excel")
        self.setWindowFlags(  # minimize, maximize and close buttons, freely resizable (DESIGN section 7)
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.resize(920, 620)  # the layout sets the minimum size: the content is never clipped
        self.heading = QLabel()
        self.heading.setObjectName("subheading")
        self.pages = QStackedWidget()
        for page in (self._file_page(), self._mapping_page(), self._preview_page()):
            self.pages.addWidget(page)
        self.back_button = QPushButton("חזרה")
        self.next_button = QPushButton("הבא")
        self.next_button.setObjectName("primary")
        self.next_button.setEnabled(False)  # until the file has been read
        self.import_button = QPushButton("ייבוא")
        self.import_button.setObjectName("primary")
        cancel = QPushButton("ביטול")
        for button in (self.back_button, cancel):
            button.setAutoDefault(False)
        self.back_button.clicked.connect(lambda: self._go(self.pages.currentIndex() - 1))
        self.next_button.clicked.connect(self._next)
        self.import_button.clicked.connect(self._import)
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        for button in (self.next_button, self.import_button, self.back_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self.heading)
        layout.addWidget(self.pages, 1)
        layout.addLayout(buttons)
        self._go(0)
        widgets.fit_to_screen(self)

    # ------------------------------------------------------------------ building the pages

    def _file_page(self) -> QWidget:
        page = QWidget()
        self.file_label = LtrLabel(self.path)
        choose = QPushButton("בחירת קובץ אחר...")
        choose.setAutoDefault(False)  # Enter goes on to the next step, it does not reopen the file picker
        choose.clicked.connect(self.choose_file)
        self.sheet_combo = QComboBox()
        self.sheet_combo.setMinimumWidth(260)
        self.file_info = QLabel()
        self.file_info.setWordWrap(True)
        self.file_info.setTextFormat(Qt.TextFormat.PlainText)
        hint = QLabel(
            "השורה הראשונה בגיליון צריכה להכיל את שמות העמודות. לפני שמשהו נשמר תוצג תצוגה מקדימה, "
            "והייבוא יתבצע רק לאחר אישור שלכם."
        )
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        file_row = QHBoxLayout()
        file_row.addWidget(self.file_label, 1)
        file_row.addWidget(choose)
        self.sheet_row = QWidget()
        sheet_layout = QHBoxLayout(self.sheet_row)
        sheet_layout.setContentsMargins(0, 0, 0, 0)
        sheet_layout.addWidget(QLabel("גיליון:"))
        sheet_layout.addWidget(self.sheet_combo)
        sheet_layout.addStretch(1)
        self.sheet_row.setVisible(not self.project)
        layout = QVBoxLayout(page)
        layout.setSpacing(12)
        layout.addWidget(hint)
        layout.addLayout(file_row)
        layout.addWidget(self.sheet_row)
        layout.addWidget(self.file_info)
        layout.addStretch(1)
        return page

    def _mapping_page(self) -> QWidget:
        page = QWidget()
        hint = QLabel(
            "לכל שדה בחרו את העמודה המתאימה בקובץ. העמודות זוהו לפי הכותרות שלהן, ואפשר לשנות. "
            "שדה שלא נבחרה לו עמודה יישאר ריק."
        )
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        fields = [f for f in excel.IMPORT_FIELDS if not (self.project and f[0] == "project")]
        self.combos: dict[str, QComboBox] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        per_column = (len(fields) + 1) // 2
        for i, (key, header) in enumerate(fields):
            combo = self.combos[key] = QComboBox()
            combo.setMinimumWidth(190)
            label = QLabel(f"{header} (חובה)" if key == "title" else header)
            column = 2 * (i // per_column)
            grid.addWidget(label, i % per_column, column)
            grid.addWidget(combo, i % per_column, column + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        layout = QVBoxLayout(page)
        layout.setSpacing(12)
        layout.addWidget(hint)
        layout.addLayout(grid)
        layout.addStretch(1)
        return page

    def _preview_page(self) -> QWidget:
        page = QWidget()
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["שורה", "מצב", "שם המשימה", "הודעות"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(2, 260)
        self.preview_note = QLabel()
        self.preview_note.setObjectName("muted")
        self.skip_radio = QRadioButton("דלג על כפילויות")
        self.import_radio = QRadioButton("ייבא גם כפילויות")
        self.skip_radio.setChecked(True)
        self.approve = QCheckBox("אני מאשר את הייבוא")
        self.skip_radio.toggled.connect(self._update_summary)
        self.approve.toggled.connect(self._sync_import_button)
        choices = QHBoxLayout()
        choices.addWidget(QLabel("כפילויות:"))
        choices.addWidget(self.skip_radio)
        choices.addWidget(self.import_radio)
        choices.addStretch(1)
        choices.addWidget(self.approve)
        layout = QVBoxLayout(page)
        layout.setSpacing(8)
        layout.addWidget(self.summary)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.preview_note)
        layout.addLayout(choices)
        return page

    # ------------------------------------------------------------------ step 1: the file

    def exec(self) -> int:
        QTimer.singleShot(0, lambda: self.load_file(self.path))
        try:
            return super().exec()
        finally:
            self.deleteLater()  # a closed wizard would stay behind, hidden, with its rows (about 270 widgets)

    def choose_file(self) -> None:
        path = widgets.pick_open_file(self, "בחירת קובץ Excel", EXCEL_FILTER)
        if path:
            self.load_file(path)

    def load_file(self, path: str) -> None:
        """Read the workbook (worker thread) and show its sheets, or the project it holds, on the first page."""
        self.path = path
        self.file_label.setText(path)
        self.sheets = {}
        try:
            sheets = widgets.run_and_wait(self, excel.read_workbook, path)
            if self.project:
                self.project_name, self.project_folder = excel.project_info(sheets)
        except (UserError, OSError) as e:
            _fail(self, e)
        else:
            self.sheets = sheets
        self.sheet_combo.clear()
        self.sheet_combo.addItems(list(self.sheets))
        if excel.TASKS_SHEET in self.sheets:
            self.sheet_combo.setCurrentText(excel.TASKS_SHEET)
        if self.project and self.sheets:
            folder = ltr(self.project_folder) if self.project_folder else "לא צוינה"
            self.file_info.setText(f"פרויקט: {self.project_name}\nתיקייה: {folder}")
        else:
            self.file_info.setText("")
        self.next_button.setEnabled(bool(self.sheets))

    def _sheet(self) -> tuple[list[str], list[list]]:
        return self.sheets[excel.TASKS_SHEET if self.project else self.sheet_combo.currentText()]

    # ------------------------------------------------------------------ moving between the steps

    def _go(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        self.heading.setText(self.STEPS[index])
        self.back_button.setVisible(index > 0)
        self.next_button.setVisible(index < 2)
        self.import_button.setVisible(index == 2)
        (self.import_button if index == 2 else self.next_button).setDefault(True)  # what Enter does

    def _next(self) -> None:
        if self.pages.currentIndex() == 0:
            headers, rows = self._sheet()
            if not headers:
                widgets.say(self, "בגיליון שנבחר אין כותרות בשורה הראשונה. נא לבחור גיליון אחר.")
            elif not rows:
                widgets.say(self, "בגיליון שנבחר אין שורות נתונים. נא לבחור גיליון אחר.")
            else:
                self._fill_mapping(headers)
                self._go(1)
            return
        self.mapping = {key: combo.currentData() for key, combo in self.combos.items()}
        if self.mapping["title"] is None:
            widgets.say(self, "יש לבחור את העמודה של שם המשימה.")
            return
        self._fill_preview()
        self._go(2)

    # ------------------------------------------------------------------ step 2: the columns

    def _fill_mapping(self, headers: list[str]) -> None:
        auto = excel.auto_map(headers)
        for key, combo in self.combos.items():
            combo.clear()
            combo.addItem("— ללא —", None)
            for index, header in enumerate(headers):
                combo.addItem(header or f"(עמודה {index + 1})", index)
            combo.setCurrentIndex(0 if auto[key] is None else auto[key] + 1)

    # ------------------------------------------------------------------ step 3: preview and approval

    def _fill_preview(self) -> None:
        _, rows = self._sheet()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.results = excel.validate_rows(self.repo, self.mapping, rows, self.project_name or None)
        finally:
            QApplication.restoreOverrideCursor()
        shown = sorted(self.results, key=lambda r: (r.status == "ok", r.row))[: self.PREVIEW_ROWS]  # problems first
        self.table.setRowCount(len(shown))
        for line, result in enumerate(shown):
            texts = [str(result.row), ROW_STATUS_TEXT[result.status], result.values["title"], "; ".join(result.messages)]
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                item.setBackground(QBrush(QColor(_row_color(result.status))))
                item.setToolTip(text)
                if column < 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(line, column, item)
        self.table.resizeRowsToContents()
        self.preview_note.setText(
            f"מוצגות {len(shown)} מתוך {len(self.results)} השורות, קודם אלה שיש בהן בעיה. הייבוא חל על כל השורות התקינות."
            if len(shown) < len(self.results)
            else ""
        )
        self.skip_radio.setChecked(True)
        self._update_summary()

    def _duplicates(self) -> str:
        return "skip" if self.skip_radio.isChecked() else "import"

    def _update_summary(self) -> None:
        """Counts and the lookups to be created, for the current duplicate choice. Approval is asked again."""
        count = Counter(r.status for r in self.results)
        self.to_import = count["ok"] + (count["duplicate"] if self._duplicates() == "import" else 0)
        lines = [
            f"שורות בקובץ: {len(self.results)} (תקינות: {count['ok']}, כפילויות: {count['duplicate']}, "
            f"שגיאות: {count['error']})"
        ]
        if self.project:
            lines.insert(0, f"פרויקט: {self.project_name}")
        if count["error"]:
            lines.append("שורות עם שגיאה לא ייובאו. אפשר לתקן את הקובץ ולייבא שוב.")
        lines.append(f"ייובאו {_count_tasks(self.to_import)}." if self.to_import else "אין שורות שניתן לייבא.")
        lookups = excel.planned_lookups(self.results, self._duplicates())
        if lookups:
            lines.append("ייווצרו גם, לפי השמות בקובץ:\n" + _lookups_text(lookups))
        self.summary.setText("\n".join(lines))
        self.approve.setChecked(False)
        self._sync_import_button()

    def _sync_import_button(self) -> None:
        self.import_button.setEnabled(self.approve.isChecked() and self.to_import > 0)

    def _import(self) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            summary = excel.commit_import(self.repo, self.results, self._duplicates(), self.project_folder)
        except UserError as e:
            summary, failure = None, e
        finally:
            QApplication.restoreOverrideCursor()
        if summary is None:
            widgets.error(self, f"הייבוא נכשל ולא נשמר דבר.\n\n{failure}")
            return
        lines = [f"הייבוא הושלם: נוצרו {_count_tasks(summary.created_tasks)}."]
        if summary.skipped_duplicates:
            lines.append(f"כפילויות שדולגו: {summary.skipped_duplicates}")
        if summary.skipped_errors:
            lines.append(f"שורות עם שגיאות שדולגו: {summary.skipped_errors}")
        if summary.created_lookups:
            lines.append("נוצרו גם:\n" + _lookups_text(summary.created_lookups))
        widgets.say(self, "\n".join(lines))
        self.accept()


def import_tasks_dialog(ctx: AppContext, parent) -> None:
    """Import tasks from an Excel list: file and sheet, column mapping, preview, approval, one transaction."""
    path = widgets.pick_open_file(parent, "בחירת קובץ Excel לייבוא משימות", EXCEL_FILTER)
    if path:
        ImportWizard(ctx.repo, parent, project=False, path=path).exec()


def import_project_dialog(ctx: AppContext, parent) -> None:
    """Import a project and its tasks from the project template into the open workspace."""
    path = widgets.pick_open_file(parent, "בחירת קובץ תבנית הפרויקט", EXCEL_FILTER)
    if path:
        ImportWizard(ctx.repo, parent, project=True, path=path).exec()
