"""Workflow runtime hardening: text hygiene, archived items, ``updated_at``, stage details, previews, migration dates.

Written after the independent review of the runtime. Each test pins one rule the review found missing or wrong; they
all go through the public API (``researchmanager.core.workflow`` and ``workflow_migration``) on synthetic workspaces
built with ``helpers_runtime.build_linear8``.
"""

from __future__ import annotations

import json

import pytest
from helpers_runtime import (
    begin,
    build_linear8,
    counts,
    db_digest,
    decide,
    deliver,
    deliverable_id,
    gate_in,
    make_person,
    make_project,
    make_task,
    open_readonly,
    option,
    oracle_mismatches,
    publish_next,
    refuses,
    satisfy_exit,
    stage_in,
    transition_in,
    version_of,
    walk,
)

from researchmanager.core import people, projects, store, tasks
from researchmanager.core import steps as steps_svc
from researchmanager.core import workflow as wf
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_migration as wm
from researchmanager.core import worktypes as wt
from researchmanager.errors import ValidationError
from researchmanager.i18n import has_key


@pytest.fixture
def spec(session):
    return build_linear8(session)


def _visit(conn, instance: int, key: str | None = None, status: str | None = None) -> int:
    """The id of the latest visit of ``key`` (default: the active one)."""
    sql = "SELECT id FROM stage_instance WHERE instance_id = ?"
    args: list = [instance]
    if key is not None:
        sql += " AND stage_key = ?"
        args.append(key)
    if status is not None or key is None:
        sql += " AND status = ?"
        args.append(status or "active")
    return int(conn.execute(sql + " ORDER BY visit_no DESC LIMIT 1", args).fetchone()[0])


def _updated_at(conn, kind: str, entity: int) -> str:
    return conn.execute("SELECT updated_at FROM " + kind + " WHERE id = ?", (entity,)).fetchone()[0]  # noqa: S608


def _v2(session, spec) -> int:
    """A longer s2, a new stage ``safety`` with a step, and a step in s6."""
    conn = session.conn

    def edit(draft: int) -> None:
        wd.update_stage(session, stage_in(conn, draft, "s2"), name="תכנון מפורט", duration_days=5)
        safety = wd.add_stage(session, draft, "בדיקת בטיחות", stage_key="safety", position=3)
        wd.add_transition(session, stage_in(conn, draft, "s2"), safety, "advance")
        wd.add_transition(session, safety, stage_in(conn, draft, "s3"), "advance")
        wd.add_step_template(session, safety, "בדיקת ציוד מגן")
        wd.add_step_template(session, stage_in(conn, draft, "s6"), "כתיבת מסקנות")

    return publish_next(session, spec, edit)


# ================================================================================================ text hygiene


