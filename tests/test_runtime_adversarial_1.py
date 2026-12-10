"""Adversarial review of the workflow runtime, lens 1: correctness against the spec and the brief.

Written by an independent reviewer. Tests marked DEFECT assert the behaviour the spec / the codebase conventions
demand and FAIL against the current implementation; the others pin boundaries that hold today (kept as guards).
Everything goes through the public API (``researchmanager.core.workflow``) on synthetic workspaces.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta

import pytest
from helpers_runtime import (
    begin,
    build_linear8,
    decide,
    deliver,
    deliverable_id,
    fill_missing,
    finish_steps,
    gate_in,
    make_person,
    make_project,
    make_task,
    publish_next,
    satisfy_exit,
    stage_in,
    statuses,
    transition_in,
    version_of,
    walk,
)

from researchmanager.core import people, progress, store, tasks, work_progress
from researchmanager.core import steps as steps_svc
from researchmanager.core import workflow as wf
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_migration as wm
from researchmanager.core import workflow_runtime_preview as pv
from researchmanager.core.workflow_defs_model import StageInfo
from researchmanager.core.workflow_runtime_model import PrerequisitesUnmet
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError


@pytest.fixture
def spec(session):
    return build_linear8(session)


def _stage_progress_project(session, spec, *, walk_to: str, skip_optional: bool = False) -> tuple[int, int]:
    """A project whose headline progress is stage-based, walked to ``walk_to``: (instance, project)."""
    project = make_project(session, spec)
    store.update(session, "project", project, {"progress_basis": "stages"}, kind="project")
    instance = wf.start_instance(session, "project", project, definition_id=spec.definition_id)
    walk(session, spec, instance, project, walk_to, kind="project", skip_optional=skip_optional)
    return instance, project


def _cached_stage_percent(conn: sqlite3.Connection, project: int) -> float | None:
    """What the dashboards show: the project's cached progress figure (and it must be what a fresh read computes)."""
    cached = conn.execute("SELECT progress_pct FROM project WHERE id = ?", (project,)).fetchone()[0]
    fresh = work_progress.project_progress(conn, project).stage
    assert fresh is not None
    assert (cached is None and fresh.percent is None) or cached == pytest.approx(fresh.percent)
    return cached


# ================================================================================================ DEFECT: progress parity


def test_defect_migration_preview_progress_is_what_the_project_shows_after_retiring_a_completed_stage(session, spec):
    """The plan promises a stage-based progress of ``plan.progress.new_percent``; after apply the project's own cache
    must show exactly that (the preview is the contract of the migration)."""
    conn = session.conn
    instance, project = _stage_progress_project(session, spec, walk_to="s6")

    def edit(draft: int) -> None:
        wd.remove_transition(session, transition_in(conn, draft, "s3", "s5", "skip"))
        wd.remove_stage(session, stage_in(conn, draft, "s4"))
        wd.add_transition(session, stage_in(conn, draft, "s3"), stage_in(conn, draft, "s5"), "advance")

    v2 = publish_next(session, spec, edit)
    plan = wm.plan_migration(conn, instance, v2)
    assert plan.blocking == ()
    wm.apply_migration(session, instance, plan, reason="בלי כיול")
    assert _cached_stage_percent(conn, project) == pytest.approx(plan.progress.new_percent)


def test_defect_migration_preview_progress_is_what_the_project_shows_when_a_skipped_stage_becomes_required(
    session, spec
):
    conn = session.conn
    instance, project = _stage_progress_project(session, spec, walk_to="s6", skip_optional=True)
    assert statuses(conn, instance)["s4"] == "skipped"

    def edit(draft: int) -> None:
        wd.remove_transition(session, transition_in(conn, draft, "s3", "s5", "skip"))
        wd.update_stage(session, stage_in(conn, draft, "s4"), is_optional=False)

    v2 = publish_next(session, spec, edit)
    plan = wm.plan_migration(conn, instance, v2)
    assert plan.blocking == ()
    wm.apply_migration(session, instance, plan, reason="הכיול הפך לחובה")
    assert _cached_stage_percent(conn, project) == pytest.approx(plan.progress.new_percent)


