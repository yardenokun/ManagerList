"""Adversarial review, lens 2 (visual, Hebrew and accessibility audit) of the Classification page and its editors.

Every test here encodes something a user can SEE or reach with the keyboard on the real, themed widgets:

* the page inside the real ``MainWindow`` at the application's minimum window size (960x600), where the page used
  to be laid out narrower than its own minimum width and clipped the subjects toolbar;
* truncated (elided) names that give no way to read the full text;
* controls whose enabled and disabled looks are pixel-identical (the move arrows);
* keyboard order (Tab must walk the toolbar, then the filters, then the list), initial focus, visible focus rings;
* accessible names, 28 px hit targets, inner padding of the tab pane, and meaning that is carried by colour only.

Tests that pass are kept as regression guards for behaviour that was verified to be right (RTL tree keys, colour
chips always paired with words, tab order of the dialogs ...).

Modal boxes never open: ``dialogs.confirm/show_error/...`` are replaced (a dirty ``FormDialog.reject`` asks first).
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QHelpEvent, QImage
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QToolTip,
    QWidget,
)

from helpers_classification import populate
from researchmanager.core import classification as c
from researchmanager.core import workspace as ws
from researchmanager.i18n import t
from researchmanager.ui import dialogs
from researchmanager.ui.editors.classification_editors import (
    NamedItemDialog,
    ParentChooserDialog,
    StatusLabelDialog,
    SubjectDialog,
)
from researchmanager.ui.main_window import PAGES, MainWindow
from researchmanager.ui.pages.classification import TAB_KEYS, ClassificationPage
from researchmanager.ui.widgets.classification_common import ARCHIVED_ROLE
from uicheck import clipped_widgets

LONG_NAME = ("שם ארוך מאוד שממשיך ועוד ממשיך " * 6)[:118].strip()  # the service limit is 120 characters
assert 100 < len(LONG_NAME) <= 120


# ------------------------------------------------------------------------------------------------ fixtures


@pytest.fixture(autouse=True)
def no_modal_boxes(monkeypatch):
    """A dirty form asks before closing and an error would open a box: never show a real modal dialog."""
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(dialogs, "show_error", lambda *a, **k: None)
    for name in ("info", "warn", "choose"):
        monkeypatch.setattr(dialogs, name, lambda *a, **k: (_ for _ in ()).throw(AssertionError("modal box")))


@pytest.fixture
def sample(make_workspace):
    """A workspace with the realistic sample data plus very long names; returns ``(path, ids)``."""
    path = make_workspace(seed=None)
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    ids = populate(writer)
    c.create_category(writer, LONG_NAME)
    c.create_subject(writer, LONG_NAME, parent_id=ids["subject"]["סינתזה"])
    c.create_status_label(writer, LONG_NAME, "in_progress")
    c.create_tag(writer, LONG_NAME)
    c.create_category(writer, "קטגוריה בצבע מותאם", color="#6d28d9")  # not one of the palette colours
    writer.close()
    return path, ids


@pytest.fixture
def session(sample):
    s = ws.open_workspace(sample[0], read_only=False, actor="בודק")
    yield s
    s.close()


@pytest.fixture
def ro_session(sample):
    s = ws.open_workspace(sample[0], read_only=True, actor="בודק")
    yield s
    s.close()


@pytest.fixture
def ids(sample):
    return sample[1]


@pytest.fixture
def page(controller, session, qtbot):
    widget = ClassificationPage(controller, session)
    qtbot.addWidget(widget)
    widget.resize(1100, 720)
    widget.show()
    widget.activateWindow()
    QApplication.processEvents()
    return widget


def settle() -> None:
    QApplication.processEvents()


def select_first_row(page: ClassificationPage, key: str, ids) -> object:
    """Show a tab and select one active row so the row-dependent buttons are enabled."""
    tab = page.show_tab(key)
    settle()
    if key == "subject":
        tab.select_id(ids["subject"]["סינתזה"])
    elif key == "status":
        tab.select_id(ids["status"]["בבדיקה"])
    else:
        tab.select_id(ids[key][next(iter(ids[key]))])
    settle()
    return tab


def content_widget(tab) -> QWidget:
    """The list / tree widget of a tab (the thing a keyboard user arrows through)."""
    return tab.view.table if hasattr(tab, "view") else tab.tree


# ------------------------------------------------------------------------------------------------ 1. minimum window


def _main_window(controller, session, qtbot) -> MainWindow:
    window = MainWindow(controller, session)
    qtbot.addWidget(window)
    window.show()
    window.resize(window.minimumSize())  # the smallest window the application allows (960x600)
    keys = [key for key, *_rest in PAGES]
    window.sidebar.setCurrentRow(keys.index("classification"))
    settle()
    return window


@pytest.mark.parametrize("read_only", [False, True], ids=["writable", "read_only_banner"])
def test_page_minimum_size_fits_inside_the_window_minimum(controller, sample, qtbot, read_only):
    """The page is laid out in what the 960x600 window leaves it; its own minimum size must fit in that space,
    otherwise Qt squeezes the controls below their size hint (text cut off)."""
    session = ws.open_workspace(sample[0], read_only=read_only, actor="בודק")
    try:
        window = _main_window(controller, session, qtbot)
        page = window._pages["classification"]
        need = page.minimumSizeHint()
        assert need.width() <= page.width(), f"page needs {need.width()} px but the window gives it {page.width()}"
        assert need.height() <= page.height(), f"page needs {need.height()} px, has {page.height()}"
    finally:
        session.close()


@pytest.mark.parametrize("read_only", [False, True], ids=["writable", "read_only_banner"])
def test_no_text_is_clipped_in_the_real_window_at_its_minimum_size(controller, sample, qtbot, read_only):
    session = ws.open_workspace(sample[0], read_only=read_only, actor="בודק")
    try:
        window = _main_window(controller, session, qtbot)
        page = window._pages["classification"]
        problems = {}
        for key in TAB_KEYS:
            page.show_tab(key)
            settle()
            found = clipped_widgets(page)
            if found:
                problems[key] = found
        assert problems == {}
    finally:
        session.close()


# ------------------------------------------------------------------------------------------------ 2. truncated names


def _tooltip_at(view_widget, rect_center: QPoint) -> str:
    QToolTip.hideText()
    viewport = view_widget.viewport()
    event = QHelpEvent(QEvent.Type.ToolTip, rect_center, viewport.mapToGlobal(rect_center))
    QApplication.sendEvent(viewport, event)
    settle()
    return QToolTip.text()


def test_elided_names_in_lists_can_be_read_in_full(page):
    """A 118-character name does not fit its column; hovering it must reveal the whole name."""
    failures = []
    for key in ("category", "tag"):
        tab = page.show_tab(key)
        tab.show_archived.setChecked(True)
        settle()
        table = tab.view.table
        row = next(r for r in range(table.rowCount()) if table.item(r, 0).text() == LONG_NAME)
        item = table.item(row, 0)
        table.scrollToItem(item)
        settle()
        elided = table.fontMetrics().horizontalAdvance(LONG_NAME) > table.columnWidth(0)
        assert elided, "the test needs a name that is really cut off"
        shown = _tooltip_at(table, table.visualItemRect(item).center()) or item.toolTip()
        if LONG_NAME not in shown:
            failures.append(key)
    assert failures == [], f"no tooltip with the full name on: {failures}"


@pytest.mark.parametrize("key", ["subject", "status"])
def test_elided_names_in_trees_can_be_read_in_full(page, ids, key):
    page.resize(800, 700)  # roughly the 960x600 window: a depth-3 subject name is then cut off
    tab = page.show_tab(key)
    settle()
    tree = tab.tree
    items = []

    def walk(item):
        items.append(item)
        for i in range(item.childCount()):
            walk(item.child(i))

    for i in range(tree.topLevelItemCount()):
        walk(tree.topLevelItem(i))
    item = next(it for it in items if it.text(0) == LONG_NAME)
    tree.scrollToItem(item)
    settle()
    assert tree.fontMetrics().horizontalAdvance(LONG_NAME) > tree.columnWidth(0), "name must be cut off"
    shown = _tooltip_at(tree, tree.visualItemRect(item).center()) or item.toolTip(0)
    assert LONG_NAME in shown


# ------------------------------------------------------------------------------------------------ 3. enabled vs disabled


def _grab(widget: QWidget) -> QImage:
    settle()
    return widget.grab().toImage()


@pytest.mark.parametrize("attr", ["move_up_button", "move_down_button"])
def test_move_arrows_look_different_when_disabled(page, ids, attr):
    """The up/down arrows are icon-only tool buttons: a disabled one must not be pixel-identical to an enabled one."""
    tab = select_first_row(page, "priority", ids)
    button = getattr(tab, attr)
    button.setEnabled(True)
    enabled = _grab(button)
    button.setEnabled(False)
    disabled = _grab(button)
    assert enabled != disabled, "enabled and disabled arrows are indistinguishable"


@pytest.mark.parametrize("attr", ["edit_button", "archive_button", "add_button"])
def test_text_buttons_look_different_when_disabled(page, ids, attr):
    """Guard: the push buttons are styled by the theme and already differ (kept so a theme change cannot regress)."""
    tab = select_first_row(page, "priority", ids)
    button = getattr(tab, attr)
    button.setEnabled(True)
    enabled = _grab(button)
    button.setEnabled(False)
    assert enabled != _grab(button)


# ------------------------------------------------------------------------------------------------ 4. keyboard order


def _focus_chain(page: QWidget) -> list[QWidget]:
    """Widgets a Tab key press visits after the tab bar, in order (visible, enabled, Tab-focusable)."""
    start = page.tabs.tabBar()
    chain, seen, current = [], {start}, start.nextInFocusChain()
    while current not in seen:
        seen.add(current)
        if current.isVisibleTo(page) and current.isEnabled() and current.focusPolicy() & Qt.FocusPolicy.TabFocus:
            chain.append(current)
        current = current.nextInFocusChain()
    return chain


@pytest.mark.parametrize("key", TAB_KEYS)
def test_tab_key_walks_toolbar_then_filters_then_list(page, ids, key):
    """Reading order of this RTL page: action buttons (top row), search, "show archived", the list, then the
    move arrows beside the list. Tab must follow it."""
    tab = select_first_row(page, key, ids)
    chain = _focus_chain(page)
    position = {id(w): i for i, w in enumerate(chain)}
    toolbar = [b for b in (tab.add_button if hasattr(tab, "add_button") else tab.add_root_button,) if id(b) in position]
    assert toolbar, "the add button must be reachable with Tab"
    order = [
        ("toolbar buttons", max(position[id(b)] for b in toolbar)),
        ("search", position[id(tab.search)]),
        ("show archived", position[id(tab.show_archived)]),
        ("list", position[id(content_widget(tab))]),
    ]
    for (before, a), (after, b) in zip(order, order[1:], strict=False):
        assert a < b, f"{before} must come before {after} in the Tab order (chain: {[type(w).__name__ for w in chain]})"
    arrows = [w for w in (tab.move_up_button, tab.move_down_button) if w is not None and id(w) in position]
    for arrow in arrows:
        assert position[id(arrow)] > position[id(content_widget(tab))]


@pytest.mark.parametrize("key", TAB_KEYS)
def test_every_action_button_is_visited_before_the_search_box(page, ids, key):
    tab = select_first_row(page, key, ids)
    chain = _focus_chain(page)
    position = {id(w): i for i, w in enumerate(chain)}
    buttons = [
        tab.actions.itemAt(i).widget()
        for i in range(tab.actions.count())
        if tab.actions.itemAt(i).widget() is not None
    ]
    enabled = [b for b in buttons if id(b) in position]
    assert len(enabled) >= 3
    assert all(position[id(b)] < position[id(tab.search)] for b in enabled)


def test_parent_chooser_starts_on_the_list_of_subjects(session, ids, qtbot):
    """Opening "move to another subject" must put the keyboard on the tree (not on the Save button)."""
    dialog = ParentChooserDialog(
        session, subject_id=ids["subject"]["סינתזה"], current_parent_id=ids["subject"]["כימיה"]
    )
    qtbot.addWidget(dialog)
    dialog.show()
    settle()
    assert dialog.focusWidget() is dialog.tree


@pytest.mark.parametrize(
    "factory",
    [
        lambda s, i: NamedItemDialog(s, "category"),
        lambda s, i: SubjectDialog(s, subject_id=i["subject"]["סינתזה"]),
        lambda s, i: StatusLabelDialog(s, semantic="in_progress"),
    ],
    ids=["named", "subject", "status"],
)
def test_editors_start_in_the_name_field(session, ids, qtbot, factory):
    dialog = factory(session, ids)
    qtbot.addWidget(dialog)
    dialog.show()
    settle()
    assert dialog.focusWidget() is dialog.name_edit


def test_save_is_the_default_button_so_enter_in_the_name_field_saves(session, qtbot):
    dialog = NamedItemDialog(session, "tag")
    qtbot.addWidget(dialog)
    dialog.show()
    settle()
    assert dialog.save_button.isDefault()
    dialog.name_edit.setText("תגית חדשה לבדיקה")
    qtbot.keyClick(dialog.name_edit, Qt.Key.Key_Return)
    assert dialog.result() == dialog.DialogCode.Accepted and dialog.saved_id is not None


# ------------------------------------------------------------------------------------------------ 5. focus visibility


def _changed_pixels(page: QWidget, widget: QWidget, base: QImage) -> int:
    """How many pixels in (and 4 px around) *widget* differ from the unfocused picture of the page."""
    image = page.grab().toImage()
    top_left = widget.mapTo(page, QPoint(0, 0))
    rect = widget.rect().translated(top_left).adjusted(-4, -4, 4, 4)
    count = 0
    for x in range(max(rect.left(), 0), min(rect.right(), image.width() - 1)):
        for y in range(max(rect.top(), 0), min(rect.bottom(), image.height() - 1)):
            if image.pixel(x, y) != base.pixel(x, y):
                count += 1
    return count


def _neutral_focus(page: QWidget, tab, away_from: QWidget) -> None:
    """Park the keyboard focus on a widget far from *away_from*, so the "before" picture has no ring on it."""
    parking = tab.show_archived if away_from is content_widget(tab) else content_widget(tab)
    parking.setFocus(Qt.FocusReason.MouseFocusReason)
    settle()


@pytest.mark.parametrize("what", ["tab_bar", "show_archived", "add_button"])
def test_keyboard_focus_is_visible(page, ids, what):
    """After Tab lands on a control the user must be able to see it (a focus ring / frame appears)."""
    tab = select_first_row(page, "priority", ids)
    widget = {"tab_bar": page.tabs.tabBar(), "show_archived": tab.show_archived, "add_button": tab.add_button}[what]
    _neutral_focus(page, tab, widget)
    base = page.grab().toImage()
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    settle()
    assert widget.hasFocus(), "precondition: the window must be active for focus to land"
    assert _changed_pixels(page, widget, base) > 0, f"nothing changes when {what} receives keyboard focus"


@pytest.mark.parametrize("what", ["search", "table"])
def test_focus_rings_that_do_work_stay_working(page, ids, what):
    tab = select_first_row(page, "priority", ids)
    widget = {"search": tab.search, "table": tab.view.table}[what]
    _neutral_focus(page, tab, widget)
    base = page.grab().toImage()
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    settle()
    assert widget.hasFocus()
    assert _changed_pixels(page, widget, base) > 0


# ------------------------------------------------------------------------------------------------ 6. accessibility


def _has_name(widget: QWidget, root: QWidget) -> bool:
    if widget.accessibleName():
        return True
    if isinstance(widget, QAbstractButton) and widget.text():
        return True
    return any(isinstance(label, QLabel) and label.buddy() is widget for label in root.findChildren(QLabel))


def _unnamed_inputs(root: QWidget) -> list[str]:
    """Tab-focusable controls that a screen reader could not name (no accessible name, text or label buddy)."""
    bad = []
    for widget in root.findChildren(QWidget):
        if not widget.isVisibleTo(root) or not (widget.focusPolicy() & Qt.FocusPolicy.TabFocus):
            continue
        if widget.objectName().startswith("qt_") or isinstance(widget.parent(), QLineEdit):
            continue  # Qt's own pieces: the line edit's clear button, viewports, scroll bars
        if not _has_name(widget, root):
            bad.append(f"{type(widget).__name__}[{widget.objectName()}]")
    return bad


def test_every_control_of_the_page_has_an_accessible_name(page, ids):
    problems = {}
    for key in TAB_KEYS:
        select_first_row(page, key, ids)
        bad = _unnamed_inputs(page.current_tab())
        if bad:
            problems[key] = bad
    assert problems == {}


@pytest.mark.parametrize("fixture_name", ["new_status", "edit_status", "new_category", "edit_subject", "chooser"])
def test_every_control_of_each_editor_has_an_accessible_name(session, ids, qtbot, fixture_name):
    dialog = {
        "new_status": lambda: StatusLabelDialog(session, semantic="in_progress"),
        "edit_status": lambda: StatusLabelDialog(session, label_id=ids["status"]["בביצוע"]),
        "new_category": lambda: NamedItemDialog(session, "category"),
        "edit_subject": lambda: SubjectDialog(session, subject_id=ids["subject"]["סינתזה"]),
        "chooser": lambda: ParentChooserDialog(session, subject_id=ids["subject"]["סינתזה"]),
    }[fixture_name]()
    qtbot.addWidget(dialog)
    dialog.show()
    settle()
    assert _unnamed_inputs(dialog) == []


def test_state_combo_of_the_status_dialog_is_named_for_screen_readers(session, qtbot):
    """The row has a hint, so the form's label is bound to a plain holder widget and NOT to the combo box."""
    dialog = StatusLabelDialog(session, semantic="in_progress")
    qtbot.addWidget(dialog)
    dialog.show()
    settle()
    combo = dialog.state_combo
    labelled = any(label.buddy() is combo for label in dialog.findChildren(QLabel))
    assert combo.accessibleName() or labelled


