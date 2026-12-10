"""The dialogs of the workflow designer, opened on their own: defaults, inline errors in Hebrew, the discard question,
read-only mode and what each one writes through the real services.

(``test_ui_designer.py`` drives the same dialogs from inside the designer; here every rule of the form is looked at.)
"""

from __future__ import annotations

import helpers_designer as hd
import helpers_runtime as hr
import helpers_workflow as hw
import pytest
from helpers_designer import fill
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLabel

from researchmanager.core import workflow as wf
from researchmanager.core import workflow_defs as wd
from researchmanager.core import worktypes as wt
from researchmanager.errors import ValidationError
from researchmanager.i18n import t
from researchmanager.ui.editors import workflow_designer_ops as ops
from researchmanager.ui.editors import workflow_designer_text as txt
from researchmanager.ui.editors.gate_dialog import GateDialog
from researchmanager.ui.editors.publish_dialog import PublishDialog
from researchmanager.ui.editors.stage_dialog import RenameStageDialog, StageDialog
from researchmanager.ui.editors.transition_dialog import TransitionDialog
from researchmanager.ui.editors.workflow_designer_import import ImportDialog
from researchmanager.ui.editors.workflow_designer_items import DeliverableDialog, RequiredFieldsDialog, StepDialog
from researchmanager.ui.editors.workflow_designer_parts import VersionHistoryDialog

ui = hd.ui  # fixtures of the shared helper module (a plain assignment keeps linters quiet about re-imports)


@pytest.fixture
def built(session):
    return hw.build_experiments(session, "תהליך לדיאלוגים")


def describe(session, built):
    return wd.describe_version(session.conn, built.version_id)


def accept(dialog) -> str:
    """Press save; returns the inline error ('' when it saved)."""
    dialog.accept()
    return dialog.error_label.text()


# ------------------------------------------------------------------------------------------------ stage dialog


def test_the_new_stage_dialog_starts_empty_explains_the_key_and_makes_the_first_stage_initial(rtl_app, session):
    version_id = wd.ensure_draft(session, wd.create_definition(session, "תהליך ריק לדיאלוג"))
    first = StageDialog(session, version_id=version_id, is_first=True)
    assert first.name_edit.text() == "" and first.initial.isChecked() and not first.is_dirty()
    assert first.windowTitle() == t("wfd.stage_dialog.new_title")
    assert first.duration.value() == -1 and first.duration.specialValueText() == t("wfd.stage_dialog.no_duration")
    other = StageDialog(session, version_id=version_id, is_first=False)
    assert not other.initial.isChecked()
    texts = [label.text() for label in first.findChildren(QLabel)]
    assert t("wfd.stage_dialog.key_new") in texts and t("wfd.stage_dialog.key_note") in texts


def test_saving_a_new_stage_writes_every_field_and_reports_its_id(rtl_app, session):
    version_id = wd.ensure_draft(session, wd.create_definition(session, "תהליך לשמירת שלב"))
    dialog = StageDialog(session, version_id=version_id, is_first=True)
    fill(dialog, name_edit="  בדיקת התאמה  ", description="תיאור\nבשתי שורות", duration=5, basis="workdays",
         owner="מנהל", reviewer="בקר", entry="נכנסים כשיש בקשה", exit="יוצאים כשיש החלטה", steps_done=True)
    assert dialog.is_dirty() and accept(dialog) == ""
    stage = wd.describe_version(session.conn, version_id).stages[0]
    assert dialog.result() == QDialog.DialogCode.Accepted and dialog.stage_id == stage.id
    assert (stage.name, stage.description, stage.duration_days, stage.duration_basis) == (
        "בדיקת התאמה", "תיאור\nבשתי שורות", 5, "workdays")
    assert (stage.owner_label, stage.reviewer_label, stage.entry_criteria, stage.exit_criteria) == (
        "מנהל", "בקר", "נכנסים כשיש בקשה", "יוצאים כשיש החלטה")
    assert stage.is_initial and stage.require_steps_done and not stage.is_terminal and stage.stage_key.startswith("stage_")


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"name_edit": "   "}, t("error.required")),
        ({"name_edit": "שלב", "initial": True, "optional": True}, t("wfd.stage_dialog.initial_optional")),
    ],
)
def test_the_stage_dialog_refuses_incomplete_input_before_touching_the_data(rtl_app, session, fields, message):
    version_id = wd.ensure_draft(session, wd.create_definition(session, "תהליך לשגיאות שלב"))
    dialog = StageDialog(session, version_id=version_id)
    fill(dialog, **fields)
    assert accept(dialog) == message and dialog.result() != QDialog.DialogCode.Accepted
    assert wd.describe_version(session.conn, version_id).stages == ()


