"""Task steps (``core/steps.py``): the checklist, its states and fractions, soft removal (scope history), ordering,
the progress consequences, and every refusal path."""

from __future__ import annotations

import math
import sqlite3

import pytest
from helpers_work import (
    Boom,
    add_steps,
    assert_caches_fresh,
    audit_changes,
    audit_ops,
    audit_rows,
    count,
    db_fingerprint,
    explode_in,
    file_sha256,
    person,
    progress_rows,
    project,
    project_pct,
    refuses,
    task,
    task_pct,
)

from researchmanager.core import steps, tasks, work_progress
from researchmanager.errors import ReadOnlyWorkspace

# ------------------------------------------------------------------------------------------------ adding


def test_a_step_needs_only_a_name_and_starts_open_at_the_end(session):
    task_id = task(session)
    first = steps.add_step(session, task_id, "הכנת הציוד")
    second = steps.add_step(session, task_id, "ביצוע המדידה")
    rows = steps.list_steps(session.conn, task_id)
    assert [(r.id, r.position, r.state, r.fraction, r.weight) for r in rows] == [
        (first, 1, "open", 0.0, None),
        (second, 2, "open", 0.0, None),
    ]
    assert rows[0].uid and rows[0].created_at and not rows[0].removed and rows[0].counts


def test_a_step_can_be_inserted_at_a_position_and_positions_stay_dense(session):
    task_id = task(session)
    a, b, c = (steps.add_step(session, task_id, name) for name in ("א", "ב", "ג"))
    middle = steps.add_step(session, task_id, "באמצע", position=2)
    steps.add_step(session, task_id, "ראשון", position=1)
    far = steps.add_step(session, task_id, "רחוק", position=500)  # clamped to the end
    listed = steps.list_steps(session.conn, task_id)
    assert [r.name for r in listed] == ["ראשון", "א", "באמצע", "ב", "ג", "רחוק"]
    assert [r.position for r in listed] == [1, 2, 3, 4, 5, 6]
    assert (a, b, c, middle, far) == tuple(sorted((a, b, c, middle, far)))


def test_all_step_fields_are_stored_clean(session):
    task_id = task(session)
    assignee = person(session)
    step_id = steps.add_step(
        session, task_id, "  בדיקת‏   איכות ‏", description="  תיאור\r\nשורה שנייה ", weight=2.5,
        assignee_id=assignee, start_date="2026-03-01", due_date="2026-03-09", notes="הערה", stage_key="exec_1",
    )
    row = steps.get_step(session.conn, step_id)
    assert row.name == "בדיקת איכות"
    assert row.description == "תיאור\nשורה שנייה"
    assert (row.weight, row.assignee_id, row.start_date, row.due_date, row.stage_key) == (2.5, assignee, "2026-03-01", "2026-03-09", "exec_1")
    assert row.assignee_name


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"name": ""}, "required"),
        ({"name": "   "}, "required"),
        ({"name": "‏‎"}, "required"),
        ({"name": "x" * 301}, "too_long"),
        ({"name": "שורה\x00שבורה"}, "invalid_value"),
        ({"name": 5}, "invalid_value"),
        ({"weight": 0}, "invalid_value"),
        ({"weight": -1}, "invalid_value"),
        ({"weight": math.nan}, "invalid_value"),
        ({"weight": math.inf}, "invalid_value"),
        ({"weight": 1e15}, "invalid_value"),
        ({"weight": True}, "invalid_value"),
        ({"weight": "2"}, "invalid_value"),
        ({"start_date": "2026-13-01"}, "bad_date"),
        ({"due_date": "01/02/2026"}, "bad_date"),
        ({"due_date": "2026-W01-1"}, "bad_date"),
        ({"stage_key": "Bad Key"}, "invalid_value"),
        ({"stage_key": "x"}, "invalid_value"),
        ({"stage_key": 7}, "invalid_value"),
        ({"position": 0}, "invalid_value"),
        ({"position": True}, "invalid_value"),
        ({"position": "2"}, "invalid_value"),
        ({"assignee_id": 987654}, "entity_not_found"),
        ({"assignee_id": "3"}, "invalid_value"),
    ],
)
def test_add_step_refuses_bad_values_and_writes_nothing(session, kwargs, code):
    task_id = task(session)
    kwargs = {"name": "צעד", **kwargs}
    name = kwargs.pop("name")
    before = db_fingerprint(session.conn)
    with refuses(code):
        steps.add_step(session, task_id, name, **kwargs)
    assert db_fingerprint(session.conn) == before