@pytest.mark.parametrize("key", TAB_KEYS)
def test_show_archived_checkbox_is_a_comfortable_hit_target(page, key):
    """The UI rules ask for controls at least 28 px high; the checkbox row is 20 px."""
    tab = page.show_tab(key)
    settle()
    assert tab.show_archived.height() >= 28


def test_default_checkbox_of_the_status_dialog_is_a_comfortable_hit_target(session, qtbot):
    dialog = StatusLabelDialog(session, semantic="in_progress")
    qtbot.addWidget(dialog)
    dialog.show()
    settle()
    assert dialog.default_box.height() >= 28


def test_all_other_interactive_controls_meet_the_28px_rule(page, ids):
    """Guard for the controls that are already fine (buttons, search, move arrows, tab bar)."""
    small = []
    for key in TAB_KEYS:
        tab = select_first_row(page, key, ids)
        for widget in tab.findChildren(QWidget):
            if (
                widget.isVisibleTo(tab)
                and isinstance(widget, (QAbstractButton, QLineEdit, QComboBox))
                and not isinstance(widget, QCheckBox)
                and not widget.objectName().startswith("qt_")
                and not isinstance(widget.parent(), QLineEdit)
                and widget.height() < 28
            ):
                small.append((key, type(widget).__name__, widget.height()))
    assert small == []


