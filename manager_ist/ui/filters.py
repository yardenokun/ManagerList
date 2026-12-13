"""FilterPanel: the global filters of the dashboard and the tasks page.

The panel shows and edits `ctx.filters` (the shared filter state). A change made anywhere else (reset, the search
box in the header) shows up here, and a change made here is written to the state: the state is the single truth,
the widgets only display it.
"""

from __future__ import annotations

from itertools import pairwise

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionComboBox,
    QStylePainter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from manager_ist.logic import DUE_LABEL, parse_date
from manager_ist.ui.app import icon
from manager_ist.ui.widgets import NullableDateEdit, SearchBox

# (filter field, Hebrew label, where the choices come from: a lookup table of the repo, "person" or "subtopic")
ID_FIELDS = [
    ("responsible_id", "אחראי משימה", "person"),
    ("involved_id", "אחראי או משתתף", "person"),
    ("issuer_id", "נותן המשימה", "person"),
    ("enterer_id", "מזין המשימה", "person"),
    ("type_id", "סוג משימה", "task_type"),
    ("subject_id", "נושא", "subject"),
    ("subtopic_id", "תת־נושא", "subtopic"),
    ("status_id", "סטטוס", "status"),
    ("priority_id", "עדיפות", "priority"),
]
MONTHS = [
    "ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני",
    "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר",
]  # fmt: skip
ALL = "הכל"
ARCHIVED = " (בארכיון)"
DUE_DATE_TIP = f"הסינון לפי {DUE_LABEL} של המשימה"
INVOLVED_TIP = "משימות שהאדם אחראי עליהן, וגם משימות שהוא משתתף נוסף בהן"
TITLE_LABEL = "שם משימה"
TITLE_TIP = "מציג משימות ששמן מכיל את הטקסט שהוקלד"
RANGE_WARNING = "תאריך הסיום מוקדם מתאריך ההתחלה, ולכן לא יוצגו משימות"
_CELL_WIDTH = 130  # the widest grid that still gives every field about this much room is used


class _Combo(QComboBox):
    """Combo box for one filter. It cannot be changed by the mouse wheel unless it has the keyboard focus, and a
    value that is too long for the box is shown with an ellipsis and in full as the tooltip."""

    def __init__(self, label: str) -> None:
        super().__init__()
        self.setAccessibleName(label)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(4)
        self.currentIndexChanged.connect(self._update_tip)

    def _option(self) -> tuple[QStyleOptionComboBox, int]:
        """The style option and the width the text of the current value can use."""
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        edit = QStyle.SubControl.SC_ComboBoxEditField
        return option, self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option, edit, self).width() - 2

    def _update_tip(self) -> None:
        text = self.currentText()
        too_long = self.fontMetrics().horizontalAdvance(text) > self._option()[1]
        self.setToolTip(text if too_long else "")

    def paintEvent(self, event) -> None:
        painter = QStylePainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.Text))
        option, width = self._option()
        option.currentText = self.fontMetrics().elidedText(option.currentText, Qt.TextElideMode.ElideRight, width)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_tip()


class _WheelGuard(QObject):
    """Event filter: a field without the keyboard focus passes the mouse wheel on to the page, so scrolling a page
    with the pointer over a filter never changes the filter."""

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Wheel and not obj.hasFocus():
            event.ignore()
            return True
        return False


def _cell(label: str, widget: QWidget, tip: str = "") -> QWidget:
    """A small caption above a field."""
    cell = QWidget()
    layout = QVBoxLayout(cell)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    caption = QLabel(label)
    caption.setObjectName("muted")
    layout.addWidget(caption)
    layout.addWidget(widget)
    cell.setToolTip(tip)
    return cell


def _fill(combo: QComboBox, choices: list[tuple[str, int]]) -> None:
    """Replace the choices of a combo box (after the first one, 'הכל', which means no restriction)."""
    combo.clear()
    combo.addItem(ALL, None)
    for text, value in choices:
        combo.addItem(text, value)
    # the drop-down list may be wider than the box so that long names can be read
    combo.view().setMinimumWidth(combo.view().sizeHintForColumn(0) + 32)


