"""Adversarial lens 2 for FilterPanel + TaskTable: visual, Hebrew, accessibility and layout audit.

Every test names the screenshot observation it comes from (real Windows platform, Segoe UI, 100/125/150 %).
Tests that fail document a defect; tests that pass are kept as guards for the things that were checked and are fine.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible, QColor, QImage
from PySide6.QtWidgets import QDateEdit, QLineEdit, QVBoxLayout, QWidget

from manager_ist.logic import TaskRow
from manager_ist.ui.app import DEADLINE_COLORS
from manager_ist.ui.filters import FilterPanel
from manager_ist.ui.task_table import COLUMNS, EMPTY_TEXT, TaskTable

TODAY = date(2026, 12, 10)
KEYS = [c[0] for c in COLUMNS]

# the width the tasks page gives its table: window - sidebar (210) - page margins (2 x 16)
TABLE_AT_1366 = 1366 - 210 - 32


def make_row(task_id: int, days: int | None = 5, kind: str = "in_progress", **fields) -> TaskRow:
    due = None if days is None else (TODAY + timedelta(days=days)).isoformat()
    fields.setdefault("title", f"משימה {task_id}")
    return TaskRow(id=task_id, current_due=due, status_kind=kind, **fields).derive(TODAY)


def shown(widget: QWidget, qtbot, width: int, height: int) -> QWidget:
    qtbot.addWidget(widget)
    widget.resize(width, height)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


def accessible_name(widget: QWidget) -> str:
    return QAccessible.queryAccessibleInterface(widget).text(QAccessible.Text.Name)


@pytest.fixture
def panel(qtbot, ctx):
    ctx.set_today(TODAY)
    return shown(FilterPanel(ctx), qtbot, 1134, 300)


def focused_picture(qtbot, widget: QWidget):
    """What the widget looks like while it has the keyboard focus (reached with Tab)."""
    widget.window().activateWindow()
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(widget.hasFocus, timeout=2000)
    return widget.grab().toImage()


# ------------------------------------------------------------------------------------------------ focus visibility


def test_reset_button_shows_the_keyboard_focus(panel, qtbot):
    """Guard: the harness works - a focused reset button looks different from an unfocused one."""
    focused = focused_picture(qtbot, panel.reset_button)
    panel.combos["project_id"].setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(lambda: not panel.reset_button.hasFocus(), timeout=2000)
    assert focused != panel.reset_button.grab().toImage()


def test_combos_and_dates_show_the_keyboard_focus(panel, qtbot):
    """Guard: combos, the task-name box, date fields and the date clear buttons draw a focus border."""
    for widget in (panel.combos["project_id"], panel.title_edit, panel.date_from.findChild(QDateEdit)):
        focused = focused_picture(qtbot, widget)
        panel.reset_button.setFocus(Qt.FocusReason.TabFocusReason)
        qtbot.waitUntil(lambda: not widget.hasFocus(), timeout=2000)
        assert focused != widget.grab().toImage(), type(widget).__name__


def test_collapse_toggle_shows_the_keyboard_focus(panel, qtbot):
    """The toggle is the FIRST Tab stop of the panel. QSS `QPushButton#flat` sets `border-color: transparent`
    and, as an id selector, beats `QPushButton:focus`, so a focused toggle looks exactly like an unfocused one:
    a keyboard user cannot see where the focus is (screenshot crop: reset has an indigo ring, toggle nothing)."""
    focused = focused_picture(qtbot, panel.toggle_button)
    panel.reset_button.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(lambda: not panel.toggle_button.hasFocus(), timeout=2000)
    assert focused != panel.toggle_button.grab().toImage()


def luminance(c: QColor) -> float:
    def channel(v: int) -> float:
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + 0.0722 * channel(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_tabbing_into_the_table_shows_where_the_focus_is(qtbot):
    """Tab into the table before any key press (nothing selected): the only cue is a pale bevel on the first
    cell, at most 1.5:1 against what was there before (crop in the screenshots). WCAG 1.4.11 asks 3:1 for a
    focus indicator; the shell QSS has `outline: 0` for QTableView, so the style's own frame is the only cue."""
    page = QWidget()
    layout = QVBoxLayout(page)
    other, table = QLineEdit(), TaskTable()
    layout.addWidget(other)
    layout.addWidget(table)
    table.set_rows([make_row(i) for i in range(1, 10)])
    shown(page, qtbot, 900, 500)
    page.activateWindow()
    other.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(other.hasFocus, timeout=2000)
    before = table.grab().toImage()
    table.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(table.hasFocus, timeout=2000)
    after = table.grab().toImage()
    assert not table.selectedIndexes()
    changed = [
        contrast(after.pixelColor(x, y), before.pixelColor(x, y))
        for y in range(after.height())
        for x in range(after.width())
        if after.pixel(x, y) != before.pixel(x, y)
    ]
    assert changed, "the focus change is not visible at all"
    assert max(changed) >= 3.0, max(changed)


