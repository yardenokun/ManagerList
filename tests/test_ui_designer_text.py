"""Qt-free parts of the workflow designer: labels, flow graph, findings, transition hints, comparison text, and the
wrapping ``FlowLayout`` (which needs a widget but no dialogs)."""

from __future__ import annotations

import helpers_workflow as hw
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton, QWidget

from researchmanager.core import workflow_defs as wd
from researchmanager.core.workflow_defs_model import GATE_KINDS, TRANSITION_KINDS, describe_version
from researchmanager.i18n import t
from researchmanager.ui.editors import workflow_designer_text as txt
from researchmanager.ui.editors.workflow_designer_flow import FlowLayout
from researchmanager.ui.widgets.flow_model import FlowGraph

# ------------------------------------------------------------------------------------------------ labels


@pytest.mark.parametrize("kind", TRANSITION_KINDS)
def test_every_transition_kind_has_a_hebrew_name_and_a_one_line_explanation(rtl_app, kind):
    assert txt.kind_label(kind).strip()
    hint = txt.kind_hint(kind)
    assert hint.strip() and "\n" not in hint


@pytest.mark.parametrize("kind", GATE_KINDS)
def test_every_gate_kind_has_a_name_and_an_explanation(rtl_app, kind):
    assert txt.gate_kind_label(kind).strip() and txt.gate_kind_hint(kind).strip()


def test_rework_explanation_says_loops_are_allowed_and_time_never_completes_a_stage(rtl_app):
    assert "חזרה" in txt.kind_hint("rework")
    assert "מותרות" in t("wfd.transition_dialog.loops_note")
    assert "לעולם אינו משלים שלב" in t("wfd.transition_dialog.time_note")


def test_marks_and_duration_text(session):
    built = hw.build_experiments(session, "תהליך לסימונים")
    desc = describe_version(session.conn, built.version_id)
    first, optional, last = desc.stage("goal"), desc.stage("prepare"), desc.stage("summarize")
    assert txt.marks_text(first) == t("wfd.mark.initial")
    assert txt.marks_text(optional) == t("wfd.mark.optional")
    assert txt.marks_text(last) == t("wfd.mark.terminal")
    assert txt.marks_text(desc.stage("design")) == ""
    assert txt.duration_text(optional).startswith("7")
    assert txt.basis_label("workdays") in txt.duration_text(optional)
    assert txt.duration_text(desc.stage("verify")) == t("wfd.duration.none")


# ------------------------------------------------------------------------------------------------ copy names


def test_unique_stage_name_adds_a_copy_marker_and_counts_up(rtl_app):
    assert txt.unique_stage_name(["א"], "ב") == "ב"
    assert txt.unique_stage_name(["תכנון"], "תכנון") == "תכנון (עותק)"
    assert txt.unique_stage_name(["תכנון", "תכנון (עותק)"], "תכנון") == "תכנון (עותק 2)"
    assert txt.unique_stage_name(["תכנון", "תכנון (עותק)", "תכנון (עותק 2)"], "תכנון") == "תכנון (עותק 3)"


def test_unique_stage_name_compares_like_the_service_does(rtl_app):
    """Case, niqqud, final letters and invisible marks do not make two names different."""
    assert txt.unique_stage_name(["סִיּוּם‏"], "סיום") == "סיום (עותק)"


def test_unique_stage_name_never_exceeds_the_name_limit(rtl_app):
    base = "א" * wd.NAME_MAX
    name = txt.unique_stage_name([base], base)
    assert len(name) <= wd.NAME_MAX and name.endswith("(עותק)")


# ------------------------------------------------------------------------------------------------ flow graph


def test_flow_graph_has_one_node_per_stage_in_order_and_one_edge_per_transition(session):
    built = hw.build_experiments(session, "תהליך לתרשים")
    desc = describe_version(session.conn, built.version_id)
    graph = txt.build_flow_graph(desc)
    assert isinstance(graph, FlowGraph)
    assert [n.key for n in graph.nodes] == list(desc.stage_keys())
    assert len(graph.edges) == len(desc.transitions)
    by_key = {n.key: n for n in graph.nodes}
    assert by_key["prepare"].kind == "optional" and by_key["calibrate"].kind == "optional"
    assert by_key["design"].kind == "stage"
    assert by_key["goal"].sublabel == t("wfd.mark.initial")
    assert by_key["summarize"].sublabel == t("wfd.mark.terminal")
    assert by_key["design"].sublabel == ""
    rework = [e for e in graph.edges if e.kind == "rework"]
    assert {e.label for e in rework} == {"הרצה חוזרת", "ניתוח מחדש"}
    assert {e.kind for e in graph.edges} == set(TRANSITION_KINDS)


