"""Adversarial review, lens 1 (behaviour and robustness) of FilterPanel and TaskTable.

A hurried, hostile user: wheel over drop-downs, typing dates key by key, collapsing and resizing, odd texts
(line breaks from an Excel import, bidi marks, huge names), rapid header clicks and refreshes, stale ids,
a database that fails for a moment. Every test is bounded (no loop without an end, no modal dialog; the
`dialogs` fixture fails the test if a message box is requested).
"""

from __future__ import annotations

import random
import sqlite3
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QHelpEvent, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QDateEdit,
    QLabel,
    QScrollArea,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from manager_ist.logic import TaskRow
from manager_ist.ui.app import COLORS
from manager_ist.ui.filters import ALL, FilterPanel
from manager_ist.ui.task_table import COLUMNS, TaskTable

TODAY = date(2026, 12, 10)
KEYS = [c[0] for c in COLUMNS]


# ------------------------------------------------------------------------------------------------ helpers


def make_row(task_id: int, days: int | None = None, kind: str = "in_progress", **fields) -> TaskRow:
    due = None if days is None else (TODAY + timedelta(days=days)).isoformat()
    fields.setdefault("title", f"משימה {task_id}")
    return TaskRow(id=task_id, current_due=due, status_kind=kind, **fields).derive(TODAY)


def cell(table: TaskTable, row: int, key: str, role=Qt.ItemDataRole.DisplayRole):
    return table.model().index(row, KEYS.index(key)).data(role)


def ids(table: TaskTable) -> list[int]:
    return [int(cell(table, r, "id")) for r in range(table.model().rowCount())]


def click_header(qtbot, table: TaskTable, key: str) -> None:
    header = table.horizontalHeader()
    qtbot.mouseClick(
        header.viewport(),
        Qt.MouseButton.LeftButton,
        pos=QPoint(header.sectionViewportPosition(KEYS.index(key)) + 10, 5),
    )


def row_pos(table: TaskTable, row: int) -> QPoint:
    return table.visualRect(table._index(row)).center()


def hover(table: TaskTable, pos: QPoint) -> str:
    """The tooltip text a hover at `pos` (viewport coordinates) produces."""
    QToolTip.hideText()
    QApplication.sendEvent(
        table.viewport(), QHelpEvent(QEvent.Type.ToolTip, pos, table.viewport().mapToGlobal(pos))
    )
    return QToolTip.text()


def wheel(widget: QWidget, delta: int = -120) -> None:
    centre = QPointF(widget.rect().center())
    event = QWheelEvent(
        centre,
        QPointF(widget.mapToGlobal(centre.toPoint())),
        QPoint(0, 0),
        QPoint(0, delta),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)


@pytest.fixture
def table(qtbot):
    widget = TaskTable()
    qtbot.addWidget(widget)
    widget.resize(1300, 500)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


@pytest.fixture
def data(ctx):
    r = ctx.repo
    d = SimpleNamespace()
    d.alpha, d.beta = r.add_item("project", "פרויקט אלפא"), r.add_item("project", "פרויקט בטא")
    d.proteins, d.cultures = r.add_item("subject", "חלבונים"), r.add_item("subject", "תרביות")
    d.expression = r.add_subtopic(d.proteins, "ביטוי")
    d.culture_expression = r.add_subtopic(d.cultures, "ביטוי")
    d.dana = r.add_person("דנה כהן")
    for title, due in (("א", "2025-03-05"), ("ב", "2026-12-20"), ("ג", "2027-01-10")):
        r.save_task(
            {"title": title, "current_due": due, "responsible_id": d.dana, "project_id": d.alpha}, [], []
        )
    ctx.set_today(TODAY)
    return d


@pytest.fixture
def panel(qtbot, ctx, data):
    widget = FilterPanel(ctx)
    qtbot.addWidget(widget)
    widget.resize(1134, 300)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


# ------------------------------------------------------------------------------------------------ FilterPanel


