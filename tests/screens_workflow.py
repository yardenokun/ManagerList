"""Screen registrations for the workflow designer (merged into tests/screens.py).

Every QWidget subclass of the designer (the designer itself, its list / summary / validation / history parts and all
its dialogs) is registered with realistic Hebrew data: the eight-stage experiment process and the seven-stage lifecycle
of ``helpers_workflow``, built through the services.

Factories may run more than once on the same workspace (the clipping test builds each screen at two sizes), so every
definition is looked up by name first and built only when it is missing (``_ensure``).
"""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

import helpers_workflow as hw
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_io
from researchmanager.core import worktypes as wt
from researchmanager.ui.editors import workflow_designer_text as txt
from researchmanager.ui.editors.gate_dialog import GateDialog
from researchmanager.ui.editors.publish_dialog import PublishDialog
from researchmanager.ui.editors.stage_dialog import RenameStageDialog, StageDialog
from researchmanager.ui.editors.transition_dialog import TransitionDialog
from researchmanager.ui.editors.workflow_designer import WorkflowDesigner
from researchmanager.ui.editors.workflow_designer_import import ImportDialog
from researchmanager.ui.editors.workflow_designer_items import DeliverableDialog, RequiredFieldsDialog, StepDialog
from researchmanager.ui.editors.workflow_designer_ops import field_options
from researchmanager.ui.editors.workflow_designer_parts import (
    ItemPanel,
    PlaceholderStack,
    StageSummary,
    ValidationPanel,
    VersionHistoryDialog,
)
from researchmanager.ui.widgets.entity_table import Column
from screen_env import ScreenEnv, open_session

EXPERIMENTS = "תהליך ניסוי מדעי"
LIFECYCLE = "מחזור חיי פרויקט"
PROBLEMS = "תהליך בעבודה (עם בעיות)"
PUBLISH_DRAFT = "תהליך לפרסום"
EMPTY = "תהליך חדש וריק"
HISTORY = "תהליך עם היסטוריה"


# ------------------------------------------------------------------------------------------------ builders


def _find(session, name: str) -> int | None:
    return next((d.id for d in wd.list_definitions(session.conn, include_archived=True) if d.name == name), None)


def _ensure(session, name: str, build) -> int:
    """The id of the definition called ``name``; ``build(session, name)`` creates it when it does not exist yet."""
    found = _find(session, name)
    return found if found is not None else build(session, name).definition_id


def _experiments(session) -> int:
    """The eight-stage experiment process; its work type (which owns three fields) uses it as its default process,
    so the designer offers those fields as stage requirements."""
    definition_id = _ensure(session, EXPERIMENTS, lambda s, n: hw.build_experiments(s, n))
    work_type = next(r for r in wt.list_work_types(session.conn) if r["name"] == f"סוג של {EXPERIMENTS}")
    if work_type["default_workflow_id"] != definition_id:
        wt.set_default_workflow(session, work_type["id"], definition_id)
    return definition_id


def _lifecycle(session) -> int:
    return _ensure(session, LIFECYCLE, lambda s, n: hw.build_lifecycle(s, n, publish=True))


def _problems(session) -> int:
    def build(s, name):
        definition = wd.create_definition(s, name)
        version = wd.ensure_draft(s, definition)
        first = wd.add_stage(s, version, "קבלת הבקשה", is_initial=True)
        second = wd.add_stage(s, version, "בדיקה ראשונית")
        wd.add_stage(s, version, "סגירה")
        wd.add_transition(s, first, second, "advance")
        wd.add_gate(s, second, "בדיקת תוצר", kind="deliverable")
        return hw.Built(definition, version)

    return _ensure(session, PROBLEMS, build)


def _empty(session) -> int:
    return _ensure(session, EMPTY, lambda s, n: hw.Built(wd.create_definition(s, n), 0))


def _draft_changes(session) -> int:
    """A published definition whose open draft differs from it: a stage renamed and given a duration, a new gate and
    step, the legal stage removed (with the skip around it replaced by a plain advance)."""

    def build(s, name):
        built = hw.build_lifecycle(s, name, publish=True)
        version = wd.ensure_draft(s, built.definition_id)
        stages = {r["stage_key"]: r["id"] for r in s.conn.execute(
            "SELECT id, stage_key FROM stage_def WHERE version_id = ?", (version,))}
        wd.update_stage(s, stages["market"], name="חקר שוק והשוואת ספקים", duration_days=14)
        wd.add_gate(s, stages["delivery"], "בקרת איכות", kind="checklist", allow_override=True)
        wd.add_step_template(s, stages["trials"], "סיכום הניסוי")
        wd.remove_stage(s, stages["contract"])
        skip = s.conn.execute(
            "SELECT id FROM transition_def WHERE from_stage_id = ? AND to_stage_id = ? AND kind = 'skip'",
            (stages["trials"], stages["delivery"])).fetchone()
        wd.remove_transition(s, skip["id"])
        wd.add_transition(s, stages["trials"], stages["delivery"], "advance")
        return built

    return _ensure(session, PUBLISH_DRAFT, build)


