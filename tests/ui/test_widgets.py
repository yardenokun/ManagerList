"""Shared widgets: LTR text, nullable date field, search box, message boxes, file pickers, background work,
opening a folder in Explorer."""

from __future__ import annotations

import os
import threading
import time
from datetime import date
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QDate, QPoint, QPointF, Qt, QThread
from PySide6.QtGui import QFont, QTextLayout, QTextOption, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCalendarWidget,
    QComboBox,
    QDateEdit,
    QDialogButtonBox,
    QLabel,
    QToolButton,
    QWidget,
)

from manager_ist import folders
from manager_ist.ui import widgets
from manager_ist.ui.widgets import LtrLabel, LtrLineEdit, NullableDateEdit, SearchBox, ltr

# The real helpers: the autouse `dialogs` fixture replaces the module attributes during every test.
real_say, real_ask, real_error, real_choose = widgets.say, widgets.ask, widgets.error, widgets.choose
real_ask_text, real_pick_one = widgets.ask_text, widgets.pick_one
real_pick_folder, real_pick_open_file, real_pick_open_files, real_pick_save_file = (
    widgets.pick_folder,
    widgets.pick_open_file,
    widgets.pick_open_files,
    widgets.pick_save_file,
)

ISOLATES = "\u2066\u2067\u2068\u2069"  # never in a text of the program: see test_glyphs.py
RLM, LRE, PDF = "\N{RIGHT-TO-LEFT MARK}", "\N{LEFT-TO-RIGHT EMBEDDING}", "\N{POP DIRECTIONAL FORMATTING}"
OPEN, CLOSE = RLM + LRE, PDF + RLM  # what ltr() puts around a text


# ------------------------------------------------------------------------------------------ LTR text


def test_ltr_wraps_in_an_embedding_padded_with_right_to_left_marks():
    assert ltr(r"C:\מחקר\a.db") == f"{OPEN}C:\\מחקר\\a.db{CLOSE}"
    assert ltr(5) == f"{OPEN}5{CLOSE}"
    assert not set(ltr(r"C:\מחקר\a.db")) & set(ISOLATES)  # Segoe UI has no glyph for them: see test_glyphs.py


def test_ltr_drops_the_controls_of_the_text_that_could_leave_the_run_open_or_close_it_early():
    hostile = f"a{LRE}b\N{RIGHT-TO-LEFT OVERRIDE}c{PDF}d\N{LEFT-TO-RIGHT ISOLATE}e\N{POP DIRECTIONAL ISOLATE}"
    assert ltr(hostile) == f"{OPEN}abcde{CLOSE}"
    assert ltr(f"{RLM}א{RLM}") == f"{OPEN}{RLM}א{RLM}{CLOSE}"  # a mark is harmless and stays


def test_folders_wrap_the_same_way_as_the_widgets():
    """folders.py cannot import widgets (Qt-free) and repeats the wrapper: the two must stay the same."""
    for text in (r"C:\מחקר\a.db", 5, "-3", "", f"a{LRE}b{PDF}"):
        assert folders._ltr(text) == ltr(text)


def test_a_number_after_the_run_stays_on_the_side_it_would_have_after_an_isolate(qapp):
    """Measured: after a bare embedding the number lands on the wrong side (the neutrals between them join the
    run); the padding mark keeps it where it belongs. Right to left, the path comes first (rightmost)."""
    rtl = Qt.LayoutDirection.RightToLeft
    text = f"{ltr('report.xlsx')} 12 קבצים"
    assert drawn_order(text, ["report.xlsx", "12", "קבצים"], rtl) == ["קבצים", "12", "report.xlsx"]
    text = f"קבצים: 33, ב-{ltr('D:/a/b')}, 44 נוספים"
    assert drawn_order(text, ["קבצים", "33", "D:/a/b", "44", "נוספים"], rtl) == [
        "נוספים", "44", "D:/a/b", "33", "קבצים",
    ]  # fmt: skip


def test_path_text_wraps_the_path_and_puts_a_left_to_right_mark_after_every_backslash():
    assert widgets.path_text("D:\\מחקר\\ישן\\דוח.docx") == ltr("D:\\\u200eמחקר\\\u200eישן\\\u200eדוח.docx")
    assert widgets.path_text("\\\\srv\\share") == ltr("\\\u200e\\\u200esrv\\\u200eshare")
    assert widgets.path_text("no backslash") == ltr("no backslash") and widgets.path_text("") == ltr("")
    path = "D:\\מחקר\\ישן"
    assert widgets.path_text(path).replace("\u200e", "")[2:-2] == path  # nothing else is added or lost


def drawn_order(text: str, parts: list[str], direction: Qt.LayoutDirection) -> list[str]:
    """The parts of `text` from left to right as Qt lays it out in a place of the given direction (measured inside
    each part: the cursor positions at the edges of a run are ambiguous)."""
    layout = QTextLayout(text, QFont("Segoe UI", 10))
    option = QTextOption()
    option.setTextDirection(direction)
    layout.setTextOption(option)
    layout.beginLayout()
    line = layout.createLine()
    line.setLineWidth(5000)
    layout.endLayout()
    centres, start = [], 0
    for part in parts:
        start = text.index(part, start)
        xs = [line.cursorToX(k)[0] for k in range(start + 1, start + len(part))]
        centres.append(((min(xs) + max(xs)) / 2, part))
        start += len(part)
    return [part for _, part in sorted(centres)]


@pytest.mark.parametrize("direction", [Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft])
@pytest.mark.parametrize(
    "path, parts",
    [
        ("D:\\פרויקטים\\מערכת מדידה\\04\\תכולת עבודה.docx", ["D:", "פרויקטים", "מערכת מדידה", "04", "תכולת עבודה"]),
        ("D:\\Projects\\Alpha\\פרוטוקול ניסוי.docx", ["D:", "Projects", "Alpha", "פרוטוקול ניסוי"]),
        ("\\\\srv\\שיתוף\\צוות א\\טיוטות", ["srv", "שיתוף", "צוות א", "טיוטות"]),
        ("D:\\Projects\\Alpha\\report.docx", ["D:", "Projects", "Alpha", "report"]),
    ],
)
def test_a_path_is_drawn_from_the_drive_to_the_file_in_a_list_and_in_a_tooltip(qapp, direction, path, parts):
    """The documents list is left to right and a tooltip is right to left: the path reads the same in both."""
    assert drawn_order(widgets.path_text(path), parts, direction) == parts


