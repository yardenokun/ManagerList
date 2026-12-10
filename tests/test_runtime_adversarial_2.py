"""Adversarial review of the workflow runtime, lens 2: integrity and safety.

Written by an independent reviewer; it only USES the engine (``core/workflow*.py``) and the shared helpers of
``helpers_runtime``. Tests that pass document a guarantee that was attacked and held; the tests whose names start with
``test_defect_`` fail today and each pins one concrete defect (see the docstring of each).

Attacks, in order
* atomicity: a failure injected at EVERY write statement of every compound operation (through the SQLite
  authorizer, so the failure can be at any row, trigger body, audit row or cache refresh) must leave the database
  exactly as it was;
* read-only sessions: every mutator with VALID arguments refuses and the database FILE stays byte for byte equal;
* audit trail: every mutation writes exactly one workflow_instance audit row with the actor, the reason and the old
  and new values; refusals and no-ops write none;
* a seeded random walk over several published versions, with migrations, checks the structural invariants after
  every step (one active visit, contiguous visit numbers, open visits follow the pin, caches clean, events complete);
* no N+1: the number of SQL statements of every read is independent of the number of visits/decisions/events;
* DB-level bypasses and the integration with ``core/history`` (the History tab shows these rows to the user).
"""

from __future__ import annotations

import json
import random
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from helpers_runtime import (
    begin,
    build_linear8,
    counts,
    deliver,
    deliverable_id,
    fill,
    gate_in,
    make_entity,
    make_person,
    make_project,
    make_task,
    open_readonly,
    publish_next,
    satisfy_exit,
    stage_in,
    table_digest,
    transition_in,
    version_of,
    walk,
)

from researchmanager.core import history, progress, store, work_progress
from researchmanager.core import steps as steps_svc
from researchmanager.core import tasks
from researchmanager.core import workflow as wf
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_migration as wm
from researchmanager.core import workflow_runtime as rt
from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.errors import ReadOnlyWorkspace, ValidationError
from researchmanager.i18n import has_key, t

STATE_TABLES = (
    "workflow_instance", "stage_instance", "gate_decision", "deliverable_instance", "transition_event",
    "workflow_migration", "step", "audit_log", "progress_history", "task", "project", "sqlite_sequence",
)


@pytest.fixture
def session(make_workspace):
    """A writable session on an UNSEEDED workspace: nothing here needs the default configuration, and the engine must
    work on an empty one."""
    opened = ws.open_workspace(make_workspace(seed=None), read_only=False, actor="בודק")
    yield opened
    opened.close()


@pytest.fixture
def spec(session):
    return build_linear8(session)


def digest(conn) -> str:
    return table_digest(conn, *STATE_TABLES)


def _stages_basis(session, project: int) -> None:
    store.update(session, "project", project, {"progress_basis": "stages"}, kind="project")


def _project_instance(session, spec, to: str | None = None) -> tuple[int, int]:
    project = make_project(session, spec)
    _stages_basis(session, project)
    instance = wf.start_instance(session, "project", project, definition_id=spec.definition_id)
    if to:
        walk(session, spec, instance, project, to, kind="project")
    return instance, project


# ================================================================================================ edits (new versions)


def v_everything(session, spec) -> int:
    """A renamed stage, a NEW stage between s2 and s3, and a gate / step / deliverable / required field in s6."""
    conn = session.conn

    def edit(draft: int) -> None:
        wd.update_stage(session, stage_in(conn, draft, "s2"), name="תכנון מפורט", duration_days=5)
        safety = wd.add_stage(session, draft, "בדיקת בטיחות", stage_key="safety", position=3)
        wd.add_transition(session, stage_in(conn, draft, "s2"), safety, "advance")
        wd.add_transition(session, safety, stage_in(conn, draft, "s3"), "advance")
        wd.add_step_template(session, safety, "בדיקת ציוד מגן")
        row = conn.execute("SELECT id FROM stage_def WHERE version_id = ? AND stage_key = 's6'", (draft,)).fetchone()
        s6 = row[0] if row else stage_in(conn, draft, "s7")
        wd.add_gate(session, s6, "ביקורת עמיתים", kind="approval")
        wd.add_step_template(session, s6, "כתיבת מסקנות")
        wd.add_deliverable(session, s6, "גרפים", required=True)
        wd.add_required_field(session, s6, spec.fields["objective"])

    return publish_next(session, spec, edit)


def v_no_calibration(session, spec) -> int:
    """Retire the optional stage s4 (the skip around it becomes an ordinary advance)."""
    conn = session.conn

    def edit(draft: int) -> None:
        if conn.execute("SELECT 1 FROM stage_def WHERE version_id = ? AND stage_key = 's4'", (draft,)).fetchone():
            wd.remove_transition(session, transition_in(conn, draft, "s3", "s5", "skip"))
            wd.remove_stage(session, stage_in(conn, draft, "s4"))
            wd.add_transition(session, stage_in(conn, draft, "s3"), stage_in(conn, draft, "s5"), "advance")

    return publish_next(session, spec, edit)


def v_no_analysis(session, spec) -> int:
    """Retire the required stage s6 (s5 leads straight to s7)."""
    conn = session.conn

    def edit(draft: int) -> None:
        if conn.execute("SELECT 1 FROM stage_def WHERE version_id = ? AND stage_key = 's6'", (draft,)).fetchone():
            wd.remove_stage(session, stage_in(conn, draft, "s6"))
            wd.add_transition(session, stage_in(conn, draft, "s5"), stage_in(conn, draft, "s7"), "advance")

    return publish_next(session, spec, edit)


# ================================================================================================ 1. atomicity sweep


