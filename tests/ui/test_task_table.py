"""TaskTable: columns, rendering, sorting, selection, signals, empty state and speed (offscreen, no database)."""

from __future__ import annotations

import html
import re
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QHelpEvent
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem, QToolTip

from manager_ist.logic import TaskRow
from manager_ist.ui import task_table
from manager_ist.ui.app import COLORS, DEADLINE_COLORS
from manager_ist.ui.task_table import COLUMNS, EMPTY_TEXT, TaskTable

TODAY = date(2026, 12, 10)
SPEC_COLUMNS = [
    "מספר משימה", "שם המשימה", "סוג משימה", "נושא", "נותן המשימה", "מזין המשימה", "אחראי משימה",
    'מועד יעד (תג"ב)', "ימים שנותרו", "עדיפות", "סטטוס", "התקדמות", "מצב מועד יעד",
]  # fmt: skip
RUN_START = "\N{RIGHT-TO-LEFT MARK}\N{LEFT-TO-RIGHT EMBEDDING}"  # what ltr() puts before and after a text
RUN_END = "\N{POP DIRECTIONAL FORMATTING}\N{RIGHT-TO-LEFT MARK}"
MARKS = dict.fromkeys(map(ord, RUN_START + RUN_END + "\N{LEFT-TO-RIGHT MARK}"))


def make_row(task_id: int, days: int | None = None, kind: str = "in_progress", **fields) -> TaskRow:
    """A task due `days` from TODAY (None = no deadline), with its derived fields set."""
    due = None if days is None else (TODAY + timedelta(days=days)).isoformat()
    fields.setdefault("title", f"משימה {task_id}")
    return TaskRow(id=task_id, current_due=due, status_kind=kind, **fields).derive(TODAY)


def cell(table: TaskTable, row: int, key: str, role=Qt.ItemDataRole.DisplayRole):
    column = [c[0] for c in COLUMNS].index(key)
    return table.model().index(row, column).data(role)


def column_of(table: TaskTable, key: str) -> list:
    return [cell(table, r, key) for r in range(table.model().rowCount())]


def ids(table: TaskTable) -> list[int]:
    return [int(cell(table, r, "id")) for r in range(table.model().rowCount())]


def plain(text: str) -> str:
    """Display text without the invisible direction marks."""
    return text.translate(MARKS)


def click_header(qtbot, table: TaskTable, key: str) -> None:
    header = table.horizontalHeader()
    column = [c[0] for c in COLUMNS].index(key)
    qtbot.mouseClick(
        header.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(header.sectionViewportPosition(column) + 10, 5),
    )


def row_pos(table: TaskTable, row: int) -> QPoint:
    """A point inside a row (viewport coordinates), in the first visible column."""
    return table.visualRect(table._index(row)).center()


def double_click(qtbot, table: TaskTable, pos: QPoint) -> None:
    """Like a real mouse: a click, then the double click (Qt ignores a double click without the first click)."""
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    qtbot.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)


@pytest.fixture
def table(qtbot):
    widget = TaskTable()
    qtbot.addWidget(widget)
    widget.resize(1300, 500)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


@pytest.fixture
def wide_table(qtbot):
    """All thirteen columns, in a window wide enough to click each header (the default columns are fewer)."""
    widget = TaskTable()
    qtbot.addWidget(widget)
    widget.set_visible_columns([c[0] for c in COLUMNS])
    widget.resize(1700, 500)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


# ----------------------------------------------------------------------------------------------- columns


def test_columns_are_exactly_the_spec_columns_in_order():
    assert [c[1] for c in COLUMNS] == SPEC_COLUMNS
    assert len({c[0] for c in COLUMNS}) == 13
    for removed in ("branch", "department", "group"):
        assert removed not in {c[0] for c in COLUMNS}  # the organisation columns are gone


