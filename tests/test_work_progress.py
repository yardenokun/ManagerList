"""Progress caches of tasks and projects (``core/work_progress.py``): the spec examples end to end, the history
rules, stage-based projects, repair, and the "cache == fresh computation" invariant."""

from __future__ import annotations

import random

import pytest
from helpers_work import (
    Boom,
    add_steps,
    assert_caches_fresh,
    count,
    db_fingerprint,
    explode_in,
    file_sha256,
    progress_rows,
    project,
    project_pct,
    refuses,
    step_task,
    task,
    task_pct,
    tree,
    unique,
)
from helpers_workflow import make_linear

from researchmanager.core import progress, projects, steps, store, tasks, work_progress
from researchmanager.errors import ReadOnlyWorkspace

# ------------------------------------------------------------------------------------------------ spec examples


def test_three_of_five_equal_steps_is_sixty_percent(session):
    task_id = step_task(session, 5, done=3)
    row = session.conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
    assert row["progress_pct"] == pytest.approx(60.0)
    assert (row["progress_num"], row["progress_den"]) == (3, 5)
    assert row["progress_basis_txt"] == "equal_steps"
    assert row["progress_partial"] == 0


def test_adding_five_open_steps_to_the_sixty_percent_task_gives_thirty(session):
    task_id = step_task(session, 5, done=3)
    add_steps(session, task_id, 5)
    assert task_pct(session.conn, task_id) == pytest.approx(30.0)
    points = [(r["percent"], r["numerator"], r["denominator"], r["note"]) for r in progress_rows(session.conn, "task", task_id)]
    # every real change is on the timeline, and the last ones carry the scope note
    assert points[-1] == (30.0, 3.0, 10.0, "step_added")
    assert (60.0, 3.0, 5.0, "step_state") in points


def test_project_of_nine_tasks_two_without_weights_is_based_on_seven_of_nine(session):
    pid = project(session, progress_weighting="effort")
    for index in range(9):
        effort = None if index < 2 else 4.0
        task(session, project_id=pid, estimated_effort_h=effort, state="completed" if index % 2 else "not_started")
    result = work_progress.project_progress(session.conn, pid)
    denominators = result.aggregate.denominators
    assert (denominators.used, denominators.eligible, denominators.excluded_no_weight) == (7, 9, 2)
    lines = progress.aggregate_detail_lines(result.aggregate)
    assert any("7" in line and "9" in line for line in lines)
    row = session.conn.execute("SELECT progress_num, progress_den FROM project WHERE id = ?", (pid,)).fetchone()
    assert (row["progress_num"], row["progress_den"]) == (7, 9)  # "7 of 9" is what the cache holds
    assert_caches_fresh(session.conn)


def test_project_progress_is_computed_fresh_not_from_the_cache(session):
    pid = project(session)
    task(session, project_id=pid, state="completed")
    task(session, project_id=pid)
    session.conn.execute("UPDATE project SET progress_pct = 99 WHERE id = ?", (pid,))  # a lying cache
    assert work_progress.project_progress(session.conn, pid).percent == pytest.approx(50.0)
    assert any(m.kind == "project" and m.entity_id == pid for m in work_progress.check_caches(session.conn))


def test_empty_project_is_not_applicable_never_zero(session):
    pid = project(session)
    assert project_pct(session.conn, pid) is None
    assert work_progress.project_progress(session.conn, pid).percent is None
    assert work_progress.project_progress(session.conn, pid).aggregate.issues == ("no_eligible_tasks",)


def test_completed_task_with_open_steps_is_reported_never_fixed(session):
    task_id = step_task(session, 4, done=1)
    tasks.set_state(session, task_id, "completed")
    result = work_progress.task_progress_of(session.conn, task_id)
    assert "completed_open_steps" in result.issues
    assert result.percent == 100.0
    # nothing was auto-corrected: the steps are still open
    assert count(session.conn, "step", "task_id = ? AND state = 'open'", (task_id,)) == 3
    assert tasks.get_task(session.conn, task_id).issues == result.issues