# ------------------------------------------------------------------------------------------------ 7. spacing


@pytest.mark.parametrize("key", TAB_KEYS)
def test_tab_content_keeps_air_from_the_pane_border(page, key):
    """Buttons, the intro text and the list touch the frame of the tab pane (0-1 px): they need padding.

    Measured against the QTabWidget itself, whose edge is where the pane frame is drawn, so either way of adding
    the padding (layout margins in the tab, or a padded pane) satisfies it."""
    tab = page.show_tab(key)
    settle()
    frame = page.tabs
    first_button = tab.add_button if hasattr(tab, "add_button") else tab.add_root_button
    content = content_widget(tab)

    def right_of(widget: QWidget) -> int:
        return widget.mapTo(frame, QPoint(widget.width(), 0)).x()

    margins = {
        "right (first button)": frame.width() - right_of(first_button),
        "right (intro text)": frame.width() - right_of(tab.intro_label),
        "left (show archived)": tab.show_archived.mapTo(frame, QPoint(0, 0)).x(),
        "bottom (list)": frame.height() - content.mapTo(frame, QPoint(0, content.height())).y(),
    }
    tight = {name: value for name, value in margins.items() if value < 6}
    assert tight == {}, f"content sits against the pane frame: {tight}"


# ------------------------------------------------------------------------------------------------ 8. colour-only meaning