def test_default_columns_full_and_compact(qtbot, table):
    compact = TaskTable(compact=True)
    qtbot.addWidget(compact)
    assert table.visible_columns() == [c[0] for c in COLUMNS if c[2]]
    assert compact.visible_columns() == [c[0] for c in COLUMNS if c[3]]
    assert len(compact.visible_columns()) < len(table.visible_columns())
    assert {"id", "title", "due", "deadline"} <= set(compact.visible_columns())
    assert compact.verticalHeader().defaultSectionSize() < table.verticalHeader().defaultSectionSize()


def test_set_visible_columns_keeps_the_column_order(table):
    table.set_visible_columns(["status", "title", "id"])
    assert table.visible_columns() == ["id", "title", "status"]
    table.set_visible_columns([c[0] for c in COLUMNS])
    assert len(table.visible_columns()) == 13
    assert not table.isColumnHidden(0) and not table.isColumnHidden(12)


def test_set_visible_columns_ignores_unknown_keys_and_falls_back_to_the_defaults(table):
    defaults = table.visible_columns()
    table.set_visible_columns(["title", "no_such_column"])
    assert table.visible_columns() == ["title"]
    table.set_visible_columns([])
    assert table.visible_columns() == defaults
    table.set_visible_columns(["no_such_column"])
    assert table.visible_columns() == defaults


def test_saved_keys_of_the_removed_organisation_columns_are_ignored(table):
    """A workspace saved before the removal still lists branch, department and group as visible columns."""
    table.set_visible_columns(["title", "branch", "status", "department", "group"])
    assert table.visible_columns() == ["title", "status"]
    defaults = [c[0] for c in COLUMNS if c[2]]
    table.set_visible_columns(["branch", "department", "group"])  # nothing valid is left: the defaults
    assert table.visible_columns() == defaults


def test_header_titles_are_hebrew_and_right_aligned(qtbot, table):
    titles = [table.model().headerData(i, Qt.Orientation.Horizontal) for i in range(13)]
    assert titles == SPEC_COLUMNS
    assert table.layoutDirection() == Qt.LayoutDirection.RightToLeft
    # look at the painted header: the text of the wide title column must hug its right edge
    header = table.horizontalHeader()
    image = header.viewport().grab().toImage()
    title = 1
    left = header.sectionViewportPosition(title)
    right = left + header.sectionSize(title)
    dark = [
        x
        for x in range(left, right)
        for y in range(image.height())
        if QColor(image.pixel(x, y)).lightness() < 100
    ]
    assert dark, "the header text was not painted"
    assert max(dark) > right - 40 and min(dark) > left + (right - left) // 2


# ----------------------------------------------------------------------------------------------- rendering


def test_cells_render_dates_numbers_and_deadline_text(table):
    overdue = make_row(
        10, days=-3, responsible_name="דנה", priority_name="גבוהה", steps_total=4, steps_done=1
    )
    table.set_rows([overdue])
    assert cell(table, 0, "id") == "10"
    assert cell(table, 0, "title") == "משימה 10"
    assert cell(table, 0, "due") == (TODAY - timedelta(days=3)).strftime("%d/%m/%Y")
    assert plain(cell(table, 0, "days_left")) == "-3"
    assert cell(table, 0, "deadline") == overdue.deadline_label == "באיחור של 3 ימים"
    assert cell(table, 0, "progress") == "25%"
    assert cell(table, 0, "responsible") == "דנה" and cell(table, 0, "priority") == "גבוהה"


def test_days_left_is_empty_when_closed_or_without_deadline(table):
    table.set_rows(
        [make_row(1, days=5, kind="done"), make_row(2, days=None), make_row(3, days=0), make_row(4, days=2)]
    )
    assert [plain(v) for v in column_of(table, "days_left")] == ["", "", "0", "2"]
    assert plain(cell(table, 0, "due")) != ""  # a closed task still shows its due date
    assert cell(table, 1, "due") == ""
    assert column_of(table, "deadline") == ["הושלם", "ללא מועד יעד", "היום", "עוד יומיים"]