class FilterPanel(QFrame):
    """Combo boxes for the id filters, a box for part of the task name, month, year and a date range, with a
    reset button."""

    def __init__(self, ctx, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        # as tall as its rows, never taller
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.ctx = ctx
        self._busy = False  # True while the widgets are being updated from the filter state
        self._stale = False  # the data changed while the panel was hidden: its choices are read when shown
        self._subtopic_subject = None  # the subject the subtopic choices were built for
        self._columns = 0
        self._wheel_guard = _WheelGuard(self)
        self.combos: dict[str, QComboBox] = {}  # filter field -> combo box (also "month" and "year")
        self._cells: list[QWidget] = []

        self.title_edit = SearchBox(placeholder="חלק משם המשימה...")
        self.title_edit.setAccessibleName(TITLE_LABEL)
        self.title_edit.text_changed.connect(lambda text: self._user_changed("title", text))
        for field, label, _source in ID_FIELDS:
            if field == "status_id":  # the task name sits between the subtopic and the status
                self._cells.append(_cell(TITLE_LABEL, self.title_edit, TITLE_TIP))
            tip = INVOLVED_TIP if field == "involved_id" else ""
            self._cells.append(_cell(label, self._add_combo(field, label), tip))
        month = self._add_combo("month", "חודש")
        self._busy = True  # filling the box must not write "all" into a filter that is already set
        _fill(month, [(name, number) for number, name in enumerate(MONTHS, 1)])
        self._busy = False
        self._cells.append(_cell("חודש", month, DUE_DATE_TIP))
        self._cells.append(_cell("שנה", self._add_combo("year", "שנה"), DUE_DATE_TIP))
        self.date_from = self._add_date("date_from", "מתאריך")
        self.date_to = self._add_date("date_to", "עד תאריך")
        self._cells.append(_cell("מתאריך", self.date_from, DUE_DATE_TIP))
        self._cells.append(_cell("עד תאריך", self.date_to, DUE_DATE_TIP))

        self.toggle_button = QPushButton()
        self.toggle_button.setAutoDefault(True)  # Enter works like Space on a focused button
        self.toggle_button.clicked.connect(self._toggle)
        self.range_warning = QLabel(RANGE_WARNING)
        self.range_warning.setObjectName("error")
        self.reset_button = QPushButton()
        self.reset_button.setAutoDefault(True)
        self.reset_button.clicked.connect(self._reset)
        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(self.toggle_button)
        header.addWidget(self.range_warning)
        header.addStretch(1)
        header.addWidget(self.reset_button)

        self.body = QWidget()
        # The width decides how many columns there are, so the grid must not demand the width of its current shape.
        self.body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self._grid = QGridLayout(self.body)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(16)
        self._grid.setVerticalSpacing(8)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 12)
        layout.setSpacing(8)
        layout.addLayout(header)
        layout.addWidget(self.body)

        ctx.filters.changed.connect(self._sync)
        ctx.data_changed.connect(self._data_changed)
        self._arrange()  # puts the fields into the grid, which makes them part of this window
        fields = [*self.combos.values(), self.date_from, self.date_to]
        fields.insert(list(self.combos).index("status_id"), self.title_edit)  # in the order they are shown
        order = [self.toggle_button, self.reset_button, *fields]
        for before, after in pairwise(order):  # Tab: the buttons first, then the fields in reading order
            self.setTabOrder(before, after)
        self._reload()

    def _add_combo(self, field: str, label: str) -> QComboBox:
        combo = _Combo(label)
        combo.installEventFilter(self._wheel_guard)
        combo.currentIndexChanged.connect(lambda _index: self._user_changed(field, combo.currentData()))
        self.combos[field] = combo
        return combo

    def _add_date(self, field: str, label: str) -> NullableDateEdit:
        date = NullableDateEdit()
        date.setAccessibleName(label)
        edit = date.focusProxy()  # the date field inside; the wheel must not fill an empty one with today
        edit.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        edit.installEventFilter(self._wheel_guard)
        clear = date.findChildren(QToolButton, options=Qt.FindChildOption.FindDirectChildrenOnly)[0]
        clear.setAccessibleName("ניקוי " + label)  # an icon-only button has a tooltip but no name for a screen reader
        date.layout().setAlignment(edit, Qt.AlignmentFlag.AlignTop)  # level with the combo boxes, not centred on the button
        date.changed.connect(lambda: self._user_changed(field, date.date_iso()))
        return date

    # ---- choices ----------------------------------------------------------------------------------------

    def _choices(self, source: str, subject_id: int | None) -> list[tuple[str, int]]:
        """(text, id) of every item of a list: active ones first, archived ones marked."""
        repo = self.ctx.repo
        if source == "person":
            items = repo.list_people(include_archived=True)
        elif source == "subtopic":
            items = repo.list_subtopics(subject_id, include_archived=True)
        else:
            items = repo.list_items(source, include_archived=True)
        items = sorted(items, key=lambda item: bool(item["archived"]))
        if source == "subtopic" and subject_id is None:  # all subtopics: the subject tells equal names apart
            subjects = {s["id"]: s["name"] for s in repo.list_items("subject", include_archived=True)}
            return [
                (f"{i['name']} ({subjects[i['subject_id']]})" + (ARCHIVED if i["archived"] else ""), i["id"])
                for i in items
            ]
        return [(item["name"] + (ARCHIVED if item["archived"] else ""), item["id"]) for item in items]

    def _data_changed(self) -> None:
        """A panel nobody sees only notes the change: reading the choices (and every task) waits."""
        if self.isVisible():
            self._reload()
        else:
            self._stale = True

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._stale:
            self._reload()

    def _reload(self) -> None:
        """Read the choices from the database again; the selected values come back from the filter state."""
        self._stale = False
        f = self.ctx.filters.value
        # Every read comes first: when one fails, the panel stays as it was and keeps working.
        choices = {field: self._choices(source, f.subject_id) for field, _label, source in ID_FIELDS}
        due_years = {d.year for d in (parse_date(r.current_due) for r in self.ctx.tasks()) if d}
        years = sorted(due_years | {self.ctx.today().year})
        self._busy = True
        for field, items in choices.items():
            _fill(self.combos[field], items)
        _fill(self.combos["year"], [(str(year), year) for year in years])
        self._subtopic_subject = f.subject_id
        self._busy = False
        # a selected value that no longer exists (a year nobody is due in any more) is dropped from the filter
        gone = {
            k: None
            for k, c in self.combos.items()
            if getattr(f, k) is not None and c.findData(getattr(f, k)) < 0
        }
        if gone:
            self.ctx.filters.set(**gone)
        self._sync()

    # ---- filter state <-> widgets -----------------------------------------------------------------------

    def _sync(self) -> None:
        """Show the filter state in the widgets, without writing anything back."""
        f = self.ctx.filters.value
        subtopics = None
        if f.subject_id != self._subtopic_subject:  # the subtopics offered depend on the chosen subject
            subtopics = self._choices("subtopic", f.subject_id)
        self._busy = True
        if subtopics is not None:
            _fill(self.combos["subtopic_id"], subtopics)
            self._subtopic_subject = f.subject_id
        for field, combo in self.combos.items():
            combo.setCurrentIndex(max(combo.findData(getattr(f, field)), 0))
        self.date_from.set_date_iso(f.date_from)
        self.date_to.set_date_iso(f.date_to)
        if self.title_edit.text() != f.title and not self.title_edit.pending():  # typing is never overwritten
            self.title_edit.show_text(f.title)
        self._busy = False
        self._update_header()

    def _reset(self) -> None:
        self.title_edit.flush()  # a name typed a moment ago is part of the state, so that the reset removes it
        self.ctx.filters.reset()

    def _user_changed(self, field: str, value) -> None:
        """The user changed one widget: write it to the filter state."""
        if self._busy:
            return
        f = self.ctx.filters.value
        changes = {field: value}
        if field == "subject_id" and value is not None and f.subtopic_id is not None:
            offered = self.ctx.repo.list_subtopics(value, include_archived=True)
            if all(s["id"] != f.subtopic_id for s in offered):
                changes["subtopic_id"] = None  # the chosen subtopic belongs to another subject
        self.ctx.filters.set(**changes)

    # ---- header: collapse, reset and the range warning --------------------------------------------------

    def _toggle(self) -> None:
        self.body.setHidden(not self.body.isHidden())
        self._update_header()

    def _update_header(self) -> None:
        f = self.ctx.filters.value
        active = f.active_count()
        collapsed = self.body.isHidden()
        self.toggle_button.setIcon(icon("chevron-down" if collapsed else "chevron-up"))
        self.toggle_button.setText(f"מסננים פעילים: {active}" if collapsed and active else "מסננים")
        self.toggle_button.setToolTip("הצגת שדות הסינון" if collapsed else "הסתרת שדות הסינון")
        self.reset_button.setText(f"איפוס מסננים ({active})" if active else "איפוס מסננים")
        # A range typed key by key is inverted for a moment. Nothing is moved or dropped: the user is told.
        self.range_warning.setVisible(bool(f.date_from and f.date_to and f.date_from > f.date_to))

    # ---- layout -----------------------------------------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        """Two or three balanced rows, as many columns as the width allows."""
        count = len(self._cells)
        rows = -(-count // max(3, self.body.width() // _CELL_WIDTH))
        columns = -(-count // rows)
        if columns == self._columns:
            return
        self._columns = columns
        for i, cell in enumerate(self._cells):
            # adding a widget again moves it
            self._grid.addWidget(cell, i // columns, i % columns, Qt.AlignmentFlag.AlignTop)
        for column in range(count):
            self._grid.setColumnStretch(column, 1 if column < columns else 0)
