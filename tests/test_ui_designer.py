"""The workflow designer driven like a person: real clicks and key presses, modal dialogs answered by a script,
everything stored through the real services of a real temporary workspace.

``tests/helpers_designer.py`` provides the scripted modals (``ui``) and the ``make_designer`` fixture. An unscripted
modal fails the test at once instead of hanging it.
"""

from __future__ import annotations

import time

import helpers_designer as hd
import helpers_workflow as hw
import pytest
from helpers_designer import (
    add_stage_via_ui,
    add_transition_via_ui,
    click,
    cancel,
    fill,
    focus,
    fill_and_accept,
    finding_codes,
    listed_names,
    panel_names,
    press,
    stage_id_of,
    tries,
    type_search,
    stage_names,
    transition_rows,
)
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from researchmanager.core import workflow_defs as wd
from researchmanager.core import worktypes as wt
from researchmanager.i18n import t
from researchmanager.ui.editors import workflow_designer_text as txt

ui = hd.ui  # fixtures of the shared helper module (a plain assignment keeps linters quiet about re-imports)
make_designer = hd.make_designer


def draft_names(session, definition_id) -> list[str]:
    info = wd.get_definition(session.conn, definition_id)
    return [s.name for s in wd.describe_version(session.conn, info.draft_version_id).stages]


# ------------------------------------------------------------------------------------------------ first look


def test_a_designer_with_nothing_to_edit_shows_the_empty_state_and_the_import_action(session, make_designer):
    designer = make_designer(session)
    assert designer.definition_id() is None and designer.description() is None
    assert designer.empty.isVisibleTo(designer)
    assert not designer.is_editable() and designer.selected_stage_key() is None
    assert designer.empty.action_button.isEnabled()


def test_a_definition_that_no_longer_exists_falls_back_to_the_neutral_state(session, make_designer):
    definition_id = wd.create_definition(session, "תהליך זמני")
    designer = make_designer(session, definition_id)
    assert designer.is_editable()
    session.conn.execute("DELETE FROM workflow_definition WHERE id = ?", (definition_id,))  # gone behind its back
    designer.refresh()
    assert designer.definition_id() is None and designer.description() is None
    assert designer.empty.isVisibleTo(designer)


def test_a_new_definition_opens_on_its_empty_draft_and_says_what_to_do(session, make_designer):
    definition_id = wd.create_definition(session, "תהליך חדש")
    designer = make_designer(session, definition_id)
    assert designer.definition_id() == definition_id and designer.is_editable()
    assert designer.version_status() == "draft"
    assert designer.title_label.text() == "תהליך חדש"
    assert designer.stage_panel.view.showing_placeholder()  # an empty list invites the first stage
    assert designer.stage_panel.add_button.isEnabled()
    assert not designer.stage_panel.remove_button.isEnabled()  # nothing selected
    assert designer.findings()[0].code == "no_stages"
    assert designer.validation.isVisibleTo(designer)


# ------------------------------------------------------------------------------------------------ end to end


def test_build_a_whole_process_from_scratch_fix_every_problem_publish_and_revise_it(session, make_designer, ui, qtbot):
    """A purchasing process built only through the designer: stages, a skip over an optional stage, a rework loop,
    gates, deliverables, steps and required fields of the linked work type; blocked while invalid, published when
    fixed, then revised in a new draft and compared."""
    definition_id = wd.create_definition(session, "תהליך רכש")
    work_type_id, fields = hw.make_work_type(session, "הזמנת רכש", ("supplier", "amount"))
    wt.set_default_workflow(session, work_type_id, definition_id)
    designer = make_designer(session, definition_id)
    changes, published = [], []
    designer.changed.connect(lambda: changes.append(1))
    designer.published.connect(published.append)

    # --- stages (the first one becomes the initial stage by itself)
    request = add_stage_via_ui(designer, ui, "בקשת רכש")
    budget = add_stage_via_ui(designer, ui, "אישור תקציב")
    vendor = add_stage_via_ui(designer, ui, "בחירת ספק", optional=True)
    order = add_stage_via_ui(designer, ui, "הזמנה")
    done = add_stage_via_ui(designer, ui, "קבלה וסגירה", terminal=True)
    assert stage_names(designer) == ["בקשת רכש", "אישור תקציב", "בחירת ספק", "הזמנה", "קבלה וסגירה"]
    assert listed_names(designer) == stage_names(designer)
    assert designer.description().stage(request).is_initial
    assert len(changes) == 5
    # the keys are generated, stable and never typed by the person
    assert len({request, budget, vendor, order, done}) == 5

    # --- nothing connects them yet: the validation panel lists what blocks publishing
    codes = finding_codes(designer)
    assert codes.count("unreachable_stage") == 4 and codes.count("dead_end_stage") == 4
    assert designer.validation.summary.text() == t("wfd.validation.errors", count=8)
    designer.validation.activate(0)  # a click on a finding opens the stage it is about
    assert designer.selected_stage_key() in {budget, vendor, order, done}
    assert designer.current_tab() == txt.TAB_TRANSITIONS

    # --- transitions: advances, a skip over the optional stage and a rework loop with a mandatory reason
    add_transition_via_ui(designer, ui, request, budget)
    add_transition_via_ui(designer, ui, budget, vendor, "skip")  # a skip that skips nothing is a mistake ...
    add_transition_via_ui(designer, ui, vendor, order)
    add_transition_via_ui(designer, ui, order, done)
    add_transition_via_ui(designer, ui, order, budget, "rework", label_edit="תיקון תקציב", reason=True)
    assert transition_rows(designer)[1][2] == txt.kind_label("skip")
    assert "skip_skips_nothing" in finding_codes(designer)
    index = finding_codes(designer).index("skip_skips_nothing")
    designer.validation.activate(index)  # ... the finding selects the offending transition
    selected = designer.transitions_panel.current_id()
    assert selected is not None
    assert designer.transitions_panel.table.item(designer.transitions_panel.table.currentRow(), 2).text() == txt.kind_label("skip")

    # --- fix it in the transition dialog: the endpoints stay, the kind changes
    ui.script(fill_and_accept(kind_combo="advance"))
    click(designer.transitions_panel.edit_button)
    assert "skip_skips_nothing" not in finding_codes(designer)
    add_transition_via_ui(designer, ui, budget, order, "skip", label_edit="תקציב קטן: בלי בחירת ספק")
    assert finding_codes(designer) == []  # structurally valid now (a rework loop is valid)

    # --- gates, deliverables, steps and fields
    designer.select_stage(budget)
    designer.show_tab(txt.TAB_GATES)
    ui.script(fill_and_accept(kind_combo="approval", name_edit="אישור מנהל כספים", override=True, approver="מנהל כספים"))
    click(designer.gates_panel.add_button)
    assert panel_names(designer.gates_panel) == ["אישור מנהל כספים"]
    assert designer.gates_panel.table.item(0, 5).text() == t("wfd.gates.override_yes")
    designer.select_stage(order)
    ui.script(fill_and_accept(kind_combo="deliverable", name_edit="הזמנה חתומה"))
    click(designer.gates_panel.add_button)
    assert finding_codes(designer) == ["deliverable_gate_empty"]  # a deliverable check needs a deliverable
    designer.validation.activate(0)
    assert designer.current_tab() == txt.TAB_DELIVERABLES and designer.selected_stage_key() == order
    ui.script(fill_and_accept(name_edit="הזמנה חתומה", required=True))
    click(designer.deliverables_panel.add_button)
    assert finding_codes(designer) == []
    designer.select_stage(request)
    designer.show_tab(txt.TAB_STEPS)
    for step_name in ("מילוי טופס בקשה", "צירוף הצעת מחיר"):
        ui.script(fill_and_accept(name_edit=step_name))
        click(designer.steps_panel.add_button)
    assert panel_names(designer.steps_panel) == ["מילוי טופס בקשה", "צירוף הצעת מחיר"]
    designer.show_tab(txt.TAB_FIELDS)
    assert designer.fields_panel.add_button.isEnabled()  # the process is linked to a work type that has fields

    def tick_both(dialog):
        assert [dialog.list.item(i).text().count("שדה") for i in range(dialog.list.count())] == [1, 1]
        dialog.list.item(0).setCheckState(Qt.CheckState.Checked)
        dialog.list.item(1).setCheckState(Qt.CheckState.Checked)
        dialog.accept()

    ui.script(tick_both)
    click(designer.fields_panel.add_button)
    assert sorted(panel_names(designer.fields_panel, 0)) == ["שדה amount", "שדה supplier"]
    assert {f.field_id for f in designer.selected_stage().required_fields} == set(fields.values())

    # --- the approval gate has an approver, so nothing is left to warn about; publish
    assert designer.findings() == []
    assert designer.validation.summary.text() == t("wfd.validation.ok")
    seen = {}

    def publish_first(dialog):
        seen["problems"], seen["tree"] = dialog.problems, dialog.tree
        seen["verdict"], seen["enabled"] = dialog.verdict.text(), dialog.save_button.isEnabled()
        dialog.notes.setPlainText("הגרסה הראשונה")
        dialog.accept()

    ui.script(publish_first)
    click(designer.publish_button)
    assert seen == {"problems": [], "tree": None, "verdict": t("wfd.publish.ready"), "enabled": True}
    assert published == [designer.version_id()]
    assert designer.version_status() == "published" and not designer.is_editable()
    assert designer.banner.isVisibleTo(designer)
    assert designer.banner_label.text() == t("wfd.banner.published", number=1)
    assert not designer.validation.isVisibleTo(designer)  # nothing to validate in a published version
    assert not designer.stage_panel.add_button.isEnabled()
    info = wd.get_definition(session.conn, definition_id)
    assert wd.latest_published(session.conn, definition_id).notes == "הגרסה הראשונה"
    assert info.draft_version_id is None

    # --- revise: a new draft is a copy of the published version; the stable keys carry over
    click(designer.banner_button)
    assert designer.version_status() == "draft" and designer.is_editable()
    assert designer.version_id() != published[0]
    assert [s.stage_key for s in designer.description().stages] == [request, budget, vendor, order, done]
    designer.select_stage(order)
    ui.script(fill_and_accept(name_edit="הזמנה מול הספק"))
    focus(designer.stage_panel.table)
    press(designer.stage_panel.table, Qt.Key.Key_F2)
    assert designer.selected_stage_key() == order  # renaming never changes the key
    assert designer.selected_stage().name == "הזמנה מול הספק"
    designer.select_stage(budget)
    designer.show_tab(txt.TAB_GATES)
    designer.gates_panel.select_id(designer.gates_panel.ids()[0])
    ui.script(fill_and_accept(override=False))
    click(designer.gates_panel.edit_button)
    designer.select_stage(done)
    designer.show_tab(txt.TAB_DELIVERABLES)
    ui.script(fill_and_accept(name_edit="אישור קבלה", required=True))
    click(designer.deliverables_panel.add_button)

    shown = {}

    def publish_second(dialog):
        shown["previous"] = dialog.previous.version_no
        shown["summary"] = dialog.tree.topLevelItemCount()
        shown["lines"] = _tree_lines(dialog.tree)
        shown["pinning"] = dialog.pinning_label.text()
        dialog.notes.setPlainText("שינוי שם שלב, מעקף אישור הוסר, תוצר חדש")
        dialog.accept()

    ui.script(publish_second)
    click(designer.publish_button)
    assert shown["previous"] == 1 and shown["summary"] == 3
    assert any("הזמנה מול הספק" in line for line in shown["lines"])
    assert any("אישור קבלה" in line for line in shown["lines"])
    assert t("wfd.publish.pinning") in shown["pinning"]
    assert len(published) == 2 and designer.version_status() == "published"
    assert designer.banner_label.text() == t("wfd.banner.published", number=2)

    # --- history: both versions are listed; version 1 can be looked at (read-only) and the draft-free current one restored
    seen_history = {}

    def pick_first(dialog):
        seen_history["rows"] = [dialog.view.table.item(r, 0).text() for r in range(dialog.view.table.rowCount())]
        dialog.view.select_id(wd.list_versions(session.conn, definition_id)[0].id)
        dialog.accept()

    ui.script(pick_first)
    click(designer.history_button)
    assert seen_history["rows"] == ["2", "1"]
    assert designer.version_status() == "retired" and not designer.is_editable()
    assert designer.banner_button.text() == t("wfd.banner.back_to_current")
    assert [s.name for s in designer.description().stages][3] == "הזמנה"  # the old name, as it was
    click(designer.banner_button)
    assert designer.version_status() == "published" and designer.description().stages[3].name == "הזמנה מול הספק"