@pytest.mark.parametrize("name", ["C:\\Users\\x\\file.txt", "\\\\server\\share\\x", "https://example.org/x", "a\x07b"])
def test_text_that_looks_like_a_path_or_has_control_characters_is_refused_in_hebrew(rtl_app, session, name):
    version_id = wd.ensure_draft(session, wd.create_definition(session, "תהליך לטקסט מסוכן"))
    dialog = StageDialog(session, version_id=version_id)
    fill(dialog, name_edit=name)
    message = accept(dialog)
    assert message and message != t("error.required")
    assert any("\u05d0" <= ch <= "\u05ea" for ch in message)  # the explanation is in Hebrew
    assert wd.describe_version(session.conn, version_id).stages == ()


def test_the_stage_limit_is_explained_inline_instead_of_crashing(rtl_app, session):
    version_id = wd.ensure_draft(session, wd.create_definition(session, "תהליך מלא"))
    for number in range(100):
        wd.add_stage(session, version_id, f"שלב {number}")
    dialog = StageDialog(session, version_id=version_id)
    fill(dialog, name_edit="אחד יותר מדי")
    assert str(wd.LIMITS["stages"]) in accept(dialog)


def test_editing_a_stage_shows_its_key_read_only_and_saves_only_what_changed(rtl_app, session, built):
    stage = describe(session, built).stage("verify")
    dialog = StageDialog(session, version_id=built.version_id, stage=stage)
    assert dialog.windowTitle() == t("wfd.stage_dialog.edit_title") and not dialog.is_dirty()
    assert dialog.name_edit.text() == stage.name and dialog.reviewer.text() == "בודק"
    keys = [label for label in dialog.findChildren(QLabel) if label.text() == stage.stage_key]
    assert keys and keys[0].layoutDirection() == Qt.LayoutDirection.LeftToRight  # the key is LTR text
    assert t("wfd.stage_dialog.key_note") in [label.text() for label in dialog.findChildren(QLabel)]
    fill(dialog, owner="אחראי חדש")
    assert accept(dialog) == "" and dialog.stage_id == stage.id
    after = describe(session, built).stage("verify")
    assert after.owner_label == "אחראי חדש" and after.name == stage.name and after.stage_key == stage.stage_key


def test_making_a_later_stage_initial_moves_the_mark_and_an_optional_one_cannot_be_initial(rtl_app, session, built):
    desc = describe(session, built)
    dialog = StageDialog(session, version_id=built.version_id, stage=desc.stage("design"))
    fill(dialog, initial=True)
    assert accept(dialog) == ""
    initial = [s.stage_key for s in describe(session, built).stages if s.is_initial]
    assert initial == ["design"]  # the single initial flag moved; the old one is cleared
    dialog = StageDialog(session, version_id=built.version_id, stage=desc.stage("prepare"))  # an optional stage
    fill(dialog, initial=True)
    assert accept(dialog) == t("wfd.stage_dialog.initial_optional")


