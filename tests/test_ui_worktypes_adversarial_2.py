"""Adversarial review, lens 2: visual, Hebrew and accessibility audit of the work type / custom field editors.

Everything here drives the real widgets (offscreen, real theme, real services) the way a keyboard / screen reader
user meets them: initial focus, the Tab key walking through a form, the accessible names Qt reports, the target
sizes, the look of disabled inputs, elided texts and how a dialog uses the screen. A test that fails documents a
defect in the code under review (the comment on each test says which one and why the assertion is the right one).
"""

from __future__ import annotations

import pytest
from helpers_ui_worktypes import ensure_demo_type
from helpers_worktypes import make_choice_field, make_field, make_person, make_type
from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtGui import QAccessible, QGuiApplication, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import worktypes as wt
from researchmanager.i18n import t
from researchmanager.ui import dialogs
from researchmanager.ui.editors.field_choices import ChoicesEditor
from researchmanager.ui.editors.field_dialog import FieldDialog
from researchmanager.ui.editors.worktype_dialog import TypeNameDialog, WorkTypeDialog
from researchmanager.ui.widgets.fields_table import FieldsEditor
from researchmanager.ui.widgets.metadata_form import MetadataForm, load_form_specs, people_provider
from researchmanager.ui.widgets.metadata_inputs import BoolInput, ChoiceItem, MultiChoiceInput

# ============================================================================================ helpers


@pytest.fixture(autouse=True)
def _scripted_dialogs(monkeypatch):
    """A dirty dialog asks before it closes: nothing here may open a real modal box."""
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(dialogs, "info", lambda *a, **k: None)
    monkeypatch.setattr(dialogs, "warn", lambda *a, **k: None)
    monkeypatch.setattr(dialogs, "show_error", lambda *a, **k: None)


def a11y_name(widget: QWidget) -> str:
    """The name a screen reader gets for ``widget`` (Qt derives it from accessibleName, text or a buddy label)."""
    iface = QAccessible.queryAccessibleInterface(widget)
    return iface.text(QAccessible.Text.Name) if iface is not None else ""


def activate(qtbot, window: QWidget) -> None:
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow, timeout=3000)
    qtbot.wait(20)


def press_tab(*, back: bool = False) -> QWidget | None:
    """Send Tab (or Shift+Tab) to the focused widget exactly like the keyboard does; returns the new focus."""
    target = QApplication.focusWidget()
    assert target is not None, "nothing has the keyboard focus"
    key = Qt.Key.Key_Backtab if back else Qt.Key.Key_Tab
    mods = Qt.KeyboardModifier.ShiftModifier if back else Qt.KeyboardModifier.NoModifier
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(target, QKeyEvent(kind, key, mods))
    QApplication.processEvents()
    return QApplication.focusWidget()


def walk_until(goal: QWidget, *, steps: int) -> list[str]:
    """Press Tab until ``goal`` has the focus; returns the trail (descriptions). Raises if ``steps`` run out."""
    trail: list[str] = []
    for _ in range(steps):
        now = press_tab()
        trail.append(f"{type(now).__name__}[{a11y_name(now) if now is not None else ''}]")
        if now is goal:
            return trail
    raise AssertionError(f"Tab never reached {goal!r} in {steps} presses; trail: {trail}")


def host_with(form: QWidget, qtbot) -> tuple[QDialog, QLineEdit, QPushButton]:
    """``form`` between a text field and a button, like in a task editor dialog."""
    host = QDialog()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    before, after = QLineEdit(), QPushButton("POST")
    before.setAccessibleName("PRE")
    for widget in (before, form, after):
        layout.addWidget(widget)
    host.resize(820, 1000)
    activate(qtbot, host)
    before.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is before
    return host, before, after


HEBREW = {
    "text": "טקסט", "longtext": "טקסט ארוך", "number": "מספר", "date": "תאריך", "bool": "דגל",
    "choice": "בחירה", "multichoice": "בחירה מרובה", "person": "אדם",
}  # fmt: skip


