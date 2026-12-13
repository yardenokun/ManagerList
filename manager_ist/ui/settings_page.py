"""SettingsPage: one organised page for every setting, in fourteen sections.

The section list is on the right, the editor of the chosen section next to it. There is no Save button: every
edit is written at once (to the database, or to workspace.json for view preferences) and the page redraws itself
whenever `ctx.data_changed` fires (when it is next shown, if it is hidden at that moment). The list editors
live in settings_lists.py.

A workspace may have a settings password (section "סיסמה"). While it is set and has not been typed in this
session (`ctx.settings_unlocked`) the page shows only a lock screen. This guards the program, not the file: the
database is not encrypted.
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from manager_ist import formats, logic, workspace
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.app import DEADLINE_COLORS, icon
from manager_ist.ui.settings_lists import (
    Column,
    ErrorLine,
    ListEditor,
    SubjectsSection,
    caption,
    labelled,
    make_button,
    make_cell,
    make_table,
)
from manager_ist.ui.settings_org import OrgSection
from manager_ist.ui.settings_ranks import RanksSection
from manager_ist.ui.settings_today import TodaySection
from manager_ist.ui.settings_steps import StepsSection
from manager_ist.ui.task_table import COLUMNS

URGENT_LIMITS = (3, 30)
MAX_WARN_DAYS = 60

# (title, icon, one-line explanation) of the fourteen sections, in the order of the section list
SECTIONS = (
    ("אנשים", "users", "אנשים אינם צריכים חשבון באפליקציה."),
    (
        "סוגי משימות",
        "tag",
        "סוגי המשימות מוצעים בעת יצירת משימה. את שלבי העבודה של כל סוג מגדירים בסעיף שלבי ברירת מחדל.",
    ),
    (
        "שלבי ברירת מחדל",
        "list-numbers",
        "בחרו סוג משימה, או הוסיפו סוג חדש, וערכו את השלבים שלו: שלב אוטומטי נוסף לכל משימה חדשה מהסוג, שלב מוצע "
        "נבחר לפי הצורך. לכל שלב אפשר לקבוע שם תיקייה ולצרף פורמטים.",
    ),
    ("נושאים ותתי־נושאים", "flask", "בחרו נושא כדי לראות ולערוך את תתי־הנושאים שלו."),
    (
        "סטטוסים",
        "checklist",
        "סוג הסטטוס קובע את החישובים: משימה שהושלמה או בוטלה אינה מקבלת התראות מועד יעד. "
        "משימה בסטטוס מסוג מחזורי חוזרת בכל כמה זמן שנקבע בה, ומעבירים אותה למחזור הבא בלחיצה. "
        "חייב להישאר סטטוס פעיל אחד לפחות מסוג הושלם ואחד מסוג טרם החל.",
    ),
    ("סדרי עדיפויות", "flag", "הסדר קובע את החשיבות: העדיפות הראשונה ברשימה היא החשובה ביותר."),
    (
        "דרגות נותני משימה",
        "list-numbers",
        "דרגה היא מספר: 1 היא הבכירה ביותר. כששתי משימות באותה עדיפות, קודמת זו שניתנה על ידי בכיר יותר. "
        "אפשר לתת אותה דרגה לכמה אנשים; אדם בלי דרגה בא אחרי כל מי שיש לו דרגה.",
    ),
    (
        "משימות להיום",
        "bell",
        "החלון משימות להיום נפתח פעם ביום בפתיחת סביבת העבודה. כאן מחליטים אם הוא נפתח, מי הוא ״אני״ "
        "(מי שמשימותיו מוצגות בו), ופותחים אותו מתי שרוצים.",
    ),
    (
        "כללי דחיפות",
        "timeline",
        "הרשימה הדחופה בלוח הבקרה ממוינת לפי הכללים המסומנים, בסדר שבו הם מופיעים. אין ניקוד נסתר: "
        "כל כלל מכריע רק בין משימות שהכלל שלפניו לא הבחין ביניהן.",
    ),
    ("התראות ומועדי יעד", "bell", "מתי משימה נחשבת קרובה למועד היעד, ומה משמעות הצבעים."),
    ("נתיבים ותיקיות", "folder", "מיקום הקבצים של סביבת העבודה, חוברת העבודה והגיבויים."),
    ("תצוגה", "eye", "העמודות המוצגות בטבלת המשימות והתצוגה ברירת המחדל של התרשים בלוח הבקרה."),
    ("מבנה ארגוני ומשתמשים", "sitemap", "יחידות, אנשים, תפקידים וקודי כניסה. כניסה בקוד מסננת את התצוגה בלבד."),
    ("סיסמה", "lock", "סיסמה שנדרשת כדי לראות ולשנות את ההגדרות של סביבת העבודה הזאת."),
)


def _stamp(moment: datetime) -> str:
    """dd/MM/yyyy HH:mm, kept left to right inside Hebrew text."""
    return widgets.ltr(moment.strftime("%d/%m/%Y %H:%M"))


def _kinds(_current):
    return [(label, kind) for kind, label in logic.KIND_LABELS.items()]


RECURRING = "recurring"  # the choice "מחזורי" of a status: the kind "in progress" with the recurring flag


def _status_kinds(_current):
    """The kinds, with "מחזורי" (a recurring task) after "בתהליך"."""
    choices = _kinds(None)
    choices.insert(3, ("מחזורי", RECURRING))
    return choices


def _status_kind(status: dict) -> str:
    return RECURRING if status["recurring"] else status["kind"]


def _status_fields(value: str) -> dict:
    return {"kind": "in_progress", "recurring": True} if value == RECURRING else {"kind": value, "recurring": False}


# ------------------------------------------------------------------------------------------------ urgency


class UrgencySection(QWidget):
    """The sort rules of the urgent-task list: the checked rules in their order, then the unused ones."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.repo = ctx.repo
        self._wanted: str | None = None  # rule to keep selected after the next reload
        self.error = ErrorLine()
        self.rules = QListWidget()
        self.rules.setAccessibleName("כללי הדחיפות")
        self.rules.setFixedHeight(32 * len(logic.URGENCY_CRITERIA) + 6)
        self.rules.itemChanged.connect(self._toggled)
        self.rules.itemSelectionChanged.connect(self._update_buttons)
        self.up_button = make_button("הזזה למעלה", "arrow-up", lambda: self._move(-1))
        self.down_button = make_button("הזזה למטה", "arrow-down", lambda: self._move(1))
        self.preview = QLabel()
        self.preview.setWordWrap(True)
        self.limit_box = QSpinBox()
        self.limit_box.setRange(*URGENT_LIMITS)
        self.limit_box.setKeyboardTracking(False)
        self.limit_box.valueChanged.connect(self._limit_changed)
        self.restore_button = make_button("שחזור ברירת מחדל", "restore", self._restore)

        buttons = QVBoxLayout()
        buttons.addWidget(self.up_button)
        buttons.addWidget(self.down_button)
        buttons.addStretch(1)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(self.rules, 1)
        top.addLayout(buttons)
        limit = QHBoxLayout()
        limit.addWidget(labelled("מספר המשימות ברשימה הדחופה:", self.limit_box))
        limit.addWidget(self.limit_box)
        limit.addStretch(1)
        limit.addWidget(self.restore_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addLayout(top)
        layout.addWidget(caption("סמנו את הכללים שבשימוש. הכלל הראשון קובע ראשון; כללים לא מסומנים אינם משפיעים."))
        layout.addWidget(self.preview)
        layout.addLayout(limit)
        layout.addWidget(self.error)
        layout.addStretch(1)
        self.reload()

    def _current_key(self) -> str | None:
        item = self.rules.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item and item.isSelected() else None

    def reload(self) -> None:
        enabled = self.repo.urgency_rules()
        keep = self._wanted or self._current_key()
        self._wanted = None
        self.rules.blockSignals(True)
        self.rules.clear()
        for key in [*enabled, *(k for k in logic.URGENCY_CRITERIA if k not in enabled)]:
            number = f"{enabled.index(key) + 1}. " if key in enabled else ""
            item = QListWidgetItem(number + logic.URGENCY_CRITERIA[key])
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
            )
            item.setCheckState(Qt.CheckState.Checked if key in enabled else Qt.CheckState.Unchecked)
            item.setSizeHint(QSize(0, 32))
            self.rules.addItem(item)
            if key == keep:
                self.rules.setCurrentItem(item)
        self.rules.blockSignals(False)
        self.limit_box.blockSignals(True)
        self.limit_box.setValue(self.repo.urgent_limit())
        self.limit_box.blockSignals(False)
        if enabled:
            order = ", ואז ".join(logic.URGENCY_CRITERIA[key] for key in enabled)
            self.preview.setText(f"סדר הרשימה הדחופה: {order}. משימות שוות בכל הכללים מסודרות לפי מספר המשימה.")
        else:
            self.preview.setText("אין כללים פעילים: המשימות הפתוחות מסודרות לפי מספר המשימה.")
        self._update_buttons()

    def _update_buttons(self) -> None:
        rules, key = self.repo.urgency_rules(), self._current_key()
        self.up_button.setEnabled(key in rules and rules.index(key) > 0)
        self.down_button.setEnabled(key in rules and rules.index(key) < len(rules) - 1)

    def _save(self, rules: list[str], keep: str | None = None) -> None:
        with self.error.guard(undo=self.reload):
            self._wanted = keep
            self.repo.set_urgency_rules(rules)

    def _toggled(self, item: QListWidgetItem) -> None:
        key = item.data(Qt.ItemDataRole.UserRole)
        rules = self.repo.urgency_rules()
        if item.checkState() == Qt.CheckState.Checked and key not in rules:
            rules.append(key)  # a rule that is switched on starts as the least important one
        elif item.checkState() != Qt.CheckState.Checked and key in rules:
            rules.remove(key)
        self._save(rules, keep=key)

    def _move(self, delta: int) -> None:
        key, rules = self._current_key(), self.repo.urgency_rules()
        position = rules.index(key) + delta
        rules.remove(key)
        rules.insert(position, key)
        self._save(rules, keep=key)

    def _limit_changed(self, value: int) -> None:
        with self.error.guard(undo=self.reload):
            self.repo.set_urgent_limit(value)

    def _restore(self) -> None:
        with self.error.guard(undo=self.reload):
            self.repo.set_urgency_rules(list(logic.DEFAULT_URGENCY))
            self.repo.set_urgent_limit(logic.DEFAULT_URGENT_LIMIT)


