"""The settings section "מבנה ארגוני ומשתמשים": the tree of units on one side, the people with their unit, role and
code on the other.

Only a branch head who logged in may edit (anybody may while nobody has a code, which is the first set-up); the
others see the same tables and cannot change anything. This is a view filter and not security: see org.py.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from manager_ist import org
from manager_ist.repo import UserError
from manager_ist.ui import login_dialog, widgets
from manager_ist.ui.settings_lists import ErrorLine, FolderField, caption, make_button, make_cell, make_table
from manager_ist.ui.tasks_page import NO_MENU_ARROW_QSS
from manager_ist.ui.widgets import MENU_MARK

UNIT_ROLE = Qt.ItemDataRole.UserRole
NOTE = (
    "הכניסה בקוד היא מסנן תצוגה בתוך התוכנה ולא אבטחה: היא קובעת אילו משימות מוצגות ומי עורך את המבנה הארגוני "
    "והמשתמשים. קובץ מסד הנתונים עצמו אינו מוצפן, ומי שיש לו גישה לתיקיית סביבת העבודה יכול לקרוא את כל "
    "המשימות. הפרדה אמיתית בין יחידות היא הרשאות של מערכת ההפעלה על תיקיות בשרת הקבצים. אם כל הקודים ומפתח "
    "השחזור אבדו, אי אפשר לפתוח את סביבת העבודה מתוך התוכנה."
)
SETUP_STATUS = (
    "עדיין אין משתמש עם קוד, ולכן כל מי שפותח את ההגדרות יכול לערוך כאן. אחרי שיוגדר הקוד הראשון, רק ראש ענף "
    "שנכנס בקוד יוכל לערוך."
)
EDITOR_STATUS = "מחובר כראש ענף: אפשר לערוך את המבנה הארגוני והמשתמשים."
READ_ONLY_STATUS = "רק ראש ענף שנכנס בקוד יכול לערוך את המבנה הארגוני והמשתמשים. כאן אפשר לצפות בלבד."
NOT_YOUR_PLACE = "אי אפשר לשנות את היחידה והתפקיד של המשתמש המחובר. היכנסו כמשתמש אחר."
NOT_REMOVE_YOURSELF = "אי אפשר להסיר את המשתמש המחובר כל עוד יש משתמשים אחרים עם קוד. היכנסו כמשתמש אחר."


def _button_rows(*rows: tuple[QPushButton, ...]) -> QVBoxLayout:
    """Rows of buttons on the right edge (two rows keep them whole in the half of the page they have)."""
    layout = QVBoxLayout()
    layout.setSpacing(6)
    for row in rows:
        line = QHBoxLayout()
        for button in row:
            line.addWidget(button)
        line.addStretch(1)
        layout.addLayout(line)
    return layout


def _combo(entries: list[tuple[str, object]], value: object = None) -> QComboBox:
    combo = QComboBox()
    for text, data in entries:
        combo.addItem(text, data)
    combo.setCurrentIndex(max(0, combo.findData(value)))
    return combo


class PlaceDialog(QDialog):
    """The unit and the role of one person. The role makes him a user (once he has a code)."""

    def __init__(self, repo, person: org.OrgPerson, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setWindowTitle(f"יחידה ותפקיד: {person.name}")
        self.setMinimumWidth(460)
        self.repo, self.person = repo, person
        items = org.list_units(repo)
        self.unit = _combo([("ללא יחידה", None), *((org.unit_path(items, u.id), u.id) for u, _ in org.unit_rows(items))],
                           person.unit_id)  # fmt: skip
        self.role = _combo([("ללא תפקיד (אינו נכנס לתוכנה)", None), *((label, key) for key, label in org.ROLES.items())],
                           person.role)  # fmt: skip
        self.unit.setAccessibleName("יחידה")
        self.role.setAccessibleName("תפקיד")
        self.problem = ErrorLine()
        note = caption(
            "אדם שיש לו יחידה בלי תפקיד אינו נכנס לתוכנה, אבל משימות שהוא אחראי עליהן שייכות ליחידה שלו. "
            "תפקיד והגדרת קוד הופכים אותו למשתמש."
        )
        form = QFormLayout()
        form.setSpacing(8)
        form.addRow("יחידה:", self.unit)
        form.addRow("תפקיד:", self.role)
        buttons = QDialogButtonBox()
        ok = buttons.addButton("שמירה", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        buttons.addButton("ביטול", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(self.problem)
        layout.addWidget(buttons)

    def _save(self) -> None:
        with self.problem.guard():
            if self.person.has_code and self.role.currentData() is None and not widgets.ask(
                self, f"בלי תפקיד, הקוד האישי של {self.person.name} יימחק והוא לא יוכל להיכנס. להמשיך?",
                yes="מחיקת הקוד", no="ביטול",
            ):  # fmt: skip
                return
            org.assign(self.repo, self.person.id, self.unit.currentData(), self.role.currentData())
            self.accept()


class CodeDialog(QDialog):
    """The personal code of one user. `key` is the recovery key when this was the first code (to be shown once)."""

    def __init__(self, repo, person: org.OrgPerson, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setWindowTitle(f"קוד כניסה: {person.name}")
        self.setMinimumWidth(420)
        self.repo, self.person = repo, person
        self.key: str | None = None
        self.new = login_dialog.password_field("קוד חדש")
        self.again = login_dialog.password_field("הקלדה חוזרת של הקוד")
        self.problem = ErrorLine()
        note = caption(
            f"הקוד חייב להכיל לפחות {org.MIN_CODE_LENGTH} תווים ושונה מהקוד של כל משתמש אחר. "
            "הקוד הוא הדבר היחיד שמקלידים בכניסה, והוא מזהה את המשתמש."
        )
        form = QFormLayout()
        form.setSpacing(8)
        form.addRow("קוד חדש:", self.new)
        form.addRow("הקלדה חוזרת:", self.again)
        buttons = QDialogButtonBox()
        ok = buttons.addButton("שמירת הקוד", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        buttons.addButton("ביטול", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(note)
        layout.addLayout(form)
        layout.addWidget(self.problem)
        layout.addWidget(buttons)

    def _save(self) -> None:
        with self.problem.guard():
            if self.new.text() != self.again.text():
                raise UserError("שני הקודים אינם זהים")
            self.key = org.set_code(self.repo, self.person.id, self.new.text())
            self.accept()


class OrgSection(QWidget):
    """The tree of units (add, rename by a double click, move, remove; the shared folder of each) and the people
    (unit, role, code). Every change is written at once."""

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.error = ErrorLine()
        self._editable = False
        self._units: list[org.Unit] = []
        self._people: list[org.OrgPerson] = []
        self._folder_unit: int | None = None  # the unit whose shared folder the field shows
        self.note = caption(NOTE)
        self.status = QLabel()
        self.status.setObjectName("subheading")
        self.status.setWordWrap(True)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_setup())
        self.stack.addWidget(self._build_editor())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.note)
        layout.addWidget(self.status)
        layout.addWidget(self.error)
        layout.addWidget(self.stack, 1)
        self.reload()

    # ---- building --------------------------------------------------------------------------------------

    def _build_setup(self) -> QWidget:
        """The first set-up: a person, the name of his branch and his code. He becomes the first branch head."""
        self.setup_person = QComboBox()
        self.setup_person.setEditable(True)
        self.setup_person.setAccessibleName("האדם")
        self.setup_person.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setup_unit = QLineEdit()
        self.setup_unit.setPlaceholderText("למשל: ענף מחקר")
        self.setup_unit.setAccessibleName("שם הענף")
        self.setup_code = login_dialog.password_field("קוד כניסה")
        self.setup_again = login_dialog.password_field("הקלדה חוזרת של הקוד")
        self.setup_button = make_button("הקמה", "device-floppy", self._setup, primary=True)
        form = QFormLayout()
        form.setSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.addRow("האדם:", self.setup_person)
        form.addRow("שם הענף:", self.setup_unit)
        form.addRow("קוד כניסה:", self.setup_code)
        form.addRow("הקלדה חוזרת:", self.setup_again)
        title = QLabel("הקמה ראשונה: ראש הענף")
        title.setObjectName("subheading")
        box = QWidget()
        box.setMinimumWidth(440)
        box.setMaximumWidth(520)
        inside = QVBoxLayout(box)
        inside.setSpacing(10)
        inside.addWidget(title)
        inside.addWidget(caption(
            "בחרו אדם מהרשימה (או הקלידו שם חדש), תנו שם לענף והגדירו קוד כניסה. האדם יהיה ראש הענף, ורק הוא יוכל "
            "לערוך אחר כך את המבנה הארגוני והמשתמשים. בסיום יוצג מפתח שחזור, פעם אחת בלבד."
        ))
        inside.addLayout(form)
        inside.addWidget(self.setup_button, 0, Qt.AlignmentFlag.AlignLeading)
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.addWidget(box)
        outer.addStretch(1)
        return page

    def _build_editor(self) -> QWidget:
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setAccessibleName("מבנה ארגוני")
        self.tree.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.tree.currentItemChanged.connect(lambda *_: self._unit_selected())
        self.tree.itemChanged.connect(self._renamed)
        self.folder = FolderField()
        self.folder.edit.setAccessibleName("תיקיית שורש משותפת של היחידה")
        self.folder.committed.connect(self._folder_committed)
        self.add_button = QPushButton(f"הוספת יחידה {MENU_MARK}")
        self.add_button.setObjectName("primary")
        self.add_button.setAccessibleName("הוספת יחידה")
        self.add_button.setStyleSheet(NO_MENU_ARROW_QSS)
        add_menu = QMenu(self.add_button)
        self.add_below_action = add_menu.addAction("יחידת משנה של היחידה הנבחרת...", lambda: self._add_unit(True))
        self.add_top_action = add_menu.addAction("יחידה עליונה חדשה (ענף)...", lambda: self._add_unit(False))
        self.add_button.setMenu(add_menu)
        self.move_button = QPushButton(f"שינוי שיוך {MENU_MARK}")
        self.move_button.setAccessibleName("שינוי שיוך")
        self.move_button.setStyleSheet(NO_MENU_ARROW_QSS)
        self.move_menu = QMenu(self.move_button)
        self.move_menu.aboutToShow.connect(self._fill_move_menu)
        self.move_button.setMenu(self.move_menu)
        self.delete_button = make_button("הסרת יחידה", "trash", self._delete_unit)

        self.table = make_table(["שם", "יחידה", "תפקיד", "קוד"], fixed={2: 100, 3: 60})
        self.table.setAccessibleName("אנשים ומשתמשים")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemDoubleClicked.connect(lambda _item: self._edit_place())
        self.place_button = make_button("יחידה ותפקיד...", "users", self._edit_place)
        self.code_button = make_button("הגדרת קוד...", "lock", self._set_code)
        self.remove_button = make_button("הסרת משתמש", "trash", self._remove_user)

        units_title, people_title = QLabel("מבנה ארגוני"), QLabel("אנשים ומשתמשים")
        for title in (units_title, people_title):
            title.setObjectName("subheading")
        units = QVBoxLayout()
        units.setSpacing(8)
        units.addWidget(units_title)
        units.addWidget(self.tree, 1)
        units.addWidget(QLabel("תיקיית שורש משותפת של היחידה הנבחרת:"))
        units.addWidget(self.folder)
        units.addLayout(_button_rows((self.add_button, self.move_button), (self.delete_button,)))
        units.addWidget(caption("לחיצה כפולה על שם יחידה מאפשרת לשנות אותו."))
        people = QVBoxLayout()
        people.setSpacing(8)
        people.addWidget(people_title)
        people.addWidget(self.table, 1)
        people.addLayout(_button_rows((self.place_button, self.code_button), (self.remove_button,)))
        people.addWidget(caption("לחיצה כפולה על אדם פותחת את היחידה והתפקיד שלו."))
        page = QWidget()
        row = QHBoxLayout(page)  # right-to-left: the tree is the right-hand side
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        row.addLayout(units, 2)
        row.addLayout(people, 3)
        return page

    # ---- showing ---------------------------------------------------------------------------------------

    def _selected_unit(self) -> int | None:
        item = self.tree.currentItem()
        return item.data(0, UNIT_ROLE) if item else None

    def _selected_person(self) -> org.OrgPerson | None:
        rows = self.table.selectionModel().selectedRows()
        return self._people[rows[0].row()] if rows else None

    def reload(self) -> None:
        """Redraws both sides from the database; the selected unit and person stay selected."""
        repo = self.ctx.repo
        keep_unit, keep_person = self._selected_unit(), self._selected_person()
        self._units, self._people = org.list_units(repo), org.list_people(repo)
        self._editable = org.can_edit(repo, self.ctx.user)
        setup = not org.login_required(repo) and not self._units
        self.stack.setCurrentIndex(0 if setup else 1)
        self.status.setText(
            SETUP_STATUS if not org.login_required(repo) else EDITOR_STATUS if self._editable else READ_ONLY_STATUS
        )
        if setup:
            self._fill_setup()
            return
        self._fill_tree(keep_unit)
        self._fill_table(keep_person.id if keep_person else None)
        self._unit_selected()

    def _fill_setup(self) -> None:
        chosen = self.setup_person.currentText()
        self.setup_person.clear()
        self.setup_person.addItems([person.name for person in self._people])
        self.setup_person.setCurrentText(chosen)  # what was typed stays through a redraw

    def _fill_tree(self, keep: int | None) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        parents: list[QTreeWidgetItem] = []
        chosen = None
        for unit, depth in org.unit_rows(self._units):
            item = QTreeWidgetItem([unit.name])
            item.setData(0, UNIT_ROLE, unit.id)
            if self._editable:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
            if unit.root_folder:
                item.setToolTip(0, unit.root_folder)
            (parents[depth - 1].addChild if depth else self.tree.addTopLevelItem)(item)
            del parents[depth:]
            parents.append(item)
            if unit.id == keep:
                chosen = item
        self.tree.expandAll()
        if chosen is not None:
            self.tree.setCurrentItem(chosen)
        self.tree.blockSignals(False)

    def _fill_table(self, keep: int | None) -> None:
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.setRowCount(len(self._people))
        for row, person in enumerate(self._people):
            code = "" if person.role is None else "קיים" if person.has_code else "אין"
            for column, text in enumerate((person.name, person.unit_name, person.role_label, code)):
                self.table.setItem(row, column, make_cell(text))
            if person.id == keep:
                self.table.setCurrentCell(row, 0)  # never selectRow: it selects nothing in a right-to-left table
        self.table.blockSignals(False)
        self._update_buttons()

    def _unit_selected(self) -> None:
        """Shows the shared folder of the selected unit and switches the buttons of the tree."""
        unit = next((u for u in self._units if u.id == self._selected_unit()), None)
        self._folder_unit = unit.id if unit else None
        self.folder.setText(unit.root_folder if unit else "")
        self.folder.edit.setReadOnly(not (self._editable and unit))
        self.folder.browse_button.setEnabled(bool(self._editable and unit))
        for widget in (self.add_button, self.add_top_action):
            widget.setEnabled(self._editable)
        self.add_below_action.setEnabled(self._editable and unit is not None)
        self.move_button.setEnabled(self._editable and unit is not None)
        self.delete_button.setEnabled(self._editable and unit is not None)
        self._update_buttons()

    def _update_buttons(self) -> None:
        person = self._selected_person()
        self.place_button.setEnabled(self._editable and person is not None)
        self.code_button.setEnabled(self._editable and person is not None and person.role is not None)
        self.remove_button.setEnabled(
            self._editable and person is not None and (person.role is not None or person.unit_id is not None)
        )
        self.remove_button.setText("הסרת משתמש" if person is None or person.role is not None else "הוצאה מהיחידה")

    def _change(self, work) -> bool:
        """Makes one change; a refusal (UserError) is shown under the editor. True when it was made."""
        with self.error.guard():
            work()
            self.reload()
            return True
        return False

    # ---- the tree --------------------------------------------------------------------------------------

    def _add_unit(self, below_selected: bool) -> None:
        parent = self._selected_unit() if below_selected else None
        where = f"תחת {org.unit_path(self._units, parent)}" if parent else "יחידה עליונה"
        name = widgets.ask_text(self, "הוספת יחידה", f"שם היחידה החדשה ({where}):")
        if name:
            self._change(lambda: org.add_unit(self.ctx.repo, name, parent))

    def _renamed(self, item: QTreeWidgetItem) -> None:
        with self.error.guard(undo=self.reload):
            org.rename_unit(self.ctx.repo, item.data(0, UNIT_ROLE), item.text(0))
            QTimer.singleShot(0, self, self.reload)  # not now: this runs inside the tree's own signal

    def _fill_move_menu(self) -> None:
        """The units the selected one may go under: not itself and not the ones below it."""
        self.move_menu.clear()
        moving = self._selected_unit()
        if moving is None:
            return
        self.move_menu.addAction("יחידה עליונה (ענף)", lambda: self._move_to(moving, None))
        blocked = org.descendant_ids(self._units, moving)
        for unit, _depth in org.unit_rows(self._units):
            if unit.id not in blocked:
                self.move_menu.addAction(org.unit_path(self._units, unit.id), lambda _checked=False, u=unit.id: self._move_to(moving, u))

    def _move_to(self, unit_id: int, parent_id: int | None) -> None:
        self._change(lambda: org.move_unit(self.ctx.repo, unit_id, parent_id))

    def _delete_unit(self) -> None:
        unit_id = self._selected_unit()
        with self.error.guard():
            org.check_unit_removable(self.ctx.repo, unit_id)
            name = next(u.name for u in self._units if u.id == unit_id)
            if widgets.ask(self, f"להסיר את היחידה {name}?", yes="הסרה", no="ביטול"):
                org.delete_unit(self.ctx.repo, unit_id)
                self.reload()

    def _folder_committed(self, text: str) -> None:
        unit = next((u for u in self._units if u.id == self._folder_unit), None)
        if unit is not None and self._editable and text.strip() != unit.root_folder:
            self._change(lambda: org.set_root_folder(self.ctx.repo, unit.id, text))

    # ---- the people ------------------------------------------------------------------------------------

    def _edit_place(self) -> None:
        person = self._selected_person()
        if person is None or not self._editable:
            return
        if person.id == self.ctx.me_person_id():
            with self.error.guard():
                raise UserError(NOT_YOUR_PLACE)
            return
        dialog = PlaceDialog(self.ctx.repo, person, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.reload()
        dialog.deleteLater()

    def _set_code(self) -> None:
        person = self._selected_person()
        if person is None or person.role is None:
            return
        dialog = CodeDialog(self.ctx.repo, person, self)
        saved = dialog.exec() == QDialog.DialogCode.Accepted
        key = dialog.key
        dialog.deleteLater()
        if saved:
            self._first_code(person.id, key)
            self.reload()

    def _first_code(self, person_id: int, key: str | None) -> None:
        """The first code of the workspace: its recovery key is shown once, and the person who got the code is the
        user at the program from now on (the program would otherwise lock out the one who has just set it up)."""
        if key is None:
            return
        login_dialog.show_recovery_key(self, key)
        self.ctx.log_in(person_id)

    def _remove_user(self) -> None:
        person = self._selected_person()
        if person is None:
            return
        coded = [p for p in self._people if p.has_code]
        last = person.has_code and len(coded) == 1
        with self.error.guard():
            if person.id == self.ctx.me_person_id() and not last:
                raise UserError(NOT_REMOVE_YOURSELF)
            if person.role is None:
                question = f"להוציא את {person.name} מהיחידה {person.unit_name}? האדם והמשימות שלו יישארו."
            else:
                question = (
                    f"להסיר את {person.name} מהמשתמשים? היחידה, התפקיד והקוד שלו יימחקו, והאדם והמשימות שלו יישארו."
                )
                if last:
                    question += (
                        "\n\nזהו המשתמש האחרון עם קוד: אחרי ההסרה התוכנה תיפתח בלי מסך כניסה, וכולם יראו את כל המשימות."
                    )
            if widgets.ask(self, question, yes="הסרה", no="ביטול"):
                org.remove_user(self.ctx.repo, person.id)
                if last:
                    self.ctx.log_in(None)
                self.reload()

    # ---- the first set-up ------------------------------------------------------------------------------

    def _setup(self) -> None:
        with self.error.guard():
            if self.setup_code.text() != self.setup_again.text():
                raise UserError("שני הקודים אינם זהים")
            person_id, key = org.first_setup(
                self.ctx.repo, self.setup_person.currentText(), self.setup_unit.text(), self.setup_code.text()
            )
            for field in (self.setup_code, self.setup_again):
                field.clear()
            self._first_code(person_id, key)
            self.reload()