def make_form(session, *kinds: str, values: dict | None = None, wide_labels: bool = False) -> MetadataForm:
    """A MetadataForm of a fresh type with one field per kind (``choice``/``multichoice`` get three options).
    Not registered with qtbot: tests either embed it in a registered host or register it themselves."""
    type_id = make_type(session)
    make_person(session, "דנה כהן")
    if wide_labels:  # a wide label column, so that no tested label wraps and the rows can be compared
        make_field(session, type_id, "text", "תווית רחבה כדי שעמודת התוויות תהיה רחבה", key="filler")
    for index, kind in enumerate(kinds):
        label = f"שדה {HEBREW[kind]} {index}"
        if kind in ("choice", "multichoice"):
            make_choice_field(session, type_id, ("אלף", "בית", "גימל"), multi=kind == "multichoice", label=label,
                              key=f"f_{kind}_{index}")  # fmt: skip
        else:
            make_field(session, type_id, kind, label, key=f"f_{kind}_{index}")
    form = MetadataForm(people=people_provider(session.conn))
    form.set_fields(load_form_specs(session.conn, type_id))
    if values is not None:
        form.set_values(values)
    return form


def demo(session) -> int:
    return ensure_demo_type(session)[0]


def interactive_children(root: QWidget):
    """Visible, enabled input widgets (focusable ones, minus the internals of composite Qt widgets)."""
    for widget in root.findChildren(QWidget):
        if not widget.isVisibleTo(root) or not widget.isEnabled():
            continue
        if not (widget.focusPolicy() & Qt.FocusPolicy.TabFocus) or widget.focusProxy() is not None:
            continue
        if isinstance(widget, QScrollArea):  # the stray scroll-area tab stops are a separate, minor matter
            continue
        yield widget


# ============================================================================================ keyboard


@pytest.mark.parametrize("kind", ["work_type_new", "work_type_edit", "field_new", "field_edit", "type_name"])
def test_a_dialog_opens_with_the_cursor_in_its_first_input(session, qtbot, rtl_app, kind):
    """Opening "new field" and typing must type into the name box. Every other editor dialog of the app does
    ``name_edit.setFocus()``; these ones leave Qt's default, which is the first widget of the focus chain: the Save
    button (FormDialog builds its button box before the rows), so the keyboard user starts on "שמירה"."""
    type_id = demo(session)
    field_id = next(s.id for s in wt.describe_fields(session.conn, type_id) if s.key == "temperature")
    dialog, first = {
        "work_type_new": lambda: (WorkTypeDialog(session), "name_edit"),
        "work_type_edit": lambda: (WorkTypeDialog(session, work_type_id=type_id), "name_edit"),
        "field_new": lambda: (FieldDialog(session, type_id), "label_edit"),
        "field_edit": lambda: (FieldDialog(session, type_id, field_id=field_id), "label_edit"),
        "type_name": lambda: (TypeNameDialog(session, type_id), "name_edit"),
    }[kind]()
    qtbot.addWidget(dialog)
    activate(qtbot, dialog)
    assert QApplication.focusWidget() is getattr(dialog, first), (
        f"focus starts on {type(QApplication.focusWidget()).__name__} "
        f"'{getattr(QApplication.focusWidget(), 'text', lambda: '')()}'"
    )


def test_tab_leaves_a_form_that_has_an_option_list_towards_the_next_control(session, qtbot, rtl_app):
    """A multichoice field's own scroll area is a stray Tab stop that sits after the last relinked editor: Tab from
    the last field jumps back into the option boxes instead of moving on to the control after the form, so the
    dialog's Save button can never be reached with the keyboard (Shift+Tab works, Tab cycles inside the form)."""
    form = make_form(session, "text", "multichoice", "person")
    _host, _before, after = host_with(form, qtbot)
    walk_until(after, steps=14)