# ------------------------------------------------------------------------------------------------ warnings


class WarningsSection(QWidget):
    """How many days before the due date a task counts as 'approaching', and what the four colours mean."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.repo = ctx.repo
        self.error = ErrorLine()
        self.days_box = QSpinBox()
        self.days_box.setRange(0, MAX_WARN_DAYS)
        self.days_box.setKeyboardTracking(False)
        self.days_box.valueChanged.connect(self._days_changed)
        self.details: dict[str, QLabel] = {}  # deadline state -> its explanation

        row = QHBoxLayout()
        row.addWidget(labelled("להתריע על מועד יעד קרוב, בימים לפני המועד:", self.days_box))
        row.addWidget(self.days_box)
        row.addStretch(1)
        legend = QGridLayout()
        legend.setHorizontalSpacing(12)
        legend.setVerticalSpacing(10)
        legend.setColumnStretch(2, 1)
        states = (logic.DEADLINE_OK, logic.DEADLINE_SOON, logic.DEADLINE_OVERDUE, logic.DEADLINE_NONE)
        for number, state in enumerate(states):  # green, yellow, red, grey; each with its text
            dot_color, text_color, _soft = DEADLINE_COLORS[state]
            dot = QLabel()
            dot.setFixedSize(14, 14)
            dot.setStyleSheet(f"background: {dot_color}; border-radius: 7px;")
            name = QLabel(logic.DEADLINE_LABELS[state])
            name.setStyleSheet(f"color: {text_color}; font-weight: 600;")
            self.details[state] = caption("")
            legend.addWidget(dot, number, 0)
            legend.addWidget(name, number, 1)
            legend.addWidget(self.details[state], number, 2)
        title = QLabel("משמעות הצבעים")
        title.setObjectName("subheading")
        closed = QLabel(
            "משימות שהושלמו או בוטלו אינן מייצרות התראות: הן אינן נחשבות באיחור ואינן מסומנות כקרובות למועד היעד."
        )
        closed.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addLayout(row)
        layout.addWidget(caption("אפס פירושו התראה רק ביום מועד היעד עצמו."))
        layout.addSpacing(8)
        layout.addWidget(title)
        layout.addLayout(legend)
        layout.addWidget(closed)
        layout.addWidget(self.error)
        layout.addStretch(1)
        self.reload()

    def reload(self) -> None:
        days = self.repo.warn_days()
        self.days_box.blockSignals(True)
        self.days_box.setValue(days)
        self.days_box.blockSignals(False)
        soon = "מועד היעד הוא היום" if days == 0 else f"נותרו {logic.plural_days(days)} או פחות עד מועד היעד"
        explanations = {
            logic.DEADLINE_OK: "מועד היעד רחוק יותר מימי ההתראה",
            logic.DEADLINE_SOON: soon,
            logic.DEADLINE_OVERDUE: "מועד היעד עבר והמשימה טרם הושלמה",
            logic.DEADLINE_NONE: "לא הוגדר מועד יעד למשימה",
        }
        for state, label in self.details.items():
            label.setText(explanations[state])

    def _days_changed(self, value: int) -> None:
        with self.error.guard(undo=self.reload):
            self.repo.set_warn_days(value)


# ------------------------------------------------------------------------------------------------ paths


class PathsSection(QWidget):
    """Where the workspace lives (name, folder, database, workbook, backups) and the backups themselves."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.error = ErrorLine()
        ws = ctx.workspace
        self.name_edit = QLineEdit()
        self.name_edit.setAccessibleName("שם סביבת העבודה")
        self.name_edit.editingFinished.connect(self._rename)
        self.open_folder_button = make_button("פתיחת התיקייה", "folder-open", lambda: self._open(ws.folder))
        self.open_backups_button = make_button("פתיחת התיקייה", "folder-open", lambda: self._open(ws.backup_dir))
        self.open_formats_button = make_button("פתיחת התיקייה", "folder-open", self._open_formats)
        self.open_formats_button.setToolTip("הפורמטים שמועתקים לתיקיות השלבים של משימה חדשה. אפשר להוסיף שם קבצים")
        self.workbook_button = make_button("רענון חוברת העבודה", "refresh", self._refresh_workbook)
        self.workbook_status = QLabel()
        self.backup_button = make_button("גיבוי עכשיו", "database-export", self._backup, primary=True)
        self.backups = make_table(["שם הקובץ", "גודל", "תאריך הגיבוי"], fixed={1: 110, 2: 160})
        self.backups.setAccessibleName("גיבויים")

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        rows = (
            ("שם סביבת העבודה", self.name_edit, None),
            ("תיקיית סביבת העבודה", widgets.LtrLabel(str(ws.folder)), self.open_folder_button),
            ("קובץ מסד הנתונים", widgets.LtrLabel(str(ws.db_path)), None),
            ("תיקיית הגיבויים", widgets.LtrLabel(str(ws.backup_dir)), self.open_backups_button),
            ("תיקיית הפורמטים", widgets.LtrLabel(str(formats.library_dir(ws.folder))), self.open_formats_button),
            ("חוברת העבודה", widgets.LtrLabel(str(ws.workbook_path)), None),
        )
        for row, (label, field, button) in enumerate(rows):
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(field, row, 1)
            if button:
                grid.addWidget(button, row, 2)
        workbook_row = QHBoxLayout()
        workbook_row.addWidget(self.workbook_status)
        workbook_row.addStretch(1)
        workbook_row.addWidget(self.workbook_button)
        backups_title = QLabel("גיבויים")
        backups_title.setObjectName("subheading")
        header = QHBoxLayout()
        header.addWidget(backups_title)
        self.backups_note = caption("")
        self.backups_note.setWordWrap(False)
        header.addWidget(self.backups_note)
        header.addStretch(1)
        header.addWidget(self.backup_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addLayout(grid)
        layout.addLayout(workbook_row)
        layout.addWidget(self.error)
        layout.addLayout(header)
        layout.addWidget(self.backups, 1)
        self.reload()

    def reload(self) -> None:
        state = self.ctx.workspace.prefs["workbook"]
        stale = bool(state.get("stale", True))
        text = "חוברת העבודה לא מעודכנת" if stale else "חוברת העבודה מעודכנת"
        try:
            text += f" (רוענה לאחרונה: {_stamp(datetime.fromisoformat(state['refreshed_at']))})"
        except (KeyError, ValueError):
            text += " (עדיין לא נוצרה)" if stale else ""
        color = DEADLINE_COLORS[logic.DEADLINE_SOON if stale else logic.DEADLINE_OK][1]
        self.workbook_status.setText(text)
        self.workbook_status.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.name_edit.setText(self.ctx.workspace.name)
        self._show_backups()

    def _show_backups(self, select: str | None = None) -> None:
        files = workspace.list_backups(self.ctx.workspace)
        self.backups_note.setText(f"נשמרים עד {workspace.KEEP_BACKUPS} גיבויים אחרונים" if files else "עדיין אין גיבויים")
        self.backups.setRowCount(len(files))
        for row, path in enumerate(files):
            try:
                size = path.stat().st_size
                size_text = f"{size / 1048576:.1f} MB" if size >= 1048576 else f"{max(1, round(size / 1024))} KB"
            except OSError:
                size_text = "-"
            moment = datetime.strptime(path.stem, "workspace-%Y%m%d-%H%M%S")
            for column, text in enumerate((widgets.ltr(path.name), widgets.ltr(size_text), _stamp(moment))):
                self.backups.setItem(row, column, make_cell(text))
            if path.name == select:
                self.backups.setCurrentCell(row, 0)

    def _open(self, folder) -> None:
        widgets.open_folder_in_explorer(self, str(folder))

    def _open_formats(self) -> None:
        """Makes the formats library the first time (with its starter files), then shows it in Explorer."""
        folder = self.ctx.workspace.folder
        try:
            widgets.run_and_wait(self, formats.ensure_library, folder)
        except OSError as error:
            widgets.error(self, f"לא ניתן ליצור את תיקיית הפורמטים:\n{widgets.ltr(str(formats.library_dir(folder)))}",
                          details=str(error))  # fmt: skip
            return
        self._open(formats.library_dir(folder))

    def _rename(self) -> None:
        if self.name_edit.text().strip() != self.ctx.workspace.name:
            with self.error.guard(undo=self.reload):
                self.ctx.repo.set_workspace_name(self.name_edit.text())

    def _refresh_workbook(self) -> None:
        from manager_ist.ui import excel_ui  # only needed when the user asks for it

        excel_ui.refresh_workbook_dialog(self.ctx, self)
        self.reload()

    def _backup(self) -> None:
        with self.error.guard():
            path = workspace.backup_now(self.ctx.workspace)
            self._show_backups(select=path.name)


# ------------------------------------------------------------------------------------------------ display


class DisplaySection(QWidget):
    """View preferences kept in workspace.json: the task-table columns and the default chart grouping."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.error = ErrorLine()
        self.checks = {key: QCheckBox(title) for key, title, *_ in COLUMNS}
        for box in self.checks.values():
            box.setMinimumHeight(28)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)
        for number, box in enumerate(self.checks.values()):
            grid.addWidget(box, number // 3, number % 3)
            box.toggled.connect(self._columns_changed)
        grid.setColumnStretch(3, 1)  # keeps the three columns together on the right
        self.group_combo = QComboBox()
        for key, (label, _id_attribute, _name_attribute) in logic.GROUPINGS.items():
            self.group_combo.addItem(label, key)
        self.group_combo.currentIndexChanged.connect(self._group_changed)
        columns_title = QLabel("העמודות המוצגות בטבלת המשימות")
        columns_title.setObjectName("subheading")
        group = QHBoxLayout()
        group.addWidget(labelled("התפלגות ברירת מחדל בתרשים:", self.group_combo))
        group.addWidget(self.group_combo)
        group.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(columns_title)
        layout.addLayout(grid)
        layout.addSpacing(8)
        layout.addLayout(group)
        layout.addWidget(self.error)
        layout.addStretch(1)
        self.ctx.prefs_changed.connect(self.reload)  # the tasks page and the chart can change them too
        self.reload()

    def reload(self) -> None:
        prefs = self.ctx.workspace.prefs
        shown = set(prefs["task_columns"]) or {key for key, _title, default, _compact in COLUMNS if default}
        for key, box in self.checks.items():
            box.blockSignals(True)
            box.setChecked(key in shown)
            box.blockSignals(False)
        self.group_combo.blockSignals(True)
        self.group_combo.setCurrentIndex(max(0, self.group_combo.findData(prefs["group_by"])))
        self.group_combo.blockSignals(False)

    def _save(self, key: str, value) -> None:
        self.ctx.set_pref(key, value)  # the tasks table and the chart follow at once

    def _columns_changed(self) -> None:
        keys = [key for key, box in self.checks.items() if box.isChecked()]
        with self.error.guard(undo=self.reload):
            if not keys:
                raise UserError("יש להשאיר לפחות עמודה אחת מוצגת")
            self._save("task_columns", keys)

    def _group_changed(self, _index: int) -> None:
        with self.error.guard(undo=self.reload):
            self._save("group_by", self.group_combo.currentData())


# ------------------------------------------------------------------------------------------------ the page


# ------------------------------------------------------------------------------------------------ password


def _password_field(placeholder: str) -> QLineEdit:
    field = QLineEdit()
    field.setEchoMode(QLineEdit.EchoMode.Password)
    field.setPlaceholderText(placeholder)
    field.setAccessibleName(placeholder)
    return field


class PasswordSection(QWidget):
    """Sets, changes or removes the settings password, and locks the settings again at once."""

    lock_requested = Signal()

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.error = ErrorLine()
        self.status = QLabel()
        self.status.setObjectName("subheading")
        self.status.setWordWrap(True)
        self.current = _password_field("הסיסמה הנוכחית")
        self.new = _password_field("סיסמה חדשה")
        self.again = _password_field("הקלדה חוזרת של הסיסמה החדשה")
        self.save_button = make_button("שמירת הסיסמה", "device-floppy", self._save, primary=True)
        self.remove_button = make_button("הסרת הסיסמה", "trash", self._remove)
        self.lock_button = make_button("נעילת ההגדרות עכשיו", "lock", self._lock)
        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)
        self.current_label = labelled("הסיסמה הנוכחית:", self.current)
        for row, (text, field) in enumerate((("", self.current), ("סיסמה חדשה:", self.new), ("הקלדה חוזרת:", self.again))):
            form.addWidget(self.current_label if field is self.current else labelled(text, field), row, 0)
            form.addWidget(field, row, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.remove_button)
        buttons.addWidget(self.lock_button)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self.status)
        layout.addWidget(caption(
            "הסיסמה מונעת שינוי של ההגדרות דרך התוכנה בלבד. קובץ מסד הנתונים עצמו אינו מוצפן, ומי שיש לו גישה "
            "לתיקיית סביבת העבודה יכול לעקוף אותה. אם הסיסמה אבדה, ההגדרות יישארו נעולות."
        ))
        layout.addLayout(form)
        layout.addLayout(buttons)
        layout.addWidget(self.error)
        layout.addStretch(1)
        self.reload()

    def reload(self) -> None:
        protected = self.ctx.repo.has_settings_password()
        self.status.setText("ההגדרות מוגנות בסיסמה" if protected else "אין סיסמה להגדרות")
        for widget in (self.current, self.current_label, self.remove_button, self.lock_button):
            widget.setVisible(protected)
        self.save_button.setText("שינוי הסיסמה" if protected else "הגדרת סיסמה")

    def _changed(self) -> None:
        for field in (self.current, self.new, self.again):
            field.clear()
        self.ctx.settings_unlocked = True  # whoever just set or removed it is plainly allowed in
        self.reload()

    def _save(self) -> None:
        with self.error.guard():
            if not self.new.text():
                raise UserError("יש להקליד סיסמה חדשה. להסרת הסיסמה משתמשים בכפתור הסרה")
            if self.new.text() != self.again.text():
                raise UserError("שתי הסיסמאות החדשות אינן זהות")
            self.ctx.repo.set_settings_password(self.current.text(), self.new.text())
            self._changed()

    def _remove(self) -> None:
        with self.error.guard():
            self.ctx.repo.set_settings_password(self.current.text(), "")
            self._changed()

    def _lock(self) -> None:
        self.ctx.settings_unlocked = False
        self.lock_requested.emit()


class LockScreen(QWidget):
    """What the settings page shows, instead of the settings, until the password has been typed in."""

    unlocked = Signal()

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.field = _password_field("סיסמה")
        self.error = ErrorLine()
        self.field.returnPressed.connect(self._try)
        picture = QLabel()
        picture.setPixmap(icon("lock").pixmap(48, 48))
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("ההגדרות מוגנות בסיסמה")
        title.setObjectName("subheading")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint = caption("הקלידו את הסיסמה כדי לראות ולשנות את ההגדרות.")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.open_button = make_button("פתיחת ההגדרות", "lock", self._try, primary=True)
        box = QWidget()
        box.setMaximumWidth(360)
        inside = QVBoxLayout(box)
        inside.setSpacing(10)
        for widget in (picture, title, hint, self.field, self.open_button, self.error):
            inside.addWidget(widget)
        layout = QVBoxLayout(self)
        layout.addStretch(1)
        layout.addWidget(box, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(2)

    def _try(self) -> None:
        if self.ctx.repo.settings_password_ok(self.field.text()):
            self.field.clear()
            self.error.hide()
            self.ctx.settings_unlocked = True
            self.unlocked.emit()
        else:
            self.error.setText("הסיסמה שגויה")
            self.error.show()
            self.field.selectAll()
            self.field.setFocus()


# ------------------------------------------------------------------------------------------------ the page


class SettingsPage(QWidget):
    """The settings: the section list on the right, the editor of the chosen section next to it."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.editors: dict[str, ListEditor] = {}  # lookup table (or "person", "subtopic") -> its editor
        self._parts: list[QWidget] = []  # every section editor: they all redraw when the data changes
        subjects = SubjectsSection(ctx)
        self.editors["subject"], self.editors["subtopic"] = subjects.subjects, subjects.subtopics
        self.steps, self.urgency = StepsSection(ctx), UrgencySection(ctx)
        self.warnings, self.paths, self.display = WarningsSection(ctx), PathsSection(ctx), DisplaySection(ctx)
        self.org, self.password, self.ranks = OrgSection(ctx), PasswordSection(ctx), RanksSection(ctx)
        self.today = TodaySection(ctx)
        self._parts += [
            subjects, self.steps, self.urgency, self.warnings, self.paths, self.display, self.org, self.password,
        ]
        self._parts += [self.ranks, self.today]  # the sections "דרגות נותני משימה" and "משימות להיום"

        people = self._list("person", "אנשים", "שם האדם החדש")
        types = self._list("task_type", "סוגי משימות", "שם סוג המשימה החדש")
        statuses = self._list("status", "סטטוסים", "שם הסטטוס החדש", Column("kind", "סוג", _status_kinds, _status_kind, _status_fields))
        priorities = self._list("priority", "סדרי עדיפויות", "שם העדיפות החדשה")
        widgets_in_order = (  # the same order as SECTIONS
            people, types, self.steps, subjects, statuses, priorities, self.ranks, self.today,
            self.urgency, self.warnings, self.paths, self.display, self.org, self.password,
        )  # fmt: skip

        self.sections = QListWidget()
        self.sections.setAccessibleName("סעיפי ההגדרות")
        self.sections.setFixedWidth(172)
        self.sections.setSpacing(2)
        self.sections.setIconSize(QSize(18, 18))
        self.stack = QStackedWidget()
        for (title, icon_name, _hint), widget in zip(SECTIONS, widgets_in_order, strict=True):
            item = QListWidgetItem(icon(icon_name), title)
            item.setSizeHint(QSize(0, 36))
            self.sections.addItem(item)
            self.stack.addWidget(widget)
        self.title_label = QLabel()
        self.title_label.setObjectName("subheading")
        self.hint_label = QLabel()
        self.hint_label.setObjectName("muted")
        self.hint_label.setWordWrap(True)

        card = QFrame()
        card.setObjectName("card")
        inside = QVBoxLayout(card)
        inside.setContentsMargins(16, 12, 16, 12)
        inside.setSpacing(8)
        inside.addWidget(self.title_label)
        inside.addWidget(self.hint_label)
        inside.addWidget(self.stack, 1)
        content = QWidget()
        layout = QHBoxLayout(content)  # right-to-left: the section list is the rightmost widget
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)
        layout.addWidget(self.sections)
        layout.addWidget(card, 1)
        self.lock_screen = LockScreen(ctx)
        self.gate = QStackedWidget()  # the lock screen, or the settings themselves
        self.gate.addWidget(self.lock_screen)
        self.gate.addWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.gate)
        self.lock_screen.unlocked.connect(self._apply_gate)
        self.password.lock_requested.connect(self._apply_gate)
        self._apply_gate()

        self.sections.currentRowChanged.connect(self._show_section)
        self.sections.setCurrentRow(0)
        self._stale = False  # the data changed while the page was hidden: it is redrawn when it is shown
        ctx.data_changed.connect(self._data_changed)

    def _list(self, table: str, title: str, placeholder: str, *columns: Column) -> ListEditor:
        editor = ListEditor(self.ctx, table, title, placeholder, columns)
        self.editors[table] = editor
        self._parts.append(editor)
        return editor

    def _apply_gate(self) -> None:
        """The settings when there is no password or it was typed in; otherwise the lock screen."""
        is_open = not self.ctx.repo.has_settings_password() or self.ctx.settings_unlocked
        self.gate.setCurrentIndex(1 if is_open else 0)
        if not is_open:
            self.lock_screen.field.setFocus()

    def _show_section(self, row: int) -> None:
        title, _icon_name, hint = SECTIONS[row]
        self.stack.setCurrentIndex(row)
        self.title_label.setText(title)
        self.hint_label.setText(hint)

    def _data_changed(self) -> None:
        """A page nobody sees only notes the change and is redrawn when shown (fourteen sections are a lot)."""
        if self.isVisible():
            self.reload()
        else:
            self._stale = True

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._stale:
            self.reload()

    def reload(self) -> None:
        """Redraws every section from the repository (on ctx.data_changed, or when shown after a change)."""
        self._stale = False
        for part in self._parts:
            part.reload()
        self._apply_gate()