def test_flow_graph_marks_an_optional_initial_stage_with_all_its_marks(session):
    built = hw.make_linear(session, "תהליך סימונים", ("א", "ב", "ג"))
    stage_id = next(iter(built.stages.values()))
    wd.update_stage(session, stage_id, is_optional=True)  # the service accepts it; validation complains
    graph = txt.build_flow_graph(describe_version(session.conn, built.version_id))
    node = graph.nodes[0]
    assert node.kind == "optional"
    assert t("wfd.mark.initial") in node.sublabel and t("wfd.mark.optional") in node.sublabel


# ------------------------------------------------------------------------------------------------ findings


def _draft_with_problems(session):
    definition = wd.create_definition(session, "תהליך עם בעיות")
    version = wd.ensure_draft(session, definition)
    a = wd.add_stage(session, version, "קבלה", is_initial=True)
    b = wd.add_stage(session, version, "בדיקה")
    c = wd.add_stage(session, version, "סיום", is_terminal=True)
    wd.add_transition(session, a, b, "advance")
    wd.add_transition(session, a, c, "skip")  # skips a stage that is not optional
    wd.add_gate(session, b, "תוצר נדרש", kind="deliverable")
    wd.add_gate(session, b, "אישור ראש הצוות", kind="approval")  # no approver: only an advisory
    return version


def test_findings_list_blocking_problems_first_then_advisories(session):
    version = _draft_with_problems(session)
    desc = describe_version(session.conn, version)
    findings = txt.collect_findings(wd.validate_draft(session.conn, version), desc)
    errors = [f for f in findings if f.severity == txt.SEVERITY_ERROR]
    warnings = [f for f in findings if f.severity == txt.SEVERITY_WARNING]
    assert findings == errors + warnings
    assert {f.code for f in errors} >= {"skip_over_required", "deliverable_gate_empty", "dead_end_stage"}
    assert [f.code for f in warnings] == ["approval_no_approver"]
    assert all(f.message and not any("a" <= ch.lower() <= "z" for ch in f.message) for f in findings)


def test_a_finding_opens_the_stage_the_tab_and_the_transition_it_is_about(session):
    version = _draft_with_problems(session)
    desc = describe_version(session.conn, version)
    findings = {f.code: f for f in txt.collect_findings(wd.validate_draft(session.conn, version), desc)}
    skip = txt.finding_target(findings["skip_over_required"], desc)
    assert (skip.tab, skip.stage_key) == (txt.TAB_TRANSITIONS, desc.stages[0].stage_key)
    target = next(tr for tr in desc.transitions if tr.kind == "skip")
    assert skip.transition_id == target.id
    gate = txt.finding_target(findings["deliverable_gate_empty"], desc)
    assert (gate.tab, gate.stage_key) == (txt.TAB_DELIVERABLES, desc.stages[1].stage_key)
    advice = txt.finding_target(findings["approval_no_approver"], desc)
    assert advice.tab == txt.TAB_GATES and advice.stage_key == desc.stages[1].stage_key
    ghost = txt.Finding(txt.SEVERITY_ERROR, "x", "no_such_stage", "?")
    assert txt.finding_target(ghost, desc).stage_key is None  # a stage that vanished is not selected


def test_advisories_are_truthful(session):
    built = hw.make_linear(session, "תהליך להמלצות")
    stage_id = next(iter(built.stages.values()))
    wd.update_stage(session, stage_id, require_steps_done=True)
    wd.add_gate(session, stage_id, "אישור", kind="approval", approver_label="ראש הצוות")
    desc = describe_version(session.conn, built.version_id)
    assert [a.code for a in txt.advisories(desc)] == ["steps_required_no_steps"]
    wd.add_step_template(session, stage_id, "צעד ראשון")
    assert txt.advisories(describe_version(session.conn, built.version_id)) == []


# ------------------------------------------------------------------------------------------------ transition hints