def test_an_archived_assignee_is_refused_for_a_new_link(session):
    task_id = task(session)
    gone = person(session, archived=True)
    with refuses("archived_ref"):
        steps.add_step(session, task_id, "צעד", assignee_id=gone)


def test_steps_of_an_archived_or_unknown_task_are_refused(session):
    task_id = task(session)
    step_id = steps.add_step(session, task_id, "צעד")
    tasks.archive_task(session, task_id)
    with refuses("item_archived"):
        steps.add_step(session, task_id, "צעד נוסף")
    with refuses("item_archived"):
        steps.set_step_state(session, step_id, "done")
    with refuses("item_archived"):
        steps.update_step(session, step_id, {"name": "אחר"})
    with refuses("item_archived"):
        steps.remove_step(session, step_id)
    with refuses("item_archived"):
        steps.reorder_steps(session, task_id, [step_id])
    with refuses("entity_not_found"):
        steps.add_step(session, 987654, "צעד")
    with refuses("entity_not_found"):
        steps.list_steps(session.conn, 987654)
    with refuses("entity_not_found"):
        steps.get_step(session.conn, 987654)
    assert [r.name for r in steps.list_steps(session.conn, task_id)] == ["צעד"]  # reads still work


def test_add_steps_is_all_or_nothing(session):
    task_id = task(session)
    ids = steps.add_steps(session, task_id, ["א", "ב", "ג"])
    assert [r.id for r in steps.list_steps(session.conn, task_id)] == ids
    before = db_fingerprint(session.conn)
    with refuses("required"):
        steps.add_steps(session, task_id, ["ד", "   ", "ו"])
    assert db_fingerprint(session.conn) == before
    for bad in ([], "אבג", None, ["x"] * 501):
        with refuses("invalid_value"):
            steps.add_steps(session, task_id, bad)
    assert db_fingerprint(session.conn) == before


# ------------------------------------------------------------------------------------------------ states and progress


def test_done_sets_fraction_and_completion_and_reopening_clears_them(session):
    task_id = task(session)
    step_id = steps.add_step(session, task_id, "צעד")
    result = steps.set_step_state(session, step_id, "done")
    assert set(result.changed) == {"state", "fraction", "completed_at"}
    row = steps.get_step(session.conn, step_id)
    assert (row.state, row.fraction) == ("done", 1.0) and row.completed_at
    steps.set_step_state(session, step_id, "open")
    row = steps.get_step(session.conn, step_id)
    assert (row.state, row.fraction, row.completed_at) == ("open", 0.0, None)


def test_setting_the_same_state_changes_nothing_and_audits_nothing(session):
    task_id = task(session)
    step_id = steps.add_step(session, task_id, "צעד")
    steps.set_step_state(session, step_id, "done")
    before = db_fingerprint(session.conn)
    assert steps.set_step_state(session, step_id, "done").changed == {}
    assert db_fingerprint(session.conn) == before


def test_completion_time_of_a_done_step_is_kept_when_it_is_confirmed_again(session):
    task_id = task(session)
    step_id = steps.add_step(session, task_id, "צעד")
    steps.set_step_state(session, step_id, "done")
    first = steps.get_step(session.conn, step_id).completed_at
    steps.set_step_state(session, step_id, "done", fraction=1.0)
    assert steps.get_step(session.conn, step_id).completed_at == first


@pytest.mark.parametrize("state", ["", "DONE", "completed", None, 1, ["done"]])
def test_unknown_step_states_are_refused(session, state):
    step_id = steps.add_step(session, task(session), "צעד")
    with refuses("invalid_value"):
        steps.set_step_state(session, step_id, state)