def test_cancelling_a_changed_form_asks_and_an_untouched_one_does_not(rtl_app, session, built, ui):
    stage = describe(session, built).stage("goal")
    untouched = StageDialog(session, version_id=built.version_id, stage=stage)
    closed: list[str] = []
    untouched.rejected.connect(lambda: closed.append("untouched"))
    untouched.reject()
    assert ui.confirms == [] and closed == ["untouched"]
    changed = StageDialog(session, version_id=built.version_id, stage=stage)
    changed.rejected.connect(lambda: closed.append("changed"))
    fill(changed, name_edit="שם אחר")
    ui.answer(False)  # "keep editing"
    changed.reject()
    assert ui.confirms == [t("form.unsaved_text")] and closed == ["untouched"]  # still open
    changed.reject()  # "discard"
    assert len(ui.confirms) == 2 and closed == ["untouched", "changed"]
    assert describe(session, built).stage("goal").name == stage.name


def test_a_read_only_stage_dialog_shows_the_data_with_every_input_disabled_and_only_a_close_button(
    rtl_app, session, built
):
    dialog = StageDialog(session, version_id=built.version_id, stage=describe(session, built).stage("design"),
                         read_only=True)
    assert dialog.save_button is None and dialog.read_only_label.isVisibleTo(dialog)
    assert not any(widget.isEnabled() for widget in (dialog.name_edit, dialog.description, dialog.initial,
                                                     dialog.terminal, dialog.optional, dialog.duration, dialog.basis,
                                                     dialog.owner, dialog.reviewer, dialog.entry, dialog.exit,
                                                     dialog.steps_done))
    assert dialog.name_edit.text() == "תכנון הניסוי"
    dialog.accept()  # Enter in a read-only dialog just closes it
    assert dialog.result() == QDialog.DialogCode.Rejected


def test_a_stage_of_a_published_version_cannot_be_saved_and_the_dialog_says_so(rtl_app, session):
    published = hw.make_linear(session, "תהליך שפורסם לדיאלוג", publish=True)
    stage = wd.describe_version(session.conn, published.version_id).stages[0]
    dialog = StageDialog(session, version_id=published.version_id, stage=stage)
    fill(dialog, name_edit="שינוי אסור")
    assert accept(dialog) != "" and wd.describe_version(session.conn, published.version_id).stages[0].name == stage.name


def test_the_rename_dialog_changes_only_the_name_and_keeps_the_key(rtl_app, session, built, ui):
    stage = describe(session, built).stage("analyze")
    dialog = RenameStageDialog(session, stage)
    assert dialog.name_edit.text() == stage.name and dialog.name_edit.selectedText() == stage.name
    assert not dialog.is_dirty()
    fill(dialog, name_edit="   ")
    assert accept(dialog) == t("error.required")
    fill(dialog, name_edit="ניתוח סטטיסטי")
    assert accept(dialog) == ""
    after = describe(session, built).stage("analyze")
    assert after.name == "ניתוח סטטיסטי" and after.stage_key == "analyze" and after.duration_days == stage.duration_days


# ------------------------------------------------------------------------------------------------ transition dialog


def test_every_kind_is_explained_when_chosen_and_loops_and_time_are_explained_always(rtl_app, session, built):
    stages = describe(session, built).stages
    dialog = TransitionDialog(session, stages=stages)
    for kind in ("advance", "skip", "branch", "rework", "reopen"):
        dialog.kind_combo.set_value(kind)
        assert dialog.kind_hint.text() == txt.kind_hint(kind)
    assert "מותרות" in dialog.loops_note.text() and "לעולם אינו משלים שלב" in dialog.time_note.text()
    assert dialog.from_combo.value() == stages[0].id and dialog.to_combo.value() == stages[1].id  # the natural next move