@pytest.fixture
def scrolled_panel(qtbot, ctx, data):
    """The panel at the top of a scroll area, like on the dashboard."""
    page = QScrollArea()
    panel = FilterPanel(ctx)
    page.setWidget(panel)
    page.setWidgetResizable(True)
    qtbot.addWidget(page)
    page.resize(1100, 600)
    page.show()
    qtbot.waitExposed(page)
    yield panel  # `page` must stay alive for the test: qtbot only keeps a weak reference, and a parentless widget
    # that is garbage collected takes the panel with it ("Internal C++ object (FilterPanel) already deleted")


def test_scrolling_the_page_over_a_drop_down_never_changes_a_filter(ctx, scrolled_panel):
    """A wheel turn over a field that has no focus scrolls the page; it must not silently change 'פרויקט'."""
    for field in ("project_id", "subject_id", "month", "year"):
        for delta in (-120, 120, -120):
            wheel(scrolled_panel.combos[field], delta)
    assert ctx.filters.value.active_count() == 0, ctx.filters.value


def test_scrolling_the_page_over_a_date_field_never_fills_it(ctx, scrolled_panel):
    for edit in (scrolled_panel.date_from, scrolled_panel.date_to):
        wheel(edit.findChild(QDateEdit), 120)
        wheel(edit.findChild(QDateEdit), -120)
    assert ctx.filters.value.date_from is None and ctx.filters.value.date_to is None


def test_typing_a_later_year_into_the_end_date_keeps_the_start_date(qtbot, ctx, panel):
    """Edit only the end date, key by key (day, month, then year): the intermediate states (new day and month in
    the old year) may be before the start date, and must not drag the start date along."""
    ctx.filters.set(date_from="2026-11-15", date_to="2026-12-20")
    edit = panel.date_to.findChild(QDateEdit)
    edit.setFocus()
    edit.setSelectedSection(QDateEdit.Section.DaySection)
    for key in (
        Qt.Key.Key_1,
        Qt.Key.Key_0,
        Qt.Key.Key_0,
        Qt.Key.Key_1,
        Qt.Key.Key_2,
        Qt.Key.Key_0,
        Qt.Key.Key_2,
        Qt.Key.Key_7,
    ):
        qtbot.keyClick(edit, key)
    assert ctx.filters.value.date_to == "2027-01-10", ctx.filters.value
    assert ctx.filters.value.date_from == "2026-11-15", (
        "the start date was changed while only the end date was edited"
    )
    assert panel.date_from.date_iso() == "2026-11-15"


def test_a_failed_reload_does_not_wedge_the_panel(qtbot, ctx, panel, data, monkeypatch):
    """One failing read (database busy, drive gone for a moment) must leave the panel usable afterwards."""
    real = ctx.repo.list_people

    def failing(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ctx.repo, "list_people", failing)
    with qtbot.capture_exceptions():
        ctx.data_changed.emit()
    monkeypatch.setattr(ctx.repo, "list_people", real)  # the database is back; nothing reloads the panel yet
    combo = panel.combos["project_id"]
    combo.setCurrentIndex(combo.findData(data.beta))
    assert ctx.filters.value.project_id == data.beta, "the panel ignores the user after one failed reload"


def test_collapse_narrow_expand_in_a_page_arranges_for_the_new_width(qtbot, ctx, data):
    page = QWidget()
    column = QVBoxLayout(page)
    panel = FilterPanel(ctx)
    column.addWidget(panel)
    column.addWidget(QLabel("תוכן"), 1)
    qtbot.addWidget(page)
    page.resize(1700, 700)
    page.show()
    qtbot.waitExposed(page)
    qtbot.wait(20)
    panel.toggle_button.click()
    page.resize(870, 700)
    qtbot.wait(30)
    panel.toggle_button.click()
    qtbot.wait(30)
    cells = panel._cells
    rows = {c.geometry().y() for c in cells}
    assert len(rows) == 3, f"{len(rows)} rows at 870 px"
    body = panel.body.rect()
    assert all(body.contains(c.geometry()) for c in cells)
    for i, a in enumerate(cells):
        for b in cells[i + 1 :]:
            assert not a.geometry().intersects(b.geometry())