# ------------------------------------------------------------------------------------------------ names / tooltips


def test_the_task_table_has_a_hebrew_accessible_name(qtbot):
    """A screen reader announces a nameless 'table'; the dashboard has a second table next to the full one."""
    for compact in (False, True):
        name = TaskTable(compact=compact).accessibleName()
        assert name and any("א" <= ch <= "ת" for ch in name), compact


def test_the_collapse_toggle_explains_itself(panel):
    """The toggle reads 'מסננים' both when the fields are shown and when they are hidden (no active filter);
    only a chevron differs. A tooltip or accessible description must say what it does and in which state it is."""
    assert panel.toggle_button.toolTip() or panel.toggle_button.accessibleDescription()


def test_every_control_of_the_panel_has_an_accessible_name(panel):
    """Guard for the controls the panel itself creates (the date clear buttons belong to the shell widget and
    have no accessible name - see the report)."""
    for widget in (
        panel.toggle_button,
        panel.reset_button,
        panel.title_edit,
        *panel.combos.values(),
        panel.date_from,
        panel.date_to,
    ):
        assert accessible_name(widget), type(widget).__name__


def test_the_clear_buttons_of_the_dates_have_an_accessible_name(panel):
    """The 'x' of each date field is an icon-only QToolButton: its tooltip is only a description in Qt's
    accessibility tree, so the name is empty and a screen reader says just 'button'."""
    buttons = [
        b
        for d in (panel.date_from, panel.date_to)
        for b in d.findChildren(QWidget)
        if b.toolTip() == "ניקוי התאריך"
    ]
    assert len(buttons) == 2
    assert all(accessible_name(b) for b in buttons)


# ------------------------------------------------------------------------------------------------ order and layout


def test_tab_walks_toggle_reset_fields_in_reading_order_and_each_clear_button_follows_its_date(panel):
    """Guard: Tab order = toggle, reset, the eleven combos and the task-name box in grid order (the name box
    between project and status), then from-edit, from-clear, to-edit, to-clear (the clear button is left of its
    field in RTL, i.e. next in reading order)."""
    start, chain, widget = panel.toggle_button, [], panel.toggle_button
    while widget not in chain:
        chain.append(widget)
        widget = widget.nextInFocusChain()
    tabbable = [
        w
        for w in chain
        if w.isVisible() and w.focusPolicy() & Qt.FocusPolicy.TabFocus and w.focusProxy() is None
    ]
    edit_from, edit_to = panel.date_from.findChild(QDateEdit), panel.date_to.findChild(QDateEdit)
    named = [w for w in tabbable if w not in (edit_from.lineEdit(), edit_to.lineEdit())]
    combos = panel.combos
    assert named[:2] == [start, panel.reset_button]
    assert named[2:14] == [
        *(
            combos[f]
            for f in ("responsible_id", "issuer_id", "enterer_id", "type_id", "subject_id", "subtopic_id", "project_id")
        ),
        panel.title_edit,
        *(combos[f] for f in ("status_id", "priority_id", "month", "year")),
    ]
    assert named[14] is edit_from and named[16] is edit_to
    assert named[15].toolTip() == "ניקוי התאריך" and named[17].toolTip() == "ניקוי התאריך"
    assert len(named) == 18