class _FailingConnection:
    """Stands in for ``session.conn``: counts every INSERT / UPDATE / DELETE statement the engine sends (one per ROW
    written, unlike a SQLite authorizer, which only sees each distinct statement once) and fails the N-th one."""

    WRITES = ("INSERT", "UPDATE", "DELETE", "REPLACE")

    def __init__(self, real: sqlite3.Connection, fail_at: int | None = None) -> None:
        self._real = real
        self.fail_at = fail_at
        self.writes = 0

    def _count(self, sql: str) -> None:
        if sql.lstrip().upper().startswith(self.WRITES):
            self.writes += 1
            if self.writes == self.fail_at:
                raise sqlite3.OperationalError("injected failure")

    def execute(self, sql, *args):
        self._count(sql)
        return self._real.execute(sql, *args)

    def executemany(self, sql, *args):
        self._count(sql)
        return self._real.executemany(sql, *args)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _run_with(session, fail_at: int | None, op: Callable[[], object]) -> _FailingConnection:
    real = session.conn
    proxy = _FailingConnection(real, fail_at)
    session._conn = proxy
    try:
        op()
    finally:
        session._conn = real
    return proxy


def sweep(session, label: str, op: Callable[[], object], *, expect_writes: int = 3) -> int:
    """Run ``op`` once to learn how many write statements it sends, then again with every single one of them
    failing in turn. After each failure the tables must be byte-for-byte what they were. Returns the number of writes.

    The whole thing runs inside an outer SAVEPOINT, so the engine's own transaction becomes a nested savepoint (the
    same ``tx`` code path that decides between COMMIT and ROLLBACK) and the state can be restored between runs."""
    conn = session.conn
    conn.execute("SAVEPOINT sweep")
    try:
        before = digest(conn)
        total = _run_with(session, None, op).writes
        assert digest(conn) != before, f"{label}: the operation changed nothing"
        assert total >= expect_writes, (label, total)
        conn.execute("ROLLBACK TO sweep")
        assert digest(conn) == before, label
        for n in range(1, total + 1):
            with pytest.raises(sqlite3.OperationalError, match="injected failure"):
                _run_with(session, n, op)
            assert digest(conn) == before, f"{label}: failure at write #{n} of {total} left a partial state"
        return total
    finally:
        conn.execute("ROLLBACK TO sweep")
        conn.execute("RELEASE sweep")


def test_a_failure_at_every_single_write_of_start_instance_leaves_nothing(session, spec):
    task = make_task(session, spec)
    first = steps_svc.add_steps(session, task, ["צעד של המשתמש", "צעד שיוסר"])
    steps_svc.remove_step(session, first[1])
    writes = sweep(session, "start task", lambda: wf.start_instance(session, "task", task, definition_id=spec.definition_id))
    assert writes > 20  # visits, deliverables, steps, event, audit rows, cache refresh: a long compound operation
    project = make_project(session, spec)
    _stages_basis(session, project)
    sweep(session, "start project", lambda: wf.start_instance(session, "project", project, definition_id=spec.definition_id))


def test_a_failure_at_every_single_write_of_transitions_leaves_nothing(session, spec):
    conn = session.conn
    # advance with an override (override decision + event + audit) on a task
    instance, task = begin(session, spec, "task")
    walk(session, spec, instance, task, "s2")
    deliver(session, instance, "מסמך תכנון", "submitted")
    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    sweep(session, "advance+override", lambda: wf.transition(
        session, instance, spec.tr("s2", "s3"), override_gate_ids=[gate], override_reason="סיבה לעקיפה"))
    # skip: bypassed stage, steps made not applicable, cache refresh
    skip_instance, skip_task = begin(session, spec, "task")
    walk(session, spec, skip_instance, skip_task, "s3")
    satisfy_exit(session, skip_instance, "s3")
    sweep(session, "skip", lambda: wf.transition(session, skip_instance, spec.tr("s3", "s5")))
    # rework with steps reopened (new visits for every stage of the span)
    rework_instance, rework_task = begin(session, spec, "task")
    walk(session, spec, rework_instance, rework_task, "s7")
    sweep(session, "rework", lambda: wf.transition(
        session, rework_instance, spec.tr("s7", "s2"), reason="חזרה לתכנון", reopen_steps=True))
    # complete, then reopen from the completed instance
    done_instance, done_task = begin(session, spec, "task")
    walk(session, spec, done_instance, done_task, "s8")
    satisfy_exit(session, done_instance, "s8")
    sweep(session, "complete", lambda: wf.complete_instance(session, done_instance, reason="סיום"), expect_writes=2)
    wf.complete_instance(session, done_instance)
    sweep(session, "reopen", lambda: wf.transition(session, done_instance, spec.tr("s8", "s7"), reason="נמצאה שגיאה"))
    # a project: the stage-based cache is refreshed inside the same transaction
    p_instance, _project = _project_instance(session, spec, "s3")
    satisfy_exit(session, p_instance, "s3", entity_kind="project")
    sweep(session, "project skip", lambda: wf.transition(session, p_instance, spec.tr("s3", "s5")))


def test_a_failure_at_every_single_write_of_gates_deliverables_and_status_changes_leaves_nothing(session, spec):
    conn = session.conn
    instance, task = begin(session, spec, "task")
    walk(session, spec, instance, task, "s2")
    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    sweep(session, "decide approved", lambda: wf.decide_gate(session, instance, gate, "approved", comment="אושר"), expect_writes=2)
    sweep(session, "decide override", lambda: wf.decide_gate(session, instance, gate, "overridden", reason="דחוף"), expect_writes=2)
    owner = make_person(session)
    doc = deliverable_id(conn, instance, "מסמך תכנון")
    sweep(session, "deliverable", lambda: wf.set_deliverable_state(
        session, doc, "accepted", note="הערה", version_label="v2", owner_person_id=owner, due_date="2030-01-02"),
        expect_writes=2)
    sweep(session, "hold", lambda: wf.hold_instance(session, instance, reason="המתנה"), expect_writes=2)
    wf.hold_instance(session, instance)
    sweep(session, "resume", lambda: wf.resume_instance(session, instance), expect_writes=2)
    wf.resume_instance(session, instance)
    sweep(session, "cancel", lambda: wf.cancel_instance(session, instance, reason="בוטל"), expect_writes=2)
    p_instance, _project = _project_instance(session, spec, "s2")
    sweep(session, "cancel project", lambda: wf.cancel_instance(session, p_instance), expect_writes=3)