def test_a_very_long_name_does_not_make_the_drop_down_wider_than_the_screen(qtbot, ctx, data):
    ctx.repo.add_item("project", "פרויקט " + "מאוד " * 150)  # a pasted paragraph
    panel = FilterPanel(ctx)
    qtbot.addWidget(panel)
    panel.resize(1134, 300)
    panel.show()
    qtbot.waitExposed(panel)
    screen = panel.screen().availableGeometry()
    combo = panel.combos["project_id"]
    assert combo.view().minimumWidth() <= screen.width()
    combo.showPopup()
    try:
        popup = combo.view().window()
        assert popup.width() <= screen.width() and screen.contains(popup.geometry().center())
    finally:
        combo.hidePopup()


def test_hostile_names_are_listed_verbatim_and_select_the_right_id(qtbot, ctx, data):
    names = ["‏פרויקט‎ with RTL ‮mark", "<b>bold</b> & ampersand", "שורה\nשנייה", "  ", "א" * 3000]
    added = {}
    for name in names:
        try:
            added[name] = ctx.repo.add_item("project", name)
        except Exception:
            continue
    ctx.refresh()
    panel = FilterPanel(ctx)
    qtbot.addWidget(panel)
    combo = panel.combos["project_id"]
    for name, item_id in added.items():
        index = combo.findData(item_id)
        assert index > 0 and combo.itemText(index) == name.strip()
        combo.setCurrentIndex(index)
        assert ctx.filters.value.project_id == item_id
    combo.setCurrentIndex(0)
    assert ctx.filters.value.project_id is None


def test_hostile_text_in_the_name_box_is_taken_as_plain_words(qtbot, ctx, panel, data):
    """Quotes, wildcards, markup, bidi marks and a huge paste are only text to look for: no error, no match by
    accident, and the box and the state keep the text exactly as typed."""
    for text in ("'; DROP TABLE task; --", "%", "_", "<b>א</b>", "‮אב", "\\", "א" * 5000, " " * 40):
        with qtbot.capture_exceptions() as caught:
            panel.title_edit.setText(text)
            qtbot.keyClick(panel.title_edit, Qt.Key.Key_Return)
        assert caught == [] and ctx.filters.value.title == text == panel.title_edit.text()
        assert [r.title for r in ctx.filtered()] == ([] if text.strip() else [r.title for r in ctx.tasks()])
    panel.title_edit.clear()
    assert len(ctx.filtered()) == 3


def test_the_panel_follows_the_state_through_random_user_and_data_actions(qtbot, ctx, panel, data):
    """Display and state agree after every action of a random sequence (seeded, bounded)."""
    rng = random.Random(7)
    ctx.repo.add_person("אבי לוי")
    for _ in range(150):
        action = rng.choice(["pick", "pick", "pick", "reset", "refresh", "toggle", "external", "date", "name"])
        if action == "pick":
            field = rng.choice(list(panel.combos))
            combo = panel.combos[field]
            combo.setCurrentIndex(rng.randrange(combo.count()))
        elif action == "name":
            panel.title_edit.setText(rng.choice(["", "א", "משימה", "  ב  ג "]))
            qtbot.keyClick(panel.title_edit, Qt.Key.Key_Return)  # Enter applies the text without the pause
        elif action == "reset":
            panel.reset_button.click()
        elif action == "refresh":
            ctx.refresh()
        elif action == "toggle":
            panel.toggle_button.click()
        elif action == "external":
            ctx.filters.set(
                project_id=rng.choice([None, data.alpha, data.beta]),
                month=rng.choice([None, 3, 12]),
                title=rng.choice(["", "ג", "משימה"]),
            )
        else:
            panel.date_from.set_date_iso(rng.choice([None, "2026-01-01", "2026-12-31"]))
        f = ctx.filters.value
        for field, combo in panel.combos.items():
            assert combo.currentData() == getattr(f, field), (action, field, f)
        assert panel.date_from.date_iso() == f.date_from and panel.date_to.date_iso() == f.date_to
        assert panel.title_edit.text() == f.title, (action, f)
        suffix = f" ({f.active_count()})" if f.active_count() else ""
        assert panel.reset_button.text() == "איפוס מסננים" + suffix
        if f.date_from and f.date_to:
            assert f.date_from <= f.date_to, f