def test_negative_days_are_a_left_to_right_run_so_the_minus_sign_stays_on_the_left(table):
    table.set_rows([make_row(1, days=-3)])
    text = cell(table, 0, "days_left")
    assert text.startswith(RUN_START) and text.endswith(RUN_END) and plain(text) == "-3"


@pytest.mark.parametrize(
    ("days", "kind", "state"),
    [
        (10, "in_progress", "ok"),
        (2, "waiting", "soon"),
        (-1, "blocked", "overdue"),
        (None, "not_started", "none"),
        (4, "done", "closed"),
    ],
)
def test_deadline_cell_has_dot_text_and_matching_colour(table, days, kind, state):
    row = make_row(1, days=days, kind=kind)
    assert row.deadline == state
    table.set_rows([row])
    assert cell(table, 0, "deadline") == row.deadline_label != ""
    assert (
        cell(table, 0, "deadline", Qt.ItemDataRole.ForegroundRole).color().name().upper()
        == DEADLINE_COLORS[state][1].upper()
    )
    assert not cell(table, 0, "deadline", Qt.ItemDataRole.DecorationRole).isNull()
    # the dot is really painted in the dot colour of the state
    image = table.viewport().grab().toImage()
    cell_rect = table.visualRect(table.model().index(0, [c[0] for c in COLUMNS].index("deadline")))
    dot_colour = QColor(DEADLINE_COLORS[state][0]).name()
    found = {
        QColor(image.pixel(x, cell_rect.center().y())).name()
        for x in range(cell_rect.left(), cell_rect.right())
    }
    assert dot_colour in found


def test_each_deadline_state_has_its_own_dot_colour():
    dots = {s: DEADLINE_COLORS[s][0] for s in ("ok", "soon", "overdue", "none")}
    assert len(set(dots.values())) == 4
    assert {s: task_table._dot(s) for s in dots}  # drawing works for every state


def test_progress_cell_draws_a_bar_and_a_percentage(table):
    table.set_rows([make_row(1, steps_total=2, steps_done=2), make_row(2, steps_total=4, steps_done=0)])
    assert column_of(table, "progress") == ["100%", "0%"]
    assert cell(table, 0, "progress", Qt.ItemDataRole.ToolTipRole) == "2 מתוך 2 שלבים הושלמו"
    assert cell(table, 1, "progress", Qt.ItemDataRole.ToolTipRole) == "0 מתוך 4 שלבים הושלמו"
    image = table.viewport().grab().toImage()
    col = [c[0] for c in COLUMNS].index("progress")
    full = table.visualRect(table.model().index(0, col))
    empty = table.visualRect(table.model().index(1, col))
    accent, track = QColor(COLORS["accent"]).name(), QColor(COLORS["border"]).name()
    # RTL: the bar starts at the right edge of the cell; text ("NN%") is at the left
    bar_x = full.right() - 20
    assert QColor(image.pixel(bar_x, full.center().y())).name() == accent
    assert QColor(image.pixel(bar_x, empty.center().y())).name() == track
    assert QColor(image.pixel(full.left() + 4, full.top() + 2)).name() != accent


def test_progress_without_steps_is_binary_and_says_so_in_the_tooltip(table):
    table.set_rows([make_row(1, kind="done"), make_row(2)])
    assert column_of(table, "progress") == ["100%", "0%"]
    assert cell(table, 0, "progress", Qt.ItemDataRole.ToolTipRole) == "אין שלבים במשימה"