# ------------------------------------------------------------------------------------------------ cache writes


def test_creating_a_task_initialises_its_cache_without_history_rows(session):
    task_id = task(session)
    assert progress_rows(session.conn, "task", task_id) == []
    row = session.conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
    assert (row["progress_pct"], row["progress_basis_txt"]) == (0.0, "binary")


def test_refresh_task_writes_history_only_when_the_figure_changed(session):
    task_id = step_task(session, 2, done=0)
    before = len(progress_rows(session.conn, "task", task_id))
    assert work_progress.refresh_task(session, task_id) is False
    assert len(progress_rows(session.conn, "task", task_id)) == before
    session.conn.execute("UPDATE task SET progress_pct = 77 WHERE id = ?", (task_id,))
    assert work_progress.refresh_task(session, task_id, note="update") is True
    last = progress_rows(session.conn, "task", task_id)[-1]
    assert (last["percent"], last["note"]) == (0.0, "update")
    assert work_progress.refresh_task(session, task_id) is False


def test_history_notes_name_the_cause(session):
    task_id = step_task(session, 2)
    step_id = steps.list_steps(session.conn, task_id)[0].id
    steps.set_step_state(session, step_id, "done")
    tasks.set_state(session, task_id, "cancelled")
    notes = [r["note"] for r in progress_rows(session.conn, "task", task_id)]
    assert notes[-2:] == ["step_state", "state"]
    assert progress_rows(session.conn, "task", task_id)[-1]["percent"] is None  # cancelled: not applicable


def test_refresh_of_an_unknown_task_is_a_no_op(session):
    assert work_progress.refresh_task(session, 987654) is False
    assert work_progress.refresh_project_chain(session, 987654) == []
    assert work_progress.refresh_project_chain(session, None) == []


def test_load_helpers_report_unknown_ids(session):
    with refuses("entity_not_found"):
        work_progress.load_task_input(session.conn, 987654)
    with refuses("entity_not_found"):
        work_progress.load_project_node(session.conn, 987654)
    with refuses("entity_not_found"):
        work_progress.project_progress(session.conn, 987654)
    with refuses("invalid_value"):
        work_progress.task_progress_of(session.conn, "7")  # an id is an int
    assert work_progress.load_task_inputs(session.conn, [987654]) == {}


def test_load_project_node_builds_the_whole_subtree_with_states(session):
    root, child, leaf = tree(session, 3)
    task(session, project_id=root)
    task(session, project_id=leaf, state="completed")
    projects.set_state(session, child, "cancelled")
    node = work_progress.load_project_node(session.conn, root)
    assert (node.id, len(node.tasks), len(node.children)) == (root, 1, 1)
    assert node.children[0].state == "cancelled"  # the engine prunes containers by state/archived: they must be set
    assert node.children[0].children[0].tasks[0].state == "completed"


# ------------------------------------------------------------------------------------------------ chains and weightings


def test_a_change_deep_in_the_tree_refreshes_every_ancestor(session):
    root, middle, leaf = tree(session, 3)
    first = task(session, project_id=leaf)
    task(session, project_id=middle)
    assert [project_pct(session.conn, p) for p in (root, middle, leaf)] == [0.0, 0.0, 0.0]
    tasks.set_state(session, first, "completed")
    assert project_pct(session.conn, leaf) == 100.0
    assert project_pct(session.conn, middle) == pytest.approx(50.0)
    assert project_pct(session.conn, root) == pytest.approx(50.0)  # nothing counted twice through the nesting
    assert_caches_fresh(session.conn)


def test_refresh_chain_reports_which_projects_changed(session):
    root, leaf = tree(session, 2)
    task_id = task(session, project_id=leaf)
    session.conn.execute("UPDATE task SET state = 'completed' WHERE id = ?", (task_id,))  # behind the service's back
    work_progress.refresh_task(session, task_id)
    assert work_progress.refresh_project_chain(session, leaf) == [leaf, root]
    assert work_progress.refresh_project_chain(session, leaf) == []


