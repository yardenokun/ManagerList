"""Workflow runtime, part 2: gates, overrides, deliverables, status changes, history, guarantees and scale.

Uses the shared eight-stage process of ``helpers_runtime.build_linear8`` (see its docstring for the gates: an approval
gate WITH ``allow_override`` in stage ``s2``, a checklist gate without it in ``s3``, a derived deliverable gate in ``s5``,
an approval gate without it in ``s7`` and an ENTRY gate with it in ``s8``).
"""

from __future__ import annotations

import ast
import json
import re
import sqlite3
import time
from pathlib import Path

import pytest
from helpers_runtime import (
    begin,
    build_linear8,
    counts,
    db_digest,
    decide,
    deliver,
    deliverable_id,
    fill,
    gate_in,
    make_person,
    make_task,
    open_readonly,
    option,
    refuses,
    satisfy_exit,
    stage_in,
    table_digest,
    transition_in,
    unique,
    version_of,
    visits,
    walk,
)

from researchmanager.core import store
from researchmanager.core import workflow as wf
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_migration, workflow_runtime
from researchmanager.core import workflow_runtime_write as w
from researchmanager.errors import ReadOnlyWorkspace
from researchmanager.i18n import has_key, t
from researchmanager.i18n.he import STRINGS


@pytest.fixture
def spec(session):
    return build_linear8(session)


def _begin(session, spec, kind="task"):
    return begin(session, spec, kind)


def _gate_rows(conn: sqlite3.Connection, instance_id: int, name: str | None = None) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT d.*, g.name AS gate_name, si.stage_key, si.visit_no FROM gate_decision d "
        "JOIN gate_def g ON g.id = d.gate_def_id JOIN stage_instance si ON si.id = d.stage_instance_id "
        "WHERE si.instance_id = ? AND (? IS NULL OR g.name = ?) ORDER BY d.id", (instance_id, name, name)).fetchall()


# ================================================================================================ gate decisions