def test_defect_the_stage_progress_inputs_of_a_cancelled_instance_are_empty_like_the_progress_cache_loader(
    session, spec
):
    """``work_progress`` documents that a cancelled instance has no stage figure; the runtime's own inputs must agree
    (otherwise ``progress.stage_progress(stage_progress_inputs)`` shows a percentage the cache calls N/A)."""
    conn = session.conn
    instance, project = _stage_progress_project(session, spec, walk_to="s3")
    wf.cancel_instance(session, instance, reason="הפרויקט הופסק")
    assert work_progress.load_stage_inputs(conn, project) == []
    assert wf.stage_progress_inputs(conn, instance) == []


def test_defect_time_in_stage_of_a_cancelled_instance_agrees_with_the_summary(session, spec):
    """Two public reads of the same fact must not disagree: the summary says there is no time in stage for a
    cancelled instance, ``time_in_stage`` keeps counting for ever."""
    conn = session.conn
    instance, _task = begin(session, spec)
    wf.cancel_instance(session, instance, reason="בוטל")
    far = "2099-01-01T00:00:00Z"
    assert wf.time_in_stage(conn, instance, as_of=far) == wf.instance_summary(conn, instance, as_of=far).time_in_stage


# ================================================================================================ DEFECT: text hygiene


def _at_plan_approval(session, spec):
    """An instance standing in s2 (the approval gate there allows an override): (instance, task, gate id)."""
    conn = session.conn
    instance, task = begin(session, spec)
    fill_missing(session, "task", task, spec)
    wf.transition(session, instance, transition_in(conn, version_of(conn, instance), "s1", "s2"))
    return instance, task, gate_in(conn, version_of(conn, instance), "אישור תכנון")


@pytest.mark.parametrize("bad", ["\x00", "\x00סיבה", "\x00 "])
def test_defect_a_nul_in_an_override_reason_is_a_validation_error_not_a_raw_integrity_error(session, spec, bad):
    """CHECK (length(trim(override_reason)) > 0) cannot see past a NUL: the service must refuse the text itself
    (the contract: no raw ``sqlite3.IntegrityError`` escapes a service function)."""
    instance, _task, gate = _at_plan_approval(session, spec)
    with pytest.raises(ValidationError):
        wf.decide_gate(session, instance, gate, "overridden", reason=bad)


@pytest.mark.parametrize("bad", ["\x00", "\x00סיבה"])
def test_defect_a_nul_in_a_transition_override_reason_is_a_validation_error(session, spec, bad):
    instance, task, gate = _at_plan_approval(session, spec)
    conn = session.conn
    next_move = transition_in(conn, version_of(conn, instance), "s2", "s3")
    deliver(session, instance, "מסמך תכנון")
    with pytest.raises(ValidationError):
        wf.transition(session, instance, next_move, override_reason=bad, override_gate_ids=[gate])


@pytest.mark.parametrize("bad", ["‏", "​", "ְ", "⠀", " ‏​ "])
def test_defect_a_reason_made_only_of_invisible_characters_is_not_an_override_reason(session, spec, bad):
    """The definitions layer treats a name of invisible characters as empty (``workflow_defs_text.is_blank``); the
    mandatory override reason must not be satisfiable by a right-to-left mark."""
    instance, _task, gate = _at_plan_approval(session, spec)
    with pytest.raises(ValidationError) as info:
        wf.decide_gate(session, instance, gate, "overridden", reason=bad)
    assert info.value.code == "override_reason_required"
    conn = session.conn
    assert conn.execute("SELECT COUNT(*) FROM gate_decision WHERE decision = 'overridden'").fetchone()[0] == 0


@pytest.mark.parametrize("bad", ["‏", "​"])
def test_defect_a_definition_that_requires_a_reason_is_not_satisfied_by_invisible_characters(session, spec, bad):
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s5")
    branch = transition_in(conn, version_of(conn, instance), "s5", "s8", "branch")
    decide(session, instance, "מוכנות לסגירה", "satisfied")
    deliver(session, instance, "נתונים גולמיים")
    finish_steps(session, task, "s5")
    with pytest.raises(ValidationError) as info:
        wf.transition(session, instance, branch, reason=bad)
    assert info.value.code == "reason_required"


# ================================================================================================ DEFECT: archived references