def test_equal_steps_ignore_partial_credit_and_not_applicable_steps_leave_the_denominator(session):
    task_id = task(session, progress_mode="equal_steps")
    ids = add_steps(session, task_id, 4)
    steps.set_step_state(session, ids[0], "done")
    assert task_pct(session.conn, task_id) == pytest.approx(25.0)
    steps.set_step_state(session, ids[1], "na")
    assert task_pct(session.conn, task_id) == pytest.approx(100 / 3)  # 1 of the 3 applicable steps
    row = session.conn.execute("SELECT progress_num, progress_den FROM task WHERE id = ?", (task_id,)).fetchone()
    assert (row[0], row[1]) == (1, 3)
    steps.set_step_state(session, ids[1], "open")
    assert task_pct(session.conn, task_id) == pytest.approx(25.0)


def test_partial_completion_is_allowed_only_in_weighted_mode(session):
    equal = task(session, progress_mode="equal_steps")
    auto = task(session)
    for task_id in (equal, auto):
        step_id = steps.add_step(session, task_id, "צעד")
        with refuses("fraction_not_allowed"):
            steps.set_step_state(session, step_id, "open", fraction=0.5)
        assert steps.get_step(session.conn, step_id).fraction == 0.0


def test_weighted_steps_with_partial_completion(session):
    task_id = task(session, progress_mode="weighted_steps")
    heavy = steps.add_step(session, task_id, "כבד", weight=3.0)
    light = steps.add_step(session, task_id, "קל", weight=1.0)
    assert task_pct(session.conn, task_id) == 0.0
    steps.set_step_state(session, heavy, "open", fraction=0.5)
    assert task_pct(session.conn, task_id) == pytest.approx(37.5)
    row = session.conn.execute("SELECT progress_partial, progress_basis_txt FROM task WHERE id = ?", (task_id,)).fetchone()
    assert (row[0], row[1]) == (1, "weighted_steps")  # the label can say that partial completion is included
    steps.set_step_state(session, light, "done")
    assert task_pct(session.conn, task_id) == pytest.approx(62.5)
    steps.set_step_state(session, heavy, "done")
    assert task_pct(session.conn, task_id) == 100.0
    assert session.conn.execute("SELECT progress_partial FROM task WHERE id = ?", (task_id,)).fetchone()[0] == 0
    # changing a weight recomputes
    steps.update_step(session, heavy, {"weight": 1.0})
    steps.set_step_state(session, heavy, "open")
    assert task_pct(session.conn, task_id) == pytest.approx(50.0)
    assert_caches_fresh(session.conn)


@pytest.mark.parametrize(
    ("state", "fraction"),
    [("open", 1.0), ("open", -0.1), ("open", math.nan), ("open", math.inf), ("open", True), ("open", "0.5"),
     ("done", 0.5), ("done", 0.0), ("na", 0.5), ("na", 1.0)],
)
def test_fraction_rules_per_state(session, state, fraction):
    task_id = task(session, progress_mode="weighted_steps")
    step_id = steps.add_step(session, task_id, "צעד")
    before = db_fingerprint(session.conn)
    with refuses("invalid_value"):
        steps.set_step_state(session, step_id, state, fraction=fraction)
    assert db_fingerprint(session.conn) == before


def test_na_and_done_clear_partial_credit_and_reopening_resets_it(session):
    task_id = task(session, progress_mode="weighted_steps")
    step_id = steps.add_step(session, task_id, "צעד")
    steps.set_step_state(session, step_id, "open", fraction=0.4)
    steps.set_step_state(session, step_id, "na")
    assert steps.get_step(session.conn, step_id).fraction == 0.0
    steps.set_step_state(session, step_id, "open", fraction=0.4)
    steps.set_step_state(session, step_id, "open", fraction=0.7)  # a different fraction on an open step is a change
    assert steps.get_step(session.conn, step_id).fraction == pytest.approx(0.7)
    steps.set_step_state(session, step_id, "done")
    steps.set_step_state(session, step_id, "open")
    assert steps.get_step(session.conn, step_id).fraction == 0.0