def test_deleting_the_panel_leaves_the_context_quiet(qtbot, ctx, data):
    panel = FilterPanel(ctx)
    qtbot.addWidget(panel)
    shiboken6.delete(panel)
    with qtbot.capture_exceptions() as exceptions:
        ctx.refresh()
        ctx.filters.set(project_id=data.alpha, title="משימה")
        ctx.filters.reset()
        QApplication.processEvents()
    assert exceptions == []


def test_two_panels_on_one_context_show_the_same_state(qtbot, ctx, data):
    first, second = FilterPanel(ctx), FilterPanel(ctx)
    for p in (first, second):
        qtbot.addWidget(p)
        p.show()  # a hidden panel reads the new choices only when it is shown
    seen = []
    ctx.filters.changed.connect(lambda: seen.append(1))
    first.combos["project_id"].setCurrentIndex(first.combos["project_id"].findData(data.beta))
    assert second.combos["project_id"].currentData() == data.beta and len(seen) == 1
    second.reset_button.click()
    assert first.combos["project_id"].currentData() is None and len(seen) == 2
    ctx.repo.add_item("project", "פרויקט גמא")
    ctx.refresh()
    assert "פרויקט גמא" in [
        first.combos["project_id"].itemText(i) for i in range(first.combos["project_id"].count())
    ]
    first.title_edit.setText("משימה")
    qtbot.keyClick(first.title_edit, Qt.Key.Key_Return)
    assert second.title_edit.text() == "משימה" and len(seen) == 3  # the other panel shows the name too
    second.reset_button.click()
    assert first.title_edit.text() == "" and len(seen) == 4


def test_a_large_organisation_reloads_quickly(qtbot, ctx):
    for i in range(300):
        ctx.repo.add_person(f"אדם {i}")
    for i in range(400):
        ctx.repo.save_task(
            {"title": f"משימה {i}", "current_due": f"20{20 + i % 9}-0{1 + i % 9}-1{i % 9}"}, [], []
        )
    ctx.set_today(TODAY)
    panel = FilterPanel(ctx)
    qtbot.addWidget(panel)
    start = time.perf_counter()
    for _ in range(10):
        ctx.refresh()
    assert time.perf_counter() - start < 5
    assert ALL == panel.combos["year"].itemText(0)


def test_collapsed_panel_with_every_filter_has_only_hebrew_and_digits(
    qtbot, ctx, panel, data, latin_leftovers
):
    ctx.filters.set(
        project_id=data.alpha, subject_id=data.proteins, subtopic_id=data.expression, month=3, year=2026,
        date_from="2026-01-01", text="תא", title="משימה",
    )  # fmt: skip
    panel.toggle_button.click()
    assert panel.toggle_button.text() == "מסננים פעילים: 7"
    assert latin_leftovers(panel) == []


# ------------------------------------------------------------------------------------------------ TaskTable


def test_a_refresh_that_only_reorders_the_selected_rows_is_not_a_selection_change(qtbot, table):
    table.set_rows([make_row(1, days=9), make_row(2, days=1), make_row(3, days=5)])
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=row_pos(table, 0))
    qtbot.mouseClick(
        table.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ControlModifier,
        pos=row_pos(table, 1),
    )
    assert table.selected_ids() == [1, 2]
    seen = []
    table.selection_changed.connect(lambda: seen.append(table.selected_ids()))
    click_header(qtbot, table, "days_left")  # 2, 3, 1: the same two tasks are selected, in another order
    assert sorted(table.selected_ids()) == [1, 2]
    assert seen == [], f"selection_changed fired {len(seen)} times although the same tasks stay selected"


def _accent_outside(table: TaskTable, column: int) -> list[int]:
    """x positions on the first row, outside `column`, that are painted in the accent colour (the progress bar)."""
    image = table.viewport().grab().toImage()
    accent = QColor(COLORS["accent"]).name()
    rect = table.visualRect(table.model().index(0, column))
    return [
        x
        for x in range(image.width())
        if not rect.left() <= x <= rect.right() and QColor(image.pixel(x, rect.center().y())).name() == accent
    ]