def test_date_boxes_line_up_with_the_combo_boxes_of_their_row(panel):
    """Screenshots at every size: in the second row the two date fields sit about 2-3 px lower than the combos
    next to them (the 33 px tall clear button centres the 28 px field in a taller cell)."""
    year = panel.combos["year"]
    year_top = year.mapTo(panel, year.rect().topLeft()).y()
    for date_field in (panel.date_from, panel.date_to):
        edit = date_field.findChild(QDateEdit)
        top = edit.mapTo(panel, edit.rect().topLeft()).y()
        assert abs(top - year_top) <= 1, (top, year_top)
        assert edit.height() == year.height()


def test_every_field_stays_inside_the_card_from_620_to_1920_px(qtbot, ctx):
    """Guard: no cell overflows the card or overlaps a neighbour at any width."""
    ctx.set_today(TODAY)
    widget = FilterPanel(ctx)
    qtbot.addWidget(widget)
    widget.show()
    for width in range(620, 1921, 70):
        widget.resize(width, 400)
        qtbot.wait(5)
        rects = [
            c.geometry().translated(widget.body.mapTo(widget, c.parentWidget().rect().topLeft()))
            for c in widget._cells
        ]
        card = widget.rect()
        assert all(card.contains(r) for r in rects), width
        for i, a in enumerate(rects):
            assert not any(a.intersects(b) for b in rects[i + 1 :]), (width, i)


def test_a_selected_filter_value_that_does_not_fit_is_still_readable(qtbot, ctx):
    """Screenshot 1366: a project box shows 'פרויקט חומרים מתקדמ' - hard-clipped mid-letter, no ellipsis - and an
    archived marker '(בארכיון)' at the end of the text is the first thing to be cut off. The full value must
    then at least be available as a tooltip (or fit)."""
    ctx.set_today(TODAY)
    name = "פרויקט אורון - מקור לייזר יציב וארוך מאוד"
    project = ctx.repo.add_item("project", name)
    ctx.repo.set_archived("project", project, True)
    panel = shown(FilterPanel(ctx), qtbot, 1134, 300)
    ctx.filters.set(project_id=project)
    combo = panel.combos["project_id"]
    text = combo.currentText()
    assert text == name + " (בארכיון)"
    fits = combo.fontMetrics().horizontalAdvance(text) <= combo.width() - 40  # box minus padding and arrow
    assert fits or text in combo.toolTip()


# ------------------------------------------------------------------------------------------------ table geometry


def test_default_columns_need_no_horizontal_scrolling_at_1366x768(qtbot):
    """The author reports 'at 1366 px it fits'. With a vertical scroll bar (any workspace with more than ~12
    tasks) the viewport is 1110 px and the default columns need 1116 (title floor 180 px): a horizontal scroll
    bar and the corner box appear at the primary target resolution."""
    table = shown(TaskTable(), qtbot, TABLE_AT_1366, 484)
    table.set_rows([make_row(i) for i in range(1, 77)])
    qtbot.wait(20)
    assert table.verticalScrollBar().isVisible()
    assert table.horizontalScrollBar().maximum() == 0


def test_the_deadline_column_is_visible_without_scrolling_at_1366x768(qtbot):
    """The deadline traffic light (spec section 15) is the reason for the table: with the default columns it
    must be on screen without touching the horizontal scroll bar on the primary target resolution."""
    table = shown(TaskTable(), qtbot, TABLE_AT_1366, 400)
    table.set_rows([make_row(i) for i in range(1, 30)])
    qtbot.wait(20)
    column = KEYS.index("deadline")
    left = table.columnViewportPosition(column)
    assert left >= 0 and left + table.columnWidth(column) <= table.viewport().width()


def test_the_compact_table_fits_the_dashboard_at_the_minimum_window(qtbot):
    """Guard: compact columns (id, title, responsible, due, status, deadline) fit without scrolling at 1100 px
    (dashboard table about 812 px wide)."""
    table = shown(TaskTable(compact=True), qtbot, 812, 300)
    table.set_rows([make_row(i) for i in range(1, 40)])
    qtbot.wait(20)
    assert table.horizontalScrollBar().maximum() == 0