def test_defect_a_workflow_move_on_an_archived_task_is_refused_and_leaves_its_steps_alone(session, spec):
    """Archived tasks are read-only (``steps`` service: ``item_archived``). The engine rewrites steps itself (an
    optional stage that is skipped makes its steps not applicable), so it must refuse too."""
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s3")
    for step in steps_svc.list_steps(conn, task):
        if step.stage_key == "s3":
            steps_svc.set_step_state(session, step.id, "done")
    decide(session, instance, "מוכנות הציוד", "satisfied")
    before = [(s.id, s.state) for s in steps_svc.list_steps(conn, task)]
    tasks.archive_task(session, task)
    skip = transition_in(conn, version_of(conn, instance), "s3", "s5", "skip")
    with pytest.raises(ValidationError):
        wf.transition(session, instance, skip)
    assert [(s.id, s.state) for s in steps_svc.list_steps(conn, task)] == before
    assert statuses(conn, instance)["s3"] == "active"


def test_defect_the_current_deliverable_owner_may_be_resubmitted_after_that_person_was_archived(session, spec):
    """Everywhere else keeping the CURRENT person is always fine (``work_common.set_single``); an edit form that
    sends the whole row back must not fail because the owner has since been archived."""
    conn = session.conn
    instance, _task = begin(session, spec)
    owner = make_person(session)
    item = deliverable_id(conn, instance, "מסמך תכנון")
    wf.set_deliverable_state(session, item, "draft", owner_person_id=owner)
    people.archive_person(session, owner)
    wf.set_deliverable_state(session, item, "submitted", owner_person_id=owner, version_label="v2")
    row = conn.execute("SELECT status, owner_person_id, version_label FROM deliverable_instance WHERE id = ?", (item,))
    assert tuple(row.fetchone()) == ("submitted", owner, "v2")


# ================================================================================================ DEFECT: the task is modified


def _task_updated_at(conn: sqlite3.Connection, task: int) -> str:
    return conn.execute("SELECT updated_at FROM task WHERE id = ?", (task,)).fetchone()[0]


def test_defect_creating_the_template_steps_of_a_task_moves_its_updated_at(session, spec):
    """``steps.add_step`` touches the task whenever a step is added (the task IS modified); the engine adds a dozen
    steps and leaves ``task.updated_at`` where it was (recently-changed lists, sync and conflict checks read it)."""
    conn = session.conn
    task = make_task(session, spec)
    before = _task_updated_at(conn, task)
    wf.start_instance(session, "task", task, definition_id=spec.definition_id)
    assert steps_svc.list_steps(conn, task), "the shared process has step templates"
    assert _task_updated_at(conn, task) > before