def test_tab_leaves_a_form_without_option_lists(session, qtbot, rtl_app):
    """Control for the test above: the same walk through text / number / bool / choice / person fields does leave
    the form (so the defect is specific to the option list, not to the harness)."""
    form = make_form(session, "text", "number", "bool", "choice", "person", "longtext")
    _host, _before, after = host_with(form, qtbot)
    walk_until(after, steps=20)


def test_tab_passes_through_the_form_in_field_order(session, qtbot, rtl_app):
    """Whatever else is wrong, the order inside the form follows the field order (kept as a passing guard)."""
    form = make_form(session, "text", "number", "bool", "choice")
    _host, _before, _after = host_with(form, qtbot)
    seen = [press_tab() for _ in range(8)]
    names = [a11y_name(w) for w in seen if w is not None]
    labels = [spec.label for spec in form.fields()]
    positions = [names.index(label) for label in labels if label in names]
    assert positions == sorted(positions)


def test_an_empty_date_field_does_not_trap_the_tab_key(session, qtbot, rtl_app):
    """An empty date shows the special text "ללא תאריך"; QDateTimeEdit then keeps Tab for itself forever (the section
    index never advances), so a keyboard user who reaches an empty date field cannot get out with Tab."""
    form = make_form(session, "text", "date", "text")
    _host, _before, after = host_with(form, qtbot)
    date_edit = form.editor("f_date_1").focus_widget()
    date_edit.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is date_edit
    for _ in range(4):  # day, month, year, and then Tab must move on
        press_tab()
    assert QApplication.focusWidget() is not date_edit, "Tab is trapped in the empty date field"
    walk_until(after, steps=12)


def test_the_field_dialog_default_date_does_not_trap_the_tab_key(session, qtbot, rtl_app):
    """Same trap inside the field dialog: for a date field the empty default-value editor keeps the focus, so the
    minimum / maximum date rows and the Save button are unreachable with Tab."""
    type_id = demo(session)
    dialog = FieldDialog(session, type_id)
    qtbot.addWidget(dialog)
    dialog.type_combo.set_value("date")
    dialog.resize(700, 900)
    activate(qtbot, dialog)
    editor = dialog.default_editor("date")
    editor.focus_widget().setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor.focus_widget()
    for _ in range(4):
        press_tab()
    assert QApplication.focusWidget() is not editor.focus_widget(), "Tab is trapped in the default date input"
    walk_until(dialog.save_button, steps=20)


# ============================================================================================ accessible names


@pytest.mark.parametrize("kind", ["work_type_edit", "field_new_text", "field_new_number", "field_new_date", "field_choice"])
def test_every_input_of_the_dialogs_has_an_accessible_name(session, qtbot, rtl_app, kind):
    """A screen reader announces an unnamed edit as just "edit". QFormLayout makes the row label the buddy of the
    widget it was given, but ``add_row(..., hint=...)`` wraps the input in a holder widget, so the key, help, unit,
    minimum / maximum and progress-mode inputs (and the number rows) end up without any name."""
    type_id = demo(session)
    if kind == "work_type_edit":
        dialog = WorkTypeDialog(session, work_type_id=type_id)
    elif kind == "field_choice":
        field_id = next(s.id for s in wt.describe_fields(session.conn, type_id) if s.key == "equipment")
        dialog = FieldDialog(session, type_id, field_id=field_id)
    else:
        dialog = FieldDialog(session, type_id)
        dialog.type_combo.set_value({"field_new_text": "text", "field_new_number": "number", "field_new_date": "date"}.get(kind, "text"))
    qtbot.addWidget(dialog)
    dialog.resize(760, 1200)
    dialog.show()
    qtbot.wait(20)
    unnamed = [
        f"{type(w).__name__}@{w.mapTo(dialog, w.rect().center()).y()}"
        for w in interactive_children(dialog)
        if not isinstance(w, QPushButton) and not a11y_name(w).strip()
    ]
    assert not unnamed, f"focusable inputs without an accessible name: {unnamed}"


