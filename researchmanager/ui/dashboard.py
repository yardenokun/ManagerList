"""DashboardPage: summary cards, distribution donut, urgent tasks and a compact task table.

Every number on the page comes from one call `rows = ctx.filtered()` per refresh, fed to the functions of
logic.py (summarize, distribution, urgent_tasks). The page redraws itself when the data or the shared filters
change (several changes in one event-loop turn give one redraw). The header (workspace name, search, add
task, import/export) belongs to the main window, not to this page.
"""

from __future__ import annotations

from itertools import pairwise

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from researchmanager import logic
from researchmanager.repo import UserError
from researchmanager.ui import widgets
from researchmanager.ui.app import COLORS, DEADLINE_COLORS, icon
from researchmanager.ui import donut
from researchmanager.ui.donut import GREY, DonutChart, Dot, ElidedLabel, count_text
from researchmanager.ui.filters import FilterPanel
from researchmanager.ui.task_table import EMPTY_TEXT, FIRST_USE_TEXT, TaskTable

_BOTH = "סטטוס הביצוע ומצב מועד היעד נבדקים בנפרד: משימה בתהליך שעבר מועד היעד שלה נספרת גם ב״בתהליך״ וגם ב״באיחור״."
# Summary field, Hebrew label, colour of the dot, tooltip.
CARDS = [
    ("total", "סך המשימות", COLORS["muted"], "כל המשימות התואמות את המסננים, כולל משימות שהושלמו ושבוטלו."),
    ("done", "הושלמו", DEADLINE_COLORS[logic.DEADLINE_OK][0], "משימות בסטטוס שמסמן השלמה."),
    ("in_progress", "בתהליך", COLORS["accent"], "משימות בתהליך, ממתינות או מעוכבות. " + _BOTH),
    ("not_started", "טרם החלו", GREY, "משימות שטרם החלו."),
    (
        "soon",
        "מועד יעד קרוב",
        DEADLINE_COLORS[logic.DEADLINE_SOON][0],
        "משימות פתוחות שמועד היעד שלהן קרוב, לפי מספר הימים שהוגדר בהגדרות (כולל היום).",
    ),
    (
        "overdue",
        "באיחור",
        DEADLINE_COLORS[logic.DEADLINE_OVERDUE][0],
        "משימות פתוחות שמועד היעד שלהן עבר. " + _BOTH,
    ),
]
RATE_LABEL = "שיעור השלמה"
RATE_NOTE = "ללא משימות שבוטלו"
RATE_TIP = "אחוז המשימות שהושלמו מתוך כל המשימות שלא בוטלו."
URGENT_EMPTY = "אין משימות דחופות"
DRILL_HINT = "לחיצה על פרוסה בתרשים (או על שורה במקרא) מסננת את המשימות"
BACK_TEXT = "חזרה צעד אחורה"
_FILTER_NAMES = {id_attr: label for label, id_attr, _name in logic.GROUPINGS.values()}  # filter field -> Hebrew name
_ITEM_HEIGHT = 48
_ITEM_SPACING = 2
_VISIBLE_ITEMS = 8  # a longer urgent list scrolls inside its card instead of stretching the page
_START = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter

# Styles of the urgent list: hover and keyboard focus of an item, and the deadline chip in the colours of its state.
_URGENT_QSS = (
    "QFrame#urgentItem { border: 1px solid transparent; border-radius: 6px; }"
    f"QFrame#urgentItem:hover {{ background: {COLORS['surface_alt']}; }}"
    f"QFrame#urgentItem:focus {{ border: 1px solid {COLORS['accent']}; }}"
    + "".join(
        f'QFrame#chip[state="{state}"] {{ background: {soft}; border-radius: 10px; }}'
        f'QLabel#chipText[state="{state}"] {{ color: {text}; }}'
        for state, (_dot, text, soft) in DEADLINE_COLORS.items()
    )
)