def test_defect_skipping_a_stage_that_makes_task_steps_not_applicable_moves_its_updated_at(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s3")
    decide(session, instance, "מוכנות הציוד", "satisfied")
    before = _task_updated_at(conn, task)
    wf.transition(session, instance, transition_in(conn, version_of(conn, instance), "s3", "s5", "skip"))
    assert [s.state for s in steps_svc.list_steps(conn, task) if s.stage_key == "s4"] == ["na"]
    assert _task_updated_at(conn, task) > before


def test_defect_a_partly_done_step_made_not_applicable_by_a_skip_stores_no_partial_credit(session, spec):
    """``steps.set_step_state(..., "na")`` always stores fraction 0 (``_check_fraction``); the engine's own N/A marking
    leaves the 0.5 of a partly done step on a step that is no longer applicable."""
    conn = session.conn
    instance, task = begin(session, spec)
    store.update(session, "task", task, {"progress_mode": "weighted_steps"}, kind="task")
    walk(session, spec, instance, task, "s3")
    calibration = next(s for s in steps_svc.list_steps(conn, task) if s.stage_key == "s4")
    steps_svc.set_step_state(session, calibration.id, "open", fraction=0.5)
    decide(session, instance, "מוכנות הציוד", "satisfied")
    wf.transition(session, instance, transition_in(conn, version_of(conn, instance), "s3", "s5", "skip"))
    row = conn.execute("SELECT state, fraction FROM step WHERE id = ?", (calibration.id,)).fetchone()
    assert tuple(row) == ("na", 0.0)


# ================================================================================================ DEFECT: preview vs start


def test_defect_the_new_item_preview_lists_an_archived_definition_among_the_reasons_start_would_refuse(session, spec):
    """``NewInstancePreview.blocking`` is documented as "why ``start_instance`` would refuse this version". Starting
    on an archived definition is refused (``definition_archived``), so the preview must not look clean."""
    conn = session.conn
    other = make_task(session, spec)
    wd.archive_definition(session, spec.definition_id)
    with pytest.raises(ValidationError) as info:
        wf.start_instance(session, "task", other, spec.version_id)
    assert info.value.code == "definition_archived"
    preview = wf.preview_new_instance(conn, "task", spec.version_id)
    assert preview.blocking != (), "the preview shows nothing wrong, yet start_instance refuses this very version"


# ================================================================================================ guards that hold today


def _naive_stage(days: int | None, basis: str) -> StageInfo:
    return StageInfo(
        id=1, uid="u", version_id=1, stage_key="aa", name="x", description=None, position=0, is_optional=False,
        is_initial=False, is_terminal=False, duration_days=days, duration_basis=basis, owner_label=None,
        reviewer_label=None, entry_criteria=None, exit_criteria=None, require_steps_done=False, color=None,
    )


def _naive_workdays(cursor: date, days: int, weekend: frozenset[int]) -> tuple[date, date, date]:
    start = cursor
    while start.weekday() in weekend:
        start += timedelta(days=1)
    if days == 0:
        return start, start, start
    due, left = start, days - 1
    while left:
        due += timedelta(days=1)
        if due.weekday() not in weekend:
            left -= 1
    return start, due, due + timedelta(days=1)


def test_workday_dates_agree_with_a_day_by_day_walk_for_any_working_week():
    rng = random.Random(5)
    for _ in range(300):
        weekend = frozenset(rng.sample(range(7), rng.choice([0, 1, 2, 2, 3, 6])))
        start = date(2026, 1, 1) + timedelta(days=rng.randrange(800))
        durations = [rng.choice([0, 1, 2, 3, 5, 6, 7, 10, 23]) for _ in range(rng.choice([1, 2, 4]))]
        produced = pv.plan_dates(tuple(_naive_stage(d, "workdays") for d in durations), start.isoformat(), weekend)
        cursor = start
        for days, (planned_start, planned_due, _note) in zip(durations, produced, strict=True):
            first, last, cursor = _naive_workdays(cursor, days, weekend)
            assert (planned_start, planned_due) == (first.isoformat(), last.isoformat()), (weekend, start, durations)


def test_hebrew_reasons_round_trip_exactly_through_events_and_the_override_record(session, spec):
    """Niqqud, final letters, quotes (gershayim) and direction marks are stored byte for byte and read back."""
    conn = session.conn
    instance, _task, gate = _at_plan_approval(session, spec)
    reason = "אִישּׁוּר חָרִיג ‏בְּדִיקָה‏ — דו״ח סופי ך ם ן ף ץ"
    wf.decide_gate(session, instance, gate, "overridden", reason=reason)
    stored = conn.execute("SELECT override_reason FROM gate_decision WHERE decision = 'overridden'").fetchone()[0]
    assert stored == reason.strip()
    event = next(e for e in wf.list_events(conn, instance) if e.subkind == "overridden")
    assert event.reason == reason.strip() and reason.strip() in (event.detail() or "")


def test_a_gate_decision_carries_across_two_versions_at_once_by_lineage(session, spec):
    """Migrating v1 -> v3 directly (v2 was never adopted) still recognises the same gate."""
    conn = session.conn
    instance, _task, gate = _at_plan_approval(session, spec)
    wf.decide_gate(session, instance, gate, "approved", comment="מאושר")
    publish_next(session, spec, lambda draft: wd.update_stage(session, stage_in(conn, draft, "s6"), name="ניתוח א"))
    v3 = publish_next(session, spec, lambda draft: wd.update_stage(session, stage_in(conn, draft, "s7"), name="אימות ב"))
    plan = wm.plan_migration(conn, instance, v3)
    assert plan.blocking == () and plan.from_version_no == 1 and plan.to_version_no == 3
    wm.apply_migration(session, instance, plan, reason="דילוג על גרסה 2")
    stage = next(s for s in wf.instance_summary(conn, instance).stages if s.stage_key == "s2")
    assert [(g.name, g.state, g.met) for g in stage.gates] == [("אישור תכנון", "approved", True)]


def test_ids_that_are_not_ids_are_refused_not_crashed(session, spec):
    instance, _task = begin(session, spec)
    conn = session.conn
    for bad in (True, 0, -1, 10**30, "1", None, 1.0):
        for call in (
            lambda b=bad: wf.instance_summary(conn, b),
            lambda b=bad: wf.available_transitions(conn, b),
            lambda b=bad: wf.list_events(conn, b),
            lambda b=bad: wf.time_in_stage(conn, b),
            lambda b=bad: wf.stage_progress_inputs(conn, b),
            lambda b=bad: wf.transition(session, instance, b),
            lambda b=bad: wf.decide_gate(session, instance, b, "approved"),
            lambda b=bad: wf.set_deliverable_state(session, b, "draft"),
            lambda b=bad: wf.preview_new_instance(conn, "task", b),
            lambda b=bad: wm.plan_migration(conn, instance, b),
        ):
            with pytest.raises(ValidationError):
                call()


def test_completing_reopening_and_completing_again_keeps_one_consistent_history(session, spec):
    conn = session.conn
    instance, task = begin(session, spec)
    walk(session, spec, instance, task, "s8")
    satisfy_exit(session, instance, "s8")
    wf.complete_instance(session, instance, reason="סיום")
    done = wf.instance_summary(conn, instance)
    assert (done.status, done.terminal_reached, done.current_stage.stage_key) == ("completed", True, "s8")
    assert done.ended_at is not None and [o.kind for o in done.next_transitions] == ["reopen"]
    wf.transition(session, instance, transition_in(conn, version_of(conn, instance), "s8", "s7", "reopen"), reason="תיקון")
    reopened = wf.instance_summary(conn, instance)
    assert (reopened.status, reopened.ended_at, reopened.terminal_reached) == ("active", None, False)
    decide(session, instance, "אישור אימות")
    decide(session, instance, "מוכנות לסגירה", "satisfied")
    wf.transition(session, instance, transition_in(conn, version_of(conn, instance), "s7", "s8", "advance"))
    satisfy_exit(session, instance, "s8")
    wf.complete_instance(session, instance)
    final = wf.instance_summary(conn, instance)
    assert final.status == "completed" and final.ended_at is not None
    assert [(v.visit_no, v.status) for v in final.current_stage.visits] == [(1, "returned"), (2, "completed")]
    assert progress.stage_progress(wf.stage_progress_inputs(conn, instance)).percent == 100.0
    assert work_progress.check_caches(conn) == []


@pytest.mark.parametrize("kind", ["task", "project"])
@pytest.mark.parametrize("seed", [11, 12])
def test_what_the_options_promise_is_exactly_what_the_transition_does(session, spec, kind, seed):
    """``available_transitions`` and ``transition`` share one rule: an option with unmet prerequisites (or a refusal)
    is refused with exactly those, every other option succeeds. Each try is rolled back."""
    rng = random.Random(seed)
    conn = session.conn
    instance, entity = begin(session, spec, kind)
    for _ in range(25):
        for option in wf.available_transitions(conn, instance):
            outcome: dict[str, object] = {}
            with pytest.raises(_Rollback), tx(conn):
                try:
                    wf.transition(session, instance, option.id, reason="סיבה")
                    outcome["result"] = "ok"
                except ValidationError as exc:
                    outcome["result"] = exc
                raise _Rollback
            result = outcome["result"]
            if option.refusal:
                assert isinstance(result, ValidationError) and result.code == option.refusal
            elif option.unmet:
                assert isinstance(result, PrerequisitesUnmet) and set(result.unmet) == set(option.unmet)
            else:
                assert result == "ok", (option.transition, result)
        options = wf.available_transitions(conn, instance)
        if not options:
            break
        chosen = rng.choice(options)
        for _attempt in range(5):
            try:
                wf.transition(session, instance, chosen.id, reason="סיבה", reopen_steps=rng.random() < 0.5)
                break
            except PrerequisitesUnmet as exc:
                _satisfy(session, spec, instance, kind, entity, exc.unmet)
            except ValidationError:
                break


class _Rollback(Exception):
    """Raised inside ``tx`` to undo a try-out."""


# ================================================================================================ randomized invariants


def _satisfy(session, spec, instance, kind, entity, unmet) -> None:
    """Do whatever a list of unmet prerequisites asks (generic: reads only the ``Unmet`` objects)."""
    conn = session.conn
    for item in unmet:
        if item.kind == "required_field":
            fill_missing(session, kind, entity, spec)
        elif item.kind == "steps_open" and kind == "task":
            finish_steps(session, entity, item.stage_key)
        elif item.kind == "gate" and item.gate_kind != "deliverable":
            wf.decide_gate(session, instance, item.ref, "approved")
        else:
            rows = conn.execute(
                "SELECT di.id FROM deliverable_instance di JOIN stage_instance si ON si.id = di.stage_instance_id "
                "JOIN deliverable_def dd ON dd.id = di.deliverable_def_id "
                "WHERE si.instance_id = ? AND si.stage_key = ? AND dd.required = 1 AND di.status NOT IN ('accepted','na') "
                "ORDER BY si.visit_no DESC",
                (instance, item.stage_key),
            ).fetchall()
            for row in rows[:1] if item.kind == "deliverable" else rows:
                wf.set_deliverable_state(session, row[0], "accepted")


def _check_invariants(session, instance: int) -> None:
    conn = session.conn
    status = conn.execute("SELECT status FROM workflow_instance WHERE id = ?", (instance,)).fetchone()[0]
    rows = conn.execute(
        "SELECT stage_key, visit_no, status FROM stage_instance WHERE instance_id = ? ORDER BY stage_key, visit_no",
        (instance,),
    ).fetchall()
    by_key: dict[str, list[tuple[int, str]]] = {}
    for key, no, state in rows:
        by_key.setdefault(key, []).append((no, state))
    active = [(k, v) for k, vs in by_key.items() for v in vs if v[1] == "active"]
    assert len(active) == (1 if status == "active" else 0 if status == "completed" else len(active))
    assert len(active) <= 1
    for key, visits in by_key.items():
        assert [no for no, _ in visits] == list(range(1, len(visits) + 1)), (key, visits)
        assert sum(1 for _, state in visits if state in ("pending", "active")) <= 1, (key, visits)
        assert visits[-1][1] != "returned", (key, visits)
    assert work_progress.check_caches(conn) == []
    wf.instance_summary(conn, instance)
    wf.list_events(conn, instance)
    wf.time_in_stage(conn, instance)


@pytest.mark.parametrize("kind", ["task", "project"])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_random_walks_keep_the_visit_structure_and_the_caches_consistent(session, spec, kind, seed):
    """Any legal sequence of moves, decisions, holds, completions and deliverable edits keeps: at most one active visit,
    contiguous visit numbers, one live visit per stage, no latest visit left ``returned``, clean progress caches."""
    rng = random.Random(seed * 31 + len(kind))
    conn = session.conn
    instance, entity = begin(session, spec, kind)
    if kind == "project":
        store.update(session, "project", entity, {"progress_basis": "stages"}, kind="project")
        work_progress.refresh_project_chain(session, entity)
    for _ in range(45):
        action = rng.choice(["move"] * 6 + ["hold", "resume", "gate", "deliverable", "complete"])
        try:
            if action == "move":
                options = wf.available_transitions(conn, instance)
                if not options:
                    continue
                chosen = rng.choice(options)
                reason = "סיבה" if (chosen.requires_reason or chosen.kind == "reopen") else None
                for _attempt in range(5):
                    try:
                        wf.transition(session, instance, chosen.id, reason=reason, reopen_steps=rng.random() < 0.5)
                        break
                    except PrerequisitesUnmet as exc:
                        _satisfy(session, spec, instance, kind, entity, exc.unmet)
            elif action == "hold":
                wf.hold_instance(session, instance)
            elif action == "resume":
                wf.resume_instance(session, instance)
            elif action == "complete":
                for _attempt in range(4):
                    try:
                        wf.complete_instance(session, instance)
                        break
                    except PrerequisitesUnmet as exc:
                        _satisfy(session, spec, instance, kind, entity, exc.unmet)
            elif action == "gate":
                gates = [g for s in wf.instance_summary(conn, instance).stages for g in s.gates if g.kind != "deliverable"]
                if gates:
                    wf.decide_gate(
                        session, instance, rng.choice(gates).gate_id, rng.choice(["approved", "rejected", "revoked"])
                    )
            else:
                rows = conn.execute(
                    "SELECT di.id FROM deliverable_instance di JOIN stage_instance si ON si.id = di.stage_instance_id "
                    "WHERE si.instance_id = ?",
                    (instance,),
                ).fetchall()
                if rows:
                    wf.set_deliverable_state(
                        session, rng.choice(rows)[0], rng.choice(["missing", "draft", "submitted", "accepted", "na"])
                    )
        except ValidationError:
            pass  # a legal refusal (wrong status, closed visit ...) is fine; a crash or a broken invariant is not
        _check_invariants(session, instance)