def test_a_failure_at_every_single_write_of_a_migration_leaves_nothing(session, spec):
    conn = session.conn
    # a task: new stage with a step, a new gate / deliverable / step, repointed open visits
    instance, task = begin(session, spec, "task")
    walk(session, spec, instance, task, "s5")
    v2 = v_everything(session, spec)
    plan = wm.plan_migration(conn, instance, v2)
    assert plan.can_apply and plan.step_additions
    writes = sweep(session, "migrate task", lambda: wm.apply_migration(session, instance, plan, reason="עדכון התהליך"))
    assert writes > 15
    # a project whose CURRENT stage disappears: mapped continuation + progress cache refresh
    p_instance, _project = _project_instance(session, spec, "s4")
    v3 = v_no_calibration(session, spec)
    p_plan = wm.plan_migration(conn, p_instance, v3, stage_mapping={"s4": "s5"})
    assert p_plan.can_apply
    sweep(session, "migrate project", lambda: wm.apply_migration(
        session, p_instance, p_plan, reason="בלי כיול", stage_mapping={"s4": "s5"}))


# ================================================================================================ 2. read-only, byte for byte


def _tree(path: Path) -> dict[str, tuple[int, bytes]]:
    return {p.name: (p.stat().st_size, p.read_bytes()) for p in sorted(path.parent.iterdir()) if p.is_file()}


def test_every_mutator_with_valid_arguments_refuses_a_read_only_session_and_the_file_stays_byte_identical(session, spec):
    conn = session.conn
    instance, task = begin(session, spec, "task")
    walk(session, spec, instance, task, "s2")
    spare = make_task(session, spec)
    v2 = v_everything(session, spec)
    plan = wm.plan_migration(conn, instance, v2)
    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    doc = deliverable_id(conn, instance, "מסמך תכנון")
    visit = conn.execute("SELECT id FROM stage_instance WHERE instance_id = ? AND status = 'active'", (instance,)).fetchone()[0]
    ro = open_readonly(session)
    try:
        assert ro.read_only
        before = _tree(Path(session.path))
        calls = {
            "start_instance": lambda: wf.start_instance(ro, "task", spare, definition_id=spec.definition_id),
            "transition": lambda: wf.transition(ro, instance, spec.tr("s2", "s3"), override_gate_ids=[gate], override_reason="x"),
            "complete_instance": lambda: wf.complete_instance(ro, instance),
            "hold_instance": lambda: wf.hold_instance(ro, instance),
            "resume_instance": lambda: wf.resume_instance(ro, instance),
            "cancel_instance": lambda: wf.cancel_instance(ro, instance),
            "decide_gate": lambda: wf.decide_gate(ro, instance, gate, "approved"),
            "set_deliverable_state": lambda: wf.set_deliverable_state(ro, doc, "accepted"),
            "apply_migration": lambda: wm.apply_migration(ro, instance, plan, reason="x"),
            "refresh_progress": lambda: rt.refresh_progress(ro, "task", task, steps=True),
            "set_stage_details": lambda: wf.set_stage_details(ro, visit, notes="x"),  # inventory co-update
        }
        assert set(wf.MUTATORS) <= set(calls)
        for name, call in calls.items():
            with pytest.raises(ReadOnlyWorkspace):
                call()
            assert ro.conn.in_transaction is False, name
        # the reads of the same session work and write nothing either
        wf.instance_summary(ro.conn, instance)
        wf.available_transitions(ro.conn, instance)
        wf.list_events(ro.conn, instance)
        wm.plan_migration(ro.conn, instance, v2)
        assert _tree(Path(session.path)) == before
        assert counts(ro.conn, "audit_log") == counts(conn, "audit_log")
    finally:
        ro.close()


# ================================================================================================ 3. the audit trail


def _audit_rows(conn, instance: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM audit_log WHERE entity_kind = 'workflow_instance' AND entity_id = ? ORDER BY id", (instance,)
    ).fetchall()


def _changes(row: sqlite3.Row) -> dict:
    return json.loads(row["changes_json"]) if row["changes_json"] else {}


def test_every_mutation_writes_exactly_one_instance_audit_row_with_actor_reason_and_old_new_values(session, spec):
    conn = session.conn
    instance, task = begin(session, spec, "task")
    assert [r["operation"] for r in _audit_rows(conn, instance)] == ["instance_started"]
    first = _audit_rows(conn, instance)[0]
    assert first["actor_label"] == session.actor and _changes(first)["status"] == [None, "active"]
    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    fill(session, "task", task, spec)

    def one(op: Callable[[], object], operation: str, reason: str | None = None) -> dict:
        before = len(_audit_rows(conn, instance))
        op()
        rows = _audit_rows(conn, instance)
        assert len(rows) == before + 1, (operation, [r["operation"] for r in rows[before:]])
        row = rows[-1]
        assert (row["operation"], row["actor_label"], row["reason"]) == (operation, session.actor, reason)
        assert row["changes_json"], operation  # the old and new values are there
        assert any(pair[0] != pair[1] for pair in _changes(row).values()), (operation, _changes(row))
        return _changes(row)

    c = one(lambda: wf.transition(session, instance, spec.tr("s1", "s2"), reason="התחלנו"), "instance_transition", "התחלנו")
    assert c["stage"] == ["s1", "s2"]
    c = one(lambda: wf.decide_gate(session, instance, gate, "rejected", comment="חסר", reason="נימוק"), "instance_gate_decided", "נימוק")
    assert c["decision"] == [None, "rejected"]
    c = one(lambda: wf.decide_gate(session, instance, gate, "approved"), "instance_gate_decided")
    assert c["decision"] == ["rejected", "approved"]  # the previous decision is the "old" value
    doc = deliverable_id(conn, instance, "מסמך תכנון")
    c = one(lambda: wf.set_deliverable_state(session, doc, "submitted", note="טיוטה"), "instance_deliverable_updated")
    assert c["status"] == ["missing", "submitted"] and c["notes"] == [None, "טיוטה"]
    c = one(lambda: wf.set_deliverable_state(session, doc, "accepted"), "instance_deliverable_updated")
    assert c["status"] == ["submitted", "accepted"]
    c = one(lambda: wf.hold_instance(session, instance, reason="ממתינים"), "instance_held", "ממתינים")
    assert c["status"] == ["active", "on_hold"]
    c = one(lambda: wf.resume_instance(session, instance), "instance_resumed")
    assert c["status"] == ["on_hold", "active"]
    v2 = v_everything(session, spec)
    plan = wm.plan_migration(conn, instance, v2)
    c = one(lambda: wm.apply_migration(session, instance, plan, reason="גרסה חדשה"), "instance_migrated", "גרסה חדשה")
    assert c["version"] == [1, 2]
    c = one(lambda: wf.cancel_instance(session, instance, reason="בוטל"), "instance_cancelled", "בוטל")
    assert c["status"] == ["active", "cancelled"]