def test_the_schema_itself_refuses_a_done_step_with_a_partial_fraction(session):
    step_id = steps.add_step(session, task(session), "צעד")
    with pytest.raises(sqlite3.IntegrityError):
        session.conn.execute("UPDATE step SET state = 'done', fraction = 0.5 WHERE id = ?", (step_id,))
    with pytest.raises(sqlite3.IntegrityError):
        session.conn.execute("UPDATE step SET state = 'open', fraction = 1 WHERE id = ?", (step_id,))


def test_a_task_completed_with_open_steps_is_a_reported_contradiction_never_fixed(session):
    task_id = task(session)
    steps.add_step(session, task_id, "צעד")
    tasks.set_state(session, task_id, "completed")
    assert "completed_open_steps" in work_progress.task_progress_of(session.conn, task_id).issues
    steps.add_step(session, task_id, "צעד נוסף")  # a completed task may still get steps
    assert count(session.conn, "step", "task_id = ? AND state = 'open'", (task_id,)) == 2
    assert tasks.get_task(session.conn, task_id).state == "completed"
    assert task_pct(session.conn, task_id) == 100.0


def test_step_progress_reaches_the_project_in_the_same_transaction(session):
    pid = project(session)
    task_id = task(session, project_id=pid)
    other = task(session, project_id=pid)
    ids = add_steps(session, task_id, 2)
    assert project_pct(session.conn, pid) == 0.0
    steps.set_step_state(session, ids[0], "done")
    steps.set_step_state(session, ids[1], "done")
    tasks.set_state(session, other, "completed")
    assert project_pct(session.conn, pid) == 100.0
    assert_caches_fresh(session.conn)


# ------------------------------------------------------------------------------------------------ scope history


def test_scope_changes_are_audited_as_such_and_explain_the_progress_history(session):
    task_id = task(session)
    first = steps.add_step(session, task_id, "ראשון")
    second = steps.add_step(session, task_id, "שני")
    steps.set_step_state(session, first, "done")
    steps.set_step_state(session, second, "na")  # scope change: leaves the denominator
    steps.remove_step(session, first)
    steps.restore_step(session, first)
    steps.set_step_state(session, second, "open")
    ops = audit_ops(session.conn, "task", task_id)
    assert ops == [
        "task_created", "step_added", "step_added", "step_state_changed", "step_scope_changed",
        "step_removed", "step_restored", "step_scope_changed",
    ]
    notes = [r["note"] for r in progress_rows(session.conn, "task", task_id)]
    assert "step_added" in notes and "step_scope" in notes and "step_removed" in notes and "step_restored" in notes
    # the removal row says what was removed, with its state: the history stays explainable
    removed = audit_changes(audit_rows(session.conn, "task", task_id, "step_removed")[0])
    assert removed["step"] == ["ראשון", None] and removed["state"] == ["done", None]


def test_removal_is_soft_and_a_removed_step_stops_counting(session):
    task_id = task(session)
    ids = add_steps(session, task_id, 4, done=2)
    assert task_pct(session.conn, task_id) == pytest.approx(50.0)
    assert steps.remove_step(session, ids[3], reason="לא נדרש") is True
    assert steps.remove_step(session, ids[3]) is False
    assert task_pct(session.conn, task_id) == pytest.approx(200 / 3)
    assert count(session.conn, "step", "task_id = ?", (task_id,)) == 4  # the row is still there
    assert [r.id for r in steps.list_steps(session.conn, task_id)] == ids[:3]
    everything = steps.list_steps(session.conn, task_id, include_removed=True)
    assert [r.id for r in everything] == ids and everything[-1].removed and not everything[-1].counts
    assert steps.get_step(session.conn, ids[3]).removed_at
    assert audit_rows(session.conn, "task", task_id, "step_removed")[0]["reason"] == "לא נדרש"