def _history(session) -> int:
    def build(s, name):
        built = hw.make_linear(s, name, publish=True)
        wd.ensure_draft(s, built.definition_id)
        wd.set_draft_notes(s, wd.draft_version(s.conn, built.definition_id).id, "הוספת שלב אישור")
        wd.publish_draft(s, built.definition_id)
        wd.ensure_draft(s, built.definition_id)
        return built

    return _ensure(session, HISTORY, build)


def _stage(session, definition_id: int, key: str):
    """(draft/latest description, stage) of ``key`` in the version the designer shows."""
    info = wd.get_definition(session.conn, definition_id)
    version_id = info.draft_version_id or info.published_version_id
    desc = wd.describe_version(session.conn, version_id)
    return desc, desc.stage(key)


def _writer(env: ScreenEnv):
    return open_session(env)


def _read_only(env: ScreenEnv, definition_id_of):
    """Build with a writer, then hand out a read-only session on the same workspace: ``(session, definition id)``."""
    writer = open_session(env)
    definition_id = definition_id_of(writer)
    writer.close()
    env.sessions.remove(writer)
    return open_session(env, read_only=True), definition_id


# ------------------------------------------------------------------------------------------------ designer


def _designer(env: ScreenEnv, session, definition_id, *, tab: str = txt.TAB_GENERAL, stage: str | None = None):
    designer = WorkflowDesigner(env.controller, session)
    designer.set_definition(definition_id)
    if stage:
        designer.select_stage(stage)
    designer.show_tab(tab)
    return designer


def designer_filled(env):
    session = _writer(env)
    return _designer(env, session, _experiments(session), stage="design")


def designer_transitions(env):
    session = _writer(env)
    return _designer(env, session, _experiments(session), tab=txt.TAB_TRANSITIONS, stage="verify")


def designer_gates(env):
    session = _writer(env)
    return _designer(env, session, _experiments(session), tab=txt.TAB_GATES, stage="prepare")


def designer_diagram(env):
    session = _writer(env)
    return _designer(env, session, _experiments(session), tab=txt.TAB_DIAGRAM, stage="verify")


def designer_problems(env):
    session = _writer(env)
    return _designer(env, session, _problems(session))


def designer_no_stages(env):
    session = _writer(env)
    return _designer(env, session, _empty(session))


def designer_published(env):
    session = _writer(env)
    return _designer(env, session, _lifecycle(session))


def designer_read_only(env):
    session, definition_id = _read_only(env, _lifecycle)
    return _designer(env, session, definition_id, tab=txt.TAB_TRANSITIONS)


def designer_nothing(env):
    return WorkflowDesigner(env.controller, _writer(env))


# ------------------------------------------------------------------------------------------------ parts


def item_panel(env):
    panel = ItemPanel(
        [Column("pos", "מס׳", width=44), Column("name", "שם הצעד", stretch=True), Column("weight", "משקל", kind="number")],
        add_text="הוספת צעד", empty_title="אין צעדים", empty_hint="הוסיפו את הצעד הראשון", accessible_name="צעדי השלב",
        movable=True,
    )
    panel.set_rows([{"id": 1, "pos": "1", "name": "ניסוח שאלת המחקר", "weight": 2.0},
                    {"id": 2, "pos": "2", "name": "הגדרת קריטריוני הצלחה", "weight": None}])
    panel.select_id(1)
    return panel


def placeholder_stack(env):
    return PlaceholderStack(QWidget(), "לא נבחר שלב", "בחרו שלב מהרשימה כדי לראות את פרטיו.")


def stage_summary(env):
    session = _writer(env)
    _, stage = _stage(session, _experiments(session), "verify")
    summary = StageSummary()
    summary.set_stage(stage)
    return summary


def validation_panel(env):
    session = _writer(env)
    info = wd.get_definition(session.conn, _problems(session))
    desc = wd.describe_version(session.conn, info.draft_version_id)
    panel = ValidationPanel()
    panel.set_findings(txt.collect_findings(wd.validate_draft(session.conn, desc.version.id), desc))
    return panel


def history_dialog(env):
    session = _writer(env)
    definition_id = _history(session)
    return VersionHistoryDialog(session.conn, definition_id, shown_version_id=wd.draft_version(session.conn, definition_id).id)


# ------------------------------------------------------------------------------------------------ dialogs


def _draft_of(session, definition_id: int) -> int:
    return wd.ensure_draft(session, definition_id)


def stage_dialog_new(env):
    session = _writer(env)
    return StageDialog(session, version_id=_draft_of(session, _experiments(session)))


def stage_dialog_edit(env):
    session = _writer(env)
    definition_id = _experiments(session)
    desc, stage = _stage(session, definition_id, "verify")
    return StageDialog(session, version_id=desc.version.id, stage=stage)


def stage_dialog_read_only(env):
    session, definition_id = _read_only(env, _experiments)
    desc, stage = _stage(session, definition_id, "design")
    return StageDialog(session, version_id=desc.version.id, stage=stage, read_only=True)