def test_forbidden_parents_are_marked_by_more_than_grey_text(session, ids, qtbot):
    """In the parent chooser the subject itself and its subtree are greyed out. Grey plus a mouse-only tooltip is
    colour-only meaning: keyboard and low-vision users need a cue that is not a colour (disabled flag, accessible
    description, or words in the row text)."""
    dialog = ParentChooserDialog(session, subject_id=ids["subject"]["כימיה"])
    qtbot.addWidget(dialog)
    forbidden = [dialog._by_id[ids["subject"][n]] for n in ("כימיה", "סינתזה", "אנליטית", "ציוד מעבדה")]
    plain_names = {"כימיה", "סינתזה", "אנליטית", "ציוד מעבדה"}
    for item in forbidden:
        accessible = item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole) or item.data(
            0, Qt.ItemDataRole.AccessibleTextRole
        )
        selectable = bool(item.flags() & Qt.ItemFlag.ItemIsSelectable) and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled)
        words_in_text = item.text(0) not in plain_names
        assert accessible or not selectable or words_in_text, f"{item.text(0)}: grey is the only cue"


# ------------------------------------------------------------------------------------------------ 9. guards (verified right)


def test_tabs_start_at_the_right_edge(page):
    """First tab (categories) at the right, last (status labels) at the left."""
    bar = page.tabs.tabBar()
    assert bar.tabText(0) == t("clsui.tab.category")
    assert bar.tabRect(0).center().x() > bar.tabRect(bar.count() - 1).center().x()