def test_the_dialog_tells_before_saving_what_validation_will_say_about_the_chosen_move(rtl_app, session, built):
    stages = describe(session, built).stages
    by_key = {s.stage_key: s for s in stages}
    dialog = TransitionDialog(session, stages=stages, from_stage_id=by_key["verify"].id, to_stage_id=by_key["goal"].id)
    dialog.kind_combo.set_value("advance")
    assert dialog.geometry_hint.isVisibleTo(dialog)  # an advance must go forward
    assert t("wfd.transition_dialog.warning_head") in dialog.geometry_hint.text()
    dialog.kind_combo.set_value("rework")
    assert not dialog.geometry_hint.isVisibleTo(dialog)  # a rework back to an earlier stage is fine
    dialog.to_combo.set_value(by_key["summarize"].id)
    assert dialog.geometry_hint.isVisibleTo(dialog)  # ... but not forward
    assert [p.code for p in dialog.current_problems()] == ["rework_target_not_earlier"]
    dialog.from_combo.set_value(by_key["goal"].id)
    dialog.to_combo.set_value(by_key["goal"].id)
    dialog.kind_combo.set_value("advance")
    assert t("error.wf_self_transition") in dialog.geometry_hint.text()
    dialog.kind_combo.set_value("rework")
    assert t("error.wf_self_transition") not in dialog.geometry_hint.text()  # a stage may loop on itself


def test_saving_a_transition_writes_kind_label_and_reason_and_reports_its_id(rtl_app, session, built):
    by_key = {s.stage_key: s for s in describe(session, built).stages}
    dialog = TransitionDialog(session, stages=list(by_key.values()), from_stage_id=by_key["analyze"].id,
                              to_stage_id=by_key["design"].id)
    fill(dialog, kind_combo="rework", label_edit="  חזרה לתכנון  ", reason=True)
    assert accept(dialog) == "" and dialog.transition_id is not None
    saved = next(tr for tr in describe(session, built).transitions if tr.id == dialog.transition_id)
    assert (saved.from_key, saved.to_key, saved.kind, saved.label, saved.requires_reason) == (
        "analyze", "design", "rework", "חזרה לתכנון", True)


def test_a_duplicate_transition_is_refused_inline_and_nothing_is_added(rtl_app, session, built):
    by_key = {s.stage_key: s for s in describe(session, built).stages}
    before = len(describe(session, built).transitions)
    dialog = TransitionDialog(session, stages=list(by_key.values()), from_stage_id=by_key["goal"].id,
                              to_stage_id=by_key["design"].id)  # goal -> design (advance) exists already
    message = accept(dialog)
    assert message and dialog.result() != QDialog.DialogCode.Accepted
    assert len(describe(session, built).transitions) == before


def test_an_existing_transitions_ends_are_fixed_and_its_other_attributes_can_change(rtl_app, session, built):
    desc = describe(session, built)
    transition = next(tr for tr in desc.transitions if tr.label == "ניתוח מחדש")
    dialog = TransitionDialog(session, stages=desc.stages, transition=transition)
    assert not dialog.from_combo.isEnabled() and not dialog.to_combo.isEnabled()
    assert (dialog.from_combo.value(), dialog.to_combo.value()) == (transition.from_stage_id, transition.to_stage_id)
    assert dialog.kind_combo.value() == "rework" and dialog.reason.isChecked() and not dialog.is_dirty()
    assert t("wfd.transition_dialog.endpoints_fixed") in [
        label.text() for label in dialog.findChildren(QLabel)]
    fill(dialog, label_edit="")
    assert accept(dialog) == "" and dialog.transition_id == transition.id
    after = next(tr for tr in describe(session, built).transitions if tr.id == transition.id)
    assert after.label is None and after.requires_reason


def test_a_read_only_transition_dialog_cannot_save(rtl_app, session, built):
    desc = describe(session, built)
    dialog = TransitionDialog(session, stages=desc.stages, transition=desc.transitions[0], read_only=True)
    assert dialog.save_button is None and not dialog.label_edit.isEnabled() and not dialog.kind_combo.isEnabled()
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Rejected


# ------------------------------------------------------------------------------------------------ gate dialog


def placements(stage):
    return [(txt.applies_on_label(w), stage.id, w) for w in ("exit", "entry")]


def test_the_gate_dialog_says_an_override_needs_a_reason_and_explains_each_kind(rtl_app, session, built):
    stage = describe(session, built).stage("analyze")
    dialog = GateDialog(session, placements=placements(stage))
    assert dialog.override.text() == "מעקף מותר רק עם סיבה" and not dialog.override.isChecked()
    for kind in ("approval", "checklist", "deliverable"):
        dialog.kind_combo.set_value(kind)
        assert dialog.kind_hint.text() == txt.gate_kind_hint(kind)
    assert t("wfd.gate_dialog.override_hint") in [
        label.text() for label in dialog.findChildren(QLabel)]