def _titled_card(title: str) -> tuple[QFrame, QHBoxLayout, QVBoxLayout]:
    """A white card with a heading. Returns the card, its header line (for more widgets) and its body."""
    card = QFrame()
    card.setObjectName("card")
    body = QVBoxLayout(card)
    body.setContentsMargins(16, 12, 16, 16)
    body.setSpacing(12)
    header = QHBoxLayout()
    header.setSpacing(12)
    heading = QLabel(title)
    heading.setObjectName("subheading")
    header.addWidget(heading)
    body.addLayout(header)
    return card, header, body


class _GroupCombo(QComboBox):
    """The grouping selector. The mouse wheel changes it only while it has the keyboard focus; without the
    focus the wheel scrolls the page instead of silently regrouping the chart."""

    def __init__(self) -> None:
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # the default (WheelFocus) lets the wheel take the focus

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt override
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class _SummaryCard(QFrame):
    """A number with its label and a coloured dot; extra widgets can be added under it (the completion bar)."""

    def __init__(self, label: str, color: str, tip: str):
        super().__init__()
        self.setObjectName("card")
        self.label = label
        self.value = QLabel()
        font = self.value.font()
        font.setPointSize(22)
        font.setBold(True)
        self.value.setFont(font)
        self.value.setAlignment(_START)  # a digits-only text would otherwise jump to the left edge
        caption = QLabel(label)
        caption.setObjectName("muted")
        caption.setWordWrap(True)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(Dot(color))
        head.addWidget(caption, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(4)
        layout.addLayout(head)
        layout.addWidget(self.value)
        layout.addStretch(1)  # equal-height cards: the number stays under its label, the spare room is below
        self.setToolTip(tip)
        self.set_value("0")

    def set_value(self, text: str) -> None:
        self.value.setText(text)
        self.setAccessibleName(f"{self.label}: {text}")


def _rate_percent(rate: float) -> int:
    """The completion rate in whole percent. It never reads 100% while a task is still open (99.6 shows 99)."""
    return 100 if rate >= 100 else min(int(rate + 0.5), 99)  # half-up, like the progress of a task


def _details(row: logic.TaskRow) -> str:
    """'אחראי: דנה אלון · עדיפות: גבוהה · יעד: 12/12/2026' (what is missing is said so)."""
    parts = [
        f"אחראי: {row.responsible_name}" if row.responsible_name else "ללא אחראי",
        f"עדיפות: {row.priority_name}" if row.priority_name else "ללא עדיפות",
    ]
    if row.current_due:
        parts.append(f"יעד: {logic.fmt_date(row.current_due)}")
    return " · ".join(parts)


def _chip(row: logic.TaskRow) -> QFrame:
    """The deadline state as a coloured dot plus its text ('באיחור של 3 ימים'); colours come from _URGENT_QSS."""
    chip = QFrame()
    chip.setObjectName("chip")
    chip.setProperty("state", row.deadline)
    chip.setFixedHeight(22)
    layout = QHBoxLayout(chip)
    layout.setContentsMargins(8, 0, 10, 0)
    layout.setSpacing(6)
    text = QLabel(row.deadline_label)
    text.setObjectName("chipText")
    text.setProperty("state", row.deadline)
    layout.addWidget(Dot(DEADLINE_COLORS[row.deadline][0], 8))
    layout.addWidget(text)
    return chip


class _UrgentItem(QFrame):
    """One urgent task: title and deadline chip, then responsible person, priority and due date.
    A click, Enter or Space asks for the task to be opened; Up/Down walk the list but never leave it."""

    clicked = Signal(int)  # task number

    def __init__(self, row: logic.TaskRow):
        super().__init__()
        self.task_id = row.id
        self.setObjectName("urgentItem")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(_ITEM_HEIGHT)
        self.setAccessibleName(f"{row.title}, {row.deadline_label}")
        self.setAccessibleDescription(_details(row))
        title = ElidedLabel(row.title)
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        details = ElidedLabel(_details(row))
        details.setObjectName("muted")
        font = details.font()
        font.setPointSize(9)
        details.setFont(font)
        first = QHBoxLayout()
        first.setSpacing(8)
        first.addWidget(title, 1)
        first.addWidget(_chip(row))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(2)
        layout.addLayout(first)
        layout.addWidget(details)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.task_id)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt override
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self.task_id)
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            neighbour = self.nextInFocusChain() if key == Qt.Key.Key_Down else self.previousInFocusChain()
            if isinstance(neighbour, _UrgentItem):  # the page keeps the items together in the focus chain
                self.focusNextPrevChild(key == Qt.Key.Key_Down)  # (scrolls the list to the new item)
        else:
            super().keyPressEvent(event)