def test_colour_is_never_shown_without_its_name(page, ids):
    """Every coloured row carries the colour's Hebrew name in a column (and "no colour" says so in words)."""
    for key, column in (("category", 1), ("tag", 1), ("priority", 2)):  # the colour-name column
        tab = page.show_tab(key)
        tab.show_archived.setChecked(True)
        settle()
        table = tab.view.table
        for row in range(table.rowCount()):
            name_cell = table.item(row, 0)
            has_chip = not name_cell.icon().isNull()
            colour_text = table.item(row, column).text()
            assert has_chip and colour_text, f"{key}: row {row} shows a chip without words"


def test_archived_rows_say_so_in_words_not_only_in_grey(page):
    for key in ("category", "tag", "priority"):
        tab = page.show_tab(key)
        tab.show_archived.setChecked(True)
        settle()
        table = tab.view.table
        for row in range(table.rowCount()):
            data = table.row_data(table.row_id_at(row))
            state = table.item(row, table.columnCount() - 1).text()
            assert state == (t("clsui.row.archived") if data["archived"] else t("clsui.row.active"))


def test_archived_status_label_has_the_word_and_no_default_badge(session, ids, controller, qtbot):
    c.archive_status_label(session, ids["status"]["בבדיקה"])
    page = ClassificationPage(controller, session)
    qtbot.addWidget(page)
    page.resize(1100, 720)
    page.show()
    tab = page.show_tab("status")
    tab.show_archived.setChecked(True)
    settle()
    item = tab.find_item(ids["status"]["בבדיקה"])
    assert item.text(4) == t("clsui.row.archived") and item.text(1) == ""