# ------------------------------------------------------------------------------------------------ table rendering


def colour_distance(a: QColor, b: QColor) -> int:
    return abs(a.red() - b.red()) + abs(a.green() - b.green()) + abs(a.blue() - b.blue())


def nearest_pixel_distance(image: QImage, rect, colour: QColor) -> int:
    """How close any pixel inside `rect` comes to `colour` (0 = the colour is drawn somewhere in the cell)."""
    return min(
        colour_distance(image.pixelColor(x, y), colour)
        for x in range(max(rect.left(), 0), min(rect.right(), image.width() - 1) + 1)
        for y in range(rect.top(), rect.bottom() + 1)
    )


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("state_days", [("ok", 20), ("soon", 1), ("overdue", -4)])
def test_the_deadline_dot_keeps_its_colour_in_a_selected_row(qtbot, state_days, selected):
    """Screenshot (compact table, selected row): Qt draws the Selected mode of a one-pixmap icon with a 30 %
    highlight tint, so the red overdue dot turns salmon (#D92D20 -> #D96261) exactly on the row the user is
    looking at; the text of the cell also turns black because of `selection-color`. The state colour must
    stay the state colour. (selected=False is the guard: the same row unselected draws the exact colour.)"""
    state, days = state_days
    table = shown(TaskTable(), qtbot, 1200, 300)
    table.set_rows([make_row(1, days), make_row(2, days)])
    if selected:
        table.select_id(1)
    cell = table.visualRect(table.model().index(0, KEYS.index("deadline")))
    picture = table.viewport().grab().toImage()
    assert nearest_pixel_distance(picture, cell, QColor(DEADLINE_COLORS[state][0])) <= 24


def test_a_title_with_a_line_break_stays_on_one_line(qtbot):
    """Excel cells (the export even wraps the title column) carry line breaks, and the import keeps them in the
    title. In the fixed 32 px row they are drawn as two squeezed lines (see edge_titles.png). A one-line table
    shows one line."""
    table = shown(TaskTable(), qtbot, 1200, 300)
    table.set_rows([make_row(1, title="שורה ראשונה\nשורה שנייה"), make_row(2, title="שורה\r\nעם CRLF")])
    for row in (0, 1):
        text = table.model().index(row, KEYS.index("title")).data(Qt.ItemDataRole.DisplayRole)
        assert "\n" not in text and "\r" not in text, repr(text)


def test_the_empty_state_is_a_muted_hebrew_label_in_the_middle_of_the_body(qtbot):
    """Guard: shown only without rows, centred in the viewport, nothing else drawn."""
    table = shown(TaskTable(), qtbot, 900, 300)
    assert table.empty_label.isVisible() and table.empty_label.text() == EMPTY_TEXT
    assert table.empty_label.geometry() == table.viewport().rect()
    table.set_rows([make_row(1)])
    assert not table.empty_label.isVisible()


# ------------------------------------------------------------------------------------------------ Hebrew / Latin


def test_no_latin_letters_in_the_table_or_the_panel(qtbot, ctx, latin_leftovers):
    """Guard: headers, empty text, progress tooltips, deadline texts, combos, captions, tooltips, accessible
    names (product name, paths and acronyms excepted)."""
    ctx.set_today(TODAY)
    table = shown(TaskTable(), qtbot, 1300, 300)
    table.set_rows([make_row(1, -3, steps_total=3, steps_done=1), make_row(2, None), make_row(3, 0, "done")])
    seen = latin_leftovers(table)
    for row in range(3):
        for column in range(len(COLUMNS)):
            index = table.model().index(row, column)
            for role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
                seen += [
                    t
                    for t in [index.data(role)]
                    if isinstance(t, str) and any("A" <= c <= "z" and c.isalpha() for c in t)
                ]
    seen += latin_leftovers(shown(FilterPanel(ctx), qtbot, 1134, 300))
    assert seen == []