def _tree_lines(tree) -> list[str]:
    lines: list[str] = []

    def walk(item):
        lines.append(item.text(0))
        for index in range(item.childCount()):
            walk(item.child(index))

    for index in range(tree.topLevelItemCount()):
        walk(tree.topLevelItem(index))
    return lines


# ------------------------------------------------------------------------------------------------ the stage list


@pytest.fixture
def linear(session):
    """Three stages in a straight line (a draft, nothing published)."""
    return hw.make_linear(session, "תהליך ישר")


def test_a_new_stage_goes_right_after_the_selected_one_and_becomes_the_selection(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    designer.select_stage(next(iter(linear.stages)))
    key = add_stage_via_ui(designer, ui, "  בדיקה  ")  # surrounding blanks never reach the data
    assert stage_names(designer) == ["התחלה", "בדיקה", "ביצוע", "סיום"]
    assert designer.selected_stage_key() == key and designer.selected_stage().position == 2
    assert [s.position for s in designer.description().stages] == [1, 2, 3, 4]
    assert not designer.selected_stage().is_initial  # only the very first stage becomes the initial one


def test_cancelling_the_new_stage_dialog_changes_nothing_and_announces_nothing(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    changes = []
    designer.changed.connect(lambda: changes.append(1))
    ui.script(cancel)
    click(designer.stage_panel.add_button)
    assert stage_names(designer) == ["התחלה", "ביצוע", "סיום"] and changes == []
    assert ui.confirms == []  # an untouched form closes without a question


def test_renaming_with_f2_changes_the_name_and_never_the_stable_key(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    key = designer.selected_stage_key()
    ui.script(fill_and_accept(name_edit="פתיחה"))
    focus(designer.stage_panel.table)
    press(designer.stage_panel.table, Qt.Key.Key_F2)
    assert designer.selected_stage_key() == key and designer.selected_stage().name == "פתיחה"
    assert stage_names(designer)[0] == "פתיחה" and listed_names(designer)[0] == "פתיחה"


def test_a_stage_can_be_edited_with_every_attribute_and_the_summary_shows_them(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    designer.select_stage(list(linear.stages)[1])
    ui.script(
        fill_and_accept(
            name_edit="ביצוע מלא", description="תיאור השלב", optional=False, duration=12, basis="workdays",
            owner="מנהל פרויקט", reviewer="בקר איכות", entry="כל התוצרים הוגדרו", exit="התוצרים נבדקו",
            steps_done=True,
        )
    )
    click(designer.summary.edit_button)
    stage = designer.selected_stage()
    assert (stage.name, stage.description, stage.duration_days, stage.duration_basis) == (
        "ביצוע מלא", "תיאור השלב", 12, "workdays")
    assert (stage.owner_label, stage.reviewer_label, stage.require_steps_done) == ("מנהל פרויקט", "בקר איכות", True)
    assert (stage.entry_criteria, stage.exit_criteria) == ("כל התוצרים הוגדרו", "התוצרים נבדקו")
    assert designer.summary.values["name"].text() == "ביצוע מלא"
    assert designer.summary.values["duration"].text() == txt.duration_text(stage)
    assert designer.summary.key_label.text() == stage.stage_key


def test_a_double_click_on_a_stage_opens_it_for_editing(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    table = designer.stage_panel.table
    opened = []
    ui.script(lambda dialog: (opened.append(dialog.name_edit.text()), dialog.reject()))
    spot = table.visualItemRect(table.item(1, 1)).center()
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=spot)  # a double click starts with a click
    QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=spot)
    assert opened == ["ביצוע"]


def test_duplicating_a_stage_copies_its_content_but_not_its_transitions_and_selects_the_copy(
    session, make_designer, ui
):
    built = hw.build_experiments(session, "תהליך לשכפול")
    designer = make_designer(session, built.definition_id)
    designer.select_stage("execute")
    before = len(designer.description().transitions)
    original = designer.selected_stage()
    click(designer.duplicate_button)
    copy = designer.selected_stage()
    assert copy.stage_key != "execute" and copy.position == original.position + 1
    assert copy.name.startswith(original.name) and copy.name != original.name
    assert [s.name for s in copy.step_templates] == [s.name for s in original.step_templates]
    assert [d.name for d in copy.deliverables] == [d.name for d in original.deliverables]
    assert [g.name for g in copy.gates] == [g.name for g in original.gates]
    assert not copy.is_initial and len(designer.description().transitions) == before  # it does not join the flow
    assert "unreachable_stage" in finding_codes(designer)  # which the validation says


def test_removing_a_stage_asks_first_and_takes_its_transitions_with_it(session, make_designer, ui):
    built = hw.build_experiments(session, "תהליך להסרה")
    designer = make_designer(session, built.definition_id)
    designer.select_stage("calibrate")
    count = len(designer.description().transitions)
    ui.answer(False)
    click(designer.stage_panel.remove_button)
    assert "calibrate" in [s.stage_key for s in designer.description().stages]  # "no" removes nothing
    assert "כיול ובדיקת מוכנות" in ui.confirms[0]  # the question names the stage
    click(designer.stage_panel.remove_button)  # the default answer of the script is yes
    assert [s.stage_key for s in designer.description().stages if s.stage_key == "calibrate"] == []
    assert len(designer.description().transitions) < count
    assert designer.selected_stage_key() == "execute"  # the next stage takes over the selection
    assert len(stage_names(designer)) == 7


def test_the_last_stage_removed_leaves_the_previous_one_selected(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    designer.select_stage(list(linear.stages)[-1])
    focus(designer.stage_panel.table)
    press(designer.stage_panel.table, Qt.Key.Key_Delete)  # the keyboard way
    assert stage_names(designer) == ["התחלה", "ביצוע"]
    assert designer.selected_stage().name == "ביצוע"


def test_a_removed_stage_comes_back_with_its_key_content_and_transitions_from_the_restore_menu(
    session, make_designer, ui
):
    built = hw.build_lifecycle(session, "מחזור להחזרה", publish=True)
    wd.ensure_draft(session, built.definition_id)
    designer = make_designer(session, built.definition_id)
    assert not designer.restore_button.isEnabled() and designer.restore_menu.isEmpty()
    designer.select_stage("contract")
    gates = [g.name for g in designer.selected_stage().gates]
    click(designer.stage_panel.remove_button)
    assert "contract" not in [s.stage_key for s in designer.description().stages]
    assert designer.restore_button.isEnabled()
    [action] = designer.restore_menu.actions()
    assert action.text() == "התקשרות והסדרה משפטית"
    action.trigger()
    restored = designer.selected_stage()
    assert restored.stage_key == "contract" and restored.name == "התקשרות והסדרה משפטית"
    assert [g.name for g in restored.gates] == gates and restored.is_optional
    assert [tr.to_key for tr in designer.description().transitions_from("contract")] == ["delivery"]
    assert designer.restore_menu.isEmpty() and not designer.restore_button.isEnabled()


def test_stages_move_with_the_arrow_buttons_and_with_alt_up_and_alt_down(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    panel = designer.stage_panel
    names = ["התחלה", "ביצוע", "סיום"]
    assert not panel.up_button.isEnabled() and panel.down_button.isEnabled()  # the first one cannot go up
    click(panel.down_button)
    assert stage_names(designer) == ["ביצוע", "התחלה", "סיום"] and designer.selected_stage().name == "התחלה"
    assert listed_names(designer) == stage_names(designer)
    assert [s.position for s in designer.description().stages] == [1, 2, 3]
    focus(panel.table)
    press(panel.table, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
    assert stage_names(designer) == ["ביצוע", "סיום", "התחלה"]
    assert not panel.down_button.isEnabled()  # now the last one
    press(panel.table, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)  # no further: a quiet no-op
    assert stage_names(designer) == ["ביצוע", "סיום", "התחלה"]
    press(panel.table, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    press(panel.table, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    assert stage_names(designer) == ["התחלה", "ביצוע", "סיום"] == names
    assert designer.selected_stage().name == "התחלה"


def test_search_finds_stages_ignoring_niqqud_and_final_letters_and_blocks_moving(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך לחיפוש", ("קבלת בקשה", "ביצוע ומעקף", "סיכום ותיעוד"))
    designer = make_designer(session, built.definition_id)
    type_search(designer, "מעקפ")  # a final letter written as a regular one
    assert listed_names(designer) == ["ביצוע ומעקף"]
    type_search(designer, "סִיכּוּם")  # niqqud in the query
    assert listed_names(designer) == ["סיכום ותיעוד"]
    assert not designer.stage_panel.up_button.isEnabled()
    assert designer.stage_panel.up_button.toolTip() == t("wfd.stages.move_blocked")
    type_search(designer, "אין כזה")
    assert designer.stage_panel.view.showing_no_results()
    assert designer.selected_stage_key() is not None  # the details stay on the stage that was selected
    type_search(designer, "")
    assert listed_names(designer) == stage_names(designer)
    assert designer.stage_panel.up_button.toolTip() != t("wfd.stages.move_blocked")


def test_selecting_a_hidden_stage_clears_the_search_that_hides_it(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    type_search(designer, "סיום")
    assert listed_names(designer) == ["סיום"]
    assert designer.select_stage(list(linear.stages)[0])  # for example from a validation finding
    assert designer.search.text() == "" and designer.selected_stage().name == "התחלה"
    assert not designer.select_stage("no_such_stage")


def test_the_selected_stage_survives_changes_made_elsewhere_and_a_reload(session, make_designer, ui):
    built = hw.build_experiments(session, "תהליך לשמירת בחירה")
    designer = make_designer(session, built.definition_id)
    designer.select_stage("verify")
    designer.show_tab(txt.TAB_GATES)
    wd.add_stage(session, built.version_id, "שלב חיצוני", position=1)  # another window / script adds a stage
    designer.refresh()
    assert designer.selected_stage_key() == "verify" and designer.current_tab() == txt.TAB_GATES
    assert designer.stage_panel.current_id() == designer.selected_stage().id
    designer.set_definition(built.definition_id)  # opening it again starts at the first stage, general tab
    assert designer.selected_stage().position == 1 and designer.current_tab() == txt.TAB_GENERAL


def test_the_stage_context_menu_offers_what_the_stage_allows(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    first, last = (designer.description().stages[0], designer.description().stages[-1])
    entries = {e[0]: e for e in designer.stage_menu_entries(first.id) if e}
    assert entries[t("wfd.panel.move_up")][2] is False and entries[t("wfd.panel.move_down")][2] is True
    entries = {e[0]: e for e in designer.stage_menu_entries(last.id) if e}
    assert entries[t("wfd.panel.move_up")][2] is True and entries[t("wfd.panel.move_down")][2] is False
    assert all(e[2] for e in entries.values() if e[0] != t("wfd.panel.move_down"))
    assert [e[0] for e in designer.stage_menu_entries(None) if e] == [t("wfd.stages.add")]
    entries[t("wfd.stages.remove")][1]()  # the menu entry runs the same code as the button
    assert stage_names(designer) == ["התחלה", "ביצוע"]


# ------------------------------------------------------------------------------------------------ steps


@pytest.fixture
def experiments(session):
    return hw.build_experiments(session, "תהליך ניסוי")


def test_steps_are_added_edited_reordered_and_removed_from_the_checklist_tab(session, make_designer, ui, experiments):
    designer = make_designer(session, experiments.definition_id)
    designer.select_stage("goal")
    designer.show_tab(txt.TAB_STEPS)
    panel = designer.steps_panel
    assert panel_names(panel) == ["ניסוח שאלת המחקר", "הגדרת קריטריוני הצלחה"]
    ui.script(fill_and_accept(name_edit="סקירת ספרות", description="חיפוש מאמרים", weight=3.5))
    click(panel.add_button)
    assert panel_names(panel)[-1] == "סקירת ספרות" and panel.table.item(2, 2).text() != ""
    assert panel.current_id() == panel.ids()[2]  # the new step is selected
    ui.script(fill_and_accept(name_edit="סקירת ספרות מקיפה"))
    click(panel.edit_button)
    assert panel_names(panel)[-1] == "סקירת ספרות מקיפה"
    assert designer.selected_stage().step_templates[-1].weight == 3.5  # the weight was not touched
    focus(panel.table)
    press(panel.table, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    press(panel.table, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    assert panel_names(panel) == ["סקירת ספרות מקיפה", "ניסוח שאלת המחקר", "הגדרת קריטריוני הצלחה"]
    assert [panel.table.item(r, 0).text() for r in range(3)] == ["1", "2", "3"]
    ui.answer(False)
    click(panel.remove_button)
    assert len(panel_names(panel)) == 3 and "סקירת ספרות מקיפה" in ui.confirms[0]
    click(panel.remove_button)
    assert panel_names(panel) == ["ניסוח שאלת המחקר", "הגדרת קריטריוני הצלחה"]


def test_a_huge_step_weight_is_shown_and_kept_when_only_the_name_is_edited(session, make_designer, ui, experiments):
    designer = make_designer(session, experiments.definition_id)
    designer.select_stage("goal")
    designer.show_tab(txt.TAB_STEPS)
    step = designer.selected_stage().step_templates[0]
    wd.update_step_template(session, step.id, weight=1e100)  # e.g. from an imported file: the spin box cannot show it
    designer.refresh()
    assert designer.steps_panel.table.item(0, 2).text()  # displayed, whatever the format
    designer.steps_panel.select_id(step.id)
    ui.script(fill_and_accept(name_edit="ניסוח מחדש"))
    click(designer.steps_panel.edit_button)
    edited = designer.selected_stage().step_templates[0]
    assert edited.name == "ניסוח מחדש" and edited.weight == 1e100
    ui.script(fill_and_accept(weight=0.0))  # clearing it on purpose does change it
    click(designer.steps_panel.edit_button)
    assert designer.selected_stage().step_templates[0].weight is None


def test_a_step_dialog_keeps_itself_open_with_the_message_until_the_input_is_acceptable(
    session, make_designer, ui, experiments
):
    designer = make_designer(session, experiments.definition_id)
    designer.select_stage("goal")
    designer.show_tab(txt.TAB_STEPS)
    seen: list[str] = []
    ui.script(tries(seen, {"name_edit": "   "}, {"name_edit": "C:\\temp\\file.txt"}, {"name_edit": "ביצוע בדיקה"}))
    click(designer.steps_panel.add_button)
    assert seen[0] == t("error.required")
    assert seen[1] and seen[1] != seen[0] and "C:" not in seen[1].replace("\u2066", "")  # the service explains
    assert seen[2] == "" and panel_names(designer.steps_panel)[-1] == "ביצוע בדיקה"
    assert len(panel_names(designer.steps_panel)) == 3


# ------------------------------------------------------------------------------------------------ deliverables


def test_deliverables_can_be_added_made_optional_moved_and_removed(session, make_designer, ui, experiments):
    designer = make_designer(session, experiments.definition_id)
    designer.select_stage("execute")
    designer.show_tab(txt.TAB_DELIVERABLES)
    panel = designer.deliverables_panel
    assert panel_names(panel) == ["נתונים גולמיים", "יומן הרצה"]
    assert [panel.table.item(r, 2).text() for r in range(2)] == [t("common.yes"), t("common.no")]
    ui.script(fill_and_accept(name_edit="צילומי מסך", required=False, description="לתיעוד"))
    click(panel.add_button)
    click(panel.up_button)  # the new deliverable is the selection
    assert panel_names(panel) == ["נתונים גולמיים", "צילומי מסך", "יומן הרצה"]
    ui.script(fill_and_accept(required=True))
    click(panel.edit_button)
    assert [d.required for d in designer.selected_stage().deliverables] == [True, True, False]
    click(panel.remove_button)
    assert panel_names(panel) == ["נתונים גולמיים", "יומן הרצה"]


# ------------------------------------------------------------------------------------------------ gates


def test_gates_show_where_they_apply_who_approves_and_whether_an_override_is_allowed(
    session, make_designer, ui, experiments
):
    designer = make_designer(session, experiments.definition_id)
    designer.select_stage("prepare")
    designer.show_tab(txt.TAB_GATES)
    panel = designer.gates_panel
    row = [panel.table.item(0, c).text() for c in range(6)]
    assert row[1:] == ["אישור התחלת ניסוי", txt.gate_kind_label("approval"), txt.applies_on_label("exit"),
                       "ראש המעבדה", t("wfd.gates.override_yes")]
    designer.select_stage("verify")
    assert panel.table.item(0, 5).text() == t("wfd.gates.override_no")


def test_a_gate_is_created_on_entry_or_exit_and_edited_with_its_override_rule(session, make_designer, ui, experiments):
    designer = make_designer(session, experiments.definition_id)
    designer.select_stage("analyze")
    designer.show_tab(txt.TAB_GATES)
    panel = designer.gates_panel
    assert panel.table.rowCount() == 0 and panel.view.showing_placeholder()
    shown = {}

    def new_gate(dialog):
        combo = dialog.where_combo
        shown["places"] = [combo.itemText(i) for i in range(combo.count())]
        shown["override_text"] = dialog.override.text()
        shown["hint"] = dialog.kind_hint.text()
        fill(dialog, name_edit="בדיקת עמיתים", kind_combo="checklist")
        combo.set_value(next(combo.itemData(i) for i in range(combo.count()) if str(combo.itemData(i)).endswith(":entry")))
        dialog.override.setChecked(True)
        dialog.accept()

    ui.script(new_gate)
    click(panel.add_button)
    gate = designer.selected_stage().gates[0]
    assert gate.applies_on == "entry" and gate.allow_override and gate.kind == "checklist"
    assert shown["places"] == [txt.applies_on_label("exit"), txt.applies_on_label("entry")]
    assert shown["override_text"] == "מעקף מותר רק עם סיבה"
    assert shown["hint"] == txt.gate_kind_hint("approval")  # the first kind of the list is explained at once
    ui.script(fill_and_accept(override=False))
    click(panel.edit_button)
    assert not designer.selected_stage().gates[0].allow_override
    assert panel.table.item(0, 5).text() == t("wfd.gates.override_no")


# ------------------------------------------------------------------------------------------------ required fields


def test_required_fields_need_a_linked_work_type_and_say_so(session, make_designer, ui, experiments):
    designer = make_designer(session, experiments.definition_id)
    designer.select_stage("goal")
    designer.show_tab(txt.TAB_FIELDS)
    panel = designer.fields_panel
    assert panel.note_label.text() == t("wfd.fields.note_unlinked")
    assert not panel.add_button.isEnabled() and panel.add_button.toolTip() == t("wfd.fields.unlinked_tooltip")
    assert sorted(panel_names(panel, 0)) == ["שדה hypothesis", "שדה objective"]  # what the stage already requires
    type_id = next(r["id"] for r in wt.list_work_types(session.conn) if r["name"].startswith("סוג של"))
    wt.set_default_workflow(session, type_id, experiments.definition_id)
    designer.refresh()
    assert panel.add_button.isEnabled() and "סוג של תהליך ניסוי" in panel.note_label.text()


def test_the_field_picker_offers_the_linked_types_fields_and_replaces_the_stages_requirements(
    session, make_designer, ui, experiments
):
    type_id = next(r["id"] for r in wt.list_work_types(session.conn) if r["name"].startswith("סוג של"))
    wt.set_default_workflow(session, type_id, experiments.definition_id)
    designer = make_designer(session, experiments.definition_id)
    designer.select_stage("goal")
    designer.show_tab(txt.TAB_FIELDS)
    seen = {}

    def pick(dialog):
        seen["checked"] = dialog.checked_ids()
        seen["count"] = dialog.list.count()
        dialog.list.item(2).setCheckState(Qt.CheckState.Checked)  # protocol_version
        dialog.list.item(0).setCheckState(Qt.CheckState.Unchecked)  # objective
        dialog.accept()

    ui.script(pick)
    click(designer.fields_panel.add_button)
    assert seen["count"] == 3 and seen["checked"] == [experiments.fields["objective"], experiments.fields["hypothesis"]]
    assert sorted(panel_names(designer.fields_panel, 0)) == ["שדה hypothesis", "שדה protocol_version"]
    designer.fields_panel.select_id(experiments.fields["hypothesis"])
    ui.answer(False)
    click(designer.fields_panel.remove_button)
    assert len(panel_names(designer.fields_panel, 0)) == 2 and "שדה hypothesis" in ui.confirms[0]
    click(designer.fields_panel.remove_button)
    assert panel_names(designer.fields_panel, 0) == ["שדה protocol_version"]


def test_a_required_field_that_was_archived_is_flagged_blocks_publishing_and_the_finding_opens_it(
    session, make_designer, ui, experiments
):
    designer = make_designer(session, experiments.definition_id)
    wt.archive_field(session, experiments.fields["objective"])
    designer.refresh()
    assert "required_field_archived" in finding_codes(designer)
    designer.validation.activate(finding_codes(designer).index("required_field_archived"))
    assert designer.selected_stage_key() == "goal" and designer.current_tab() == txt.TAB_FIELDS
    states = {designer.fields_panel.table.item(r, 0).text(): designer.fields_panel.table.item(r, 3).text()
              for r in range(designer.fields_panel.table.rowCount())}
    assert states["שדה objective"] == t("wfd.fields.state_unavailable")
    assert states["שדה hypothesis"] == t("wfd.fields.state_ok")


# ------------------------------------------------------------------------------------------------ transitions


def test_the_transition_list_names_both_ends_the_kind_the_reason_and_the_gates(session, make_designer, ui, experiments):
    designer = make_designer(session, experiments.definition_id)
    designer.show_tab(txt.TAB_TRANSITIONS)
    rows = transition_rows(designer)
    assert len(rows) == len(designer.description().transitions) == 15
    assert ("אימות ובקרת תוצאות", "ביצוע הניסוי", txt.kind_label("rework")) in rows
    assert ("סיכום ותיעוד", "אימות ובקרת תוצאות", txt.kind_label("reopen")) in rows
    designer.focus_check.setChecked(True)  # only what touches the selected stage
    designer.select_stage("verify")
    focused = transition_rows(designer)
    assert focused and all("אימות ובקרת תוצאות" in (a, b) for a, b, _ in focused)
    assert len(focused) == 6
    designer.select_stage("goal")
    assert len(transition_rows(designer)) == 1
    designer.focus_check.setChecked(False)
    assert len(transition_rows(designer)) == 15


def test_a_rework_loop_is_explained_in_the_dialog_and_saved_with_its_mandatory_reason(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך עם לולאה", ("בקשה", "טיפול", "בדיקה", "סגירה"))
    designer = make_designer(session, built.definition_id)
    designer.show_tab(txt.TAB_TRANSITIONS)
    keys = list(built.stages)
    designer.select_stage(keys[2])
    shown = {}

    def loop(dialog):
        shown["loops"], shown["time"] = dialog.loops_note.text(), dialog.time_note.text()
        shown["from_selected"] = dialog.from_combo.value() == stage_id_of(designer, keys[2])
        fill(dialog, to_combo=stage_id_of(designer, keys[1]), kind_combo="rework", label_edit="חזרה לטיפול", reason=True)
        shown["hint"] = dialog.kind_hint.text()
        shown["warning_visible"] = dialog.geometry_hint.isVisibleTo(dialog)
        dialog.accept()

    ui.script(loop)
    click(designer.transitions_panel.add_button)
    assert "מותרות" in shown["loops"] and "לעולם אינו משלים שלב" in shown["time"]
    assert shown["from_selected"] and shown["hint"] == txt.kind_hint("rework") and not shown["warning_visible"]
    loop_row = next(tr for tr in designer.description().transitions if tr.kind == "rework")
    assert (loop_row.from_key, loop_row.to_key, loop_row.label, loop_row.requires_reason) == (
        keys[2], keys[1], "חזרה לטיפול", True)
    assert "transition_not_forward" not in finding_codes(designer)  # a loop is valid, not an error
    table = designer.transitions_panel.table
    row = next(r for r in range(table.rowCount()) if table.item(r, 3).text() == "חזרה לטיפול")
    assert table.item(row, 4).text() == t("common.yes")  # the reason column


def test_the_transition_dialog_warns_before_saving_when_the_geometry_is_wrong_and_the_finding_finds_it_later(
    session, make_designer, ui
):
    built = hw.make_linear(session, "תהליך עם טעות", ("בקשה", "טיפול", "סגירה"))
    designer = make_designer(session, built.definition_id)
    keys = list(built.stages)
    designer.show_tab(txt.TAB_TRANSITIONS)
    shown = {}

    def backwards_advance(dialog):
        fill(dialog, from_combo=stage_id_of(designer, keys[2]), to_combo=stage_id_of(designer, keys[0]), kind_combo="advance")
        shown["visible"] = dialog.geometry_hint.isVisibleTo(dialog)
        shown["text"] = dialog.geometry_hint.text()
        dialog.accept()

    ui.script(backwards_advance)
    click(designer.transitions_panel.add_button)
    assert shown["visible"] and t("wfd.transition_dialog.warning_head") in shown["text"]
    assert [p.message() for p in txt.transition_hints(designer.description().stages, stage_id_of(designer, keys[2]),
                                                      stage_id_of(designer, keys[0]), "advance")][0] in shown["text"]
    assert "transition_not_forward" in finding_codes(designer)  # the service validates it again when publishing
    designer.select_stage(keys[1])
    designer.validation.activate(finding_codes(designer).index("transition_not_forward"))
    assert designer.selected_stage_key() == keys[2] and designer.current_tab() == txt.TAB_TRANSITIONS
    row = designer.transitions_panel.table.currentRow()
    assert designer.transitions_panel.table.item(row, 0).text() == "סגירה"


def test_the_transition_dialog_shows_the_service_refusal_for_a_duplicate_and_for_a_self_transition(
    session, make_designer, ui
):
    built = hw.make_linear(session, "תהליך כפילות", ("בקשה", "טיפול", "סגירה"))
    designer = make_designer(session, built.definition_id)
    keys = list(built.stages)
    designer.show_tab(txt.TAB_TRANSITIONS)
    seen: list[str] = []
    first, second = stage_id_of(designer, keys[0]), stage_id_of(designer, keys[1])
    ui.script(tries(seen, {"from_combo": first, "to_combo": second, "kind_combo": "advance"},
                    {"from_combo": first, "to_combo": first, "kind_combo": "advance"},
                    {"from_combo": first, "to_combo": first, "kind_combo": "rework"}))
    click(designer.transitions_panel.add_button)
    assert seen[0] and seen[1] and seen[0] != seen[1]  # a duplicate, then a self transition: two different messages
    assert seen[2] == "" and len(designer.description().transitions) == 3  # a self-loop is a rework and works


def test_a_transition_keeps_its_ends_when_edited_and_is_removed_after_a_question(session, make_designer, ui, experiments):
    designer = make_designer(session, experiments.definition_id)
    designer.show_tab(txt.TAB_TRANSITIONS)
    table = designer.transitions_panel.table
    row = next(r for r in range(table.rowCount()) if table.item(r, 3).text() == "הרצה חוזרת")
    designer.transitions_panel.select_id(designer.transitions_panel.ids()[row])
    shown = {}

    def edit(dialog):
        shown["ends_enabled"] = (dialog.from_combo.isEnabled(), dialog.to_combo.isEnabled())
        shown["kind_enabled"] = dialog.kind_combo.isEnabled()
        fill(dialog, label_edit="הרצה חוזרת עם תיקון", reason=False)
        dialog.accept()

    ui.script(edit)
    click(designer.transitions_panel.edit_button)
    assert shown == {"ends_enabled": (False, False), "kind_enabled": True}
    changed = next(tr for tr in designer.description().transitions if tr.label == "הרצה חוזרת עם תיקון")
    assert (changed.from_key, changed.to_key, changed.kind, changed.requires_reason) == ("verify", "execute", "rework", False)
    count = len(designer.description().transitions)
    ui.answer(False)
    click(designer.transitions_panel.remove_button)
    assert len(designer.description().transitions) == count
    assert "אימות ובקרת תוצאות" in ui.confirms[0] and "ביצוע הניסוי" in ui.confirms[0]
    click(designer.transitions_panel.remove_button)
    assert len(designer.description().transitions) == count - 1


def test_a_gate_can_be_added_to_a_transition_on_its_source_exit_or_target_entry(session, make_designer, ui, experiments):
    designer = make_designer(session, experiments.definition_id)
    designer.show_tab(txt.TAB_TRANSITIONS)
    transition = next(tr for tr in designer.description().transitions if tr.label == "הרצה חוזרת")
    entries = {e[0]: e for e in designer.transition_menu_entries(transition.id) if e}
    assert entries[t("wfd.transitions.add_gate")][2] is True
    shown = {}

    def new_gate(dialog):
        combo = dialog.where_combo
        shown["places"] = [combo.itemText(i) for i in range(combo.count())]
        fill(dialog, name_edit="אישור הרצה חוזרת", kind_combo="approval", approver="ראש המעבדה")
        combo.set_value(combo.itemData(1))  # entry to the target
        dialog.accept()

    ui.script(new_gate)
    entries[t("wfd.transitions.add_gate")][1]()
    assert shown["places"] == [t("wfd.gates.place_exit", stage="אימות ובקרת תוצאות"),
                               t("wfd.gates.place_entry", stage="ביצוע הניסוי")]
    execute = designer.description().stage("execute")
    assert any(g.name == "אישור הרצה חוזרת" and g.applies_on == "entry" for g in execute.gates)
    row = next(r for r in range(designer.transitions_panel.table.rowCount())
               if designer.transitions_panel.table.item(r, 3).text() == "הרצה חוזרת")
    assert "אישור הרצה חוזרת" in designer.transitions_panel.table.item(row, 5).text()  # the list shows the guard


# ------------------------------------------------------------------------------------------------ the diagram


def test_the_diagram_is_live_and_a_click_on_a_node_selects_that_stage(session, make_designer, ui, experiments):
    designer = make_designer(session, experiments.definition_id)
    designer.show_tab(txt.TAB_DIAGRAM)
    chart = designer.flowchart
    assert [n.key for n in chart.graph().nodes] == list(experiments.stages)
    assert len(chart.graph().edges) == len(designer.description().transitions)
    designer.select_stage("analyze")
    assert chart.selected_key() == "analyze"  # list -> diagram
    spot = chart.node_view_center("execute")
    QTest.mouseClick(chart.viewport(), Qt.MouseButton.LeftButton, pos=spot)
    assert designer.selected_stage_key() == "execute"  # diagram -> list
    assert designer.stage_panel.current_id() == experiments.stages["execute"]
    add_stage_via_ui(designer, ui, "שלב חדש בתרשים")  # editing redraws the diagram at once
    assert len(chart.graph().nodes) == 9 and chart.selected_key() == designer.selected_stage_key()
    assert designer.export_png_button.isEnabled() and designer.export_pdf_button.isEnabled()


def test_the_diagram_exports_to_png_and_pdf_and_asks_before_overwriting(session, make_designer, ui, experiments, tmp_path):
    designer = make_designer(session, experiments.definition_id)
    png = tmp_path / "תרשים תהליך.png"
    ui.save_path = str(png)
    click(designer.export_png_button)
    assert png.stat().st_size > 1000 and png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert ui.infos and ui.confirms == []
    size = png.stat().st_size
    png.write_bytes(b"old")
    ui.answer(False)
    click(designer.export_png_button)
    assert png.read_bytes() == b"old" and len(ui.confirms) == 1  # "no" keeps the existing file
    click(designer.export_png_button)
    assert png.stat().st_size == size
    pdf = tmp_path / "תרשים.pdf"
    ui.save_path = str(pdf)
    click(designer.export_pdf_button)
    assert pdf.read_bytes()[:5] == b"%PDF-"
    ui.save_path = None  # cancelling the file dialog does nothing
    infos = len(ui.infos)
    click(designer.export_pdf_button)
    assert len(ui.infos) == infos


# ------------------------------------------------------------------------------------------------ validation panel


def test_the_validation_panel_lists_every_problem_and_a_real_click_opens_the_offending_stage(
    session, make_designer, ui
):
    built = hw.make_linear(session, "תהליך עם בעיות", ("בקשה", "טיפול", "סגירה"))
    keys = list(built.stages)
    wd.add_gate(session, built.stages[keys[1]], "בדיקת תוצר", kind="deliverable")
    wd.add_gate(session, built.stages[keys[0]], "אישור פתיחה", kind="approval")  # no approver: advice, not a blocker
    designer = make_designer(session, built.definition_id)
    panel = designer.validation
    assert [f.code for f in designer.findings()] == ["deliverable_gate_empty", "approval_no_approver"]
    assert panel.list.count() == 2
    assert panel.summary.text() == t("wfd.validation.errors_warnings", count=1, warnings=1)
    designer.select_stage(keys[0])
    item = panel.list.item(0)
    QTest.mouseClick(panel.list.viewport(), Qt.MouseButton.LeftButton, pos=panel.list.visualItemRect(item).center())
    assert designer.selected_stage_key() == keys[1] and designer.current_tab() == txt.TAB_DELIVERABLES
    item = panel.list.item(1)
    QTest.mouseClick(panel.list.viewport(), Qt.MouseButton.LeftButton, pos=panel.list.visualItemRect(item).center())
    assert designer.selected_stage_key() == keys[0] and designer.current_tab() == txt.TAB_GATES
    click(panel.toggle)  # the list can be folded away and brought back
    assert not panel.list.isVisibleTo(panel)
    click(panel.toggle)
    assert panel.list.isVisibleTo(panel)


def test_the_stage_list_marks_stages_that_have_findings_and_explains_them_in_a_tooltip(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך עם סימון", ("בקשה", "טיפול", "סגירה"))
    keys = list(built.stages)
    wd.add_gate(session, built.stages[keys[1]], "בדיקת תוצר", kind="deliverable")
    designer = make_designer(session, built.definition_id)
    table = designer.stage_panel.table
    assert table.item(0, 1).icon().isNull()  # nothing wrong with the first stage
    assert not table.item(1, 1).icon().isNull()
    assert any(f.message in table.item(1, 1).toolTip() for f in designer.findings() if f.stage_key == keys[1])
    assert keys[1] in table.item(1, 1).toolTip()  # the stable key is always in the tooltip, whatever else it says


# ------------------------------------------------------------------------------------------------ publishing


def test_publishing_is_blocked_while_the_draft_has_problems_and_the_dialog_lists_them(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך חסום", ("בקשה", "טיפול", "סגירה"))
    keys = list(built.stages)
    wd.add_stage(session, built.version_id, "יתום")  # nothing leads to it and it leads nowhere
    designer = make_designer(session, built.definition_id)
    published = []
    designer.published.connect(published.append)
    shown = {}

    def blocked(dialog):
        shown["enabled"] = dialog.save_button.isEnabled()
        shown["tip"] = dialog.save_button.toolTip()
        shown["verdict"] = dialog.verdict.text()
        shown["rows"] = [dialog.problem_list.item(i).text() for i in range(dialog.problem_list.count())]
        dialog.accept()  # a disabled button cannot be pressed; the dialog does not close by itself either
        shown["result"] = dialog.result()
        dialog.reject()

    ui.script(blocked)
    click(designer.publish_button)
    assert shown["enabled"] is False and shown["tip"] == t("wfd.publish.blocked_tooltip")
    assert shown["verdict"] == t("wfd.publish.blocked", count=len(shown["rows"])) and len(shown["rows"]) == 2
    assert published == [] and designer.version_status() == "draft"
    assert keys  # (the three real stages are fine; the orphan is what blocks)


def test_a_draft_that_became_invalid_behind_the_dialog_is_refused_inline_not_published(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך משתנה", ("בקשה", "סגירה"))
    designer = make_designer(session, built.definition_id)
    published, seen = [], {}
    designer.published.connect(published.append)

    def sneaky(dialog):
        assert dialog.save_button.isEnabled()
        wd.add_stage(session, built.version_id, "נוסף בינתיים")  # another window broke it after the check
        dialog.accept()
        seen["error"] = dialog.error_label.text()
        seen["result"] = dialog.result()
        dialog.reject()

    ui.script(sneaky)
    click(designer.publish_button)
    assert seen["error"] and seen["result"] != 1 and published == []
    assert wd.get_definition(session.conn, built.definition_id).published_version_id is None
    designer.refresh()
    assert "unreachable_stage" in finding_codes(designer)


def test_cancelling_the_publish_dialog_changes_nothing(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך לביטול", ("בקשה", "סגירה"))
    designer = make_designer(session, built.definition_id)
    changes = []
    designer.changed.connect(lambda: changes.append(1))
    ui.script(cancel)
    click(designer.publish_button)
    assert designer.version_status() == "draft" and changes == []
    assert wd.get_definition(session.conn, built.definition_id).published_version_id is None


def test_the_publish_dialog_compares_with_the_published_version_and_explains_pinning(session, make_designer, ui):
    built = hw.build_lifecycle(session, "מחזור להשוואה", publish=True)
    designer = make_designer(session, built.definition_id)
    click(designer.banner_button)  # "create a draft to edit"
    designer.select_stage("market")
    ui.script(fill_and_accept(name_edit="חקר שוק מעמיק", duration=14))
    click(designer.summary.edit_button)
    designer.select_stage("tender")
    click(designer.stage_panel.remove_button)  # the optional tender stage goes; the skip over it now skips nothing
    seen = {}

    def compare(dialog):
        seen["previous"] = dialog.previous.version_no
        seen["lines"] = _tree_lines(dialog.tree)
        seen["pinning"] = dialog.pinning_label.text()
        seen["verdict"] = dialog.verdict.text()
        seen["enabled"] = dialog.save_button.isEnabled()
        dialog.reject()

    ui.script(compare)
    click(designer.publish_button)
    assert seen["previous"] == 1
    assert 'שם השלב שונה מ-"חקר שוק וסינון ספקים" ל-"חקר שוק מעמיק"' in seen["lines"]
    assert "שלב הוסר: מכרז ובחירת ספק" in seen["lines"]
    assert any(line.startswith("מעבר הוסר:") and "מכרז ובחירת ספק" in line for line in seen["lines"])
    assert seen["pinning"] == t("wfd.publish.pinning")  # no instance runs on it yet: the general explanation
    assert seen["enabled"] is False and seen["verdict"] == t("wfd.publish.blocked", count=1)
    assert designer.version_status() == "draft"


# ------------------------------------------------------------------------------------------------ drafts and history


def test_discarding_a_draft_asks_first_and_leaves_the_published_version_untouched(session, make_designer, ui):
    built = hw.build_lifecycle(session, "מחזור לביטול טיוטה", publish=True)
    designer = make_designer(session, built.definition_id)
    click(designer.banner_button)
    designer.select_stage("market")
    ui.script(fill_and_accept(name_edit="שם שיימחק"))
    click(designer.summary.edit_button)
    draft_id = designer.version_id()
    ui.answer(False)
    click(designer.discard_button)
    assert designer.version_id() == draft_id and ui.confirms == [t("wfd.confirm.discard")]
    click(designer.discard_button)
    assert designer.version_status() == "published" and designer.description().stage("market").name != "שם שיימחק"
    assert wd.get_definition(session.conn, built.definition_id).draft_version_id is None
    assert designer.banner_label.text() == t("wfd.banner.published", number=1)


def test_discarding_the_only_version_leaves_a_definition_that_offers_a_fresh_draft(session, make_designer, ui):
    definition_id = wd.create_definition(session, "תהליך ריק לביטול")
    designer = make_designer(session, definition_id)
    click(designer.discard_button)
    assert ui.confirms == [t("wfd.confirm.discard_only")]  # the stronger wording: this is the only version
    assert designer.description() is None and designer.version_status() is None
    assert designer.banner_label.text() == t("wfd.banner.no_version")
    assert designer.status_label.text() == t("wfd.header.no_version")
    assert not designer.publish_button.isVisibleTo(designer) and designer.create_draft_button.isVisibleTo(designer)
    assert not designer.export_button.isEnabled()
    click(designer.banner_button)
    assert designer.version_status() == "draft" and designer.is_editable()
    assert designer.stage_panel.add_button.isEnabled()


def test_the_history_dialog_lists_every_version_and_the_draft_can_be_viewed_again(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך עם היסטוריה", publish=True)
    wd.ensure_draft(session, built.definition_id)
    wd.set_draft_notes(session, wd.draft_version(session.conn, built.definition_id).id, "הוספת שלב אישור")
    wd.publish_draft(session, built.definition_id)
    wd.ensure_draft(session, built.definition_id)
    designer = make_designer(session, built.definition_id)
    seen = {}

    def look(dialog):
        table = dialog.view.table
        seen["rows"] = [[table.item(r, c).text() for c in range(5)] for r in range(table.rowCount())]
        seen["selected"] = dialog.view.current_id()
        seen["can_view"] = dialog.view_button.isEnabled()
        dialog.reject()

    ui.script(look)
    click(designer.history_button)
    versions = wd.list_versions(session.conn, built.definition_id)
    assert [r[0] for r in seen["rows"]] == ["3", "2", "1"] and seen["selected"] == versions[-1].id  # the shown one
    assert seen["rows"][0][1].startswith(txt.status_label("draft")) and "הוספת שלב אישור" in seen["rows"][1][4]
    assert seen["rows"][1][3] == t("wfd.history.version_no", number=1) and seen["can_view"]
    assert designer.version_id() == versions[-1].id  # closing the dialog changed nothing
    ui.script(lambda dialog: (dialog.view.select_id(versions[0].id), dialog.accept()))
    click(designer.history_button)
    assert designer.version_status() == "retired" and not designer.is_editable()
    assert designer.banner_button.text() == t("wfd.banner.back_to_draft")
    assert not designer.stage_panel.add_button.isEnabled()
    click(designer.banner_button)
    assert designer.version_status() == "draft" and designer.is_editable()


def test_a_published_version_is_read_only_until_a_draft_is_created_from_it(session, make_designer, ui):
    built = hw.build_lifecycle(session, "מחזור שפורסם", publish=True)
    designer = make_designer(session, built.definition_id)
    assert designer.version_status() == "published" and not designer.is_editable()
    assert designer.banner.isVisibleTo(designer) and designer.banner_button.text() == t("wfd.banner.create_draft")
    for button in (designer.stage_panel.add_button, designer.stage_panel.remove_button, designer.duplicate_button,
                   designer.rename_button, designer.summary.edit_button, designer.summary.rename_button,
                   designer.gates_panel.add_button, designer.transitions_panel.add_button):
        assert not button.isEnabled(), button
    assert designer.stage_panel.add_button.toolTip() == t("wfd.lock.not_draft")
    assert not designer.publish_button.isVisibleTo(designer) and not designer.discard_button.isVisibleTo(designer)
    assert designer.export_button.isEnabled() and designer.history_button.isEnabled()
    focus(designer.stage_panel.table)
    for key, modifier in ((Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_Insert, Qt.KeyboardModifier.NoModifier),
                          (Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)):
        press(designer.stage_panel.table, key, modifier)
    assert ui.dialogs_run == [] and ui.confirms == []  # no shortcut opens anything in a published version
    assert stage_names(designer)[0] == "גילוי ותיאום פנימי"
    click(designer.banner_button)
    assert designer.is_editable() and not designer.banner.isVisibleTo(designer)
    assert designer.stage_panel.add_button.isEnabled()
    assert designer.status_label.text() == t("wfd.header.version_status", number=2, status=txt.status_label("draft"))
    assert designer.counts_label.text() == t("wfd.header.counts", stages=7, transitions=len(designer.description().transitions))


# ------------------------------------------------------------------------------------------------ read-only and archived


@pytest.fixture
def read_only_view(session):
    """A published lifecycle that also has an open draft, seen through a READ-ONLY session."""
    from researchmanager.core import workspace as ws

    built = hw.build_lifecycle(session, "מחזור לקריאה בלבד", publish=True)
    wd.ensure_draft(session, built.definition_id)
    reader = ws.open_workspace(session.path, read_only=True, actor="בודק")
    yield reader, built
    reader.close()


def test_a_read_only_session_shows_the_draft_but_nothing_in_it_can_be_changed(read_only_view, make_designer, ui):
    reader, built = read_only_view
    designer = make_designer(reader, built.definition_id)
    assert designer.version_status() == "draft" and not designer.is_editable()
    assert designer.banner_label.text() == t("wfd.banner.read_only")
    controls = [designer.stage_panel.add_button, designer.stage_panel.edit_button, designer.stage_panel.remove_button,
                designer.stage_panel.up_button, designer.stage_panel.down_button, designer.duplicate_button,
                designer.rename_button, designer.restore_button, designer.summary.edit_button,
                designer.summary.rename_button, designer.publish_button, designer.discard_button,
                designer.import_button, designer.steps_panel.add_button, designer.deliverables_panel.add_button,
                designer.gates_panel.add_button, designer.fields_panel.add_button, designer.transitions_panel.add_button,
                designer.transitions_panel.remove_button]
    assert not any(button.isEnabled() for button in controls)
    assert designer.stage_panel.add_button.toolTip() == t("widgets.read_only_tooltip")
    assert designer.history_button.isEnabled() and designer.export_button.isEnabled()
    focus(designer.stage_panel.table)
    designer.select_stage("market")
    for key, modifier in ((Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_Insert, Qt.KeyboardModifier.NoModifier),
                          (Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier),
                          (Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)):
        press(designer.stage_panel.table, key, modifier)
    designer.stage_panel.table.itemDoubleClicked.emit(designer.stage_panel.table.item(0, 1))  # even a double click
    designer.add_stage()
    designer.remove_stage()
    designer.move_stage(designer.selected_stage().id, 1)
    designer.create_draft()
    designer.discard_draft()
    designer.publish()
    designer.import_from_file()
    assert ui.dialogs_run == [] and ui.confirms == [] and ui.errors == []
    assert all(not entry[2] for entry in designer.stage_menu_entries(designer.selected_stage().id) if entry)
    assert all(not entry[2] for entry in designer.transition_menu_entries(designer.description().transitions[0].id) if entry)
    assert [s.name for s in wd.describe_version(reader.conn, built.version_id).stages][0] == "גילוי ותיאום פנימי"


def test_a_read_only_session_can_still_look_at_history_and_older_versions(read_only_view, make_designer, ui):
    reader, built = read_only_view
    designer = make_designer(reader, built.definition_id)
    versions = wd.list_versions(reader.conn, built.definition_id)
    ui.script(lambda dialog: (dialog.view.select_id(versions[0].id), dialog.accept()))
    click(designer.history_button)
    assert designer.version_status() == "published" and designer.version_id() == versions[0].id
    assert designer.banner_label.text().endswith(t("wfd.banner.read_only_suffix"))
    assert not designer.banner_button.isEnabled() or designer.banner_button.text() == t("wfd.banner.back_to_draft")
    assert not designer.validation.isVisibleTo(designer)


def test_a_read_only_session_with_a_published_definition_cannot_create_a_draft(session, make_designer, ui):
    from researchmanager.core import workspace as ws

    built = hw.build_lifecycle(session, "מחזור ללא טיוטה", publish=True)
    reader = ws.open_workspace(session.path, read_only=True, actor="בודק")
    try:
        designer = make_designer(reader, built.definition_id)
        assert not designer.banner_button.isEnabled()
        assert designer.banner_button.toolTip() == t("widgets.read_only_tooltip")
        assert not designer.create_draft_button.isEnabled() if designer.create_draft_button.isVisibleTo(designer) else True
        designer.create_draft()
        assert wd.get_definition(reader.conn, built.definition_id).draft_version_id is None
    finally:
        reader.close()


def test_an_archived_definition_is_shown_but_cannot_be_edited_published_or_given_a_draft(session, make_designer, ui):
    built = hw.build_lifecycle(session, "מחזור בארכיון", publish=True)
    wd.ensure_draft(session, built.definition_id)
    wd.archive_definition(session, built.definition_id)
    designer = make_designer(session, built.definition_id)
    assert designer.banner_label.text() == t("wfd.banner.archived") and not designer.is_editable()
    assert not designer.stage_panel.add_button.isEnabled()
    assert designer.stage_panel.add_button.toolTip() == t("wfd.lock.archived")
    assert not designer.publish_button.isEnabled() and not designer.discard_button.isEnabled()
    designer.add_stage()
    designer.publish()
    assert ui.dialogs_run == []
    assert designer.export_button.isEnabled()


# ------------------------------------------------------------------------------------------------ errors and signals


def test_a_change_the_service_refuses_is_explained_in_hebrew_and_the_screen_shows_the_real_state(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך מתיישן", ("בקשה", "טיפול", "סגירה"))
    keys = list(built.stages)
    designer = make_designer(session, built.definition_id)
    designer.select_stage(keys[1])
    wd.remove_stage(session, built.stages[keys[1]])  # another window removed the selected stage
    changes = []
    designer.changed.connect(lambda: changes.append(1))
    click(designer.stage_panel.remove_button)  # the designer still shows it: the service says it is gone
    assert len(ui.errors) == 1 and ui.error_messages()[0]
    assert changes == []  # nothing changed, so nothing is announced
    assert stage_names(designer) == ["בקשה", "סגירה"] and designer.selected_stage_key() in keys  # redrawn from the truth


def test_editing_a_draft_that_was_published_elsewhere_is_refused_inline(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך שפורסם בחלון אחר", ("בקשה", "סגירה"))
    designer = make_designer(session, built.definition_id)
    wd.publish_draft(session, built.definition_id)  # the open draft became a published version behind the designer's back
    seen: list[str] = []
    ui.script(tries(seen, {"name_edit": "שלב נוסף"}))
    click(designer.stage_panel.add_button)
    assert seen[0] and designer.description().stages[-1].name != "שלב נוסף"
    designer.refresh()
    assert designer.version_status() == "published" and not designer.is_editable()


def test_the_changed_signal_fires_once_per_real_change_and_never_for_a_cancelled_one(session, make_designer, ui):
    built = hw.make_linear(session, "תהליך לאותות", ("בקשה", "טיפול", "סגירה"))
    designer = make_designer(session, built.definition_id)
    changes = []
    designer.changed.connect(lambda: changes.append(1))
    ui.script(fill_and_accept(name_edit="שלב נוסף"))
    click(designer.stage_panel.add_button)
    assert len(changes) == 1
    click(designer.duplicate_button)
    assert len(changes) == 2
    click(designer.stage_panel.down_button)
    assert len(changes) == 3
    ui.answer(False)
    click(designer.stage_panel.remove_button)  # answered "no"
    ui.script(cancel)
    click(designer.stage_panel.edit_button)
    designer.refresh()
    designer.show_tab(txt.TAB_TRANSITIONS)
    assert len(changes) == 3
    click(designer.stage_panel.remove_button)
    assert len(changes) == 4


# ------------------------------------------------------------------------------------------------ a big process


def test_a_sixty_stage_process_stays_responsive_and_every_view_handles_it(session, make_designer, ui):
    names = tuple(f"שלב מספר {n}" for n in range(1, 61))
    built = hw.make_linear(session, "תהליך ארוך", names)
    keys = list(built.stages)
    for key in keys[::10]:
        wd.add_step_template(session, built.stages[key], f"צעד של {key}")
        wd.add_deliverable(session, built.stages[key], f"תוצר של {key}")
    designer = make_designer(session, built.definition_id)
    assert len(stage_names(designer)) == 60 and designer.stage_panel.table.rowCount() == 60
    assert len(designer.flowchart.graph().nodes) == 60 and len(transition_rows(designer)) == 59
    started = time.perf_counter()
    for key in (keys[59], keys[30], keys[0]):
        designer.select_stage(key)
        designer.show_tab(txt.TAB_TRANSITIONS)
        designer.show_tab(txt.TAB_STEPS)
    click(designer.stage_panel.down_button)  # the first stage now follows the second: its advance points backwards
    assert finding_codes(designer) == ["transition_not_forward"]
    click(designer.stage_panel.up_button)
    type_search(designer, "מספר 5")
    assert len(listed_names(designer)) == 15  # every stage whose number contains a 5
    type_search(designer, "")
    designer.refresh()
    elapsed = time.perf_counter() - started
    assert elapsed < 6.0, f"{elapsed:.2f}s for a handful of interactions on 60 stages"
    assert designer.findings() == [] and designer.validation.summary.text() == t("wfd.validation.ok")
    designer.select_stage(keys[59])
    assert designer.selected_stage().name == "שלב מספר 60" and designer.stage_panel.table.currentRow() == 59
    assert designer.flowchart.selected_key() == keys[59]


# ------------------------------------------------------------------------------------------------ layout, keys, theme


def test_the_split_gives_the_stage_list_a_third_of_the_width_and_never_less_than_its_minimum():
    from researchmanager.ui.editors.workflow_designer import STAGE_COLUMN_MIN, split_sizes

    assert split_sizes(1200, 6) == [398, 796]
    assert split_sizes(600, 6)[0] == STAGE_COLUMN_MIN  # a narrow window keeps the list readable
    assert split_sizes(100, 6) == [94, 0] and split_sizes(0) == [0, 0]
    assert all(sum(split_sizes(width, 6)) == width - 6 for width in (6, 50, 300, 740, 1100, 4000))


def test_the_designer_is_laid_out_master_detail_with_the_list_in_a_third_of_the_width(session, make_designer, linear):
    designer = make_designer(session, linear.definition_id, size=(1100, 700))
    first, second = designer.splitter.sizes()
    assert designer.splitter.count() == 2 and 300 <= first <= 420 and second > first
    narrow = make_designer(session, linear.definition_id, size=(760, 520))
    assert narrow.splitter.sizes()[0] >= narrow.stage_panel.minimumSizeHint().width()


def test_the_stage_key_is_shown_left_to_right_and_explained_next_to_the_stage(session, make_designer, linear):
    designer = make_designer(session, linear.definition_id)
    summary = designer.summary
    assert summary.key_label.text() == designer.selected_stage_key()
    assert summary.key_label.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert summary.key_note.text() == t("wfd.summary.key_note") and summary.key_note.isVisibleTo(summary)
    assert "מזהה השלב" in designer.stage_panel.table.item(0, 1).toolTip()  # the list says what the key is, too


def test_insert_adds_a_stage_and_delete_removes_the_selected_one_from_the_keyboard(session, make_designer, ui, linear):
    designer = make_designer(session, linear.definition_id)
    focus(designer.stage_panel.table)
    ui.script(fill_and_accept(name_edit="נוסף בלחיצה על Insert"))
    press(designer.stage_panel.table, Qt.Key.Key_Insert)
    assert stage_names(designer)[1] == "נוסף בלחיצה על Insert"
    press(designer.stage_panel.table, Qt.Key.Key_Delete)
    assert stage_names(designer) == ["התחלה", "ביצוע", "סיום"] and ui.confirms
    designer.show_tab(txt.TAB_GATES)
    focus(designer.gates_panel.add_button)  # an empty list has no table to focus: any control of the panel will do
    ui.script(fill_and_accept(name_edit="שער מהמקלדת"))
    press(designer.gates_panel.add_button, Qt.Key.Key_Insert)
    assert panel_names(designer.gates_panel) == ["שער מהמקלדת"]


def test_switching_the_theme_recolours_the_status_chip_and_the_diagram_without_losing_the_state(
    session, make_designer, ui, linear, rtl_app
):
    from researchmanager.ui import theme

    designer = make_designer(session, linear.definition_id)
    designer.select_stage(list(linear.stages)[1])
    light = designer.status_label.styleSheet()
    try:
        theme.apply_theme(rtl_app, "dark")
        designer.refresh_theme()
        assert designer.status_label.styleSheet() != light
        assert designer.selected_stage().name == "ביצוע" and designer.flowchart.selected_key() == designer.selected_stage_key()
    finally:
        theme.apply_theme(rtl_app, "light")
    designer.refresh_theme()
    assert designer.status_label.styleSheet() == light