def test_tree_keys_are_mirrored_for_rtl(page, ids, qtbot):
    """In an RTL tree the Left arrow opens a branch and the Right arrow closes it (Qt mirrors them)."""
    tab = page.show_tab("subject")
    settle()
    tab.select_id(ids["subject"]["כימיה"])
    item = tab.find_item(ids["subject"]["כימיה"])
    tab.tree.setFocus()
    item.setExpanded(False)
    settle()
    qtbot.keyClick(tab.tree, Qt.Key.Key_Left)
    assert item.isExpanded()
    qtbot.keyClick(tab.tree, Qt.Key.Key_Right)
    assert not item.isExpanded()


def test_headers_start_at_the_same_edge_as_the_cells(page):
    for key in ("category", "tag", "priority"):
        header = page.show_tab(key).view.table.horizontalHeader()
        assert header.defaultAlignment() & Qt.AlignmentFlag.AlignLeading


def test_hex_values_in_the_colour_column_are_isolated_as_ltr(page):
    """A custom colour reads "צבע מותאם (#rrggbb)": the Latin hex run must be bidi-isolated."""
    tab = page.show_tab("category")
    tab.show_archived.setChecked(True)
    settle()
    table = tab.view.table
    texts = [table.item(r, 1).text() for r in range(table.rowCount())]  # category: name, colour, usage, state
    custom = [text for text in texts if "#" in text]
    assert custom, "the sample data needs a custom colour"
    assert all("⁦" in text and "⁩" in text for text in custom)


def test_archived_subject_rows_are_muted_and_italic_and_say_archived(session, ids, controller, qtbot):
    c.archive_subject(session, ids["subject"]["ציוד"])
    page = ClassificationPage(controller, session)
    qtbot.addWidget(page)
    page.resize(1100, 720)
    page.show()
    tab = page.show_tab("subject")
    tab.show_archived.setChecked(True)
    settle()
    item = tab.find_item(ids["subject"]["ציוד"])
    assert item.data(0, ARCHIVED_ROLE) and item.text(2) == t("clsui.row.archived") and item.font(0).italic()