def test_a_narrow_progress_column_paints_only_inside_its_cell(qtbot, table):
    table.set_rows([make_row(i, steps_total=4, steps_done=4) for i in range(1, 4)])
    column = KEYS.index("progress")
    assert _accent_outside(table, column) == []  # control: at the normal width the bar stays in its cell
    table.setColumnWidth(column, 30)  # the user drags the column border
    qtbot.wait(20)
    outside = _accent_outside(table, column)
    assert outside == [], f"the bar spills into the neighbouring columns at x={outside[:5]}"


def test_text_with_line_breaks_can_still_be_read_in_full(qtbot):
    """Imported Excel cells often contain line breaks. In a row that shows one line, the rest must be in a tooltip
    (or the text must be one line)."""
    compact = TaskTable(compact=True)
    qtbot.addWidget(compact)
    compact.resize(1000, 300)
    compact.show()
    qtbot.waitExposed(compact)
    compact.set_rows([make_row(1, title="שורה ראשונה\nשורה שנייה"), make_row(2, responsible_name="דנה\nכהן")])
    for row, key in ((0, "title"), (1, "responsible")):
        shown = cell(compact, row, key)
        if "\n" in shown:
            tip = hover(compact, compact.visualRect(compact.model().index(row, KEYS.index(key))).center())
            assert shown.split("\n")[-1] in tip, f"{key}: the second line is neither shown nor in a tooltip"


def test_a_huge_title_is_fast_to_sort_and_paint(qtbot, table):
    rows = [make_row(i, title=f"{'מערכת ניסוי ' * 150}{i}") for i in range(1, 301)]
    start = time.perf_counter()
    table.set_rows(rows)
    click_header(qtbot, table, "title")
    table.viewport().grab()
    assert time.perf_counter() - start < 3
    start = time.perf_counter()
    hover(table, row_pos(table, 0))
    assert time.perf_counter() - start < 1.5


def test_random_refreshes_sorts_and_selections_keep_the_selected_set_exact(qtbot, table):
    rng = random.Random(11)
    everything = [make_row(i, days=rng.choice([None, -5, 0, 3, 9, 30]), steps_total=rng.choice([0, 2, 4]),
                           steps_done=rng.choice([0, 1])) for i in range(1, 501)]  # fmt: skip
    table.set_rows(everything)
    expected: set[int] = set()
    for step in range(120):
        action = rng.choice(["rows", "rows", "sort", "select", "ctrl", "columns", "all"])
        if action == "rows":
            keep = rng.sample(everything, rng.randrange(0, 501))
            table.set_rows(keep)
            expected &= {r.id for r in keep}
        elif action == "sort":
            click_header(qtbot, table, rng.choice(table.visible_columns()))
        elif action == "select" and table.model().rowCount():
            task_id = rng.choice(ids(table))
            table.select_id(task_id)
            expected = {task_id}
        elif action == "ctrl" and table.model().rowCount():
            row = rng.randrange(table.model().rowCount())
            table.scrollTo(table._index(row))
            qtbot.mouseClick(
                table.viewport(),
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.ControlModifier,
                pos=row_pos(table, row),
            )
            expected ^= {int(cell(table, row, "id"))}
        elif action == "columns":
            table.set_visible_columns(rng.sample(KEYS, rng.randrange(0, len(KEYS) + 1)))
        elif action == "all":
            table.selectAll()
            expected = set(ids(table))
        shown = ids(table)
        assert len(set(shown)) == len(shown)
        assert set(table.selected_ids()) == expected, (step, action)
        assert table.selected_ids() == [i for i in shown if i in expected]
        current = table.current_id()
        assert current is None or current in shown
        assert table.empty_label.isVisible() == (not shown)