def rename_dialog(env):
    session = _writer(env)
    _, stage = _stage(session, _experiments(session), "analyze")
    return RenameStageDialog(session, stage)


def transition_dialog_new(env):
    session = _writer(env)
    desc, stage = _stage(session, _experiments(session), "execute")
    return TransitionDialog(session, stages=desc.stages, from_stage_id=stage.id)


def transition_dialog_warning(env):
    """A rework that points forward: the dialog shows the validation verdict before saving."""
    session = _writer(env)
    desc, stage = _stage(session, _experiments(session), "design")
    dialog = TransitionDialog(session, stages=desc.stages, from_stage_id=stage.id,
                              to_stage_id=desc.stage("verify").id)
    dialog.kind_combo.set_value("rework")
    dialog.mark_clean()  # closing a dirty form would ask a real question and block the walker
    return dialog


def transition_dialog_edit(env):
    session = _writer(env)
    desc, _ = _stage(session, _experiments(session), "verify")
    transition = next(tr for tr in desc.transitions if tr.kind == "rework")
    return TransitionDialog(session, stages=desc.stages, transition=transition)


def _gate_dialog(session, stage_key: str, gate_index: int | None = None) -> GateDialog:
    desc, stage = _stage(session, _experiments(session), stage_key)
    return GateDialog(
        session, placements=[(txt.applies_on_label(w), stage.id, w) for w in ("exit", "entry")],
        gate=None if gate_index is None else stage.gates[gate_index],
        deliverable_counts={s.id: len(s.deliverables) for s in desc.stages},
    )


def gate_dialog_new(env):
    return _gate_dialog(_writer(env), "analyze")


def gate_dialog_edit(env):
    return _gate_dialog(_writer(env), "prepare", 0)


def gate_dialog_deliverable_warning(env):
    """A deliverable check on a stage that defines no deliverable: the dialog warns that publishing is blocked."""
    dialog = _gate_dialog(_writer(env), "analyze")
    dialog.kind_combo.set_value("deliverable")
    dialog.mark_clean()
    return dialog


def step_dialog(env):
    session = _writer(env)
    _, stage = _stage(session, _experiments(session), "analyze")
    return StepDialog(session, stage_id=stage.id, step=stage.step_templates[0])


def deliverable_dialog(env):
    session = _writer(env)
    _, stage = _stage(session, _experiments(session), "execute")
    return DeliverableDialog(session, stage_id=stage.id, deliverable=stage.deliverables[0])


def required_fields_dialog(env):
    session = _writer(env)
    definition_id = _experiments(session)
    _, stage = _stage(session, definition_id, "goal")
    return RequiredFieldsDialog(session, stage, field_options(session.conn, definition_id, stage),
                                linked_names=[f"סוג של {EXPERIMENTS}"])


def publish_dialog_changes(env):
    session = _writer(env)
    return PublishDialog(session, _draft_changes(session))


def publish_dialog_blocked(env):
    session = _writer(env)
    return PublishDialog(session, _problems(session))


def publish_dialog_first(env):
    session = _writer(env)
    definition_id = _experiments(session)
    wd.ensure_draft(session, definition_id)
    return PublishDialog(session, definition_id)


def import_dialog(env):
    session = _writer(env)
    data = workflow_io.export_definition(session.conn, _lifecycle(session))
    return ImportDialog(session, data, workflow_io.validate_template(data))


def import_dialog_problems(env):
    dialog = import_dialog(env)
    problems = wd.validate_draft(dialog.session.conn, wd.draft_version(dialog.session.conn, _problems(dialog.session)).id)
    dialog.show_problems(problems)
    return dialog


SCREENS: dict[str, list] = {
    "WorkflowDesigner": [designer_filled, designer_transitions, designer_gates, designer_diagram, designer_problems,
                         designer_no_stages, designer_published, designer_read_only, designer_nothing],
    "ItemPanel": [item_panel],
    "PlaceholderStack": [placeholder_stack],
    "StageSummary": [stage_summary],
    "ValidationPanel": [validation_panel],
    "VersionHistoryDialog": [history_dialog],
    "StageDialog": [stage_dialog_new, stage_dialog_edit, stage_dialog_read_only],
    "RenameStageDialog": [rename_dialog],
    "TransitionDialog": [transition_dialog_new, transition_dialog_warning, transition_dialog_edit],
    "GateDialog": [gate_dialog_new, gate_dialog_edit, gate_dialog_deliverable_warning],
    "StepDialog": [step_dialog],
    "DeliverableDialog": [deliverable_dialog],
    "RequiredFieldsDialog": [required_fields_dialog],
    "PublishDialog": [publish_dialog_changes, publish_dialog_blocked, publish_dialog_first],
    "ImportDialog": [import_dialog, import_dialog_problems],
}
EXEMPT: set[str] = set()
MIN_SIZE: dict[str, tuple[int, int]] = {
    # embedded in the builder page: page minimum (960x600) minus the sidebar, the page header and the tab bar
    "WorkflowDesigner": (960 - 220, 600 - 110),
}
