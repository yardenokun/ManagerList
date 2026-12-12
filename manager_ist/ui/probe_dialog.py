"""The shared-folder probe dialog: the same suites as the command line, with a report to save for the IT staff.

The two folders are plain text until a run starts; the GUI thread never asks the file system about them. The suites
run in a worker thread (`probe.run`), which hands its progress lines over through a queue that a timer empties on the
GUI thread.
"""

from __future__ import annotations

import functools
import os
import queue
import threading
import traceback
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from manager_ist import probe
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.widgets import LtrLineEdit, ltr

INTRO = (
    "הבדיקה כותבת קבצי בדיקה קטנים בתיקייה שבחרת. היא אינה משנה ואינה מוחקת קבצים קיימים (בתיקיית לוח קיימת היא רק מציצה ברשימת הקבצים). "
    "הגישה לשרת היא דרך קריאות הקבצים הרגילות של Windows ושאילתה אחת על הגדרות השיתוף, ושום דבר אינו נשלח לאינטרנט. "
    "את הדוח אפשר לשמור ולשלוח לאנשי המחשוב בארגון."
)
SUITE_HELP = {
    1: f"כותבת כמה קבצים קטנים בתיקייה {ltr('_probe')} שבתוך תיקיית הלוח, בודקת אילו פעולות מותרות לך שם "
    "ומנסה למחוק אותם בסיום. בתיקייה מוקשחת המחיקה נדחית והקבצים נשארים עד שמנהל מערכת ימחק אותם. "
    "לוקחת כמה שניות.",
    2: "יוצרת 2,000 קבצים קטנים בתיקיית הניסוי, מודדת את הקצב ומוחקת אותם. לוקחת דקה או כמה דקות.",
    3: "תקשורת הלוך ושוב בין שני מחשבים דרך אותה תיקיית ניסוי: בודקת כמה זמן עובר עד שקובץ שנכתב במחשב אחד נראה "
    "בשני. מריצים אותה בשני המחשבים, באחד כמתחיל ובשני כעונה; המתחיל ממתין עד 10 דקות שהעונה יתחיל.",
    4: "כותבת קובץ קטן בכל שנייה בתיקיית הניסוי, למשך הזמן שנבחר, ואחר כך בודקת אילו קבצים נשמרו בפועל, ושוב אחרי "
    "דקה. בזמן הריצה אפשר לנתק את כבל הרשת כדי לבדוק מה קורה בניתוק.",
}
ROLE_TEXT = {"start": "מתחיל (מחשב 1)", "answer": "עונה (מחשב 2)"}
TEXT_FILTER = "טקסט (*.txt)"


def _norm(path: str) -> str:
    """Text only (no file-system access): the same folder typed two ways compares equal."""
    return os.path.normcase(os.path.abspath(path))


def _write_report(path: str, text: str) -> None:
    """Worker thread: the chosen place may be a share. A byte order mark makes Notepad read the Hebrew right."""
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write(text)