def test_a_deliverable_gate_on_a_stage_without_deliverables_warns_that_publishing_will_be_blocked(
    rtl_app, session, built
):
    desc = describe(session, built)
    counts = {s.id: len(s.deliverables) for s in desc.stages}
    empty, full = desc.stage("analyze"), desc.stage("execute")
    dialog = GateDialog(session, placements=placements(empty), deliverable_counts=counts)
    assert not dialog.deliverable_warning.isVisibleTo(dialog)
    dialog.kind_combo.set_value("deliverable")
    assert dialog.deliverable_warning.isVisibleTo(dialog)
    assert dialog.deliverable_warning.text() == t("wfd.gate_dialog.no_deliverables")
    dialog.kind_combo.set_value("checklist")
    assert not dialog.deliverable_warning.isVisibleTo(dialog)
    other = GateDialog(session, placements=placements(full), deliverable_counts=counts)
    other.kind_combo.set_value("deliverable")
    assert not other.deliverable_warning.isVisibleTo(other)


def test_saving_a_gate_writes_place_kind_approver_and_override(rtl_app, session, built):
    stage = describe(session, built).stage("analyze")
    dialog = GateDialog(session, placements=placements(stage))
    assert accept(dialog) == t("error.required")  # the name is required
    combo = dialog.where_combo
    fill(dialog, name_edit="אישור ניתוח", kind_combo="approval", approver="מנהל המעבדה", description="בדיקה אחרונה",
         override=True)
    combo.set_value(combo.itemData(1))
    assert accept(dialog) == "" and dialog.gate_id is not None
    gate = next(g for g in describe(session, built).stage("analyze").gates if g.id == dialog.gate_id)
    assert (gate.name, gate.kind, gate.applies_on, gate.approver_label, gate.allow_override, gate.description) == (
        "אישור ניתוח", "approval", "entry", "מנהל המעבדה", True, "בדיקה אחרונה")


def test_editing_a_gate_starts_from_its_values_and_a_blank_name_is_refused(rtl_app, session, built):
    stage = describe(session, built).stage("prepare")
    gate = stage.gates[0]
    dialog = GateDialog(session, placements=placements(stage), gate=gate)
    assert dialog.windowTitle() == t("wfd.gate_dialog.edit_title") and not dialog.is_dirty()
    assert (dialog.name_edit.text(), dialog.kind_combo.value(), dialog.approver.text(), dialog.override.isChecked()) == (
        gate.name, gate.kind, "ראש המעבדה", True)
    fill(dialog, name_edit=" ")
    assert accept(dialog) == t("error.required")
    fill(dialog, name_edit="אישור התחלה", override=False)
    assert accept(dialog) == "" and dialog.gate_id == gate.id
    after = describe(session, built).stage("prepare").gates[0]
    assert after.name == "אישור התחלה" and not after.allow_override and after.uid == gate.uid


def test_a_read_only_gate_dialog_is_view_only(rtl_app, session, built):
    stage = describe(session, built).stage("prepare")
    dialog = GateDialog(session, placements=placements(stage), gate=stage.gates[0], read_only=True)
    assert dialog.save_button is None and not dialog.override.isEnabled() and not dialog.name_edit.isEnabled()


# ------------------------------------------------------------------------------------------------ steps / deliverables


def test_a_step_without_a_weight_stores_none_and_a_weight_of_zero_means_none(rtl_app, session, built):
    stage = describe(session, built).stage("design")
    dialog = StepDialog(session, stage_id=stage.id)
    assert dialog.weight.specialValueText() == t("wfd.step_dialog.no_weight") and dialog.weight.value() == 0.0
    fill(dialog, name_edit="צעד בלי משקל")
    assert accept(dialog) == "" and dialog.step_id is not None
    saved = describe(session, built).stage("design").step_templates[-1]
    assert saved.name == "צעד בלי משקל" and saved.weight is None
    weighted = StepDialog(session, stage_id=stage.id)
    fill(weighted, name_edit="צעד עם משקל", weight=2.5, description="שורה\nשנייה")
    assert accept(weighted) == ""
    saved = describe(session, built).stage("design").step_templates[-1]
    assert (saved.weight, saved.description) == (2.5, "שורה\nשנייה")