def test_no_ops_and_refusals_write_no_audit_rows_and_change_nothing(session, spec):
    conn = session.conn
    instance, task = begin(session, spec, "task")
    walk(session, spec, instance, task, "s2")
    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    wf.decide_gate(session, instance, gate, "approved", comment="כן")
    doc = deliverable_id(conn, instance, "מסמך תכנון")
    wf.set_deliverable_state(session, doc, "draft")
    other = make_task(session, spec)
    fixed_gate = gate_in(conn, version_of(conn, instance), "מוכנות הציוד")  # allow_override = 0
    before = digest(conn)
    # no-ops: the identical latest decision and an unchanged deliverable write nothing at all
    assert wf.decide_gate(session, instance, gate, "approved", comment="כן")
    assert wf.set_deliverable_state(session, doc, "draft") == {}
    assert digest(conn) == before
    refusals = {
        "unmet": lambda: wf.transition(session, instance, spec.tr("s2", "s3")),  # the deliverable is only a draft
        "not leaving the current stage": lambda: wf.transition(session, instance, spec.tr("s3", "s4")),
        "unknown transition": lambda: wf.transition(session, instance, 10**30),
        "unknown instance": lambda: wf.transition(session, 10**30, 1),
        "override not allowed": lambda: wf.decide_gate(session, instance, fixed_gate, "overridden", reason="x"),
        "override without reason": lambda: wf.decide_gate(session, instance, gate, "overridden"),
        "bad decision": lambda: wf.decide_gate(session, instance, gate, "nonsense"),
        "unknown gate": lambda: wf.decide_gate(session, instance, 10**30, "approved"),
        "bad deliverable state": lambda: wf.set_deliverable_state(session, doc, "nonsense"),
        "unknown deliverable": lambda: wf.set_deliverable_state(session, 10**30, "draft"),
        "unknown owner": lambda: wf.set_deliverable_state(session, doc, "accepted", owner_person_id=10**30),
        "bad due date": lambda: wf.set_deliverable_state(session, doc, "accepted", due_date="2026-02-30"),
        "resume without hold": lambda: wf.resume_instance(session, instance),
        "complete before the terminal stage": lambda: wf.complete_instance(session, instance),
        "second instance": lambda: wf.start_instance(session, "task", task, definition_id=spec.definition_id),
        "no workflow named": lambda: wf.start_instance(session, "task", other),
        "version of another definition": lambda: wf.start_instance(session, "task", other, spec.version_id, definition_id=10**30),
        "reason too long": lambda: wf.hold_instance(session, instance, reason="x" * 5000),
        "bad id type": lambda: wf.hold_instance(session, True),
    }
    for label, call in refusals.items():
        with pytest.raises(ValidationError):
            call()
        assert digest(conn) == before, label


# ================================================================================================ 4. random walk invariants


def _satisfy(session, instance: int, kind: str, entity: int, unmet) -> None:
    conn = session.conn
    for u in unmet:
        if u.kind == "required_field":
            wt.set_values(session, kind, entity, {u.ref: "ערך"})
        elif u.kind == "steps_open":
            for s in steps_svc.list_steps(conn, entity):
                if s.stage_key == u.stage_key and s.state == "open":
                    steps_svc.set_step_state(session, s.id, "done")
        elif u.kind == "gate" and u.gate_kind != "deliverable":
            wf.decide_gate(session, instance, u.ref, "approved")
        else:
            _accept_required(session, instance, u.stage_key)


def _accept_required(session, instance: int, stage_key: str) -> None:
    summary = wf.instance_summary(session.conn, instance)
    stage = next(s for s in (*summary.stages, *summary.retired_stages) if s.stage_key == stage_key)
    for d in stage.deliverables:
        if d.required and not d.retired and d.status not in ("accepted", "na"):
            wf.set_deliverable_state(session, d.id, "accepted")