@pytest.mark.parametrize(
    ("weighting", "expected"),
    [("equal_tasks", 50.0), ("effort", 80.0), ("custom", 20.0), ("equal_subprojects", 50.0)],
)
def test_weightings_are_selected_by_the_project_not_guessed(session, weighting, expected):
    pid = project(session, progress_weighting=weighting)
    sub = project(session, parent_id=pid)
    task(session, project_id=pid, estimated_effort_h=8.0, agg_weight=1.0, state="completed")
    task(session, project_id=sub, estimated_effort_h=2.0, agg_weight=4.0)
    assert project_pct(session.conn, pid) == pytest.approx(expected)
    assert_caches_fresh(session.conn)


def test_changing_the_weighting_recomputes_and_records_the_reason(session):
    pid = project(session)
    task(session, project_id=pid, estimated_effort_h=9.0, state="completed")
    task(session, project_id=pid, estimated_effort_h=1.0)
    assert project_pct(session.conn, pid) == pytest.approx(50.0)
    projects.update_project(session, pid, {"progress_weighting": "effort"})
    assert project_pct(session.conn, pid) == pytest.approx(90.0)
    last = progress_rows(session.conn, "project", pid)[-1]
    assert (last["percent"], last["note"], last["basis"]) == (pytest.approx(90.0), "mode", "tasks_effort")


def test_cancelled_and_archived_unfinished_work_leaves_the_denominator(session):
    pid = project(session)
    task(session, project_id=pid, state="completed")
    cancelled = task(session, project_id=pid)
    archived = task(session, project_id=pid)
    tasks.set_state(session, cancelled, "cancelled")
    tasks.archive_task(session, archived)
    aggregate = work_progress.project_progress(session.conn, pid).aggregate
    assert aggregate.percent == 100.0
    assert (aggregate.denominators.eligible, aggregate.denominators.excluded_cancelled, aggregate.denominators.excluded_archived) == (1, 1, 1)


# ------------------------------------------------------------------------------------------------ stage based


def _instance(session, project_id: int, version_id: int, statuses: dict[str, str], *, instance_status: str = "active") -> int:
    conn = session.conn
    stamp = store.now()
    instance_id = conn.execute(
        "INSERT INTO workflow_instance (uid, project_id, version_id, status, started_at, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (unique("u"), project_id, version_id, instance_status, stamp, stamp, stamp),
    ).lastrowid
    for key, status in statuses.items():
        stage = conn.execute("SELECT id FROM stage_def WHERE version_id = ? AND stage_key = ?", (version_id, key)).fetchone()
        conn.execute(
            "INSERT INTO stage_instance (uid, instance_id, stage_def_id, stage_key, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (unique("s"), instance_id, stage[0], key, status, stamp, stamp),
        )
    return int(instance_id)


def test_stage_based_project_without_an_instance_is_not_applicable(session):
    pid = project(session, progress_basis="stages")
    task(session, project_id=pid, state="completed")  # tasks are NOT mixed into a stage-based figure
    result = work_progress.project_progress(session.conn, pid)
    assert result.basis == "stages" and result.percent is None
    assert project_pct(session.conn, pid) is None
    assert_caches_fresh(session.conn)


def test_stage_based_project_reads_stage_instances_and_refreshes_on_request(session):
    built = make_linear(session, unique("תהליך"), ("א", "ב", "ג", "ד"), publish=True)
    keys = list(built.stages)
    root = project(session, progress_basis="stages")
    child = project(session, parent_id=root, progress_basis="stages")
    _instance(session, root, built.version_id, dict(zip(keys, ["completed", "completed", "active", "pending"], strict=True)))
    assert work_progress.refresh_project_chain(session, root, note="update") == [root]
    assert project_pct(session.conn, root) == pytest.approx(50.0)
    assert project_pct(session.conn, child) is None  # a stage-based child without its own process
    result = work_progress.project_progress(session.conn, root)
    assert (result.stage.completed, result.stage.counted) == (2, 4)
    row = session.conn.execute("SELECT progress_num, progress_den, progress_basis_txt FROM project WHERE id = ?", (root,)).fetchone()
    assert (row[0], row[1], row[2]) == (2, 4, "stages")
    assert_caches_fresh(session.conn)