def test_the_two_date_limits_of_the_field_dialog_are_told_apart(session, qtbot, rtl_app):
    """"התאריך המוקדם ביותר" and "התאריך המאוחר ביותר" are both announced with the same generic name, so a screen
    reader user cannot tell which limit they are editing."""
    dialog = FieldDialog(session, demo(session))
    qtbot.addWidget(dialog)
    dialog.type_combo.set_value("date")
    dialog.resize(760, 1200)
    dialog.show()
    qtbot.wait(20)
    assert a11y_name(dialog.min_date.edit) != a11y_name(dialog.max_date.edit)


def test_the_yes_radio_button_is_still_announced_as_yes(session, qtbot, rtl_app):
    """``FieldEditor`` names the focus widget after the field, which for a bool field is the "כן" radio button: the
    visible answer is replaced by the question, so the two radio buttons are announced as "<question>" and "לא"."""
    form = make_form(session, "bool")
    qtbot.addWidget(form)
    form.show()
    qtbot.wait(20)
    yes = form.editor("f_bool_0").widget.yes_button
    assert t("common.yes") in a11y_name(yes), a11y_name(yes)
    assert t("common.no") in a11y_name(form.editor("f_bool_0").widget.no_button)


def test_the_first_option_of_a_choice_list_keeps_its_own_name(session, qtbot, rtl_app):
    """Same override for the first check box of a multichoice field before any value was set: it is announced with
    the field's label, not as the option it is."""
    form = make_form(session, "multichoice")
    qtbot.addWidget(form)
    form.show()
    qtbot.wait(20)
    boxes = form.editor("f_multichoice_0").widget.checkboxes()
    assert [t_ in a11y_name(b) for t_, b in zip(("אלף", "בית", "גימל"), boxes, strict=True)] == [True, True, True]


def test_the_field_dialog_default_for_a_bool_field_keeps_yes_and_no(session, qtbot, rtl_app):
    """The same "label replaces the radio text" rule in the field dialog's default-value input."""
    dialog = FieldDialog(session, demo(session))
    qtbot.addWidget(dialog)
    dialog.type_combo.set_value("bool")
    dialog.show()
    qtbot.wait(20)
    box = dialog.default_editor("bool").widget
    assert t("common.yes") in a11y_name(box.yes_button)


# ============================================================================================ targets and looks


@pytest.mark.parametrize("which", ["work_type", "field", "fields_editor", "form"])
def test_checkboxes_and_radio_buttons_are_at_least_28px_high(session, qtbot, rtl_app, which):
    """The UI bar is "keep controls >= 28px high". The option list uses 30px rows (OPTION_ROW_HEIGHT) but the
    applies-to / required / show-archived check boxes are 20px and the yes / no radio buttons 25px tall."""
    type_id = demo(session)
    widget: QWidget = {
        "work_type": lambda: WorkTypeDialog(session, work_type_id=type_id),
        "field": lambda: FieldDialog(session, type_id),
        "fields_editor": lambda: FieldsEditor(session, type_id),
        "form": lambda: _demo_form(session),
    }[which]()
    qtbot.addWidget(widget)
    widget.resize(900, 900)
    widget.show()
    qtbot.wait(20)
    small = [
        f"{type(c).__name__}({c.text()}) {c.width()}x{c.height()}"
        for c in widget.findChildren(QAbstractButton)
        if c.isVisible() and isinstance(c, (QCheckBox, QRadioButton)) and c.height() < 28
    ]
    assert not small, small


def _demo_form(session) -> MetadataForm:
    form = MetadataForm(people=people_provider(session.conn))
    form.set_fields(load_form_specs(session.conn, demo(session)))
    return form


def _pixels(widget: QWidget) -> bytes:
    image = widget.grab().toImage()
    return bytes(image.constBits())