def test_an_archived_task_is_greyed_out_and_marked_in_words(table):
    live = make_row(1, days=-3, steps_total=2, steps_done=1)
    archived = make_row(2, days=-3, steps_total=2, steps_done=1, archived=True, responsible_name="דנה")
    table.set_rows([live, archived])
    assert cell(table, 0, "title") == "משימה 1" and cell(table, 1, "title") == "משימה 2" + task_table.ARCHIVED
    assert task_table.ARCHIVED == " (בארכיון)"
    muted = QColor(COLORS["muted"]).name()
    for key in ("id", "title", "responsible", "due", "deadline", "progress"):
        assert cell(table, 1, key, Qt.ItemDataRole.ForegroundRole).color().name() == muted, key
    assert cell(table, 0, "title", Qt.ItemDataRole.ForegroundRole) is None  # a live task keeps the normal colour
    # the words of the deadline stay, the colour does not shout: red text and a red dot become grey
    assert cell(table, 1, "deadline") == archived.deadline_label == "באיחור של 3 ימים"
    assert cell(table, 0, "deadline", Qt.ItemDataRole.ForegroundRole).color().name().upper() == (
        DEADLINE_COLORS["overdue"][1].upper()
    )
    image = table.viewport().grab().toImage()
    column = [c[0] for c in COLUMNS].index("deadline")
    colours = {}
    for row in (0, 1):
        rect = table.visualRect(table.model().index(row, column))
        colours[row] = {
            QColor(image.pixel(x, rect.center().y())).name()
            for x in range(rect.left(), rect.right())
        }
    assert QColor(DEADLINE_COLORS["overdue"][0]).name() in colours[0]
    assert QColor(DEADLINE_COLORS["overdue"][0]).name() not in colours[1]
    assert QColor(DEADLINE_COLORS["closed"][0]).name() in colours[1]


def test_an_archived_task_still_sorts_selects_and_keeps_its_grey_when_selected(qtbot, table):
    table.set_rows([make_row(1, title="ב"), make_row(2, title="א", archived=True), make_row(3, title="ג")])
    click_header(qtbot, table, "title")
    assert ids(table) == [2, 1, 3]  # the marker is not part of the sort text
    table.select_id(2)
    assert table.selected_ids() == [2]
    option = QStyleOptionViewItem()
    table.itemDelegate().initStyleOption(option, table.model().index(0, 1))
    assert option.palette.highlightedText().color().name() == QColor(COLORS["muted"]).name()


def test_no_latin_letters_in_any_text_of_the_table(table):
    table.set_rows(
        [make_row(i, days=i - 3, steps_total=3, steps_done=1, type_name="ניהול ניסויים") for i in range(1, 9)]
    )
    texts = [table.model().headerData(i, Qt.Orientation.Horizontal) for i in range(len(COLUMNS))] + [EMPTY_TEXT]
    for row in range(table.model().rowCount()):
        for col in range(len(COLUMNS)):
            index = table.model().index(row, col)
            texts += [str(index.data() or ""), str(index.data(Qt.ItemDataRole.ToolTipRole) or "")]
    assert not [t for t in texts if re.search("[A-Za-z]", t)]


# ----------------------------------------------------------------------------------------------- sorting


def test_without_a_click_rows_are_in_task_number_order(table):
    table.set_rows([make_row(30), make_row(4), make_row(12)])
    assert ids(table) == [4, 12, 30]
    assert table.horizontalHeader().sortIndicatorSection() == -1


def test_sort_numbers_numerically_not_as_text(qtbot, table):
    table.set_rows([make_row(i, days=d) for i, d in ((2, 9), (10, -4), (1, 30), (100, 0))])
    click_header(qtbot, table, "days_left")
    assert ids(table) == [10, 100, 2, 1]  # -4, 0, 9, 30
    click_header(qtbot, table, "days_left")
    assert ids(table) == [1, 2, 100, 10]
    click_header(qtbot, table, "id")
    assert ids(table) == [1, 2, 10, 100]  # 2 before 10 before 100, not "1", "10", "100", "2"


def test_a_third_click_goes_back_to_task_number_order(qtbot, table):
    table.set_rows([make_row(1, days=9), make_row(2, days=1), make_row(3, days=5)])
    for expected in ([2, 3, 1], [1, 3, 2], [1, 2, 3]):
        click_header(qtbot, table, "days_left")
        assert ids(table) == expected