def test_a_cancelled_instance_no_longer_feeds_the_stage_figure(session):
    built = make_linear(session, unique("תהליך"), ("א", "ב"), publish=True)
    pid = project(session, progress_basis="stages")
    instance_id = _instance(session, pid, built.version_id, dict(zip(built.stages, ["completed", "active"], strict=True)))
    work_progress.refresh_project_chain(session, pid)
    assert project_pct(session.conn, pid) == pytest.approx(50.0)
    session.conn.execute("UPDATE workflow_instance SET status = 'cancelled' WHERE id = ?", (instance_id,))
    work_progress.refresh_project_chain(session, pid)
    assert project_pct(session.conn, pid) is None


def test_switching_basis_changes_the_metric_without_mixing_them(session):
    built = make_linear(session, unique("תהליך"), ("א", "ב"), publish=True)
    pid = project(session)
    task(session, project_id=pid, state="completed")
    _instance(session, pid, built.version_id, dict(zip(built.stages, ["completed", "pending"], strict=True)))
    assert project_pct(session.conn, pid) == 100.0  # tasks
    projects.update_project(session, pid, {"progress_basis": "stages"})
    assert project_pct(session.conn, pid) == pytest.approx(50.0)  # stages, the completed task is not counted again
    assert [r["basis"] for r in progress_rows(session.conn, "project", pid)][-1] == "stages"


# ------------------------------------------------------------------------------------------------ repair and audit


def test_recompute_all_repairs_a_damaged_cache_and_leaves_correct_ones_alone(session):
    root, leaf = tree(session, 2)
    broken = step_task(session, 4, done=2, project_id=leaf)
    fine = step_task(session, 2, done=1, project_id=leaf)
    session.conn.execute("UPDATE task SET progress_pct = 5, progress_den = 99 WHERE id = ?", (broken,))
    session.conn.execute("UPDATE project SET progress_pct = NULL WHERE id = ?", (root,))
    found = work_progress.check_caches(session.conn)
    assert {(m.kind, m.entity_id) for m in found} == {("task", broken), ("project", root)}
    fine_history = len(progress_rows(session.conn, "task", fine))
    report = work_progress.recompute_all(session)
    assert (report.tasks_repaired, report.projects_repaired) == (1, 1)
    assert report.tasks_checked == 2 and report.projects_checked == 2
    assert_caches_fresh(session.conn)
    assert len(progress_rows(session.conn, "task", fine)) == fine_history  # no history noise for the correct ones
    assert progress_rows(session.conn, "task", broken)[-1]["note"] == "recompute"
    assert work_progress.recompute_all(session).tasks_repaired == 0


def test_huge_sums_are_stored_as_unknown_in_history_never_crash(session):
    pid = project(session, progress_weighting="effort")
    task(session, project_id=pid, estimated_effort_h=9e14, state="completed")
    task(session, project_id=pid, estimated_effort_h=9e14)
    assert project_pct(session.conn, pid) == pytest.approx(50.0)
    assert_caches_fresh(session.conn)


# ------------------------------------------------------------------------------------------------ atomicity and read-only


def test_a_failure_while_refreshing_rolls_back_the_whole_operation(session, monkeypatch):
    task_id = step_task(session, 2)
    before = db_fingerprint(session.conn)
    explode_in(monkeypatch, work_progress, "refresh_tasks")
    with pytest.raises(Boom):
        steps.add_step(session, task_id, "צעד שלא יישמר")
    monkeypatch.undo()
    assert db_fingerprint(session.conn) == before
    assert_caches_fresh(session.conn)


