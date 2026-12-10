"""People page and person editor - adversarial lens 2: visual, Hebrew and accessibility audit.

Everything here is measured from what Qt really paints (``QWidget.grab``) or from the real keyboard path
(``QTest.keyClick`` Tab), never from the implementation's own claims: contrast ratios of the controls, whether
keyboard focus is visible, which widgets take Tab, whether the table header lines up with its cells, whether a
selection moves the text, whether the page re-colours its icons when the theme is switched at run time.

Modal dialogs are never opened (``dialogs.confirm`` is scripted) so nothing can hang.
"""

from __future__ import annotations

import gc
import shutil

import pytest
from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication, QCheckBox, QLabel, QScrollArea

import uicheck
from researchmanager.core import people
from researchmanager.core import workspace as ws
from researchmanager.i18n import t
from researchmanager.ui import dialogs, theme
from researchmanager.ui.editors.person_editor import PersonEditor
from researchmanager.ui.pages.people import PeoplePage

DANA_LONG = dict(
    email="dana.cohen@lab.example", phone="050-1234567", department="מחלקת מחקר ופיתוח",
    role_title="חוקרת בכירה", notes="אחראית על ניסויי כיול.\nזמינה בימים א׳–ד׳.",
)
OTHERS = [
    ("אבי לוי", dict(email="avi.levi@lab.example", department="הנדסה", role_title="מהנדס תוכנה")),
    ("דנה כהן", dict(email="dana.k@qa.example", department="בקרת איכות", role_title="מנהלת איכות")),
    ("יוסי בן־דוד", dict(department="מעבדה", role_title="טכנאי מעבדה")),
    ("רונית שָׁלוֹם", dict(email="ronit@lab.example", department="רכש", role_title="מנהלת רכש")),
]


# ------------------------------------------------------------------------------------------------ scaffolding