def test_editing_a_step_leaves_a_weight_the_spin_box_cannot_show_untouched(rtl_app, session, built):
    stage = describe(session, built).stage("analyze")
    step = stage.step_templates[0]
    wd.update_step_template(session, step.id, weight=1.2345678)  # more decimals than the spin box keeps
    step = describe(session, built).stage("analyze").step_templates[0]
    dialog = StepDialog(session, stage_id=stage.id, step=step)
    fill(dialog, name_edit="ניתוח משופר")
    assert accept(dialog) == ""
    assert describe(session, built).stage("analyze").step_templates[0].weight == 1.2345678


def test_a_deliverable_is_required_by_default_and_can_be_made_optional(rtl_app, session, built):
    stage = describe(session, built).stage("analyze")
    dialog = DeliverableDialog(session, stage_id=stage.id)
    assert dialog.required.isChecked() and accept(dialog) == t("error.required")
    fill(dialog, name_edit="גרף תוצאות", required=False, description="PNG")
    assert accept(dialog) == "" and dialog.deliverable_id is not None
    saved = describe(session, built).stage("analyze").deliverables[-1]
    assert (saved.name, saved.required, saved.description) == ("גרף תוצאות", False, "PNG")
    again = DeliverableDialog(session, stage_id=stage.id, deliverable=saved)
    assert not again.required.isChecked() and again.name_edit.text() == "גרף תוצאות" and not again.is_dirty()


def test_step_and_deliverable_dialogs_are_view_only_in_read_only_mode(rtl_app, session, built):
    stage = describe(session, built).stage("execute")
    step = StepDialog(session, stage_id=stage.id, step=stage.step_templates[0], read_only=True)
    deliverable = DeliverableDialog(session, stage_id=stage.id, deliverable=stage.deliverables[0], read_only=True)
    for dialog in (step, deliverable):
        assert dialog.save_button is None and not dialog.name_edit.isEnabled()


# ------------------------------------------------------------------------------------------------ required fields


def option_text(label: str, work_type: str) -> str:
    return t("wfd.fields_dialog.option", label=label, type=wt.field_type_label("text"), work_type=work_type)


def test_the_field_picker_flags_fields_that_are_no_longer_available_or_not_linked(rtl_app, session, built):
    type_name = "סוג של תהליך לדיאלוגים"
    type_id = next(r["id"] for r in wt.list_work_types(session.conn) if r["name"] == type_name)
    wt.set_default_workflow(session, type_id, built.definition_id)
    wt.archive_field(session, built.fields["objective"])
    stage = describe(session, built).stage("goal")
    dialog = RequiredFieldsDialog(session, stage, ops.field_options(session.conn, built.definition_id, stage),
                                  linked_names=[type_name])
    texts = [dialog.list.item(i).text() for i in range(dialog.list.count())]
    assert t("wfd.fields_dialog.unavailable", text=option_text("שדה objective", type_name)) in texts  # held, archived
    assert option_text("שדה hypothesis", type_name) in texts and option_text("שדה protocol_version", type_name) in texts
    assert set(dialog.checked_ids()) == {built.fields["objective"], built.fields["hypothesis"]}
    assert not dialog.empty_label.isVisibleTo(dialog) and not dialog.is_dirty()
    dialog.list.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert dialog.is_dirty()
    wt.set_default_workflow(session, type_id, None)  # the process is no longer linked: what is held is flagged so
    options = ops.field_options(session.conn, built.definition_id, stage)
    unlinked = RequiredFieldsDialog(session, stage, options, linked_names=[])
    assert t("wfd.fields_dialog.unlinked", text=option_text("שדה hypothesis", type_name)) in [
        unlinked.list.item(i).text() for i in range(unlinked.list.count())]