def test_ltr_label_keeps_the_value_unchanged(qtbot):
    path = r"C:\Users\yarde\Manager-ist\מחקר # % & ; = +"
    label = LtrLabel(path)
    qtbot.addWidget(label)
    assert label.text() == path and not any(c in label.text() for c in ISOLATES + OPEN + CLOSE)
    assert label.toolTip() == path
    assert label.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert label.alignment() & Qt.AlignmentFlag.AlignRight and label.alignment() & Qt.AlignmentFlag.AlignAbsolute
    label.setText("אחר")
    assert label.text() == "אחר" and label.toolTip() == "אחר"


def test_ltr_label_shortens_in_the_middle_and_never_widens_its_layout(qtbot):
    path = r"C:\Users\yarde\Manager-ist\a very long workspace folder name\workspace.db"
    label = LtrLabel(path)
    qtbot.addWidget(label)
    label.resize(200, 24)
    label.show()
    assert label.sizePolicy().horizontalPolicy() == label.sizePolicy().Policy.Ignored
    shown = QLabel.text(label)  # the text Qt really draws
    assert "…" in shown and shown.startswith("C:") and shown.endswith(".db")
    assert label.text() == path  # the value itself is untouched
    label.resize(900, 24)
    assert QLabel.text(label) == path


def test_ltr_label_draws_a_value_literally_and_clear_empties_it(qtbot):
    label = LtrLabel("a<b>bold</b>&c")
    qtbot.addWidget(label)
    assert label.textFormat() == Qt.TextFormat.PlainText and QLabel.text(label) == "a<b>bold</b>&c"
    label.clear()
    assert label.text() == "" and QLabel.text(label) == "" and label.toolTip() == ""


def test_ltr_line_edit_is_left_to_right_and_returns_exactly_what_was_typed(qtbot, type_text):
    edit = LtrLineEdit(r"C:\x")
    qtbot.addWidget(edit)
    assert edit.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert edit.alignment() & Qt.AlignmentFlag.AlignLeft
    edit.clear()
    type_text(edit, r"D:\מחקר 1\db")
    assert edit.text() == r"D:\מחקר 1\db"


# ------------------------------------------------------------------------------------------ date field


def date_edit(field: NullableDateEdit) -> QDateEdit:
    return field.findChild(QDateEdit)


