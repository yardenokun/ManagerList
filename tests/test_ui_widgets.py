"""Behaviour of the shared UI building blocks (tables, forms, pickers, scaffold)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QLineEdit

from researchmanager.errors import ValidationError
from researchmanager.ui import dialogs
from researchmanager.ui.widgets.entity_table import Column, EntityTable, EntityView, build_menu
from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.page_scaffold import PageScaffold, master_detail
from researchmanager.ui.widgets.pickers import ChoiceCombo, NullableDateEdit
from researchmanager.ui.widgets.search_box import SearchBox
from researchmanager.ui.widgets.swatches import PALETTE, WORK_ICONS, ColorSwatchPicker, IconPicker

COLUMNS = [
    Column("name", "שם", stretch=True),
    Column("owner", "אחראי"),
    Column("due", "יעד", kind="date"),
    Column("pct", "התקדמות", kind="percent"),
    Column("effort", "מאמץ", kind="number"),
]

ROWS = [
    {"id": 11, "name": "משימה 10", "owner": "דנה כהן", "due": "2026-03-05", "pct": 40, "effort": 8},
    {"id": 12, "name": "משימה 2", "owner": "אבי לוי", "due": None, "pct": 100, "effort": 1.5},
    {"id": 13, "name": "אבטחת איכות", "owner": "רונית שָׁלוֹם", "due": "2026-01-20", "pct": None, "effort": None},
    {"id": 14, "name": "מלך הסרטים", "owner": "נועה", "due": "2027-02-01", "pct": 0, "effort": 30},
]


@pytest.fixture
def table(rtl_app, qtbot):
    tbl = EntityTable(COLUMNS, accessible_name="טבלת בדיקה")
    qtbot.addWidget(tbl)
    tbl.set_rows(ROWS)
    return tbl


@pytest.fixture(autouse=True)
def _never_block_on_a_modal_box(monkeypatch):
    """Closing a dirty form at test teardown would open a real modal "discard changes?" box and hang the run."""
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)


def order(tbl: EntityTable) -> list[int]:
    return tbl.ids()


def test_default_display_and_ids(table):
    assert table.total_count() == 4 and table.visible_count() == 4
    row = table.row_of(12)
    assert table.item(row, 0).text() == "משימה 2"
    assert table.item(row, 2).text() == ""  # missing date shows empty, not "None"
    assert table.item(row, 3).text() == "100%"
    assert table.item(row, 4).text() == "1.50"
    assert table.item(table.row_of(11), 2).text() == "05/03/2026"
    assert table.row_data(13)["owner"].startswith("רונית")


def test_supplied_order_is_kept_until_the_user_sorts(table, rtl_app, qtbot):
    assert order(table) == [11, 12, 13, 14]  # service order, no implicit sort
    assert table.horizontalHeader().sortIndicatorSection() == -1
    table.set_rows(list(reversed(ROWS)))
    assert order(table) == [14, 13, 12, 11]
    sorted_table = EntityTable(COLUMNS, default_sort=("name", Qt.SortOrder.AscendingOrder))
    qtbot.addWidget(sorted_table)
    sorted_table.set_rows(ROWS)
    names = [sorted_table.item(r, 0).text() for r in range(4)]
    assert names == ["אבטחת איכות", "מלך הסרטים", "משימה 2", "משימה 10"]


def test_hebrew_numeric_sort_and_missing_last(table):
    table.sortItems(0, Qt.SortOrder.AscendingOrder)
    names = [table.item(r, 0).text() for r in range(table.rowCount())]
    assert names.index("משימה 2") < names.index("משימה 10")  # numeric aware, not "10" < "2"
    table.sortItems(2, Qt.SortOrder.AscendingOrder)
    assert order(table)[-1] == 12  # the row without a date sorts last ascending
    table.sortItems(3, Qt.SortOrder.AscendingOrder)
    assert order(table)[:3] == [14, 11, 12] and order(table)[-1] == 13
    table.sortItems(4, Qt.SortOrder.AscendingOrder)
    assert order(table)[:3] == [12, 11, 14]  # 1.5 < 8 < 30 numerically


def test_selection_follows_the_id_through_sorting_and_refresh(table):
    assert table.select_id(14)
    table.sortItems(1, Qt.SortOrder.DescendingOrder)
    assert table.current_id() == 14
    table.set_rows([*ROWS[:2], {**ROWS[3], "name": "מלך הסרטים (עודכן)"}])  # row 13 removed, 14 renamed
    assert table.current_id() == 14
    assert table.item(table.row_of(14), 0).text() == "מלך הסרטים (עודכן)"
    assert table.horizontalHeader().sortIndicatorSection() == 1  # sort kept across refresh
    table.set_rows([ROWS[0]])
    assert table.current_id() is None  # selected row vanished: no stale selection


def test_filter_ignores_niqqud_and_final_letters(table):
    assert table.apply_filter("שלום") == 1 and table.ids() == [13]  # stored with niqqud
    assert table.apply_filter("מלכ") == 1 and table.ids() == [14]  # final letter folded (ך == כ)
    assert table.apply_filter("משימה 10") == 2  # substring match: "10" is also inside "100%"
    assert table.apply_filter("משימה 10 דנה") == 1
    assert table.apply_filter("דנה משימה") == 1  # every word must match, across columns
    assert table.apply_filter("   ") == 4 and table.visible_count() == 4
    assert table.apply_filter("לא קיים") == 0
    table.set_rows(ROWS)
    assert table.visible_count() == 0, "an active filter survives a refresh"
    table.apply_filter("")
    assert table.visible_count() == 4


def test_select_id_refuses_hidden_and_unknown_rows(table):
    table.apply_filter("דנה")
    assert table.select_id(11) is True
    assert table.select_id(12) is False  # hidden by the filter
    assert table.select_id(999) is False


def test_multi_selection_and_selected_ids(rtl_app, qtbot):
    tbl = EntityTable(COLUMNS, multi=True)
    qtbot.addWidget(tbl)
    tbl.set_rows(ROWS)
    assert tbl.select_id(11) and tbl.select_id(13, extend=True)
    assert sorted(tbl.selected_ids()) == [11, 13]


def test_activation_by_double_click_and_enter(table, qtbot):
    table.select_id(13)
    seen = []
    table.row_activated.connect(seen.append)
    table.itemDoubleClicked.emit(table.item(table.row_of(12), 0))
    qtbot.keyClick(table, Qt.Key.Key_Return)
    assert seen == [12, 13]


def test_context_request_selects_the_row_under_the_cursor(table, qtbot):
    table.show()
    qtbot.waitExposed(table)
    seen = []
    table.context_requested.connect(lambda row_id, pos: seen.append(row_id))
    rect = table.visualItemRect(table.item(table.row_of(14), 0))
    table.customContextMenuRequested.emit(rect.center())
    assert seen == [14] and table.current_id() == 14
    table.customContextMenuRequested.emit(QPoint(2, table.viewport().height() - 2))  # empty area
    assert seen[-1] is None


def test_column_validation_and_decorate(rtl_app, qtbot):
    with pytest.raises(ValueError):
        Column("x", "x", kind="nope")
    marks = []
    col = Column("name", "שם", stretch=True, decorate=lambda row, item: marks.append(row["id"]) or item.setToolTip("טיפ"))
    tbl = EntityTable([col])
    qtbot.addWidget(tbl)
    tbl.set_rows(ROWS[:2])
    assert marks == [11, 12] and tbl.item(0, 0).toolTip() == "טיפ"


def test_build_menu_entries(rtl_app):
    calls = []
    menu = build_menu(None, [("עריכה", lambda: calls.append("edit"), True), None, ("מחיקה", lambda: calls.append("del"), False)])
    actions = menu.actions()
    assert [a.text() for a in actions if not a.isSeparator()] == ["עריכה", "מחיקה"]
    assert actions[1].isSeparator() and not actions[2].isEnabled()
    actions[0].trigger()
    assert calls == ["edit"]


# ----------------------------------------------------------------------------------------- EntityView


def test_entity_view_placeholders(rtl_app, qtbot):
    view = EntityView(COLUMNS, empty_title="אין משימות", empty_hint="הוסיפו משימה ראשונה.", empty_action="משימה חדשה")
    qtbot.addWidget(view)
    clicks = []
    view.empty_action_clicked.connect(lambda: clicks.append(1))
    assert view.showing_placeholder() and not view.showing_no_results()
    assert view.empty.title_label.text() == "אין משימות" and view.empty.action_button.text() == "משימה חדשה"
    view.empty.action_button.click()
    assert clicks == [1]

    view.set_rows(ROWS)
    assert not view.showing_placeholder()
    assert view.apply_filter("לא קיים") == 0
    assert view.showing_no_results() and view.empty.action_button.text() == "ניקוי חיפוש"
    view.empty.action_button.click()  # clears the filter
    assert not view.showing_placeholder() and view.table.visible_count() == 4

    view.set_rows([])
    assert view.showing_placeholder() and not view.showing_no_results()
    assert view.empty.title_label.text() == "אין משימות"  # the original texts return


# ----------------------------------------------------------------------------------------- pickers


def test_nullable_date_roundtrip(rtl_app, qtbot):
    edit = NullableDateEdit()
    qtbot.addWidget(edit)
    assert edit.date_iso() is None and edit.edit.text() == "ללא תאריך"
    changes = []
    edit.changed.connect(lambda: changes.append(1))
    edit.set_date_iso("2026-12-09")
    assert edit.date_iso() == "2026-12-09" and edit.edit.text() == "09/12/2026"
    edit.clear_button.click()
    assert edit.date_iso() is None and len(changes) == 2
    for bad in ("", None, "not-a-date", "1900-01-01", "2026-13-45"):
        edit.set_date_iso("2026-01-01")
        edit.set_date_iso(bad)
        assert edit.date_iso() is None, bad
    edit.set_date_iso("2026-03-05T10:00:00Z")  # a stored timestamp is reduced to its date
    assert edit.date_iso() == "2026-03-05"
    edit.setEnabled(False)
    assert not edit.clear_button.isEnabled()


def test_choice_combo_values_and_none(rtl_app, qtbot):
    combo = ChoiceCombo(allow_none=True)
    qtbot.addWidget(combo)
    combo.set_items([("דנה", 1), ("אבי", 2)])
    assert combo.count() == 3 and combo.itemText(0) == "ללא" and combo.value() is None
    got = []
    combo.value_changed.connect(got.append)
    assert combo.set_value(2) and combo.value() == 2 and got == [2]
    combo.set_items([("אבי", 2), ("רונית", 3)])  # refresh keeps the selection
    assert combo.value() == 2
    combo.set_items([("רונית", 3)])  # selected value vanished -> falls back to "none"
    assert combo.value() is None
    assert combo.set_value(99) is False
    plain = ChoiceCombo()
    qtbot.addWidget(plain)
    plain.set_items([("א", "a"), ("ב", "b")])
    assert plain.value() == "a" and plain.set_value("b") and plain.value() == "b"


def test_search_box_debounce_and_clear(rtl_app, qtbot):
    box = SearchBox(debounce_ms=30)
    qtbot.addWidget(box)
    seen = []
    box.query_changed.connect(seen.append)
    box.setText("ש")
    box.setText("שלום")
    assert seen == []  # still debouncing
    qtbot.waitUntil(lambda: seen == ["שלום"], timeout=1000)
    box.setText("")
    assert seen[-1] == ""  # clearing applies at once
    box.setText("דנה")
    box.flush()
    assert seen[-1] == "דנה"
    assert box.placeholderText() == "חיפוש…"


# ----------------------------------------------------------------------------------------- FormDialog


class _Demo(FormDialog):
    def __init__(self, *, read_only=False, fail=None):
        super().__init__("טופס בדיקה", read_only=read_only, intro="מלאו את הפרטים.")
        self.name_edit = self.add_row("שם", QLineEdit(), required=True)
        self.note_edit = self.add_row("הערה", QLineEdit(), hint="טקסט חופשי")
        self.saved = []
        self.fail = fail
        self.mark_clean()

    def validate(self):
        return "השם קצר מדי." if len(self.name_edit.text().strip()) == 1 else None

    def perform_save(self):
        if self.fail:
            raise self.fail
        self.saved.append(self.name_edit.text().strip())


def test_form_required_and_validate_block_saving(rtl_app, qtbot):
    dlg = _Demo()
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.save_button.click()
    assert dlg.saved == [] and dlg.error_label.isVisible() and dlg.error_label.text() == "יש למלא את כל שדות החובה."
    assert dlg.form.labelForField(dlg.name_edit).text() == "שם *"
    dlg.name_edit.setText("א")
    assert not dlg.error_label.isVisible()  # typing clears the message
    dlg.save_button.click()
    assert dlg.saved == [] and dlg.error_label.text() == "השם קצר מדי."
    dlg.name_edit.setText("  ניסוי חדש ")
    dlg.save_button.click()
    assert dlg.saved == ["ניסוי חדש"] and dlg.result() == dlg.DialogCode.Accepted


def test_form_service_error_keeps_dialog_open(rtl_app, qtbot):
    dlg = _Demo(fail=ValidationError("duplicate_name"))
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.name_edit.setText("כפול")
    dlg.save_button.click()
    assert dlg.isVisible() and dlg.error_label.text() == "כבר קיים פריט פעיל בשם זה."
    dlg.fail = RuntimeError("bug")  # non-RMError is a programming error: it must not be swallowed silently
    with pytest.raises(RuntimeError):
        dlg.accept()


def test_form_discard_confirmation(rtl_app, qtbot, monkeypatch):
    asked = []
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: asked.append(k) or answers.pop(0))
    answers = [False, True]
    dlg = _Demo()
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.reject()  # clean: closes without asking
    assert asked == [] and not dlg.isVisible()

    dlg = _Demo()
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.name_edit.setText("שינוי")
    dlg.reject()  # user keeps editing
    assert dlg.isVisible() and asked[-1]["yes"] == "סגירה ללא שמירה" and asked[-1]["no"] == "המשך עריכה"
    dlg.reject()  # user discards
    assert not dlg.isVisible()


def test_form_read_only(rtl_app, qtbot, monkeypatch):
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: pytest.fail("read-only dialog must not ask"))
    dlg = _Demo(read_only=True)
    qtbot.addWidget(dlg)
    dlg.show()
    assert dlg.save_button is None and not dlg.name_edit.isEnabled() and dlg.read_only_label.isVisible()
    assert [b.text() for b in dlg.buttons.buttons()] == ["סגירה"]
    dlg.accept()
    assert dlg.saved == [] and not dlg.isVisible()


# ----------------------------------------------------------------------------------------- PageScaffold


def test_page_scaffold_guards_follow_session_and_condition(rtl_app, qtbot):
    session = SimpleNamespace(read_only=False)
    page = PageScaffold("בדיקה", session)
    qtbot.addWidget(page)
    selected = {"value": False}
    clicks = []
    add = page.add_button("הוספה", lambda: clicks.append("add"), icon="plus", primary=True, tooltip="הוספת פריט")
    edit = page.add_button("עריכה", lambda: clicks.append("edit"), condition=lambda: selected["value"])
    export = page.add_button("ייצוא", None, mutating=False, condition=lambda: True)
    assert add.isEnabled() and not edit.isEnabled() and export.isEnabled()
    selected["value"] = True
    page.refresh_guards()
    assert edit.isEnabled()
    add.click()
    edit.click()
    assert clicks == ["add", "edit"]

    session.read_only = True
    page.refresh_guards()
    assert not add.isEnabled() and not edit.isEnabled() and export.isEnabled()
    assert add.toolTip() == "הפעולה אינה זמינה במצב קריאה בלבד."
    session.read_only = False
    page.refresh_guards()
    assert add.isEnabled() and add.toolTip() == "הוספת פריט"

    ro_page = PageScaffold("בדיקה", SimpleNamespace(read_only=True))
    qtbot.addWidget(ro_page)
    assert not ro_page.add_button("הוספה").isEnabled()  # born disabled in a read-only session


def test_master_detail_puts_master_on_the_right(rtl_app, qtbot):
    from PySide6.QtWidgets import QLabel

    master, detail = QLabel("רשימה"), QLabel("פרטים")
    splitter = master_detail(master, detail)
    qtbot.addWidget(splitter)
    splitter.resize(900, 300)
    splitter.show()
    qtbot.waitExposed(splitter)
    assert master.geometry().center().x() > detail.geometry().center().x()


# ----------------------------------------------------------------------------------------- swatches


def test_color_picker_selects_clears_and_keeps_custom_values(rtl_app, qtbot):
    picker = ColorSwatchPicker()
    qtbot.addWidget(picker)
    seen = []
    picker.value_changed.connect(seen.append)
    assert picker.value() is None
    blue = PALETTE[1][0]
    picker._buttons[blue].click()
    assert picker.value() == blue and seen == [blue]
    picker._buttons[None].click()
    assert picker.value() is None and seen == [blue, None]
    picker.set_value(PALETTE[3][0].upper())  # case-insensitive, normalised to lower case
    assert picker.value() == PALETTE[3][0] and picker._buttons[PALETTE[3][0]].isChecked()
    picker.set_value("#123abc")  # a stored custom colour is kept (and shown), not silently dropped
    assert picker.value() == "#123abc" and picker._buttons["#123abc"].isChecked()
    assert "#123abc" in picker._buttons["#123abc"].toolTip()
    picker.set_value("#abcdef")  # only one custom chip at a time
    assert "#123abc" not in picker._buttons and picker.value() == "#abcdef"
    for bad in ("red", "#12", 7, ""):
        picker.set_value(bad)
        assert picker.value() is None, bad
    assert len({b.toolTip() for b in picker._buttons.values()}) == len(picker._buttons)  # every swatch has its own name


def test_icon_picker_only_offers_bundled_icons(rtl_app, qtbot):
    picker = IconPicker()
    qtbot.addWidget(picker)
    assert set(picker._names) == set(WORK_ICONS), "every curated icon must exist in resources/icons"
    picker.set_value("flask")
    assert picker.value() == "flask" and picker._buttons["flask"].isChecked()
    picker.set_value("no-such-icon")
    assert picker.value() is None
    got = []
    picker.value_changed.connect(got.append)
    picker._buttons["tool"].click()
    assert got == ["tool"]
    assert picker._buttons["tool"].toolTip() == "כלי עבודה"


def test_form_marks_dirty_from_composite_pickers(rtl_app, qtbot):
    dlg = FormDialog("טופס")
    qtbot.addWidget(dlg)
    color = dlg.add_row("צבע", ColorSwatchPicker())
    icon = dlg.add_row("סמל", IconPicker())
    dlg.mark_clean()
    assert not dlg.is_dirty()
    color._buttons[PALETTE[0][0]].click()
    assert dlg.is_dirty()
    dlg.mark_clean()
    icon._buttons["flag"].click()
    assert dlg.is_dirty()
