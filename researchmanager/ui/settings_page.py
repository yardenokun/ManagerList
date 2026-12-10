"""SettingsPage: one organised page for every setting, in twelve sections.

The section list is on the right, the editor of the chosen section next to it. There is no Save button: every
edit is written at once (to the database, or to workspace.json for view preferences) and the page redraws itself
whenever `ctx.data_changed` fires. The list editors live in settings_lists.py.
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QSize, Qt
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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from researchmanager import logic, workspace
from researchmanager.repo import UserError
from researchmanager.ui import widgets
from researchmanager.ui.app import DEADLINE_COLORS, icon
from researchmanager.ui.settings_lists import (
    Column,
    ErrorLine,
    ListEditor,
    StepsSection,
    SubjectsSection,
    caption,
    labelled,
    make_button,
    make_cell,
    make_table,
)
from researchmanager.ui.task_table import COLUMNS

URGENT_LIMITS = (3, 30)
MAX_WARN_DAYS = 60

# (title, icon, one-line explanation) of the twelve sections, in the order of the section list
SECTIONS = (
    (
        "מבנה ארגוני",
        "sitemap",
        "ענפים, מחלקות וקבוצות. כל הרמות אופציונליות: אפשר להשתמש רק במה שמתאים לארגון.",
    ),
    ("אנשים", "users", "אנשים אינם צריכים חשבון באפליקציה. השיוך לענף, למחלקה ולקבוצה אופציונלי."),
    (
        "פרויקטים",
        "briefcase",
        "אפשר לקשר לכל פרויקט תיקייה במחשב. התיקייה נפתחת רק בלחיצה על הכפתור ולעולם אינה נבדקת מעצמה.",
    ),
    (
        "סוגי משימות",
        "tag",
        "סוגי המשימות מוצעים בעת יצירת משימה. את שלבי העבודה של כל סוג מגדירים בסעיף שלבי ברירת מחדל.",
    ),
    ("שלבי ברירת מחדל", "list-numbers", "בחרו סוג משימה וערכו את השלבים שיועתקו למשימה חדשה מסוגו."),
    ("נושאים ותתי־נושאים", "flask", "בחרו נושא כדי לראות ולערוך את תתי־הנושאים שלו."),
    (
        "סטטוסים",
        "checklist",
        "סוג הסטטוס קובע את החישובים: משימה שהושלמה או בוטלה אינה מקבלת התראות מועד יעד. "
        "חייב להישאר סטטוס פעיל אחד לפחות מסוג הושלם ואחד מסוג טרם החל.",
    ),
    ("סדרי עדיפויות", "flag", "הסדר קובע את החשיבות: העדיפות הראשונה ברשימה היא החשובה ביותר."),
    (
        "כללי דחיפות",
        "timeline",
        "הרשימה הדחופה בלוח הבקרה ממוינת לפי הכללים המסומנים, בסדר שבו הם מופיעים. אין ניקוד נסתר: "
        "כל כלל מכריע רק בין משימות שהכלל שלפניו לא הבחין ביניהן.",
    ),
    ("התראות ומועדי יעד", "bell", "מתי משימה נחשבת קרובה למועד היעד, ומה משמעות הצבעים."),
    ("נתיבים ותיקיות", "folder", "מיקום הקבצים של סביבת העבודה, חוברת העבודה והגיבויים."),
    ("תצוגה", "eye", "העמודות המוצגות בטבלת המשימות והתצוגה ברירת המחדל של התרשים בלוח הבקרה."),
)


def _stamp(moment: datetime) -> str:
    """dd/MM/yyyy HH:mm, kept left to right inside Hebrew text."""
    return widgets.ltr(moment.strftime("%d/%m/%Y %H:%M"))


def _units(repo, table: str, noun: str):
    """Choices of an organisational unit for a person: none, the active units, and the person's own unit when
    it has been archived since."""

    def choices(current):
        units = [
            (item["name"] + (" (בארכיון)" if item["archived"] else ""), item["id"])
            for item in repo.list_items(table, True)
            if not item["archived"] or item["id"] == current
        ]
        return [(f"ללא {noun}", None), *units]

    return choices


def _kinds(_current):
    return [(label, kind) for kind, label in logic.KIND_LABELS.items()]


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

    def _rename(self) -> None:
        if self.name_edit.text().strip() != self.ctx.workspace.name:
            with self.error.guard(undo=self.reload):
                self.ctx.repo.set_workspace_name(self.name_edit.text())

    def _refresh_workbook(self) -> None:
        from researchmanager.ui import excel_ui  # only needed when the user asks for it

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


class SettingsPage(QWidget):
    """The settings: the section list on the right, the editor of the chosen section next to it."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.editors: dict[str, ListEditor] = {}  # lookup table (or "person", "subtopic") -> its editor
        self._parts: list[QWidget] = []  # every section editor: they all redraw when the data changes
        repo = ctx.repo
        subjects = SubjectsSection(ctx)
        self.editors["subject"], self.editors["subtopic"] = subjects.subjects, subjects.subtopics
        self.steps, self.urgency = StepsSection(ctx), UrgencySection(ctx)
        self.warnings, self.paths, self.display = WarningsSection(ctx), PathsSection(ctx), DisplaySection(ctx)
        self._parts += [subjects, self.steps, self.urgency, self.warnings, self.paths, self.display]

        people = self._list(
            "person",
            "אנשים",
            "שם האדם החדש",
            Column("branch_id", "ענף", _units(repo, "branch", "ענף")),
            Column("department_id", "מחלקה", _units(repo, "department", "מחלקה")),
            Column("group_id", "קבוצה", _units(repo, "grp", "קבוצה")),
        )
        projects = self._list("project", "פרויקטים", "שם הפרויקט החדש", Column("folder", "תיקייה"))
        types = self._list("task_type", "סוגי משימות", "שם סוג המשימה החדש")
        statuses = self._list("status", "סטטוסים", "שם הסטטוס החדש", Column("kind", "סוג", _kinds))
        priorities = self._list("priority", "סדרי עדיפויות", "שם העדיפות החדשה")
        widgets_in_order = (  # the same order as SECTIONS
            self._organisation(), people, projects, types, self.steps, subjects, statuses, priorities,
            self.urgency, self.warnings, self.paths, self.display,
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
        layout = QHBoxLayout(self)  # right-to-left: the section list is the rightmost widget
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)
        layout.addWidget(self.sections)
        layout.addWidget(card, 1)

        self.sections.currentRowChanged.connect(self._show_section)
        self.sections.setCurrentRow(0)
        ctx.data_changed.connect(self.reload)

    def _list(self, table: str, title: str, placeholder: str, *columns: Column) -> ListEditor:
        editor = ListEditor(self.ctx, table, title, placeholder, columns)
        self.editors[table] = editor
        self._parts.append(editor)
        return editor

    def _organisation(self) -> QTabWidget:
        tabs = QTabWidget()
        for table, title, placeholder in (
            ("branch", "ענפים", "שם הענף החדש"),
            ("department", "מחלקות", "שם המחלקה החדשה"),
            ("grp", "קבוצות", "שם הקבוצה החדשה"),
        ):
            holder = QWidget()
            inner = QVBoxLayout(holder)
            inner.setContentsMargins(12, 12, 12, 12)
            inner.addWidget(self._list(table, title, placeholder))
            tabs.addTab(holder, title)
        return tabs

    def _show_section(self, row: int) -> None:
        title, _icon_name, hint = SECTIONS[row]
        self.stack.setCurrentIndex(row)
        self.title_label.setText(title)
        self.hint_label.setText(hint)

    def reload(self) -> None:
        """Redraws every section from the repository (called when ctx.data_changed fires)."""
        for part in self._parts:
            part.reload()