def test_dates_sort_chronologically_and_empty_values_are_always_last(qtbot, table):
    table.set_rows(
        [
            make_row(1, days=30),
            make_row(2, days=None),
            make_row(3, days=-20),
            make_row(4, days=400),
            make_row(5, days=None),
        ]
    )
    click_header(qtbot, table, "due")
    assert ids(table) == [3, 1, 4, 2, 5]
    click_header(qtbot, table, "due")
    assert ids(table) == [4, 1, 3, 2, 5]  # still last, in task-number order


def test_hebrew_text_sorts_with_the_hebrew_collation_and_numbers_inside_text(qtbot, table):
    titles = {1: "תרביות", 2: "אבחון 10", 3: "אבחון 9", 4: "בְּדִיקָה", 5: "שלום", 6: "ךךך", 7: "Alpha"}
    table.set_rows([make_row(i, title=t) for i, t in titles.items()])
    click_header(qtbot, table, "title")
    shown = [cell(table, r, "title") for r in range(7)]
    assert shown[0] == "Alpha"  # Latin letters are before Hebrew ones
    assert shown.index("אבחון 9") < shown.index("אבחון 10") < shown.index("בְּדִיקָה")  # "9" before "10"
    assert shown.index("בְּדִיקָה") < shown.index("שלום") < shown.index("תרביות")
    # a final letter sorts with its normal letter (כ), which is before ש
    assert shown.index("ךךך") < shown.index("שלום")


def test_the_enterer_column_is_hidden_until_chosen_then_shows_sorts_and_keeps_empty_last(qtbot, table, wide_table):
    enterer = next(c for c in COLUMNS if c[0] == "enterer")
    assert enterer[1] == "מזין המשימה" and not enterer[2] and not enterer[3]  # off by default, full and compact
    assert "enterer" not in table.visible_columns()
    table = wide_table
    table.set_rows([make_row(1, enterer_name="יוסי"), make_row(2), make_row(3, enterer_name="דנה")])
    assert column_of(table, "enterer") == ["יוסי", "", "דנה"]
    click_header(qtbot, table, "enterer")
    assert ids(table) == [3, 1, 2]
    click_header(qtbot, table, "enterer")
    assert ids(table) == [1, 3, 2]


def test_empty_text_is_last_in_both_directions(qtbot, wide_table):
    table = wide_table
    table.set_rows([make_row(1, responsible_name="יוסי"), make_row(2), make_row(3, responsible_name="דנה")])
    click_header(qtbot, table, "responsible")
    assert ids(table) == [3, 1, 2]
    click_header(qtbot, table, "responsible")
    assert ids(table) == [1, 3, 2]


def test_priority_and_status_follow_the_configured_order_and_the_deadline_column_follows_days_left(
    qtbot, wide_table
):
    table = wide_table
    rows = [
        make_row(
            1, days=5, priority_id=2, priority_name="נמוכה", priority_rank=9, status_name="א", status_rank=3
        ),
        make_row(
            2, days=-2, priority_id=1, priority_name="קריטית", priority_rank=1, status_name="ב", status_rank=1
        ),
        make_row(
            3, days=1, priority_id=3, priority_name="גבוהה", priority_rank=4, status_name="ג", status_rank=2
        ),
        make_row(4, days=1, kind="done", status_name="ד", status_rank=0),
    ]
    table.set_rows(rows)
    click_header(qtbot, table, "priority")
    assert ids(table) == [2, 3, 1, 4]  # critical first; a task without priority last
    click_header(qtbot, table, "status")
    assert ids(table) == [4, 2, 3, 1]
    click_header(qtbot, table, "deadline")
    assert ids(table) == [2, 3, 1, 4]  # overdue, due soon, on time, closed (no days left) last


def test_progress_sorts_numerically(qtbot, table):
    table.set_rows(
        [make_row(1, steps_total=3, steps_done=1), make_row(2, steps_total=2, steps_done=2), make_row(3)]
    )
    click_header(qtbot, table, "progress")
    assert [cell(table, r, "progress") for r in range(3)] == ["0%", "33%", "100%"]