def test_read_only_session_refuses_every_cache_write_and_changes_no_byte(ro_session):
    path = ro_session.path
    before = file_sha256(path)
    with pytest.raises(ReadOnlyWorkspace):
        work_progress.refresh_task(ro_session, 1)
    with pytest.raises(ReadOnlyWorkspace):
        work_progress.refresh_project_chain(ro_session, 1)
    with pytest.raises(ReadOnlyWorkspace):
        work_progress.refresh_tasks(ro_session, [1])
    with pytest.raises(ReadOnlyWorkspace):
        work_progress.recompute_all(ro_session)
    assert work_progress.check_caches(ro_session.conn) == []  # reads still work
    assert file_sha256(path) == before


# ------------------------------------------------------------------------------------------------ property test


def _random_walk(session, rng: random.Random, rounds: int) -> None:
    """A seeded random sequence of create / update / step / state / transfer / archive operations; the cache
    invariant is asserted after EVERY step."""
    conn = session.conn
    pids = tree(session, 2) + [project(session)]
    task_ids = [task(session, project_id=rng.choice(pids)) for _ in range(4)]
    for _ in range(rounds):
        action = rng.choice(
            ["create", "steps", "done", "state", "transfer", "archive", "restore", "mode", "weight", "remove_step", "delete"]
        )
        live = [r[0] for r in conn.execute("SELECT id FROM task WHERE archived_at IS NULL")]
        if action == "create" or not live:
            task_ids.append(task(session, project_id=rng.choice([None, *pids]), estimated_effort_h=rng.choice([None, 1.0, 3.0])))
        elif action == "steps":
            add_steps(session, rng.choice(live), rng.randint(1, 3))
        elif action in ("done", "remove_step"):
            task_id = rng.choice(live)
            listed = steps.list_steps(conn, task_id)
            if listed:
                chosen = rng.choice(listed)
                if action == "done":
                    steps.set_step_state(session, chosen.id, rng.choice(["done", "open", "na"]))
                else:
                    steps.remove_step(session, chosen.id)
        elif action == "state":
            tasks.set_state(session, rng.choice(live), rng.choice(["not_started", "in_progress", "completed", "cancelled", "blocked"]))
        elif action == "transfer":
            tasks.transfer_tasks(session, [rng.choice(live)], rng.choice([None, *pids]))
        elif action == "archive":
            tasks.archive_task(session, rng.choice(live))
        elif action == "restore":
            archived = [r[0] for r in conn.execute("SELECT id FROM task WHERE archived_at IS NOT NULL AND (project_id IS NULL OR project_id IN (SELECT id FROM project WHERE archived_at IS NULL))")]
            if archived:
                tasks.restore_task(session, rng.choice(archived))
        elif action == "mode":
            mode = rng.choice(["auto", "binary", "equal_steps", "weighted_steps", "manual"])
            changes = {"progress_mode": mode}
            if mode == "manual":
                changes["manual_percent"] = rng.choice([0, 25, 100])
            tasks.update_task(session, rng.choice(live), changes)
        elif action == "weight":
            tasks.update_task(session, rng.choice(live), {"estimated_effort_h": rng.choice([None, 2.0, 5.0]), "agg_weight": rng.choice([None, 1.0, 3.0])})
        elif action == "delete":
            candidate = rng.choice(live)
            try:
                tasks.delete_task(session, candidate)
            except Exception as error:  # noqa: BLE001  (a task with history is refused, that is the rule)
                assert getattr(error, "code", None) in {"has_history"}
        if rng.random() < 0.15:
            projects.update_project(session, rng.choice(pids), {"progress_weighting": rng.choice(["equal_tasks", "effort", "custom", "equal_subprojects"])})
        assert_caches_fresh(conn)


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_cache_equals_fresh_computation_after_random_operations(session, seed):
    _random_walk(session, random.Random(seed), 60)
    operations = {r[0] for r in session.conn.execute("SELECT operation FROM audit_log WHERE entity_kind = 'task'")}
    # the walk really went through the audited services, and through a good part of them
    assert len(operations & {"task_created", "step_added", "step_state_changed", "task_state_changed", "task_archived"}) >= 4
    assert count(session.conn, "progress_history") > 10