def _enabled_twin(qtbot, parent: QWidget, like: QLineEdit) -> QLineEdit:
    """An enabled line edit with the same text and size as ``like`` (to compare how they are drawn)."""
    twin = QLineEdit(like.text(), parent)
    twin.resize(like.size())
    twin.move(0, parent.height() - twin.height())
    twin.show()
    qtbot.wait(20)
    return twin


def test_the_disabled_resource_field_does_not_look_like_an_editable_input(session, qtbot, rtl_app):
    """The resource field is DISABLED on purpose. The application palette sets every colour role for all colour
    groups (``theme._palette``), so a disabled line edit is drawn exactly like an enabled one (same white fill, same
    black text): the user sees what looks like an empty editable box. It must look different from an enabled edit
    with the same text."""
    form = _demo_form(session)
    qtbot.addWidget(form)
    form.resize(800, 900)
    form.show()
    qtbot.wait(20)
    resource = form.editor_widget("raw_data")
    assert isinstance(resource, QLineEdit) and not resource.isEnabled()
    twin = _enabled_twin(qtbot, form, resource)
    assert _pixels(resource) != _pixels(twin), "a disabled input is indistinguishable from an enabled one"


def test_a_read_only_form_input_does_not_look_editable(session, qtbot, rtl_app):
    """Same look problem for the inputs of a read-only form (``set_read_only`` disables them): the text edit of a
    read-only form is pixel-identical to an editable one, so the only cue left is the greyed chips."""
    form = make_form(session, "text", values={"f_text_0": "ערך קיים"})
    qtbot.addWidget(form)
    form.set_read_only(True)
    form.resize(700, 300)
    form.show()
    qtbot.wait(20)
    locked = form.editor_widget("f_text_0")
    assert isinstance(locked, QLineEdit) and not locked.isEnabled()
    twin = _enabled_twin(qtbot, form, locked)
    assert _pixels(locked) != _pixels(twin)


def test_the_selected_icon_shows_a_focus_ring_when_it_has_the_keyboard_focus(session, qtbot, rtl_app):
    """In an exclusive button group Tab stops on the checked button only. The theme's ``QToolButton:checked`` rule
    comes after ``QToolButton:focus`` and replaces the focus border, so for the chosen icon the one and only Tab
    stop of the icon row looks exactly the same focused and unfocused (WCAG 2.4.7: focus must be visible)."""
    dialog = WorkTypeDialog(session, work_type_id=demo(session))  # the demo type has the "flask" icon
    qtbot.addWidget(dialog)
    activate(qtbot, dialog)
    chosen = [b for b in dialog.icon_picker.findChildren(QToolButton) if b.isChecked()]
    assert len(chosen) == 1 and chosen[0].accessibleName() == t("icon.flask")
    dialog.name_edit.setFocus()
    QApplication.processEvents()
    unfocused = _pixels(chosen[0])
    chosen[0].setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert QApplication.focusWidget() is chosen[0]
    assert _pixels(chosen[0]) != unfocused, "no visible focus indicator on the chosen icon"


@pytest.mark.parametrize("key", ["exp_id", "runs", "temperature", "run_date", "outcome", "operator"])
def test_the_row_label_lines_up_with_a_one_line_input(session, qtbot, rtl_app, key):
    """Labels are top-aligned in their grid cell while a one-line input is 35px high with its text in the middle,
    so on the demo type every label sits 8px above the text of its own input (the dialogs' QFormLayout rows are
    aligned; see the screenshot of the form next to the field dialog)."""
    form = _demo_form(session)
    qtbot.addWidget(form)
    form.resize(900, 900)
    form.show()
    qtbot.wait(20)
    label, editor = form.row_label(key), form.editor_widget(key)
    gap = abs(label.mapTo(form, label.rect().center()).y() - editor.mapTo(form, editor.rect().center()).y())
    assert gap <= 4, f"label centre and input centre are {gap}px apart"


