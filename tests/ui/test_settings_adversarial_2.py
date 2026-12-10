"""Adversarial lens 2 for the settings page: visual, Hebrew, accessibility and simplicity audit.

Every test names the screenshot or probe observation it comes from (real Windows platform, Segoe UI, the page at the
size it gets inside a 1100x680 window: 890 px wide, plus 1366x768 and 1920x1080). Tests that fail document a defect;
tests that pass are kept as guards for the things that were checked and are fine.
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible, QColor
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QLineEdit,
    QListWidget,
    QPushButton,
    QTableWidget,
    QTabBar,
    QToolButton,
    QWidget,
)

from researchmanager.ui import settings_lists
from researchmanager.ui.app import COLORS
from researchmanager.ui.settings_page import SECTIONS, SettingsPage

PAGE_AT_MIN_WINDOW = (890, 615)  # a 1100x680 window minus the 210 px sidebar and the 65 px header
SECTION = {title: row for row, (title, _icon, _hint) in enumerate(SECTIONS)}
ORGANISATION, PEOPLE, PROJECTS, TYPES, STEPS, SUBJECTS, STATUSES, PRIORITIES, URGENCY, WARNINGS, PATHS, DISPLAY = range(12)


def shown(widget: QWidget, qtbot, width: int, height: int) -> QWidget:
    qtbot.addWidget(widget)
    widget.resize(width, height)
    widget.show()
    qtbot.waitExposed(widget)
    qtbot.wait(20)
    return widget


@pytest.fixture
def demo_page(demo_ctx, qtbot):
    return shown(SettingsPage(demo_ctx), qtbot, *PAGE_AT_MIN_WINDOW)


@pytest.fixture
def empty_page(ctx, qtbot):
    return shown(SettingsPage(ctx), qtbot, *PAGE_AT_MIN_WINDOW)


def go(page: SettingsPage, row: int, qtbot) -> None:
    page.sections.setCurrentRow(row)
    qtbot.wait(20)


def accessible_name(widget: QWidget) -> str:
    return QAccessible.queryAccessibleInterface(widget).text(QAccessible.Text.Name)


def luminance(c: QColor) -> float:
    def channel(v: int) -> float:
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + 0.0722 * channel(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def tab_stops(page: SettingsPage, start: QWidget) -> list[QWidget]:
    """What Tab visits, in order, beginning at `start`: visible, enabled widgets that take Tab focus."""
    chain, widget = [], start
    while widget not in chain:
        chain.append(widget)
        widget = widget.nextInFocusChain()
    return [
        w
        for w in chain
        if w.isVisible()
        and w.isEnabled()
        and w.focusPolicy() & Qt.FocusPolicy.TabFocus
        and w.focusProxy() is None
        and page.isAncestorOf(w)
    ]


# ------------------------------------------------------------------------------------------------ clipping


def list_editors(page: SettingsPage) -> dict[str, settings_lists.ListEditor]:
    return page.editors


@pytest.mark.parametrize("width,height", [PAGE_AT_MIN_WINDOW, (1366 - 210, 768 - 65), (1920 - 210, 1080 - 65)])
def test_usage_text_is_not_cut_in_any_list(demo_ctx, qtbot, width, height):
    """Screenshots (every list section, 100/125/150 %, 890 to 1710 px): 'בשימוש ב־13 משי...' and even the
    singular 'בשימוש במשימה ...' are cut with an ellipsis, because the usage column is a fixed 118 px wide
    (text 'בשימוש ב־N משימות' + the 8+8 px cell padding needs about 135 px). The spec asks for the column
    'בשימוש ב־N משימות': the number is the whole point of the column."""
    page = shown(SettingsPage(demo_ctx), qtbot, width, height)
    go(page, SECTION["נושאים ותתי־נושאים"], qtbot)
    cut = []
    for name, editor in page.editors.items():
        column = editor._state_column - 1
        for row in range(editor.table.rowCount()):
            text = editor.table.item(row, column).text()
            needed = editor.table.fontMetrics().horizontalAdvance(text) + 16  # QSS item padding 2px 8px
            if needed > editor.table.columnWidth(column):
                cut.append((name, text, needed, editor.table.columnWidth(column)))
    assert cut == []


def test_the_unit_names_of_a_person_are_readable_in_the_table(demo_page, qtbot):
    """Screenshot (people, demo workspace): the three fixed 120 px combos show 'מחלקה מנ', 'קבוצת תשו',
    'ענף מערכו' - names cut in the middle of a word, no ellipsis - while the name column and the usage column
    keep their space. Which department a person belongs to cannot be read without hovering each cell."""
    go(demo_page, PEOPLE, qtbot)
    table = demo_page.editors["person"].table
    clipped = []
    for row in range(table.rowCount()):
        for column in (1, 2, 3):
            combo = table.cellWidget(row, column)
            room = combo.width() - 26 - 16 - 2  # drop-down arrow, QSS padding 3px 8px, border
            if combo.fontMetrics().horizontalAdvance(combo.currentText()) > room:
                clipped.append(combo.currentText())
    assert clipped == []


# ------------------------------------------------------------------------------------------------ keyboard


def test_tab_visits_the_cell_widgets_of_a_row_before_the_toolbar_under_the_table(demo_page, qtbot):
    """Tab probe (people): the order is name field, three combos, add button, table, 'show archived', and only
    THEN the combos inside the table rows (they are created after the toolbar, and every reload creates them
    again). A keyboard user who leaves the table with Tab jumps to the checkbox under it and is sent back up
    into the rows afterwards; the reading order is table rows first, then the controls below the table."""
    go(demo_page, PEOPLE, qtbot)
    editor = demo_page.editors["person"]
    stops = tab_stops(demo_page, editor.name_edit)
    inside = [i for i, w in enumerate(stops) if editor.table.isAncestorOf(w)]
    toolbar = stops.index(editor.show_archived)
    assert inside and max(inside) < toolbar


def test_tab_visits_the_folder_fields_of_the_project_rows_before_the_toolbar(demo_page, qtbot):
    """Same probe on the projects list: the browse and open buttons of each row come after the checkbox."""
    go(demo_page, PROJECTS, qtbot)
    editor = demo_page.editors["project"]
    stops = tab_stops(demo_page, editor.name_edit)
    inside = [i for i, w in enumerate(stops) if editor.table.isAncestorOf(w)]
    assert inside and max(inside) < stops.index(editor.show_archived)


# ------------------------------------------------------------------------------------------------ accessibility


def test_icon_only_buttons_have_an_accessible_name(demo_page, qtbot):
    """The move up / move down buttons of every list and of the default steps, and the browse and open buttons
    of the folder fields are icon-only QToolButtons whose tooltip is only an accessible DESCRIPTION: a screen
    reader says 'button' (the dashboard and the task dialog set accessible names for their controls)."""
    nameless = []
    for row in (ORGANISATION, PEOPLE, PROJECTS, TYPES, STEPS, SUBJECTS, STATUSES, PRIORITIES):
        go(demo_page, row, qtbot)
        for button in demo_page.stack.currentWidget().findChildren(QToolButton):
            if button.isVisibleTo(demo_page) and not button.text() and not accessible_name(button):
                nameless.append((SECTIONS[row][0], button.toolTip()))
    assert nameless == []


@pytest.mark.parametrize("row", range(12))
def test_text_fields_spin_boxes_and_combos_have_an_accessible_name(demo_page, qtbot, row):
    """The new-item fields only have a placeholder (not an accessible name), the spin boxes of the urgency and
    warning sections and the combos of the steps and display sections sit next to a QLabel that is not their
    buddy (clicking the label does nothing, a screen reader cannot pair them), the workspace name field too."""
    go(demo_page, row, qtbot)
    nameless = []
    for widget in demo_page.stack.currentWidget().findChildren(QWidget):
        if not isinstance(widget, (QLineEdit, QAbstractSpinBox, QComboBox)) or not widget.isVisibleTo(demo_page):
            continue
        if widget.parent() is not None and isinstance(widget.parent(), QAbstractSpinBox):
            continue  # the line edit inside a spin box
        if isinstance(widget.parent(), QComboBox):
            continue
        if not accessible_name(widget):
            nameless.append(type(widget).__name__ + ":" + (getattr(widget, "placeholderText", lambda: "")() or widget.toolTip()))
    assert nameless == []


@pytest.mark.parametrize("row", [PEOPLE, STEPS, URGENCY, PATHS])
def test_tables_and_lists_have_an_accessible_name(demo_page, qtbot, row):
    """A screen reader announces an unnamed 'table' / 'list' (the task table has a Hebrew accessible name)."""
    go(demo_page, row, qtbot)
    nameless = [
        type(w).__name__
        for w in demo_page.stack.currentWidget().findChildren(QWidget)
        if isinstance(w, (QTableWidget, QListWidget)) and w.isVisibleTo(demo_page) and not accessible_name(w)
    ]
    assert nameless == []
    assert accessible_name(demo_page.sections)


# ------------------------------------------------------------------------------------------------ focus


def focused_picture(qtbot, widget: QWidget):
    widget.window().activateWindow()
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(widget.hasFocus, timeout=2000)
    return widget.grab().toImage()


def test_the_focused_primary_button_looks_different(demo_page, qtbot):
    """QSS `QPushButton#primary` sets the border colour to the accent as an id selector, which beats
    `QPushButton:focus { border: 1px solid accent }`; the fill is the accent as well, so the 'הוספה' button
    (every list) and 'גיבוי עכשיו' show no focus cue when reached with Tab."""
    go(demo_page, TYPES, qtbot)
    button = demo_page.editors["task_type"].add_button
    demo_page.editors["task_type"].table.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.wait(20)
    plain = button.grab().toImage()
    assert focused_picture(qtbot, button) != plain


def test_the_focused_check_boxes_look_different(demo_page, qtbot):
    """Guard: a focused 'show archived' check box and a display column check box draw a focus cue."""
    go(demo_page, TYPES, qtbot)
    for box in (demo_page.editors["task_type"].show_archived,):
        demo_page.editors["task_type"].name_edit.setFocus(Qt.FocusReason.TabFocusReason)
        qtbot.wait(20)
        plain = box.grab().toImage()
        assert focused_picture(qtbot, box) != plain


# ------------------------------------------------------------------------------------------------ contrast, size


def test_archived_rows_are_readable(demo_ctx, qtbot):
    """Archived names and usage counts are painted in COLORS['disabled'] (#7A8398): 3.6:1 on white and about 3.4:1
    on the alternate row colour, under WCAG AA 4.5:1 for normal text. An archived row is not a disabled control:
    the user reads it to decide what to restore (the 'מצב' column says 'בארכיון' in words, so this is only a
    legibility problem, not a colour-only one)."""
    cell = settings_lists.make_cell("ארכיון", muted=True)
    foreground = cell.foreground().color()
    for background in ("surface", "surface_alt"):
        assert contrast(foreground, QColor(COLORS[background])) >= 4.5, background


def test_check_boxes_are_not_tiny_hit_targets(demo_page, qtbot):
    """Probe: the 15 display check boxes and 'הצג בארכיון' are 18 px high, the design asks for controls of at
    least 28 px (every button, field and combo of the page is 28 to 36 px)."""
    small = []
    for row in (ORGANISATION, DISPLAY):
        go(demo_page, row, qtbot)
        for box in demo_page.stack.currentWidget().findChildren(QCheckBox):
            if box.isVisibleTo(demo_page) and box.height() < 28:
                small.append((box.text(), box.height()))
    assert small == []


# ------------------------------------------------------------------------------------------------ Hebrew texts


def test_the_empty_subtopic_list_does_not_invite_an_impossible_action(demo_page, qtbot):
    """Screenshot (subjects, nothing selected yet): the disabled subtopic editor says 'אין עדיין פריטים ברשימה.
    אפשר להוסיף את הראשון בשדה שמעל הטבלה.' although the field above it is disabled: the missing step is to
    choose a subject first (the heading says so, the hint under the table contradicts it)."""
    go(demo_page, SUBJECTS, qtbot)
    subtopics = demo_page.editors["subtopic"]
    assert not subtopics.isEnabled()
    assert "אפשר להוסיף" not in subtopics.hint.text()


# ------------------------------------------------------------------------------------------------ guards (fine)


@pytest.mark.parametrize("row", range(12))
def test_no_latin_letters_in_any_section(demo_page, qtbot, row, latin_leftovers):
    """Guard: texts, tooltips, accessible names, combos, placeholders (paths and units are isolated by ltr())."""
    go(demo_page, row, qtbot)
    assert latin_leftovers(demo_page.stack.currentWidget()) == []


def test_the_section_list_is_on_the_right_and_headers_start_on_the_right(demo_page, qtbot):
    """Guard: the section list is the rightmost widget, the editor is to its left, table headers are right
    aligned (Qt.AlignLeading under RTL)."""
    assert demo_page.sections.geometry().left() > demo_page.stack.mapTo(demo_page, demo_page.stack.rect().topLeft()).x()
    go(demo_page, TYPES, qtbot)
    header = demo_page.editors["task_type"].table.horizontalHeader()
    assert header.defaultAlignment() & Qt.AlignmentFlag.AlignLeading


def test_every_deadline_colour_in_the_legend_comes_with_its_text(demo_page, qtbot):
    """Guard: meaning is never carried by the colour dots alone."""
    go(demo_page, WARNINGS, qtbot)
    labels = [w.text() for w in demo_page.warnings.findChildren(QWidget) if hasattr(w, "text") and w.text()]
    for text in ("במסגרת הזמן", "מועד היעד קרוב", "באיחור", "ללא מועד יעד"):
        assert any(text in label for label in labels), text


def test_buttons_have_visible_text_or_a_tooltip(demo_page, qtbot):
    """Guard: every push button has Hebrew text; every icon-only tool button has a tooltip."""
    missing = []
    for row in range(12):
        go(demo_page, row, qtbot)
        for button in demo_page.stack.currentWidget().findChildren(QAbstractButton):
            if isinstance(button, QCheckBox) or isinstance(button.parent(), QTabBar):
                continue
            if not button.text() and not button.toolTip():
                missing.append((row, type(button).__name__))
            if isinstance(button, QPushButton) and not button.text():
                missing.append((row, "push button without text"))
    assert missing == []