@pytest.fixture(autouse=True)
def quiet_dialogs(monkeypatch):
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)  # a dirty form asked on close
    monkeypatch.setattr(dialogs, "show_error", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def collect_garbage():
    """The app turns automatic GC off; finished pages would otherwise make every later theme application slower."""
    yield
    for _ in range(2):
        gc.collect()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(scope="module")
def template_workspace(tmp_path_factory):
    path = tmp_path_factory.mktemp("people-adv2") / "template.rmdb"
    ws.create_workspace(path, "מחלקת מחקר", actor="tester", seed=None)
    return path


@pytest.fixture
def workspace_copy(template_workspace, tmp_path):
    target = tmp_path / "people.rmdb"
    shutil.copyfile(template_workspace, target)
    return target


@pytest.fixture
def writable(workspace_copy):
    """A writable session on a workspace with six people, Dana (long department, phone, notes) among them."""
    session = ws.open_workspace(workspace_copy, read_only=False, actor="בודק")
    ids = {"dana": people.create_person(session, "דנה כהן", **DANA_LONG)}
    for name, fields in OTHERS:
        people.create_person(session, name, **fields)
    yield session, ids
    session.close()


@pytest.fixture
def empty_session(workspace_copy):
    session = ws.open_workspace(workspace_copy, read_only=False, actor="בודק")
    yield session
    session.close()


@pytest.fixture
def themed(controller):
    """Switch the whole application to a theme for one test and always switch back to light."""

    def switch(name: str) -> None:
        controller.settings.theme = name
        controller.apply_theme()

    yield switch
    controller.settings.theme = "light"
    controller.apply_theme()


def show_page(controller, qtbot, session, size=(1100, 700)) -> PeoplePage:
    page = PeoplePage(controller, session)
    qtbot.addWidget(page)
    page.resize(*size)
    page.show()
    page.activateWindow()
    qtbot.waitExposed(page)
    QApplication.processEvents()
    return page


def show_editor(qtbot, session, person_id=None, **kwargs) -> PersonEditor:
    dialog = PersonEditor(session, person_id, **kwargs)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.activateWindow()
    qtbot.waitExposed(dialog)
    QApplication.processEvents()
    return dialog


# ------------------------------------------------------------------------------------------------ pixel helpers


def _channel(v: int) -> float:
    v /= 255
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def luminance(c: QColor) -> float:
    return 0.2126 * _channel(c.red()) + 0.7152 * _channel(c.green()) + 0.0722 * _channel(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def grab_rect(widget, margin: int = 0) -> QImage:
    """What the window paints at *widget*'s place (plus a margin), including the ancestors' background."""
    window = widget.window()
    top_left = widget.mapTo(window, widget.rect().topLeft())
    rect = QRect(top_left.x() - margin, top_left.y() - margin, widget.width() + 2 * margin, widget.height() + 2 * margin)
    return window.grab(rect).toImage()


def strong_changes(before: QImage, after: QImage, ratio: float = 3.0) -> int:
    """Pixels whose colour changed by at least *ratio*:1 in contrast between the two paintings."""
    assert before.size() == after.size()
    count = 0
    for y in range(before.height()):
        for x in range(before.width()):
            if before.pixel(x, y) != after.pixel(x, y) and contrast(before.pixelColor(x, y), after.pixelColor(x, y)) >= ratio:
                count += 1
    return count


def indicator_contrast(box: QCheckBox) -> float:
    """Best contrast between the check box's indicator (the 22 px at its start edge, the right one in RTL) and the
    background around it - the boundary of an UNCHECKED box is the only thing that tells it is a control."""
    image = grab_rect(box, margin=4)
    background = image.pixelColor(0, 0)
    best = 1.0
    for x in range(image.width() - 4 - 22, image.width() - 4 + 1):
        for y in range(4, image.height() - 4):
            best = max(best, contrast(image.pixelColor(x, y), background))
    return best


def press_tab_to(target, start) -> bool:
    """Walk the real Tab path from *start* until *target* has focus (False when it never does)."""
    start.setFocus(Qt.FocusReason.TabFocusReason)
    for _ in range(80):
        if QApplication.focusWidget() is target:
            return True
        QTest.keyClick(QApplication.focusWidget() or start, Qt.Key.Key_Tab)
        QApplication.processEvents()
    return QApplication.focusWidget() is target


def tab_stops(root, first, limit: int = 80) -> list:
    """The widgets Tab visits, starting at *first*, until the path returns to the start."""
    first.setFocus(Qt.FocusReason.TabFocusReason)
    stops = []
    for _ in range(limit):
        widget = QApplication.focusWidget()
        if widget is None or widget in stops:
            break
        stops.append(widget)
        QTest.keyClick(widget, Qt.Key.Key_Tab)
        QApplication.processEvents()
    return stops


def ink_box(image: QImage, threshold: float = 0.30) -> tuple[int, int, int, int] | None:
    """Bounding box (x0, y0, x1, y1) of the dark text pixels of a light-themed image."""
    xs, ys = [], []
    for y in range(image.height()):
        for x in range(image.width()):
            if luminance(image.pixelColor(x, y)) < threshold:
                xs.append(x)
                ys.append(y)
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


# ================================================================================================ contrast


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_unchecked_page_checkbox_boundary_reaches_3_to_1(controller, qtbot, writable, themed, theme_name):
    """WCAG 1.4.11 (and the spec's "strong contrast"): the 'show inactive' box must be visible as a control."""
    themed(theme_name)
    page = show_page(controller, qtbot, writable[0])
    assert not page.show_inactive.isChecked()
    ratio = indicator_contrast(page.show_inactive)
    assert ratio >= 3.0, f"{theme_name}: unchecked box boundary contrast is only {ratio:.2f}:1"


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_unchecked_editor_checkbox_boundary_reaches_3_to_1(qtbot, writable, themed, theme_name):
    themed(theme_name)
    dialog = show_editor(qtbot, writable[0], expand_notifications=True)
    box = dialog.channel_checks["windows"]  # off by default
    assert not box.isChecked()
    ratio = indicator_contrast(box)
    assert ratio >= 3.0, f"{theme_name}: unchecked notification box contrast is only {ratio:.2f}:1"


# ================================================================================================ keyboard focus


def test_primary_buttons_show_keyboard_focus(controller, qtbot, writable):
    """The focus ring is drawn in the accent colour - the very colour of the primary buttons, so it vanishes."""
    page = show_page(controller, qtbot, writable[0])
    page.search.setFocus()
    QApplication.processEvents()
    before = grab_rect(page.new_button, margin=4)
    assert press_tab_to(page.new_button, page.detail_scroll), "Tab never reaches the new-person button"
    after = grab_rect(page.new_button, margin=4)
    assert strong_changes(before, after) >= 8, "the focused 'אדם חדש' button looks exactly like the unfocused one"


def test_editor_save_button_shows_keyboard_focus(qtbot, writable):
    dialog = show_editor(qtbot, writable[0])
    dialog.name_edit.setFocus()
    QApplication.processEvents()
    before = grab_rect(dialog.save_button, margin=4)
    assert press_tab_to(dialog.save_button, dialog.name_edit)
    after = grab_rect(dialog.save_button, margin=4)
    assert strong_changes(before, after) >= 8, "the focused save button looks exactly like the unfocused one"


def test_page_checkbox_shows_keyboard_focus(controller, qtbot, writable):
    page = show_page(controller, qtbot, writable[0])
    page.archive_button.setFocus()
    before = grab_rect(page.show_inactive, margin=4)
    assert press_tab_to(page.show_inactive, page.new_button)
    after = grab_rect(page.show_inactive, margin=4)
    assert strong_changes(before, after) >= 8, "the focused 'הצגת לא פעילים' box shows no visible focus mark"


def test_editor_checkboxes_show_keyboard_focus(qtbot, writable):
    """Sixteen check boxes: their focus frame is a 1.4:1 grey line that nobody can see."""
    dialog = show_editor(qtbot, writable[0], writable[1]["dana"], expand_notifications=True)
    box = dialog.event_checks[people.NOTIFY_EVENTS[0]]
    dialog.name_edit.setFocus()
    before = grab_rect(box, margin=4)
    assert press_tab_to(box, dialog.name_edit)
    after = grab_rect(box, margin=4)
    assert strong_changes(before, after) >= 8, "the focused notification check box shows no visible focus mark"


def test_page_tab_path_has_no_invisible_stop(controller, qtbot, writable):
    """A frameless scroll area takes Tab (StrongFocus) but paints nothing when focused: the user presses Shift+Tab on
    the first button and lands on the detail scroll area without any visible sign."""
    page = show_page(controller, qtbot, writable[0])
    page.select_person(page.view.table.ids()[0])
    page.new_button.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(page.new_button, Qt.Key.Key_Backtab)
    QApplication.processEvents()
    landed = QApplication.focusWidget()
    assert not isinstance(landed, QScrollArea), f"Shift+Tab from the first button lands on an invisible {type(landed).__name__}"


def test_tab_leaves_the_people_table(controller, qtbot, writable):
    """QTableView's tabKeyNavigation (on by default) makes Tab move from cell to cell and wrap around at the end: a
    keyboard user can never Tab out of the list (WCAG 2.1.2, no keyboard trap) to the detail card or anything else."""
    page = show_page(controller, qtbot, writable[0])
    table = page.view.table
    page.search.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(page.search, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is table
    presses = 0
    while QApplication.focusWidget() is table and presses < table.rowCount() * table.columnCount() + 5:
        QTest.keyClick(table, Qt.Key.Key_Tab)
        QApplication.processEvents()
        presses += 1
    assert QApplication.focusWidget() is not table, f"{presses} Tab presses and the focus is still inside the table"
    assert presses <= 2


def test_editor_tab_path_has_no_invisible_stop(qtbot, writable):
    dialog = show_editor(qtbot, writable[0], writable[1]["dana"], expand_notifications=True)
    stops = tab_stops(dialog, dialog.name_edit)
    stray = [type(w).__name__ for w in stops if isinstance(w, QScrollArea)]
    assert not stray, f"invisible tab stops in the editor: {stray}"


def test_disclosure_exposes_its_expanded_state_to_assistive_technology(qtbot, writable):
    """The header is a plain push-style tool button: a screen reader hears 'העדפות התראות, button' whether the
    section is open or closed. Its state has to be visible to accessibility (checked / description)."""
    dialog = show_editor(qtbot, writable[0])
    header = dialog.notify_section.header

    def state() -> tuple:
        return (header.isCheckable() and header.isChecked(), header.accessibleName(), header.accessibleDescription())

    collapsed = state()
    qtbot.mouseClick(header, Qt.MouseButton.LeftButton)
    assert dialog.notify_section.is_expanded()
    assert state() != collapsed, "opening the section changes nothing that assistive technology can read"


# ================================================================================================ table look


def test_table_header_text_lines_up_with_the_cells_below(controller, qtbot, writable):
    """RTL table: the cells are start-aligned (right), the header text is centred - at 1920x1080 the 'שם' header sits
    hundreds of pixels away from the names it labels."""
    page = show_page(controller, qtbot, writable[0], size=(1700, 990))
    table = page.view.table
    header = table.horizontalHeader()
    name_col = 0
    section_x, section_w = header.sectionViewportPosition(name_col), header.sectionSize(name_col)
    header_ink = ink_box(header.grab(QRect(section_x, 0, section_w, header.height())).toImage())
    cell = table.visualRect(table.model().index(0, name_col))
    cell_ink = ink_box(table.viewport().grab(cell).toImage())
    assert header_ink and cell_ink
    header_right = section_x + header_ink[2]
    cell_right = cell.x() + cell_ink[2]
    assert abs(header_right - cell_right) <= 24, (
        f"header text ends at x={header_right}, the names below it end at x={cell_right}"
    )


def test_selecting_a_row_does_not_move_or_truncate_its_text(controller, qtbot, writable):
    """The selected row's cells are laid out with different padding: Dana's department and e-mail fit when the row is
    not selected and become 'מחלקת מחקר ופי...' / 'dana.cohen@lab.exam...' the moment it is."""
    session, ids = writable
    page = show_page(controller, qtbot, session)
    table = page.view.table
    row = table.row_of(ids["dana"])
    keys = [c.key for c in table.columns]

    def cell_ink(key: str):
        rect = table.visualRect(table.model().index(row, keys.index(key)))
        return ink_box(table.viewport().grab(rect).toImage(), threshold=0.30)

    table.clearSelection()
    QApplication.processEvents()
    assert table.current_id() is None
    plain = {key: cell_ink(key) for key in ("department", "email")}
    assert page.select_person(ids["dana"])
    QApplication.processEvents()
    selected = {key: cell_ink(key) for key in ("department", "email")}
    for key in ("department", "email"):
        assert plain[key] and selected[key]
        assert selected[key][2] - selected[key][0] >= plain[key][2] - plain[key][0] - 2, (
            f"{key}: the text is {plain[key][2] - plain[key][0]} px wide unselected but "
            f"{selected[key][2] - selected[key][0]} px wide selected (truncated)"
        )
        assert abs(selected[key][2] - plain[key][2]) <= 3, f"{key}: selecting the row shifts its text"


# ================================================================================================ detail card layout


def test_detail_scroll_range_never_exceeds_what_the_card_needs(controller, qtbot, writable):
    """The empty extension area and the closing stretch each add a 12 px layout spacing below the card, so a card that
    fits its viewport still gets a scroll bar (a full-height handle for a few pixels of nothing)."""
    session, ids = writable
    page = show_page(controller, qtbot, session)
    assert page.select_person(ids["dana"])
    QApplication.processEvents()
    QApplication.processEvents()
    scroll = page.detail_scroll
    needed_overflow = max(0, page.card.geometry().bottom() + 1 - scroll.viewport().height())
    assert scroll.verticalScrollBar().maximum() <= needed_overflow, (
        f"scroll range {scroll.verticalScrollBar().maximum()} px but the card overflows by only {needed_overflow} px"
    )


def test_card_values_hug_the_start_edge_whatever_their_script(controller, qtbot, writable):
    """Digits-only (phone), Latin (e-mail) and Hebrew values must all start at the same (right) edge of the card."""
    session, ids = writable
    page = show_page(controller, qtbot, session)
    assert page.select_person(ids["dana"])
    QApplication.processEvents()
    card = page.card
    edges = {}
    for name in ("name_label", "email_label", "phone_label", "department_label", "role_label", "notes_label"):
        label = getattr(card, name)
        origin = label.mapTo(card, label.rect().topLeft()).x()
        ink = ink_box(label.grab().toImage())
        assert ink, name
        edges[name] = origin + ink[2]
    assert max(edges.values()) - min(edges.values()) <= 4, edges


# ================================================================================================ theme switch


def icon_ink(pixmap) -> QColor:
    image = pixmap.toImage()
    best = QColor(0, 0, 0, 0)
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if c.alpha() > best.alpha():
                best = c
    return QColor(best.red(), best.green(), best.blue())


def test_search_icon_follows_a_run_time_theme_switch(controller, qtbot, writable, themed):
    """SearchBox.refresh_icons exists for exactly this; the page re-colours its toolbar icons but not the search icon."""
    page = show_page(controller, qtbot, writable[0])
    themed("dark")
    QApplication.processEvents()
    ink = icon_ink(page.search._search_action.icon().pixmap(18, 18))
    assert ink.name() == QColor(theme.current().muted).name(), (
        f"search icon is {ink.name()} after switching to dark, the dark theme's muted colour is {theme.current().muted}"
    )


def test_empty_state_icon_follows_a_run_time_theme_switch(controller, qtbot, empty_session, themed):
    page = show_page(controller, qtbot, empty_session)
    themed("dark")
    QApplication.processEvents()
    ink = icon_ink(page.view.empty.icon_label.pixmap())
    assert ink.name() == QColor(theme.current().muted).name(), (
        f"empty-state icon is {ink.name()} after switching to dark, expected {theme.current().muted}"
    )


# ================================================================================================ editor content


def test_read_only_viewer_does_not_invite_editing(qtbot, workspace_copy):
    writer = ws.open_workspace(workspace_copy, read_only=False, actor="בודק")
    pid = people.create_person(writer, "דנה כהן", email="dana@lab.example")
    writer.close()
    session = ws.open_workspace(workspace_copy, read_only=True, actor="בודק")
    try:
        dialog = show_editor(qtbot, session, pid)
        visible = [label.text() for label in dialog.findChildren(QLabel) if label.isVisible()]
        assert t("people.editor.intro_edit") not in visible, (
            "the read-only viewer opens with the edit-mode instruction 'שינוי הפרטים אינו משנה...'"
        )
    finally:
        session.close()


def test_editor_with_open_preferences_fits_a_640_px_high_screen(qtbot, writable, monkeypatch):
    """A 1280x720 screen at 100 % (or 1366x768 at 120 %) leaves ~640 logical px. NOTIFY_MIN_HEIGHT (120) is a floor, so
    the dialog (532 collapsed) grows to ~633 px + title bar and its Save / Cancel buttons are below the screen edge,
    although the module promises that they never leave it. (At 125 % on 1366x768, ~582 px, it is worse.)"""
    available = 640
    monkeypatch.setattr(PersonEditor, "_available_height", lambda self: available)
    dialog = show_editor(qtbot, writable[0], writable[1]["dana"], expand_notifications=True)
    QApplication.processEvents()
    assert dialog.height() <= available - 32, f"dialog is {dialog.height()} px tall on a {available} px screen"


# ================================================================================================ passing guards (kept)


def test_toolbar_tab_order_follows_the_right_to_left_reading_order(controller, qtbot, writable):
    page = show_page(controller, qtbot, writable[0])
    page.select_person(page.view.table.ids()[0])
    stops = tab_stops(page, page.new_button)
    toolbar = [w for w in stops if w in (page.new_button, page.edit_button, page.archive_button, page.show_inactive, page.search)]
    xs = [w.mapTo(page, w.rect().center()).x() for w in toolbar]
    assert xs == sorted(xs, reverse=True), f"toolbar Tab order is not right-to-left: {xs}"
    table_at = stops.index(page.view.table)
    assert table_at > stops.index(page.search)


def test_editor_tab_order_walks_fields_top_to_bottom_and_boxes_right_to_left(qtbot, writable):
    dialog = show_editor(qtbot, writable[0], writable[1]["dana"], expand_notifications=True)
    stops = tab_stops(dialog, dialog.name_edit)
    fields = [dialog.name_edit, dialog.email_edit, dialog.phone_edit, dialog.department_edit, dialog.role_edit, dialog.notes_edit]
    assert stops[: len(fields)] == fields
    boxes = [w for w in stops if isinstance(w, QCheckBox) and w is not dialog.active_check]
    positions = [w.mapTo(dialog, w.rect().center()) for w in boxes]
    rows: dict[int, list[int]] = {}
    for p in positions:
        rows.setdefault(round(p.y() / 10), []).append(p.x())
    assert all(xs == sorted(xs, reverse=True) for xs in rows.values()), rows
    assert stops.index(dialog.save_button) > max(stops.index(b) for b in boxes)


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_every_control_is_a_comfortable_target_and_text_is_hebrew_rtl(controller, qtbot, writable, themed, theme_name):
    themed(theme_name)
    page = show_page(controller, qtbot, writable[0])
    page.select_person(page.view.table.ids()[0])
    dialog = show_editor(qtbot, writable[0], writable[1]["dana"], expand_notifications=True)
    for root in (page, dialog):
        small = [
            f"{type(w).__name__}[{w.text()[:15]}] h={w.height()}"
            for w in root.findChildren(QAbstractButton)
            if w.isVisible() and w.height() < 28 and w.metaObject().className() != "QLineEditIconButton"
        ]
        assert not small, small
        assert uicheck.latin_violations(uicheck.collect_texts(root)) == []
        assert uicheck.direction_violations(root) == []
        assert uicheck.clipped_widgets(root) == []


def test_every_input_has_an_accessible_name(controller, qtbot, writable):
    from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTableWidget

    page = show_page(controller, qtbot, writable[0])
    page.select_person(page.view.table.ids()[0])
    dialog = show_editor(qtbot, writable[0], writable[1]["dana"], expand_notifications=True)
    for root in (page, dialog):
        inputs = [w for kind in (QLineEdit, QPlainTextEdit, QTableWidget) for w in root.findChildren(kind)]
        nameless = [
            type(w).__name__
            for w in inputs
            if w.isVisible() and w.metaObject().className() != "QLineEditIconButton"
            and w.focusPolicy() != Qt.FocusPolicy.NoFocus and not w.accessibleName()
            and w.parentWidget().metaObject().className() not in ("QAbstractScrollArea", "QPlainTextEdit")
        ]
        assert not nameless, nameless
        for button in root.findChildren(QAbstractButton):
            if button.isVisible() and button.metaObject().className() != "QLineEditIconButton":
                assert button.text() or button.accessibleName(), type(button).__name__


def test_editor_opens_with_the_cursor_in_the_first_field(qtbot, writable):
    """FormDialog builds its button box before the subclass adds the fields, so the first widget in the focus chain is
    the Save button: a new person's dialog opens with focus on Save (typing does nothing, Enter submits an empty form)."""
    dialog = show_editor(qtbot, writable[0])
    assert QApplication.focusWidget() is dialog.name_edit, type(QApplication.focusWidget()).__name__