def test_transition_hints_match_the_service_validation_for_every_combination(session):
    """The dialog's live verdict must be the verdict the service reaches when the draft is validated."""
    built = hw.make_linear(session, "תהליך להשוואת כללים", ("א", "ב", "ג", "ד", "ה", "ו"))
    ids = list(built.stages.values())
    wd.update_stage(session, ids[2], is_optional=True)
    wd.update_stage(session, ids[3], is_optional=True)
    desc = describe_version(session.conn, built.version_id)
    def verdict(problems):  # the English technical ``detail`` is not part of the comparison
        return {(p.code, p.stage_key, p.params) for p in problems}

    baseline = verdict(wd.validate_draft(session.conn, built.version_id))
    assert baseline == set()
    existing = {(tr.from_stage_id, tr.to_stage_id, tr.kind) for tr in desc.transitions}
    checked = 0
    for source in desc.stages:
        for target in desc.stages:
            for kind in TRANSITION_KINDS:
                key = (source.id, target.id, kind)
                if key in existing or (source.id == target.id and kind != "rework"):
                    continue
                transition = wd.add_transition(session, source.id, target.id, kind)
                actual = verdict(wd.validate_draft(session.conn, built.version_id)) - baseline
                predicted = verdict(txt.transition_hints(desc.stages, source.id, target.id, kind))
                wd.remove_transition(session, transition)
                assert predicted == actual, (source.name, target.name, kind)
                checked += 1
    assert checked >= 100


def test_transition_hints_of_unknown_stages_are_empty(session):
    built = hw.make_linear(session, "תהליך")
    desc = describe_version(session.conn, built.version_id)
    assert txt.transition_hints(desc.stages, 0, desc.stages[0].id, "advance") == []


# ------------------------------------------------------------------------------------------------ comparison


def _changed_lifecycle(session):
    built = hw.build_lifecycle(session, "מחזור להשוואה", publish=True)
    old = built.version_id
    version = wd.ensure_draft(session, built.definition_id)
    stages = {r["stage_key"]: r["id"] for r in session.conn.execute(
        "SELECT id, stage_key FROM stage_def WHERE version_id = ?", (version,))}
    wd.update_stage(session, stages["market"], name="חקר שוק והשוואת ספקים", duration_days=14)
    wd.add_gate(session, stages["delivery"], "בקרת איכות", kind="checklist", allow_override=True)
    wd.add_step_template(session, stages["trials"], "סיכום הניסוי")
    wd.remove_stage(session, stages["contract"])
    skip = session.conn.execute(
        "SELECT id FROM transition_def WHERE from_stage_id = ? AND to_stage_id = ? AND kind = 'skip'",
        (stages["trials"], stages["delivery"])).fetchone()
    wd.remove_transition(session, skip["id"])
    wd.add_transition(session, stages["trials"], stages["delivery"], "advance")
    new_stage = wd.add_stage(session, version, "בקרת תקציב", position=3)
    wd.add_transition(session, stages["market"], new_stage, "branch", label="דורש תקציב")
    return old, version


def _flatten(nodes):
    for node in nodes:
        yield node
        yield from _flatten(node.children)


def test_comparison_text_covers_added_removed_renamed_and_changed(session):
    old, new = _changed_lifecycle(session)
    diff = wd.diff_versions(session.conn, old, new)
    names = txt.stage_names(describe_version(session.conn, old), describe_version(session.conn, new))
    nodes = txt.render_diff(diff, names)
    lines = [n.text for n in _flatten(nodes)]
    statuses = {n.status for n in _flatten(nodes)}
    assert statuses >= {"added", "removed", "changed", "info"}
    assert any("שלב נוסף" in line and "בקרת תקציב" in line for line in lines)
    assert any("שלב הוסר" in line and "התקשרות והסדרה משפטית" in line for line in lines)
    assert any("שם השלב שונה" in line and "חקר שוק והשוואת ספקים" in line for line in lines)
    assert any("שער נוסף" in line and "בקרת איכות" in line for line in lines)
    assert any("צעד נוסף" in line and "סיכום הניסוי" in line for line in lines)
    assert any("מעבר נוסף" in line and "דורש תקציב" in line for line in lines)
    assert any("מעבר הוסר" in line for line in lines)
    assert not any(ch.isascii() and ch.isalpha() for line in lines for ch in line.replace("id", "")), lines


def test_comparison_of_identical_versions_says_there_is_no_change(session):
    built = hw.build_lifecycle(session, "מחזור ללא שינוי", publish=True)
    draft = wd.ensure_draft(session, built.definition_id)
    diff = wd.diff_versions(session.conn, built.version_id, draft)
    nodes = txt.render_diff(diff, {})
    assert [n.text for n in nodes] == [t("wfd.diff.no_changes")]