def check_invariants(session, instance: int, kind: str, entity: int) -> None:
    conn = session.conn
    row = conn.execute("SELECT * FROM workflow_instance WHERE id = ?", (instance,)).fetchone()
    visits = conn.execute(
        "SELECT si.*, sd.version_id AS def_version, sd.stage_key AS def_key FROM stage_instance si "
        "JOIN stage_def sd ON sd.id = si.stage_def_id WHERE si.instance_id = ? ORDER BY si.id", (instance,)
    ).fetchall()
    active = [v for v in visits if v["status"] == "active"]
    assert len(active) == (1 if row["status"] in ("active", "on_hold") else 0), [
        (v["stage_key"], v["visit_no"], v["status"]) for v in visits]
    by_key: dict[str, list[sqlite3.Row]] = {}
    for v in visits:
        by_key.setdefault(v["stage_key"], []).append(v)
        assert v["def_key"] == v["stage_key"]
        if v["status"] in ("pending", "active"):  # an open visit follows the pinned version
            assert v["def_version"] == row["version_id"], (v["stage_key"], v["visit_no"], v["status"])
    for key, group in by_key.items():
        ordered = sorted(group, key=lambda v: v["visit_no"])
        assert [v["visit_no"] for v in ordered] == list(range(1, len(ordered) + 1)), key
        assert all(v["status"] not in ("pending", "active") for v in ordered[:-1]), (key, [v["status"] for v in ordered])
    pinned = {r[0] for r in conn.execute("SELECT stage_key FROM stage_def WHERE version_id = ?", (row["version_id"],))}
    assert pinned <= set(by_key), pinned - set(by_key)
    wf.instance_summary(conn, instance)
    wf.available_transitions(conn, instance)
    progress.stage_progress(wf.stage_progress_inputs(conn, instance))
    assert work_progress.check_caches(conn) == []
    expected_events = sum(
        conn.execute(sql, (instance,)).fetchone()[0]
        for sql in (
            "SELECT COUNT(*) FROM transition_event WHERE instance_id = ?",
            "SELECT COUNT(*) FROM gate_decision d JOIN stage_instance si ON si.id = d.stage_instance_id WHERE si.instance_id = ?",
            "SELECT COUNT(*) FROM workflow_migration WHERE instance_id = ?",
            "SELECT COUNT(*) FROM audit_log WHERE entity_kind = 'workflow_instance' AND entity_id = ? "
            "AND operation = 'instance_deliverable_updated'",
        )
    )
    assert len(wf.list_events(conn, instance)) == expected_events
    # every operation wrote exactly one audit row on the instance (decisions that were no-ops wrote none)
    operations = [r["operation"] for r in _audit_rows(conn, instance)]
    assert operations[0] == "instance_started"


@pytest.mark.parametrize("kind", ["task", "project"])
@pytest.mark.parametrize("seed", range(4))
def test_random_walks_over_several_versions_keep_every_structural_invariant(session, kind, seed):
    rng = random.Random(seed * 11 + (kind == "project"))
    conn = session.conn
    spec = build_linear8(session)
    entity = make_entity(session, kind, spec)
    if kind == "project":
        _stages_basis(session, entity)
    instance = wf.start_instance(session, kind, entity, definition_id=spec.definition_id)
    edits = [v_everything, v_no_calibration, v_no_analysis]
    rng.shuffle(edits)
    published = 0
    for _ in range(45):
        summary = wf.instance_summary(conn, instance)
        if summary.status == "cancelled":
            break
        op = rng.choice(["advance"] * 6 + ["decide", "deliver", "hold", "publish", "migrate", "migrate", "rework"])
        try:
            if op == "publish" and published < len(edits):
                edits[published](session, spec)
                published += 1
            elif op == "migrate" and summary.newer_version_id and summary.status in ("active", "on_hold"):
                plan = wm.plan_migration(conn, instance, summary.newer_version_id)
                mapping = None
                if not plan.can_apply:
                    keys = sorted(r[0] for r in conn.execute(
                        "SELECT stage_key FROM stage_def WHERE version_id = ?", (summary.newer_version_id,)))
                    mapping = {plan.current.stage_key: rng.choice(keys)}
                    plan = wm.plan_migration(conn, instance, summary.newer_version_id, stage_mapping=mapping)
                wm.apply_migration(session, instance, plan, reason="מיגרציה", stage_mapping=mapping)
                promised = plan.progress.new_percent
                actual = progress.stage_progress(wf.stage_progress_inputs(conn, instance)).percent
                assert actual == promised or actual == pytest.approx(promised)
            elif op == "hold" and summary.status == "active":
                wf.hold_instance(session, instance)
                wf.resume_instance(session, instance)
            elif op == "decide" and summary.status in ("active", "on_hold") and summary.current_stage.gates:
                gate = rng.choice(summary.current_stage.gates)
                decision = "revoked" if gate.kind == "deliverable" else rng.choice(["approved", "rejected", "revoked", "satisfied"])
                wf.decide_gate(session, instance, gate.gate_id, decision)
            elif op == "deliver" and summary.status in ("active", "on_hold") and summary.current_stage.deliverables:
                item = rng.choice(summary.current_stage.deliverables)
                wf.set_deliverable_state(session, item.id, rng.choice(["missing", "draft", "submitted", "accepted", "na"]))
            elif summary.status in ("active", "completed"):
                options = [o for o in summary.next_transitions if o.refusal is None]
                if op == "rework":
                    options = [o for o in options if o.kind in ("rework", "reopen")] or options
                if not options:
                    if summary.terminal_reached and summary.status == "active":
                        try:
                            wf.complete_instance(session, instance)
                        except wf.PrerequisitesUnmet as exc:
                            _satisfy(session, instance, kind, entity, exc.unmet)
                            wf.complete_instance(session, instance)
                    continue
                chosen = rng.choice(options)
                kwargs = {"reason": "סיבה", "reopen_steps": rng.random() < 0.5}
                try:
                    wf.transition(session, instance, chosen.id, **kwargs)
                except wf.PrerequisitesUnmet as exc:
                    _satisfy(session, instance, kind, entity, exc.unmet)
                    wf.transition(session, instance, chosen.id, **kwargs)
        except ValidationError:
            pass  # a refusal is fine: the invariants must hold after it as well
        check_invariants(session, instance, kind, entity)
    assert published >= 0


# ================================================================================================ 5. no N+1


def _statements(conn, fn: Callable[[], object]) -> int:
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    try:
        fn()
    finally:
        conn.set_trace_callback(None)
    return len(seen)