def test_a_normal_length_label_stays_on_one_line(session, qtbot, rtl_app):
    """``_build_row`` sizes the label column from the text width ("a normal label stays on one line and only an
    extreme one wraps") but measures it before the style sheet's 14px font is applied, so the 6px of slack is eaten
    by the font change and a 23-character label (far below the 240px cap) wraps into two lines."""
    type_id = make_type(session)
    make_field(session, type_id, "number", "שם מלא של המפעיל בניסוי", key="k1")
    form = MetadataForm()
    form.set_fields(load_form_specs(session.conn, type_id))
    qtbot.addWidget(form)
    form.resize(700, 400)
    form.show()
    qtbot.wait(20)
    label = form.row_label("k1")
    assert label.fontMetrics().horizontalAdvance(label.text()) < 240, "premise: below the label width cap"
    assert label.height() < 2 * label.fontMetrics().height(), f"the label wraps: {label.height()}px high"


@pytest.mark.parametrize("which", ["form", "dialog"])
def test_a_scroll_area_is_not_an_unnamed_tab_stop(session, qtbot, rtl_app, which):
    """The scroll areas around the form rows are Tab stops of their own: one extra, invisible stop at the start of
    every dialog / form with no accessible name and no focus indicator. Either skip them (the rows inside are
    focusable and scroll into view by themselves) or name them."""
    widget: QWidget = _demo_form(session) if which == "form" else FieldDialog(session, demo(session))
    qtbot.addWidget(widget)
    widget.resize(800, 900)
    widget.show()
    qtbot.wait(20)
    stray = [
        f"QScrollArea@{a.mapTo(widget, a.rect().center()).y()}"
        for a in widget.findChildren(QScrollArea)
        if a.isVisibleTo(widget) and (a.focusPolicy() & Qt.FocusPolicy.TabFocus) and not a11y_name(a).strip()
    ]
    assert not stray, stray


# ============================================================================================ tables and layout


def test_an_elided_field_label_in_the_table_has_a_tooltip(session, qtbot, rtl_app):
    """Field labels are user text of up to NAME_MAX characters; a long one is elided with "..." in the label column
    and nothing else shows the full text (no tooltip; the edit dialog is the only way to read it)."""
    type_id = make_type(session)
    long_label = "טמפרטורת הסביבה הממוצעת בחדר הדגימות בשעת תחילת הניסוי הראשון של היום"
    make_field(session, type_id, "number", long_label, key="long_one", unit="מעלות")
    table = FieldsEditor(session, type_id)
    qtbot.addWidget(table)
    table.resize(740, 380)
    table.show()
    qtbot.wait(20)
    widget = table.view.table
    item = widget.item(0, 0)
    assert item.text() == long_label
    needed = widget.fontMetrics().horizontalAdvance(item.text()) + 16
    assert needed > widget.columnWidth(0), "test premise: the label must really be elided at the page minimum width"
    assert item.toolTip() == long_label


def test_an_elided_option_label_in_the_option_editor_has_a_tooltip(qtbot, rtl_app):
    """Option labels are user text of up to NAME_MAX characters. At the editor's minimum width a long one is cut
    with "..." in the list and nothing else shows the whole label (no tooltip, no wrapping)."""
    editor = ChoicesEditor()
    qtbot.addWidget(editor)
    long_label = "תוצאה חריגה שנמדדה בטמפרטורת חדר גבוהה מהצפוי ונדרשת בדיקה חוזרת של הדגימה במעבדה"
    assert editor.add_choice(long_label)
    editor.resize(editor.minimumSizeHint())
    editor.show()
    qtbot.wait(20)
    item = editor.list.item(0)
    assert item.text() == long_label
    assert editor.list.fontMetrics().horizontalAdvance(item.text()) > editor.list.viewport().width(), "premise"
    assert item.toolTip() == long_label


class _Screen:
    """A 1920x1080 monitor (the offscreen screen is smaller and changes with the scale factor)."""

    def availableGeometry(self) -> QRect:  # noqa: N802 - Qt API name
        return QRect(0, 0, 1920, 1040)