class DashboardPage(QScrollArea):
    """The dashboard. Scrolls vertically when the window is short; `open_tasks_requested` asks the main
    window to show the full task table."""

    open_tasks_requested = Signal()

    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.urgent_items: list[_UrgentItem] = []
        self._drill_steps: list[tuple[str, int | None, int]] = []  # (filter field, value before, value the click set)
        self._pending = QTimer(self)  # one redraw per event-loop turn, however many changes arrive
        self._pending.setSingleShot(True)
        self._pending.timeout.connect(self.refresh)

        self.filter_panel = FilterPanel(ctx)
        self.cards = {key: _SummaryCard(label, color, tip) for key, label, color, tip in CARDS}
        self.rate_bar = QProgressBar()
        self.cards["rate"] = self._rate_card()
        self.group_combo = self._group_combo()
        self.donut = DonutChart()
        self.back_button = QPushButton(BACK_TEXT)
        self.urgent_empty = QLabel(URGENT_EMPTY)
        self.urgent_scroll = QScrollArea()
        self._urgent_list = QWidget()
        self.table = TaskTable(compact=True)
        self.count_label = QLabel()
        self.open_button = QPushButton("פתח את כל המשימות")
        self.open_button.setAutoDefault(True)  # Enter works like Space on the focused button

        content = QWidget()
        content.setAutoFillBackground(True)  # the page's own background, whatever the host window is
        page = QVBoxLayout(content)
        page.setContentsMargins(16, 16, 16, 16)
        page.setSpacing(12)
        page.addWidget(self.filter_panel)
        page.addLayout(self._cards_row())
        page.addLayout(self._middle_row())
        page.addWidget(self._table_card(), 1)
        self.setWidget(content)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        ctx.data_changed.connect(self._schedule)
        ctx.filters.changed.connect(self._schedule)
        ctx.filters.changed.connect(self._forget_stale_steps)
        self.donut.slice_activated.connect(self._slice_chosen)
        self.back_button.clicked.connect(self._back)
        self.table.task_activated.connect(self._open_task)
        self.open_button.clicked.connect(self.open_tasks_requested)
        self.refresh()

    # ---- building the page ------------------------------------------------------------------------------

    def _rate_card(self) -> _SummaryCard:
        card = _SummaryCard(RATE_LABEL, COLORS["accent"], RATE_TIP)
        self.rate_bar.setRange(0, 100)
        self.rate_bar.setAccessibleName(RATE_LABEL)
        note = QLabel(RATE_NOTE)
        note.setObjectName("muted")
        font = note.font()
        font.setPointSize(9)
        note.setFont(font)
        note.setWordWrap(True)
        card.layout().addWidget(self.rate_bar)
        card.layout().addWidget(note)
        return card

    def _group_combo(self) -> QComboBox:
        combo = _GroupCombo()
        combo.setAccessibleName("התפלגות לפי")
        for key, (label, _id_attr, _name_attr) in logic.GROUPINGS.items():
            combo.addItem(label, key)
        saved = self.ctx.workspace.prefs.get("group_by")
        index = combo.findData(saved)
        if index < 0:  # nothing saved yet, or a grouping that no longer exists
            index = combo.findData("department")
        combo.setCurrentIndex(index)
        combo.currentIndexChanged.connect(self._group_changed)
        self.ctx.prefs_changed.connect(self._group_pref_changed)
        return combo

    def _cards_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(12)
        for card in self.cards.values():
            row.addWidget(card, 1)
        return row

    def _middle_row(self) -> QHBoxLayout:
        distribution, header, body = _titled_card("התפלגות לפי")
        header.addWidget(self.group_combo)
        header.addStretch(1)
        self.back_button.setObjectName("flat")
        self.back_button.setIcon(icon("arrow-right", COLORS["accent"]))  # "back" points right in an RTL page
        self.back_button.setAutoDefault(True)  # Enter works like Space on the focused button
        header.addWidget(self.back_button)
        hint = QLabel(DRILL_HINT)
        hint.setObjectName("muted")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        body.addWidget(hint)  # above the chart: below it, the hint would be out of sight on a short window
        body.addWidget(self.donut, 1)
        self._update_back_button()

        urgent, _header, body = _titled_card("משימות דחופות")
        self.urgent_empty.setObjectName("muted")
        self.urgent_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.urgent_empty.setMinimumHeight(96)
        layout = QVBoxLayout(self._urgent_list)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(_ITEM_SPACING)
        layout.addStretch(1)
        self._urgent_list.setStyleSheet(_URGENT_QSS)
        self.urgent_scroll.setWidget(self._urgent_list)
        self.urgent_scroll.setWidgetResizable(True)
        self.urgent_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.urgent_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the items take the focus, not the area
        self.urgent_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.urgent_scroll.viewport().setAutoFillBackground(False)
        self._urgent_list.setAutoFillBackground(False)
        body.addWidget(self.urgent_empty)
        body.addWidget(self.urgent_scroll)
        body.addStretch(1)

        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(distribution, 1)
        row.addWidget(urgent, 1)
        return row

    def _table_card(self) -> QFrame:
        card, header, body = _titled_card("משימות")
        self.count_label.setObjectName("muted")
        self.open_button.setObjectName("flat")
        self.open_button.setIcon(icon("arrow-left", COLORS["accent"]))
        # left-to-right inside the button puts the arrow after the Hebrew text, on its left: where "forward" points
        self.open_button.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        header.addWidget(self.count_label)
        header.addStretch(1)
        header.addWidget(self.open_button)
        self.table.setMinimumHeight(300)
        body.addWidget(self.table, 1)
        return card

    # ---- showing the data -------------------------------------------------------------------------------

    def _schedule(self) -> None:
        if not self._pending.isActive():
            self._pending.start(0)

    def refresh(self) -> None:
        """Redraws every part of the page from the tasks that match the shared filters."""
        self._pending.stop()
        rows = self.ctx.filtered()
        first_use = not any(not r.archived for r in self.ctx.tasks())  # nothing entered yet, not "filtered away"
        self.donut.empty_text = donut.FIRST_USE_TEXT if first_use else donut.EMPTY_TEXT
        self.table.set_empty_text(FIRST_USE_TEXT if first_use else EMPTY_TEXT)
        self._show_cards(logic.summarize(rows))
        self._show_distribution(rows)
        self._show_urgent(rows)
        self.table.set_rows(rows)
        self.count_label.setText(count_text(len(rows)))
        self._set_tab_order()

    def _set_tab_order(self) -> None:
        """Tab follows the reading order of the page: grouping, legend, urgent tasks, then the table card. The
        legend rows and urgent items are new widgets after every redraw and would otherwise be visited last."""
        chain = [
            self.group_combo, self.back_button, *self.donut.rows, *self.urgent_items, self.open_button, self.table,
        ]  # fmt: skip
        for before, after in pairwise(chain):
            self.setTabOrder(before, after)

    def _show_cards(self, summary: logic.Summary) -> None:
        for key, _label, _color, _tip in CARDS:
            self.cards[key].set_value(str(getattr(summary, key)))
        rate = None if summary.completion_rate is None else _rate_percent(summary.completion_rate)
        self.cards["rate"].set_value("—" if rate is None else f"{rate}%")
        self.rate_bar.setValue(rate or 0)

    def _show_distribution(self, rows: list[logic.TaskRow]) -> None:
        self.donut.set_slices(logic.distribution(rows, self.group_combo.currentData()), len(rows))

    def _show_urgent(self, rows: list[logic.TaskRow]) -> None:
        repo = self.ctx.repo
        urgent = logic.urgent_tasks(rows, repo.urgency_rules(), repo.urgent_limit())
        focused = next((item.task_id for item in self.urgent_items if item.hasFocus()), None)
        for item in self.urgent_items:
            item.setParent(None)  # leaves the list at once; deleted by the event loop
            item.deleteLater()
        self.urgent_items = [_UrgentItem(row) for row in urgent]
        layout = self._urgent_list.layout()
        for item in self.urgent_items:
            item.clicked.connect(self._open_task)
            layout.insertWidget(layout.count() - 1, item)
            if item.task_id == focused:
                item.setFocus()  # a redraw after saving a task does not throw the keyboard user out of the list
        shown = min(len(self.urgent_items), _VISIBLE_ITEMS)
        self.urgent_scroll.setFixedHeight(shown * (_ITEM_HEIGHT + _ITEM_SPACING))
        self.urgent_scroll.setVisible(bool(urgent))
        self.urgent_empty.setVisible(not urgent)

    # ---- user actions -----------------------------------------------------------------------------------

    def _group_changed(self) -> None:
        """The grouping is a view setting of this workspace: remember it; the filters stay as they are."""
        try:
            self.ctx.set_pref("group_by", self.group_combo.currentData())
        except UserError as exc:
            widgets.error(self, str(exc))
        self._show_distribution(self.ctx.filtered())
        self._set_tab_order()

    def _group_pref_changed(self) -> None:
        """The settings page changed the default grouping: show it."""
        index = self.group_combo.findData(self.ctx.workspace.prefs.get("group_by"))
        if index >= 0 and index != self.group_combo.currentIndex():
            self.group_combo.setCurrentIndex(index)  # fires _group_changed, which redraws

    def _slice_chosen(self, piece: logic.Slice) -> None:
        """A slice (or its legend row) was clicked: filter the page by that category, and remember the step."""
        field = logic.GROUPINGS[self.group_combo.currentData()][1]
        before = getattr(self.ctx.filters.value, field)
        if before == piece.key:
            return  # already filtered by it
        self.ctx.filters.set(**{field: piece.key})
        self._drill_steps.append((field, before, piece.key))
        self._update_back_button()

    def _back(self) -> None:
        """Undo the last chart click: only the filter it set goes back to what it was; the others stay."""
        if self._drill_steps:
            field, before, _chosen = self._drill_steps.pop()
            self.ctx.filters.set(**{field: before})
        self._update_back_button()

    def _forget_stale_steps(self) -> None:
        """A filter that was changed or reset elsewhere can no longer be taken back by its chart click."""
        f = self.ctx.filters.value
        self._drill_steps = [step for step in self._drill_steps if getattr(f, step[0]) == step[2]]
        self._update_back_button()

    def _update_back_button(self) -> None:
        self.back_button.setEnabled(bool(self._drill_steps))
        if self._drill_steps:
            name = _FILTER_NAMES[self._drill_steps[-1][0]]
            self.back_button.setToolTip(f"ביטול הסינון האחרון שנעשה בתרשים (לפי {name})")
        else:
            self.back_button.setToolTip("אין סינון מהתרשים לבטל")

    def _open_task(self, task_id: int) -> None:
        self.ctx.edit_task(task_id, parent=self)