def test_the_field_picker_without_options_says_how_to_get_some_and_saving_clears_the_requirements(
    rtl_app, session, built
):
    nothing = RequiredFieldsDialog(session, describe(session, built).stage("verify"), [], linked_names=[])
    assert nothing.empty_label.isVisibleTo(nothing) and nothing.empty_label.text() == t("wfd.fields_dialog.empty")
    assert t("wfd.fields_dialog.intro_unlinked") in [label.text() for label in nothing.findChildren(QLabel)]
    stage = describe(session, built).stage("goal")
    assert len(stage.required_fields) == 2
    emptied = RequiredFieldsDialog(session, stage, ops.field_options(session.conn, built.definition_id, stage),
                                   linked_names=[])
    for index in range(emptied.list.count()):
        emptied.list.item(index).setCheckState(Qt.CheckState.Unchecked)
    assert accept(emptied) == "" and describe(session, built).stage("goal").required_fields == ()
    assert emptied.selected_ids == []


def test_the_field_picker_is_view_only_in_read_only_mode(rtl_app, session, built):
    stage = describe(session, built).stage("goal")
    dialog = RequiredFieldsDialog(session, stage, ops.field_options(session.conn, built.definition_id, stage),
                                  read_only=True)
    assert dialog.save_button is None and not dialog.list.isEnabled()


# ------------------------------------------------------------------------------------------------ publish dialog


def test_the_publish_dialog_of_a_first_version_says_there_is_nothing_to_compare(rtl_app, session):
    draft = hw.make_linear(session, "תהליך לפרסום ראשון", ("בקשה", "סגירה"))
    dialog = PublishDialog(session, draft.definition_id)
    assert dialog.tree is None and dialog.previous is None and dialog.problems == []
    assert dialog.verdict.text() == t("wfd.publish.ready") and dialog.save_button.isEnabled()
    assert not dialog.problem_list.isVisibleTo(dialog)
    assert dialog.save_button.text() == t("wfd.publish.confirm")
    assert t("wfd.publish.first_version") in [label.text() for label in dialog.findChildren(QLabel)]


def test_publishing_stores_the_note_and_prefills_the_one_written_before(rtl_app, session):
    draft = hw.make_linear(session, "תהליך להערת גרסה", ("בקשה", "סגירה"))
    wd.set_draft_notes(session, draft.version_id, "הערה שנכתבה קודם")
    dialog = PublishDialog(session, draft.definition_id)
    assert dialog.notes.toPlainText() == "הערה שנכתבה קודם"
    dialog.notes.setPlainText("הגרסה הראשונה של התהליך")
    assert accept(dialog) == "" and dialog.published_version_id == draft.version_id
    assert wd.latest_published(session.conn, draft.definition_id).notes == "הגרסה הראשונה של התהליך"


def test_the_publish_dialog_with_only_advice_still_allows_publishing(rtl_app, session):
    draft = hw.make_linear(session, "תהליך עם המלצה", ("בקשה", "סגירה"))
    wd.add_gate(session, draft.stages[next(iter(draft.stages))], "אישור פתיחה", kind="approval")
    dialog = PublishDialog(session, draft.definition_id)
    assert dialog.problems == [] and dialog.save_button.isEnabled()
    assert dialog.verdict.text() == t("wfd.publish.ready_warnings", count=1)
    assert dialog.problem_list.isVisibleTo(dialog) and dialog.problem_list.count() == 1


def test_the_publish_dialog_counts_the_items_that_stay_on_the_old_version(rtl_app, session):
    built = hw.make_linear(session, "תהליך עם פריטים רצים", publish=True)
    task = hr.make_task(session, title="משימה רצה")
    wf.start_instance(session, "task", task, definition_id=built.definition_id)
    wd.ensure_draft(session, built.definition_id)
    dialog = PublishDialog(session, built.definition_id)
    assert t("wfd.publish.pinning_count", count=1) in dialog.pinning_label.text()
    assert dialog.pinning_label.text().startswith(t("wfd.publish.pinning"))
    assert dialog.tree is not None and dialog.previous.version_no == 1