@pytest.mark.parametrize("which", ["work_type", "field_text", "field_number"])
def test_a_dialog_uses_the_screen_height_it_is_allowed_to(session, qtbot, rtl_app, monkeypatch, which):
    """``fit_to_screen`` promises: "open at the natural size of the content, but never taller than the screen".
    The size comes from ``dialog.sizeHint()``, whose scroll area part is capped by Qt at 24 text lines, so on a
    1920x1080 monitor the dialog still opens ~530px tall with a scroll bar and half of the icon / colour pickers (or
    the last rows of the field form) hidden below, although more than 900px are available. Invariant: if the dialog
    scrolls, it must already be as tall as the screen allows."""
    monkeypatch.setattr(QGuiApplication, "primaryScreen", staticmethod(lambda: _Screen()))
    type_id = demo(session)
    field_id = next(s.id for s in wt.describe_fields(session.conn, type_id) if s.key == "temperature")
    dialog = {
        "work_type": lambda: WorkTypeDialog(session, work_type_id=type_id),
        "field_text": lambda: FieldDialog(session, type_id),
        "field_number": lambda: FieldDialog(session, type_id, field_id=field_id),
    }[which]()
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.wait(30)
    scroll = dialog.findChild(QScrollArea)
    bar = scroll.verticalScrollBar()
    limit = 1040 - 120  # SCREEN_MARGIN of dialog_layout
    content_height = scroll.viewport().height() + bar.maximum()
    needed = content_height + (dialog.height() - scroll.viewport().height())
    assert dialog.height() >= min(needed, limit) - 2, (
        f"dialog is {dialog.height()}px tall, needs {needed}px, the screen allows {limit}px "
        f"(hidden below the scroll bar: {bar.maximum()}px)"
    )


@pytest.mark.parametrize("which", ["form", "dialog"])
def test_the_rtl_scroll_bar_does_not_touch_the_inputs(session, qtbot, rtl_app, which):
    """In an RTL scroll area the vertical bar is on the LEFT, but both the form and the dialog body reserve their
    8px breathing margin on the RIGHT (``setContentsMargins(0, 0, 8, 0)``), so the bar sits flush against the
    left edge of the inputs."""
    if which == "form":
        widget: QWidget = _demo_form(session)
        widget.resize(740, 300)
        scroll = widget.findChild(QScrollArea)
    else:
        widget = WorkTypeDialog(session, work_type_id=demo(session))
        scroll = widget.findChild(QScrollArea)
    qtbot.addWidget(widget)
    widget.show()
    qtbot.wait(30)
    bar = scroll.verticalScrollBar()
    assert bar.isVisible() and bar.maximum() > 0, "premise: the content must scroll"
    inputs = [
        w for w in scroll.widget().findChildren(QWidget)
        if w.isVisibleTo(scroll.widget()) and isinstance(w, (QLineEdit, QComboBox)) and w.height() > 20
    ]
    left_edge = min(w.mapTo(scroll.viewport(), w.rect().topLeft()).x() for w in inputs)
    gap = left_edge + scroll.viewport().mapTo(widget, scroll.viewport().rect().topLeft()).x() - (
        bar.mapTo(widget, bar.rect().topRight()).x()
    )
    assert gap >= 4, f"only {gap}px between the scroll bar and the inputs"


# ============================================================================================ smaller guards


def test_bool_and_multichoice_inputs_keep_their_visible_texts_as_names_standalone(rtl_app, qtbot):
    """The inputs themselves (no FieldEditor around them) are fine: their buttons carry their own text. Kept as a
    passing guard so a future fix of the editor naming does not break the standalone widgets."""
    boolean = BoolInput()
    options = MultiChoiceInput()
    options.set_choices([ChoiceItem(1, "אלף"), ChoiceItem(2, "בית")])
    for widget in (boolean, options):
        qtbot.addWidget(widget)
        widget.show()
    assert t("common.yes") in a11y_name(boolean.yes_button)
    assert "אלף" in a11y_name(options.checkboxes()[0])