class ProbeDialog(QDialog):
    """Pick the folders and suites, run the probe in a worker thread, show the report, save or copy it."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(  # minimize, maximize and close buttons, freely resizable (DESIGN section 7)
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setWindowTitle("בדיקת תיקייה משותפת")
        self.setMinimumSize(760, 600)
        self.resize(900, 700)
        self.report_text = ""
        self._active: threading.Event | None = None  # the cancel event of the run in progress; None when idle
        self._lines: queue.SimpleQueue[str] = queue.SimpleQueue()  # progress lines, worker -> GUI thread
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._drain)

        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        self.problem = QLabel()
        self.problem.setObjectName("error")
        self.problem.setTextFormat(Qt.TextFormat.PlainText)
        self.problem.setWordWrap(True)
        self.problem.hide()
        self.tabs = QTabWidget()
        self.report_page = self._report_page()
        self.tabs.addTab(self._options_page(), "הגדרות")
        self.tabs.addTab(self.report_page, "דוח")

        self.run_button = QPushButton("הרצה")
        self.run_button.setObjectName("primary")
        self.stop_button = QPushButton("עצירה")
        close = QPushButton("סגירה")
        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)  # busy indicator
        self.busy.hide()
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self.run_button)
        bottom.addWidget(self.stop_button)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.busy)
        bottom.addWidget(close)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(intro)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.problem)
        layout.addLayout(bottom)

        for button in (self.run_button, self.stop_button, self.save_button, self.copy_button, close):
            button.setAutoDefault(False)  # Enter in a path field must never start writing files
        self.run_button.clicked.connect(self._run)
        self.stop_button.clicked.connect(self._stop)
        self.save_button.clicked.connect(self._save)
        self.copy_button.clicked.connect(self._copy)
        close.clicked.connect(self.reject)
        self.folder.textChanged.connect(self._refresh)
        self.scratch.textChanged.connect(self._refresh)
        for check in self.checks.values():
            check.toggled.connect(self._refresh)
        self._refresh()
        widgets.fit_to_screen(self)

    def _options_page(self) -> QScrollArea:
        """The two folders and the four suites. It scrolls in a small window instead of squeezing the rest."""
        self.folder = LtrLineEdit()
        self.folder.setAccessibleName("תיקיית הלוח")
        self.scratch = LtrLineEdit()
        self.scratch.setAccessibleName("תיקיית ניסוי")
        self.folder_browse, folder_row = self._path_row(self.folder, "בחירת תיקיית הלוח")
        self.scratch_browse, scratch_row = self._path_row(self.scratch, "בחירת תיקיית ניסוי")
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)  # the long labels sit above their fields
        form.setSpacing(8)
        form.addRow("תיקיית הלוח (בדיקת הרשאות):", folder_row)
        form.addRow("תיקיית ניסוי עם הרשאת שינוי מלאה (לבדיקות 2-4; הבדיקה מנקה אחריה):", scratch_row)

        self.checks = {n: QCheckBox(f"בדיקה {n}: {name}") for n, name in probe.SUITE_NAMES.items()}
        self.checks[1].setChecked(True)
        self.role = QComboBox()
        for role in probe.ROLES:
            self.role.addItem(ROLE_TEXT[role], role)
        self.role.setAccessibleName("תפקיד מחשב זה בבדיקה 3")
        self.seconds = QSpinBox()
        self.seconds.setRange(10, 3600)
        self.seconds.setValue(120)
        self.seconds.setSuffix(" שניות")
        self.seconds.setAccessibleName("משך בדיקה 4")
        card = QFrame()
        card.setObjectName("card")
        suites = QVBoxLayout(card)
        suites.setContentsMargins(16, 12, 16, 12)
        suites.setSpacing(8)
        for n, check in self.checks.items():
            suites.addWidget(check)
            help_row = QHBoxLayout()
            help_row.setContentsMargins(0, 0, 26, 0)  # under the text of the check box, not under its square
            help_row.addWidget(self._help(SUITE_HELP[n]), 1)
            if n == 3:
                help_row.addWidget(QLabel("תפקיד:"))
                help_row.addWidget(self.role)
            if n == 4:
                help_row.addWidget(QLabel("משך:"))
                help_row.addWidget(self.seconds)
            suites.addLayout(help_row)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)
        layout.addLayout(form)
        layout.addWidget(card)
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        return scroll

    def _report_page(self) -> QWidget:
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        option = self.report.document().defaultTextOption()
        option.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute)  # starts at the right edge
        self.report.document().setDefaultTextOption(option)
        self.report.setPlaceholderText("הדוח יוצג כאן אחרי ההרצה.")
        self.report.setAccessibleName("דוח הבדיקה")
        self.save_button = QPushButton("שמירת הדוח...")
        self.copy_button = QPushButton("העתקה ללוח")
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self.report, 1)
        layout.addLayout(buttons)
        return page

    def _path_row(self, edit: LtrLineEdit, title: str) -> tuple[QPushButton, QHBoxLayout]:
        """A path field with its "browse" button; the title is the heading of the folder picker."""
        browse = QPushButton("עיון...")
        browse.setAccessibleName(title)
        browse.setAutoDefault(False)
        browse.clicked.connect(lambda: self._browse(edit, title))
        row = QHBoxLayout()
        row.addWidget(edit, 1)
        row.addWidget(browse)
        return browse, row

    @staticmethod
    def _help(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("muted")
        label.setWordWrap(True)
        return label

    # ------------------------------------------------------------------ state

    @staticmethod
    def _path(edit: LtrLineEdit) -> str:
        """The typed folder; a path pasted from Explorer's "copy as path" has quotes around it."""
        return edit.text().strip().strip('"')

    def _refresh(self) -> None:
        """Enables what can be used now: nothing while a run is in progress; the suites that write to the trial
        folder only once one is named (their ticks are removed when it is cleared)."""
        idle = self._active is None
        has_scratch = bool(self._path(self.scratch))
        self.problem.hide()
        for widget in (self.folder, self.folder_browse, self.scratch, self.scratch_browse, self.run_button):
            widget.setEnabled(idle)
        self.checks[1].setEnabled(idle)
        for n in (2, 3, 4):
            if not has_scratch:
                self.checks[n].setChecked(False)
            self.checks[n].setEnabled(idle and has_scratch)
        self.role.setEnabled(idle and self.checks[3].isChecked())
        self.seconds.setEnabled(idle and self.checks[4].isChecked())
        self.stop_button.setEnabled(not idle and not self._active.is_set())
        self.busy.setVisible(not idle)
        self.save_button.setEnabled(bool(self.report_text) and idle)
        self.copy_button.setEnabled(bool(self.report_text) and idle)

    # ------------------------------------------------------------------ running

    def _browse(self, edit: LtrLineEdit, title: str) -> None:
        chosen = widgets.pick_folder(self, title, self._path(edit) or None)
        if chosen:
            edit.setText(chosen)

    @staticmethod
    def _problem(suites: tuple[int, ...], folder: str, scratch: str) -> str | None:
        """What is wrong with the choices (text only: no file-system access here), or None."""
        if not suites:
            return "יש לסמן לפחות בדיקה אחת."
        if 1 in suites and not folder:
            return "בדיקה 1 צריכה את תיקיית הלוח: יש להקליד את הנתיב שלה או לבחור אותה בכפתור ״עיון״."
        if suites != (1,) and folder and _norm(folder) == _norm(scratch):
            return "תיקיית הניסוי חייבת להיות שונה מתיקיית הלוח, כדי שהבדיקות הכבדות לא יכתבו בתיקיית הלוח עצמה."
        return None

    def _run(self) -> None:
        suites = tuple(n for n, check in self.checks.items() if check.isChecked())
        folder, scratch = self._path(self.folder), self._path(self.scratch)
        problem = self._problem(suites, folder, scratch)
        if problem:
            self.problem.setText(problem)
            self.problem.show()
            return
        if suites != (1,) and not widgets.ask(
            self,
            f"הבדיקות יכתבו קבצים קטנים רבים בתיקיית הניסוי וימחקו אותם בסיומן:\n{ltr(scratch)}\n\nלהריץ?",
            yes="הרצה",
            no="ביטול",
        ):
            return
        cancel = threading.Event()
        self._active = cancel
        self._lines = queue.SimpleQueue()
        self.report_text = ""
        self.report.clear()
        self.status.setText("מתחיל...")
        self._refresh()
        self._timer.start()
        widgets.run_in_worker(
            functools.partial(
                probe.run,
                folder,
                scratch,
                suites,
                role=self.role.currentData(),
                seconds=self.seconds.value(),
                progress=self._lines.put,
                cancel=cancel,
            ),
            on_done=lambda text: self._finished(cancel, text, None),
            on_error=lambda exc: self._finished(cancel, "", exc),
            parent=self,
        )

    def _drain(self) -> None:
        """Shows the newest progress line the worker has put in the queue."""
        line = None
        while True:
            try:
                line = self._lines.get_nowait()
            except queue.Empty:
                break
        if line is not None and not self._active.is_set():
            self.status.setText(line)

    def _stop(self) -> None:
        """Asks the worker to stop after its current step; the report of what was done so far still arrives."""
        self._active.set()
        self.status.setText("עוצר אחרי הצעד הנוכחי...")
        self._refresh()

    def _finished(self, cancel: threading.Event, text: str, exc: Exception | None) -> None:
        if cancel is not self._active:
            return  # the dialog was closed meanwhile: a late result belongs to nobody
        self._timer.stop()
        self._active = None
        self.report_text = text
        self.report.setPlainText(text)
        if text:
            self.tabs.setCurrentWidget(self.report_page)
        if exc is not None:
            self.status.setText("הבדיקה נכשלה.")
            self._refresh()
            widgets.error(self, "הבדיקה נכשלה", details="".join(traceback.format_exception(exc)))
            return
        self.status.setText("הבדיקה נעצרה. הדוח כולל את מה שנעשה עד העצירה." if cancel.is_set() else "הבדיקה הסתיימה.")
        self._refresh()

    def reject(self) -> None:
        """Closing (Esc, the close button, the title bar) asks first when a run is in progress, then stops it;
        whatever it returns is dropped."""
        if self._active is not None and not widgets.ask(
            self, "הבדיקה עדיין רצה. לעצור ולסגור את החלון? הדוח לא יישמר.", yes="עצירה וסגירה", no="המשך הבדיקה"
        ):
            return  # QDialog.closeEvent sees the dialog still visible and ignores the close (title bar)
        if self._active is not None:  # the question is modal, but the run can end while it is open
            self._active.set()
            self._active = None
            self._timer.stop()
            self.status.clear()
            self._refresh()  # opened again, the dialog is idle and usable
        super().reject()

    # ------------------------------------------------------------------ the report

    def _save(self) -> None:
        name = f"דוח-בדיקת-תיקייה-{datetime.now():%Y%m%d-%H%M}.txt"
        path = widgets.pick_save_file(self, "שמירת הדוח", TEXT_FILTER, name)
        if not path:
            return
        try:
            widgets.run_and_wait(self, _write_report, path, self.report_text)
        except (OSError, UserError) as e:
            widgets.error(self, f"לא ניתן לשמור את הדוח:\n{ltr(path)}", details=repr(e))
            return
        self.status.setText(f"הדוח נשמר: {ltr(path)}")

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.report_text)
        self.status.setText("הדוח הועתק ללוח.")