def test_the_sort_order_survives_new_rows(qtbot, table):
    table.set_rows([make_row(1, days=9), make_row(2, days=1)])
    click_header(qtbot, table, "days_left")
    table.set_rows([make_row(1, days=9), make_row(2, days=1), make_row(3, days=5), make_row(4, days=-1)])
    assert ids(table) == [4, 2, 3, 1]
    assert table.horizontalHeader().sortIndicatorSection() == [c[0] for c in COLUMNS].index("days_left")


# ----------------------------------------------------------------------------------------------- selection


def test_select_id_selects_only_that_task_and_makes_it_current(table):
    table.set_rows([make_row(i) for i in range(1, 6)])
    table.select_id(3)
    assert table.selected_ids() == [3] and table.current_id() == 3
    table.select_id(5)
    assert table.selected_ids() == [5] and table.current_id() == 5
    table.select_id(999)  # not in the table: nothing changes
    assert table.selected_ids() == [5]


def test_nothing_selected_at_first(table):
    table.set_rows([make_row(1), make_row(2)])
    assert table.selected_ids() == [] and table.current_id() is None


def test_selection_by_task_number_survives_refresh_with_other_rows_and_order(qtbot, table):
    table.set_rows([make_row(i, days=i) for i in range(1, 8)])
    click_header(qtbot, table, "days_left")
    click_header(qtbot, table, "days_left")  # descending: 7 .. 1
    table.select_id(3)
    table.set_rows([make_row(i, days=i) for i in (9, 1, 3, 5, 12, 7)])
    assert ids(table) == [12, 9, 7, 5, 3, 1]  # the sort order stayed
    assert table.selected_ids() == [3] and table.current_id() == 3


def test_multi_selection_with_ctrl_and_shift_and_it_survives_refresh(qtbot, table):
    table.set_rows([make_row(i) for i in range(1, 9)])
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=row_pos(table, 1))
    qtbot.mouseClick(
        table.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ControlModifier,
        pos=row_pos(table, 4),
    )
    qtbot.mouseClick(
        table.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ControlModifier,
        pos=row_pos(table, 5),
    )
    assert table.selected_ids() == [2, 5, 6]
    table.set_rows([make_row(i) for i in (6, 5, 4, 3, 2, 1, 20)])
    assert table.selected_ids() == [2, 5, 6]
    qtbot.mouseClick(
        table.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, pos=row_pos(table, 6)
    )
    assert table.selected_ids() == [6, 20]  # the range from the current row (6) to the clicked row (20)


def test_selection_of_a_task_that_disappears_is_dropped_and_announced_once(qtbot, table):
    table.set_rows([make_row(i) for i in range(1, 5)])
    table.select_id(2)
    with qtbot.waitSignal(table.selection_changed, timeout=500):
        table.set_rows([make_row(1), make_row(3)])
    assert table.selected_ids() == [] and table.current_id() is None


def test_a_refresh_that_keeps_the_selection_is_not_announced(qtbot, table):
    table.set_rows([make_row(i) for i in range(1, 5)])
    table.select_id(2)
    seen = []
    table.selection_changed.connect(lambda: seen.append(1))
    table.set_rows([make_row(i, title="אחר") for i in range(1, 6)])
    assert seen == [] and table.selected_ids() == [2]


def test_user_selection_is_announced(qtbot, table):
    table.set_rows([make_row(i) for i in range(1, 5)])
    with qtbot.waitSignal(table.selection_changed, timeout=500):
        qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=row_pos(table, 2))
    assert table.selected_ids() == [3]


def test_selection_survives_sorting_and_the_sorted_row_is_visible(qtbot, table):
    table.resize(1300, 200)
    table.set_rows([make_row(i, days=(i * 7) % 50) for i in range(1, 60)])
    table.select_id(40)
    click_header(qtbot, table, "days_left")
    assert table.selected_ids() == [40] and table.current_id() == 40
    row = ids(table).index(40)
    assert table.viewport().rect().contains(table.visualRect(table._index(row)).center())