def test_a_reason_with_a_nul_character_is_refused_and_invisible_text_is_no_text(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    digest = db_digest(conn)
    for bad in ("a\x00b", "\x00"):
        with refuses("invalid_value"):
            wf.hold_instance(session, instance, reason=bad)
        with refuses("invalid_value"):
            wf.cancel_instance(session, instance, reason=bad)
    with refuses("invalid_value"):
        wf.set_deliverable_state(session, deliverable_id(conn, instance, "מסמך תכנון"), "draft", note="x\x00")
    assert db_digest(conn) == digest  # nothing was written, not even an audit row
    with refuses("too_long"):
        wf.hold_instance(session, instance, reason="א" * 5001)

    wf.hold_instance(session, instance, reason="​ ‏﻿")  # only invisible characters: no reason at all
    hold = next(e for e in wf.list_events(conn, instance) if e.subkind == "hold")
    assert hold.reason is None
    wf.resume_instance(session, instance, reason="­")
    assert next(e for e in wf.list_events(conn, instance) if e.subkind == "resume").reason is None


def test_invisible_text_does_not_satisfy_a_demanded_reason(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s5")
    to_s8 = option(conn, instance, "s8")  # the branch asks for a reason
    assert to_s8.requires_reason
    for reason in (None, "", "   ", "​​", "\x00"):
        with pytest.raises(ValidationError) as info:
            wf.transition(session, instance, to_s8.id, reason=reason)
        assert info.value.code in {"reason_required", "invalid_value"}, reason
    with refuses("reason_required"):
        workflow_plan = wm.plan_migration(conn, instance, _v2(session, spec))
        wm.apply_migration(session, instance, workflow_plan, reason="​")


def test_notes_and_labels_are_cleaned_like_reasons(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    item = deliverable_id(conn, instance, "מסמך תכנון")
    with refuses("invalid_value"):
        wf.set_deliverable_state(session, item, "draft", version_label="v\x001")
    with refuses("too_long"):
        wf.set_deliverable_state(session, item, "draft", version_label="v" * 201)
    changed = wf.set_deliverable_state(session, item, "draft", note="​", version_label="  v1  ")
    assert changed["version_label"] == (None, "v1") and "notes" not in changed  # an invisible note is no note


# ================================================================================================ archived items


@pytest.mark.parametrize("kind", ["task", "project"])
def test_an_archived_item_refuses_every_workflow_mutation_and_works_again_once_restored(session, spec, kind):
    conn = session.conn
    instance, entity = begin(session, spec, kind)
    walk(session, spec, instance, entity, "s2", kind=kind)
    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    doc = deliverable_id(conn, instance, "מסמך תכנון")
    visit = _visit(conn, instance)
    plan = wm.plan_migration(conn, instance, _v2(session, spec))
    go = option(conn, instance, "s3").id
    assert plan.can_apply
    if kind == "task":
        tasks.archive_task(session, entity)
    else:
        projects.archive_project(session, entity)
    digest = db_digest(conn)
    calls = {
        "transition": lambda: wf.transition(session, instance, go),
        "complete_instance": lambda: wf.complete_instance(session, instance),
        "hold_instance": lambda: wf.hold_instance(session, instance),
        "resume_instance": lambda: wf.resume_instance(session, instance),
        "cancel_instance": lambda: wf.cancel_instance(session, instance),
        "decide_gate": lambda: wf.decide_gate(session, instance, gate, "approved"),
        "set_deliverable_state": lambda: wf.set_deliverable_state(session, doc, "accepted"),
        "set_stage_details": lambda: wf.set_stage_details(session, visit, notes="x"),
        "apply_migration": lambda: wm.apply_migration(session, instance, plan, reason="עדכון"),
    }
    assert set(wf.MUTATORS) - {"start_instance"} <= set(calls)  # a new mutator must be listed here
    for name, call in calls.items():
        with refuses("item_archived"):
            call()
        assert db_digest(conn) == digest, name  # no row, no audit entry, no step and no progress figure moved
    # reads still work
    wf.instance_summary(conn, instance)
    wf.available_transitions(conn, instance)
    wm.plan_migration(conn, instance, plan.to_version_id)
    if kind == "task":
        tasks.restore_task(session, entity)
    else:
        projects.restore_project(session, entity)
    wf.hold_instance(session, instance, reason="אחרי שחזור")
    assert next(iter(counts(conn, "workflow_instance").values())) == 1


# ================================================================================================ stage details


def test_the_details_of_a_stage_visit_can_be_edited_and_are_audited(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    visit = _visit(conn, instance)
    owner = make_person(session)
    changed = wf.set_stage_details(
        session, visit, owner_person_id=owner, notes="  הערה לשלב  ", planned_start="2031-03-03", planned_due="2031-03-10")
    assert changed == {
        "owner_person_id": (None, owner), "notes": (None, "הערה לשלב"), "planned_start": (changed["planned_start"][0], "2031-03-03"),
        "planned_due": (changed["planned_due"][0], "2031-03-10")}
    row = conn.execute("SELECT * FROM stage_instance WHERE id = ?", (visit,)).fetchone()
    assert (row["owner_person_id"], row["notes"], row["planned_start"], row["planned_due"]) == (
        owner, "הערה לשלב", "2031-03-03", "2031-03-10")
    # what the history shows
    event = next(e for e in wf.list_events(conn, instance) if e.kind == "stage")
    assert (event.subkind, event.actor, event.stage_key) == ("updated", "בודק", "s1")
    assert event.message() and "{" not in event.message()
    assert "instance_stage_updated" in [r[0] for r in conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = 'workflow_instance' AND entity_id = ?", (instance,))]

    digest = db_digest(conn)  # nothing differs: nothing is written
    assert wf.set_stage_details(session, visit, owner_person_id=owner, notes="הערה לשלב") == {}
    assert wf.set_stage_details(session, visit) == {}
    assert db_digest(conn) == digest

    cleared = wf.set_stage_details(session, visit, owner_person_id=None, notes=None, planned_due=None)
    assert cleared == {"owner_person_id": (owner, None), "notes": ("הערה לשלב", None), "planned_due": ("2031-03-10", None)}


def test_stage_details_refuse_what_cannot_be_stored(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    visit = _visit(conn, instance)
    digest = db_digest(conn)
    with refuses("stage_dates_order"):
        wf.set_stage_details(session, visit, planned_start="2031-03-10", planned_due="2031-03-03")
    with refuses("bad_date"):
        wf.set_stage_details(session, visit, planned_start="10/03/2031")
    with refuses("invalid_value"):
        wf.set_stage_details(session, visit, notes="a\x00")
    with refuses("too_long"):
        wf.set_stage_details(session, visit, notes="א" * 5001)
    with refuses("entity_not_found"):
        wf.set_stage_details(session, visit, owner_person_id=10**9)
    with refuses("entity_not_found"):
        wf.set_stage_details(session, 10**9, notes="x")
    with refuses("entity_not_found"):
        wf.set_stage_details(session, 2**70, notes="x")
    with refuses("invalid_value"):
        wf.set_stage_details(session, "1", notes="x")  # type: ignore[arg-type]
    with refuses("invalid_value"):
        wf.set_stage_details(session, True, notes="x")  # type: ignore[arg-type]
    with refuses("archived_ref"):
        wf.set_stage_details(session, visit, owner_person_id=make_person(session, archived=True))
    # a due date alone is checked against the start already stored
    wf.set_stage_details(session, visit, planned_start="2031-03-10", planned_due="2031-03-12")
    with refuses("stage_dates_order"):
        wf.set_stage_details(session, visit, planned_due="2031-03-09")
    digest_after = db_digest(conn)
    assert digest != digest_after  # (the one valid call above)
    with refuses("stage_dates_order"):
        wf.set_stage_details(session, visit, planned_start="2031-03-13")
    assert db_digest(conn) == digest_after


def test_stage_details_only_for_open_visits_of_a_running_instance(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s3")
    done = _visit(conn, instance, "s1")
    pending = _visit(conn, instance, "s6")
    active = _visit(conn, instance)
    with refuses("stage_not_open"):
        wf.set_stage_details(session, done, notes="x")
    assert wf.set_stage_details(session, pending, notes="עתידי") == {"notes": (None, "עתידי")}  # a visit still ahead
    wf.hold_instance(session, instance)
    assert wf.set_stage_details(session, active, notes="בהמתנה") == {"notes": (None, "בהמתנה")}  # on hold is fine
    wf.resume_instance(session, instance)
    wf.cancel_instance(session, instance)
    with refuses("instance_bad_status"):
        wf.set_stage_details(session, active, notes="אחרי ביטול")
    ro = open_readonly(session)
    try:
        assert wf.list_events(ro.conn, instance)  # the stage rows are part of the history of a read-only session
    finally:
        ro.close()


def test_an_archived_owner_who_is_already_there_may_stay(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    visit = _visit(conn, instance)
    owner = make_person(session)
    wf.set_stage_details(session, visit, owner_person_id=owner)
    people.archive_person(session, owner)
    assert wf.set_stage_details(session, visit, owner_person_id=owner, notes="הערה") == {"notes": (None, "הערה")}
    with refuses("archived_ref"):  # but nobody can be newly given to an archived person
        wf.set_stage_details(session, _visit(conn, instance, "s2", "pending"), owner_person_id=owner)


# ================================================================================================ updated_at


def test_every_engine_modification_moves_the_updated_at_of_the_item_even_inside_one_clock_tick(session, spec, monkeypatch):
    conn = session.conn
    instance, task = begin(session, spec)

    def step(label: str, call) -> None:
        before = _updated_at(conn, "task", task)
        with monkeypatch.context() as patch:
            patch.setattr(store, "now", lambda: before)  # the system clock has not moved since the last write
            call()
        assert _updated_at(conn, "task", task) > before, label

    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    visit = _visit(conn, instance)
    step("details", lambda: wf.set_stage_details(session, visit, notes="א"))
    step("hold", lambda: wf.hold_instance(session, instance))
    step("resume", lambda: wf.resume_instance(session, instance))
    walk(session, spec, instance, task, "s2")
    step("deliverable", lambda: wf.set_deliverable_state(session, deliverable_id(conn, instance, "מסמך תכנון"), "draft"))
    step("gate", lambda: wf.decide_gate(session, instance, gate, "approved"))
    deliver(session, instance, "מסמך תכנון")
    step("transition", lambda: wf.transition(session, instance, option(conn, instance, "s3").id))
    plan = wm.plan_migration(conn, instance, _v2(session, spec))
    step("migration", lambda: wm.apply_migration(session, instance, plan, reason="עדכון"))
    step("cancel", lambda: wf.cancel_instance(session, instance))


def test_skipping_a_stage_marks_its_steps_not_applicable_with_no_progress_fraction(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s3")
    decide(session, instance, "מוכנות הציוד", "satisfied")
    wf.transition(session, instance, transition_in(conn, version_of(conn, instance), "s3", "s5", "skip"))
    row = conn.execute("SELECT state, fraction FROM step WHERE task_id = ? AND stage_key = 's4'", (task,)).fetchone()
    assert (row["state"], row["fraction"]) == ("na", 0)


def test_new_steps_follow_the_live_steps_without_a_gap_after_a_removed_trailing_step(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    live = steps_svc.list_steps(conn, task)
    assert [s.position for s in live] == list(range(1, len(live) + 1))
    steps_svc.remove_step(session, live[-1].id)
    wm.apply_migration(session, instance, wm.plan_migration(conn, instance, _v2(session, spec)), reason="עדכון")
    positions = [s.position for s in steps_svc.list_steps(conn, task)]
    assert positions == list(range(1, len(positions) + 1)), positions
    assert {s.name for s in steps_svc.list_steps(conn, task)} >= {"בדיקת ציוד מגן", "כתיבת מסקנות"}


# ================================================================================================ the new-item preview


def test_the_new_item_preview_knows_the_item_it_is_for(session, spec):
    conn = session.conn
    task = make_task(session, spec)
    store.update(session, "task", task, {"planned_start": "2031-03-03"}, kind="task")
    preview = wf.preview_new_instance(conn, "task", spec.version_id, entity_id=task)
    assert preview.entity_id == task and preview.start_date == "2031-03-03" and preview.blocking == ()
    assert preview.stages[0].planned_start == "2031-03-03"
    explicit = wf.preview_new_instance(conn, "task", spec.version_id, entity_id=task, start_date="2032-01-05")
    assert explicit.start_date == "2032-01-05"
    assert wf.preview_new_instance(conn, "task", spec.version_id).entity_id is None
    # what start_instance does with the same item
    instance = wf.start_instance(session, "task", task, spec.version_id)
    first = conn.execute("SELECT planned_start FROM stage_instance WHERE instance_id = ? AND stage_key = 's1'", (instance,))
    assert first.fetchone()[0] == "2031-03-03"
    again = wf.preview_new_instance(conn, "task", spec.version_id, entity_id=task)
    assert [n.code for n in again.blocking] == ["instance_exists"] and "תהליך" in again.blocking[0].message()
    with refuses("entity_not_found"):
        wf.preview_new_instance(conn, "task", spec.version_id, entity_id=10**9)
    with refuses("entity_not_found"):
        wf.preview_new_instance(conn, "project", spec.version_id, entity_id=task + 10**6)


def test_the_new_item_preview_says_why_an_archived_item_or_definition_cannot_start(session, spec):
    conn = session.conn
    task = make_task(session, spec)
    tasks.archive_task(session, task)
    assert [n.code for n in wf.preview_new_instance(conn, "task", spec.version_id, entity_id=task).blocking] == [
        "entity_archived"]
    with pytest.raises(ValidationError):
        wf.start_instance(session, "task", task, spec.version_id)
    other = make_task(session, spec)
    wd.archive_definition(session, spec.definition_id)
    codes = [n.code for n in wf.preview_new_instance(conn, "task", spec.version_id, entity_id=other).blocking]
    assert codes == ["definition_archived"]
    for note in wf.preview_new_instance(conn, "task", spec.version_id, entity_id=task).blocking:
        assert note.message() and "{" not in note.message()


# ================================================================================================ required fields


def test_a_required_field_of_another_work_type_is_not_demanded(session, spec):
    conn = session.conn
    typed_instance, typed_task = begin(session, spec)
    assert {u.kind for u in option(conn, typed_instance, "s2").unmet} == {"required_field"}  # its own fields: demanded
    typeless = make_task(session, None)  # no work type: owns no custom field, so the stage cannot demand one
    instance = wf.start_instance(session, "task", typeless, definition_id=spec.definition_id)
    assert option(conn, instance, "s2").unmet == () and option(conn, instance, "s2").ready
    wf.transition(session, instance, option(conn, instance, "s2").id)
    other_type = wt.create_work_type(session, "סוג אחר", applies_task=True, applies_project=True)
    switched = make_task(session, None, work_type_id=other_type)
    instance = wf.start_instance(session, "task", switched, definition_id=spec.definition_id)
    assert option(conn, instance, "s2").unmet == ()
    store.update(session, "task", switched, {"work_type_id": spec.work_type_id}, kind="task")
    assert {u.kind for u in option(conn, instance, "s2").unmet} == {"required_field"}  # now it owns them


# ================================================================================================ rework and steps


def test_a_rework_option_names_the_steps_it_would_reopen_and_the_ones_that_stay_not_applicable(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s7")
    stats = next(s for s in steps_svc.list_steps(conn, task) if s.name == "ניתוח סטטיסטי")
    steps_svc.set_step_state(session, stats.id, "na")
    rework = option(conn, instance, "s5")
    assert rework.kind == "rework"
    assert set(rework.reopenable_steps) == {"ביצוע המדידות", "תיעוד סטיות"}
    assert rework.kept_not_applicable == ("ניתוח סטטיסטי",)
    forward = [o for o in wf.available_transitions(conn, instance) if o.kind == "advance"][0]
    assert forward.reopenable_steps == () and forward.kept_not_applicable == ()
    wf.transition(session, instance, rework.id, reason="חזרה על המדידות", reopen_steps=True)
    states = {s.name: s.state for s in steps_svc.list_steps(conn, task)}
    assert states["ביצוע המדידות"] == states["תיעוד סטיות"] == "open" and states["ניתוח סטטיסטי"] == "na"
    assert oracle_mismatches(conn) == []


# ================================================================================================ cancelled instances


def test_a_cancelled_instance_has_no_progress_inputs_and_no_running_clock(session, spec):
    conn = session.conn
    project = make_project(session, spec)
    store.update(session, "project", project, {"progress_basis": "stages"}, kind="project")
    instance = wf.start_instance(session, "project", project, definition_id=spec.definition_id)
    walk(session, spec, instance, project, "s3", kind="project")
    assert wf.stage_progress_inputs(conn, instance) and wf.time_in_stage(conn, instance) is not None
    wf.cancel_instance(session, instance)
    assert wf.stage_progress_inputs(conn, instance) == []
    assert wf.time_in_stage(conn, instance) is None and wf.instance_summary(conn, instance).time_in_stage is None
    assert oracle_mismatches(conn) == []


# ================================================================================================ the progress oracle


def test_the_oracle_notices_a_cache_that_disagrees_with_the_engine(session, spec):
    conn = session.conn
    project = make_project(session, spec)
    store.update(session, "project", project, {"progress_basis": "stages"}, kind="project")
    instance = wf.start_instance(session, "project", project, definition_id=spec.definition_id)
    walk(session, spec, instance, project, "s6", kind="project")
    assert oracle_mismatches(conn) == []
    v2 = _retire_calibration(session, spec)
    wm.apply_migration(session, instance, wm.plan_migration(conn, instance, v2), reason="בלי כיול")
    assert oracle_mismatches(conn) == []
    # the visit of the retired stage read as completed again is exactly the drift the migration used to leave behind
    conn.execute("UPDATE stage_instance SET status = 'completed' WHERE instance_id = ? AND stage_key = 's4'", (instance,))
    assert oracle_mismatches(conn) != []


def _retire_calibration(session, spec) -> int:
    conn = session.conn

    def edit(draft: int) -> None:
        wd.remove_transition(session, transition_in(conn, draft, "s3", "s5", "skip"))
        wd.remove_stage(session, stage_in(conn, draft, "s4"))
        wd.add_transition(session, stage_in(conn, draft, "s3"), stage_in(conn, draft, "s5"), "advance")

    return publish_next(session, spec, edit)


# ================================================================================================ migration details


def test_a_migration_plan_proposes_the_planned_dates_of_the_new_durations_for_open_stages_only(session, spec):
    conn = session.conn
    task = make_task(session, spec)
    instance = wf.start_instance(session, "task", task, definition_id=spec.definition_id, start_date="2031-03-03")
    walk(session, spec, instance, task, "s2")
    v2 = _v2(session, spec)  # s2 takes 5 days instead of 3 and a new stage follows it
    plan = wm.plan_migration(conn, instance, v2)
    revised = {r.stage_key: r for r in plan.revised_dates}
    assert "s1" not in revised  # a finished stage keeps the dates it was planned with
    fresh = {s.stage_key: s for s in wf.preview_new_instance(conn, "task", v2, start_date="2031-03-03").stages}
    assert {"s2", "safety", "s3"} <= set(revised)
    for key, item in revised.items():
        assert (item.new_start, item.new_due) == (fresh[key].planned_start, fresh[key].planned_due), key
        assert item.name and item.old_start != item.new_start or item.old_due != item.new_due
    assert revised["safety"].old_start is None
    before = db_digest(conn)
    assert wm.plan_migration(conn, instance, v2).revised_dates == plan.revised_dates and db_digest(conn) == before
    wm.apply_migration(session, instance, plan, reason="עדכון")
    row = conn.execute("SELECT planned_start, planned_due FROM stage_instance WHERE instance_id = ? AND stage_key = 's2'",
                       (instance,)).fetchone()
    assert (row[0], row[1]) != (revised["s2"].new_start, revised["s2"].new_due)  # a proposal: nothing was rewritten
    assert wm.plan_migration(conn, instance, _v3_after(session, spec)).can_apply


def _v3_after(session, spec) -> int:
    def edit(draft: int) -> None:
        wd.update_stage(session, stage_in(session.conn, draft, "s3"), duration_days=9)

    return publish_next(session, spec, edit)


def test_a_migration_plan_without_planned_dates_proposes_none(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)  # no start date anywhere
    assert wm.plan_migration(conn, instance, _v2(session, spec)).revised_dates == ()


def test_the_mapping_belongs_to_the_plan(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s4")
    v2 = _retire_calibration(session, spec)
    plain = wm.plan_migration(conn, instance, v2)
    mapped = wm.plan_migration(conn, instance, v2, stage_mapping={"s4": "s5"})
    assert plain.fingerprint != mapped.fingerprint  # two plans that would do different things are never confused
    before = db_digest(conn)
    with refuses("migration_plan_stale"):
        wm.apply_migration(session, instance, mapped, reason="עדכון", stage_mapping={"s4": "s6"})
    with refuses("migration_plan_stale"):
        wm.apply_migration(session, instance, mapped, reason="עדכון", stage_mapping={})
    assert db_digest(conn) == before
    wm.apply_migration(session, instance, mapped, reason="עדכון", stage_mapping={"s4": "s5"})  # the same mapping: fine
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s5"
    assert oracle_mismatches(conn) == []


def test_finished_visits_of_kept_stages_follow_the_new_version_but_keep_their_updated_at(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s5")
    finished = {r["id"]: (r["updated_at"], r["completed_at"], r["started_at"]) for r in conn.execute(
        "SELECT id, updated_at, completed_at, started_at FROM stage_instance WHERE instance_id = ? AND status = 'completed'",
        (instance,))}
    assert finished
    v2 = _v2(session, spec)
    wm.apply_migration(session, instance, wm.plan_migration(conn, instance, v2), reason="עדכון")
    for visit_id, stored in finished.items():
        row = conn.execute(
            "SELECT si.updated_at, si.completed_at, si.started_at, sd.version_id FROM stage_instance si "
            "JOIN stage_def sd ON sd.id = si.stage_def_id WHERE si.id = ?", (visit_id,)).fetchone()
        assert tuple(row)[:3] == stored and row["version_id"] == v2
    assert oracle_mismatches(conn) == []


# ================================================================================================ catalog


def test_every_column_the_engine_audits_has_a_hebrew_history_label(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    visit = _visit(conn, instance)
    wf.set_stage_details(session, visit, notes="א", owner_person_id=make_person(session))
    walk(session, spec, instance, task, "s2")
    deliver(session, instance, "מסמך תכנון", "draft", note="טיוטה", version_label="גרסה 1")
    decide(session, instance, "אישור תכנון")
    wf.hold_instance(session, instance, reason="המתנה")
    wf.resume_instance(session, instance)
    satisfy_exit(session, instance, "s2")
    wf.transition(session, instance, option(conn, instance, "s3").id)
    wm.apply_migration(session, instance, wm.plan_migration(conn, instance, _v2(session, spec)), reason="עדכון")
    columns: set[str] = set()
    for row in conn.execute("SELECT changes_json FROM audit_log WHERE operation LIKE 'instance_%' AND changes_json IS NOT NULL"):
        columns.update(json.loads(row[0]))
    assert {"status", "decision", "gate", "stage", "steps", "transition_kind", "notes"} <= columns
    assert sorted(c for c in columns if not has_key(f"history.field.{c}")) == []
    for value in ("active", "on_hold", "completed", "cancelled", "missing", "draft", "submitted", "accepted", "na"):
        assert has_key(f"history.value.status.{value}"), value
    for value in ("satisfied", "approved", "rejected", "revoked", "overridden"):
        assert has_key(f"history.value.decision.{value}"), value