def test_comparison_summary_counts(session):
    old, new = _changed_lifecycle(session)
    diff = wd.diff_versions(session.conn, old, new)
    summary = txt.diff_summary(diff)
    assert f"{len(diff.added_stages)}" in summary and f"{len(diff.removed_stages)}" in summary


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("is_optional", True, "כן"),
        ("is_optional", False, "לא"),
        ("duration_days", None, "(ריק)"),
        ("description", "", "(ריק)"),
        ("duration_basis", "workdays", "ימי עבודה"),
        ("kind", "approval", "אישור"),
        ("applies_on", "entry", None),
        ("name", "x" * 200, None),
    ],
)
def test_format_change_value(rtl_app, field, value, expected):
    shown = txt.format_change_value(field, value)
    if expected is not None:
        assert shown == expected
    assert len(shown) <= txt.VALUE_MAX + 2


# ------------------------------------------------------------------------------------------------ FlowLayout


def _row_of_buttons(count: int, width: int, *, rtl: bool = True, spacing: int = 10):
    host = QWidget()
    host.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
    layout = FlowLayout(host, spacing=spacing)
    buttons = []
    for index in range(count):
        button = QPushButton(f"כפתור {index}", host)
        button.setFixedWidth(100)
        layout.addWidget(button)
        buttons.append(button)
    host.resize(width, 300)
    host.show()
    return host, layout, buttons


def test_flow_layout_wraps_to_a_new_row_when_the_width_runs_out(rtl_app, qtbot):
    host, layout, buttons = _row_of_buttons(4, 350)
    qtbot.addWidget(host)
    height = buttons[0].sizeHint().height()  # the theme gives buttons a minimum height
    assert layout.heightForWidth(350) == height + 10 + height  # three fit on a row (320), the fourth wraps
    assert layout.heightForWidth(1000) == height
    assert layout.heightForWidth(100) == 4 * height + 3 * 10  # one per row, never narrower than the widest control
    assert [b.y() for b in buttons] == [0, 0, 0, height + 10]
    assert layout.minimumSize().width() == 100


def test_flow_layout_starts_at_the_right_edge_in_a_right_to_left_widget(rtl_app, qtbot):
    host, _layout, buttons = _row_of_buttons(3, 400)
    qtbot.addWidget(host)
    assert buttons[0].geometry().right() == 399
    assert buttons[0].x() > buttons[1].x() > buttons[2].x()
    assert buttons[0].x() - (buttons[1].x() + 100) == 10  # the spacing


def test_flow_layout_starts_at_the_left_edge_in_a_left_to_right_widget(rtl_app, qtbot):
    host, _layout, buttons = _row_of_buttons(3, 400, rtl=False)
    qtbot.addWidget(host)
    assert buttons[0].x() == 0 and buttons[0].x() < buttons[1].x() < buttons[2].x()


def test_flow_layout_stretch_pushes_the_last_group_to_the_far_edge_and_collapses_when_full(rtl_app, qtbot):
    host = QWidget()
    host.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    qtbot.addWidget(host)
    layout = FlowLayout(host, spacing=10)
    first, second = QPushButton("א", host), QPushButton("ב", host)
    for button in (first, second):
        button.setFixedWidth(100)
    layout.addWidget(first)
    layout.add_stretch()
    layout.addWidget(second)
    host.resize(400, 100)
    host.show()
    assert first.geometry().right() == 399 and second.x() == 0  # a group at each end
    host.resize(210, 100)  # exactly both controls and one spacing: the gap collapses to nothing
    assert first.geometry().right() == 209 and second.x() == 0 and second.y() == first.y()
    host.resize(205, 100)  # one pixel too narrow for a single row: the second group wraps
    assert first.geometry().right() == 204 and second.y() > first.y()
    assert second.geometry().right() == 204  # the wrapped row starts at the same edge


def test_flow_layout_skips_hidden_controls_and_inserts_in_place(rtl_app, qtbot):
    host, layout, buttons = _row_of_buttons(3, 520)
    qtbot.addWidget(host)
    buttons[1].hide()
    layout.activate()
    assert buttons[2].x() + 100 + 10 == buttons[0].x()  # the hidden one takes no room
    extra = QPushButton("חדש", host)
    extra.setFixedWidth(100)
    layout.insert_widget(1, extra)
    extra.show()  # a child created after its parent is shown starts hidden
    buttons[1].show()
    layout.activate()
    assert layout.count() == 4 and layout.itemAt(1).widget() is extra
    assert buttons[0].x() > extra.x() > buttons[1].x()


def test_flow_layout_item_access(rtl_app, qtbot):
    host, layout, buttons = _row_of_buttons(2, 300)
    qtbot.addWidget(host)
    assert layout.itemAt(5) is None and layout.itemAt(-1) is None
    assert layout.takeAt(5) is None
    taken = layout.takeAt(0)
    assert taken.widget() is buttons[0] and layout.count() == 1
    assert layout.expandingDirections() == Qt.Orientation(0)
