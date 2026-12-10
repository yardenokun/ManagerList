"""Workflow runtime, part 1: starting instances, the new-instance preview, reads and transitions.

Everything runs through the public API (``researchmanager.core.workflow``) on synthetic workspaces. The shared
process is ``helpers_runtime.build_linear8``: eight stages with one optional stage, a skip, a branch, two rework loops
and a reopen edge, plus gates, deliverables, required fields and step templates (see that module). Gates, deliverables,
status changes, history, atomicity and scale are in ``test_workflow_runtime_gates.py``; migration in
``test_workflow_migration.py``.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest
from helpers_runtime import (
    SEQ,
    begin,
    build_linear8,
    build_simple,
    counts,
    db_digest,
    decide,
    deliver,
    fill,
    file_digest,
    fill_missing,
    finish_steps,
    make_person,
    make_project,
    make_task,
    open_readonly,
    option,
    publish_next,
    publish_unchecked,
    refuses,
    satisfy_exit,
    satisfy_move,
    stage_in,
    statuses,
    transition_in,
    unmet_kinds,
    unique,
    version_of,
    visits,
    walk,
)

from researchmanager.core import progress, store, work_progress
from researchmanager.core import steps as steps_svc
from researchmanager.core import workflow as wf
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_runtime_preview as pv
from researchmanager.core.workflow_runtime_model import PrerequisitesUnmet
from researchmanager.core import worktypes as wt
from researchmanager.i18n import has_key


@pytest.fixture
def spec(session):
    return build_linear8(session)


# ================================================================================================ start_instance


def test_start_creates_every_row_of_a_task_instance(session, spec):
    conn = session.conn
    task = make_task(session, spec)
    instance = wf.start_instance(session, "task", task, definition_id=spec.definition_id, reason="התחלה")

    row = conn.execute("SELECT * FROM workflow_instance WHERE id = ?", (instance,)).fetchone()
    assert (row["task_id"], row["project_id"], row["status"], row["version_id"]) == (task, None, "active", spec.version_id)
    assert row["ended_at"] is None and row["started_at"] == row["created_at"]
    assert wf.find_instance(conn, "task", task) == instance
    assert wf.find_instance(conn, "project", task) is None

    # one visit per stage: the initial one is active, the rest wait
    assert [(r["stage_key"], r["visit_no"], r["status"]) for r in conn.execute(
        "SELECT stage_key, visit_no, status FROM stage_instance WHERE instance_id = ? ORDER BY id", (instance,))
    ] == [(k, 1, "active" if k == "s1" else "pending") for k in SEQ]
    started = conn.execute("SELECT stage_key FROM stage_instance WHERE instance_id = ? AND started_at IS NOT NULL",
                           (instance,)).fetchall()
    assert [r[0] for r in started] == ["s1"]

    # deliverable definitions become 'missing' deliverable instances (one per definition, whatever its stage)
    names = [r[0] for r in conn.execute(
        "SELECT dd.name FROM deliverable_instance di JOIN deliverable_def dd ON dd.id = di.deliverable_def_id "
        "JOIN stage_instance si ON si.id = di.stage_instance_id WHERE si.instance_id = ? ORDER BY dd.id", (instance,))]
    assert names == ["מסמך תכנון", "נתונים גולמיים", "יומן הרצה", "דוח סיכום"]
    assert {r[0] for r in conn.execute("SELECT status FROM deliverable_instance")} == {"missing"}

    # step templates become open task steps that carry their stage key and (relative) weights
    steps = steps_svc.list_steps(conn, task)
    assert [(s.name, s.stage_key, s.state) for s in steps] == [
        ("ניסוח השאלה", "s1", "open"), ("קביעת קריטריונים", "s1", "open"), ("בדיקת כיול", "s4", "open"),
        ("ביצוע המדידות", "s5", "open"), ("תיעוד סטיות", "s5", "open"),
        ("ניתוח סטטיסטי", "s6", "open"), ("הפקת גרפים", "s6", "open"),
    ]
    assert [s.weight for s in steps] == [None] * 5 + [2.0, 1.0]
    assert [s.position for s in steps] == sorted(s.position for s in steps)

    # history: the start event and the audit rows; the caches agree with the steps
    events = wf.list_events(conn, instance)
    assert [(e.subkind, e.actor, e.reason) for e in events] == [("start", "בודק", "התחלה")]
    assert conn.execute("SELECT kind, from_stage_key, to_stage_key FROM transition_event").fetchall()[0][:] == (
        "start", None, "s1")
    assert "instance_started" in [r[0] for r in conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = 'workflow_instance' AND entity_id = ?", (instance,))]
    assert "instance_steps_created" in [r[0] for r in conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = 'task' AND entity_id = ?", (task,))]
    assert work_progress.check_caches(conn) == []
    summary = wf.instance_summary(conn, instance)
    assert (summary.status, summary.current_stage.stage_key, summary.terminal_reached) == ("active", "s1", False)


def test_start_for_a_project_creates_no_steps(session, spec):
    conn = session.conn
    project = make_project(session, spec)
    instance = wf.start_instance(session, "project", project, definition_id=spec.definition_id)
    assert conn.execute("SELECT project_id, task_id FROM workflow_instance WHERE id = ?", (instance,)).fetchone()[:] == (
        project, None)
    assert counts(conn, "step", "stage_instance", "deliverable_instance") == {
        "step": 0, "stage_instance": 8, "deliverable_instance": 4}
    summary = wf.instance_summary(conn, instance)
    assert summary.entity_kind == "project" and summary.entity_id == project
    assert all(stage.steps is None for stage in summary.stages)
    assert wf.find_instance(conn, "project", project) == instance and wf.find_instance(conn, "task", project) is None


def test_start_pins_the_latest_published_version_and_publishing_never_moves_old_instances(session, spec):
    conn = session.conn
    old_instance, _ = _begin(session, spec)
    v2 = publish_next(session, spec, lambda draft: wd.update_stage(session, stage_in(conn, draft, "s2"), name="תכנון מתוקן"))
    assert v2 != spec.version_id
    new_instance, _ = _begin(session, spec)
    assert version_of(conn, old_instance) == spec.version_id
    assert version_of(conn, new_instance) == v2
    assert wf.instance_summary(conn, old_instance).newer_version_id == v2
    assert wf.instance_summary(conn, new_instance).newer_version_id is None
    # the old instance still shows the old stage name and can still be worked
    assert {s.stage_key: s.name for s in wf.instance_summary(conn, old_instance).stages}["s2"] == "תכנון"
    assert {s.stage_key: s.name for s in wf.instance_summary(conn, new_instance).stages}["s2"] == "תכנון מתוקן"
    before = db_digest(conn)
    publish_next(session, spec)  # a third version
    assert version_of(conn, old_instance) == spec.version_id and version_of(conn, new_instance) == v2
    assert counts(conn, "workflow_migration")["workflow_migration"] == 0
    assert db_digest(conn) != before  # the versions changed, instance tables did not (next assertion)
    assert wf.available_transitions(conn, old_instance)[0].transition.id == spec.tr("s1", "s2")


def _begin(session, spec, kind="task", **kw):
    return begin(session, spec, kind, **kw)


def test_start_with_an_explicit_published_version(session, spec):
    conn = session.conn
    v2 = publish_next(session, spec)
    # v1 is retired now, v2 published
    with refuses("version_not_published"):
        wf.start_instance(session, "task", make_task(session, spec), spec.version_id)
    task = make_task(session, spec)
    instance = wf.start_instance(session, "task", task, v2)
    assert version_of(conn, instance) == v2
    wd.ensure_draft(session, spec.definition_id)  # a draft is not startable either
    draft = wd.draft_version(conn, spec.definition_id).id
    with refuses("version_not_published"):
        wf.start_instance(session, "task", make_task(session, spec), draft)
    with refuses("entity_not_found"):
        wf.start_instance(session, "task", make_task(session, spec), 999_999)
    other = build_simple(session)
    with refuses("invalid_value"):  # the definition and the version disagree
        wf.start_instance(session, "task", make_task(session, spec), v2, definition_id=other[0])


def test_start_uses_the_default_workflow_of_the_work_type(session, spec):
    with refuses("workflow_not_specified"):
        wf.start_instance(session, "task", make_task(session, spec))
    wt.set_default_workflow(session, spec.work_type_id, spec.definition_id)
    task = make_task(session, spec)
    instance = wf.start_instance(session, "task", task)
    assert version_of(session.conn, instance) == spec.version_id
    with refuses("workflow_not_specified"):  # an entity without a work type and no definition
        wf.start_instance(session, "task", make_task(session, None))


@pytest.mark.parametrize("kind", ["task", "project"])
def test_one_instance_per_entity_even_after_it_was_cancelled(session, spec, kind):
    instance, entity = _begin(session, spec, kind)
    with refuses("instance_exists"):
        wf.start_instance(session, kind, entity, definition_id=spec.definition_id)
    wf.cancel_instance(session, instance, reason="לא נחוץ")
    with refuses("instance_exists"):  # the schema's unique index covers every status
        wf.start_instance(session, kind, entity, definition_id=spec.definition_id)
    assert counts(session.conn, "workflow_instance")["workflow_instance"] == 1


def test_start_refuses_bad_inputs(session, spec):
    task = make_task(session, spec)
    with refuses("invalid_value"):
        wf.start_instance(session, "milestone", task, definition_id=spec.definition_id)
    for bad in (True, "1", 1.5, None):
        with refuses("invalid_value"):
            wf.start_instance(session, "task", bad, definition_id=spec.definition_id)
    with refuses("entity_not_found"):
        wf.start_instance(session, "task", 999_999, definition_id=spec.definition_id)
    with refuses("entity_not_found"):
        wf.start_instance(session, "task", 2**70, definition_id=spec.definition_id)
    with refuses("entity_not_found"):
        wf.start_instance(session, "project", task + 1_000_000, definition_id=spec.definition_id)
    store.set_archived(session, "task", task, True, kind="task")
    with refuses("archived_ref"):
        wf.start_instance(session, "task", task, definition_id=spec.definition_id)
    live = make_task(session, spec)
    with refuses("entity_not_found"):
        wf.start_instance(session, "task", live, definition_id=999_999)
    wd.archive_definition(session, spec.definition_id)
    with refuses("definition_archived"):
        wf.start_instance(session, "task", live, definition_id=spec.definition_id)
    with refuses("bad_date"):
        wf.start_instance(session, "task", live, definition_id=build_simple(session)[0], start_date="2026-13-40")
    assert counts(session.conn, "workflow_instance")["workflow_instance"] == 0


def test_start_refuses_a_version_without_an_initial_stage(session):
    definition_id, _version, ids = build_simple(session, 2, publish=False)
    session.conn.execute("UPDATE stage_def SET is_initial = 0 WHERE id = ?", (ids[0],))
    version = publish_unchecked(session, definition_id)
    task = make_task(session)
    with refuses("workflow_invalid"):
        wf.start_instance(session, "task", task, version)
    preview = wf.preview_new_instance(session.conn, "task", version)
    assert [n.code for n in preview.blocking] == ["no_initial_stage"] and preview.initial_stage_key == ""
    assert preview.blocking[0].message()


def test_start_records_the_start_date_as_a_proposal_only(session, spec):
    conn = session.conn
    task = make_task(session, spec)
    instance = wf.start_instance(session, "task", task, definition_id=spec.definition_id, start_date="2026-03-02")
    planned = {r["stage_key"]: (r["planned_start"], r["planned_due"]) for r in conn.execute(
        "SELECT stage_key, planned_start, planned_due FROM stage_instance WHERE instance_id = ?", (instance,))}
    assert planned["s1"] == ("2026-03-02", "2026-03-04")
    assert planned["s3"] == ("2026-03-08", "2026-03-10")
    assert planned["s5"] == (None, None)  # no duration: nothing is invented
    # the planned start of the entity is used when no date is given
    other = make_task(session, spec)
    store.update(session, "task", other, {"planned_start": "2026-04-01"}, kind="task")
    second = wf.start_instance(session, "task", other, definition_id=spec.definition_id)
    assert conn.execute("SELECT planned_start FROM stage_instance WHERE instance_id = ? AND stage_key = 's1'",
                        (second,)).fetchone()[0] == "2026-04-01"
    # without any date there are no planned dates at all
    third, _ = _begin(session, spec)
    assert {r[0] for r in conn.execute(
        "SELECT planned_start FROM stage_instance WHERE instance_id = ?", (third,))} == {None}


# ------------------------------------------------------------------------------------------------ step weights


def _weighted(session, weights: list[float | None]) -> tuple[int, int]:
    """A one-stage-pair definition whose first stage carries step templates with the given weights."""
    definition_id = wd.create_definition(session, unique("תהליך משקלים"))
    version = wd.ensure_draft(session, definition_id)
    first = wd.add_stage(session, version, "ראשון", stage_key="w1")
    last = wd.add_stage(session, version, "אחרון", stage_key="w2", is_terminal=True)
    wd.add_transition(session, first, last, "advance")
    for index, weight in enumerate(weights):
        wd.add_step_template(session, first, f"צעד {index + 1}", weight=weight)
    wd.publish_draft(session, definition_id)
    return definition_id, wd.draft_version(session.conn, definition_id) and 0 or int(session.conn.execute(
        "SELECT id FROM workflow_version WHERE definition_id = ? AND status = 'published'", (definition_id,)).fetchone()[0])


def test_huge_template_weights_are_scaled_into_the_step_range(session):
    definition_id, version = _weighted(session, [1e100, 5e99, None])
    task = make_task(session)
    preview = wf.preview_new_instance(session.conn, "task", version)
    assert preview.blocking == ()
    instance = wf.start_instance(session, "task", task, definition_id=definition_id)
    weights = [s.weight for s in steps_svc.list_steps(session.conn, task)]
    assert all(w is not None and 0 < w < 1e15 for w in weights)
    assert weights[0] / weights[1] == pytest.approx(2.0)
    assert weights[0] / weights[2] == pytest.approx(1e100)  # an unweighted step counts as 1.0, like everywhere
    # the preview says what is stored
    assert [s.stored_weight for s in preview.stages[0].steps] == pytest.approx(weights)
    assert [s.weight for s in preview.stages[0].steps] == [1e100, 5e99, None]
    assert work_progress.check_caches(session.conn) == []
    assert wf.instance_summary(session.conn, instance).stages[0].steps.total == 3


def test_a_weight_at_the_limit_is_scaled_and_one_below_it_is_kept(session):
    definition_id, version = _weighted(session, [1e15, 1.0])
    first = make_task(session)
    wf.start_instance(session, "task", first, definition_id=definition_id)
    stored = [s.weight for s in steps_svc.list_steps(session.conn, first)]
    assert stored[0] < 1e15 and stored[0] / stored[1] == pytest.approx(1e15)
    below, version_below = _weighted(session, [9.9e14, 1.0])
    second = make_task(session)
    wf.start_instance(session, "task", second, definition_id=below)
    assert [s.weight for s in steps_svc.list_steps(session.conn, second)] == [9.9e14, 1.0]
    assert version_below


def test_weights_that_cannot_be_represented_are_refused_with_a_clear_error(session):
    definition_id, version = _weighted(session, [1e100, 1e-300])
    preview = wf.preview_new_instance(session.conn, "task", version)
    assert [n.code for n in preview.blocking] == ["step_weights_unrepresentable"]
    task = make_task(session)
    before = db_digest(session.conn)
    with refuses("step_weights_unrepresentable"):
        wf.start_instance(session, "task", task, definition_id=definition_id)
    assert db_digest(session.conn) == before  # nothing was written
    # a project has no steps, so the weights cannot hurt it
    assert wf.preview_new_instance(session.conn, "project", version).blocking == ()
    assert wf.start_instance(session, "project", make_project(session), definition_id=definition_id)


# ================================================================================================ preview


def _stage_rows(conn: sqlite3.Connection, instance_id: int):
    return conn.execute(
        "SELECT si.stage_key, si.status, si.planned_start, si.planned_due FROM stage_instance si "
        "WHERE si.instance_id = ? ORDER BY si.id", (instance_id,)).fetchall()


def test_preview_writes_nothing_and_matches_what_start_creates(session, spec):
    conn = session.conn
    before_file, before_rows = _file_hash(session), db_digest(conn)
    preview = wf.preview_new_instance(conn, "task", spec.version_id, start_date="2026-03-02")
    assert (_file_hash(session), db_digest(conn)) == (before_file, before_rows)
    assert conn.in_transaction is False

    assert (preview.version_id, preview.version_no, preview.definition_id) == (spec.version_id, 1, spec.definition_id)
    assert preview.entity_kind == "task" and preview.start_date == "2026-03-02" and preview.folders == ()
    assert preview.initial_stage_key == "s1" and preview.blocking == ()
    assert [s.stage_key for s in preview.stages] == list(SEQ) and preview.stage_count == 8
    assert preview.optional_keys == ("s4",)
    assert (preview.step_count, preview.deliverable_count, preview.gate_count) == (7, 4, 5)
    s2, s5, s8 = preview.stages[1], preview.stages[4], preview.stages[7]
    assert [(g.name, g.kind, g.applies_on, g.allow_override) for g in s2.gates] == [
        ("אישור תכנון", "approval", "exit", True)]
    assert [(d.name, d.required) for d in s5.deliverables] == [("נתונים גולמיים", True), ("יומן הרצה", False)]
    assert [f for f in preview.stages[0].required_fields] == ["מטרה", "השערה"]
    assert s8.terminal and s5.duration_basis == "calendar" and preview.stages[0].status == "active"
    assert preview.stages[1].status == "pending"
    assert (preview.stages[0].planned_start, preview.stages[0].planned_due) == ("2026-03-02", "2026-03-04")
    assert preview.stages[3].dates_note == "no_duration" and preview.stages[0].dates_note is None

    # ... and start_instance creates exactly that
    task = make_task(session, spec)
    instance = wf.start_instance(session, "task", task, definition_id=spec.definition_id, start_date="2026-03-02")
    created = [(r["stage_key"], r["status"], r["planned_start"], r["planned_due"]) for r in _stage_rows(conn, instance)]
    assert created == [(s.stage_key, s.status, s.planned_start, s.planned_due) for s in preview.stages]
    assert [s.name for s in steps_svc.list_steps(conn, task)] == [
        step.name for stage in preview.stages for step in stage.steps]
    summary = wf.instance_summary(conn, instance)
    assert [len(s.deliverables) for s in summary.stages] == [len(s.deliverables) for s in preview.stages]
    assert [len(s.gates) for s in summary.stages] == [len(s.gates) for s in preview.stages]


def _file_hash(session) -> str:
    return file_digest(session.path)


def test_preview_for_a_project_has_no_steps_and_works_read_only(session, spec):
    _begin(session, spec)  # data in the file
    ro = open_readonly(session)
    try:
        preview = wf.preview_new_instance(ro.conn, "project", spec.version_id)
        assert preview.steps_materialized is False and preview.step_count == 0 and preview.deliverable_count == 4
        assert all(s.planned_start is None and s.dates_note == "no_start" for s in preview.stages)
        assert [s.steps for s in preview.stages][5][0].name == "ניתוח סטטיסטי"  # still listed, for the form
    finally:
        ro.close()


def test_preview_refuses_unpublished_versions_and_bad_inputs(session, spec):
    conn = session.conn
    publish_next(session, spec)
    with refuses("version_not_published"):  # v1 is retired now
        wf.preview_new_instance(conn, "task", spec.version_id)
    wd.ensure_draft(session, spec.definition_id)
    with refuses("version_not_published"):
        wf.preview_new_instance(conn, "task", wd.draft_version(conn, spec.definition_id).id)
    latest = wd.latest_published(conn, spec.definition_id).id
    with refuses("invalid_value"):
        wf.preview_new_instance(conn, "folder", latest)
    with refuses("invalid_value"):
        wf.preview_new_instance(conn, "task", True)
    with refuses("entity_not_found"):
        wf.preview_new_instance(conn, "task", 999_999)
    with refuses("bad_date"):
        wf.preview_new_instance(conn, "task", latest, start_date="03/02/2026")
    with refuses("invalid_value"):
        wf.preview_new_instance(conn, "task", latest, weekend_days=[7])
    with refuses("invalid_value"):
        wf.preview_new_instance(conn, "task", latest, weekend_days=[0, 1, 2, 3, 4, 5, 6])
    with refuses("invalid_value"):
        wf.preview_new_instance(conn, "task", latest, weekend_days=5)


def _timed(session, durations: list[tuple[int | None, str]]) -> int:
    definition_id = wd.create_definition(session, unique("תהליך תאריכים"))
    version = wd.ensure_draft(session, definition_id)
    ids = [
        wd.add_stage(session, version, f"שלב {i}", stage_key=f"t{i}", duration_days=days, duration_basis=basis,
                     is_terminal=i == len(durations) - 1)
        for i, (days, basis) in enumerate(durations)
    ]
    for left, right in zip(ids, ids[1:], strict=False):
        wd.add_transition(session, left, right, "advance")
    wd.publish_draft(session, definition_id)
    return int(session.conn.execute(
        "SELECT id FROM workflow_version WHERE definition_id = ? AND status = 'published'", (definition_id,)).fetchone()[0])


def test_preview_dates_chain_calendar_days_zero_duration_and_gaps(session):
    version = _timed(session, [(3, "calendar"), (0, "calendar"), (2, "calendar"), (None, "calendar"), (1, "calendar")])
    preview = wf.preview_new_instance(session.conn, "task", version, start_date="2026-02-27")
    dates = [(s.planned_start, s.planned_due, s.dates_note) for s in preview.stages]
    assert dates == [
        ("2026-02-27", "2026-03-01", None),      # 3 days, inclusive
        ("2026-03-02", "2026-03-02", None),      # a zero-day stage starts and ends the same day, takes no time
        ("2026-03-02", "2026-03-03", None),      # and the next one starts that same day
        ("2026-03-04", None, "no_duration"),     # no duration: no due date ...
        (None, None, "no_duration"),             # ... and nothing after it is invented
    ]
    undated = wf.preview_new_instance(session.conn, "task", version)
    assert {(s.planned_start, s.planned_due, s.dates_note) for s in undated.stages} == {(None, None, "no_start")}


def test_preview_dates_for_workdays_need_a_working_week(session):
    version = _timed(session, [(2, "workdays"), (1, "workdays"), (0, "workdays"), (1, "calendar")])
    without = wf.preview_new_instance(session.conn, "task", version, start_date="2026-03-05")
    assert [(s.planned_start, s.planned_due, s.dates_note) for s in without.stages] == [
        ("2026-03-05", None, "workdays_unknown"), (None, None, "workdays_unknown"),
        (None, None, "workdays_unknown"), (None, None, "workdays_unknown")]
    israeli = wf.preview_new_instance(session.conn, "task", version, start_date="2026-03-05", weekend_days=[4, 5])
    # Thursday 2026-03-05: two workdays are Thursday and Sunday; Friday and Saturday are the weekend
    assert [(s.planned_start, s.planned_due) for s in israeli.stages] == [
        ("2026-03-05", "2026-03-08"), ("2026-03-09", "2026-03-09"), ("2026-03-10", "2026-03-10"),
        ("2026-03-10", "2026-03-10")]  # the zero-day stage takes no time: the calendar stage starts the same day
    # a start date on a weekend day moves to the next working day
    moved = wf.preview_new_instance(session.conn, "task", version, start_date="2026-03-06", weekend_days=[4, 5])
    assert moved.stages[0].planned_start == "2026-03-08"
    start_weekend = wf.start_instance(
        session, "task", make_task(session), definition_id=_definition_of(session, version),
        start_date="2026-03-05", weekend_days=[4, 5])
    assert _stage_rows(session.conn, start_weekend)[0]["planned_due"] == "2026-03-08"


def _definition_of(session, version_id: int) -> int:
    return int(session.conn.execute("SELECT definition_id FROM workflow_version WHERE id = ?", (version_id,)).fetchone()[0])


def test_preview_dates_past_the_last_calendar_day_are_not_invented(session):
    version = _timed(session, [(3, "calendar"), (1, "calendar")])
    preview = wf.preview_new_instance(session.conn, "task", version, start_date="9999-12-30")
    assert preview.stages[0].dates_note == "out_of_range" and preview.stages[0].planned_due is None
    assert preview.stages[1].planned_start is None


def test_folder_hook_is_empty_until_the_storage_phase(session, spec):
    assert pv.folder_plan(session.conn, spec.version_id, "task") == ()
    assert wf.preview_new_instance(session.conn, "project", spec.version_id).folders == ()


# ================================================================================================ reads


def test_summary_describes_the_whole_instance(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    s = wf.instance_summary(conn, instance)
    assert (s.instance_id, s.entity_kind, s.entity_id, s.status) == (instance, "task", task, "active")
    assert (s.definition_id, s.version_id, s.version_no, s.newer_version_id) == (spec.definition_id, spec.version_id, 1, None)
    assert s.uid and s.started_at and s.ended_at is None and s.definition_name
    assert [x.stage_key for x in s.stages] == list(SEQ) and s.retired_stages == ()
    assert s.current_stage.stage_key == "s1" and [x.stage_key for x in s.current_stages] == ["s1"]
    assert s.optional_keys == ("s4",)
    assert (s.completed_keys, s.skipped_keys, s.returned_keys) == ((), (), ())
    assert s.pending_keys == SEQ[1:]
    assert s.terminal_reached is False
    assert [o.target.stage_key for o in s.next_transitions] == ["s2"]
    assert s.time_in_stage.stage_key == "s1" and s.time_in_stage.visit_no == 1
    first = s.stages[0]
    assert (first.status, first.visit_no, first.current, first.retired, first.return_count) == ("active", 1, True, False, 0)
    assert first.steps.total == 2 and first.steps.open == 2 and first.steps.done == 0
    assert [d.name for d in s.deliverables] == ["מסמך תכנון", "נתונים גולמיים", "יומן הרצה", "דוח סיכום"]
    assert [(g.name, g.state, g.met) for g in s.stages[1].gates] == [("אישור תכנון", "pending", False)]
    assert s.stages[3].optional and not s.stages[3].current and s.stages[7].terminal and s.stages[0].initial


def test_summary_tracks_completed_skipped_returned_and_blocked(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s7")
    s = wf.instance_summary(conn, instance)
    assert s.completed_keys == ("s1", "s2", "s3", "s4", "s5", "s6") and s.current_stage.stage_key == "s7"
    assert [g.name for g in s.blocked_gates] == ["אישור אימות", "מוכנות לסגירה"]  # the exit gate and the next entry gate
    wf.transition(session, instance, spec.tr("s7", "s5"), reason="תוצאות חריגות")
    s = wf.instance_summary(conn, instance)
    assert s.current_stage.stage_key == "s5" and s.returned_keys == ("s7",)
    assert (s.stages[6].return_count, s.stages[6].status, s.stages[6].visit_no) == (1, "pending", 2)
    assert s.stages[4].visit_no == 2 and s.stages[4].status == "active"
    assert s.completed_keys == ("s1", "s2", "s3", "s4")


def test_stage_progress_inputs_feed_the_progress_engine_and_never_equate_position_with_percent(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    inputs = wf.stage_progress_inputs(conn, instance)
    assert [(i.key, i.status, i.optional, i.visit_no) for i in inputs] == [
        (k, "active" if k == "s1" else "pending", k == "s4", 1) for k in SEQ]
    assert progress.stage_progress(inputs).percent == 0.0  # the active stage earns nothing
    walk(session, spec, instance, task, "s5", skip_optional=True)
    result = progress.stage_progress(wf.stage_progress_inputs(conn, instance))
    # the skipped optional stage leaves the denominator; the active stage earns nothing
    assert (result.completed, result.counted, result.skipped_excluded) == (3, 7, 1)
    assert result.percent == pytest.approx(300 / 7)


def test_time_passing_changes_nothing(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    fill(session, "task", task, spec)
    now = wf.time_in_stage(conn, instance)
    digest, summary_now = db_digest(conn), wf.instance_summary(conn, instance)
    later = wf.time_in_stage(conn, instance, as_of=_iso(now.since, timedelta(days=3650)))
    assert later.days >= 3649 and later.elapsed > now.elapsed and later.stage_key == "s1"
    assert wf.time_in_stage(conn, instance, as_of=now.since).elapsed == timedelta(0)
    assert wf.time_in_stage(conn, instance, as_of="2000-01-01T00:00:00Z").elapsed == timedelta(0)  # before the start
    far = wf.instance_summary(conn, instance, as_of=_iso(now.since, timedelta(days=40_000)))
    assert far.time_in_stage.days > 39_000
    # nothing else differs: same stage, same transitions, same unmet list, no row written
    assert (far.current_stage.stage_key, far.status, far.completed_keys) == (
        summary_now.current_stage.stage_key, summary_now.status, summary_now.completed_keys)
    assert [(o.id, o.unmet, o.ready) for o in far.next_transitions] == [
        (o.id, o.unmet, o.ready) for o in summary_now.next_transitions]
    assert db_digest(conn) == digest
    assert wf.available_transitions(conn, instance)[0].ready  # fields were filled; no deadline ever blocks
    with refuses("bad_date"):
        wf.time_in_stage(conn, instance, as_of="not a date")
    with refuses("bad_date"):
        wf.time_in_stage(conn, instance, as_of=12345)


def _iso(since: str, delta: timedelta) -> str:
    moment = datetime.fromisoformat(since.replace("Z", "+00:00")) + delta
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def test_time_in_stage_of_instances_without_an_active_stage(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    wf.cancel_instance(session, instance)
    assert wf.time_in_stage(conn, instance) is None  # a cancelled instance has no running clock ...
    assert wf.instance_summary(conn, instance).time_in_stage is None  # ... in either read
    done, entity = _begin(session, spec)
    walk(session, spec, done, entity, "s8")
    satisfy_exit(session, done, "s8")
    wf.complete_instance(session, done)
    assert wf.time_in_stage(conn, done) is None


def test_reads_are_idempotent_and_work_read_only(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s3")
    digest = db_digest(conn)
    first = (wf.instance_summary(conn, instance, as_of="2030-01-01T00:00:00Z"), wf.list_events(conn, instance),
             wf.available_transitions(conn, instance), wf.stage_progress_inputs(conn, instance))
    second = (wf.instance_summary(conn, instance, as_of="2030-01-01T00:00:00Z"), wf.list_events(conn, instance),
              wf.available_transitions(conn, instance), wf.stage_progress_inputs(conn, instance))
    assert first == second and db_digest(conn) == digest
    ro = open_readonly(session)
    try:
        assert wf.instance_summary(ro.conn, instance, as_of="2030-01-01T00:00:00Z") == first[0]
        assert wf.list_events(ro.conn, instance) == first[1]
        assert wf.available_transitions(ro.conn, instance) == first[2]
        assert wf.stage_progress_inputs(ro.conn, instance) == first[3]
        assert wf.find_instance(ro.conn, "task", task) == instance
    finally:
        ro.close()


def test_reads_refuse_unknown_instances(session):
    conn = session.conn
    for call in (wf.instance_summary, wf.available_transitions, wf.stage_progress_inputs, wf.time_in_stage,
                 wf.list_events):
        with refuses("entity_not_found"):
            call(conn, 999_999)
        with refuses("entity_not_found"):
            call(conn, 2**70)
        with refuses("invalid_value"):
            call(conn, "1")
    with refuses("invalid_value"):
        wf.find_instance(conn, "folder", 1)
    with refuses("invalid_value"):
        wf.find_instance(conn, "task", True)
    assert wf.find_instance(conn, "task", 2**70) is None and wf.find_instance(conn, "task", 12345) is None


# ================================================================================================ unmet prerequisites


def test_required_fields_block_and_name_the_missing_field(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    opt = option(conn, instance, "s2")
    assert unmet_kinds(opt) == ["required_field", "required_field"] and not opt.ready and not opt.can_override
    assert {u.category for u in opt.unmet} == {"completion"}
    assert {u.ref for u in opt.unmet} == {spec.fields["objective"], spec.fields["hypothesis"]}
    messages = [u.message() for u in opt.unmet]
    assert messages == ["שדה חובה חסר: מטרה (שלב: הגדרה)", "שדה חובה חסר: השערה (שלב: הגדרה)"]
    with pytest.raises(wf.PrerequisitesUnmet) as info:
        wf.transition(session, instance, opt.id)
    assert info.value.code == "prerequisites_unmet" and len(info.value.unmet) == 2
    text = info.value.user_message()
    assert all(m in text for m in messages)
    fill(session, "task", task, spec, "objective")
    assert [u.message() for u in option(conn, instance, "s2").unmet] == ["שדה חובה חסר: השערה (שלב: הגדרה)"]
    fill(session, "task", task, spec, "hypothesis")
    assert option(conn, instance, "s2").ready
    assert visits(conn, instance, "s1") == [(1, "active")]  # a refused transition changed nothing


def test_required_fields_of_a_project_and_archived_fields(session, spec):
    conn = session.conn
    instance, project = _begin(session, spec, "project")
    assert unmet_kinds(option(conn, instance, "s2")) == ["required_field"] * 2
    fill(session, "project", project, spec)
    assert option(conn, instance, "s2").ready
    # an archived field can no longer be filled, so it is not demanded
    task_instance, task = _begin(session, spec)
    wt.archive_field(session, spec.fields["hypothesis"])
    assert [u.ref for u in option(conn, task_instance, "s2").unmet] == [spec.fields["objective"]]


def test_gates_block_per_state_and_overridability_is_reported(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    opt = option(conn, instance, "s3")
    kinds = unmet_kinds(opt)
    assert kinds == ["gate", "deliverable"]
    gate, deliverable = opt.unmet
    assert (gate.category, gate.overridable, gate.gate_kind) == ("approval", True, "approval")
    assert (deliverable.category, deliverable.overridable) == ("deliverable", False)
    assert gate.message() == "שער ללא אישור: אישור תכנון (שלב: תכנון)"
    assert deliverable.message() == "תוצר חסר: מסמך תכנון (מצב: חסר; שלב: תכנון)"
    assert opt.can_override is False  # the missing deliverable cannot be overridden
    decide(session, instance, "אישור תכנון", "rejected", comment="חסר פירוט")
    assert option(conn, instance, "s3").unmet[0].message() == "השער נדחה: אישור תכנון (שלב: תכנון)"
    decide(session, instance, "אישור תכנון", "approved")
    decide(session, instance, "אישור תכנון", "revoked")
    assert option(conn, instance, "s3").unmet[0].message() == "האישור לשער בוטל: אישור תכנון (שלב: תכנון)"
    decide(session, instance, "אישור תכנון", "approved")
    assert unmet_kinds(option(conn, instance, "s3")) == ["deliverable"]
    deliver(session, instance, "מסמך תכנון", "draft")
    assert option(conn, instance, "s3").unmet[0].message() == "תוצר חסר: מסמך תכנון (מצב: טיוטה; שלב: תכנון)"
    deliver(session, instance, "מסמך תכנון", "submitted")  # submitted counts as delivered for a REQUIRED deliverable
    assert option(conn, instance, "s3").ready


def test_open_steps_block_only_where_the_stage_demands_them(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    opt = option(conn, instance, "s6")
    assert unmet_kinds(opt) == ["steps_open", "gate", "deliverable"]  # completion, then the exit gate, then deliverables
    steps = opt.unmet[0]
    assert (steps.category, steps.overridable) == ("completion", False)
    assert steps.message() == "צעדים שלא הושלמו בשלב ביצוע: ביצוע המדידות, תיעוד סטיות"
    # the deliverable gate is derived from the deliverables themselves
    gate = opt.unmet[1]
    assert (gate.category, gate.gate_kind, gate.overridable) == ("deliverable", "deliverable", False)
    assert "נתונים גולמיים" in gate.message()
    deliver(session, instance, "נתונים גולמיים")
    assert unmet_kinds(option(conn, instance, "s6")) == ["steps_open"]
    steps_list = steps_svc.list_steps(conn, task)
    open_here = [s for s in steps_list if s.stage_key == "s5"]
    steps_svc.set_step_state(session, open_here[0].id, "done")
    assert option(conn, instance, "s6").unmet[0].message() == "צעדים שלא הושלמו בשלב ביצוע: תיעוד סטיות"
    steps_svc.set_step_state(session, open_here[1].id, "na")  # not applicable does not block
    assert option(conn, instance, "s6").ready


def test_projects_have_no_steps_to_check(session, spec):
    conn = session.conn
    instance, project = _begin(session, spec, "project")
    walk(session, spec, instance, project, "s5", kind="project")
    assert "steps_open" not in unmet_kinds(option(conn, instance, "s6"))


def test_entry_gates_of_the_target_block_the_move_into_it(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s7")
    decide(session, instance, "אישור אימות")
    opt = option(conn, instance, "s8")
    assert unmet_kinds(opt) == ["gate"] and opt.unmet[0].stage_key == "s8" and opt.unmet[0].overridable
    assert opt.can_override  # the only unmet item is an overridable gate
    decide(session, instance, "מוכנות לסגירה", "satisfied")
    assert option(conn, instance, "s8").ready


def test_each_check_is_reported_separately(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    by_category: dict[str, list[str]] = {}
    for unmet in option(conn, instance, "s6").unmet:
        by_category.setdefault(unmet.category, []).append(unmet.kind)
    assert by_category == {"completion": ["steps_open"], "deliverable": ["gate", "deliverable"]}
    # no approval-category entry exists in s5 at all; s2 has one
    other, _ = _begin(session, spec)
    walk(session, spec, other, _, "s2")
    assert {u.category for u in option(conn, other, "s3").unmet} == {"approval", "deliverable"}


# ================================================================================================ transitions


def _advance(session, spec, instance, task, source, target, kind="task"):
    if source in ("s1", "s5"):
        fill_missing(session, kind, task, spec)
    satisfy_move(session, instance, source, target, entity_kind=kind, entity_id=task)
    return wf.transition(session, instance, transition_in(session.conn, version_of(session.conn, instance), source, target))


def test_advance_completes_the_visit_and_activates_the_target(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    fill(session, "task", task, spec)
    event_id = wf.transition(session, instance, spec.tr("s1", "s2"), reason="מוכן")
    assert statuses(conn, instance)["s1"] == "completed" and statuses(conn, instance)["s2"] == "active"
    event = conn.execute("SELECT * FROM transition_event WHERE id = ?", (event_id,)).fetchone()
    assert (event["kind"], event["from_stage_key"], event["to_stage_key"], event["actor_label"], event["reason"]) == (
        "advance", "s1", "s2", "בודק", "מוכן")
    assert event["overrides_json"] is None and event["occurred_at"].endswith("Z")
    row = conn.execute("SELECT status, started_at, completed_at FROM stage_instance WHERE instance_id = ? "
                       "AND stage_key = 's1'", (instance,)).fetchone()
    assert row["status"] == "completed" and row["completed_at"] and row["started_at"] and row["completed_at"] >= row["started_at"]
    assert conn.execute("SELECT started_at FROM stage_instance WHERE instance_id = ? AND stage_key = 's2'",
                        (instance,)).fetchone()[0] is not None
    assert [o.target.stage_key for o in wf.available_transitions(conn, instance)] == ["s3"]
    assert "instance_transition" in [r[0] for r in conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = 'workflow_instance' AND entity_id = ?", (instance,))]


def test_transition_checks_membership_and_the_current_stage(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    fill(session, "task", task, spec)
    for bad in (spec.tr("s2", "s3"), spec.tr("s7", "s5"), spec.tr("s8", "s7"), 999_999):
        with refuses("transition_not_allowed"):
            wf.transition(session, instance, bad)
    for bad in (True, "1", None, 1.0):
        with refuses("invalid_value"):
            wf.transition(session, instance, bad)
    with refuses("invalid_value"):
        wf.transition(session, True, spec.tr("s1", "s2"))
    with refuses("entity_not_found"):
        wf.transition(session, 999_999, spec.tr("s1", "s2"))
    other_definition = build_simple(session)
    other_transition = int(conn.execute("SELECT id FROM transition_def WHERE version_id = ? LIMIT 1",
                                        (other_definition[1],)).fetchone()[0])
    with refuses("transition_not_allowed"):  # a transition of another definition
        wf.transition(session, instance, other_transition)
    assert counts(conn, "transition_event")["transition_event"] == 1  # only the start event


def test_a_transition_of_an_older_version_is_not_valid_for_an_instance_pinned_to_a_newer_one(session, spec):
    conn = session.conn
    old, task = _begin(session, spec)
    v2 = publish_next(session, spec)
    new, task2 = _begin(session, spec)
    fill(session, "task", task2, spec)
    with refuses("transition_not_allowed"):
        wf.transition(session, new, spec.tr("s1", "s2"))  # that is the transition of v1
    fill(session, "task", task, spec)
    wf.transition(session, old, spec.tr("s1", "s2"))
    wf.transition(session, new, transition_in(conn, v2, "s1", "s2"))
    with refuses("transition_not_allowed"):
        wf.transition(session, old, transition_in(conn, v2, "s2", "s3"))


def test_skip_bypasses_only_optional_stages(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s3")
    optional = option(conn, instance, "s5")  # the skip s3 -> s5
    assert optional.kind == "skip" and optional.bypassed == ("s4",) and optional.label == "בלי כיול"
    satisfy_exit(session, instance, "s3")
    steps_before = [s.state for s in steps_svc.list_steps(conn, task) if s.stage_key == "s4"]
    assert steps_before == ["open"]
    wf.transition(session, instance, spec.tr("s3", "s5"))
    assert statuses(conn, instance)["s4"] == "skipped" and statuses(conn, instance)["s5"] == "active"
    assert [s.state for s in steps_svc.list_steps(conn, task) if s.stage_key == "s4"] == ["na"]  # no longer counts
    assert wf.instance_summary(conn, instance).skipped_keys == ("s4",)
    event = conn.execute("SELECT kind, from_stage_key, to_stage_key FROM transition_event ORDER BY id DESC").fetchone()
    assert tuple(event) == ("skip", "s3", "s5")
    assert work_progress.check_caches(conn) == []
    assert "instance_steps_na" in [r[0] for r in conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = 'task' AND entity_id = ?", (task,))]


def test_a_skip_over_a_required_stage_is_refused(session):
    """The builder refuses to publish such a skip; the engine still must not run one."""
    definition_id, _version, ids = build_simple(session, 3, publish=False)
    wd.add_transition(session, ids[0], ids[2], "skip")  # a1 -> a3 jumps over a2, which is not optional
    version = publish_unchecked(session, definition_id)
    task = make_task(session)
    instance = wf.start_instance(session, "task", task, version)
    skip = transition_in(session.conn, version, "a1", "a3", "skip")
    opt = [o for o in wf.available_transitions(session.conn, instance) if o.id == skip][0]
    assert opt.refusal == "stage_not_optional" and not opt.ready and not opt.can_override
    with refuses("stage_not_optional") as info:
        wf.transition(session, instance, skip)
    assert "שלב 2" in info.value.user_message()
    assert statuses(session.conn, instance) == {"a1": "active", "a2": "pending", "a3": "pending"}


def test_a_skip_that_bypasses_nothing_is_refused(session):
    definition_id, _version, ids = build_simple(session, 2, publish=False)
    wd.add_transition(session, ids[0], ids[1], "skip")  # next to each other: nothing to skip
    version = publish_unchecked(session, definition_id)
    instance = wf.start_instance(session, "task", make_task(session), version)
    with refuses("transition_not_allowed"):
        wf.transition(session, instance, transition_in(session.conn, version, "a1", "a2", "skip"))


def test_branch_jumps_forward_and_marks_what_it_leaves_behind_as_skipped(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    branch = option(conn, instance, "s8")
    assert branch.kind == "branch" and branch.requires_reason and branch.bypassed == ("s6", "s7")
    satisfy_exit(session, instance, "s5", entity_id=task)
    decide(session, instance, "מוכנות לסגירה", "satisfied")
    with refuses("reason_required"):
        wf.transition(session, instance, spec.tr("s5", "s8"))
    wf.transition(session, instance, spec.tr("s5", "s8"), reason="הניסוי הופסק")
    assert statuses(conn, instance)["s5"] == "completed" and statuses(conn, instance)["s8"] == "active"
    assert statuses(conn, instance)["s6"] == statuses(conn, instance)["s7"] == "skipped"
    # stage-based progress is honest about it: required stages that were skipped stay in the denominator
    result = progress.stage_progress(wf.stage_progress_inputs(conn, instance))
    assert "required_stage_skipped" in result.issues


def test_rework_returns_the_visit_and_creates_new_visits_without_rewriting_history(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s7")
    s5_first = conn.execute("SELECT id, completed_at FROM stage_instance WHERE instance_id = ? AND stage_key = 's5'",
                            (instance,)).fetchone()
    rework = option(conn, instance, "s5")
    assert rework.kind == "rework" and rework.requires_reason and rework.ready  # nothing is checked on a return
    with refuses("reason_required"):
        wf.transition(session, instance, rework.id)
    event_id = wf.transition(session, instance, rework.id, reason="יש לחזור על המדידה")
    assert visits(conn, instance, "s7") == [(1, "returned"), (2, "pending")]
    assert visits(conn, instance, "s6") == [(1, "superseded"), (2, "pending")]
    assert visits(conn, instance, "s5") == [(1, "superseded"), (2, "active")]
    assert visits(conn, instance, "s4") == [(1, "completed")]  # before the target: untouched
    assert visits(conn, instance, "s1") == [(1, "completed")]
    # the first visit rows were not rewritten
    assert conn.execute("SELECT completed_at FROM stage_instance WHERE id = ?", (s5_first["id"],)).fetchone()[0] == s5_first["completed_at"]
    # the new visits start clean: deliverables missing again, approvals to be obtained again
    assert [(d.visit_no, d.status) for d in wf.instance_summary(conn, instance).stages[4].deliverables] == [
        (2, "missing"), (2, "missing")]
    assert wf.instance_summary(conn, instance).stages[6].gates[0].state == "pending"
    assert conn.execute("SELECT reason FROM transition_event WHERE id = ?", (event_id,)).fetchone()[0].startswith("יש לחזור")
    # the closed loop keeps counting visits
    satisfy_exit(session, instance, "s5", entity_id=task)
    wf.transition(session, instance, spec.tr("s5", "s6"))
    assert visits(conn, instance, "s5") == [(1, "superseded"), (2, "completed")]
    assert wf.instance_summary(conn, instance).stages[4].visits[0].status == "superseded"


def test_rework_to_an_earlier_stage_creates_visits_for_every_stage_in_between(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s7")
    wf.transition(session, instance, spec.tr("s7", "s2"))  # this rework does not require a reason
    expected = {"s2": [(1, "superseded"), (2, "active")], "s3": [(1, "superseded"), (2, "pending")],
                "s4": [(1, "superseded"), (2, "pending")], "s5": [(1, "superseded"), (2, "pending")],
                "s6": [(1, "superseded"), (2, "pending")], "s7": [(1, "returned"), (2, "pending")]}
    assert {k: visits(conn, instance, k) for k in expected} == expected
    assert visits(conn, instance, "s1") == [(1, "completed")] and visits(conn, instance, "s8") == [(1, "pending")]
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s2"
    # the stage inputs for the progress engine count the current visit of every stage
    result = progress.stage_progress(wf.stage_progress_inputs(conn, instance))
    assert (result.completed, result.counted) == (1, 8)


def test_rework_reopens_done_steps_only_when_asked(session, spec):
    conn = session.conn
    for reopen in (False, True):
        instance, task = _begin(session, spec)
        walk(session, spec, instance, task, "s7")
        done_before = [s.state for s in steps_svc.list_steps(conn, task) if s.stage_key == "s5"]
        assert done_before == ["done", "done"]
        wf.transition(session, instance, spec.tr("s7", "s5"), reason="שוב", reopen_steps=reopen)
        states = [s.state for s in steps_svc.list_steps(conn, task) if s.stage_key == "s5"]
        assert states == (["open", "open"] if reopen else ["done", "done"])
        assert work_progress.check_caches(conn) == []


def test_a_rework_into_the_same_stage_is_a_new_visit(session):
    definition_id, _version, ids = build_simple(session, 2, publish=False)
    wd.add_transition(session, ids[0], ids[0], "rework", requires_reason=True)
    wd.publish_draft(session, definition_id)
    instance = wf.start_instance(session, "task", make_task(session), definition_id=definition_id)
    wf.transition(session, instance, int(session.conn.execute(
        "SELECT id FROM transition_def WHERE kind = 'rework' AND from_stage_id = ?", (ids[0],)).fetchone()[0]), reason="שוב")
    assert visits(session.conn, instance, "a1") == [(1, "returned"), (2, "active")]


def test_reopen_returns_a_completed_instance_to_an_earlier_stage_with_a_reason(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s8")
    assert wf.instance_summary(conn, instance).terminal_reached is True  # offered to the UI, nothing changed by itself
    satisfy_exit(session, instance, "s8")
    wf.complete_instance(session, instance)
    summary = wf.instance_summary(conn, instance)
    assert summary.status == "completed" and summary.ended_at and summary.terminal_reached
    assert [o.kind for o in summary.next_transitions] == ["reopen"]
    reopen = summary.next_transitions[0]
    assert reopen.requires_reason and reopen.ready
    with refuses("reason_required"):
        wf.transition(session, instance, reopen.id)
    wf.transition(session, instance, reopen.id, reason="נמצאה טעות בנתונים")
    summary = wf.instance_summary(conn, instance)
    assert (summary.status, summary.ended_at, summary.current_stage.stage_key) == ("active", None, "s7")
    assert visits(conn, instance, "s8") == [(1, "returned"), (2, "pending")]
    assert visits(conn, instance, "s7") == [(1, "superseded"), (2, "active")]
    assert event_kinds(conn, instance)[-1] == "reopen" and "complete" in event_kinds(conn, instance)


def event_kinds(conn, instance):
    return [r[0] for r in conn.execute("SELECT kind FROM transition_event WHERE instance_id = ? ORDER BY id", (instance,))]


def test_reopen_works_from_an_active_terminal_stage_too(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s8")
    wf.transition(session, instance, spec.tr("s8", "s7"), reason="עוד בדיקה")
    assert statuses(conn, instance)["s7"] == "active" and visits(conn, instance, "s8") == [(1, "returned"), (2, "pending")]


def test_reaching_the_terminal_stage_changes_nothing_about_the_item(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s8")
    probe = "SELECT state, actual_finish, progress_pct, progress_num, progress_den FROM task WHERE id = ?"
    before = tuple(conn.execute(probe, (task,)).fetchone())
    assert before[0] == "not_started" and before[1] is None
    assert wf.instance_summary(conn, instance).terminal_reached is True  # the UI may OFFER completion
    satisfy_exit(session, instance, "s8")
    wf.complete_instance(session, instance)
    assert tuple(conn.execute(probe, (task,)).fetchone()) == before  # neither the state, nor the finish date, nor progress
    assert wf.instance_summary(conn, instance).status == "completed"


def test_transitions_are_refused_unless_the_instance_is_active(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    fill(session, "task", task, spec)
    wf.hold_instance(session, instance)
    assert wf.available_transitions(conn, instance) == []
    with refuses("instance_bad_status"):
        wf.transition(session, instance, spec.tr("s1", "s2"))
    wf.resume_instance(session, instance)
    wf.cancel_instance(session, instance)
    with refuses("instance_bad_status"):
        wf.transition(session, instance, spec.tr("s1", "s2"))
    assert wf.available_transitions(conn, instance) == []


def test_two_instances_do_not_interfere(session, spec):
    conn = session.conn
    first, first_task = _begin(session, spec)
    second, second_task = _begin(session, spec)
    third, project = _begin(session, spec, "project")
    walk(session, spec, first, first_task, "s5")
    assert wf.instance_summary(conn, second).current_stage.stage_key == "s1"
    assert wf.instance_summary(conn, third).current_stage.stage_key == "s1"
    walk(session, spec, second, second_task, "s3")
    assert wf.instance_summary(conn, first).current_stage.stage_key == "s5"
    assert wf.instance_summary(conn, third).current_stage.stage_key == "s1"
    wf.cancel_instance(session, third)
    assert wf.instance_summary(conn, first).status == wf.instance_summary(conn, second).status == "active"
    # steps, gate decisions and deliverables belong to their own instance
    assert {s.task_id for s in steps_svc.list_steps(conn, second_task)} == {second_task}
    assert [d.status for d in wf.instance_summary(conn, first).deliverables if d.stage_key == "s2"] == ["accepted"]
    assert [d.status for d in wf.instance_summary(conn, second).deliverables if d.stage_key == "s2"] == ["accepted"]
    deliver(session, second, "נתונים גולמיים", "draft")
    deliver(session, first, "נתונים גולמיים", "accepted")
    assert [d.status for d in wf.instance_summary(conn, first).deliverables if d.stage_key == "s5"][0] == "accepted"
    assert [d.status for d in wf.instance_summary(conn, second).deliverables if d.stage_key == "s5"][0] == "draft"
    assert [d.status for d in wf.instance_summary(conn, third).deliverables if d.stage_key == "s5"][0] == "missing"


def test_the_same_actions_work_for_projects_and_tasks(session, spec):
    conn = session.conn
    for kind in ("task", "project"):
        instance, entity = _begin(session, spec, kind)
        walk(session, spec, instance, entity, "s7", kind=kind)
        wf.transition(session, instance, spec.tr("s7", "s5"), reason="שוב")
        walk_back = wf.instance_summary(conn, instance)
        assert walk_back.current_stage.stage_key == "s5" and walk_back.entity_kind == kind


def test_a_project_instance_keeps_the_stage_based_progress_cache_in_step(session, spec):
    conn = session.conn
    project = make_project(session, spec)
    store.update(session, "project", project, {"progress_basis": "stages"}, kind="project")
    instance = wf.start_instance(session, "project", project, definition_id=spec.definition_id)
    row = conn.execute("SELECT progress_pct, progress_num, progress_den FROM project WHERE id = ?", (project,)).fetchone()
    assert tuple(row) == (0.0, 0.0, 8.0)
    fill(session, "project", project, spec)
    wf.transition(session, instance, spec.tr("s1", "s2"))
    after = conn.execute("SELECT progress_pct FROM project WHERE id = ?", (project,)).fetchone()[0]
    assert after == pytest.approx(12.5)
    assert work_progress.check_caches(conn) == []
    wf.cancel_instance(session, instance)  # a cancelled instance no longer feeds the stage figure
    assert conn.execute("SELECT progress_pct FROM project WHERE id = ?", (project,)).fetchone()[0] is None
    assert work_progress.check_caches(conn) == []


def test_the_engine_is_generic_it_runs_a_plain_two_stage_process(session):
    definition_id, _version, _ids = build_simple(session, 2)
    instance = wf.start_instance(session, "task", make_task(session), definition_id=definition_id)
    only = wf.available_transitions(session.conn, instance)
    assert [(o.kind, o.unmet, o.can_override, o.requires_reason) for o in only] == [("advance", (), False, False)]
    wf.transition(session, instance, only[0].id)
    wf.complete_instance(session, instance)
    assert wf.instance_summary(session.conn, instance).status == "completed"


def test_template_steps_are_appended_after_the_steps_the_user_already_has(session, spec):
    conn = session.conn
    task = make_task(session, spec)
    mine = [steps_svc.add_step(session, task, "צעד שלי", weight=3.0), steps_svc.add_step(session, task, "צעד נוסף")]
    before = [(s.id, s.name, s.weight, s.position, s.stage_key) for s in steps_svc.list_steps(conn, task)]
    wf.start_instance(session, "task", task, definition_id=spec.definition_id)
    after = steps_svc.list_steps(conn, task)
    assert [(s.id, s.name, s.weight, s.position, s.stage_key) for s in after[:2]] == before
    assert [s.id for s in after[:2]] == mine and [s.stage_key for s in after[:2]] == [None, None]
    assert [s.position for s in after] == list(range(1, len(after) + 1))
    assert [s.stage_key for s in after[2:]] == ["s1", "s1", "s4", "s5", "s5", "s6", "s6"]
    assert work_progress.check_caches(conn) == []


def test_a_change_in_the_progress_figure_leaves_a_labelled_history_row(session, spec):
    conn = session.conn

    def notes(kind: str, entity: int) -> list[str | None]:
        return [r[0] for r in conn.execute(
            "SELECT note FROM progress_history WHERE entity_kind = ? AND entity_id = ? ORDER BY id", (kind, entity))]

    task = make_task(session, spec)
    wf.start_instance(session, "task", task, definition_id=spec.definition_id)
    assert notes("task", task) == ["wfrt_steps"]  # the new open steps changed the figure, once
    for note in ("wfrt_steps", "wfrt_stage"):  # the labels exist in the catalog
        assert has_key(f"history.note.{note}")

    project = make_project(session, spec)
    store.update(session, "project", project, {"progress_basis": "stages"}, kind="project")
    instance = wf.start_instance(session, "project", project, definition_id=spec.definition_id)
    before = notes("project", project)
    fill(session, "project", project, spec)
    wf.transition(session, instance, spec.tr("s1", "s2"))
    assert notes("project", project) == [*before, "wfrt_stage"]


# ================================================================================================ the built-in process


def _value_for(conn: sqlite3.Connection, field_id: int, person: int) -> object:
    data_type, key = conn.execute("SELECT data_type, key FROM field_definition WHERE id = ?", (field_id,)).fetchone()
    if data_type == "date":
        return "2026-03-02"
    if data_type == "person":
        return person
    if data_type == "choice":
        return conn.execute("SELECT key FROM field_choice WHERE field_id = ? ORDER BY position LIMIT 1",
                            (field_id,)).fetchone()[0]
    assert data_type in ("text", "longtext"), f"{key}: {data_type}"
    return f"ערך {key}"


def _satisfy_generically(session, instance: int, task: int, unmet_items, person: int) -> None:
    """Do what the engine says is missing, whatever the definition is (the built-in one is not the shared test one)."""
    conn = session.conn
    for item in sorted(unmet_items, key=lambda u: u.kind == "deliverable"):
        if item.kind == "required_field":
            wt.set_values(session, "task", task, {item.ref: _value_for(conn, item.ref, person)})
        elif item.kind == "steps_open":
            finish_steps(session, task, item.stage_key)
        elif item.kind == "deliverable":
            name = conn.execute("SELECT name FROM deliverable_def WHERE id = ?", (item.ref,)).fetchone()[0]
            deliver(session, instance, name)
        elif item.kind == "gate" and item.gate_kind != "deliverable":
            wf.decide_gate(session, instance, item.ref, "approved" if item.gate_kind == "approval" else "satisfied")


def test_the_built_in_experiment_workflow_runs_from_the_first_stage_to_completion(session):
    conn = session.conn
    work_type = conn.execute("SELECT id FROM work_type WHERE is_builtin = 1 AND name = ?",
                             ("ניהול ניסויים",)).fetchone()[0]
    task = make_task(session, work_type_id=work_type)
    person = make_person(session)
    state_before = tuple(conn.execute("SELECT state, completed_at FROM task WHERE id = ?", (task,)).fetchone())
    instance = wf.start_instance(session, "task", task)  # the work type's default workflow, nothing else given
    summary = wf.instance_summary(conn, instance)
    assert summary.definition_name == "ניהול ניסויים" and len(summary.stages) == 8
    assert steps_svc.list_steps(conn, task)  # the template steps became task steps

    visited = [summary.current_stage.stage_key]
    for _ in summary.stages:  # a bound: a loop in the engine fails here rather than hanging
        forward = [o for o in wf.available_transitions(conn, instance) if o.kind == "advance"]
        if not forward:
            break
        _satisfy_generically(session, instance, task, forward[0].unmet, person)
        wf.transition(session, instance, forward[0].id)
        visited.append(wf.instance_summary(conn, instance).current_stage.stage_key)
    final = wf.instance_summary(conn, instance)
    assert visited == [s.stage_key for s in final.stages] and final.terminal_reached

    for _attempt in range(4):  # the terminal stage may still ask for its own deliverables and gates
        try:
            wf.complete_instance(session, instance, reason="הניסוי הסתיים")
            break
        except PrerequisitesUnmet as exc:
            _satisfy_generically(session, instance, task, exc.unmet, person)
    done = wf.instance_summary(conn, instance)
    assert done.status == "completed" and all(s.status == "completed" for s in done.stages)
    moves = [e.subkind for e in wf.list_events(conn, instance) if e.subkind in ("start", "advance", "complete")]
    assert moves == ["start", *["advance"] * 7, "complete"]
    assert work_progress.check_caches(conn) == []
    assert tuple(conn.execute("SELECT state, completed_at FROM task WHERE id = ?", (task,)).fetchone()) == state_before