def test_rapid_header_clicks_on_every_column_order_the_rows_correctly(qtbot, table):
    rng = random.Random(3)
    rows = [make_row(i, days=rng.choice([None, -9, -1, 0, 4, 4, 40]), steps_total=rng.choice([0, 3]), steps_done=rng.choice([0, 1, 3]),
                     title=rng.choice(["אבג", "בגד", "תת", "", "אבג 9", "אבג 10"])) for i in range(1, 201)]  # fmt: skip
    table.set_rows(rows)
    for key in rng.choices(["id", "due", "days_left", "progress"], k=24):
        click_header(qtbot, table, key)
        column = KEYS.index(key)
        indicator = table.horizontalHeader().sortIndicatorSection()
        shown = ids(table)
        if indicator == -1:
            assert shown == sorted(shown)
            continue
        assert indicator == column
        descending = table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        by_id = {r.id: r for r in rows}

        def value(task_id, key=key):
            r = by_id[task_id]
            return {"id": r.id, "due": r.current_due, "days_left": r.days_left, "progress": r.progress}[key]

        present = [i for i in shown if value(i) is not None]
        assert shown[: len(present)] == present, "empty values must be last"
        values = [value(i) for i in present]
        assert values == sorted(values, reverse=descending)
        for a, b in zip(present, present[1:]):
            if value(a) == value(b):
                assert a < b, "equal values keep task-number order"


def test_two_quick_double_clicks_activate_two_tasks_and_enter_the_current_one(qtbot, table):
    table.set_rows([make_row(i) for i in range(1, 501)])
    click_header(qtbot, table, "id")
    click_header(qtbot, table, "id")  # descending: 500 .. 1
    got = []
    table.task_activated.connect(got.append)
    for row in (0, 1):
        qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=row_pos(table, row))
        qtbot.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=row_pos(table, row))
    assert got == [500, 499]
    table.scrollToBottom()
    last = table.model().rowCount() - 1
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=row_pos(table, last))
    qtbot.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=row_pos(table, last))
    assert got[-1] == 1
    for _ in range(3):
        qtbot.keyClick(table, Qt.Key.Key_Return)
    assert got[-3:] == [1, 1, 1]