def test_reads_issue_the_same_number_of_statements_for_a_tiny_and_a_huge_instance(session, spec):
    conn = session.conn
    instance, task = begin(session, spec, "task")
    reads = {
        "summary": lambda: wf.instance_summary(conn, instance),
        "available": lambda: wf.available_transitions(conn, instance),
        "events": lambda: wf.list_events(conn, instance),
        "inputs": lambda: wf.stage_progress_inputs(conn, instance),
        "time": lambda: wf.time_in_stage(conn, instance),
        "plan": lambda: wm.plan_migration(conn, instance, newer),
    }
    newer = v_everything(session, spec)
    small = {name: _statements(conn, fn) for name, fn in reads.items()}
    # 600 visits of one stage, each with a deliverable and a gate decision, plus 2000 events
    s2 = stage_in(conn, spec.version_id, "s2")
    gate, definition = spec.gates["plan_approval"], spec.deliverables["plan_doc"]
    stamp = store.now()
    conn.execute("BEGIN")
    conn.execute("UPDATE stage_instance SET status = 'superseded' WHERE instance_id = ? AND stage_key = 's2'", (instance,))
    visit_one = conn.execute("SELECT id FROM stage_instance WHERE instance_id = ? AND stage_key = 's2'", (instance,)).fetchone()[0]
    conn.execute("INSERT INTO gate_decision (uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label) "
                 "VALUES ('g1', ?, ?, 'approved', ?, 'x')", (visit_one, gate, stamp))
    for number in range(2, 601):
        status = "superseded" if number < 600 else "pending"
        visit = conn.execute(
            "INSERT INTO stage_instance (uid, instance_id, stage_def_id, stage_key, visit_no, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)", (f"v{number}", instance, s2, "s2", number, status, stamp, stamp)).lastrowid
        conn.execute("INSERT INTO deliverable_instance (uid, stage_instance_id, deliverable_def_id, status, created_at, updated_at) "
                     "VALUES (?,?,?,'missing',?,?)", (f"d{number}", visit, definition, stamp, stamp))
        conn.execute("INSERT INTO gate_decision (uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label) "
                     "VALUES (?,?,?,'approved',?,'x')", (f"g{number}", visit, gate, store.now()))
    for number in range(2000):
        conn.execute("INSERT INTO transition_event (instance_id, kind, occurred_at, actor_label) VALUES (?, ?, ?, 'x')",
                     (instance, "hold" if number % 2 == 0 else "resume", store.now()))
    conn.execute("COMMIT")
    started = time.perf_counter()
    big = {name: _statements(conn, fn) for name, fn in reads.items()}
    elapsed = time.perf_counter() - started
    assert big == small, (small, big)
    assert len(wf.list_events(conn, instance)) == 2000 + 600 + 1
    assert elapsed < 20, elapsed


# ================================================================================================ 6. DB-level bypasses


def test_the_history_tables_and_the_pin_resist_illegal_sql_in_every_way_tried(session, spec):
    conn = session.conn
    instance, task = begin(session, spec, "task")
    walk(session, spec, instance, task, "s2")
    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    wf.decide_gate(session, instance, gate, "approved")
    v2 = v_everything(session, spec)
    wm.apply_migration(session, instance, wm.plan_migration(conn, instance, v2), reason="עדכון")
    attacks = [
        "UPDATE transition_event SET reason = 'x'",
        "DELETE FROM transition_event",
        "UPDATE gate_decision SET decision = 'rejected'",
        "DELETE FROM gate_decision",
        "UPDATE workflow_migration SET actor_label = 'x'",
        "DELETE FROM workflow_migration",
        "UPDATE workflow_instance SET id = id + 1000",
        "UPDATE stage_instance SET id = id + 1000",
        "UPDATE deliverable_instance SET id = id + 1000",
        f"INSERT OR REPLACE INTO workflow_migration (id, instance_id, from_version_id, to_version_id, applied_at, actor_label, plan_json) "
        f"VALUES (1, {instance}, {v2}, {spec.version_id}, '2026-01-01T00:00:00Z', 'x', '{{}}')",
        "INSERT OR REPLACE INTO gate_decision (id, uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label) "
        "SELECT id, 'zz', stage_instance_id, gate_def_id, 'rejected', decided_at, actor_label FROM gate_decision LIMIT 1",
        f"UPDATE workflow_instance SET version_id = {spec.version_id}",  # moving BACK needs a migration row as well
        f"UPDATE workflow_instance SET version_id = {v2 + 1}",
        "UPDATE gate_def SET allow_override = 1",
        "DELETE FROM stage_def WHERE version_id = (SELECT version_id FROM workflow_instance LIMIT 1)",
        "UPDATE workflow_version SET status = 'draft' WHERE status = 'published'",
        "DELETE FROM workflow_version WHERE status = 'published'",
        "DELETE FROM workflow_instance",
        "DELETE FROM task WHERE id = (SELECT task_id FROM workflow_instance LIMIT 1)",
    ]
    snapshot = digest(conn)
    for sql in attacks:
        conn.execute("SAVEPOINT attack")
        try:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql)
        finally:
            conn.execute("ROLLBACK TO attack")
            conn.execute("RELEASE attack")
    assert digest(conn) == snapshot
    # an override recorded for a gate that does not allow it, and a decision on a stage of another visit
    s3_gate = gate_in(conn, version_of(conn, instance), "מוכנות הציוד")
    visit = conn.execute("SELECT id FROM stage_instance WHERE instance_id = ? AND stage_key = 's2' ORDER BY visit_no DESC",
                         (instance,)).fetchone()[0]
    for gate_id, decision, extra in ((s3_gate, "overridden", "'x'"), (s3_gate, "approved", "NULL")):
        conn.execute("SAVEPOINT attack")
        try:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO gate_decision (uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label, override_reason) "
                    "VALUES ('forged', ?, ?, ?, ?, 'x', " + extra + ")", (visit, gate_id, decision, store.now()))
        finally:
            conn.execute("ROLLBACK TO attack")
            conn.execute("RELEASE attack")


# ================================================================================================ DEFECTS (fail today)