def test_the_publish_dialog_needs_an_open_draft(rtl_app, session):
    published = hw.make_linear(session, "תהליך בלי טיוטה", publish=True)
    with pytest.raises(ValidationError):
        PublishDialog(session, published.definition_id)


# ------------------------------------------------------------------------------------------------ history and import


def test_the_history_dialog_picks_a_version_with_the_button_and_with_a_double_click(rtl_app, session):
    built = hw.make_linear(session, "תהליך להיסטוריה", publish=True)
    wd.ensure_draft(session, built.definition_id)
    versions = wd.list_versions(session.conn, built.definition_id)
    dialog = VersionHistoryDialog(session.conn, built.definition_id, shown_version_id=versions[-1].id)
    assert dialog.view.current_id() == versions[-1].id and dialog.view_button.isEnabled()
    dialog.view.select_id(versions[0].id)
    dialog.accept()
    assert dialog.chosen_version_id == versions[0].id
    closed = VersionHistoryDialog(session.conn, built.definition_id)
    closed.reject()
    assert closed.chosen_version_id is None


def test_the_import_dialog_warns_when_the_name_is_taken_and_lists_every_problem_of_a_bad_template(
    rtl_app, session, built
):
    from researchmanager.core import workflow_io

    data = workflow_io.export_definition(session.conn, built.definition_id, version_id=built.version_id)
    summary = workflow_io.validate_template(data)
    dialog = ImportDialog(session, data, summary)
    assert dialog.name_edit.text() == "תהליך לדיאלוגים" and dialog.duplicate_warning.isVisibleTo(dialog)
    dialog.name_edit.setText("שם פנוי")
    assert not dialog.duplicate_warning.isVisibleTo(dialog)
    assert dialog.count_labels["wfd.import.stages"].text() == "8"
    assert [dialog.stage_list.item(i).text() for i in range(dialog.stage_list.count())][0] == "הגדרת מטרת הניסוי"
    dialog.show_problems([wd.Problem("no_stages", None, "x")])
    assert dialog.problem_list.count() == 1 and dialog.problem_list.isVisibleTo(dialog)
    dialog.show_problems([])
    assert not dialog.problem_list.isVisibleTo(dialog)


# ------------------------------------------------------------------------------------------------ small screens


def _dialogs_with_a_scroll_area(session, built):
    from researchmanager.core import workflow_io

    data = workflow_io.export_definition(session.conn, built.definition_id, version_id=built.version_id)
    desc = describe(session, built)
    stage = desc.stage("analyze")
    return [
        StageDialog(session, version_id=built.version_id),
        TransitionDialog(session, stages=desc.stages),
        GateDialog(session, placements=placements(stage)),
        ImportDialog(session, data, workflow_io.validate_template(data)),
        RequiredFieldsDialog(session, stage, ops.field_options(session.conn, built.definition_id, stage)),
    ]


def test_the_tall_dialogs_scroll_on_a_small_screen_while_the_error_line_and_buttons_stay_in_view(
    rtl_app, session, built
):
    # a dialog opened on a short screen must not squeeze its rows: the form scrolls, the refusal and the buttons do not
    for dialog in _dialogs_with_a_scroll_area(session, built):
        name = type(dialog).__name__
        scroll = dialog.scroll_area
        assert not scroll.isAncestorOf(dialog.error_label) and not scroll.isAncestorOf(dialog.buttons), name
        dialog.resize(dialog.width(), 240)
        dialog.show()
        rtl_app.processEvents()
        if not isinstance(dialog, RequiredFieldsDialog):  # a short list of fields may fit even a small screen
            assert scroll.verticalScrollBar().maximum() > 0, name  # taller than the viewport: it scrolls
        assert dialog.error_label.parentWidget() is dialog and dialog.buttons.isVisibleTo(dialog), name
        assert scroll.height() >= 60, name  # a usable height, not a sliver
        dialog.close()
