"""Workflow migration: previewing and applying a move of an existing instance to a newer published version.

Publishing a new version never touches existing instances (spec section 10); moving one is explicit, previewed and
recorded. The versions are built with the builder API on top of ``helpers_runtime.build_linear8``.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from helpers_runtime import (
    begin,
    build_linear8,
    build_simple,
    counts,
    db_digest,
    decide,
    deliver,
    deliverable_id,
    fill,
    gate_in,
    make_project,
    make_task,
    open_readonly,
    option,
    oracle_mismatches,
    publish_definition,
    publish_next,
    refuses,
    satisfy_exit,
    stage_in,
    statuses,
    table_digest,
    transition_in,
    version_of,
    visits,
    walk,
)

from researchmanager.core import progress, store, work_progress
from researchmanager.core import steps as steps_svc
from researchmanager.core import workflow as wf
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_migration as wm
from researchmanager.core import workflow_runtime_write as w
from researchmanager.core import worktypes as wt
from researchmanager.errors import ReadOnlyWorkspace

INSTANCE_TABLES = ("workflow_instance", "stage_instance", "gate_decision", "deliverable_instance", "transition_event",
                   "workflow_migration", "step")


@pytest.fixture
def spec(session):
    return build_linear8(session)


def _visit_row(row: sqlite3.Row) -> tuple:
    """A visit row without the definition it points at (migration re-bases that, nothing else)."""
    return tuple(v for k, v in zip(row.keys(), tuple(row), strict=True) if k != "stage_def_id")


def _begin(session, spec, kind="task"):
    return begin(session, spec, kind)


# ------------------------------------------------------------------------------------------------ new versions


def v2_everything(session, spec) -> int:
    """Rename s2 (longer), a NEW stage between s2 and s3, and a gate / deliverable / required field / step in s6."""
    conn = session.conn

    def edit(draft: int) -> None:
        wd.update_stage(session, stage_in(conn, draft, "s2"), name="תכנון מפורט", duration_days=5)
        safety = wd.add_stage(session, draft, "בדיקת בטיחות", stage_key="safety", position=3)
        wd.add_transition(session, stage_in(conn, draft, "s2"), safety, "advance")
        wd.add_transition(session, safety, stage_in(conn, draft, "s3"), "advance")
        wd.add_step_template(session, safety, "בדיקת ציוד מגן")
        s6 = stage_in(conn, draft, "s6")
        wd.add_gate(session, s6, "ביקורת עמיתים", kind="approval")
        wd.add_step_template(session, s6, "כתיבת מסקנות")
        wd.add_deliverable(session, s6, "גרפים", required=True)
        wd.add_required_field(session, s6, spec.fields["objective"])

    return publish_next(session, spec, edit)


def v2_without_calibration(session, spec) -> int:
    """Retire the optional stage s4 (the skip around it becomes an ordinary advance)."""
    conn = session.conn

    def edit(draft: int) -> None:
        wd.remove_transition(session, transition_in(conn, draft, "s3", "s5", "skip"))
        wd.remove_stage(session, stage_in(conn, draft, "s4"))
        wd.add_transition(session, stage_in(conn, draft, "s3"), stage_in(conn, draft, "s5"), "advance")

    return publish_next(session, spec, edit)


def _migrate(session, instance, target, *, reason="עדכון התהליך", mapping=None):
    plan = wm.plan_migration(session.conn, instance, target, stage_mapping=mapping)
    return plan, wm.apply_migration(session, instance, plan, reason=reason, stage_mapping=mapping)


def _stage_progress(conn, instance):
    return progress.stage_progress(wf.stage_progress_inputs(conn, instance))


# ================================================================================================ publishing and planning


def test_publishing_a_new_version_never_touches_existing_instances(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    before = table_digest(conn, *INSTANCE_TABLES)
    summary = wf.instance_summary(conn, instance)
    v2 = v2_everything(session, spec)
    publish_next(session, spec)  # and another one
    assert table_digest(conn, *INSTANCE_TABLES) == before
    assert wf.instance_summary(conn, instance).stages == summary.stages
    assert wf.instance_summary(conn, instance).newer_version_id not in (None, spec.version_id)
    assert v2 != wf.instance_summary(conn, instance).version_id  # still the first version
    assert version_of(conn, instance) == spec.version_id and counts(conn, "workflow_migration")["workflow_migration"] == 0


def test_the_plan_describes_every_difference_and_writes_nothing(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    v2 = v2_everything(session, spec)
    digest = db_digest(conn)
    plan = wm.plan_migration(conn, instance, v2)
    assert db_digest(conn) == digest  # a preview is a pure read

    assert (plan.instance_id, plan.from_version_id, plan.to_version_id, plan.instance_status) == (
        instance, spec.version_id, v2, "active")
    assert (plan.from_version_no, plan.to_version_no, plan.definition_id) == (1, 2, spec.definition_id)
    assert plan.kept_stages == ("s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8") and plan.retired_stages == ()
    assert [(s.stage_key, s.relation, s.optional) for s in plan.new_stages] == [("safety", "before_current", False)]
    assert [(r.stage_key, r.old_name, r.new_name) for r in plan.renamed_stages] == [("s2", "תכנון", "תכנון מפורט")]
    assert plan.moved_stages == ()  # the new stage does not move the stages both versions share
    assert [(a.stage_key, a.name) for a in plan.step_additions] == [("s6", "כתיבת מסקנות")]  # safety is behind us
    assert {(c.stage_key, c.status, c.name) for c in plan.step_changes} == {
        ("safety", "added", "בדיקת ציוד מגן"), ("s6", "added", "כתיבת מסקנות")}
    assert [(c.stage_key, c.status, c.name) for c in plan.field_changes] == [("s6", "added", "מטרה")]
    assert [(c.stage_key, c.status, c.name) for c in plan.gate_changes] == [("s6", "added", "ביקורת עמיתים")]
    assert [(c.stage_key, c.status, c.name) for c in plan.deliverable_changes] == [("s6", "added", "גרפים")]
    assert {c.name for c in plan.transition_changes} == {"s2>safety:advance", "safety>s3:advance"}
    assert [(c.stage_key, c.old_days, c.new_days, c.old_basis, c.new_basis) for c in plan.schedule_changes] == [
        ("s2", 3, 5, "calendar", "calendar")]
    assert (plan.current.stage_key, plan.current.continues_in, plan.current.retired) == ("s5", "s5", False)
    assert plan.current.transitions == (("advance", "s6", None), ("branch", "s8", "הפסקה"))
    # stage-based progress: a stage was added, so the share completed drops (this is a separate metric from tasks)
    assert (plan.progress.old_percent, plan.progress.old_counted) == (50.0, 8)
    assert plan.progress.new_percent == pytest.approx(400 / 9) and plan.progress.new_counted == 9 and plan.progress.changes
    assert plan.blocking == () and plan.can_apply
    assert [n.code for n in plan.warnings] == [
        "new_stage_before_current", "schedule_revised", "steps_added", "steps_not_added", "progress_changes"]
    assert all(n.message() and "{" not in n.message() for n in plan.warnings)
    assert plan.fingerprint and plan.diff.to_version_id == v2
    assert [n.message() for n in plan.warnings][0] == 'נוסף השלב "בדיקת בטיחות" לפני השלב הנוכחי. הוא יישאר במצב "טרם התחיל".'


def test_the_plan_is_available_read_only_and_for_a_newer_version_than_the_next_one(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    v2 = v2_everything(session, spec)
    v3 = publish_next(session, spec, lambda draft: wd.update_stage(session, stage_in(conn, draft, "s7"), name="אימות מורחב"))
    with refuses("migration_target_invalid"):  # v2 is retired by v3
        wm.plan_migration(conn, instance, v2)
    ro = open_readonly(session)
    try:
        plan = wm.plan_migration(ro.conn, instance, v3)  # v1 -> v3 skips the version in between
    finally:
        ro.close()
    assert (plan.from_version_no, plan.to_version_no) == (1, 3)
    assert [r.stage_key for r in plan.renamed_stages] == ["s2", "s7"] and [s.stage_key for s in plan.new_stages] == ["safety"]
    assert plan.new_stages[0].relation == "after_current" and plan.current.new_unmet_fields == ()


def test_the_target_must_be_a_different_published_version_of_the_same_definition(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    v2 = publish_next(session, spec)
    wd.ensure_draft(session, spec.definition_id)
    draft = wd.draft_version(conn, spec.definition_id).id
    _, other_version, _ = build_simple(session)
    for target in (spec.version_id, draft, other_version):  # retired, draft, another definition
        with refuses("migration_target_invalid"):
            wm.plan_migration(conn, instance, target)
    current = publish_next(session, spec)  # v1 is already retired; v2 is retired by this one
    with refuses("migration_target_invalid"):
        wm.plan_migration(conn, instance, v2)
    on_v3, _ = _begin(session, spec)
    with refuses("migration_target_invalid"):  # the version the instance is already on
        wm.plan_migration(conn, on_v3, current)
    for bad in (True, "1", None, 1.5):
        with refuses("invalid_value"):
            wm.plan_migration(conn, instance, bad)
    with refuses("entity_not_found"):
        wm.plan_migration(conn, 999_999, current)
    with refuses("entity_not_found"):
        wm.plan_migration(conn, instance, 999_999)
    with refuses("entity_not_found"):
        wm.plan_migration(conn, instance, 2**70)
    plan = wm.plan_migration(conn, instance, current)
    other_instance, _ = _begin(session, spec)
    with refuses("invalid_value"):  # a plan belongs to one instance
        wm.apply_migration(session, other_instance, plan, reason="x")
    with refuses("invalid_value"):
        wm.apply_migration(session, instance, "plan", reason="x")
    assert counts(conn, "workflow_migration")["workflow_migration"] == 0


# ================================================================================================ applying


def test_apply_writes_the_record_first_then_moves_the_pin_and_keeps_all_history(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    events_before = conn.execute("SELECT * FROM transition_event").fetchall()
    decisions_before = [tuple(r) for r in conn.execute("SELECT * FROM gate_decision ORDER BY id")]
    completed_before = [_visit_row(r) for r in conn.execute(
        "SELECT * FROM stage_instance WHERE status = 'completed' ORDER BY id")]
    v2 = v2_everything(session, spec)
    plan, migration = _migrate(session, instance, v2, reason="נוספו בדיקות")

    row = conn.execute("SELECT * FROM workflow_migration WHERE id = ?", (migration,)).fetchone()
    assert (row["instance_id"], row["from_version_id"], row["to_version_id"], row["actor_label"]) == (
        instance, spec.version_id, v2, "בודק")
    assert row["applied_at"].endswith("Z")
    recorded = json.loads(row["plan_json"])
    assert recorded["reason"] == "נוספו בדיקות" and recorded["to_version_no"] == 2 and recorded["format"] == 1
    assert recorded["new_stages"] == [{"key": "safety", "name": "בדיקת בטיחות", "relation": "before_current"}]
    assert recorded["renamed_stages"] == [{"key": "s2", "old": "תכנון", "new": "תכנון מפורט"}]
    assert recorded["stage_progress"]["before"] == 50.0 and recorded["current_stage"] == {"before": "s5", "after": "s5"}
    assert version_of(conn, instance) == v2

    # history is preserved: no event, decision or finished visit was rewritten
    assert [tuple(r) for r in conn.execute("SELECT * FROM transition_event ORDER BY id")][: len(events_before)] == [
        tuple(r) for r in events_before]
    assert [tuple(r) for r in conn.execute("SELECT * FROM gate_decision ORDER BY id")] == decisions_before
    assert [_visit_row(r) for r in conn.execute("SELECT * FROM stage_instance WHERE status = 'completed' ORDER BY id")
            ] == completed_before  # every column, `updated_at` included, but the definition they point at
    assert counts(conn, "transition_event")["transition_event"] == len(events_before)  # no event for a migration

    summary = wf.instance_summary(conn, instance)
    assert (summary.version_no, summary.status, summary.current_stage.stage_key, summary.newer_version_id) == (2, "active", "s5", None)
    assert {s.stage_key: s.name for s in summary.stages}["s2"] == "תכנון מפורט"
    assert statuses(conn, instance)["safety"] == "pending" and visits(conn, instance, "safety") == [(1, "pending")]
    # every visit of a kept stage follows the pinned version (the stored rows are re-based so the cached progress
    # equals what the engine computes); the finished ones keep their dates and `updated_at`
    versions = {r["stage_key"]: r["version_id"] for r in conn.execute(
        "SELECT si.stage_key, sd.version_id FROM stage_instance si JOIN stage_def sd ON sd.id = si.stage_def_id "
        "WHERE si.instance_id = ?", (instance,))}
    assert set(versions.values()) == {v2}
    assert oracle_mismatches(conn) == []
    # steps: the new template of a stage still ahead becomes a step, the one behind us does not
    assert sorted(s.name for s in steps_svc.list_steps(conn, task) if s.stage_key in ("s6", "safety")) == [
        "הפקת גרפים", "כתיבת מסקנות", "ניתוח סטטיסטי"]
    assert work_progress.check_caches(conn) == []
    # and the audit trail, the history tab and the stage inputs know about it
    assert "instance_migrated" in [r[0] for r in conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = 'workflow_instance' AND entity_id = ?", (instance,))]
    assert "instance_steps_created" in [r[0] for r in conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = 'task' AND entity_id = ?", (task,))]
    event = [e for e in wf.list_events(conn, instance) if e.kind == "migration"][0]
    assert (event.actor, event.reason, event.message()) == ("בודק", "נוספו בדיקות", "התהליך הועבר מגרסה 1 לגרסה 2")
    assert _stage_progress(conn, instance).percent == pytest.approx(plan.progress.new_percent)


def test_the_instance_keeps_working_under_the_new_definitions(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    _migrate(session, instance, v2_everything(session, spec))
    satisfy_exit(session, instance, "s5", entity_id=task)
    wf.transition(session, instance, transition_in(conn, version_of(conn, instance), "s5", "s6"))
    # s6 now has a gate, a deliverable (both new) and a required field that is already filled
    opt = option(conn, instance, "s7")
    assert [u.kind for u in opt.unmet] == ["gate", "deliverable"]
    assert [u.message() for u in opt.unmet] == [
        "שער ללא אישור: ביקורת עמיתים (שלב: ניתוח)", "תוצר חסר: גרפים (מצב: חסר; שלב: ניתוח)"]
    decide(session, instance, "ביקורת עמיתים")
    deliver(session, instance, "גרפים")
    assert option(conn, instance, "s7").ready
    wf.transition(session, instance, option(conn, instance, "s7").id)
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s7"
    # a rework back through the new version works too, and the new stage is reachable only through the new transitions
    wf.transition(session, instance, transition_in(conn, version_of(conn, instance), "s7", "s2"))
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s2"
    assert [o.target.stage_key for o in wf.available_transitions(conn, instance)] == ["s3", "safety"]


def test_decisions_and_deliverables_carry_over_by_identity_not_by_row(session, spec):
    conn = session.conn

    def edit(draft: int) -> None:
        wd.update_gate(session, gate_in(conn, draft, "אישור אימות"), name="אישור אימות סופי", allow_override=True)
        wd.update_deliverable(session, _def_in(conn, draft, "נתונים גולמיים"), name="נתוני גלם", required=False)
        wd.remove_deliverable(session, _def_in(conn, draft, "יומן הרצה"))
        wd.add_deliverable(session, stage_in(conn, draft, "s5"), "דוח ביניים", required=True)
        wd.add_gate(session, stage_in(conn, draft, "s7"), "אישור בטיחות", kind="approval")

    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    deliver(session, instance, "נתונים גולמיים", "accepted", note="נמסר")
    old_item = deliverable_id(conn, instance, "נתונים גולמיים")
    log_item = deliverable_id(conn, instance, "יומן הרצה")
    decide(session, instance, "אישור אימות", "approved", comment="לפני ההעברה")  # a decision for a LATER, pending visit
    v2 = publish_next(session, spec, edit)
    plan, _ = _migrate(session, instance, v2)

    assert [(c.status, c.name) for c in plan.deliverable_changes if c.stage_key == "s5"] == [
        ("changed", "נתוני גלם"), ("added", "דוח ביניים"), ("removed", "יומן הרצה")]
    new_def = _def_in(conn, v2, "נתוני גלם")
    row = conn.execute("SELECT deliverable_def_id, status, notes FROM deliverable_instance WHERE id = ?", (old_item,)).fetchone()
    assert tuple(row) == (new_def, "accepted", "נמסר")  # the same row now follows the new definition
    states = {d.name: d for d in wf.instance_summary(conn, instance).stages[4].deliverables}
    assert states["נתוני גלם"].status == "accepted" and not states["נתוני גלם"].required
    assert states["דוח ביניים"].status == "missing" and states["דוח ביניים"].required and not states["דוח ביניים"].retired
    assert states["יומן הרצה"].retired and states["יומן הרצה"].id == log_item  # dropped: kept as history, never blocks
    # the approval given before the migration still counts for the renamed gate; the new gate is still open
    gates = {g.name: g for g in wf.instance_summary(conn, instance).stages[6].gates}
    assert (gates["אישור אימות סופי"].state, gates["אישור אימות סופי"].met, gates["אישור אימות סופי"].comment) == (
        "approved", True, "לפני ההעברה")
    assert gates["אישור בטיחות"].state == "pending"
    assert gates["אישור אימות סופי"].allow_override is True  # the new definition applies from now on
    # leaving s5: its steps are still open, and the deliverable gate waits for the NEW required deliverable
    assert [(u.kind, u.category) for u in option(conn, instance, "s6").unmet] == [
        ("steps_open", "completion"), ("gate", "deliverable"), ("deliverable", "deliverable")]
    assert work_progress.check_caches(conn) == []


def _def_in(conn, version_id: int, name: str) -> int:
    sql = ("SELECT d.id FROM deliverable_def d JOIN stage_def s ON s.id = d.stage_id WHERE s.version_id = ? AND d.name = ?")
    return int(conn.execute(sql, (version_id, name)).fetchone()[0])


def test_a_gate_that_becomes_overridable_can_be_overridden_after_the_migration(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s3")
    equipment = gate_in(conn, version_of(conn, instance), "מוכנות הציוד")
    with refuses("gate_not_overridable"):
        wf.transition(session, instance, spec.tr("s3", "s4"), override_gate_ids=[equipment], override_reason="דחוף")
    v2 = publish_next(session, spec, lambda draft: wd.update_gate(session, gate_in(conn, draft, "מוכנות הציוד"), allow_override=True))
    _migrate(session, instance, v2)
    new_gate = gate_in(conn, v2, "מוכנות הציוד")
    assert option(conn, instance, "s4").can_override
    wf.transition(session, instance, option(conn, instance, "s4").id, override_gate_ids=[new_gate], override_reason="דחוף")
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s4"


def test_a_new_requirement_on_the_current_stage_is_announced_and_enforced(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s3")
    extra = wt_create_field(session, spec)

    def edit(draft: int) -> None:
        wd.add_required_field(session, stage_in(conn, draft, "s3"), extra)
        wd.add_gate(session, stage_in(conn, draft, "s3"), "אישור בטיחות", kind="approval")
        wd.add_deliverable(session, stage_in(conn, draft, "s3"), "אישור ציוד", required=True)

    v2 = publish_next(session, spec, edit)
    plan = wm.plan_migration(conn, instance, v2)
    assert plan.current.new_unmet_fields == ("שדה חדש",) and plan.current.new_gates == ("אישור בטיחות",)
    assert plan.current.new_deliverables == ("אישור ציוד",)
    assert {"required_fields_missing", "gates_added", "deliverables_added"} <= {n.code for n in plan.warnings}
    wm.apply_migration(session, instance, plan, reason="דרישות חדשות")
    satisfy_exit(session, instance, "s3")
    opt = option(conn, instance, "s4")
    assert [u.kind for u in opt.unmet] == ["required_field", "gate", "deliverable"]
    fill_extra(session, task, extra)
    decide(session, instance, "אישור בטיחות")
    deliver(session, instance, "אישור ציוד", "submitted")
    assert option(conn, instance, "s4").ready


def wt_create_field(session, spec) -> int:
    return wt.create_field(session, spec.work_type_id, "שדה חדש", "text")


def fill_extra(session, task, field_id) -> None:
    wt.set_values(session, "task", task, {field_id: "ערך"})


# ================================================================================================ retired stages


def test_a_retired_stage_that_is_not_current_keeps_its_history_and_leaves_the_progress_denominator(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s6")
    v2 = v2_without_calibration(session, spec)
    plan = wm.plan_migration(conn, instance, v2)
    assert plan.blocking == () and plan.kept_stages == ("s1", "s2", "s3", "s5", "s6", "s7", "s8")
    assert [(r.stage_key, r.name, r.visits, r.current) for r in plan.retired_stages] == [
        ("s4", "כיול", ((1, "completed"),), False)]
    assert plan.retired_stages[0].open_steps == ("בדיקת כיול",)  # the task keeps this step: reported, not changed
    assert {"retired_stage_history", "retired_stage_open_steps"} <= {n.code for n in plan.warnings}
    assert (plan.progress.old_percent, plan.progress.old_counted) == (62.5, 8)
    assert plan.progress.new_percent == pytest.approx(400 / 7) and plan.progress.new_counted == 7
    assert plan.progress.new_superseded == 1
    wm.apply_migration(session, instance, plan, reason="בלי כיול")
    summary = wf.instance_summary(conn, instance)
    assert [s.stage_key for s in summary.retired_stages] == ["s4"] and summary.retired_stages[0].retired
    assert summary.retired_stages[0].status == "superseded" and "s4" not in [s.stage_key for s in summary.stages]
    # the history stays: the visit is kept with its dates, only its status says it no longer counts
    assert visits(conn, instance, "s4") == [(1, "superseded")]
    assert conn.execute("SELECT completed_at IS NOT NULL FROM stage_instance WHERE instance_id = ? AND stage_key = 's4'",
                        (instance,)).fetchone()[0] == 1
    assert oracle_mismatches(conn) == []
    inputs = {i.key: i.status for i in wf.stage_progress_inputs(conn, instance)}
    assert inputs["s4"] == "superseded"  # ... but it no longer counts
    actual = _stage_progress(conn, instance)
    assert (actual.percent, actual.counted, actual.superseded_excluded) == (
        pytest.approx(plan.progress.new_percent), 7, 1)
    assert [s.state for s in steps_svc.list_steps(conn, task) if s.stage_key == "s4"] == ["open"]
    assert [e.message() for e in wf.list_events(conn, instance) if e.stage_key == "s4"]  # old events still read naturally


def test_a_pending_visit_of_a_retired_stage_becomes_superseded(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    plan, _ = _migrate(session, instance, v2_without_calibration(session, spec))
    assert plan.blocking == () and "retired_stage_history" not in [n.code for n in plan.warnings]
    assert visits(conn, instance, "s4") == [(1, "superseded")]
    assert wf.instance_summary(conn, instance).retired_stages[0].status == "superseded"
    assert _stage_progress(conn, instance).percent == pytest.approx(plan.progress.new_percent)
    # the instance goes on through the new version: s3 now leads straight to s5
    satisfy_exit(session, instance, "s2")
    wf.transition(session, instance, option(conn, instance, "s3").id)
    satisfy_exit(session, instance, "s3")
    wf.transition(session, instance, option(conn, instance, "s5").id)
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s5"
    assert [o.kind for o in wf.available_transitions(conn, instance)] == ["advance", "branch"]


def test_retiring_the_current_stage_requires_a_mapping_and_continues_there(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s4")
    v2 = v2_without_calibration(session, spec)
    plan = wm.plan_migration(conn, instance, v2)
    assert not plan.can_apply and [n.code for n in plan.blocking] == ["current_stage_retired"]
    assert plan.blocking[0].message() == 'השלב הנוכחי "כיול" הוסר בגרסה החדשה. יש לבחור שלב להמשך.'
    assert plan.retired_stages[0].current and plan.new_stages == () and plan.current.continues_in is None
    before = db_digest(conn)
    with pytest.raises(wf.MigrationBlocked) as info:
        wm.apply_migration(session, instance, plan, reason="בלי כיול")
    assert [p.code for p in info.value.problems] == ["current_stage_retired"]
    assert info.value.code == "migration_blocked" and "כיול" in info.value.user_message()
    assert db_digest(conn) == before
    # a mapping to a stage that does not exist, or one that is not needed, is refused as well
    assert [n.code for n in wm.plan_migration(conn, instance, v2, stage_mapping={"s4": "nowhere"}).blocking] == [
        "mapping_target_unknown"]
    assert [n.code for n in wm.plan_migration(conn, instance, v2, stage_mapping={"s4": "s5", "s1": "s2"}).blocking] == [
        "mapping_not_needed"]
    for bad in ({"s4": 5}, {4: "s5"}, ["s4"], "s4"):
        with refuses("invalid_value"):
            wm.plan_migration(conn, instance, v2, stage_mapping=bad)
    with pytest.raises(wf.MigrationBlocked):  # the plan of the preview is blocked: nothing is applied
        wm.apply_migration(session, instance, plan, reason="בלי כיול")
    assert db_digest(conn) == before
    with refuses("migration_plan_stale"):  # a mapping other than the previewed one is not applied silently
        wm.apply_migration(session, instance, plan, reason="בלי כיול", stage_mapping={"s4": "nowhere"})
    assert db_digest(conn) == before
    blocked = wm.plan_migration(conn, instance, v2, stage_mapping={"s4": "nowhere"})
    with pytest.raises(wf.MigrationBlocked):
        wm.apply_migration(session, instance, blocked, reason="בלי כיול", stage_mapping={"s4": "nowhere"})
    assert db_digest(conn) == before
    with refuses("migration_plan_stale"):  # the mapping belongs to the PLAN: a different one is not applied silently
        wm.apply_migration(session, instance, plan, reason="בלי כיול", stage_mapping={"s4": "s5"})
    assert db_digest(conn) == before

    mapped = wm.plan_migration(conn, instance, v2, stage_mapping={"s4": "s5"})
    assert mapped.can_apply and mapped.current.continues_in == "s5" and mapped.stage_mapping == (("s4", "s5"),)
    assert "current_stage_replaced" in [n.code for n in mapped.warnings]
    wm.apply_migration(session, instance, mapped, reason="בלי כיול")
    assert oracle_mismatches(conn) == []
    summary = wf.instance_summary(conn, instance)
    assert (summary.version_no, summary.current_stage.stage_key, summary.current_stage.visit_no) == (2, "s5", 1)
    assert visits(conn, instance, "s4") == [(1, "superseded")] and visits(conn, instance, "s5") == [(1, "active")]
    assert json.loads(conn.execute("SELECT plan_json FROM workflow_migration").fetchone()[0])["stage_mapping"] == {"s4": "s5"}
    assert _stage_progress(conn, instance).percent == pytest.approx(mapped.progress.new_percent)
    assert [o.target.stage_key for o in wf.available_transitions(conn, instance)][:1] == ["s6"]


def test_the_mapping_may_point_back_at_a_stage_that_was_already_completed(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s4")
    plan, _ = _migrate(session, instance, v2_without_calibration(session, spec), mapping={"s4": "s3"})
    assert visits(conn, instance, "s3") == [(1, "superseded"), (2, "active")]
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s3"
    assert _stage_progress(conn, instance).percent == pytest.approx(plan.progress.new_percent)


def test_a_stage_that_comes_back_in_a_later_version_gets_a_new_visit_number(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    _migrate(session, instance, v2_without_calibration(session, spec))
    assert visits(conn, instance, "s4") == [(1, "superseded")]

    def edit(draft: int) -> None:  # bring the optional stage back under the same key
        wd.remove_transition(session, transition_in(conn, draft, "s3", "s5", "advance"))
        back = wd.add_stage(session, draft, "כיול מחדש", stage_key="s4", is_optional=True, position=4)
        wd.add_transition(session, stage_in(conn, draft, "s3"), back, "advance")
        wd.add_transition(session, back, stage_in(conn, draft, "s5"), "advance")
        wd.add_transition(session, stage_in(conn, draft, "s3"), stage_in(conn, draft, "s5"), "skip")
        wd.add_step_template(session, back, "בדיקת כיול")

    v3 = publish_next(session, spec, edit)
    plan = wm.plan_migration(conn, instance, v3)
    assert [(s.stage_key, s.relation) for s in plan.new_stages] == [("s4", "after_current")]
    wm.apply_migration(session, instance, plan, reason="הכיול חזר")
    assert visits(conn, instance, "s4") == [(1, "superseded"), (2, "pending")]
    assert wf.instance_summary(conn, instance).stages[3].status == "pending"
    assert _stage_progress(conn, instance).percent == pytest.approx(plan.progress.new_percent)
    assert counts(conn, "workflow_migration")["workflow_migration"] == 2
    # the step of the old life of that stage is still there, so it is not created a second time
    assert [s.name for s in steps_svc.list_steps(conn, task) if s.stage_key == "s4"] == ["בדיקת כיול"]


# ================================================================================================ steps


def test_step_additions_skip_finished_stages_and_names_that_already_exist(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    steps_svc.add_step(session, task, "כתיבת מסקנות", stage_key="s6")  # the user already has such a step
    steps_before = len(steps_svc.list_steps(conn, task))

    def edit(draft: int) -> None:
        wd.add_step_template(session, stage_in(conn, draft, "s1"), "צעד מאוחר לשלב שהסתיים")  # s1 is completed
        wd.add_step_template(session, stage_in(conn, draft, "s6"), "כתיבת מסקנות")
        wd.add_step_template(session, stage_in(conn, draft, "s6"), "סקירת ספרות", weight=3.0)
        wd.add_step_template(session, stage_in(conn, draft, "s5"), "צעד לשלב הפעיל")

    plan, _ = _migrate(session, instance, publish_next(session, spec, edit))
    assert sorted((a.stage_key, a.name) for a in plan.step_additions) == [
        ("s5", "צעד לשלב הפעיל"), ("s6", "סקירת ספרות")]
    assert "steps_not_added" in [n.code for n in plan.warnings]
    created = steps_svc.list_steps(conn, task)[steps_before:]
    assert sorted((s.stage_key, s.name, s.weight, s.state) for s in created) == [
        ("s5", "צעד לשלב הפעיל", None, "open"), ("s6", "סקירת ספרות", 3.0, "open")]
    assert not [s for s in steps_svc.list_steps(conn, task) if s.name == "צעד מאוחר לשלב שהסתיים"]
    assert work_progress.check_caches(conn) == []


def test_a_project_has_no_steps_to_add(session, spec):
    conn = session.conn
    instance, project = _begin(session, spec, "project")
    plan, _ = _migrate(session, instance, v2_everything(session, spec))
    assert plan.step_additions == () and "steps_added" not in [n.code for n in plan.warnings]
    assert counts(conn, "step")["step"] == 0
    assert version_of(conn, instance) != spec.version_id


def test_the_cached_stage_progress_of_a_project_follows_the_migration(session, spec):
    conn = session.conn
    project = make_project(session, spec)
    store.update(session, "project", project, {"progress_basis": "stages"}, kind="project")
    instance = wf.start_instance(session, "project", project, definition_id=spec.definition_id)
    assert conn.execute("SELECT progress_den FROM project WHERE id = ?", (project,)).fetchone()[0] == 8
    plan, _ = _migrate(session, instance, v2_everything(session, spec))
    assert conn.execute("SELECT progress_den FROM project WHERE id = ?", (project,)).fetchone()[0] == 9
    assert work_progress.check_caches(conn) == [] and plan.progress.new_counted == 9


# ================================================================================================ refusals and guarantees


def test_only_active_and_held_instances_can_be_migrated(session, spec):
    conn = session.conn
    held, _ = _begin(session, spec)
    done, done_task = _begin(session, spec)
    cancelled, _ = _begin(session, spec)
    walk(session, spec, done, done_task, "s8")
    satisfy_exit(session, done, "s8")
    wf.complete_instance(session, done)
    wf.cancel_instance(session, cancelled)
    wf.hold_instance(session, held)
    v2 = v2_everything(session, spec)
    assert wm.plan_migration(conn, held, v2).can_apply
    for instance, status in ((done, "הושלם"), (cancelled, "בוטל")):
        plan = wm.plan_migration(conn, instance, v2)
        assert [n.code for n in plan.blocking] == ["instance_not_migratable"] and status in plan.blocking[0].message()
        with pytest.raises(wf.MigrationBlocked):
            wm.apply_migration(session, instance, plan, reason="x")
    wm.apply_migration(session, held, wm.plan_migration(conn, held, v2), reason="גם מושהה")
    assert wf.instance_summary(conn, held).status == "on_hold" and wf.instance_summary(conn, held).version_no == 2


def test_a_reason_is_mandatory_and_a_stale_plan_is_refused(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    v2 = v2_everything(session, spec)
    plan = wm.plan_migration(conn, instance, v2)
    before = db_digest(conn)
    for reason in (None, "", "   "):
        with refuses("reason_required"):
            wm.apply_migration(session, instance, plan, reason=reason)
    with refuses("too_long"):
        wm.apply_migration(session, instance, plan, reason="א" * 2001)
    fill(session, "task", task, spec)
    wf.transition(session, instance, spec.tr("s1", "s2"))  # the instance moved on since the preview
    with refuses("migration_plan_stale"):
        wm.apply_migration(session, instance, plan, reason="עדכון")
    assert version_of(conn, instance) == spec.version_id and counts(conn, "workflow_migration")["workflow_migration"] == 0
    assert db_digest(conn) != before  # (the transition above did write)
    wm.apply_migration(session, instance, wm.plan_migration(conn, instance, v2), reason="עדכון")  # a fresh preview works
    with refuses("migration_target_invalid"):  # the same plan cannot be applied twice
        wm.apply_migration(session, instance, plan, reason="שוב")


def test_a_failure_midway_leaves_the_instance_exactly_as_it_was(session, spec, monkeypatch):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    v2 = v2_everything(session, spec)
    plan = wm.plan_migration(conn, instance, v2)
    digest = db_digest(conn)

    def boom(*args, **kwargs):
        raise RuntimeError("forced failure")

    targets = [
        (wm, "_follow_new_version"),     # the migration row and the new pin are already written
        (wm, "_create_new_stages"),      # ... and the open visits are already re-pointed
        (wm, "_create_steps"),
        (w, "insert_step"),
        (w, "insert_visit"),
        (w, "insert_deliverables"),
    ]
    for module, name in targets:
        with monkeypatch.context() as patch:
            patch.setattr(module, name, boom)
            with pytest.raises(RuntimeError):
                wm.apply_migration(session, instance, plan, reason="עדכון")
        assert db_digest(conn) == digest, name
    with monkeypatch.context() as patch:  # the audit row is the very last thing written
        patch.setattr(session, "record", boom)
        with pytest.raises(RuntimeError):
            wm.apply_migration(session, instance, plan, reason="עדכון")
    assert db_digest(conn) == digest
    assert version_of(conn, instance) == spec.version_id
    wm.apply_migration(session, instance, plan, reason="עדכון")  # and the same plan still applies
    assert version_of(conn, instance) == v2


def test_a_failure_while_entering_the_mapped_stage_rolls_back_too(session, spec, monkeypatch):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s4")
    plan = wm.plan_migration(conn, instance, v2_without_calibration(session, spec), stage_mapping={"s4": "s5"})
    digest = db_digest(conn)

    def boom(*args, **kwargs):
        raise RuntimeError("forced failure")

    monkeypatch.setattr(w, "enter_stage", boom)
    with pytest.raises(RuntimeError):
        wm.apply_migration(session, instance, plan, reason="עדכון")
    assert db_digest(conn) == digest


def test_the_migration_record_cannot_be_altered_or_forged(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    v2 = v2_everything(session, spec)
    _, migration = _migrate(session, instance, v2)
    for sql in ("UPDATE workflow_migration SET actor_label = 'מישהו אחר'", "DELETE FROM workflow_migration",
                "UPDATE workflow_migration SET id = id + 5"):
        with pytest.raises(sqlite3.IntegrityError, match="history_append_only|id_immutable"):
            conn.execute(sql)
    # the licence to move the pin is the LATEST row: without a new row the pin cannot go back (or anywhere else)
    with pytest.raises(sqlite3.IntegrityError, match="migration_required"):
        conn.execute("UPDATE workflow_instance SET version_id = ? WHERE id = ?", (spec.version_id, instance))
    # a row must describe a real move of the instance from the version it is on now
    with pytest.raises(sqlite3.IntegrityError, match="migration_not_current"):
        conn.execute("INSERT INTO workflow_migration (instance_id, from_version_id, to_version_id, applied_at, actor_label, "
                     "plan_json) VALUES (?, ?, ?, ?, 'x', '{}')", (instance, spec.version_id, v2, store.now()))
    with pytest.raises(sqlite3.IntegrityError, match="migration_noop"):
        conn.execute("INSERT INTO workflow_migration (instance_id, from_version_id, to_version_id, applied_at, actor_label, "
                     "plan_json) VALUES (?, ?, ?, ?, 'x', '{}')", (instance, v2, v2, store.now()))
    with pytest.raises(sqlite3.IntegrityError):  # not a JSON object
        conn.execute("INSERT INTO workflow_migration (instance_id, from_version_id, to_version_id, applied_at, actor_label, "
                     "plan_json) VALUES (?, ?, ?, ?, 'x', '[1]')", (instance, v2, v2, store.now()))
    assert counts(conn, "workflow_migration")["workflow_migration"] == 1 and migration


def test_instances_migrate_one_version_at_a_time_and_independently(session, spec):
    conn = session.conn
    first, first_task = _begin(session, spec)
    second, second_task = _begin(session, spec)
    v2 = v2_everything(session, spec)
    _migrate(session, first, v2)
    assert version_of(conn, first) == v2 and version_of(conn, second) == spec.version_id
    assert wf.instance_summary(conn, second).newer_version_id == v2
    v3 = publish_next(session, spec, lambda draft: wd.update_stage(session, stage_in(conn, draft, "s7"), name="אימות מורחב"))
    _migrate(session, first, v3)
    _migrate(session, second, v3)  # the first version straight to the third
    assert (version_of(conn, first), version_of(conn, second)) == (v3, v3)
    assert [r["to_version_id"] for r in conn.execute("SELECT * FROM workflow_migration ORDER BY id")] == [v2, v3, v3]
    assert [(e.kind, e.message()) for e in wf.list_events(conn, first) if e.kind == "migration"] == [
        ("migration", "התהליך הועבר מגרסה 1 לגרסה 2"), ("migration", "התהליך הועבר מגרסה 2 לגרסה 3")]
    assert wf.instance_summary(conn, first).newer_version_id is None


def test_the_plan_for_the_same_instance_is_deterministic(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    v2 = v2_everything(session, spec)
    assert wm.plan_migration(conn, instance, v2) == wm.plan_migration(conn, instance, v2)


def test_migration_is_refused_for_read_only_sessions_but_the_plan_is_not(session, spec):
    instance, task = _begin(session, spec)
    v2 = v2_everything(session, spec)
    plan = wm.plan_migration(session.conn, instance, v2)
    ro = open_readonly(session)
    try:
        assert wm.plan_migration(ro.conn, instance, v2) == plan
        with pytest.raises(ReadOnlyWorkspace):
            wm.apply_migration(ro, instance, plan, reason="x")
    finally:
        ro.close()
    assert version_of(session.conn, instance) == spec.version_id


def test_a_moved_stage_is_reported_and_the_instance_follows_the_new_order(session):
    conn = session.conn
    definition_id, _version, _ids = build_simple(session, 4)
    instance = wf.start_instance(session, "task", make_task(session), definition_id=definition_id)

    def edit(draft: int) -> None:  # a1 -> a3 -> a2 -> a4
        for source, target in (("a1", "a2"), ("a2", "a3"), ("a3", "a4")):
            wd.remove_transition(session, transition_in(conn, draft, source, target))
        wd.move_stage(session, stage_in(conn, draft, "a3"), 2)
        for source, target in (("a1", "a3"), ("a3", "a2"), ("a2", "a4")):
            wd.add_transition(session, stage_in(conn, draft, source), stage_in(conn, draft, target), "advance")

    v2 = publish_definition(session, definition_id, edit)
    plan = wm.plan_migration(conn, instance, v2)
    assert plan.moved_stages == ("a3", "a2")
    assert plan.kept_stages == ("a1", "a3", "a2", "a4") and plan.new_stages == () and plan.retired_stages == ()
    wm.apply_migration(session, instance, plan, reason="סדר חדש")
    assert [s.stage_key for s in wf.instance_summary(conn, instance).stages] == ["a1", "a3", "a2", "a4"]
    for expected in ("a3", "a2", "a4"):
        wf.transition(session, instance, wf.available_transitions(conn, instance)[0].id)
        assert wf.instance_summary(conn, instance).current_stage.stage_key == expected