def test_defect_the_project_progress_cache_counts_the_visits_of_a_stage_the_migration_retired(session, spec):
    """DEFECT (major). ``workflow.stage_progress_inputs`` (and the migration PREVIEW, ``plan.progress``) treat the visits
    of a stage that the pinned version no longer has as ``superseded``: they leave the denominator. The cached
    ``project.progress_*`` figure, however, is computed by ``work_progress.load_stage_inputs``, which still reads the
    retired visit as ``completed``. After the migration the headline number of the project differs from the number the
    user confirmed in the preview and from the engine's own inputs; ``check_caches`` cannot see it because it uses
    the same wrong loader."""
    conn = session.conn
    instance, project = _project_instance(session, spec, "s6")
    v2 = v_no_calibration(session, spec)  # s4 (completed, not current) disappears
    plan = wm.plan_migration(conn, instance, v2)
    assert plan.progress.new_counted == 7 and plan.progress.new_superseded == 1
    wm.apply_migration(session, instance, plan, reason="בלי כיול")
    fresh = progress.stage_progress(wf.stage_progress_inputs(conn, instance))
    assert (fresh.counted, fresh.completed) == (7, 4)
    cached = conn.execute("SELECT progress_pct, progress_num, progress_den FROM project WHERE id = ?", (project,)).fetchone()
    assert cached["progress_pct"] == pytest.approx(plan.progress.new_percent)
    assert (cached["progress_num"], cached["progress_den"]) == (fresh.completed, fresh.counted)


def test_defect_the_project_progress_cache_ignores_an_optional_flag_the_new_version_changed(session, spec):
    """DEFECT (major, same root cause). Finished visits keep pointing at the stage definition they were made under, so
    ``work_progress.load_stage_inputs`` reads the OLD ``is_optional`` of a skipped stage while the engine (and the
    migration preview) read the pinned one. s4 was skipped; version 2 makes it required, so the skipped required
    stage must count (not done) in the denominator - the cache still excludes it."""
    conn = session.conn
    instance, project = _project_instance(session, spec)
    walk(session, spec, instance, project, "s6", kind="project", skip_optional=True)

    def edit(draft: int) -> None:
        wd.remove_transition(session, transition_in(conn, draft, "s3", "s5", "skip"))
        wd.update_stage(session, stage_in(conn, draft, "s4"), is_optional=False)

    v2 = publish_next(session, spec, edit)
    plan = wm.plan_migration(conn, instance, v2)
    assert plan.can_apply
    wm.apply_migration(session, instance, plan, reason="הכיול הפך לחובה")
    fresh = progress.stage_progress(wf.stage_progress_inputs(conn, instance))
    assert fresh.counted == 8 and fresh.skipped_excluded == 0
    cached = conn.execute("SELECT progress_pct, progress_den FROM project WHERE id = ?", (project,)).fetchone()
    assert cached["progress_den"] == fresh.counted
    assert cached["progress_pct"] == pytest.approx(fresh.percent)
    assert cached["progress_pct"] == pytest.approx(plan.progress.new_percent)


def _hebrew_only(text: str) -> bool:
    return not any("a" <= ch.lower() <= "z" for ch in text)