def test_removing_a_done_step_lowers_the_figure_and_restoring_brings_it_back_in_place(session):
    task_id = task(session)
    ids = add_steps(session, task_id, 3, done=1)
    steps.remove_step(session, ids[0])
    assert task_pct(session.conn, task_id) == 0.0
    steps.remove_step(session, ids[1])
    assert [r.position for r in steps.list_steps(session.conn, task_id)] == [1]
    assert steps.restore_step(session, ids[0]) is True
    assert steps.restore_step(session, ids[0]) is False
    assert [r.id for r in steps.list_steps(session.conn, task_id)] == [ids[0], ids[2]]
    assert task_pct(session.conn, task_id) == pytest.approx(50.0)
    assert_caches_fresh(session.conn)


def test_a_removed_step_is_read_only_until_restored(session):
    task_id = task(session)
    step_id = steps.add_step(session, task_id, "צעד")
    steps.remove_step(session, step_id)
    with refuses("step_removed"):
        steps.update_step(session, step_id, {"name": "אחר"})
    with refuses("step_removed"):
        steps.set_step_state(session, step_id, "done")
    with refuses("step_removed"):
        steps.move_step(session, step_id, 1)
    steps.restore_step(session, step_id)
    steps.set_step_state(session, step_id, "done")


def test_a_task_that_has_steps_can_no_longer_be_hard_deleted(session):
    task_id = task(session)
    steps.add_step(session, task_id, "צעד")
    with refuses("has_history"):
        tasks.delete_task(session, task_id)  # steps are scope history; archive instead
    assert not hasattr(steps, "delete_step")  # no service ever hard-deletes a step that counted


# ------------------------------------------------------------------------------------------------ editing and ordering


def test_update_step_changes_only_what_differs(session):
    task_id = task(session)
    step_id = steps.add_step(session, task_id, "שם", weight=2.0)
    before = db_fingerprint(session.conn)
    assert steps.update_step(session, step_id, {"name": "שם", "weight": 2.0}).changed == {}
    assert db_fingerprint(session.conn) == before
    result = steps.update_step(session, step_id, {"name": "שם חדש", "notes": "הערה"}, reason="תיקון")
    assert result.changed == {"name": ("שם", "שם חדש"), "notes": (None, "הערה")}
    audited = audit_rows(session.conn, "task", task_id, "step_updated")[0]
    assert audited["reason"] == "תיקון" and audit_changes(audited)["name"] == ["שם", "שם חדש"]
    steps.update_step(session, step_id, {"weight": None, "assignee_id": None, "due_date": None})
    assert steps.get_step(session.conn, step_id).weight is None


def test_update_step_validates_and_refuses_unknown_keys(session):
    step_id = steps.add_step(session, task(session), "צעד")
    with pytest.raises(ValueError, match="state"):
        steps.update_step(session, step_id, {"state": "done"})  # the state has its own function
    with pytest.raises(ValueError, match="position"):
        steps.update_step(session, step_id, {"position": 3})
    with pytest.raises(TypeError):
        steps.update_step(session, step_id, ["name"])
    with refuses("required"):
        steps.update_step(session, step_id, {"name": " "})
    with refuses("bad_date"):
        steps.update_step(session, step_id, {"due_date": "2026-02-30"})
    with refuses("invalid_value"):
        steps.update_step(session, step_id, {"weight": -3})
    with refuses("invalid_value"):
        steps.update_step(session, step_id, {"name": "ok"}, reason="rm:auto_finish")  # reserved prefix
    with refuses("entity_not_found"):
        steps.update_step(session, 987654, {"name": "x"})


def test_move_step_clamps_and_reports_no_move(session):
    task_id = task(session)
    a, b, c = add_steps(session, task_id, 3)
    assert steps.move_step(session, c, 1) is True
    assert [r.id for r in steps.list_steps(session.conn, task_id)] == [c, a, b]
    assert steps.move_step(session, c, 1) is False
    assert steps.move_step(session, c, 99) is True  # clamped to the end
    assert [r.id for r in steps.list_steps(session.conn, task_id)] == [a, b, c]
    with refuses("invalid_value"):
        steps.move_step(session, a, 0)
    order = audit_changes(audit_rows(session.conn, "task", task_id, "steps_reordered")[-1])["order"]
    assert len(order[0]) == len(order[1]) == 3