def test_selection_works_when_the_number_column_is_hidden(table):
    table.set_visible_columns(["title", "status"])
    table.set_rows([make_row(i) for i in range(1, 6)])
    table.select_id(4)
    assert table.selected_ids() == [4] and table.current_id() == 4
    table.set_rows([make_row(i) for i in range(2, 7)])
    assert table.selected_ids() == [4]
    table.set_visible_columns(["id", "title"])
    assert table.selected_ids() == [4]


def test_scroll_position_stays_after_refresh(qtbot, table):
    rows = [make_row(i) for i in range(1, 301)]
    table.set_rows(rows)
    qtbot.wait(20)
    table.verticalScrollBar().setValue(150)  # the table scrolls by rows
    assert table.verticalScrollBar().value() == 150
    table.set_rows(rows)
    qtbot.wait(20)
    assert table.verticalScrollBar().value() == 150


def test_select_row_is_never_used():
    source = Path(task_table.__file__).read_text(encoding="utf-8")
    assert "selectRow(" not in source and "selectColumn(" not in source


# ----------------------------------------------------------------------------------------------- signals


def test_double_click_and_enter_activate_the_task(qtbot, table):
    table.set_rows([make_row(i) for i in range(1, 6)])
    with qtbot.waitSignal(table.task_activated, timeout=500) as signal:
        double_click(qtbot, table, row_pos(table, 2))
    assert signal.args == [3]
    table.select_id(5)
    with qtbot.waitSignal(table.task_activated, timeout=500) as signal:
        qtbot.keyClick(table, Qt.Key.Key_Return)
    assert signal.args == [5]
    with qtbot.waitSignal(table.task_activated, timeout=500) as signal:
        qtbot.keyClick(table, Qt.Key.Key_Enter)
    assert signal.args == [5]


def test_enter_without_a_current_row_and_double_click_on_empty_space_do_nothing(qtbot, table):
    seen = []
    table.task_activated.connect(seen.append)
    table.set_rows([make_row(1)])
    qtbot.keyClick(table, Qt.Key.Key_Return)
    double_click(qtbot, table, QPoint(50, table.viewport().height() - 20))
    assert seen == []


def test_arrow_keys_move_the_selection(qtbot, table):
    table.set_rows([make_row(i) for i in range(1, 6)])
    table.select_id(2)
    qtbot.keyClick(table, Qt.Key.Key_Down)
    assert table.selected_ids() == [3]
    qtbot.keyClick(table, Qt.Key.Key_Up)
    qtbot.keyClick(table, Qt.Key.Key_Up)
    assert table.selected_ids() == [1]


def _context_event(reason, pos: QPoint, table: TaskTable) -> None:
    event = QContextMenuEvent(reason, pos, table.viewport().mapToGlobal(pos))
    QApplication.sendEvent(table.viewport(), event)


def test_right_click_asks_the_page_for_a_menu_for_that_task(table):
    table.set_rows([make_row(i) for i in range(1, 5)])
    seen = []
    table.context_requested.connect(lambda task_id, pos: seen.append((task_id, pos)))
    pos = row_pos(table, 2)
    _context_event(QContextMenuEvent.Reason.Mouse, pos, table)
    assert seen == [(3, table.viewport().mapToGlobal(pos))]


def test_right_click_on_empty_space_gives_no_menu(table):
    table.set_rows([make_row(1)])
    seen = []
    table.context_requested.connect(lambda task_id, pos: seen.append(task_id))
    _context_event(QContextMenuEvent.Reason.Mouse, QPoint(50, table.viewport().height() - 20), table)
    assert seen == []


def test_menu_key_asks_for_a_menu_for_the_current_task(table):
    table.set_rows([make_row(i) for i in range(1, 5)])
    seen = []
    table.context_requested.connect(lambda task_id, pos: seen.append((task_id, pos)))
    _context_event(QContextMenuEvent.Reason.Keyboard, QPoint(), table)  # nothing is current yet
    assert seen == []
    table.select_id(4)
    _context_event(QContextMenuEvent.Reason.Keyboard, QPoint(), table)
    task_id, pos = seen[0]
    assert task_id == 4 and table.viewport().rect().contains(table.viewport().mapFromGlobal(pos))


