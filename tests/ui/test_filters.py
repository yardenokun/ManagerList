"""FilterPanel: choices, the task-name box, two-way binding with ctx.filters, subtopics, years, date range, reset,
collapse, layout."""

from __future__ import annotations

import re
from datetime import date
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QComboBox, QDateEdit, QLabel, QToolButton, QVBoxLayout, QWidget

from manager_ist.logic import Filters
from manager_ist.ui.filters import ALL, ARCHIVED, ID_FIELDS, MONTHS, FilterPanel
from manager_ist.ui.widgets import SearchBox

TODAY = date(2026, 12, 10)
TITLE_LABEL = "שם משימה"
LABELS = [
    "אחראי משימה", "אחראי או משתתף", "נותן המשימה", "מזין המשימה", "סוג משימה", "נושא", "תת־נושא", TITLE_LABEL,
    "סטטוס", "עדיפות", "חודש", "שנה", "מתאריך", "עד תאריך",
]  # fmt: skip  (the captions of the cells in the order they are shown: the name box sits between subtopic and status)
REMOVED_LABELS = ("ענף", "מחלקה", "קבוצה")


@pytest.fixture
def data(ctx):
    """A small synthetic organisation with three tasks, and the clock set to TODAY."""
    r = ctx.repo
    d = SimpleNamespace()
    d.dana, d.yossi = r.add_person("דנה כהן"), r.add_person("יוסי לוי")
    d.michal = r.add_person("מיכל אברהם")
    r.set_person_archived(d.michal, True)
    d.proteins, d.cultures = r.add_item("subject", "חלבונים"), r.add_item("subject", "תרביות")
    d.expression, d.purification = r.add_subtopic(d.proteins, "ביטוי"), r.add_subtopic(d.proteins, "טיהור")
    d.culture_expression = r.add_subtopic(d.cultures, "ביטוי")
    d.retired = r.add_subtopic(d.proteins, "ישן")
    r.set_subtopic_archived(d.retired, True)
    common = {"responsible_id": d.dana, "subject_id": d.proteins}
    d.t2025 = r.save_task({"title": "משימה ראשונה", "current_due": "2025-03-05", **common}, [], [])
    d.t2026 = r.save_task({"title": "בְּדִיקַת תַּאִים", "current_due": "2026-12-20", **common}, [], [])
    d.t2027 = r.save_task(
        {"title": "משימה אחרונה", "current_due": "2027-01-10", "responsible_id": d.yossi}, [], []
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


def texts(combo: QComboBox) -> list[str]:
    return [combo.itemText(i) for i in range(combo.count())]


def pick(panel: FilterPanel, field: str, value) -> None:
    """Choose a value in a combo box like the user does (the same signals as a click in the drop-down)."""
    combo = panel.combos[field]
    combo.setCurrentIndex(combo.findData(value) if value is not None else 0)


def type_title(panel: FilterPanel, qtbot, text: str) -> None:
    """Put `text` in the name box and press Enter, which applies it at once (without waiting for the pause)."""
    panel.title_edit.setText(text)
    qtbot.keyClick(panel.title_edit, Qt.Key.Key_Return)


def ids_shown(ctx) -> list[int]:
    return sorted(row.id for row in ctx.filtered())


def clear_button(date_field) -> QToolButton:
    return date_field.findChildren(QToolButton, options=Qt.FindChildOption.FindDirectChildrenOnly)[0]


def count_changes(ctx) -> list[int]:
    seen: list[int] = []
    ctx.filters.changed.connect(lambda: seen.append(1))
    return seen


def captions_of(cells) -> list[str]:
    return [cell.findChild(QLabel).text() for cell in cells]


# ------------------------------------------------------------------------------------------------ content


def test_labels_and_fields_are_the_spec_ones_in_order(panel):
    assert [field for field, _label, _source in ID_FIELDS] == [
        "responsible_id", "involved_id", "issuer_id", "enterer_id", "type_id", "subject_id", "subtopic_id",
        "status_id", "priority_id",
    ]  # fmt: skip
    assert [label for _field, label, _source in ID_FIELDS] == [*LABELS[:7], *LABELS[8:10]]
    assert list(panel.combos) == [field for field, _l, _s in ID_FIELDS] + ["month", "year"]
    assert captions_of(panel._cells) == LABELS
    captions = {label.text() for label in panel.findChildren(QLabel) if label.objectName() == "muted"}
    assert captions == set(LABELS)


def test_the_panel_no_longer_offers_branch_department_or_group(panel):
    assert not {"branch_id", "department_id", "group_id"} & set(panel.combos)
    assert len(panel.combos) == 11 and len(panel._cells) == 14  # nine lists, month and year; plus the name box, the dates
    shown = [label.text() for label in panel.findChildren(QLabel)]
    for combo in panel.combos.values():
        shown += [combo.accessibleName(), *texts(combo)]
    for removed in REMOVED_LABELS:
        assert [text for text in shown if removed in text] == [], removed


def test_every_combo_starts_with_all_and_shows_it(panel):
    for field, combo in panel.combos.items():
        assert combo.itemText(0) == ALL == "הכל", field
        assert combo.currentIndex() == 0 and combo.currentData() is None, field
    assert panel.date_from.date_iso() is None and panel.date_to.date_iso() is None
    assert panel.title_edit.text() == ""


def test_lookup_choices_mark_archived_items_and_list_active_ones_first(panel, data):
    assert ARCHIVED == " (בארכיון)"
    for field in ("responsible_id", "involved_id", "issuer_id", "enterer_id"):  # people: active and archived ones, archived marked
        assert texts(panel.combos[field]) == ["הכל", "דנה כהן", "יוסי לוי", "מיכל אברהם" + ARCHIVED]
    assert panel.combos["responsible_id"].findData(data.michal) > 0
    assert "בתהליך" in texts(panel.combos["status_id"]) and "מיידי" in texts(panel.combos["priority_id"])
    assert "ניהול ניסויים" in texts(panel.combos["type_id"])


def test_months_and_years(panel):
    assert texts(panel.combos["month"]) == [ALL, *MONTHS]
    assert len(MONTHS) == 12 and MONTHS[0] == "ינואר" and MONTHS[11] == "דצמבר"
    # the due years of the tasks, and this year
    assert texts(panel.combos["year"]) == [ALL, "2025", "2026", "2027"]


def test_years_without_tasks_offer_only_the_current_year(qtbot, ctx):
    ctx.set_today(TODAY)
    panel = FilterPanel(ctx)
    qtbot.addWidget(panel)
    assert texts(panel.combos["year"]) == [ALL, "2026"]
    assert panel.combos["involved_id"].count() == 1  # a fresh workspace has no people: only "הכל"


def test_month_year_and_range_say_they_filter_by_the_current_due_date(panel):
    for widget in (panel.combos["month"], panel.combos["year"], panel.date_from, panel.date_to):
        tip = widget.toolTip() or widget.parentWidget().toolTip()
        assert 'מועד יעד (תג"ב)' in tip


def test_no_latin_letters_in_the_panel(panel):
    shown = [label.text() for label in panel.findChildren(QLabel)]
    shown += [panel.toggle_button.text(), panel.reset_button.text()]
    shown += [panel.title_edit.placeholderText(), panel.title_edit.accessibleName()]
    shown += [panel.title_edit.parentWidget().toolTip()]
    for combo in panel.combos.values():
        shown += texts(combo) + [combo.accessibleName()]
    assert not [t for t in shown if re.search("[A-Za-z]", t)]


def test_tab_visits_the_buttons_then_the_fields_in_order_with_the_name_box_before_the_status(panel):
    chain, widget = [], panel.toggle_button
    while widget not in chain:
        chain.append(widget)
        widget = widget.nextInFocusChain()
    fields = (panel.toggle_button, panel.reset_button, panel.title_edit, *panel.combos.values())
    focusable = [w for w in chain if w in fields]
    c = panel.combos
    assert focusable == [
        panel.toggle_button, panel.reset_button,
        c["responsible_id"], c["involved_id"], c["issuer_id"], c["enterer_id"], c["type_id"], c["subject_id"],
        c["subtopic_id"],
        panel.title_edit,
        c["status_id"], c["priority_id"], c["month"], c["year"],
    ]  # fmt: skip
    assert panel.date_from.accessibleName() == "מתאריך" and panel.date_to.accessibleName() == "עד תאריך"


def test_the_only_text_box_of_the_panel_is_the_task_name(panel):
    """The free-text search belongs to the header of the main window, not to this panel."""
    assert panel.findChildren(SearchBox) == [panel.title_edit]
    assert isinstance(panel.title_edit, SearchBox)
    assert panel.title_edit.accessibleName() == TITLE_LABEL == "שם משימה"
    assert panel.title_edit.parentWidget().toolTip()  # the cell explains what the box does


@pytest.mark.parametrize("width", [868, 1134, 1650])
def test_the_name_box_sits_between_the_subtopic_and_the_status_in_reading_order(panel, qtbot, width):
    panel.resize(width, 400)
    qtbot.wait(20)
    # reading order of an RTL grid: rows from the top, each row from the right
    shown = sorted(panel._cells, key=lambda cell: (cell.geometry().y(), -cell.geometry().x()))
    captions = captions_of(shown)
    assert captions == LABELS
    at = captions.index(TITLE_LABEL)
    assert captions[at - 1 : at + 2] == ["תת־נושא", TITLE_LABEL, "סטטוס"]
    assert panel.title_edit.width() >= 90


# ------------------------------------------------------------------------------------------------ writing to the state


def test_every_combo_writes_its_filter_and_nothing_else(panel, ctx, data):
    choices = {
        "responsible_id": data.dana, "involved_id": data.yossi, "issuer_id": data.yossi, "enterer_id": data.michal,
        "subject_id": data.proteins, "subtopic_id": data.expression, "month": 12, "year": 2026,
    }  # fmt: skip
    for field, value in choices.items():
        pick(panel, field, value)
        assert getattr(ctx.filters.value, field) == value, field
    for field in ("type_id", "status_id", "priority_id"):
        combo = panel.combos[field]
        combo.setCurrentIndex(1)
        assert getattr(ctx.filters.value, field) == combo.currentData() is not None, field
    expected = Filters(
        **choices, **{f: panel.combos[f].currentData() for f in ("type_id", "status_id", "priority_id")}
    )
    assert ctx.filters.value == expected
    assert ctx.filters.value.active_count() == 10  # nine lists; year and month count as one


def test_choosing_all_again_removes_the_filter(panel, ctx, data):
    pick(panel, "involved_id", data.dana)
    pick(panel, "involved_id", None)
    assert ctx.filters.value == Filters()


def test_keyboard_changes_a_combo(panel, ctx, qtbot, data):
    combo = panel.combos["involved_id"]
    combo.setFocus()
    qtbot.keyClick(combo, Qt.Key.Key_Down)
    assert ctx.filters.value.involved_id == data.dana
    qtbot.keyClick(combo, Qt.Key.Key_Down)
    assert ctx.filters.value.involved_id == data.yossi
    qtbot.keyClick(combo, Qt.Key.Key_Home)
    assert ctx.filters.value.involved_id is None


def test_one_user_change_is_one_state_change_and_a_state_change_writes_nothing_back(panel, ctx, qtbot, data):
    seen = count_changes(ctx)
    pick(panel, "involved_id", data.dana)
    assert len(seen) == 1
    ctx.filters.set(involved_id=data.yossi, year=2026)  # from elsewhere: the panel only shows it
    assert len(seen) == 2
    ctx.filters.reset()
    assert len(seen) == 3
    pick(panel, "subject_id", data.proteins)
    assert len(seen) == 4
    type_title(panel, qtbot, "משימה")
    assert len(seen) == 5
    ctx.filters.reset()  # the name box is emptied by the state; it writes nothing back
    assert panel.title_edit.text() == "" and len(seen) == 6
    qtbot.wait(2 * panel.title_edit.DELAY_MS)
    assert len(seen) == 6 and ctx.filters.value == Filters()


# ------------------------------------------------------------------------------------------------ the task-name box


def test_typing_in_the_name_box_filters_the_tasks_after_the_pause(panel, ctx, data, qtbot, type_text):
    type_text(panel.title_edit, "בדיקת")
    assert panel.title_edit.text() == "בדיקת"
    assert ctx.filters.value.title == ""  # not yet: the box waits for a pause in the typing
    qtbot.waitUntil(lambda: ctx.filters.value.title == "בדיקת", timeout=3000)
    assert ids_shown(ctx) == [data.t2026]
    assert ctx.filters.value == Filters(title="בדיקת")  # nothing else was touched


def test_the_text_changed_signal_of_the_name_box_writes_the_title_filter(panel, ctx, data):
    panel.title_edit.text_changed.emit("אחרונה")
    assert ctx.filters.value == Filters(title="אחרונה")
    assert ids_shown(ctx) == [data.t2027]
    assert panel.title_edit.text() == "אחרונה"  # the box shows the state


def test_the_name_filter_takes_parts_of_the_name_in_any_order_ignoring_niqqud_and_final_letters(
    panel, ctx, data, qtbot
):
    both = [data.t2025, data.t2027]
    cases = [
        ("משימה", both),
        ("משימה אחרונה", [data.t2027]),
        ("אחרונה משימה", [data.t2027]),  # every word must be in the name, in any order
        ("בדיקת", [data.t2026]),
        ("תאי", [data.t2026]),  # a part of a word
        ("בדיקת  תאימ", [data.t2026]),  # extra blanks and a final letter in another form
        ("אאאאאא", []),
        ("", [data.t2025, data.t2026, data.t2027]),
    ]
    for text, expected in cases:
        type_title(panel, qtbot, text)
        assert ids_shown(ctx) == sorted(expected), text


def test_the_name_filter_looks_at_the_task_name_only(panel, ctx, data, qtbot):
    hidden = ctx.repo.save_task({"title": "משימה אחרת", "description": "מילה נסתרת"}, [], [])
    type_title(panel, qtbot, "נסתרת")
    assert ids_shown(ctx) == []  # the word is in the description, not in a name
    type_title(panel, qtbot, "")
    ctx.filters.set(text="נסתרת")  # the search box of the header looks everywhere
    assert ids_shown(ctx) == [hidden]


def test_the_name_filter_combines_with_the_lists(panel, ctx, data, qtbot):
    type_title(panel, qtbot, "משימה")
    assert ids_shown(ctx) == [data.t2025, data.t2027]
    pick(panel, "involved_id", data.yossi)
    assert ids_shown(ctx) == [data.t2027]
    pick(panel, "involved_id", data.dana)
    assert ids_shown(ctx) == [data.t2025]
    assert panel.title_edit.text() == "משימה"  # choosing from a list leaves the typed text alone


def test_clearing_the_name_box_removes_the_filter_at_once(panel, ctx, data, qtbot):
    type_title(panel, qtbot, "בדיקת")
    assert ids_shown(ctx) == [data.t2026]
    panel.title_edit.clear()  # what the clear button of the box does; no pause is needed
    assert ctx.filters.value == Filters()
    assert ids_shown(ctx) == [data.t2025, data.t2026, data.t2027]


def test_a_title_set_from_elsewhere_is_shown_and_a_reset_empties_the_box(panel, ctx, data, qtbot):
    ctx.filters.set(title="משימה")
    assert panel.title_edit.text() == "משימה"
    qtbot.wait(2 * panel.title_edit.DELAY_MS)
    assert ctx.filters.value == Filters(title="משימה")  # the box does not change it again
    ctx.filters.reset()
    assert panel.title_edit.text() == ""
    type_title(panel, qtbot, "בדיקת")
    qtbot.mouseClick(panel.reset_button, Qt.MouseButton.LeftButton)  # the reset button of the panel
    assert ctx.filters.value == Filters() and panel.title_edit.text() == ""
    qtbot.wait(2 * panel.title_edit.DELAY_MS)
    assert ctx.filters.value == Filters() and panel.title_edit.text() == ""


def test_a_reset_right_after_typing_removes_the_name_that_was_still_waiting(panel, ctx, data, qtbot, type_text):
    type_text(panel.title_edit, "בדיקת")
    assert ctx.filters.value.title == ""  # still inside the pause: the state does not know the name yet
    qtbot.mouseClick(panel.reset_button, Qt.MouseButton.LeftButton)
    assert panel.title_edit.text() == "" and ctx.filters.value == Filters()
    qtbot.wait(2 * panel.title_edit.DELAY_MS)
    assert panel.title_edit.text() == "" and ctx.filters.value == Filters()  # the late timer sends nothing


def test_a_change_from_elsewhere_inside_the_pause_does_not_erase_what_is_being_typed(panel, ctx, data, qtbot, type_text):
    type_text(panel.title_edit, "בדיקת")
    ctx.refresh()  # the data changed (or midnight passed) while the user was typing
    pick(panel, "involved_id", data.dana)
    assert panel.title_edit.text() == "בדיקת"
    qtbot.waitUntil(lambda: ctx.filters.value.title == "בדיקת", timeout=3000)
    assert ctx.filters.value == Filters(title="בדיקת", involved_id=data.dana)


def test_a_panel_built_while_filters_are_set_leaves_them_alone(panel, ctx, data, qtbot):
    ctx.filters.set(month=5, year=2026, involved_id=data.dana, title="משימה", date_from="2026-01-01")
    state = ctx.filters.value
    seen = []
    ctx.filters.changed.connect(lambda: seen.append(1))
    second = FilterPanel(ctx)  # the main window builds its pages again when the theme changes
    qtbot.addWidget(second)
    assert ctx.filters.value == state and seen == []
    assert second.combos["month"].currentData() == 5 and second.title_edit.text() == "משימה"
    assert second.date_from.date_iso() == "2026-01-01"


def test_the_name_filter_survives_a_refresh_of_the_data(panel, ctx, data, qtbot):
    type_title(panel, qtbot, "בדיקת")
    ctx.repo.add_person("אבי כהן")
    ctx.refresh()
    assert panel.title_edit.text() == "בדיקת" and ctx.filters.value.title == "בדיקת"
    assert ids_shown(ctx) == [data.t2026]


def test_the_name_counts_as_a_filter_in_the_header_texts(panel, ctx, data, qtbot):
    assert panel.reset_button.text() == "איפוס מסננים" and panel.toggle_button.text() == "מסננים"
    type_title(panel, qtbot, "בדיקת")
    assert ctx.filters.value.active_count() == 1
    assert panel.reset_button.text() == "איפוס מסננים (1)"
    pick(panel, "involved_id", data.dana)
    assert ctx.filters.value.active_count() == 2
    assert panel.reset_button.text() == "איפוס מסננים (2)"
    qtbot.mouseClick(panel.toggle_button, Qt.MouseButton.LeftButton)  # collapse: the count moves to the toggle
    assert panel.toggle_button.text() == "מסננים פעילים: 2"
    panel.title_edit.clear()
    assert panel.toggle_button.text() == "מסננים פעילים: 1" and panel.reset_button.text() == "איפוס מסננים (1)"
    ctx.filters.set(involved_id=None, title="   ")  # a name of blanks only is no filter
    assert ctx.filters.value.active_count() == 0
    assert panel.reset_button.text() == "איפוס מסננים" and panel.toggle_button.text() == "מסננים"
    assert ids_shown(ctx) == [data.t2025, data.t2026, data.t2027]


# ------------------------------------------------------------------------------------------------ showing the state


def test_a_change_from_elsewhere_updates_the_widgets(panel, ctx, data):
    ctx.filters.set(
        involved_id=data.yossi,
        responsible_id=data.michal,
        month=3,
        year=2025,
        date_from="2025-01-01",
        date_to="2025-06-30",
        title="משימה",
    )
    assert panel.combos["involved_id"].currentText() == "יוסי לוי"
    assert panel.combos["responsible_id"].currentText() == "מיכל אברהם" + ARCHIVED
    assert panel.combos["month"].currentText() == MONTHS[2] and panel.combos["year"].currentText() == "2025"
    assert panel.date_from.date_iso() == "2025-01-01" and panel.date_to.date_iso() == "2025-06-30"
    assert panel.title_edit.text() == "משימה"


def test_reset_from_elsewhere_clears_every_widget(panel, ctx, data):
    ctx.filters.set(
        involved_id=data.dana,
        subject_id=data.proteins,
        subtopic_id=data.purification,
        month=5,
        year=2026,
        date_from="2026-01-01",
        title="תאים",
    )
    assert panel.title_edit.text() == "תאים"
    ctx.filters.reset()
    assert all(combo.currentIndex() == 0 for combo in panel.combos.values())
    assert panel.date_from.date_iso() is None
    assert panel.title_edit.text() == ""
    assert panel.reset_button.text() == "איפוס מסננים"


def test_the_enterer_filter_keeps_only_the_tasks_that_person_entered(panel, ctx, data):
    ctx.repo.save_task({**ctx.repo.get_task(data.t2026), "enterer_id": data.yossi}, [], [])
    ctx.refresh()
    assert ids_shown(ctx) == sorted([data.t2025, data.t2026, data.t2027])
    pick(panel, "enterer_id", data.yossi)
    assert ids_shown(ctx) == [data.t2026]
    assert panel.reset_button.text() == "איפוס מסננים (1)"
    pick(panel, "issuer_id", data.yossi)  # nobody gave a task: the two person filters are different fields
    assert ids_shown(ctx) == []
    ctx.filters.reset()
    assert panel.combos["enterer_id"].currentData() is None and len(ids_shown(ctx)) == 3


def involved_data(ctx, data) -> SimpleNamespace:
    """Dana is responsible for two tasks and yossi for the third; yossi also takes part in the first two, michal in
    the third only."""
    r = ctx.repo
    data.avi = r.add_person("אבי כהן")
    for task_id, people in ((data.t2025, [data.yossi]), (data.t2026, [data.yossi]), (data.t2027, [data.avi])):
        task = r.get_task(task_id)
        r.save_task(task, people, task["steps"])
    ctx.refresh()
    return data


def test_the_involved_filter_keeps_the_tasks_a_person_is_responsible_for_or_takes_part_in(panel, ctx, data):
    involved_data(ctx, data)
    pick(panel, "involved_id", data.dana)  # responsible for two, takes part in none
    assert ids_shown(ctx) == sorted([data.t2025, data.t2026])
    pick(panel, "involved_id", data.yossi)  # responsible for one, takes part in two (one of them his own)
    assert ids_shown(ctx) == sorted([data.t2025, data.t2026, data.t2027])
    pick(panel, "involved_id", data.avi)  # only takes part
    assert ids_shown(ctx) == [data.t2027]
    ctx.filters.set(involved_id=None)
    assert ids_shown(ctx) == sorted([data.t2025, data.t2026, data.t2027])


def test_the_involved_filter_is_not_the_responsible_filter(panel, ctx, data):
    involved_data(ctx, data)
    pick(panel, "responsible_id", data.yossi)
    assert ids_shown(ctx) == [data.t2027]  # the responsible filter ignores the participants
    pick(panel, "involved_id", data.dana)  # and both together are an "and"
    assert ids_shown(ctx) == []
    assert ctx.filters.value == Filters(responsible_id=data.yossi, involved_id=data.dana)


def test_the_involved_filter_counts_and_the_reset_button_clears_it(panel, ctx, data, qtbot):
    involved_data(ctx, data)
    pick(panel, "involved_id", data.yossi)
    assert ctx.filters.value.active_count() == 1 and panel.reset_button.text() == "איפוס מסננים (1)"
    qtbot.mouseClick(panel.reset_button, Qt.MouseButton.LeftButton)
    assert ctx.filters.value == Filters() and panel.combos["involved_id"].currentIndex() == 0
    assert len(ids_shown(ctx)) == 3


def test_the_involved_filter_follows_a_change_of_the_participants(panel, ctx, data):
    pick(panel, "involved_id", data.yossi)
    assert ids_shown(ctx) == [data.t2027]  # his own task only: nobody has him as a participant yet
    involved_data(ctx, data)
    assert ids_shown(ctx) == sorted([data.t2025, data.t2026, data.t2027])


def test_the_involved_filter_is_explained(panel):
    cell = panel.combos["involved_id"].parentWidget()
    assert "משתתף" in cell.toolTip()
    assert panel.combos["involved_id"].accessibleName() == "אחראי או משתתף"


def test_the_search_text_counts_as_a_filter_but_changes_no_widget(panel, ctx, data):
    pick(panel, "involved_id", data.dana)
    ctx.filters.set(text="תאימ")
    assert panel.reset_button.text() == "איפוס מסננים (2)"
    assert panel.combos["involved_id"].currentData() == data.dana
    assert panel.title_edit.text() == ""  # the header search is another filter than the name box
    assert [ctx.filters.value.text, ctx.filters.value.involved_id] == ["תאימ", data.dana]
    # the text finds the niqqud title through the final letter; the combos and the text combine
    assert [r.id for r in ctx.filtered()] == [data.t2026]
    ctx.filters.set(text="")
    assert panel.reset_button.text() == "איפוס מסננים (1)"


def test_the_panel_never_touches_the_donut_grouping(panel, ctx, data, qtbot):
    before = dict(ctx.workspace.prefs)
    pick(panel, "involved_id", data.dana)
    type_title(panel, qtbot, "משימה")
    ctx.filters.reset()
    assert ctx.workspace.prefs == before


# ------------------------------------------------------------------------------------------------ subtopics


def test_subtopics_are_those_of_the_chosen_subject(panel, ctx, data):
    pick(panel, "subject_id", data.proteins)
    assert texts(panel.combos["subtopic_id"]) == [ALL, "ביטוי", "טיהור", "ישן" + ARCHIVED]
    pick(panel, "subject_id", data.cultures)
    assert texts(panel.combos["subtopic_id"]) == [ALL, "ביטוי"]
    assert panel.combos["subtopic_id"].findData(data.culture_expression) > 0
    assert panel.combos["subtopic_id"].findData(data.expression) < 0


def test_without_a_subject_all_subtopics_are_offered_with_their_subject(panel, ctx, data):
    assert texts(panel.combos["subtopic_id"]) == [
        ALL,
        "ביטוי (חלבונים)",
        "טיהור (חלבונים)",
        "ביטוי (תרביות)",
        "ישן (חלבונים)" + ARCHIVED,
    ]
    ctx.filters.set(subtopic_id=data.culture_expression)  # e.g. set by a click on a chart slice
    assert panel.combos["subtopic_id"].currentText() == "ביטוי (תרביות)"
    pick(panel, "subtopic_id", data.purification)
    assert ctx.filters.value.subtopic_id == data.purification and ctx.filters.value.subject_id is None


def test_changing_the_subject_drops_a_subtopic_of_another_subject_in_one_step(panel, ctx, data):
    pick(panel, "subject_id", data.proteins)
    pick(panel, "subtopic_id", data.expression)
    seen = count_changes(ctx)
    pick(panel, "subject_id", data.cultures)
    assert len(seen) == 1
    assert ctx.filters.value.subject_id == data.cultures and ctx.filters.value.subtopic_id is None
    assert panel.combos["subtopic_id"].currentIndex() == 0


def test_a_subtopic_of_the_new_subject_is_kept(panel, ctx, data):
    ctx.filters.set(subtopic_id=data.expression)
    pick(panel, "subject_id", data.proteins)
    assert ctx.filters.value.subtopic_id == data.expression
    assert panel.combos["subtopic_id"].currentData() == data.expression
    pick(panel, "subject_id", None)  # no subject: the subtopic stays, the list is the full one again
    assert ctx.filters.value.subtopic_id == data.expression
    assert panel.combos["subtopic_id"].currentText() == "ביטוי (חלבונים)"


# ------------------------------------------------------------------------------------------------ date range


def test_date_range_writes_the_state_and_shows_it(panel, ctx):
    panel.date_from.findChild(QDateEdit).setDate(QDate(2026, 12, 1))
    assert ctx.filters.value.date_from == "2026-12-01" and ctx.filters.value.date_to is None
    panel.date_to.findChild(QDateEdit).setDate(QDate(2026, 12, 31))
    assert (ctx.filters.value.date_from, ctx.filters.value.date_to) == ("2026-12-01", "2026-12-31")
    assert [r.title for r in ctx.filtered()] == ["בְּדִיקַת תַּאִים"]
    clear_button(panel.date_from).click()
    assert ctx.filters.value.date_from is None and panel.date_from.date_iso() is None


def test_an_inverted_range_is_kept_as_typed_and_the_user_is_told(panel, ctx):
    """Nothing is moved: a range typed key by key is inverted for a moment, so the panel only warns."""
    panel.show()
    ctx.filters.set(date_from="2026-12-10", date_to="2026-12-20")
    assert panel.range_warning.isHidden()
    panel.date_to.findChild(QDateEdit).setDate(QDate(2026, 12, 1))  # earlier than "from"
    assert (ctx.filters.value.date_from, ctx.filters.value.date_to) == ("2026-12-10", "2026-12-01")
    assert not panel.range_warning.isHidden() and "מוקדם" in panel.range_warning.text()
    assert ctx.filtered() == []
    panel.date_from.findChild(QDateEdit).setDate(QDate(2026, 11, 30))  # a valid range again
    assert (ctx.filters.value.date_from, ctx.filters.value.date_to) == ("2026-11-30", "2026-12-01")
    assert panel.range_warning.isHidden()


def test_a_single_day_range_and_an_open_range_are_allowed(panel, ctx):
    ctx.filters.set(date_from="2026-12-20", date_to="2026-12-20")
    assert [r.id for r in ctx.filtered()] != []
    clear_button(panel.date_to).click()
    assert ctx.filters.value.date_to is None and ctx.filters.value.date_from == "2026-12-20"


# ------------------------------------------------------------------------------------------------ reset and collapse


def test_reset_button_shows_the_number_of_active_filters_and_resets(panel, ctx, data, qtbot):
    assert panel.reset_button.text() == "איפוס מסננים"
    pick(panel, "involved_id", data.dana)
    assert panel.reset_button.text() == "איפוס מסננים (1)"
    pick(panel, "month", 12)
    pick(panel, "year", 2026)
    panel.date_from.set_date_iso("2026-01-01")
    pick(panel, "status_id", panel.combos["status_id"].itemData(1))
    # month + year are one filter, the date range another
    assert panel.reset_button.text() == "איפוס מסננים (4)"
    type_title(panel, qtbot, "בדיקת")  # the name is one more
    assert panel.reset_button.text() == "איפוס מסננים (5)"
    qtbot.mouseClick(panel.reset_button, Qt.MouseButton.LeftButton)
    assert ctx.filters.value == Filters()
    assert panel.reset_button.text() == "איפוס מסננים"
    assert all(combo.currentIndex() == 0 for combo in panel.combos.values())
    assert panel.title_edit.text() == ""


def test_enter_on_the_focused_reset_button_resets(panel, ctx, data, qtbot):
    pick(panel, "involved_id", data.dana)
    panel.reset_button.setFocus()
    qtbot.keyClick(panel.reset_button, Qt.Key.Key_Return)
    assert ctx.filters.value == Filters()


def test_collapse_hides_the_fields_and_shows_the_active_count_in_the_toggle(panel, ctx, data, qtbot):
    assert not panel.body.isHidden() and panel.toggle_button.text() == "מסננים"
    pick(panel, "involved_id", data.dana)
    pick(panel, "month", 3)
    assert panel.toggle_button.text() == "מסננים"  # the count is shown while collapsed
    qtbot.mouseClick(panel.toggle_button, Qt.MouseButton.LeftButton)
    assert panel.body.isHidden() and not panel.body.isVisible()
    assert panel.toggle_button.text() == "מסננים פעילים: 2"
    assert panel.reset_button.isVisible()
    ctx.filters.set(issuer_id=data.yossi)
    assert panel.toggle_button.text() == "מסננים פעילים: 3"
    ctx.filters.reset()
    assert panel.toggle_button.text() == "מסננים"  # nothing active: no count
    qtbot.mouseClick(panel.toggle_button, Qt.MouseButton.LeftButton)
    assert panel.body.isVisible()


def test_collapsed_panel_keeps_working_and_the_toggle_works_with_enter(panel, ctx, data, qtbot):
    pick(panel, "involved_id", data.dana)
    panel.toggle_button.setFocus()
    qtbot.keyClick(panel.toggle_button, Qt.Key.Key_Return)
    assert panel.body.isHidden() and ctx.filters.value.involved_id == data.dana
    ctx.filters.set(involved_id=data.yossi, title="אחרונה")
    qtbot.keyClick(panel.toggle_button, Qt.Key.Key_Return)
    assert panel.combos["involved_id"].currentText() == "יוסי לוי"  # updated while it was collapsed
    assert panel.title_edit.text() == "אחרונה"


# ------------------------------------------------------------------------------------------------ data changes


def test_new_items_appear_and_the_selected_value_stays(panel, ctx, data):
    pick(panel, "involved_id", data.yossi)
    gamma = ctx.repo.add_person("גמא כהן")
    ctx.refresh()
    assert "גמא כהן" in texts(panel.combos["involved_id"])
    assert panel.combos["involved_id"].currentData() == data.yossi
    assert ctx.filters.value.involved_id == data.yossi
    ctx.repo.add_person("אבי כהן")
    ctx.refresh()
    assert "אבי כהן" in texts(panel.combos["responsible_id"]) and gamma


def test_a_selected_item_that_gets_archived_stays_selected_and_marked(panel, ctx, data):
    pick(panel, "involved_id", data.dana)
    ctx.repo.set_person_archived(data.dana, True)
    ctx.refresh()
    assert panel.combos["involved_id"].currentText() == "דנה כהן" + ARCHIVED
    assert ctx.filters.value.involved_id == data.dana


def test_renamed_item_shows_its_new_name_with_the_selection_kept(panel, ctx, data):
    pick(panel, "subject_id", data.proteins)
    pick(panel, "subtopic_id", data.purification)
    ctx.repo.update_subtopic(data.purification, "טיהור חלבונים")
    ctx.repo.update_item("subject", data.proteins, name="חלבונים וגנים")
    ctx.refresh()
    assert panel.combos["subtopic_id"].currentText() == "טיהור חלבונים"
    assert panel.combos["subject_id"].currentText() == "חלבונים וגנים"
    assert ctx.filters.value.subtopic_id == data.purification


def test_a_selected_year_nobody_is_due_in_any_more_is_dropped(panel, ctx, data):
    pick(panel, "year", 2027)
    pick(panel, "month", 1)
    task = ctx.repo.get_task(data.t2027)
    task["current_due"] = "2026-01-10"
    ctx.repo.save_task(task, task["participants"], task["steps"])
    ctx.refresh()
    assert texts(panel.combos["year"]) == [ALL, "2025", "2026"]
    assert ctx.filters.value.year is None and panel.combos["year"].currentIndex() == 0
    assert ctx.filters.value.month == 1 and panel.combos["month"].currentData() == 1  # the other values stay


def test_a_new_year_appears_after_a_task_is_added(panel, ctx, data):
    ctx.repo.save_task({"title": "משימה רחוקה", "current_due": "2029-06-01"}, [], [])
    ctx.refresh()
    assert texts(panel.combos["year"]) == [ALL, "2025", "2026", "2027", "2029"]


def test_a_hidden_panel_reads_the_choices_when_it_is_shown_not_at_every_change(panel, ctx, data):
    panel.hide()
    ctx.repo.add_person("גמא כהן")
    ctx.refresh()
    assert panel._stale and "גמא כהן" not in texts(panel.combos["involved_id"])  # nobody sees it: nothing is read
    panel.show()
    assert not panel._stale and "גמא כהן" in texts(panel.combos["involved_id"])
    ctx.repo.add_person("דלתא כהן")
    ctx.refresh()
    assert "דלתא כהן" in texts(panel.combos["involved_id"])  # a panel in view reads at once again


def test_a_panel_that_was_never_shown_is_up_to_date_when_it_is_shown_later(ctx, data, qtbot):
    hidden = FilterPanel(ctx)
    qtbot.addWidget(hidden)
    ctx.repo.add_person("גמא כהן")
    ctx.refresh()
    assert "גמא כהן" not in texts(hidden.combos["involved_id"])
    hidden.show()
    assert "גמא כהן" in texts(hidden.combos["involved_id"])
    hidden.hide()
    ctx.repo.add_person("דלתא כהן")
    hidden._reload()  # called directly (as the tests and the constructor do), it always reads
    assert "דלתא כהן" in texts(hidden.combos["involved_id"]) and not hidden._stale


# ------------------------------------------------------------------------------------------------ layout


def grid_rows(panel: FilterPanel) -> list[int]:
    return sorted({cell.geometry().y() for cell in panel._cells})


@pytest.mark.parametrize(("width", "rows"), [(868, 3), (1134, 2), (1650, 2)])
def test_layout_has_two_or_three_rows_and_nothing_is_clipped(panel, qtbot, width, rows):
    panel.resize(width, 400)
    qtbot.wait(20)
    assert len(grid_rows(panel)) == rows
    body = panel.body.rect()
    for cell in panel._cells:
        assert body.contains(cell.geometry()), cell.findChild(QLabel).text()
    for field, combo in panel.combos.items():
        assert combo.width() >= 90, field  # wide enough to read "הכל" and a name
    for a in panel._cells:
        for b in panel._cells:
            assert a is b or not a.geometry().intersects(b.geometry())
    for edit in (panel.date_from, panel.date_to):
        assert edit.width() >= 120  # dd/MM/yyyy and the clear button


def test_inside_a_page_the_panel_is_only_as_tall_as_its_rows(qtbot, ctx, data):
    page = QWidget()
    column = QVBoxLayout(page)
    panel = FilterPanel(ctx)
    column.addWidget(panel)
    column.addWidget(QLabel("תוכן העמוד"), 1)  # the rest of the page takes the free height
    qtbot.addWidget(page)
    page.resize(900, 700)
    page.show()
    qtbot.waitExposed(page)
    qtbot.wait(20)
    three_rows = panel.height()
    assert three_rows < 350
    page.resize(1700, 700)
    qtbot.wait(20)
    assert panel.height() < three_rows - 40  # two rows are lower than three
    panel.toggle_button.click()
    qtbot.wait(20)
    assert panel.height() < 80  # collapsed: only the header row


def test_layout_follows_the_width_when_resized_back_and_forth(panel, qtbot):
    heights = []
    for width in (1650, 868, 1650):
        panel.resize(width, 400)
        qtbot.wait(20)
        heights.append(len(grid_rows(panel)))
    assert heights == [2, 3, 2]