def test_reorder_steps_needs_every_live_step_exactly_once(session):
    task_id = task(session)
    a, b, c = add_steps(session, task_id, 3)
    other = task(session)
    foreign = steps.add_step(session, other, "זר")
    before = db_fingerprint(session.conn)
    for bad in ([a, b], [a, b, c, c], [a, b, foreign], [a, b, c, foreign], [], "abc", None, [a, b, True], [a, b, "3"]):
        with refuses("step_reorder_mismatch"):
            steps.reorder_steps(session, task_id, bad)
    assert db_fingerprint(session.conn) == before
    assert steps.reorder_steps(session, task_id, [a, b, c]) is False  # already in that order: no audit row
    assert steps.reorder_steps(session, task_id, [c, a, b]) is True
    assert [r.id for r in steps.list_steps(session.conn, task_id)] == [c, a, b]
    steps.remove_step(session, b)
    with refuses("step_reorder_mismatch"):
        steps.reorder_steps(session, task_id, [c, a, b])  # a removed step is not part of the order
    assert steps.reorder_steps(session, task_id, [a, c]) is True


def test_reordering_never_changes_progress_or_its_history(session):
    task_id = task(session)
    ids = add_steps(session, task_id, 3, done=1)
    rows_before = len(progress_rows(session.conn, "task", task_id))
    steps.reorder_steps(session, task_id, list(reversed(ids)))
    assert len(progress_rows(session.conn, "task", task_id)) == rows_before


# ------------------------------------------------------------------------------------------------ safety


def test_a_failure_midway_rolls_back_every_step_operation(session, monkeypatch):
    task_id = task(session)
    ids = add_steps(session, task_id, 3, done=1)
    before = db_fingerprint(session.conn)
    explode_in(monkeypatch, work_progress, "refresh_tasks")
    with pytest.raises(Boom):
        steps.add_step(session, task_id, "חדש")
    with pytest.raises(Boom):
        steps.add_steps(session, task_id, ["א", "ב"])
    with pytest.raises(Boom):
        steps.set_step_state(session, ids[1], "done")
    with pytest.raises(Boom):
        steps.remove_step(session, ids[0])
    with pytest.raises(Boom):
        steps.update_step(session, ids[0], {"weight": 4.0})
    monkeypatch.undo()
    assert db_fingerprint(session.conn) == before
    assert_caches_fresh(session.conn)


def test_a_failure_midway_rolls_back_a_restore_too(session, monkeypatch):
    task_id = task(session)
    ids = add_steps(session, task_id, 2)
    steps.remove_step(session, ids[1])
    before = db_fingerprint(session.conn)
    explode_in(monkeypatch, work_progress, "refresh_tasks")
    with pytest.raises(Boom):
        steps.restore_step(session, ids[1])
    monkeypatch.undo()
    assert db_fingerprint(session.conn) == before
    assert steps.get_step(session.conn, ids[1]).removed


def test_read_only_session_refuses_every_step_mutation_and_changes_no_byte(ro_session):
    before = file_sha256(ro_session.path)
    calls = [
        lambda: steps.add_step(ro_session, 1, "צעד"),
        lambda: steps.add_steps(ro_session, 1, ["צעד"]),
        lambda: steps.update_step(ro_session, 1, {"name": "x"}),
        lambda: steps.set_step_state(ro_session, 1, "done"),
        lambda: steps.remove_step(ro_session, 1),
        lambda: steps.restore_step(ro_session, 1),
        lambda: steps.move_step(ro_session, 1, 1),
        lambda: steps.reorder_steps(ro_session, 1, [1]),
    ]
    for call in calls:
        with pytest.raises(ReadOnlyWorkspace):
            call()
    assert file_sha256(ro_session.path) == before