def test_date_field_starts_empty(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    assert field.date_iso() is None
    assert date_edit(field).text() == "ללא תאריך"


def test_date_field_shows_dd_mm_yyyy_left_to_right(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    field.set_date_iso("2026-12-09")
    assert field.date_iso() == "2026-12-09"
    assert date_edit(field).text() == "09/12/2026"
    assert date_edit(field).layoutDirection() == Qt.LayoutDirection.LeftToRight


def test_date_field_accepts_other_readable_forms_and_rejects_the_rest(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    for value, expected in (
        ("09/12/2026", "2026-12-09"), ("2026-12-09T10:30:00", "2026-12-09"), ("1.2.2027", "2027-02-01"),
        ("31/02/2026", None), ("abc", None), ("", None), (None, None), ("0099-12-31", None), ("0100-01-01", None),
        ("1850-01-01", "1850-01-01"), ("9999-12-31", "9999-12-31"),
    ):  # fmt: skip
        field.set_date_iso("2026-12-09")
        field.set_date_iso(value)
        assert field.date_iso() == expected, value


def test_date_field_boundaries(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    for value in ("0100-01-02", "1899-12-30", "2200-12-31", "9999-12-31", "2024-02-29"):  # any date a sheet may hold
        field.set_date_iso(value)
        assert field.date_iso() == value


def test_date_field_emits_changed_once_per_change(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    seen = []
    field.changed.connect(lambda: seen.append(field.date_iso()))
    field.set_date_iso("2026-12-09")
    field.set_date_iso("2026-12-09")  # same value: nothing changed
    field.set_date_iso("2026-12-10")
    field.set_date_iso(None)
    assert seen == ["2026-12-09", "2026-12-10", None]


def test_date_field_clear_button(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    field.show()
    field.set_date_iso("2026-12-09")
    seen = []
    field.changed.connect(lambda: seen.append(1))
    qtbot.mouseClick(field.findChild(QToolButton), Qt.MouseButton.LeftButton)
    assert field.date_iso() is None and seen == [1]
    assert field.findChild(QToolButton).toolTip() == "ניקוי התאריך"


def test_date_field_keyboard_starts_from_today_and_accepts_typed_digits(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    field.show()
    edit = date_edit(field)
    edit.setFocus()
    QTest.keyClick(edit, Qt.Key.Key_Up)  # from "empty" the first step gives today, not January 1900
    assert field.date_iso() == date.today().isoformat()
    field.set_date_iso(None)
    QTest.keyClicks(edit, "31122026")
    assert field.date_iso() == "2026-12-31"
    assert edit.text() == "31/12/2026"


def test_date_field_ignores_the_wheel_unless_it_has_the_focus(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    field.show()
    field.set_date_iso("2026-12-09")
    edit = date_edit(field)
    wheel_up = lambda: QApplication.sendEvent(  # noqa: E731
        edit, QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
                          Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    )  # fmt: skip
    wheel_up()  # scrolling a form over the field
    assert field.date_iso() == "2026-12-09"
    edit.setFocus()
    qtbot.waitUntil(edit.hasFocus)
    edit.setSelectedSection(QDateEdit.Section.DaySection)
    wheel_up()
    assert field.date_iso() == "2026-12-10"


def test_date_field_calendar_is_sunday_first_right_to_left(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    calendar = date_edit(field).calendarWidget()
    assert calendar.firstDayOfWeek() == Qt.DayOfWeek.Sunday
    assert calendar.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert calendar.verticalHeaderFormat() == QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader


def test_date_field_picking_in_the_calendar_sets_the_date(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    seen = []
    field.changed.connect(lambda: seen.append(field.date_iso()))
    date_edit(field).calendarWidget().setSelectedDate(QDate(2026, 12, 25))
    assert field.date_iso() == "2026-12-25" and seen == ["2026-12-25"]


def open_calendar(edit: QDateEdit) -> QWidget:
    QTest.mouseClick(edit, Qt.MouseButton.LeftButton, pos=QPoint(edit.width() - 8, edit.height() // 2))
    popup = QApplication.activePopupWidget()
    assert popup is not None
    return popup


def test_empty_date_field_opens_its_calendar_on_this_month(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    field.show()
    popup = open_calendar(date_edit(field))
    calendar = date_edit(field).calendarWidget()
    today = date.today()
    assert (calendar.yearShown(), calendar.monthShown()) == (today.year, today.month)
    popup.close()


def test_filled_date_field_opens_its_calendar_on_its_date(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    field.show()
    field.set_date_iso("2025-03-09")
    popup = open_calendar(date_edit(field))
    calendar = date_edit(field).calendarWidget()
    assert (calendar.yearShown(), calendar.monthShown(), calendar.selectedDate()) == (2025, 3, QDate(2025, 3, 9))
    popup.close()


def test_disabled_date_field_disables_its_clear_button(qtbot):
    field = NullableDateEdit()
    qtbot.addWidget(field)
    field.show()
    field.setEnabled(False)
    assert not field.findChild(QToolButton).isEnabled() and not date_edit(field).isEnabled()


# ------------------------------------------------------------------------------------------ search box


def test_search_box_debounces_typing(qtbot, monkeypatch, type_text):
    monkeypatch.setattr(SearchBox, "DELAY_MS", 60)
    box = SearchBox()
    qtbot.addWidget(box)
    seen = []
    box.text_changed.connect(seen.append)
    type_text(box, "מחקר")
    assert seen == []  # nothing yet: still within the delay
    qtbot.waitUntil(lambda: bool(seen), timeout=2000)
    qtbot.wait(200)
    assert seen == ["מחקר"]  # one signal for the whole word


def test_search_box_default_delay_is_250ms(qtbot):
    box = SearchBox()
    qtbot.addWidget(box)
    assert box.DELAY_MS == 250 and box._timer.interval() == 250


def test_search_box_enter_emits_at_once(qtbot):
    box = SearchBox()
    qtbot.addWidget(box)
    seen = []
    box.text_changed.connect(seen.append)
    box.setText("ניסוי")
    QTest.keyClick(box, Qt.Key.Key_Return)
    assert seen == ["ניסוי"]
    qtbot.wait(400)
    assert seen == ["ניסוי"]  # the pending timer was cancelled


def test_search_box_clearing_emits_at_once(qtbot):
    box = SearchBox()
    qtbot.addWidget(box)
    box.show()
    box.setText("ניסוי")
    seen = []
    box.text_changed.connect(seen.append)
    qtbot.mouseClick(box.findChild(QToolButton), Qt.MouseButton.LeftButton)  # the clear button
    assert box.text() == "" and seen == [""]


def test_search_box_passes_hebrew_text_unchanged(qtbot, monkeypatch):
    monkeypatch.setattr(SearchBox, "DELAY_MS", 30)
    box = SearchBox()
    qtbot.addWidget(box)
    text = "שָׁלוֹם מחקר ארוך"  # niqqud and a final letter: normalising is the filter's job, not the box's
    with qtbot.waitSignal(box.text_changed, timeout=2000) as blocker:
        box.setText(text)
    assert blocker.args == [text]


def test_search_box_has_icon_placeholder_and_clear_button(qtbot, latin_leftovers):
    box = SearchBox()
    qtbot.addWidget(box)
    assert box.placeholderText() == "חיפוש..." and box.isClearButtonEnabled()
    assert any(not action.icon().isNull() for action in box.actions())
    assert SearchBox(placeholder="חיפוש משימות...").placeholderText() == "חיפוש משימות..."
    assert latin_leftovers(box) == []


# ------------------------------------------------------------------------------------------ message boxes


def button_named(box, text: str):
    return next(b for b in box.buttons() if b.text() == text)


def test_say_is_plain_text_rtl_and_returns_none(modal):
    seen = {}

    def inspect(box):
        seen.update(
            text=box.text(), title=box.windowTitle(), format=box.textFormat(), direction=box.layoutDirection(),
            buttons=[b.text() for b in box.buttons()],
        )  # fmt: skip
        button_named(box, "אישור").click()

    modal(inspect)
    assert real_say(None, "<b>שלום</b> & C:\\x") is None
    assert seen["text"] == "<b>שלום</b> & C:\\x" and seen["format"] == Qt.TextFormat.PlainText
    assert seen["title"] == "מנהל-יסט" and seen["buttons"] == ["אישור"]
    assert seen["direction"] == Qt.LayoutDirection.RightToLeft


def test_say_uses_the_given_title_and_closes_on_escape(modal):
    titles = []
    modal(lambda box: (titles.append(box.windowTitle()), QTest.keyClick(box, Qt.Key.Key_Escape)))
    real_say(None, "טקסט", title="כותרת")
    assert titles == ["כותרת"]


def test_ask_answers_yes_or_no_with_custom_buttons(modal):
    labels = []

    def yes(box):
        labels.append([b.text() for b in box.buttons()])
        button_named(box, "מחיקה").click()

    modal(yes)
    assert real_ask(None, "למחוק?", yes="מחיקה", no="ביטול") is True
    assert labels == [["מחיקה", "ביטול"]]
    modal(lambda box: button_named(box, "ביטול").click())
    assert real_ask(None, "למחוק?", yes="מחיקה", no="ביטול") is False


def test_ask_defaults_to_the_safe_answer(modal):
    modal(lambda box: QTest.keyClick(box, Qt.Key.Key_Return))
    assert real_ask(None, "להמשיך?") is False  # Enter = No unless default_yes
    modal(lambda box: QTest.keyClick(box, Qt.Key.Key_Return))
    assert real_ask(None, "להמשיך?", default_yes=True) is True


def test_ask_default_button_texts_are_hebrew(modal):
    texts = []
    modal(lambda box: (texts.extend(b.text() for b in box.buttons()), button_named(box, "לא").click()))
    assert real_ask(None, "להמשיך?") is False
    assert texts == ["כן", "לא"]


def test_ask_escape_and_closing_mean_no(modal):
    modal(lambda box: QTest.keyClick(box, Qt.Key.Key_Escape))
    assert real_ask(None, "להמשיך?", default_yes=True) is False
    modal(lambda box: box.close())
    assert real_ask(None, "להמשיך?", default_yes=True) is False


def test_choose_returns_the_index_of_the_pressed_button(modal):
    seen = []
    modal(lambda box: (seen.append([b.text() for b in box.buttons() if b.isVisibleTo(box)]), button_named(box, "ב").click()))
    assert real_choose(None, "מה לעשות?", ["א", "ב", "ג"]) == 1
    assert seen == [["א", "ב", "ג"]]  # in the given order; the hidden escape button is not shown


def test_choose_enter_picks_the_default_and_escape_gives_none(modal):
    modal(lambda box: QTest.keyClick(box, Qt.Key.Key_Return))
    assert real_choose(None, "מה לעשות?", ["א", "ב", "ג"]) == 0
    modal(lambda box: QTest.keyClick(box, Qt.Key.Key_Return))
    assert real_choose(None, "מה לעשות?", ["א", "ב", "ג"], default=2) == 2
    modal(lambda box: QTest.keyClick(box, Qt.Key.Key_Escape))
    assert real_choose(None, "מה לעשות?", ["א", "ב", "ג"]) is None
    modal(lambda box: box.close())
    assert real_choose(None, "מה לעשות?", ["א", "ב"]) is None


def ok_button(box):
    return box.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)


def test_ask_text_returns_the_text_without_the_outer_spaces(modal):
    seen = {}

    def answer(box):
        ok = ok_button(box)
        seen.update(
            title=box.windowTitle(), label=box.labelText(), ok=ok.text(), cancel=box.findChild(QDialogButtonBox)
            .button(QDialogButtonBox.StandardButton.Cancel).text(), flags=box.windowFlags(), empty_enabled=ok.isEnabled(),
        )
        box.setTextValue("  דנה  כהן ")
        seen["typed_enabled"] = ok.isEnabled()
        ok.click()

    modal(answer)
    assert real_ask_text(None, "אדם חדש", "שם האדם:") == "דנה  כהן"
    assert (seen["title"], seen["label"], seen["ok"], seen["cancel"]) == ("אדם חדש", "שם האדם:", "אישור", "ביטול")
    assert seen["flags"] & Qt.WindowType.WindowMinMaxButtonsHint  # every window can be minimised and maximised
    assert seen["empty_enabled"] is False and seen["typed_enabled"] is True  # OK needs some text


def test_ask_text_does_not_accept_blank_text(modal):
    def blank(box):
        box.setTextValue("   ")
        assert not ok_button(box).isEnabled()
        QTest.keyClick(box, Qt.Key.Key_Return)  # Enter must not accept it either
        assert box.isVisible()
        box.reject()

    modal(blank)
    assert real_ask_text(None, "אדם חדש", "שם האדם:") is None


def test_ask_text_cancel_and_escape_give_none(modal):
    def typed_then(close):
        def act(box):
            box.setTextValue("דנה")
            close(box)

        return act

    modal(typed_then(lambda box: box.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()))
    assert real_ask_text(None, "אדם חדש", "שם האדם:") is None
    modal(typed_then(lambda box: QTest.keyClick(box, Qt.Key.Key_Escape)))
    assert real_ask_text(None, "אדם חדש", "שם האדם:") is None
    modal(typed_then(lambda box: box.close()))
    assert real_ask_text(None, "אדם חדש", "שם האדם:") is None


def test_ask_text_starts_with_the_text_it_was_given(modal):
    seen = {}

    def answer(box):
        seen.update(text=box.textValue(), enabled=ok_button(box).isEnabled())
        ok_button(box).click()

    modal(answer)
    assert real_ask_text(None, "שם התיקייה", "שם:", "דוגמאות") == "דוגמאות"
    assert seen == {"text": "דוגמאות", "enabled": True}  # a name offered to change can be accepted as it is


def combo_of(box):
    return box.findChild(QComboBox)


def test_pick_one_returns_the_index_of_the_chosen_item(modal):
    seen = {}

    def answer(box):
        ok = ok_button(box)
        seen.update(
            title=box.windowTitle(), label=box.labelText(), ok=ok.text(), cancel=box.findChild(QDialogButtonBox)
            .button(QDialogButtonBox.StandardButton.Cancel).text(), flags=box.windowFlags(),
            items=[combo_of(box).itemText(i) for i in range(combo_of(box).count())],
            first=combo_of(box).currentIndex(), editable=combo_of(box).isEditable(),
        )
        combo_of(box).setCurrentIndex(2)
        ok.click()

    modal(answer)
    assert real_pick_one(None, "מחיקת סטטוס", "לאיזה סטטוס להעביר?", ["א", "ב", "ג"], ok="מחיקה והעברה") == 2
    assert (seen["title"], seen["label"], seen["ok"], seen["cancel"]) == (
        "מחיקת סטטוס", "לאיזה סטטוס להעביר?", "מחיקה והעברה", "ביטול"
    )
    assert seen["items"] == ["א", "ב", "ג"] and seen["first"] == 0 and seen["editable"] is False
    assert seen["flags"] & Qt.WindowType.WindowMinMaxButtonsHint  # every window can be minimised and maximised


def test_pick_one_enter_takes_the_first_item_and_cancel_escape_and_closing_give_none(modal):
    modal(lambda box: QTest.keyClick(box, Qt.Key.Key_Return))
    assert real_pick_one(None, "כותרת", "שאלה", ["א", "ב"]) == 0
    modal(lambda box: (combo_of(box).setCurrentIndex(1), ok_button(box).click()))
    assert real_pick_one(None, "כותרת", "שאלה", ["א", "ב"]) == 1
    modal(lambda box: box.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click())
    assert real_pick_one(None, "כותרת", "שאלה", ["א", "ב"]) is None
    modal(lambda box: QTest.keyClick(box, Qt.Key.Key_Escape))
    assert real_pick_one(None, "כותרת", "שאלה", ["א", "ב"]) is None
    modal(lambda box: box.close())
    assert real_pick_one(None, "כותרת", "שאלה", ["א", "ב"]) is None


def test_error_shows_details_only_when_given(modal):
    seen = []

    def inspect(box):
        details = [b.text() for b in box.buttons() if "פרטים" in b.text()]
        seen.append((box.text(), box.detailedText(), box.windowTitle(), details, box.icon()))
        QTest.keyClick(box, Qt.Key.Key_Escape)

    modal(inspect)
    real_error(None, "השמירה נכשלה", details="Traceback ...\nsqlite3.OperationalError")
    modal(inspect)
    real_error(None, "השמירה נכשלה")
    (text, detailed, title, button, icon), (_, no_detail, _, no_button, _) = seen
    assert text == "השמירה נכשלה" and detailed.startswith("Traceback") and title == "שגיאה"
    assert button == ["הצג פרטים…"]  # Hebrew text from the gap translator
    assert no_detail == "" and no_button == []
    assert icon.name == "Critical"


def test_a_long_message_shows_its_first_lines_and_keeps_the_rest_behind_details(modal):
    seen = []

    def inspect(box):
        seen.append((box.text(), box.detailedText()))
        QTest.keyClick(box, Qt.Key.Key_Escape)

    lines = [f"שורה {i}" for i in range(widgets.MAX_LINES + 30)]
    modal(inspect)
    real_error(None, "\n".join(lines), details="פרטים טכניים")
    modal(inspect)
    real_say(None, "\n".join(lines[: widgets.MAX_LINES]))  # exactly the limit: shown whole
    (shown, detailed), (whole, no_detail) = seen
    assert shown.splitlines()[: widgets.MAX_LINES] == lines[: widgets.MAX_LINES] and shown.endswith("...")
    assert detailed == "\n".join(lines) + "\n\nפרטים טכניים"  # nothing is lost
    assert whole == "\n".join(lines[: widgets.MAX_LINES]) and no_detail == ""


# ------------------------------------------------------------------------------------------ file pickers


class FakeFileDialog:
    """Replaces QFileDialog: records the calls and answers what the test configured."""

    calls: list = []
    answer = ""

    @classmethod
    def getExistingDirectory(cls, parent, title, start):
        cls.calls.append(("folder", title, start))
        return cls.answer

    @classmethod
    def getOpenFileName(cls, parent, title, start, name_filter):
        cls.calls.append(("open", title, start, name_filter))
        return cls.answer, ""

    @classmethod
    def getOpenFileNames(cls, parent, title, start, name_filter):
        cls.calls.append(("open-many", title, start, name_filter))
        return cls.answer, ""

    @classmethod
    def getSaveFileName(cls, parent, title, start, name_filter):
        cls.calls.append(("save", title, start, name_filter))
        return cls.answer, ""


def fake_dialog(monkeypatch, answer: str):
    FakeFileDialog.calls = []
    FakeFileDialog.answer = answer
    monkeypatch.setattr(widgets, "QFileDialog", FakeFileDialog)
    return FakeFileDialog.calls


def test_pick_folder_starts_in_a_safe_local_folder(monkeypatch, tmp_path):
    calls = fake_dialog(monkeypatch, str(tmp_path).replace("\\", "/"))
    assert real_pick_folder(None, "בחירת תיקייה", start=str(tmp_path)) == str(tmp_path)  # Qt gives "/", we give "\"
    assert calls == [("folder", "בחירת תיקייה", str(tmp_path))]
    calls.clear()
    real_pick_folder(None, "בחירת תיקייה")
    assert calls[0][2] == str(Path.home())  # never "" (that would be Qt's remembered folder)
    calls.clear()
    real_pick_folder(None, "בחירת תיקייה", start=r"\\server\share\folder")  # network: not a safe start
    assert calls[0][2] == str(Path.home())


def test_pick_folder_cancelled_gives_none(monkeypatch):
    fake_dialog(monkeypatch, "")
    assert real_pick_folder(None, "בחירה") is None


def test_pick_open_file_returns_a_normal_windows_path(monkeypatch, tmp_path):
    calls = fake_dialog(monkeypatch, str(tmp_path / "דוח.xlsx").replace("\\", "/"))
    assert real_pick_open_file(None, "פתיחה", "Excel (*.xlsx)", start=str(tmp_path)) == str(tmp_path / "דוח.xlsx")
    assert calls == [("open", "פתיחה", str(tmp_path), "Excel (*.xlsx)")]
    fake_dialog(monkeypatch, "")
    assert real_pick_open_file(None, "פתיחה", "Excel (*.xlsx)") is None


def test_pick_open_files_returns_normal_windows_paths_and_starts_in_a_safe_folder(monkeypatch, tmp_path):
    chosen = [str(tmp_path / "א.docx").replace("\\", "/"), str(tmp_path / "ב.xlsx").replace("\\", "/")]
    calls = fake_dialog(monkeypatch, chosen)
    assert real_pick_open_files(None, "בחירה", "הכול (*.*)", start=str(tmp_path)) == [
        str(tmp_path / "א.docx"), str(tmp_path / "ב.xlsx")]  # fmt: skip
    assert calls == [("open-many", "בחירה", str(tmp_path), "הכול (*.*)")]
    real_pick_open_files(None, "בחירה", "הכול (*.*)", start=r"\\server\share\folder")  # network: not a safe start
    assert calls[1][2] == str(Path.home())
    fake_dialog(monkeypatch, [])
    assert real_pick_open_files(None, "בחירה", "הכול (*.*)") == []  # cancelled


def test_pick_save_file_proposes_the_name_and_adds_the_extension(monkeypatch, tmp_path):
    typed = str(tmp_path / "דוח משימות").replace("\\", "/")
    calls = fake_dialog(monkeypatch, typed)
    assert real_pick_save_file(None, "שמירה", "Excel (*.xlsx)", "משימות.xlsx", start=str(tmp_path)) == typed.replace(
        "/", "\\"
    ) + ".xlsx"
    assert calls == [("save", "שמירה", os.path.join(str(tmp_path), "משימות.xlsx"), "Excel (*.xlsx)")]
    fake_dialog(monkeypatch, str(tmp_path / "x.xlsx"))
    assert real_pick_save_file(None, "שמירה", "Excel (*.xlsx)", "a.xlsx") == str(tmp_path / "x.xlsx")  # not doubled
    fake_dialog(monkeypatch, str(tmp_path / "X.XLSX"))
    assert real_pick_save_file(None, "שמירה", "Excel (*.xlsx)", "a.xlsx") == str(tmp_path / "X.XLSX")  # any case
    fake_dialog(monkeypatch, str(tmp_path / "דוח 10.12"))  # ".12" is no extension: the file must still be an xlsx
    assert real_pick_save_file(None, "שמירה", "Excel (*.xlsx)", "a.xlsx") == str(tmp_path / "דוח 10.12.xlsx")
    fake_dialog(monkeypatch, str(tmp_path / "x.csv"))  # the contents are xlsx whatever the name says
    assert real_pick_save_file(None, "שמירה", "Excel (*.xlsx)", "a.xlsx") == str(tmp_path / "x.csv.xlsx")
    fake_dialog(monkeypatch, str(tmp_path / "x.xlsm"))
    assert real_pick_save_file(None, "שמירה", "Excel (*.xlsx *.xlsm)", "a.xlsx") == str(tmp_path / "x.xlsm")
    fake_dialog(monkeypatch, "")
    assert real_pick_save_file(None, "שמירה", "Excel (*.xlsx)", "a.xlsx") is None


# ------------------------------------------------------------------------------------------ worker


def wait_for(qtbot, results: list, count: int = 1) -> None:
    qtbot.waitUntil(lambda: len(results) >= count, timeout=5000)


def test_worker_runs_off_the_gui_thread_and_delivers_on_it(qtbot):
    where, results = {}, []

    def work(a, b):
        where["worker"] = threading.current_thread()
        where["worker_qt"] = QThread.currentThread()
        return a + b

    def done(value):
        where["done"] = threading.current_thread()
        where["done_qt"] = QThread.currentThread()
        results.append(value)

    widgets.run_in_worker(work, 2, 3, on_done=done, on_error=results.append)
    wait_for(qtbot, results)
    assert results == [5]
    assert where["worker"] is not threading.main_thread()
    assert where["done"] is threading.main_thread()
    assert where["done_qt"] == QApplication.instance().thread() != where["worker_qt"]


def test_worker_error_goes_to_on_error_on_the_gui_thread(qtbot):
    results, errors, threads = [], [], []
    problem = ValueError("בעיה")

    def fail():
        raise problem

    widgets.run_in_worker(
        fail, on_done=results.append, on_error=lambda e: (threads.append(threading.current_thread()), errors.append(e))
    )
    wait_for(qtbot, errors)
    assert errors == [problem] and results == [] and threads == [threading.main_thread()]


def test_worker_result_none_and_falsy_values_are_delivered(qtbot):
    results = []
    for value in (None, 0, "", []):
        widgets.run_in_worker(lambda v=value: v, on_done=results.append, on_error=lambda e: results.append(e))
    wait_for(qtbot, results, 4)
    assert sorted(map(repr, results)) == sorted(map(repr, [None, 0, "", []]))


def test_many_jobs_each_reach_their_own_callback(qtbot):
    results = []
    for n in range(20):
        widgets.run_in_worker(
            lambda n=n: (time.sleep(0.002 * (n % 3)), n)[1],
            on_done=lambda value, n=n: results.append((n, value)),
            on_error=results.append,
        )
    wait_for(qtbot, results, 20)
    assert sorted(results) == [(n, n) for n in range(20)]


def test_one_long_lived_mailbox_on_the_gui_thread(qtbot):
    results = []
    widgets.run_in_worker(lambda: 1, on_done=results.append, on_error=results.append)
    box = widgets._mailbox
    wait_for(qtbot, results)
    widgets.run_in_worker(lambda: 2, on_done=results.append, on_error=results.append)
    wait_for(qtbot, results, 2)
    assert widgets._mailbox is box and box.thread() == QApplication.instance().thread()
    assert widgets._mailbox.jobs == {}


def test_result_for_a_destroyed_parent_is_dropped(qtbot):
    release, calls = threading.Event(), []
    parent = QWidget()
    widgets.run_in_worker(
        lambda: release.wait(5), on_done=calls.append, on_error=calls.append, parent=parent
    )
    shiboken6.delete(parent)  # the window is gone before the work finishes
    release.set()
    qtbot.waitUntil(lambda: widgets._mailbox.jobs == {}, timeout=5000)
    qtbot.wait(50)
    assert calls == []


def test_result_for_a_live_parent_is_delivered(qtbot):
    parent, calls = QWidget(), []
    qtbot.addWidget(parent)
    widgets.run_in_worker(lambda: "ok", on_done=calls.append, on_error=calls.append, parent=parent)
    wait_for(qtbot, calls)
    assert calls == ["ok"]


# ------------------------------------------------------------------------------------------ Explorer


def fake_startfile(monkeypatch):
    opened = []
    monkeypatch.setattr(widgets.os, "startfile", opened.append, raising=False)
    return opened


def test_open_folder_opens_an_existing_folder(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    folder = tmp_path / "תיקייה # % & ; = + עם רווח"
    folder.mkdir()
    (folder / "קובץ.txt").write_text("x", encoding="utf-8")
    widgets.open_folder_in_explorer(None, str(folder))
    qtbot.waitUntil(lambda: bool(opened), timeout=5000)
    assert opened == [str(folder)] and dialogs.calls == []


def test_open_folder_does_not_block_the_caller(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    release = threading.Event()
    monkeypatch.setattr(widgets, "_folder_status", lambda path: (release.wait(5), "ok")[1])
    started = time.monotonic()
    widgets.open_folder_in_explorer(None, str(tmp_path))
    assert time.monotonic() - started < 0.5 and opened == []  # returned while the check is still running
    release.set()
    qtbot.waitUntil(lambda: bool(opened), timeout=5000)


def test_open_folder_missing(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error")
    missing = str(tmp_path / "לא קיימת")
    widgets.open_folder_in_explorer(None, missing)
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    text = dialogs.texts("error")[0]
    assert "לא נמצאו" in text and ltr(missing) in text and opened == []


def test_open_folder_given_a_document_opens_the_folder_that_holds_it(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    folder = tmp_path / "מסמכים של המשימה"
    folder.mkdir()
    document = folder / "דוח.docx"
    document.write_text("x", encoding="utf-8")
    widgets.open_folder_in_explorer(None, str(document))
    qtbot.waitUntil(lambda: bool(opened), timeout=5000)
    assert opened == [str(folder)] and dialogs.calls == []  # the document itself is never started


def test_open_folder_of_a_path_that_is_gone_says_so(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error")
    widgets.open_folder_in_explorer(None, str(tmp_path / "נמחק.docx"))
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    assert "לא נמצאו" in dialogs.texts("error")[0] and opened == []


def test_open_folder_denied(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error")
    real_scandir = os.scandir

    def deny(path):
        if str(path) == str(tmp_path):
            raise PermissionError(5, "Access is denied")
        return real_scandir(path)

    monkeypatch.setattr(widgets.os, "scandir", deny)
    widgets.open_folder_in_explorer(None, str(tmp_path))
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    assert "אין הרשאה" in dialogs.texts("error")[0] and ltr(str(tmp_path)) in dialogs.texts("error")[0]
    assert opened == []


def win_error(code: int, name: str = "") -> OSError:
    """What Windows raises for a failed file call whose Win32 code is `code` (error 5 arrives as PermissionError,
    errors 2, 3, 53 and 67 as FileNotFoundError: the class alone says nothing)."""
    cls = {5: PermissionError, 2: FileNotFoundError, 3: FileNotFoundError, 53: FileNotFoundError,
           67: FileNotFoundError}.get(code, OSError)  # fmt: skip
    return cls(0, "Win32 error", name or None, code)


DENIED_TEXT, MISSING_TEXT, UNAVAILABLE_TEXT = "אין הרשאה", "לא נמצאו", "אינם זמינים"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (5, DENIED_TEXT), (65, DENIED_TEXT),  # no permission
        (1326, DENIED_TEXT), (1219, DENIED_TEXT),  # the server wants other credentials
        (2, MISSING_TEXT), (3, MISSING_TEXT), (67, MISSING_TEXT),  # the folder or the share is not there
        (53, UNAVAILABLE_TEXT), (51, UNAVAILABLE_TEXT), (1231, UNAVAILABLE_TEXT),  # the server does not answer
        (64, UNAVAILABLE_TEXT), (121, UNAVAILABLE_TEXT),
    ],
)  # fmt: skip
@pytest.mark.parametrize("failing_call", ["stat", "scandir"])
def test_open_folder_tells_the_causes_apart_by_the_win32_code(
    qtbot, monkeypatch, tmp_path, dialogs, code, expected, failing_call
):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error")
    real = getattr(os, failing_call)

    def fail(path, *args, **kwargs):
        if str(path) == str(tmp_path):
            raise win_error(code, str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(widgets.os, failing_call, fail)
    widgets.open_folder_in_explorer(None, str(tmp_path))
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    text = dialogs.texts("error")[0]
    assert expected in text and ltr(str(tmp_path)) in text and opened == []
    for other in {DENIED_TEXT, MISSING_TEXT, UNAVAILABLE_TEXT} - {expected}:
        assert other not in text  # one cause is named, never two
    assert "details" not in dialogs.calls[0][2]  # these are not technical failures: no raw text


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (PermissionError(13, "Permission denied"), DENIED_TEXT),  # no Win32 code: the class decides
        (FileNotFoundError(2, "No such file"), MISSING_TEXT),
        (NotADirectoryError(20, "Not a directory"), MISSING_TEXT),
    ],
)
def test_open_folder_without_a_win32_code_uses_the_kind_of_the_error(qtbot, monkeypatch, tmp_path, dialogs, error, expected):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error")

    def fail(path, *args, **kwargs):
        raise error

    monkeypatch.setattr(widgets.os, "stat", fail)
    widgets.open_folder_in_explorer(None, str(tmp_path))
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    assert expected in dialogs.texts("error")[0] and opened == []


def test_open_folder_never_crashes_on_a_win32_error_it_does_not_know(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error")
    real_stat = os.stat

    def fail(path, *args, **kwargs):
        if str(path) == str(tmp_path):
            raise win_error(1450)  # a code that is in none of the three kinds
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(widgets.os, "stat", fail)
    widgets.open_folder_in_explorer(None, str(tmp_path))
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    text, kwargs = dialogs.calls[0][1][0], dialogs.calls[0][2]
    assert "לא ניתן לבדוק" in text and ltr(str(tmp_path)) in text and "Win32 error" in kwargs["details"]
    assert opened == []


def test_open_folder_never_crashes_on_a_failure_that_is_no_file_error_at_all(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error")

    def broken(path):
        raise ValueError("embedded null character")

    monkeypatch.setattr(widgets, "_folder_status", broken)
    widgets.open_folder_in_explorer(None, str(tmp_path))
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    assert "לא ניתן לבדוק" in dialogs.texts("error")[0] and "embedded null" in dialogs.calls[0][2]["details"]
    assert opened == []


def test_the_folder_status_of_a_folder_a_document_and_nothing(tmp_path):
    document = tmp_path / "דוח.docx"
    document.write_text("x", encoding="utf-8")
    assert widgets._folder_status(str(tmp_path)) == "ok"
    assert widgets._folder_status(str(document)) == "file"
    assert widgets._folder_status(str(tmp_path / "לא קיימת")) == "missing"


def test_the_failure_kind_names_what_it_does_not_know_by_raising_it():
    for code, kind in ((5, "denied"), (1326, "denied"), (3, "missing"), (67, "missing"), (53, "unavailable")):
        assert widgets._failure_kind(win_error(code)) == kind
    unknown = win_error(1450)
    with pytest.raises(OSError) as raised:
        widgets._failure_kind(unknown)
    assert raised.value is unknown


def test_open_folder_that_does_not_answer_gives_a_still_working_message(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error")
    release = threading.Event()
    monkeypatch.setattr(widgets, "FOLDER_TIMEOUT_MS", 100)
    monkeypatch.setattr(widgets, "_folder_status", lambda path: (release.wait(5), "ok")[1])
    started = time.monotonic()
    widgets.open_folder_in_explorer(None, str(tmp_path))
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=3000)
    assert time.monotonic() - started < 2  # the message comes at the timeout, not when the drive answers
    assert "הפעולה נמשכת" in dialogs.texts("error")[0]
    release.set()  # the drive answers late: the folder is not opened behind the user's back
    qtbot.wait(300)
    assert opened == [] and len(dialogs.calls) == 1


def test_a_late_answer_that_says_why_it_failed_is_still_shown_after_the_still_working_message(
    qtbot, monkeypatch, tmp_path, dialogs
):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error", None, None)
    release = threading.Event()
    monkeypatch.setattr(widgets, "FOLDER_TIMEOUT_MS", 100)
    monkeypatch.setattr(widgets, "_folder_status", lambda path: (release.wait(5), "unavailable")[1])
    widgets.open_folder_in_explorer(None, str(tmp_path))
    qtbot.waitUntil(lambda: len(dialogs.calls) == 1, timeout=3000)
    assert "הפעולה נמשכת" in dialogs.texts("error")[0]
    release.set()  # the dead server finally answers: the user learns that it is the server
    qtbot.waitUntil(lambda: len(dialogs.calls) == 2, timeout=3000)
    assert UNAVAILABLE_TEXT in dialogs.texts("error")[1] and opened == []


def test_open_file_opens_a_document_itself_and_only_shows_the_folder_of_anything_that_starts_a_program(
    qtbot, monkeypatch, tmp_path
):
    opened = fake_startfile(monkeypatch)
    monkeypatch.setattr(widgets, "_folder_status", lambda path: "file")  # the names need not exist on the disk
    document = str(tmp_path / "דוח.docx")
    widgets.open_file(None, document)
    qtbot.waitUntil(lambda: len(opened) == 1, timeout=3000)
    assert opened == [os.path.normpath(document)]
    for number, name in enumerate(["a.exe", "B.URL", "c.exe.", "d.exe ", "e.Py", "f.chm", "g.PIF", "h.msc"], start=2):
        widgets.open_file(None, str(tmp_path / name))
        qtbot.waitUntil(lambda number=number: len(opened) == number, timeout=3000)
        assert opened[-1] == str(tmp_path), name  # the folder is shown, the file is never started


def test_open_folder_startfile_failure_is_reported(qtbot, monkeypatch, tmp_path, dialogs):
    dialogs.expect("error")

    def refuse(path):
        raise OSError("no association")

    monkeypatch.setattr(widgets.os, "startfile", refuse, raising=False)
    widgets.open_folder_in_explorer(None, str(tmp_path))
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    text, kwargs = dialogs.calls[0][1][0], dialogs.calls[0][2]
    assert "לא ניתן לפתוח" in text and "no association" in kwargs["details"]


def test_open_folder_with_a_closed_parent_shows_nothing(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    release = threading.Event()
    monkeypatch.setattr(widgets, "_folder_status", lambda path: (release.wait(5), "ok")[1])
    parent = QWidget()
    widgets.open_folder_in_explorer(parent, str(tmp_path))
    shiboken6.delete(parent)
    release.set()
    qtbot.waitUntil(lambda: widgets._mailbox.jobs == {}, timeout=5000)
    assert opened == [] and dialogs.calls == []


def test_open_file_opens_the_file_itself(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    document = tmp_path / "תבנית דוח.docx"
    document.write_text("x", encoding="utf-8")
    widgets.open_file(None, str(document))
    qtbot.waitUntil(lambda: bool(opened), timeout=5000)
    assert opened == [str(document)] and dialogs.calls == []


def test_open_file_shows_a_folder_in_explorer(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    widgets.open_file(None, str(tmp_path))
    qtbot.waitUntil(lambda: bool(opened), timeout=5000)
    assert opened == [str(tmp_path)]


@pytest.mark.parametrize("name", ["setup.exe", "RUN.BAT", "x.cmd", "x.ps1", "x.vbs", "x.js", "x.lnk", "x.msi"])
def test_open_file_never_starts_a_program_or_a_script(qtbot, monkeypatch, tmp_path, dialogs, name):
    opened = fake_startfile(monkeypatch)
    program = tmp_path / name
    program.write_text("x", encoding="utf-8")
    widgets.open_file(None, str(program))
    qtbot.waitUntil(lambda: bool(opened), timeout=5000)
    assert opened == [str(tmp_path)]  # its folder is shown, it is not started


def test_open_file_that_is_gone_says_so(qtbot, monkeypatch, tmp_path, dialogs):
    opened = fake_startfile(monkeypatch)
    dialogs.expect("error")
    widgets.open_file(None, str(tmp_path / "נמחק.docx"))
    qtbot.waitUntil(lambda: bool(dialogs.calls), timeout=5000)
    assert "לא נמצאו" in dialogs.texts("error")[0] and opened == []