# ----------------------------------------------------------------------------------------------- empty state, tooltips, speed


def test_empty_state_text_is_shown_only_without_rows(table):
    assert EMPTY_TEXT == "אין משימות להצגה"
    assert table.empty_label.text() == EMPTY_TEXT and table.empty_label.isVisible()
    assert table.empty_label.geometry() == table.viewport().rect()
    table.set_rows([make_row(1)])
    assert not table.empty_label.isVisible()
    table.set_rows([])
    assert table.empty_label.isVisible()
    assert table.model().rowCount() == 0 and table.selected_ids() == [] and table.current_id() is None


def _show_tooltip(qtbot, table: TaskTable, row: int, key: str) -> str:
    QToolTip.hideText()
    qtbot.waitUntil(lambda: QToolTip.text() == "", timeout=2000)  # Qt hides a tip after a short delay
    index = table.model().index(row, [c[0] for c in COLUMNS].index(key))
    pos = table.visualRect(index).center()
    QApplication.sendEvent(
        table.viewport(), QHelpEvent(QEvent.Type.ToolTip, pos, table.viewport().mapToGlobal(pos))
    )
    return QToolTip.text()


def tip_text(tip: str) -> str:
    """The text a tooltip shows: the tip is rich text built from the escaped task text."""
    return html.unescape(re.sub("<[^>]+>", "", tip))


def test_tooltip_only_for_text_that_does_not_fit(qtbot, table):
    long_title = "בדיקת תקינות של מערכת הניסוי המרכזית וניסוח מסמך הפרוטוקול המלא " * 3
    table.set_rows([make_row(1, title=long_title), make_row(2, title="קצר")])
    assert tip_text(_show_tooltip(qtbot, table, 0, "title")).strip() == long_title.strip()
    assert _show_tooltip(qtbot, table, 1, "title") == ""
    assert _show_tooltip(qtbot, table, 0, "progress") == "אין שלבים במשימה"


def test_tooltip_never_reads_task_text_as_html(qtbot, table):
    title = "מדידת H<sub>2</sub>O ו-<b>pH</b> &lt; 7 " * 4
    table.set_rows([make_row(1, title=title)])
    tip = _show_tooltip(qtbot, table, 0, "title")
    assert "<sub>" not in tip and "<b>" not in tip
    assert tip_text(tip).strip() == title.strip()


def test_five_thousand_rows_without_lag(qtbot, wide_table):
    table = wide_table
    rows = [
        make_row(
            i,
            days=i % 90 - 30,
            title=f"משימה מספר {i}",
            responsible_name=f"אדם {i % 50}",
            steps_total=4,
            steps_done=i % 4,
        )
        for i in range(1, 5001)
    ]
    start = time.perf_counter()
    table.set_rows(rows)
    qtbot.wait(10)
    assert time.perf_counter() - start < 1.5
    for key in ("title", "due", "responsible", "progress", "id"):
        start = time.perf_counter()
        click_header(qtbot, table, key)
        assert time.perf_counter() - start < 1.5, key
    table.select_id(2500)
    table.selectAll()
    start = time.perf_counter()
    table.set_rows(list(reversed(rows)))
    assert time.perf_counter() - start < 1.5
    assert len(table.selected_ids()) == 5000 and table.current_id() == 2500
    assert table.model().rowCount() == 5000


def test_title_column_fills_the_free_width_and_never_gets_tiny(table):
    table.resize(1500, 300)
    wide = table.columnWidth(1)
    table.resize(700, 300)
    narrow = table.columnWidth(1)
    assert wide > narrow >= 180
    table.set_visible_columns(["title", "id"])
    table.resize(900, 300)
    assert table.columnWidth(1) > 600