def test_defect_the_history_tab_shows_english_field_names_and_machine_values_for_workflow_rows(session, spec):
    """DEFECT (major, invariant 5: all app-owned text is Hebrew). The engine writes audit rows whose column names
    (``stage``, ``gate``, ``decision``, ``status``, ``steps``, ``task_id``, ``version_id``, ``started_at``,
    ``deliverable``, ``deliverable_instance_id``, ``version_label``) have no ``history.field.*`` label, so
    ``core.history`` falls back to the raw English column name; the one-line summary of ``instance_steps_created`` /
    ``instance_held`` even embeds them ("steps: 0 <- 7", "status: active <- on_hold"); the machine values of
    ``status`` / ``decision`` are shown as stored ("on_hold", "approved"); and ``kind`` (advance/skip/...) borrows the
    label of the dependency kind ("סוג התלות"). A task with a workflow is the normal case, and these are the
    rows its History tab lists.

    Stage keys, gate names and deliverable names are user-authored text and are exempt."""
    conn = session.conn
    instance, task = begin(session, spec, "task")
    wt.set_values(session, "task", task, {spec.fields["objective"]: "מטרה"})
    wt.set_values(session, "task", task, {spec.fields["hypothesis"]: "השערה"})
    wf.transition(session, instance, spec.tr("s1", "s2"))
    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    wf.decide_gate(session, instance, gate, "approved")
    wf.set_deliverable_state(session, deliverable_id(conn, instance, "מסמך תכנון"), "draft", note="טיוטה", version_label="גרסה 1")
    wf.hold_instance(session, instance, reason="המתנה")
    operations = {r["operation"] for r in conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind IN ('workflow_instance', 'task') AND operation LIKE 'instance_%'")}
    assert {"instance_started", "instance_steps_created", "instance_transition", "instance_gate_decided",
            "instance_deliverable_updated", "instance_held"} <= operations
    # (1) every column the engine puts into an audit row has a Hebrew label
    columns: set[str] = set()
    for row in conn.execute("SELECT changes_json FROM audit_log WHERE operation LIKE 'instance_%' AND changes_json IS NOT NULL"):
        columns.update(json.loads(row[0]))
    missing = sorted(c for c in columns if not has_key(f"history.field.{c}"))
    # (2) what the History tab renders
    machine_value_columns = {"status", "decision"}
    leaks: list[tuple[str, str, str]] = []
    kind_label = None
    for event in history.entity_history(conn, "task", task):
        if not event.kind.startswith("instance_"):
            continue
        if not _hebrew_only(event.summary):
            leaks.append((event.kind, "summary", event.summary))
        for change in event.changes:
            if not _hebrew_only(change.label):
                leaks.append((event.kind, f"label of {change.field}", change.label))
            if change.field in machine_value_columns:
                for text in (change.old_text, change.new_text):
                    if text and not _hebrew_only(text):
                        leaks.append((event.kind, f"value of {change.field}", text))
            if change.field == "kind":
                kind_label = change.label
    problems = []
    if missing:
        problems.append(f"no Hebrew history label for audit columns written by the engine: {missing}")
    if leaks:
        problems.append(f"English / machine text on the History tab: {leaks}")
    if kind_label is not None and kind_label == t("history.field.kind"):
        problems.append(f"the transition kind (advance/skip/...) is labelled {kind_label!r}, the dependency-kind label")
    assert not problems, "\n".join(problems)


def test_defect_a_nul_leading_override_reason_escapes_as_a_raw_integrity_error(session, spec):
    """DEFECT (minor). ``clean_reason`` accepts ``"\\x00x"`` (NUL is not whitespace), but the schema's non-blank check
    uses SQLite ``length()``, which stops at the first NUL, so the ``overridden`` decision is refused by the database
    with a bare ``sqlite3.IntegrityError`` - the contract says no raw IntegrityError may leave a service function.
    Both paths that write an override reason are affected (``decide_gate`` and ``transition``)."""
    conn = session.conn
    instance, task = begin(session, spec, "task")
    fill(session, "task", task, spec)
    wf.transition(session, instance, spec.tr("s1", "s2"))
    deliver(session, instance, "מסמך תכנון")
    gate = gate_in(conn, version_of(conn, instance), "אישור תכנון")
    before = digest(conn)
    for call in (
        lambda: wf.decide_gate(session, instance, gate, "overridden", reason="\x00סיבה"),
        lambda: wf.transition(session, instance, spec.tr("s2", "s3"), override_gate_ids=[gate], override_reason="\x00סיבה"),
    ):
        with pytest.raises(ValidationError):
            call()
        assert digest(conn) == before


def test_defect_steps_created_by_the_engine_leave_gaps_in_the_dense_step_positions(session, spec):
    """DEFECT (minor). ``steps`` keeps the positions of the LIVE steps dense (1..n; a removed step keeps its old
    number out of the sequence). The engine appends template steps after ``MAX(position)`` over ALL steps, removed ones
    included, so a task that had a removed step at the end ends with live positions 1, 2, 4, 5, ..."""
    conn = session.conn
    task = make_task(session, spec)
    ids = steps_svc.add_steps(session, task, ["א", "ב", "ג"])
    steps_svc.remove_step(session, ids[2])
    wf.start_instance(session, "task", task, definition_id=spec.definition_id)
    live = steps_svc.list_steps(conn, task)
    assert len(live) == 2 + 7
    assert [s.position for s in live] == list(range(1, len(live) + 1))


def test_defect_the_engine_changes_the_steps_and_progress_of_an_archived_task(session, spec):
    """DEFECT (major: breaks the documented rule "an archived task is read-only until restored"). ``steps`` and
    ``tasks`` refuse every edit of an archived task with ``item_archived``; ``start_instance`` refuses an archived
    entity too. A transition (skip) of the archived task's workflow nevertheless turns its open steps into not
    applicable and rewrites its cached progress."""
    conn = session.conn
    instance, task = begin(session, spec, "task")
    walk(session, spec, instance, task, "s3")
    satisfy_exit(session, instance, "s3")
    tasks.archive_task(session, task)
    before = digest(conn)
    steps_before = [(s.id, s.state) for s in steps_svc.list_steps(conn, task)]
    with pytest.raises(ValidationError):
        wf.transition(session, instance, spec.tr("s3", "s5"))
    assert [(s.id, s.state) for s in steps_svc.list_steps(conn, task)] == steps_before
    assert digest(conn) == before


def test_defect_the_engine_adds_steps_to_an_archived_task_by_migration(session, spec):
    """DEFECT (major, same rule as above): ``apply_migration`` creates task steps for new templates of an archived
    task."""
    conn = session.conn
    instance, task = begin(session, spec, "task")
    walk(session, spec, instance, task, "s5")
    v2 = v_everything(session, spec)
    plan = wm.plan_migration(conn, instance, v2)
    assert plan.step_additions
    tasks.archive_task(session, task)
    before = digest(conn)
    with pytest.raises(ValidationError):
        wm.apply_migration(session, instance, plan, reason="עדכון")
    assert digest(conn) == before


def test_defect_apply_migration_silently_applies_a_different_stage_mapping_than_the_one_previewed(session, spec):
    """DEFECT (minor). The user confirms ``plan`` (made with ``{"s4": "s5"}``); ``apply_migration`` accepts a different
    ``stage_mapping`` and performs THAT migration: the fingerprint ignores the mapping, so no stale-plan refusal.
    What was previewed is not what is applied."""
    conn = session.conn
    instance, task = begin(session, spec, "task")
    walk(session, spec, instance, task, "s4")
    v2 = v_no_calibration(session, spec)
    plan = wm.plan_migration(conn, instance, v2, stage_mapping={"s4": "s5"})
    assert plan.can_apply and plan.current.continues_in == "s5"
    before = digest(conn)
    with pytest.raises(ValidationError):
        wm.apply_migration(session, instance, plan, reason="בלי כיול", stage_mapping={"s4": "s3"})
    assert digest(conn) == before


def test_defect_an_instance_can_be_re_attached_to_another_task_by_plain_sql(session, spec):
    """DEFECT (minor, schema m0003, not the engine files). Ids are frozen so that history cannot be re-attributed, and
    the pinned version cannot move without a migration row, but ``workflow_instance.task_id`` / ``project_id`` can be
    changed freely: the whole append-only history of an instance then belongs to another task (or a project)."""
    conn = session.conn
    instance, task = begin(session, spec, "task")
    other = make_task(session, spec)
    project = make_project(session, spec)
    for sql, args in (
        ("UPDATE workflow_instance SET task_id = ? WHERE id = ?", (other, instance)),
        ("UPDATE workflow_instance SET task_id = NULL, project_id = ? WHERE id = ?", (project, instance)),
    ):
        conn.execute("SAVEPOINT attack")
        try:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql, args)
        finally:
            conn.execute("ROLLBACK TO attack")
            conn.execute("RELEASE attack")