def test_a_decision_is_appended_with_actor_and_time_and_the_latest_wins(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    first = decide(session, instance, "אישור תכנון", "approved", comment="נראה טוב")
    row = _gate_rows(conn, instance)[0]
    assert (row["id"], row["decision"], row["actor_label"], row["comment"], row["override_reason"]) == (
        first, "approved", "בודק", "נראה טוב", None)
    assert row["decided_at"].endswith("Z") and (row["stage_key"], row["visit_no"]) == ("s2", 1)
    state = wf.instance_summary(conn, instance).stages[1].gates[0]
    assert (state.state, state.met, state.actor, state.comment, state.decided_at) == (
        "approved", True, "בודק", "נראה טוב", row["decided_at"])

    # an approval is never silently re-decided: a later decision is a NEW row and the latest wins
    second = decide(session, instance, "אישור תכנון", "rejected", comment="נמצאה בעיה")
    third = decide(session, instance, "אישור תכנון", "approved", comment="תוקן")
    assert len({first, second, third}) == 3
    rows = _gate_rows(conn, instance)
    assert [r["decision"] for r in rows] == ["approved", "rejected", "approved"]
    assert rows[0]["comment"] == "נראה טוב"  # the first row is untouched
    assert wf.instance_summary(conn, instance).stages[1].gates[0].comment == "תוקן"
    decide(session, instance, "אישור תכנון", "rejected")
    assert wf.instance_summary(conn, instance).stages[1].gates[0].state == "rejected"
    assert not wf.instance_summary(conn, instance).stages[1].gates[0].met
    events = [e for e in wf.list_events(conn, instance) if e.kind == "gate"]
    assert [e.subkind for e in events] == ["approved", "rejected", "approved", "rejected"]


def test_repeating_the_identical_latest_decision_changes_nothing(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    first = decide(session, instance, "אישור תכנון", "approved", comment="בסדר")
    digest = db_digest(conn)
    assert decide(session, instance, "אישור תכנון", "approved", comment="בסדר") == first
    assert db_digest(conn) == digest
    assert decide(session, instance, "אישור תכנון", "approved", comment="הערה אחרת") != first
    assert len(_gate_rows(conn, instance)) == 2


def test_decision_values_are_checked_per_gate_kind(session, spec):
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s5")
    conn = session.conn
    for bad in ("maybe", "", None, 3, "APPROVED"):
        with refuses("invalid_value"):
            decide(session, instance, "מוכנות הציוד", bad)
    # a deliverable gate is derived from the deliverables: only an override (and its withdrawal) can be decided
    for decision in ("approved", "satisfied", "rejected"):
        with refuses("gate_decision_invalid"):
            decide(session, instance, "תוצרי הביצוע מאושרים", decision)
    with refuses("gate_not_overridable"):  # not configured with allow_override
        decide(session, instance, "תוצרי הביצוע מאושרים", "overridden", reason="נימוק")
    assert _gate_rows(conn, instance, "תוצרי הביצוע מאושרים") == []
    # an approval gate takes either approving word (the decision for a later stage is prepared on its pending visit)
    decide(session, instance, "אישור אימות", "satisfied")
    decide(session, instance, "אישור אימות", "approved")
    assert [r["decision"] for r in _gate_rows(conn, instance, "אישור אימות")] == ["satisfied", "approved"]


def test_a_deliverable_gate_is_met_by_accepted_deliverables_or_an_override(session):
    conn = session.conn
    definition_id = wd.create_definition(session, unique("תהליך תוצרים"))
    version = wd.ensure_draft(session, definition_id)
    first = wd.add_stage(session, version, "ראשון", stage_key="d1")
    last = wd.add_stage(session, version, "אחרון", stage_key="d2", is_terminal=True)
    wd.add_transition(session, first, last, "advance")
    gate = wd.add_gate(session, first, "בדיקת תוצרים", kind="deliverable", allow_override=True)
    wd.add_deliverable(session, first, "הדוח", required=True)
    wd.add_deliverable(session, first, "נספח", required=False)
    wd.publish_draft(session, definition_id)
    instance = wf.start_instance(session, "task", make_task(session), definition_id=definition_id)
    gate_id = gate_in(conn, version_of(conn, instance), "בדיקת תוצרים")
    state = wf.instance_summary(conn, instance).stages[0].gates[0]
    assert (state.state, state.met, state.open_deliverables) == ("pending", False, ("הדוח",))
    deliver(session, instance, "הדוח", "submitted")  # delivered, but a deliverable GATE wants it accepted
    assert not wf.instance_summary(conn, instance).stages[0].gates[0].met
    deliver(session, instance, "הדוח", "accepted")
    state = wf.instance_summary(conn, instance).stages[0].gates[0]
    assert (state.state, state.met, state.open_deliverables) == ("satisfied", True, ())
    assert wf.available_transitions(conn, instance)[0].ready
    # an override is met without accepting anything, and the optional deliverable never mattered
    deliver(session, instance, "הדוח", "missing")
    assert not wf.instance_summary(conn, instance).stages[0].gates[0].met
    decide(session, instance, "בדיקת תוצרים", "overridden", reason="הדוח יוגש בשבוע הבא")
    overridden = wf.instance_summary(conn, instance).stages[0].gates[0]
    assert (overridden.state, overridden.met, overridden.override_reason) == ("overridden", True, "הדוח יוגש בשבוע הבא")
    assert [u.kind for u in wf.available_transitions(conn, instance)[0].unmet] == ["deliverable"]  # still required itself
    decide(session, instance, "בדיקת תוצרים", "revoked")
    assert not wf.instance_summary(conn, instance).stages[0].gates[0].met
    assert gate_id and gate


def test_override_decisions_need_the_gate_to_allow_it_and_a_reason(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    for blank in (None, "", "   ", "  "):
        with refuses("override_reason_required"):
            decide(session, instance, "אישור תכנון", "overridden", reason=blank)
    assert _gate_rows(conn, instance) == []
    decide(session, instance, "אישור תכנון", "overridden", reason="הסכמה בעל פה", comment="מאושר מראש")
    row = _gate_rows(conn, instance)[0]
    assert (row["decision"], row["override_reason"], row["comment"], row["actor_label"]) == (
        "overridden", "הסכמה בעל פה", "מאושר מראש", "בודק")
    state = wf.instance_summary(conn, instance).stages[1].gates[0]
    assert (state.state, state.met, state.override_reason) == ("overridden", True, "הסכמה בעל פה")
    # a gate that was not configured overridable refuses, in the service and in the database
    walk_other, _ = _begin(session, spec)
    walk(session, spec, walk_other, _, "s3")
    with refuses("gate_not_overridable"):
        decide(session, walk_other, "מוכנות הציוד", "overridden", reason="דחוף")
    equipment = gate_in(conn, version_of(conn, walk_other), "מוכנות הציוד")
    visit = conn.execute("SELECT id FROM stage_instance WHERE instance_id = ? AND stage_key = 's3'", (walk_other,)).fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="override_not_allowed"):
        conn.execute(
            "INSERT INTO gate_decision (uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label, "
            "override_reason) VALUES ('x1', ?, ?, 'overridden', ?, 'בודק', 'סיבה')", (visit, equipment, store.now()))


def test_decisions_need_an_open_visit_a_live_gate_and_an_open_instance(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    # the decision for a LATER stage can be prepared (its visit is pending)
    decide(session, instance, "מוכנות הציוד", "satisfied")
    walk(session, spec, instance, task, "s3")
    assert wf.available_transitions(conn, instance)[0].unmet == ()  # the earlier decision counts for this visit
    satisfy_exit(session, instance, "s3")
    wf.transition(session, instance, spec.tr("s3", "s4"))
    with refuses("stage_not_open"):  # the s3 visit is completed: history
        decide(session, instance, "מוכנות הציוד", "revoked")
    with refuses("entity_not_found"):
        wf.decide_gate(session, instance, 999_999, "approved")
    with refuses("entity_not_found"):
        wf.decide_gate(session, 999_999, gate_in(conn, version_of(conn, instance), "מוכנות הציוד"), "approved")
    for bad in (True, "1", None):
        with refuses("invalid_value"):
            wf.decide_gate(session, instance, bad, "approved")
    wf.hold_instance(session, instance)
    decide(session, instance, "אישור אימות", "approved")  # prepared while on hold: allowed
    wf.resume_instance(session, instance)
    wf.cancel_instance(session, instance)
    with refuses("instance_bad_status"):
        decide(session, instance, "אישור אימות", "revoked")


def test_a_gate_of_another_version_is_not_a_gate_of_the_instance(session, spec):
    conn = session.conn
    old, _task = _begin(session, spec)
    v2 = wd.ensure_draft(session, spec.definition_id)
    wd.publish_draft(session, spec.definition_id)
    new, _task2 = _begin(session, spec)
    with refuses("entity_not_found"):
        wf.decide_gate(session, new, spec.gates["plan_approval"], "approved")  # the v1 gate id
    assert wf.decide_gate(session, new, gate_in(conn, v2, "אישור תכנון"), "approved")
    assert wf.decide_gate(session, old, spec.gates["plan_approval"], "approved")


def test_gate_decisions_are_append_only_at_the_database_level(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    decision = decide(session, instance, "אישור תכנון")
    for sql in ("UPDATE gate_decision SET decision = 'rejected' WHERE id = ?", "DELETE FROM gate_decision WHERE id = ?",
                "UPDATE gate_decision SET id = id + 1000 WHERE id = ?"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, (decision,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT OR REPLACE INTO gate_decision (id, uid, stage_instance_id, gate_def_id, decision, "
                     "decided_at, actor_label) SELECT id, 'other', stage_instance_id, gate_def_id, 'rejected', "
                     "decided_at, actor_label FROM gate_decision WHERE id = ?", (decision,))
    assert _gate_rows(conn, instance)[0]["decision"] == "approved"
    # a gate of another stage cannot be decided for this visit
    other_gate = gate_in(conn, version_of(conn, instance), "אישור אימות")
    visit = conn.execute("SELECT id FROM stage_instance WHERE instance_id = ? AND stage_key = 's2'", (instance,)).fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="gate_stage_mismatch"):
        conn.execute("INSERT INTO gate_decision (uid, stage_instance_id, gate_def_id, decision, decided_at, actor_label) "
                     "VALUES ('y1', ?, ?, 'approved', ?, 'בודק')", (visit, other_gate, store.now()))


# ================================================================================================ overrides on transitions


def _gate_id(conn, instance, name):
    return gate_in(conn, version_of(conn, instance), name)


def test_an_overridden_gate_records_actor_date_reason_and_the_gate_ids(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    deliver(session, instance, "מסמך תכנון", "submitted")
    gate = _gate_id(conn, instance, "אישור תכנון")
    opt = option(conn, instance, "s3")
    assert [u.kind for u in opt.unmet] == ["gate"] and opt.can_override and opt.unmet[0].overridable
    with refuses("prerequisites_unmet"):  # without asking for the override, the gate still blocks
        wf.transition(session, instance, opt.id)
    event_id = wf.transition(session, instance, opt.id, override_gate_ids=[gate], override_reason="אישור טלפוני",
                             reason="ממשיכים")
    event = conn.execute("SELECT * FROM transition_event WHERE id = ?", (event_id,)).fetchone()
    overrides = json.loads(event["overrides_json"])
    assert overrides == {"gates": [{"gate_id": gate, "gate": "אישור תכנון", "stage": "s2", "kind": "approval"}],
                         "reason": "אישור טלפוני"}
    assert (event["actor_label"], event["reason"], event["kind"]) == ("בודק", "ממשיכים", "advance")
    row = _gate_rows(conn, instance, "אישור תכנון")[-1]
    assert (row["decision"], row["override_reason"], row["actor_label"], row["decided_at"]) == (
        "overridden", "אישור טלפוני", "בודק", event["occurred_at"])
    assert (row["stage_key"], row["visit_no"]) == ("s2", 1)
    state = wf.instance_summary(conn, instance).stages[1].gates[0]
    assert (state.state, state.met, state.actor, state.override_reason) == ("overridden", True, "בודק", "אישור טלפוני")
    # history shows both rows, the override with its reason in the detail line
    events = wf.list_events(conn, instance)
    gate_event = next(e for e in events if e.kind == "gate" and e.subkind == "overridden")
    assert gate_event.reason == "אישור טלפוני" and gate_event.actor == "בודק"
    transition_event = [e for e in events if e.subkind == "advance"][-1]
    assert "אישור תכנון" in transition_event.detail() and "אישור טלפוני" in transition_event.detail()
    assert "instance_transition" in [r[0] for r in conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = 'workflow_instance' AND entity_id = ?", (instance,))]
    audit = conn.execute("SELECT changes_json FROM audit_log WHERE operation = 'instance_transition' ORDER BY id DESC"
                         ).fetchone()[0]
    audit_changes = json.loads(audit)  # the audit names the overridden gate in Hebrew; the ids live in the event row
    assert audit_changes["overridden_gates"] == [None, ["אישור תכנון"]]
    assert audit_changes["transition_kind"] == [None, "התקדמות"] and str(gate) not in audit


def test_override_needs_a_reason_and_a_gate_that_allows_it(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    deliver(session, instance, "מסמך תכנון", "accepted")
    gate = _gate_id(conn, instance, "אישור תכנון")
    transition = spec.tr("s2", "s3")
    before = db_digest(conn)
    for reason in (None, "", "   "):
        with refuses("override_reason_required"):
            wf.transition(session, instance, transition, override_gate_ids=[gate], override_reason=reason)
    for bad in ("5", b"5", 5, None, [True], ["1"], [1.0]):
        with refuses("invalid_value"):
            wf.transition(session, instance, transition, override_gate_ids=bad, override_reason="סיבה")
    with refuses("entity_not_found"):
        wf.transition(session, instance, transition, override_gate_ids=[999_999], override_reason="סיבה")
    assert db_digest(conn) == before  # every refusal left everything as it was
    # an override reason without gate ids overrides nothing
    with refuses("prerequisites_unmet"):
        wf.transition(session, instance, transition, override_reason="סיבה")
    # duplicate ids are one override
    wf.transition(session, instance, transition, override_gate_ids=[gate, gate, gate], override_reason="סיבה")
    assert [r["decision"] for r in _gate_rows(conn, instance, "אישור תכנון")] == ["overridden"]


def test_a_gate_that_does_not_allow_override_cannot_be_overridden_by_a_transition(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s3")
    equipment = _gate_id(conn, instance, "מוכנות הציוד")
    opt = option(conn, instance, "s4")
    assert [u.kind for u in opt.unmet] == ["gate"] and not opt.unmet[0].overridable and not opt.can_override
    before = db_digest(conn)
    with refuses("gate_not_overridable"):
        wf.transition(session, instance, opt.id, override_gate_ids=[equipment], override_reason="דחוף")
    assert db_digest(conn) == before
    # a gate that is not blocking (already met, or not even part of this move) is not overridable either
    decide(session, instance, "מוכנות הציוד", "satisfied")
    with refuses("gate_not_overridable"):
        wf.transition(session, instance, opt.id, override_gate_ids=[equipment], override_reason="דחוף")
    other = _gate_id(conn, instance, "אישור אימות")
    with refuses("gate_not_overridable"):
        wf.transition(session, instance, opt.id, override_gate_ids=[other], override_reason="דחוף")


def test_only_gates_can_be_overridden_never_fields_steps_or_deliverables(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    gate = _gate_id(conn, instance, "אישור תכנון")
    with refuses("gate_not_overridable"):  # the gate of the NEXT stage does not block leaving s1
        wf.transition(session, instance, spec.tr("s1", "s2"), override_gate_ids=[gate], override_reason="סיבה")
    # the missing required fields stay listed even when something is "overridden"
    with pytest.raises(wf.PrerequisitesUnmet):
        wf.transition(session, instance, spec.tr("s1", "s2"))
    walk(session, spec, instance, task, "s2")
    with pytest.raises(wf.PrerequisitesUnmet) as info:
        wf.transition(session, instance, spec.tr("s2", "s3"), override_gate_ids=[gate], override_reason="סיבה")
    assert [u.kind for u in info.value.unmet] == ["deliverable"]  # the gate was overridden, the deliverable was not
    assert _gate_rows(conn, instance, "אישור תכנון") == []  # ... and all or nothing: no override row was kept
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s2"


def test_an_entry_gate_can_be_overridden_on_the_target_visit(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s7")
    decide(session, instance, "אישור אימות")
    close = _gate_id(conn, instance, "מוכנות לסגירה")
    wf.transition(session, instance, spec.tr("s7", "s8"), override_gate_ids=[close], override_reason="הסגירה מתואמת")
    row = _gate_rows(conn, instance, "מוכנות לסגירה")[-1]
    assert (row["stage_key"], row["decision"]) == ("s8", "overridden")
    assert wf.instance_summary(conn, instance).current_stage.gates[0].state == "overridden"
    assert visits(conn, instance, "s8") == [(1, "active")]


def test_complete_instance_overrides_a_terminal_exit_gate_like_a_transition(session):
    conn = session.conn
    definition_id = wd.create_definition(session, unique("תהליך סגירה"))
    version = wd.ensure_draft(session, definition_id)
    first = wd.add_stage(session, version, "עבודה", stage_key="c1")
    last = wd.add_stage(session, version, "סגירה", stage_key="c2", is_terminal=True)
    wd.add_transition(session, first, last, "advance")
    wd.add_gate(session, last, "אישור סגירה", kind="approval", allow_override=True)
    wd.add_gate(session, last, "בדיקת איכות", kind="approval", allow_override=False)
    wd.publish_draft(session, definition_id)
    instance = wf.start_instance(session, "task", make_task(session), definition_id=definition_id)
    wf.transition(session, instance, transition_in(conn, version_of(conn, instance), "c1", "c2"))
    with pytest.raises(wf.PrerequisitesUnmet) as info:
        wf.complete_instance(session, instance)
    assert [u.kind for u in info.value.unmet] == ["gate", "gate"]
    closing = _gate_id(conn, instance, "אישור סגירה")
    quality = _gate_id(conn, instance, "בדיקת איכות")
    with refuses("override_reason_required"):
        wf.complete_instance(session, instance, override_gate_ids=[closing])
    with refuses("gate_not_overridable"):
        wf.complete_instance(session, instance, override_gate_ids=[quality], override_reason="דחוף")
    decide(session, instance, "בדיקת איכות", "approved")
    event_id = wf.complete_instance(session, instance, reason="סיום", override_gate_ids=[closing], override_reason="אושר בעל פה")
    event = conn.execute("SELECT * FROM transition_event WHERE id = ?", (event_id,)).fetchone()
    assert (event["kind"], event["from_stage_key"], event["to_stage_key"], event["reason"]) == ("complete", "c2", None, "סיום")
    assert json.loads(event["overrides_json"])["reason"] == "אושר בעל פה"
    assert _gate_rows(conn, instance, "אישור סגירה")[-1]["decision"] == "overridden"
    summary = wf.instance_summary(conn, instance)
    assert (summary.status, summary.ended_at is not None) == ("completed", True)


# ================================================================================================ deliverables


def test_set_deliverable_state_updates_fields_and_reports_what_changed(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    person = make_person(session)
    item = deliverable_id(conn, instance, "נתונים גולמיים")
    diff = wf.set_deliverable_state(session, item, "draft", note="גרסה ראשונה", version_label="v0.1", owner_person_id=person,
                                    due_date="2026-06-30")
    assert diff == {"status": ("missing", "draft"), "version_label": (None, "v0.1"), "owner_person_id": (None, person),
                    "due_date": (None, "2026-06-30"), "notes": (None, "גרסה ראשונה")}
    state = next(d for d in wf.instance_summary(conn, instance).deliverables if d.id == item)
    assert (state.status, state.version_label, state.owner_person_id, state.due_date, state.notes) == (
        "draft", "v0.1", person, "2026-06-30", "גרסה ראשונה")
    # an omitted keyword is left alone, None clears
    assert wf.set_deliverable_state(session, item, "submitted") == {"status": ("draft", "submitted")}
    assert wf.set_deliverable_state(session, item, "submitted", note=None, due_date=None) == {
        "notes": ("גרסה ראשונה", None), "due_date": ("2026-06-30", None)}
    digest = db_digest(conn)
    assert wf.set_deliverable_state(session, item, "submitted") == {}  # nothing differs: nothing is written
    assert db_digest(conn) == digest
    events = [e for e in wf.list_events(conn, instance) if e.kind == "deliverable"]
    assert [e.subkind for e in events] == ["draft", "submitted", "updated"]  # the last one only changed the details
    assert all(e.actor == "בודק" for e in events)
    assert "נתונים גולמיים" in events[0].message() and "טיוטה" in events[0].message()
    assert counts(conn, "transition_event")["transition_event"] == 1  # a deliverable change never moves a stage
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s1"


def test_set_deliverable_state_refuses_bad_values(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    item = deliverable_id(conn, instance, "נתונים גולמיים")
    for bad in ("done", "", None, "ACCEPTED", 1):
        with refuses("invalid_value"):
            wf.set_deliverable_state(session, item, bad)
    for bad in (True, "1", None, 1.5):
        with refuses("invalid_value"):
            wf.set_deliverable_state(session, bad, "draft")
    with refuses("entity_not_found"):
        wf.set_deliverable_state(session, 999_999, "draft")
    with refuses("entity_not_found"):
        wf.set_deliverable_state(session, 2**70, "draft")
    with refuses("bad_date"):
        wf.set_deliverable_state(session, item, "draft", due_date="30/06/2026")
    with refuses("too_long"):
        wf.set_deliverable_state(session, item, "draft", version_label="א" * 201)
    with refuses("too_long"):
        wf.set_deliverable_state(session, item, "draft", note="א" * 5001)
    with refuses("entity_not_found"):
        wf.set_deliverable_state(session, item, "draft", owner_person_id=999_999)
    with refuses("archived_ref"):
        wf.set_deliverable_state(session, item, "draft", owner_person_id=make_person(session, archived=True))
    with refuses("invalid_value"):
        wf.set_deliverable_state(session, item, "draft", owner_person_id="3")
    assert conn.execute("SELECT status FROM deliverable_instance WHERE id = ?", (item,)).fetchone()[0] == "missing"


def test_deliverables_can_be_prepared_and_completed_late_but_not_after_the_visit_was_replaced(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    later = deliverable_id(conn, instance, "דוח סיכום")
    wf.set_deliverable_state(session, later, "draft")  # a pending visit: prepared in advance
    plan = deliverable_id(conn, instance, "מסמך תכנון")
    walk(session, spec, instance, task, "s3")
    wf.set_deliverable_state(session, plan, "accepted", note="אושר באיחור")  # a completed visit: a late delivery
    walk(session, spec, instance, task, "s7")
    wf.transition(session, instance, spec.tr("s7", "s2"))  # sends s2 back: visit 1 is superseded, visit 2 is active
    with refuses("stage_not_open"):
        wf.set_deliverable_state(session, plan, "missing")  # the old visit is history now
    fresh = deliverable_id(conn, instance, "מסמך תכנון")
    assert fresh != plan
    wf.set_deliverable_state(session, fresh, "draft")


def test_na_counts_as_delivered_and_optional_deliverables_never_block(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    deliver(session, instance, "מסמך תכנון", "na")
    decide(session, instance, "אישור תכנון")
    assert option(conn, instance, "s3").ready
    optional = deliverable_id(conn, instance, "יומן הרצה")
    assert conn.execute("SELECT status FROM deliverable_instance WHERE id = ?", (optional,)).fetchone()[0] == "missing"


def test_deliverables_are_refused_for_closed_instances(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    item = deliverable_id(conn, instance, "נתונים גולמיים")
    wf.hold_instance(session, instance)
    wf.set_deliverable_state(session, item, "draft")  # allowed while on hold
    wf.resume_instance(session, instance)
    wf.cancel_instance(session, instance)
    with refuses("instance_bad_status"):
        wf.set_deliverable_state(session, item, "submitted")


# ================================================================================================ hold, resume, cancel, complete


def _work_tables(conn):
    return table_digest(conn, "stage_instance", "gate_decision", "deliverable_instance", "step")


def test_hold_resume_and_cancel_change_only_the_instance_status(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s3")
    before = _work_tables(conn)
    hold = wf.hold_instance(session, instance, reason="ממתינים לציוד")
    summary = wf.instance_summary(conn, instance)
    assert (summary.status, summary.current_stage.stage_key, summary.current_stage.status) == ("on_hold", "s3", "active")
    assert summary.next_transitions == () and summary.time_in_stage is not None
    assert _work_tables(conn) == before  # no stage, gate, deliverable or step was touched
    event = conn.execute("SELECT * FROM transition_event WHERE id = ?", (hold,)).fetchone()
    assert (event["kind"], event["from_stage_key"], event["to_stage_key"], event["reason"], event["actor_label"]) == (
        "hold", "s3", None, "ממתינים לציוד", "בודק")
    with refuses("instance_bad_status"):
        wf.hold_instance(session, instance)
    wf.resume_instance(session, instance, reason="הציוד הגיע")
    assert wf.instance_summary(conn, instance).status == "active" and _work_tables(conn) == before
    assert [o.target.stage_key for o in wf.available_transitions(conn, instance)] == ["s4", "s5"]
    with refuses("instance_bad_status"):
        wf.resume_instance(session, instance)
    wf.hold_instance(session, instance)
    cancel = wf.cancel_instance(session, instance, reason="הפרויקט בוטל")
    summary = wf.instance_summary(conn, instance)
    assert summary.status == "cancelled" and summary.ended_at and summary.current_stage.status == "active"
    assert _work_tables(conn) == before and summary.next_transitions == () and summary.time_in_stage is None
    assert conn.execute("SELECT kind, reason FROM transition_event WHERE id = ?", (cancel,)).fetchone()[:] == (
        "cancel", "הפרויקט בוטל")
    for call in (wf.hold_instance, wf.resume_instance, wf.cancel_instance, wf.complete_instance):
        with refuses("instance_bad_status"):
            call(session, instance)
    assert [e.subkind for e in wf.list_events(conn, instance) if e.kind == "status"] == ["hold", "resume", "hold", "cancel"]


def test_complete_instance_needs_the_terminal_stage_and_its_prerequisites(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    with refuses("transition_not_allowed"):  # not at a terminal stage
        wf.complete_instance(session, instance)
    walk(session, spec, instance, task, "s8")
    with pytest.raises(wf.PrerequisitesUnmet) as info:
        wf.complete_instance(session, instance)
    assert [u.kind for u in info.value.unmet] == ["deliverable"] and "דוח סיכום" in info.value.user_message()
    wf.hold_instance(session, instance)
    with refuses("instance_bad_status"):
        wf.complete_instance(session, instance)
    wf.resume_instance(session, instance)
    deliver(session, instance, "דוח סיכום", "submitted")
    event = wf.complete_instance(session, instance, reason="הניסוי הסתיים")
    summary = wf.instance_summary(conn, instance)
    assert (summary.status, summary.terminal_reached, summary.current_stage.stage_key) == ("completed", True, "s8")
    assert summary.current_stage.status == "completed" and summary.ended_at
    assert conn.execute("SELECT reason FROM transition_event WHERE id = ?", (event,)).fetchone()[0] == "הניסוי הסתיים"
    with refuses("instance_bad_status"):
        wf.complete_instance(session, instance)
    with refuses("instance_bad_status"):
        wf.hold_instance(session, instance)
    with refuses("instance_bad_status"):
        wf.cancel_instance(session, instance)
    with refuses("instance_bad_status"):
        decide(session, instance, "מוכנות לסגירה", "revoked")
    assert wf.instance_summary(conn, instance).blocked_gates == ()


def test_reasons_are_trimmed_and_bounded(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    event = wf.hold_instance(session, instance, reason="  ממתינים  ")
    assert conn.execute("SELECT reason FROM transition_event WHERE id = ?", (event,)).fetchone()[0] == "ממתינים"
    wf.resume_instance(session, instance, reason="   ")
    assert conn.execute("SELECT reason FROM transition_event ORDER BY id DESC").fetchone()[0] is None
    with refuses("too_long"):
        wf.hold_instance(session, instance, reason="א" * 2001)
    assert wf.instance_summary(conn, instance).status == "active"


def test_the_actor_is_recorded_and_a_blank_actor_is_refused(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    session.actor = "ד״ר כהן"
    wf.hold_instance(session, instance)
    assert conn.execute("SELECT actor_label FROM transition_event ORDER BY id DESC").fetchone()[0] == "ד״ר כהן"
    assert conn.execute("SELECT actor_label FROM audit_log WHERE operation = 'instance_held'").fetchone()[0] == "ד״ר כהן"
    session.actor = "   "
    task = make_task(session, spec)
    before = db_digest(conn)
    for call in (lambda: wf.resume_instance(session, instance), lambda: wf.hold_instance(session, instance),
                 lambda: wf.start_instance(session, "task", task, definition_id=spec.definition_id),
                 lambda: wf.decide_gate(session, instance, spec.gates["plan_approval"], "approved"),
                 lambda: wf.cancel_instance(session, instance)):
        with refuses("actor_required"):
            call()
    assert db_digest(conn) == before
    assert wf.instance_summary(conn, instance).status == "on_hold"


# ================================================================================================ history


def test_the_history_merges_every_source_in_time_order(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    wf.hold_instance(session, instance, reason="הפסקה קצרה")
    wf.resume_instance(session, instance)
    walk(session, spec, instance, task, "s3")
    events = wf.list_events(conn, instance)
    kinds = [(e.kind, e.subkind) for e in events]
    assert kinds[0] == ("transition", "start") and ("status", "hold") in kinds and ("status", "resume") in kinds
    assert ("gate", "approved") in kinds and ("deliverable", "accepted") in kinds and ("transition", "advance") in kinds
    assert [e.occurred_at for e in events] == sorted(e.occurred_at for e in events)
    for event in events:
        assert event.actor == "בודק" and "{" not in event.message() and event.message()
        assert event.occurred_at.endswith("Z")
    start, hold = events[0], events[1]
    assert start.message() == "התהליך התחיל בשלב הגדרה" and start.stage_key == "s1" and start.reason is None
    assert hold.message() == "העברה להמתנה (שלב: הגדרה)" and hold.reason == "הפסקה קצרה"
    advance = next(e for e in events if e.subkind == "advance")
    assert advance.message().startswith("התקדמות: מהשלב הגדרה אל השלב תכנון") and advance.ref_id
    approval = next(e for e in events if e.subkind == "approved")
    assert approval.message() == "אושר: אישור תכנון (שלב: תכנון)"
    accepted = next(e for e in events if e.kind == "deliverable")
    assert accepted.message() == "תוצר מסמך תכנון (שלב: תכנון): אושר" and accepted.ref_id


def test_the_history_of_a_project_and_of_an_empty_instance(session, spec):
    conn = session.conn
    instance, project = _begin(session, spec, "project")
    events = wf.list_events(conn, instance)
    assert [(e.kind, e.subkind) for e in events] == [("transition", "start")]
    ro = open_readonly(session)
    try:
        assert wf.list_events(ro.conn, instance) == events
    finally:
        ro.close()


# ================================================================================================ guarantees


def test_every_mutator_refuses_a_read_only_session(ro_session):
    calls = {
        "start_instance": lambda: wf.start_instance(ro_session, "task", 1, definition_id=1),
        "transition": lambda: wf.transition(ro_session, 1, 1),
        "complete_instance": lambda: wf.complete_instance(ro_session, 1),
        "hold_instance": lambda: wf.hold_instance(ro_session, 1),
        "resume_instance": lambda: wf.resume_instance(ro_session, 1),
        "cancel_instance": lambda: wf.cancel_instance(ro_session, 1),
        "decide_gate": lambda: wf.decide_gate(ro_session, 1, 1, "approved"),
        "set_deliverable_state": lambda: wf.set_deliverable_state(ro_session, 1, "draft"),
        "apply_migration": lambda: workflow_migration.apply_migration(ro_session, 1, None, reason="x"),
        "set_stage_details": lambda: wf.set_stage_details(ro_session, 1, notes="x"),
    }
    assert set(wf.MUTATORS) == set(calls)  # a new mutator without a read-only test fails here
    assert set(workflow_runtime.MUTATORS) <= set(calls)
    for name, call in calls.items():
        with pytest.raises(ReadOnlyWorkspace):
            call()
        assert name in wf.MUTATORS
    assert counts(ro_session.conn, "workflow_instance", "transition_event", "audit_log")["workflow_instance"] == 0


def test_a_read_only_session_with_data_reads_and_refuses_to_write(session, spec):
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    ro = open_readonly(session)
    try:
        digest = db_digest(ro.conn)
        assert wf.instance_summary(ro.conn, instance).current_stage.stage_key == "s2"
        for call in (lambda: wf.hold_instance(ro, instance), lambda: decide(ro, instance, "אישור תכנון"),
                     lambda: wf.transition(ro, instance, spec.tr("s2", "s3"))):
            with pytest.raises(ReadOnlyWorkspace):
                call()
        assert db_digest(ro.conn) == digest
    finally:
        ro.close()


def test_failures_midway_leave_nothing_behind(session, spec, monkeypatch):
    conn = session.conn
    instance, task = _begin(session, spec)
    walk(session, spec, instance, task, "s2")
    deliver(session, instance, "מסמך תכנון", "submitted")
    gate = _gate_id(conn, instance, "אישור תכנון")

    def boom(*args, **kwargs):
        raise RuntimeError("forced failure")

    digest = db_digest(conn)
    # transition: the visits are already changed and the override decision is already written when the event fails
    with monkeypatch.context() as patch:
        patch.setattr(w, "insert_event", boom)
        with pytest.raises(RuntimeError):
            wf.transition(session, instance, spec.tr("s2", "s3"), override_gate_ids=[gate], override_reason="סיבה")
    assert db_digest(conn) == digest
    with monkeypatch.context() as patch:  # ... and when the AUDIT row fails after everything else was written
        patch.setattr(session, "record", boom)
        with pytest.raises(RuntimeError):
            wf.transition(session, instance, spec.tr("s2", "s3"), override_gate_ids=[gate], override_reason="סיבה")
    assert db_digest(conn) == digest
    with monkeypatch.context() as patch:
        patch.setattr(w, "touch_instance", boom)
        for call in (lambda: wf.decide_gate(session, instance, gate, "approved"),
                     lambda: wf.set_deliverable_state(session, deliverable_id(conn, instance, "מסמך תכנון"), "accepted"),
                     lambda: wf.hold_instance(session, instance)):
            with pytest.raises(RuntimeError):
                call()
    assert db_digest(conn) == digest
    with monkeypatch.context() as patch:
        patch.setattr(session, "record", boom)
        for call in (lambda: wf.decide_gate(session, instance, gate, "approved"),
                     lambda: wf.set_deliverable_state(session, deliverable_id(conn, instance, "מסמך תכנון"), "accepted"),
                     lambda: wf.cancel_instance(session, instance)):
            with pytest.raises(RuntimeError):
                call()
    assert db_digest(conn) == digest
    # the same calls work once the failure is gone: nothing was left half-done
    wf.transition(session, instance, spec.tr("s2", "s3"), override_gate_ids=[gate], override_reason="סיבה")
    assert wf.instance_summary(conn, instance).current_stage.stage_key == "s3"


def test_a_failed_start_leaves_no_instance_no_steps_no_audit_rows(session, spec, monkeypatch):
    conn = session.conn
    task = make_task(session, spec)
    digest = db_digest(conn)

    def boom(*args, **kwargs):
        raise RuntimeError("forced failure")

    for name in ("insert_event", "insert_deliverables", "insert_step", "insert_visit"):
        with monkeypatch.context() as patch:
            patch.setattr(w, name, boom)
            with pytest.raises(RuntimeError):
                wf.start_instance(session, "task", task, definition_id=spec.definition_id)
        assert db_digest(conn) == digest, name
    assert wf.find_instance(conn, "task", task) is None
    assert wf.start_instance(session, "task", task, definition_id=spec.definition_id)


def test_the_database_keeps_the_history_append_only_and_the_pin_fixed(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    fill(session, "task", task, spec)
    wf.transition(session, instance, spec.tr("s1", "s2"))
    for sql in ("UPDATE transition_event SET reason = 'changed'", "DELETE FROM transition_event",
                "UPDATE transition_event SET id = id + 100"):
        with pytest.raises(sqlite3.IntegrityError, match="history_append_only|id_immutable"):
            conn.execute(sql)
    with pytest.raises(sqlite3.IntegrityError, match="history_append_only"):
        conn.execute("INSERT OR REPLACE INTO transition_event (id, instance_id, kind, occurred_at, actor_label) "
                     "VALUES (1, ?, 'hold', ?, 'x')", (instance, store.now()))
    # the pin cannot move without a migration row, and a published version is immutable
    v2 = wd.ensure_draft(session, spec.definition_id)
    wd.publish_draft(session, spec.definition_id)
    with pytest.raises(sqlite3.IntegrityError, match="migration_required"):
        conn.execute("UPDATE workflow_instance SET version_id = ? WHERE id = ?", (v2, instance))
    with pytest.raises(sqlite3.IntegrityError, match="version_immutable"):
        conn.execute("UPDATE stage_def SET name = 'שם אחר' WHERE id = ?", (stage_in(conn, spec.version_id, "s3"),))
    with pytest.raises(sqlite3.IntegrityError, match="version_immutable"):
        conn.execute("DELETE FROM gate_def WHERE id = ?", (spec.gates["plan_approval"],))
    with pytest.raises(sqlite3.IntegrityError):  # an instance with history cannot be deleted
        conn.execute("DELETE FROM workflow_instance WHERE id = ?", (instance,))
    assert wf.instance_summary(conn, instance).version_id == spec.version_id


def test_a_stage_instance_can_only_follow_its_own_version_and_key(session, spec):
    conn = session.conn
    instance, task = _begin(session, spec)
    wd.ensure_draft(session, spec.definition_id)
    wd.publish_draft(session, spec.definition_id)
    visit = conn.execute("SELECT id FROM stage_instance WHERE instance_id = ? AND stage_key = 's2'", (instance,)).fetchone()[0]
    newer_stage = int(conn.execute(
        "SELECT sd.id FROM stage_def sd JOIN workflow_version v ON v.id = sd.version_id "
        "WHERE v.definition_id = ? AND v.status = 'published' AND sd.stage_key = 's2'", (spec.definition_id,)).fetchone()[0])
    with pytest.raises(sqlite3.IntegrityError, match="stage_version_mismatch"):
        conn.execute("UPDATE stage_instance SET stage_def_id = ? WHERE id = ?", (newer_stage, visit))
    with pytest.raises(sqlite3.IntegrityError, match="stage_key_mismatch"):
        conn.execute("UPDATE stage_instance SET stage_key = 's3' WHERE id = ?", (visit,))


# ================================================================================================ scale


def test_two_hundred_instances_stay_fast_and_independent(session, spec):
    conn = session.conn
    started = time.perf_counter()
    instances = []
    for _ in range(200):
        task = make_task(session, spec)
        instances.append((wf.start_instance(session, "task", task, definition_id=spec.definition_id), task))
    created = time.perf_counter() - started
    assert counts(conn, "workflow_instance", "stage_instance", "deliverable_instance", "step") == {
        "workflow_instance": 200, "stage_instance": 1600, "deliverable_instance": 800, "step": 1400}
    for instance, task in instances[::40]:
        fill(session, "task", task, spec)
        wf.transition(session, instance, spec.tr("s1", "s2"))
    read_started = time.perf_counter()
    summaries = [wf.instance_summary(conn, instance) for instance, _ in instances]
    reading = time.perf_counter() - read_started
    assert [s.current_stage.stage_key for s in summaries].count("s2") == 5
    assert [s.current_stage.stage_key for s in summaries].count("s1") == 195
    assert len({s.instance_id for s in summaries}) == 200
    # generous bounds: this guards against accidental quadratic behaviour, not against a slow disk
    assert created < 60 and reading < 30, (created, reading)
    assert wf.find_instance(conn, "task", instances[-1][1]) == instances[-1][0]


# ================================================================================================ catalog


MODULES = ("workflow_runtime", "workflow_runtime_read", "workflow_runtime_write", "workflow_runtime_preview",
           "workflow_runtime_events", "workflow_runtime_model", "workflow_migration")
CORE = Path(workflow_runtime.__file__).parent


def _source(name: str) -> str:
    return (CORE / f"{name}.py").read_text(encoding="utf-8")


def _string_args(call: ast.Call) -> list[str]:
    return [a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]


def _error_codes() -> set[str]:
    """Every code the engine raises: ``ValidationError("code")``, ``code = "..."`` classes and ``refusal = "..."``."""
    codes: set[str] = set()
    for name in MODULES:
        source = _source(name)
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "ValidationError":
                codes.update(_string_args(node)[:1])
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                if any(getattr(target, "id", "") == "code" for target in node.targets):
                    codes.add(node.value.value)
        codes.update(re.findall(r'refusal = "([a-z_]+)"', source))
    return codes


def test_every_error_code_the_engine_raises_has_a_hebrew_message():
    codes = _error_codes()
    assert {"instance_exists", "transition_not_allowed", "gate_not_overridable", "override_reason_required",
            "version_not_published", "stage_not_optional", "migration_blocked", "prerequisites_unmet",
            "reason_required", "instance_bad_status", "stage_not_open", "migration_plan_stale"} <= codes
    placeholders = {"status": "פעיל", "gate": "שער", "stage": "שלב", "field": "שדה", "entity": "משימה", "id": 1,
                    "limit": 5, "count": 2}
    for code in sorted(codes):
        assert has_key(f"error.{code}"), code
        message = t(f"error.{code}", **placeholders)
        assert message and "{" not in message, code


def _recorded_operations() -> set[str]:
    """The audit operations the engine writes: ``record(kind, id, "<op>", ...)``, ``operation="<op>"`` and the
    ``instance_*`` constants handed to the status helper."""
    found: set[str] = set()
    for name in MODULES:
        for node in ast.walk(ast.parse(_source(name))):
            if not isinstance(node, ast.Call):
                continue
            callee = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if callee == "record" and len(node.args) >= 3 and isinstance(node.args[2], ast.Constant):
                found.add(node.args[2].value)
            found.update(k.value.value for k in node.keywords if k.arg == "operation" and isinstance(k.value, ast.Constant))
            if callee == "_change_status":
                found.update(a.value for a in node.args if isinstance(a, ast.Constant) and str(a.value).startswith("instance_"))
    return found


def test_every_audit_operation_and_status_label_exists():
    recorded = _recorded_operations()
    assert {"instance_started", "instance_transition", "instance_gate_decided", "instance_migrated",
            "instance_deliverable_updated", "instance_held", "instance_resumed", "instance_cancelled",
            "instance_completed", "instance_steps_created"} <= recorded
    for operation in sorted(recorded):
        assert has_key(f"audit.op.{operation}"), operation
    step_ops = set(re.findall(r'"(instance_steps_[a-z]+)"', _source("workflow_runtime")))
    labelled = {key[len("audit.op."):] for key in STRINGS if key.startswith("audit.op.instance_")}
    assert step_ops <= labelled
    assert labelled == recorded | step_ops  # no label without an operation behind it
    for status in ("active", "on_hold", "completed", "cancelled"):
        assert t(f"wfrt.instance_status.{status}")
    for status in ("pending", "active", "completed", "skipped", "returned", "superseded"):
        assert t(f"wfrt.stage_status.{status}")
    for state in ("pending", "approved", "satisfied", "rejected", "revoked", "overridden"):
        assert t(f"wfrt.gate_state.{state}")
    for decision in ("approved", "satisfied", "rejected", "revoked", "overridden"):
        assert t(f"wfrt.decision.{decision}")
    for state in ("missing", "draft", "submitted", "accepted", "na"):
        assert t(f"wfrt.deliverable_state.{state}")
    for kind in ("start", "advance", "skip", "branch", "rework", "reopen", "hold", "resume", "complete", "cancel"):
        assert t(f"wfrt.event_kind.{kind}")
    for kind in ("required_field", "steps_open", "gate", "deliverable"):
        assert t(f"wfrt.unmet_kind.{kind}")
    for category in ("completion", "approval", "deliverable"):
        assert t(f"wfrt.category.{category}")
    for note in ("no_start", "no_duration", "workdays_unknown", "out_of_range"):
        assert t(f"wfrt.dates_note.{note}")
    for relation in ("before_current", "after_current", "unknown"):
        assert t(f"wfrt.relation.{relation}")