def test_hostile_keys_change_nothing_but_the_selection(qtbot, table):
    table.set_rows([make_row(i, title=f"{'אבג'[i % 3]}משימה {i}") for i in range(1, 501)])
    activated, context = [], []
    table.task_activated.connect(activated.append)
    table.context_requested.connect(lambda i, p: context.append(i))
    for key in (
        Qt.Key.Key_Escape, Qt.Key.Key_Delete, Qt.Key.Key_F2, Qt.Key.Key_Insert, Qt.Key.Key_Backspace,
        Qt.Key.Key_Space, Qt.Key.Key_Tab, Qt.Key.Key_Home, Qt.Key.Key_End, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp,
        Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_A, Qt.Key.Key_5,
    ):  # fmt: skip
        qtbot.keyClick(table, key)
    qtbot.keyClick(table, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClick(table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert activated == [] and context == []
    assert len(table.selected_ids()) == 500
    assert table.model().rowCount() == 500


def test_hovering_everywhere_is_silent(qtbot, table):
    table.set_rows([])
    for pos in (QPoint(5, 5), QPoint(400, 100), QPoint(-3, -3), QPoint(5000, 5000)):
        assert hover(table, pos) == ""
    table.set_rows([make_row(1)])
    for pos in (QPoint(5, 400), QPoint(1299, 20), QPoint(-1, 10)):
        assert hover(table, pos) == ""
    header = table.horizontalHeader().viewport()
    QApplication.sendEvent(
        header, QHelpEvent(QEvent.Type.ToolTip, QPoint(20, 5), header.mapToGlobal(QPoint(20, 5)))
    )


def test_menu_key_after_the_rows_vanished_asks_for_nothing(table):
    table.set_rows([make_row(i) for i in range(1, 5)])
    table.select_id(3)
    seen = []
    table.context_requested.connect(lambda i, p: seen.append(i))
    table.set_rows([])
    QApplication.sendEvent(
        table.viewport(),
        QContextMenuEvent(
            QContextMenuEvent.Reason.Keyboard, QPoint(), table.viewport().mapToGlobal(QPoint())
        ),
    )
    assert seen == [] and table.current_id() is None and table.selected_ids() == []


def test_arrow_keys_still_move_after_the_column_of_the_current_cell_is_hidden(qtbot, table):
    """The user unticks the first column (the task number) in the columns menu and keeps using the keyboard."""
    table.set_rows([make_row(i) for i in range(1, 30)])
    table.select_id(12)
    table.set_visible_columns(["title", "status"])
    table.setFocus()
    qtbot.keyClick(table, Qt.Key.Key_Down)
    assert table.selected_ids() == [13] and table.current_id() == 13
    qtbot.keyClick(table, Qt.Key.Key_Up)
    qtbot.keyClick(table, Qt.Key.Key_Up)
    assert table.selected_ids() == [11]


def test_arrow_keys_work_after_clicking_a_cell_whose_column_is_then_hidden(qtbot, table):
    table.set_rows([make_row(i, priority_name="גבוהה") for i in range(1, 10)])
    column = KEYS.index("priority")
    qtbot.mouseClick(
        table.viewport(),
        Qt.MouseButton.LeftButton,
        pos=table.visualRect(table.model().index(3, column)).center(),
    )
    assert table.selected_ids() == [4]
    table.set_visible_columns([k for k in table.visible_columns() if k != "priority"])
    qtbot.keyClick(table, Qt.Key.Key_Down)
    assert table.selected_ids() == [5]


def test_the_menu_key_opens_the_menu_next_to_the_current_row_even_when_its_column_is_hidden(table):
    table.set_rows([make_row(i) for i in range(1, 30)])
    table.select_id(12)
    seen = []
    table.context_requested.connect(lambda i, p: seen.append((i, table.viewport().mapFromGlobal(p))))
    table.set_visible_columns(["status", "title"])
    QApplication.sendEvent(
        table.viewport(),
        QContextMenuEvent(
            QContextMenuEvent.Reason.Keyboard, QPoint(), table.viewport().mapToGlobal(QPoint())
        ),
    )
    task_id, pos = seen[0]
    row_rect = table.visualRect(table._index(table.currentIndex().row()))
    assert task_id == 12 and row_rect.top() <= pos.y() <= row_rect.bottom(), (pos, row_rect)


def test_a_slot_that_refreshes_the_table_on_every_selection_change_keeps_the_user_selection(qtbot, table):
    """A details panel reloads the rows whenever the selection changes: the click must still select that row."""
    rows = [make_row(i) for i in range(1, 40)]
    table.set_rows(rows)
    calls = []
    table.selection_changed.connect(lambda: (calls.append(1), table.set_rows(rows)))
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=row_pos(table, 4))
    assert table.selected_ids() == [5] and table.current_id() == 5
    qtbot.mouseClick(
        table.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, pos=row_pos(table, 8)
    )
    assert table.selected_ids() == [5, 6, 7, 8, 9]
    qtbot.keyClick(table, Qt.Key.Key_Down)
    assert table.selected_ids() == [10]
    assert len(calls) < 10


def test_odd_titles_sort_without_errors_and_deterministically(qtbot, table):
    titles = [
        "",
        "‏",
        "‮abc",
        "\x00",
        "😀 emoji",
        "ב\u05bcָ",
        "א" * 5000,
        "שורה\nשנייה",
        "A",
        "a",
        "10",
        "9",
        " ",
        "־",
        "<b>",
    ]
    table.set_rows([make_row(i, title=t) for i, t in enumerate(titles, 1)])
    click_header(qtbot, table, "title")
    ascending = ids(table)
    click_header(qtbot, table, "title")
    descending = ids(table)
    assert sorted(ascending) == sorted(descending) == list(range(1, len(titles) + 1))
    # a title of only spaces shows as empty too (one_line), so two rows are "empty": both are last in both directions
    assert ascending[-2:] != [] and {ascending[-1], descending[-1]} <= {1, 13}, "the empty titles come last"
    assert set(ascending[-2:]) == set(descending[-2:]) == {1, 13}
    table.viewport().grab()


def test_the_widgets_have_only_hebrew_texts(qtbot, table, latin_leftovers):
    table.set_rows([])
    assert latin_leftovers(table) == []
    table.set_rows([make_row(1, steps_total=2, steps_done=1)])
    assert latin_leftovers(table) == []
