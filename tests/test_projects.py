"""Project service (``core/projects.py``): nesting, editing, states, moving, archive/restore, delete, deep copy, people,
tags, relations, the list/tree reads, atomic rollback and read-only behaviour."""

from __future__ import annotations

import random
import time
from collections import Counter
from datetime import date

import pytest
from helpers_work import (
    TODAY,
    Boom,
    add_steps,
    assert_caches_fresh,
    audit_changes,
    audit_ops,
    audit_rows,
    category,
    count,
    db_fingerprint,
    deadline_rows,
    explode_in,
    file_sha256,
    person,
    priority,
    progress_rows,
    project,
    project_pct,
    refuses,
    status_label,
    subject,
    tag,
    task,
    tree,
    unique,
    work_type,
)

from researchmanager.core import classification as cls
from researchmanager.core import deadlines, projects, tasks, work_common, work_progress, worktypes
from researchmanager.core.projects import MAX_PROJECT_DEPTH, ProjectQuery
from researchmanager.errors import ReadOnlyWorkspace, ValidationError


def row(conn, project_id):
    return conn.execute("SELECT * FROM project WHERE id = ?", (project_id,)).fetchone()


def names(conn, **filters) -> list[str]:
    return [r.name for r in projects.list_projects(conn, ProjectQuery(today=TODAY, **filters))]


# ------------------------------------------------------------------------------------------------ create


def test_quick_create_needs_only_a_name(session):
    pid = projects.create_project(session, "  מחקר   חדש ")
    r = row(session.conn, pid)
    assert (r["name"], r["parent_id"], r["state"], r["progress_basis"], r["progress_weighting"]) == (
        "מחקר חדש", None, "not_started", "tasks", "equal_tasks")
    assert r["uid"] and r["created_at"] == r["updated_at"] and r["completed_at"] is None
    assert r["status_label_id"] == work_common.default_label_id(session.conn, "not_started")
    shown = projects.get_project(session.conn, pid, today=TODAY)
    assert (shown.path, shown.depth, shown.task_count, shown.subproject_count) == (("מחקר חדש",), 1, 0, 0)
    assert shown.progress_pct is None  # nothing to measure yet: "not applicable", never 0
    assert shown.deadline.status.value == "unscheduled"
    assert audit_ops(session.conn, "project", pid) == ["project_created"]
    assert progress_rows(session.conn, "project", pid) == []  # a project that was only created can still be deleted


def test_quick_create_works_without_any_seeded_configuration(bare_session):
    pid = projects.create_project(bare_session, "בלי הגדרות")
    assert row(bare_session.conn, pid)["status_label_id"] is None


def test_create_with_everything(session):
    parent = project(session)
    lead, helper = person(session), person(session)
    tags = [tag(session), tag(session)]
    type_id = work_type(session)
    field_id = worktypes.create_field(session, type_id, "מימון", "text")
    pid = projects.create_project(
        session, "פרויקט מלא", parent_id=parent, summary="תקציר", description="תיאור\nארוך", objectives="יעדים",
        category_id=category(session), work_type_id=type_id, subject_id=subject(session), priority_id=priority(session),
        state="in_progress", planned_start="2026-06-01", current_due="2026-12-31", forecast_finish="2027-01-15",
        budget_planned=5000, budget_actual=120.5, effort_planned_h=300, effort_actual_h=12.25,
        progress_weighting="effort", notes="הערות", leader_person_id=lead, participant_ids=[helper], tag_ids=tags,
        field_values={field_id: "קרן"},
    )
    shown = projects.get_project(session.conn, pid, today=TODAY)
    assert (shown.name, shown.state, shown.parent_id, shown.depth) == ("פרויקט מלא", "in_progress", parent, 2)
    assert (shown.baseline_due, shown.current_due) == ("2026-12-31", "2026-12-31")  # the first due date is the baseline
    assert (shown.budget_planned, shown.budget_actual, shown.effort_planned_h) == (5000, 120.5, 300)
    assert shown.leader_person_id == lead and len(shown.participant_names) == 1 and len(shown.tag_names) == 2
    assert shown.progress_weighting == "effort" and shown.objectives == "יעדים"
    assert worktypes.get_values(session.conn, "project", pid) == {field_id: "קרן"}
    assert audit_ops(session.conn, "project", pid) == ["project_created", "field_values_set"]
    created = audit_changes(audit_rows(session.conn, "project", pid, "project_created")[0])
    assert created["leader"][1] and len(created["tags"][1]) == 2 and created["name"] == [None, "פרויקט מלא"]
    assert_caches_fresh(session.conn)


def test_a_work_type_brings_its_default_category_and_field_defaults(session):
    default_category = category(session)
    type_id = work_type(session, default_category_id=default_category)
    field_id = worktypes.create_field(session, type_id, "ספירה", "number", default=7)
    pid = project(session, work_type_id=type_id)
    assert row(session.conn, pid)["category_id"] == default_category
    assert worktypes.get_values(session.conn, "project", pid) == {field_id: 7.0}
    other = category(session)
    assert row(session.conn, project(session, work_type_id=type_id, category_id=other))["category_id"] == other


CREATE_REFUSALS = [
        ({"name": ""}, "required"),
        ({"name": "   "}, "required"),
        ({"name": "‏‎"}, "required"),
        ({"name": None}, "required"),
        ({"name": 5}, "invalid_value"),
        ({"name": "א" * 1000}, "too_long"),
        ({"name": "שם", "state": "finished"}, "invalid_state"),
        ({"name": "שם", "parent_id": 987654}, "entity_not_found"),
        ({"name": "שם", "parent_id": "1"}, "invalid_value"),
        ({"name": "שם", "parent_id": True}, "invalid_value"),
        ({"name": "שם", "current_due": "15/06/2026"}, "bad_date"),
        ({"name": "שם", "current_due": "2026-02-30"}, "bad_date"),
        ({"name": "שם", "budget_planned": -1}, "invalid_value"),
        ({"name": "שם", "budget_planned": float("inf")}, "invalid_value"),
        ({"name": "שם", "effort_planned_h": float("nan")}, "invalid_value"),
        ({"name": "שם", "progress_basis": "magic"}, "invalid_value"),
        ({"name": "שם", "progress_weighting": "magic"}, "invalid_value"),
        ({"name": "שם", "category_id": 987654}, "entity_not_found"),
        ({"name": "שם", "leader_person_id": 987654}, "entity_not_found"),
        ({"name": "שם", "participant_ids": "12"}, "invalid_value"),
        ({"name": "שם", "tag_ids": [987654]}, "entity_not_found"),
        ({"name": "שם", "field_values": [1]}, "invalid_value"),
]


def test_create_project_refuses_bad_input_and_writes_nothing(session):
    before = db_fingerprint(session.conn)
    for given, code in CREATE_REFUSALS:
        kwargs = dict(given)
        name = kwargs.pop("name")
        with refuses(code):
            projects.create_project(session, name, **kwargs)
        assert db_fingerprint(session.conn) == before, given


def test_names_are_unique_among_active_siblings_with_hebrew_normalisation(session):
    parent = project(session)
    project(session, "מַיִם", parent_id=parent)
    for clash in ("מים", "  מימ  ", "מַיִם‏"):  # niqqud, final letter, invisible mark
        with refuses("duplicate_name"):
            projects.create_project(session, clash, parent_id=parent)
    project(session, "מים", parent_id=project(session))  # another parent: fine
    project(session, "מים")  # the top level: fine
    project(session, "Gel", parent_id=parent)
    with refuses("duplicate_name"):
        projects.create_project(session, "GEL", parent_id=parent)
    first = project(session, "ישן", parent_id=parent)
    projects.archive_project(session, first)
    assert project(session, "ישן", parent_id=parent)  # an archived project does not hold its name


def test_depth_is_limited_and_reported(session):
    chain = tree(session, MAX_PROJECT_DEPTH)
    assert [projects.project_depth(session.conn, p) for p in chain] == list(range(1, MAX_PROJECT_DEPTH + 1))
    assert len(projects.project_path(session.conn, chain[-1])) == MAX_PROJECT_DEPTH
    with refuses("depth_limit"):
        projects.create_project(session, "עמוק מדי", parent_id=chain[-1])
    with pytest.raises(Exception) as info:
        projects.project_depth(session.conn, 987654)
    assert info.value.code == "entity_not_found"


def test_an_archived_parent_takes_no_new_sub_projects(session):
    parent = project(session)
    projects.archive_project(session, parent)
    with refuses("container_archived"):
        projects.create_project(session, "ילד", parent_id=parent)


def test_a_work_type_must_apply_at_the_level_of_the_project(session):
    only_tasks = work_type(session, applies_project=False, applies_subproject=False)
    only_root = work_type(session, applies_subproject=False)
    only_sub = work_type(session, applies_project=False)
    root = project(session)
    with refuses("type_not_applicable"):
        projects.create_project(session, "א", work_type_id=only_tasks)
    with refuses("type_not_applicable"):
        projects.create_project(session, "ב", parent_id=root, work_type_id=only_root)
    with refuses("type_not_applicable"):
        projects.create_project(session, "ג", work_type_id=only_sub)
    assert project(session, "ד", work_type_id=only_root) and project(session, "ה", parent_id=root, work_type_id=only_sub)


def test_archived_references_are_refused_for_new_links(session):
    gone = {
        "category_id": category(session, archived=True),
        "priority_id": priority(session),
        "subject_id": subject(session),
    }
    cls.archive_priority(session, gone["priority_id"])
    cls.archive_subject(session, gone["subject_id"])
    for key, value in gone.items():
        with refuses("archived_ref"):
            projects.create_project(session, unique("פרויקט"), **{key: value})
    with refuses("archived_ref"):
        projects.create_project(session, unique("פרויקט"), leader_person_id=person(session, archived=True))
    with refuses("archived_ref"):
        projects.create_project(session, unique("פרויקט"), participant_ids=[person(session, archived=True)])
    with refuses("archived_ref"):
        projects.create_project(session, unique("פרויקט"), tag_ids=[tag(session, archived=True)])


def test_creating_a_sub_project_refreshes_the_parent_chain(session):
    root = project(session)
    task(session, project_id=root, state="completed")
    assert project_pct(session.conn, root) == pytest.approx(100.0)
    child = project(session, parent_id=root)
    assert project_pct(session.conn, child) is None  # empty: not applicable
    assert project_pct(session.conn, root) == pytest.approx(100.0)  # an empty sub-project does not dilute the parent
    task(session, project_id=child)
    assert project_pct(session.conn, root) == pytest.approx(50.0)
    assert_caches_fresh(session.conn)


# ------------------------------------------------------------------------------------------------ update


def test_update_project_is_partial_with_old_and_new_values(session):
    pid = project(session, "שם ישן", summary="ישן")
    stamp = row(session.conn, pid)["updated_at"]
    result = projects.update_project(
        session, pid, {"name": "שם חדש", "summary": "חדש", "notes": "הערה", "budget_planned": 10}, reason="תיקון"
    )
    assert result.changed["name"] == ("שם ישן", "שם חדש") and result.changed["summary"] == ("ישן", "חדש")
    r = row(session.conn, pid)
    assert (r["name"], r["name_norm"], r["budget_planned"], r["notes"]) == ("שם חדש", work_common.name_key("שם חדש"), 10, "הערה")
    assert r["updated_at"] >= stamp
    last = audit_rows(session.conn, "project", pid, "project_updated")[-1]
    assert last["reason"] == "תיקון" and set(audit_changes(last)) == {"name", "summary", "notes", "budget_planned"}
    assert "name_norm" not in audit_changes(last)  # derived columns are not shown


def test_an_update_that_changes_nothing_writes_and_audits_nothing(session):
    pid = project(session, "שם", summary="תקציר", current_due="2026-09-01")
    before = db_fingerprint(session.conn)
    assert projects.update_project(session, pid, {"name": "  שם ", "summary": "תקציר", "current_due": "2026-09-01"}).changed == {}
    assert projects.update_project(session, pid, {}).changed == {}
    assert db_fingerprint(session.conn) == before


def test_protected_and_unknown_keys_are_a_caller_bug(session):
    pid = project(session)
    for key in ("id", "uid", "parent_id", "progress_pct", "progress_num", "progress_den", "progress_basis_txt",
                "completed_at", "archived_at", "created_at", "updated_at", "name_norm", "colour", "sort_order"):
        with pytest.raises(ValueError, match=key):
            projects.update_project(session, pid, {key: 1})


def test_renaming_checks_the_siblings_but_not_itself(session):
    parent = project(session)
    mine, other = project(session, "אלפא", parent_id=parent), project(session, "בטא", parent_id=parent)
    assert projects.update_project(session, mine, {"name": "אלפא"}).changed == {}
    assert "name" in projects.update_project(session, mine, {"name": "ALFA"}).changed
    projects.update_project(session, mine, {"name": "אַלפא"})  # a niqqud-only change of itself is fine
    with refuses("duplicate_name"):
        projects.update_project(session, other, {"name": "אלפא"})
    with refuses("required"):
        projects.update_project(session, other, {"name": " "})
    assert row(session.conn, other)["name"] == "בטא"


def test_updating_unknown_bad_or_archived_projects_is_refused(session):
    with refuses("entity_not_found"):
        projects.update_project(session, 987654, {"name": "x"})
    with refuses("invalid_value"):
        projects.update_project(session, "1", {"name": "x"})
    pid = project(session)
    projects.archive_project(session, pid)
    with refuses("item_archived"):
        projects.update_project(session, pid, {"name": "אחר"})
    with refuses("item_archived"):
        projects.set_state(session, pid, "completed")
    with refuses("item_archived"):
        projects.set_leader(session, pid, person(session))
    projects.restore_project(session, pid)
    projects.update_project(session, pid, {"name": "אחר"})


def test_an_archived_classification_may_stay_but_cannot_be_chosen_again(session):
    kept = category(session)
    pid = project(session, category_id=kept)
    cls.archive_category(session, kept)
    assert projects.update_project(session, pid, {"category_id": kept}).changed == {}
    projects.update_project(session, pid, {"category_id": None})
    with refuses("archived_ref"):
        projects.update_project(session, pid, {"category_id": kept})


def test_the_first_due_date_becomes_the_baseline_and_every_date_change_is_recorded(session):
    pid = project(session)
    projects.update_project(session, pid, {"current_due": "2026-09-01"}, reason="נקבע מועד")
    assert row(session.conn, pid)["baseline_due"] == "2026-09-01"
    projects.update_project(session, pid, {"current_due": "2026-10-01"}, reason="נדחה")
    r = row(session.conn, pid)
    assert (r["baseline_due"], r["current_due"]) == ("2026-09-01", "2026-10-01")
    history = deadline_rows(session.conn, "project", pid, "current_due")
    assert [(h["old_value"], h["new_value"], h["reason"], h["actor_label"]) for h in history] == [
        (None, "2026-09-01", "נקבע מועד", "בודק"), ("2026-09-01", "2026-10-01", "נדחה", "בודק")]
    projects.update_project(session, pid, {"current_due": None})
    assert deadline_rows(session.conn, "project", pid, "current_due")[-1]["new_value"] is None
    assert projects.get_project(session.conn, pid, today=TODAY).deadline.status.value == "unscheduled"


def test_date_inconsistencies_are_warnings_never_refusals(session):
    cases = [
        ({"planned_start": "2026-07-10", "current_due": "2026-07-01"}, "due_before_start"),
        ({"planned_start": "2026-07-10", "forecast_finish": "2026-07-01"}, "forecast_before_start"),
        ({"state": "completed", "actual_finish": "2999-01-01"}, "actual_in_future"),
    ]
    for changes, warning in cases:
        pid = project(session)
        result = projects.update_project(session, pid, changes, today=TODAY)
        assert warning in result.warnings and result.did_change, changes  # saved all the same
        assert work_common.warning_messages(result.warnings)
        for key, value in changes.items():
            assert row(session.conn, pid)[key] == value
        assert projects.update_project(session, pid, {"notes": "בלי תאריכים"}, today=TODAY).warnings == ()


def test_completing_sets_completed_at_and_an_automatic_actual_finish_and_reopening_clears_them(session):
    pid = project(session)
    projects.set_state(session, pid, "completed")
    r = row(session.conn, pid)
    assert r["completed_at"] and r["actual_finish"]
    history = deadline_rows(session.conn, "project", pid, "actual_finish")
    assert [h["reason"] for h in history] == [work_common.AUTO_FINISH_REASON]
    projects.set_state(session, pid, "in_progress")
    r = row(session.conn, pid)
    assert (r["completed_at"], r["actual_finish"]) == (None, None)
    assert deadline_rows(session.conn, "project", pid, "actual_finish")[-1]["reason"] == work_common.AUTO_REOPEN_REASON
    # a typed actual finish is not an automatic one: reopening keeps it
    projects.update_project(session, pid, {"state": "completed", "actual_finish": "2026-06-01"})
    projects.set_state(session, pid, "on_hold")
    assert row(session.conn, pid)["actual_finish"] == "2026-06-01"


def test_a_project_state_never_changes_its_tasks_and_vice_versa(session):
    pid = project(session)
    open_task = task(session, project_id=pid)
    done_task = task(session, project_id=pid, state="completed")
    projects.set_state(session, pid, "completed")
    assert tasks.get_task(session.conn, open_task).state == "not_started"
    projects.set_state(session, pid, "cancelled")
    assert tasks.get_task(session.conn, done_task).state == "completed"
    tasks.set_state(session, open_task, "in_progress")
    assert row(session.conn, pid)["state"] == "cancelled"
    assert_caches_fresh(session.conn)


def test_the_state_change_has_its_own_audit_row_and_labels_follow_states(session):
    pid = project(session)
    blocked_label = status_label(session, "blocked")
    result = projects.update_project(session, pid, {"state": "in_progress", "notes": "מתחילים"})
    assert {"state", "status_label_id", "notes"} <= set(result.changed)
    assert audit_ops(session.conn, "project", pid)[-2:] == ["project_state_changed", "project_updated"]
    projects.update_project(session, pid, {"status_label_id": blocked_label})  # choosing a label chooses its state
    assert row(session.conn, pid)["state"] == "blocked"
    projects.set_state(session, pid, "waiting")
    assert row(session.conn, pid)["status_label_id"] == work_common.default_label_id(session.conn, "waiting")
    with refuses("invalid_state"):
        projects.set_state(session, pid, "finished")
    with refuses("invalid_state"):
        projects.update_project(session, pid, {"state": None})


def test_changing_the_basis_or_weighting_recomputes_with_a_history_note(session):
    pid = project(session)
    task(session, project_id=pid, estimated_effort_h=9, state="completed")
    task(session, project_id=pid, estimated_effort_h=1)
    assert project_pct(session.conn, pid) == pytest.approx(50.0)
    projects.update_project(session, pid, {"progress_weighting": "effort"})
    assert project_pct(session.conn, pid) == pytest.approx(90.0)
    assert progress_rows(session.conn, "project", pid)[-1]["note"] == "mode"
    projects.update_project(session, pid, {"progress_basis": "stages"})
    assert project_pct(session.conn, pid) is None  # a stage-based project without a process: not applicable
    assert_caches_fresh(session.conn)


def test_reclassifying_keeps_the_values_of_the_old_type_hidden_until_it_comes_back(session):
    first, second = work_type(session), work_type(session)
    field_a = worktypes.create_field(session, first, "שדה א", "text")
    field_b = worktypes.create_field(session, second, "שדה ב", "number", default=3)
    pid = project(session, work_type_id=first, field_values={field_a: "ערך"})
    projects.set_work_type(session, pid, second, reason="סיווג מחדש")
    assert worktypes.get_values(session.conn, "project", pid) == {field_b: 3.0}  # the new type's default, the old hidden
    assert worktypes.get_values(session.conn, "project", pid, include_other_types=True)[field_a] == "ערך"
    projects.set_work_type(session, pid, first)
    assert worktypes.get_values(session.conn, "project", pid)[field_a] == "ערך"
    projects.set_work_type(session, pid, None)
    assert row(session.conn, pid)["work_type_id"] is None
    only_tasks = work_type(session, applies_project=False, applies_subproject=False)
    with refuses("type_not_applicable"):
        projects.set_work_type(session, pid, only_tasks)
    retired = work_type(session)
    worktypes.archive_work_type(session, retired)
    with refuses("archived_ref"):
        projects.set_work_type(session, pid, retired)


def test_the_leader_participants_and_tags_can_be_replaced_through_update(session):
    pid = project(session)
    a, b, c = person(session), person(session), person(session)
    tags = [tag(session), tag(session)]
    projects.update_project(session, pid, {"leader_person_id": a, "participant_ids": [b], "tag_ids": tags[:1]})
    result = projects.update_project(session, pid, {"leader_person_id": b, "participant_ids": [a, c], "tag_ids": tags})
    assert set(result.changed) == {"leader_person_id", "participant_ids", "tag_ids"}
    members = {(m.role, m.person_id) for m in projects.list_members(session.conn, pid)}
    assert members == {("leader", b), ("participant", a), ("participant", c)}
    assert len(projects.get_tags(session.conn, pid)) == 2
    assert projects.update_project(session, pid, {"leader_person_id": b, "participant_ids": [c, a], "tag_ids": tags}).changed == {}
    projects.update_project(session, pid, {"leader_person_id": None, "participant_ids": [], "tag_ids": []})
    assert projects.list_members(session.conn, pid) == [] and projects.get_tags(session.conn, pid) == []


# ------------------------------------------------------------------------------------------------ people, tags, comments


def test_the_leader_is_a_single_atomic_swap_and_roles_are_project_roles(session):
    pid = project(session)
    a, b, c = person(session, "אבי"), person(session, "בני"), person(session, "גיל")
    assert projects.set_leader(session, pid, a) is True and projects.set_leader(session, pid, a) is False
    assert projects.add_member(session, pid, b, "participant") is True
    assert projects.add_member(session, pid, b, "participant") is False
    assert projects.add_member(session, pid, b, "reviewer") is True
    projects.add_member(session, pid, c, "leader")  # the leader role is a swap
    listed = [(m.role, m.display_name) for m in projects.list_members(session.conn, pid)]
    assert listed == [("leader", "גיל"), ("participant", "בני"), ("reviewer", "בני")]
    assert count(session.conn, "project_member", "project_id = ? AND role = 'leader'", (pid,)) == 1
    assert projects.remove_member(session, pid, b, "participant") is True
    assert projects.remove_member(session, pid, b, "participant") is False
    assert projects.set_leader(session, pid, None) is True
    for call in (lambda: projects.add_member(session, pid, a, "owner"), lambda: projects.add_member(session, pid, a, None)):
        with refuses("invalid_value"):
            call()
    with refuses("archived_ref"):
        projects.set_leader(session, pid, person(session, archived=True))
    with refuses("entity_not_found"):
        projects.add_member(session, pid, 987654, "observer")
    ops = audit_ops(session.conn, "project", pid)
    assert ops.count("project_leader_changed") == 3 and ops.count("project_members_changed") == 3


def test_project_tags_and_comments(session):
    pid = project(session)
    red, blue = tag(session, "אדום"), tag(session, "כחול")
    assert projects.set_tags(session, pid, [blue, red]) is True and projects.set_tags(session, pid, [red, blue]) is False
    assert [g["name"] for g in projects.get_tags(session.conn, pid)] == ["אדום", "כחול"]
    assert projects.remove_tag(session, pid, red) is True and projects.add_tag(session, pid, red) is True
    assert projects.add_tag(session, pid, red) is False
    with refuses("archived_ref"):
        projects.add_tag(session, pid, tag(session, archived=True))
    comment = projects.add_comment(session, pid, "הערה ראשונה")
    projects.add_comment(session, pid, "הערה שנייה")
    assert [c.body for c in projects.list_comments(session.conn, pid)] == ["הערה ראשונה", "הערה שנייה"]
    assert [c.body for c in projects.list_comments(session.conn, pid, newest_first=True)][0] == "הערה שנייה"
    assert projects.edit_comment(session, comment, "ערוכה") is True and projects.edit_comment(session, comment, "ערוכה") is False
    projects.delete_comment(session, comment)
    assert len(projects.list_comments(session.conn, pid)) == 1
    with refuses("required"):
        projects.add_comment(session, pid, "  ")
    projects.archive_project(session, pid)
    for call in (lambda: projects.add_comment(session, pid, "x"), lambda: projects.add_tag(session, pid, blue),
                 lambda: projects.add_member(session, pid, person(session), "observer")):
        with refuses("item_archived"):
            call()


# ------------------------------------------------------------------------------------------------ move


def test_moving_a_project_moves_everything_below_it_and_recomputes_both_chains(session):
    old_root, new_root = project(session), project(session)
    moving = project(session, parent_id=old_root)
    inner = project(session, parent_id=moving)
    task(session, project_id=inner, state="completed")
    task(session, project_id=old_root)
    assert project_pct(session.conn, old_root) == pytest.approx(50.0)
    assert project_pct(session.conn, new_root) is None
    assert projects.move_project(session, moving, new_root, reason="ארגון מחדש") is True
    assert projects.project_path(session.conn, inner) == (
        projects.get_project(session.conn, new_root).name, projects.get_project(session.conn, moving).name,
        projects.get_project(session.conn, inner).name)
    assert project_pct(session.conn, old_root) == pytest.approx(0.0)
    assert project_pct(session.conn, new_root) == pytest.approx(100.0)
    moved = audit_rows(session.conn, "project", moving, "project_moved")[0]
    assert moved["reason"] == "ארגון מחדש" and audit_changes(moved)["parent_id"] == [old_root, new_root]
    assert audit_changes(moved)["parent"][1] == projects.get_project(session.conn, new_root).name
    assert progress_rows(session.conn, "project", new_root)[-1]["note"] == "project_moved"
    assert_caches_fresh(session.conn)
    assert projects.move_project(session, moving, new_root) is False  # already there
    assert projects.move_project(session, moving, None) is True
    assert row(session.conn, moving)["parent_id"] is None and project_pct(session.conn, new_root) is None


def test_move_refusals(session):
    root = project(session, "שורש")
    child = project(session, "ילד", parent_id=root)
    grandchild = project(session, "נכד", parent_id=child)
    other = project(session, "אחר")
    twin = project(session, "ילד", parent_id=other)
    archived = project(session)
    projects.archive_project(session, archived)
    before = db_fingerprint(session.conn)
    with refuses("cycle"):
        projects.move_project(session, root, grandchild)
    with refuses("cycle"):
        projects.move_project(session, root, root)
    with refuses("duplicate_name"):
        projects.move_project(session, child, other)  # a sibling named "ילד" is already there
    with refuses("container_archived"):
        projects.move_project(session, child, archived)
    with refuses("entity_not_found"):
        projects.move_project(session, child, 987654)
    with refuses("entity_not_found"):
        projects.move_project(session, 987654, other)
    with refuses("invalid_value"):
        projects.move_project(session, child, "1")
    assert db_fingerprint(session.conn) == before
    projects.archive_project(session, twin)
    with refuses("item_archived"):
        projects.move_project(session, twin, root)
    only_root = work_type(session, applies_subproject=False)
    typed = project(session, "מוקלד", work_type_id=only_root)
    with refuses("type_not_applicable"):
        projects.move_project(session, typed, root)


def test_a_move_cannot_make_the_tree_deeper_than_the_limit(session):
    chain = tree(session, MAX_PROJECT_DEPTH - 1)
    sub = project(session, "ענף")
    project(session, "עלה", parent_id=sub)  # a two-level sub-tree
    with refuses("depth_limit"):
        projects.move_project(session, sub, chain[-1])  # 11 + 2 = 13
    shallow = project(session, "שטוח")
    assert projects.move_project(session, shallow, chain[-1]) is True  # 11 + 1 = 12
    assert_caches_fresh(session.conn)


def test_moving_an_archived_project_is_refused_and_a_sibling_with_an_archived_name_is_fine(session):
    root, other = project(session), project(session)
    old = project(session, "כפול", parent_id=other)
    projects.archive_project(session, old)
    mover = project(session, "כפול", parent_id=root)
    assert projects.move_project(session, mover, other) is True


# ------------------------------------------------------------------------------------------------ archive and restore


def test_archiving_an_empty_project_keeps_its_state_and_is_idempotent(session):
    pid = project(session, state="in_progress")
    result = projects.archive_project(session, pid)
    assert (result.projects, result.tasks, result.changed) == (1, 0, True)
    r = row(session.conn, pid)
    assert r["archived_at"] and r["state"] == "in_progress"
    assert projects.archive_project(session, pid) == projects.ArchiveResult(0, 0)
    assert projects.get_project(session.conn, pid).archived is True
    assert projects.restore_project(session, pid).projects == 1
    assert row(session.conn, pid)["archived_at"] is None and row(session.conn, pid)["state"] == "in_progress"
    assert projects.restore_project(session, pid) == projects.ArchiveResult(0, 0)
    assert audit_ops(session.conn, "project", pid)[-2:] == ["project_archived", "project_restored"]


def test_a_project_with_active_items_is_refused_with_the_counts(session):
    root = project(session)
    sub = project(session, parent_id=root)
    task(session, project_id=root)
    task(session, project_id=sub)
    gone = task(session, project_id=sub)
    tasks.archive_task(session, gone)  # archived items do not block
    items = projects.active_items(session.conn, root)
    assert (items.subprojects, items.tasks, items.any) == (1, 2, True)
    with refuses("has_active_items") as info:
        projects.archive_project(session, root)
    assert (info.value.params["subprojects"], info.value.params["tasks"]) == (1, 2)
    assert "1" in info.value.user_message() and "2" in info.value.user_message()
    assert row(session.conn, root)["archived_at"] is None
    with refuses("entity_not_found"):
        projects.active_items(session.conn, 987654)


def test_archiving_with_descendants_uses_one_timestamp_and_one_batch(session):
    root = project(session)
    sub = project(session, parent_id=root)
    keep_out = task(session, project_id=sub)
    tasks.archive_task(session, keep_out)  # archived EARLIER, on its own
    live = [task(session, project_id=root), task(session, project_id=sub, state="completed")]
    result = projects.archive_project(session, root, include_descendants=True)
    assert (result.projects, result.tasks) == (2, 2)
    stamps = {r[0] for r in session.conn.execute(
        "SELECT archived_at FROM project WHERE id IN (?, ?) UNION SELECT archived_at FROM task WHERE id IN (?, ?)",
        (root, sub, *live))}
    assert len(stamps) == 1
    batches = {r["batch_uid"] for r in audit_rows(session.conn, "task", live[0], "task_archived")}
    batches |= {r["batch_uid"] for r in audit_rows(session.conn, "project", sub, "project_archived")}
    assert len(batches) == 1 and None not in batches
    assert tasks.get_task(session.conn, live[1]).state == "completed"  # states are kept
    assert_caches_fresh(session.conn)


def test_restoring_with_descendants_brings_back_only_what_was_archived_with_it(session):
    root = project(session)
    sub_old = project(session, "ישן", parent_id=root)
    projects.archive_project(session, sub_old)  # archived separately, earlier
    sub = project(session, "פעיל", parent_id=root)
    separate = task(session, project_id=root)
    tasks.archive_task(session, separate)
    together = task(session, project_id=sub)
    projects.archive_project(session, root, include_descendants=True)
    result = projects.restore_project(session, root, include_descendants=True)
    assert (result.projects, result.tasks) == (2, 1)  # root + sub, and the one task archived together
    assert row(session.conn, sub)["archived_at"] is None and tasks.get_task(session.conn, together).archived is False
    assert row(session.conn, sub_old)["archived_at"] is not None  # stays archived
    assert tasks.get_task(session.conn, separate).archived is True
    assert project_pct(session.conn, root) == pytest.approx(0.0)
    assert_caches_fresh(session.conn)


def test_restoring_only_the_project_leaves_its_items_archived(session):
    root = project(session)
    child_task = task(session, project_id=root)
    projects.archive_project(session, root, include_descendants=True)
    assert projects.restore_project(session, root) == projects.ArchiveResult(1, 0)
    assert tasks.get_task(session.conn, child_task).archived is True
    assert projects.active_items(session.conn, root).tasks == 0


def test_restore_needs_a_live_parent_and_a_free_name_or_an_explicit_new_parent(session):
    parent, other = project(session, "אב"), project(session, "אחר")
    child = project(session, "ילד", parent_id=parent)
    projects.archive_project(session, parent, include_descendants=True)
    with refuses("container_archived"):
        projects.restore_project(session, child)
    assert projects.restore_project(session, child, new_parent_id=other) == projects.ArchiveResult(1, 0)
    assert row(session.conn, child)["parent_id"] == other
    gone = project(session, "כפול", parent_id=other)
    projects.archive_project(session, gone)
    project(session, "כפול", parent_id=other)  # the name was given to another project meanwhile
    with refuses("duplicate_name"):
        projects.restore_project(session, gone)
    assert projects.restore_project(session, gone, new_parent_id=None).projects == 1
    assert row(session.conn, gone)["parent_id"] is None
    another = project(session)
    projects.archive_project(session, another)
    with refuses("container_archived"):
        projects.restore_project(session, another, new_parent_id=parent)
    with refuses("entity_not_found"):
        projects.restore_project(session, another, new_parent_id=987654)
    with refuses("entity_not_found"):
        projects.restore_project(session, 987654)


def test_restoring_under_a_new_parent_cannot_loop_or_exceed_the_depth(session):
    root = project(session)
    child = project(session, parent_id=root)
    leaf = project(session, parent_id=child)
    projects.archive_project(session, root, include_descendants=True)
    with refuses("container_archived"):
        projects.restore_project(session, root, new_parent_id=leaf)  # inside its own (archived) sub-tree: no loop possible
    chain = tree(session, MAX_PROJECT_DEPTH)
    with refuses("depth_limit"):
        projects.restore_project(session, root, include_descendants=True, new_parent_id=chain[-1])
    assert row(session.conn, root)["archived_at"] is not None


# ------------------------------------------------------------------------------------------------ delete


def test_an_untouched_project_can_be_deleted_with_its_policy_and_comments(session):
    parent = project(session)
    pid = project(session, parent_id=parent)
    deadlines.set_policy(session, "project", pid, approaching_days=5, extended_days=2)
    projects.add_comment(session, pid, "הערה")
    projects.delete_project(session, pid)
    assert count(session.conn, "project", "id = ?", (pid,)) == 0
    assert count(session.conn, "comment", "entity_kind = 'project' AND entity_id = ?", (pid,)) == 0
    assert all(p.scope_id != pid for p in deadlines.list_policies(session.conn))  # the override went with it
    assert audit_ops(session.conn, "project", pid)[-1] == "project_deleted"
    with refuses("entity_not_found"):
        projects.delete_project(session, pid)


def test_delete_is_refused_while_the_project_holds_anything(session):
    parent = project(session)
    child = project(session, parent_id=parent)
    with refuses("in_use"):
        projects.delete_project(session, parent)  # a sub-project
    holder = project(session)
    held = task(session, project_id=holder)
    with refuses("in_use"):
        projects.delete_project(session, holder)
    tasks.archive_task(session, held)
    with refuses("in_use"):
        projects.delete_project(session, holder)  # archived tasks still count
    projects.archive_project(session, child)
    with refuses("in_use"):
        projects.delete_project(session, parent)  # so do archived sub-projects
    assert count(session.conn, "project") == 3


def test_a_project_with_any_history_cannot_be_deleted_only_archived(session):
    acts = [
        lambda s, p: projects.update_project(s, p, {"notes": "שינוי"}),
        lambda s, p: projects.set_state(s, p, "in_progress"),
        lambda s, p: projects.update_project(s, p, {"current_due": "2026-09-01"}),
        lambda s, p: projects.set_leader(s, p, person(s)),
        lambda s, p: projects.add_tag(s, p, tag(s)),
        lambda s, p: projects.add_relation(s, p, project(s)),
        lambda s, p: (projects.archive_project(s, p), projects.restore_project(s, p)),
    ]
    for index, act in enumerate(acts):
        pid = project(session)
        act(session, pid)
        with refuses("has_history"):
            projects.delete_project(session, pid)
        assert count(session.conn, "project", "id = ?", (pid,)) == 1, index


def test_a_project_with_a_process_instance_is_in_use(session):
    from helpers_workflow import make_linear

    built = make_linear(session, unique("תהליך"), ("א", "ב"), publish=True)
    pid = project(session)
    stamp = "2026-06-01T00:00:00.000000Z"
    session.conn.execute(
        "INSERT INTO workflow_instance (uid, project_id, version_id, status, started_at, created_at, updated_at)"
        " VALUES (?, ?, ?, 'active', ?, ?, ?)",
        (unique("u"), pid, built.version_id, stamp, stamp, stamp),
    )
    with refuses("in_use"):
        projects.delete_project(session, pid)


def test_deleting_an_untouched_sub_project_leaves_the_parent_figure_exact(session):
    root = project(session)
    task(session, project_id=root, state="completed")
    child = project(session, parent_id=root)
    assert project_pct(session.conn, root) == pytest.approx(100.0)
    projects.delete_project(session, child)
    assert project_pct(session.conn, root) == pytest.approx(100.0)
    assert audit_ops(session.conn, "project", child)[-1] == "project_deleted"
    assert_caches_fresh(session.conn)
    busy = project(session, parent_id=root)
    task(session, project_id=busy)  # a task: its figure has history, but "it holds a task" is the reason given
    with refuses("in_use"):
        projects.delete_project(session, busy)


# ------------------------------------------------------------------------------------------------ deep copy


def build_source(session):
    """A project with two levels, tasks with steps, a dependency between two tasks, people, tags and classification."""
    lead, member = person(session, "מנהלת"), person(session, "חבר")
    red = tag(session, unique("תגית"))
    pid = project(
        session, unique("מקור"), summary="תקציר", objectives="יעדים", category_id=category(session), priority_id=priority(session),
        state="in_progress", planned_start="2026-06-01", current_due="2026-09-01", progress_weighting="effort",
        budget_planned=900, leader_person_id=lead, participant_ids=[member], tag_ids=[red], notes="הערה",
    )
    sub = project(session, "תת", parent_id=pid, current_due="2026-08-01")
    first = task(session, "משימה א", project_id=pid, estimated_effort_h=4, state="in_progress", current_due="2026-07-01",
                 owner_person_id=lead, tag_ids=[red])
    second = task(session, "משימה ב", project_id=sub, estimated_effort_h=2)
    add_steps(session, first, 3, done=2)
    tasks.add_dependency(session, first, second, "SS", 2)
    archived = task(session, "משימה ארכיונית", project_id=pid)
    tasks.archive_task(session, archived)
    gone_sub = project(session, "תת ארכיונית", parent_id=pid)
    projects.archive_project(session, gone_sub)
    projects.add_comment(session, pid, "הערה להעתקה")
    projects.add_relation(session, pid, project(session))
    deadlines.set_policy(session, "project", pid, approaching_days=9, extended_days=1)
    return SimpleNamespaceLike(pid=pid, sub=sub, first=first, second=second, lead=lead, member=member, tag=red)


class SimpleNamespaceLike:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def test_a_shallow_copy_takes_the_definition_and_the_people_but_no_history(session):
    src = build_source(session)
    copy = projects.duplicate_project(session, src.pid)
    r, o = row(session.conn, copy), row(session.conn, src.pid)
    assert r["name"] == f"{o['name']} - עותק"
    assert (r["parent_id"], r["state"], r["summary"], r["objectives"], r["budget_planned"], r["progress_weighting"],
            r["category_id"], r["priority_id"], r["notes"]) == (
        o["parent_id"], "not_started", o["summary"], o["objectives"], o["budget_planned"], o["progress_weighting"],
        o["category_id"], o["priority_id"], o["notes"])
    assert (r["current_due"], r["baseline_due"], r["planned_start"], r["completed_at"]) == (None, None, None, None)
    assert r["status_label_id"] == work_common.default_label_id(session.conn, "not_started")
    members = {(m.role, m.person_id) for m in projects.list_members(session.conn, copy)}
    assert members == {("leader", src.lead), ("participant", src.member)}
    assert [g["id"] for g in projects.get_tags(session.conn, copy)] == [src.tag]
    assert count(session.conn, "task", "project_id = ?", (copy,)) == 0 and count(session.conn, "project", "parent_id = ?", (copy,)) == 0
    assert projects.list_comments(session.conn, copy) == [] and projects.list_relations(session.conn, copy) == []
    assert any(p.scope_id == src.pid for p in deadlines.list_policies(session.conn))  # the source keeps its override
    assert all(p.scope_id != copy for p in deadlines.list_policies(session.conn))  # a copy does not get one
    assert audit_ops(session.conn, "project", copy) == ["project_duplicated"]
    assert audit_changes(audit_rows(session.conn, "project", copy)[0])["source_project_id"] == [None, src.pid]
    assert progress_rows(session.conn, "project", copy) == [] and deadline_rows(session.conn, "project", copy) == []
    assert_caches_fresh(session.conn)


def test_copy_names_are_numbered_among_the_active_siblings(session):
    pid = project(session, "בדיקה")
    names_made = [row(session.conn, projects.duplicate_project(session, pid))["name"] for _ in range(3)]
    assert names_made == ["בדיקה - עותק", "בדיקה - עותק 2", "בדיקה - עותק 3"]
    copy_of_copy = row(session.conn, projects.duplicate_project(session, projects.list_projects(session.conn, ProjectQuery(text="עותק 2"))[0].id))["name"]
    assert copy_of_copy == "בדיקה - עותק 2 - עותק"
    explicit = projects.duplicate_project(session, pid, name="  שם מפורש ")
    assert row(session.conn, explicit)["name"] == "שם מפורש"
    with refuses("duplicate_name"):
        projects.duplicate_project(session, pid, name="שם מפורש")
    with refuses("required"):
        projects.duplicate_project(session, pid, name="  ")


def test_a_deep_copy_mirrors_the_active_structure_and_resets_everything_else(session):
    src = build_source(session)
    copy = projects.duplicate_project(session, src.pid, deep=True, name="עותק עמוק")
    live_copy = projects.list_projects(session.conn, ProjectQuery(under_id=copy, today=TODAY))
    assert [p.name for p in live_copy] == ["תת"]  # the archived sub-project is not copied
    sub_copy = live_copy[0]
    assert sub_copy.parent_id == copy and sub_copy.state == "not_started" and sub_copy.current_due is None
    copied_tasks = tasks.list_tasks(session.conn, tasks.TaskQuery(project_id=copy, today=TODAY))
    assert sorted(t.title for t in copied_tasks) == ["משימה א", "משימה ב"]  # the archived task is not copied
    first_copy = next(t for t in copied_tasks if t.title == "משימה א")
    assert (first_copy.state, first_copy.current_due, first_copy.owner_person_id) == ("not_started", None, src.lead)
    assert first_copy.tag_names and first_copy.steps_total == 3 and first_copy.steps_done == 0  # steps reset to open
    assert first_copy.estimated_effort_h == 4
    second_copy = next(t for t in copied_tasks if t.title == "משימה ב")
    assert [(d.predecessor_id, d.successor_id, d.kind, d.lag_days) for d in tasks.list_dependencies(session.conn, second_copy.id, "in")] == [
        (first_copy.id, second_copy.id, "SS", 2)]
    assert tasks.get_task(session.conn, src.first).steps_done == 2  # the source is untouched
    assert {d.predecessor_id for d in tasks.list_dependencies(session.conn, src.second, "in")} == {src.first}
    batches = {r["batch_uid"] for r in audit_rows(session.conn, "project", copy)}
    batches |= {r["batch_uid"] for r in audit_rows(session.conn, "task", first_copy.id)}
    assert len(batches) == 1 and None not in batches  # one batch for the whole copy
    assert project_pct(session.conn, copy) == pytest.approx(0.0)
    assert_caches_fresh(session.conn)
    assert count(session.conn, "task_dependency") == 2 and count(session.conn, "comment") == 1


def test_copy_options_keep_dates_and_pick_tasks_or_sub_projects(session):
    src = build_source(session)
    dated = projects.duplicate_project(session, src.pid, deep=True, keep_dates=True)
    r = row(session.conn, dated)
    assert (r["current_due"], r["baseline_due"], r["planned_start"]) == ("2026-09-01", "2026-09-01", "2026-06-01")
    first = tasks.list_tasks(session.conn, tasks.TaskQuery(project_id=dated, text="משימה א", today=TODAY))[0]
    assert first.current_due == "2026-07-01" and first.baseline_due == "2026-07-01"
    only_tasks = projects.duplicate_project(session, src.pid, with_tasks=True)
    assert count(session.conn, "task", "project_id = ?", (only_tasks,)) == 1 and count(session.conn, "project", "parent_id = ?", (only_tasks,)) == 0
    only_subs = projects.duplicate_project(session, src.pid, with_subprojects=True)
    assert count(session.conn, "project", "parent_id = ?", (only_subs,)) == 1 and count(session.conn, "task", "project_id = ?", (only_subs,)) == 0
    assert_caches_fresh(session.conn)


def test_a_copy_can_go_under_another_parent_or_to_the_top(session):
    parent, other = project(session), project(session)
    child = project(session, "ילד", parent_id=parent)
    under_other = projects.duplicate_project(session, child, parent_id=other)
    assert row(session.conn, under_other)["parent_id"] == other and row(session.conn, under_other)["name"] == "ילד - עותק"
    top = projects.duplicate_project(session, child, parent_id=None)
    assert row(session.conn, top)["parent_id"] is None
    assert row(session.conn, projects.duplicate_project(session, child))["parent_id"] == parent
    projects.archive_project(session, other, include_descendants=True)
    with refuses("container_archived"):
        projects.duplicate_project(session, child, parent_id=other)
    with refuses("entity_not_found"):
        projects.duplicate_project(session, child, parent_id=987654)
    with refuses("entity_not_found"):
        projects.duplicate_project(session, 987654)


def test_a_deep_copy_that_would_be_too_deep_copies_nothing(session):
    chain = tree(session, MAX_PROJECT_DEPTH - 1)
    source = project(session, "מקור")
    project(session, "ילד", parent_id=source)
    before = db_fingerprint(session.conn)
    with refuses("depth_limit"):
        projects.duplicate_project(session, source, deep=True, parent_id=chain[-1])
    assert db_fingerprint(session.conn) == before
    assert projects.duplicate_project(session, source, parent_id=chain[-1])  # the single project still fits


def test_an_archived_project_can_be_copied_into_an_active_one(session):
    source = project(session, "ישן")
    task(session, "פעילה", project_id=source)
    projects.archive_project(session, source, include_descendants=True)
    copy = projects.duplicate_project(session, source)
    assert row(session.conn, copy)["archived_at"] is None
    assert projects.duplicate_project(session, source, deep=True) != copy  # archived tasks are not copied
    assert count(session.conn, "task", "archived_at IS NULL") == 0


def test_a_deep_copy_does_not_carry_archived_classification_or_people(session):
    gone_person, gone_tag, gone_category = person(session), tag(session), category(session)
    source = project(session, category_id=gone_category, leader_person_id=gone_person, tag_ids=[gone_tag])
    from researchmanager.core import people

    cls.archive_category(session, gone_category)
    cls.archive_tag(session, gone_tag)
    people.archive_person(session, gone_person)
    copy = projects.get_project(session.conn, projects.duplicate_project(session, source))
    assert copy.category_id is None and copy.leader_person_id is None and copy.tag_names == ()


# ------------------------------------------------------------------------------------------------ relations


def test_relations_are_symmetric_stored_once_and_audited_on_both_sides(session):
    a, b, c = project(session, "אלף"), project(session, "בית"), project(session, "גימל")
    assert projects.add_relation(session, b, a, "תלויים זה בזה") is True
    assert projects.add_relation(session, a, b, "תלויים זה בזה") is False  # same pair, same note
    assert count(session.conn, "project_relation") == 1
    assert session.conn.execute("SELECT project_id, related_id FROM project_relation").fetchone()[:] == (a, b)
    assert [(r.related_id, r.related_name, r.note) for r in projects.list_relations(session.conn, a)] == [(b, "בית", "תלויים זה בזה")]
    assert [(r.related_id, r.related_name) for r in projects.list_relations(session.conn, b)] == [(a, "אלף")]
    assert projects.add_relation(session, a, b, "הערה חדשה") is True  # only the note changes
    assert projects.list_relations(session.conn, b)[0].note == "הערה חדשה"
    projects.add_relation(session, a, c)
    assert [r.related_name for r in projects.list_relations(session.conn, a)] == ["בית", "גימל"]
    assert projects.remove_relation(session, c, a) is True and projects.remove_relation(session, c, a) is False
    assert audit_ops(session.conn, "project", a).count("project_relation_added") == 3
    assert audit_ops(session.conn, "project", c)[-1] == "project_relation_removed"
    assert audit_changes(audit_rows(session.conn, "project", a, "project_relation_added")[0])["related"] == [None, "בית"]
    projects.archive_project(session, b)
    assert projects.list_relations(session.conn, a)[0].related_archived is True  # still listed: history keeps it


def test_relation_refusals(session):
    a, b = project(session), project(session)
    gone = project(session)
    projects.archive_project(session, gone)
    with refuses("self_relation"):
        projects.add_relation(session, a, a)
    with refuses("archived_ref"):
        projects.add_relation(session, a, gone)
    with refuses("item_archived"):
        projects.add_relation(session, gone, a)
    with refuses("entity_not_found"):
        projects.add_relation(session, a, 987654)
    with refuses("entity_not_found"):
        projects.add_relation(session, 987654, a)
    with refuses("invalid_value"):
        projects.add_relation(session, a, "2")
    with refuses("too_long"):
        projects.add_relation(session, a, b, "א" * 1001)
    with refuses("entity_not_found"):
        projects.list_relations(session.conn, 987654)
    assert projects.remove_relation(session, a, b) is False
    assert count(session.conn, "project_relation") == 0


def test_a_relation_does_not_block_archiving_and_counts_as_history_for_delete(session):
    a, b = project(session), project(session)
    projects.add_relation(session, a, b)
    with refuses("has_history"):
        projects.delete_project(session, a)
    projects.archive_project(session, a)


# ------------------------------------------------------------------------------------------------ reads


@pytest.fixture
def forest(session):
    """Projects for the read tests; handles by key."""
    f = type("Forest", (), {})()
    f.session, f.conn = session, session.conn
    f.alice, f.bob = person(session, "אליס"), person(session, "בוב")
    f.red, f.blue = tag(session, "אדום"), tag(session, "כחול")
    f.urgent = cls.create_priority(session, "דחיפות עליונה", rank=1)
    f.cat = category(session, "קטגוריה ראשית")
    f.parent_subject = subject(session, "נושא אב")
    f.child_subject = subject(session, "נושא בן", parent_id=f.parent_subject)
    f.wtype = work_type(session, "סוג מחקר")
    f.p = {}
    f.p["a"] = project(session, "מחקר מים", leader_person_id=f.alice, tag_ids=[f.red], priority_id=f.urgent,
                       current_due="2026-06-10", state="in_progress", summary="בדיקת איכות", notes="לבדוק אנשים")
    f.p["b"] = project(session, "ניסוי כימיה", parent_id=f.p["a"], leader_person_id=f.bob, tag_ids=[f.red, f.blue],
                       category_id=f.cat, subject_id=f.child_subject, work_type_id=f.wtype, current_due="2026-06-20")
    f.p["c"] = project(session, "סקירה", parent_id=f.p["b"], current_due="2026-06-15", state="completed",
                       actual_finish="2026-06-15")
    f.p["d"] = project(session, "תקציב", state="waiting")
    f.p["e"] = project(session, "בוטל", state="cancelled", current_due="2026-05-01")
    f.p["old"] = project(session, "ארכיון", current_due="2026-05-01")
    projects.archive_project(session, f.p["old"])
    return f


def test_the_default_list_is_every_active_project_by_name(forest):
    assert names(forest.conn) == sorted(["מחקר מים", "ניסוי כימיה", "סקירה", "תקציב", "בוטל"], key=work_common.name_key)
    assert "ארכיון" in names(forest.conn, include_archived=True) and names(forest.conn, only_archived=True) == ["ארכיון"]
    assert projects.count_projects(forest.conn) == 5
    assert projects.count_projects(forest.conn, ProjectQuery(include_archived=True)) == 6


def test_structure_filters(forest):
    assert names(forest.conn, roots_only=True, order_by="id") == ["מחקר מים", "תקציב", "בוטל"]
    assert names(forest.conn, parent_id=forest.p["a"]) == ["ניסוי כימיה"]
    assert names(forest.conn, under_id=forest.p["a"], order_by="id") == ["ניסוי כימיה", "סקירה"]  # every depth
    assert names(forest.conn, under_id=forest.p["c"]) == []
    assert names(forest.conn, under_id=987654) == []
    with refuses("invalid_value"):
        names(forest.conn, parent_id="1")


def test_attribute_filters(forest):
    assert names(forest.conn, states=("waiting", "cancelled"), order_by="id") == ["תקציב", "בוטל"]
    with refuses("invalid_state"):
        names(forest.conn, states=("finished",))
    assert names(forest.conn, leader_person_id=forest.alice) == ["מחקר מים"]
    assert names(forest.conn, leader_person_id=[forest.alice, forest.bob], order_by="id") == ["מחקר מים", "ניסוי כימיה"]
    assert names(forest.conn, tag_id=forest.red, order_by="id") == ["מחקר מים", "ניסוי כימיה"]
    assert names(forest.conn, tag_id=forest.blue) == ["ניסוי כימיה"]
    assert names(forest.conn, priority_id=forest.urgent) == ["מחקר מים"]
    assert names(forest.conn, category_id=forest.cat) == ["ניסוי כימיה"]
    assert names(forest.conn, work_type_id=forest.wtype) == ["ניסוי כימיה"]
    assert names(forest.conn, subject_id=forest.parent_subject) == ["ניסוי כימיה"]  # via the sub-subject
    assert names(forest.conn, status_label_id=[]) == names(forest.conn)
    assert names(forest.conn, leader_person_id=forest.alice, states=("completed",)) == []


def test_due_range_and_overdue(forest):
    assert names(forest.conn, due_from="2026-06-15", due_to="2026-06-20", order_by="id") == ["ניסוי כימיה", "סקירה"]
    assert names(forest.conn, due_to=date(2026, 6, 10), order_by="id") == ["מחקר מים", "בוטל"]
    with refuses("bad_date"):
        names(forest.conn, due_from="yesterday")
    assert names(forest.conn, only_overdue=True) == ["מחקר מים"]  # not completed, cancelled or archived
    later = projects.list_projects(forest.conn, ProjectQuery(only_overdue=True, today="2026-06-21", order_by="id"))
    assert [p.name for p in later] == ["מחקר מים", "ניסוי כימיה"]
    assert projects.count_projects(forest.conn, ProjectQuery(only_overdue=True, today=date(2026, 6, 21))) == 2


def test_ordering_and_paging(forest):
    assert names(forest.conn, order_by="id", descending=True)[0] == "בוטל"
    assert names(forest.conn, order_by="due") == ["בוטל", "מחקר מים", "סקירה", "ניסוי כימיה", "תקציב"]  # undated last
    assert names(forest.conn, order_by="due", descending=True) == ["ניסוי כימיה", "סקירה", "מחקר מים", "בוטל", "תקציב"]
    assert names(forest.conn, order_by="priority")[0] == "מחקר מים"
    assert names(forest.conn, order_by="state") == ["ניסוי כימיה", "מחקר מים", "תקציב", "סקירה", "בוטל"]  # lifecycle order
    progress = projects.list_projects(forest.conn, ProjectQuery(order_by="progress", descending=True, today=TODAY))
    figures = [p.progress_pct for p in progress]
    present = [v for v in figures if v is not None]
    assert present == sorted(present, reverse=True) and figures[len(present):] == [None] * (len(figures) - len(present))
    with refuses("invalid_value"):
        names(forest.conn, order_by="colour")
    pages = [names(forest.conn, order_by="id", limit=2, offset=o) for o in (0, 2, 4, 6)]
    assert pages == [["מחקר מים", "ניסוי כימיה"], ["סקירה", "תקציב"], ["בוטל"], []]
    assert projects.count_projects(forest.conn, ProjectQuery(limit=1)) == 5
    for bad in (ProjectQuery(limit=-1), ProjectQuery(limit=True), ProjectQuery(offset=2), ProjectQuery(limit=1, offset=-1)):
        with refuses("invalid_value"):
            projects.list_projects(forest.conn, bad)


def test_search_is_hebrew_aware_and_literal(forest, session):
    assert names(forest.conn, text="מים") == ["מחקר מים"]
    assert names(forest.conn, text="מימ") == ["מחקר מים"]  # final letter typed as a regular one
    assert names(forest.conn, text="אַיכות") == ["מחקר מים"]  # niqqud in the query, summary hit
    assert names(forest.conn, text="אנשים") == ["מחקר מים"]  # notes
    assert names(forest.conn, text="‏מחקר‎ מים") == ["מחקר מים"]
    assert names(forest.conn, text="מחקר ניסוי") == []  # every word must match
    assert names(forest.conn, text="  ") == names(forest.conn)
    project(session, "הצלחה של 100% בניסוי", description="קובץ_נתונים")
    assert names(forest.conn, text="100%") == ["הצלחה של 100% בניסוי"]
    assert names(forest.conn, text="_") == ["הצלחה של 100% בניסוי"]
    assert names(forest.conn, text="'; DROP TABLE project; --") == []
    assert count(session.conn, "project", "name = 'מחקר מים'") == 1


def test_a_project_row_shows_the_derived_figures(forest):
    a = projects.get_project(forest.conn, forest.p["a"], today=TODAY)
    assert (a.leader_name, a.tag_names, a.priority_name, a.priority_rank) == ("אליס", ("אדום",), "דחיפות עליונה", 1)
    assert (a.task_count, a.subproject_count, a.depth, a.path) == (0, 1, 1, ("מחקר מים",))
    assert a.deadline.status.value == "extended_delay" and a.deadline.remaining_days == -5
    c = projects.get_project(forest.conn, forest.p["c"], today=TODAY)
    assert c.path == ("מחקר מים", "ניסוי כימיה", "סקירה") and c.depth == 3
    assert c.deadline.status.value == "completed_on_time"
    b = projects.get_project(forest.conn, forest.p["b"], today=TODAY)
    assert (b.category_name, b.subject_name, b.work_type_name, b.leader_name) == ("קטגוריה ראשית", "נושא בן", "סוג מחקר", "בוב")
    assert projects.get_project(forest.conn, forest.p["old"]).archived is True
    assert projects.get_project(forest.conn, forest.p["e"], today=TODAY).deadline.status.value == "inactive"
    with refuses("entity_not_found"):
        projects.get_project(forest.conn, 987654)
    with refuses("bad_date"):
        projects.get_project(forest.conn, forest.p["a"], today="soon")


def test_counts_cover_only_active_direct_children(forest, session):
    pid = forest.p["a"]
    live, gone = task(session, project_id=pid), task(session, project_id=pid)
    tasks.archive_task(session, gone)
    projects.archive_project(session, project(session, "ענף ארכיוני", parent_id=pid))
    a = projects.get_project(forest.conn, pid, today=TODAY)
    assert (a.task_count, a.subproject_count) == (1, 1) and live


def test_a_deadline_policy_changes_the_project_status(forest):
    deadlines.set_policy(forest.session, "project", forest.p["a"], approaching_days=3, extended_days=10)
    assert projects.get_project(forest.conn, forest.p["a"], today=TODAY).deadline.status.value == "overdue"


def test_the_tree_nests_sorts_and_hides_archived_branches(forest):
    roots = projects.project_tree(forest.conn, today=TODAY)
    assert [n.project.name for n in roots] == sorted(["מחקר מים", "תקציב", "בוטל"], key=work_common.name_key)
    water = next(n for n in roots if n.project.id == forest.p["a"])
    assert [c.project.name for c in water.children] == ["ניסוי כימיה"]
    assert [p.name for p in water.walk()] == ["מחקר מים", "ניסוי כימיה", "סקירה"]
    only = projects.project_tree(forest.conn, root_id=forest.p["b"], today=TODAY)
    assert len(only) == 1 and [p.name for p in only[0].walk()] == ["ניסוי כימיה", "סקירה"]
    assert "ארכיון" not in [p.name for n in roots for p in n.walk()]
    everything = projects.project_tree(forest.conn, include_archived=True, today=TODAY)
    assert "ארכיון" in [p.name for n in everything for p in n.walk()]
    projects.archive_project(forest.session, forest.p["b"], include_descendants=True)
    pruned = projects.project_tree(forest.conn, today=TODAY)
    assert "סקירה" not in [p.name for n in pruned for p in n.walk()]  # nothing below an archived project shows
    with refuses("entity_not_found"):
        projects.project_tree(forest.conn, root_id=987654)


def test_the_tree_survives_a_damaged_parent_ring(session):
    a = project(session, "א")
    b = project(session, "ב", parent_id=a)
    session.conn.execute("DROP TRIGGER project_no_cycle")  # damage the file the way an outside edit could
    session.conn.execute("UPDATE project SET parent_id = ? WHERE id = ?", (b, a))  # a -> b -> a
    assert projects.project_tree(session.conn, root_id=a, today=TODAY)  # terminates
    assert projects.project_path(session.conn, a)  # terminates


def test_listing_hundreds_of_projects_stays_fast(session):
    conn = session.conn
    rows = [
        (f"uid-{n:04d}", None if n % 10 == 1 else ((n - 1) // 10) * 10 + 1, f"פרויקט {n}", work_common.name_key(f"פרויקט {n}"),
         "2026-01-01T00:00:00.000000Z", "2026-01-01T00:00:00.000000Z")
        for n in range(1, 601)
    ]
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany("INSERT INTO project (uid, parent_id, name, name_norm, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.execute("COMMIT")
    work_progress.recompute_all(session)
    started = time.perf_counter()
    listed = projects.list_projects(conn, ProjectQuery(today=TODAY))
    tree_nodes = projects.project_tree(conn, today=TODAY)
    elapsed = time.perf_counter() - started
    assert len(listed) == 600 and sum(len(list(n.walk())) for n in tree_nodes) == 600
    assert elapsed < 5, f"listing and building a 600-project tree took {elapsed:.2f}s"
    assert_caches_fresh(conn)


# ------------------------------------------------------------------------------------------------ atomicity and read-only


def test_a_failure_midway_rolls_back_every_compound_operation(session, monkeypatch):
    root = project(session, "שורש")
    other = project(session, "אחר")
    child = project(session, "ילד", parent_id=root)
    live_task = task(session, project_id=child)
    add_steps(session, live_task, 2)
    owner = person(session)
    before = db_fingerprint(session.conn)
    explode_in(monkeypatch, work_progress, "refresh_project_chain")
    with pytest.raises(Boom):
        projects.create_project(session, "לא תישמר", parent_id=root, leader_person_id=owner)
    monkeypatch.undo()
    explode_in(monkeypatch, work_progress, "refresh_projects")
    with pytest.raises(Boom):
        projects.move_project(session, child, other)
    with pytest.raises(Boom):
        projects.duplicate_project(session, root, deep=True)
    with pytest.raises(Boom):
        projects.create_project(session, "תת ללא שמירה", parent_id=root)
    monkeypatch.undo()
    explode_in(monkeypatch, work_progress, "refresh_tasks")
    with pytest.raises(Boom):
        projects.archive_project(session, root, include_descendants=True)
    monkeypatch.undo()
    assert db_fingerprint(session.conn) == before
    projects.archive_project(session, root, include_descendants=True)
    after_archive = db_fingerprint(session.conn)
    explode_in(monkeypatch, work_progress, "refresh_tasks")
    with pytest.raises(Boom):
        projects.restore_project(session, root, include_descendants=True)
    monkeypatch.undo()
    assert db_fingerprint(session.conn) == after_archive
    assert_caches_fresh(session.conn)


def test_a_failure_while_updating_or_deleting_keeps_the_project_whole(session, monkeypatch):
    pid = project(session, "ללא שינוי", progress_weighting="equal_tasks")
    empty = project(session, "ריק")
    deadlines.set_policy(session, "project", empty, approaching_days=5, extended_days=2)
    before = db_fingerprint(session.conn)
    explode_in(monkeypatch, work_progress, "refresh_project_chain")
    with pytest.raises(Boom):
        projects.update_project(session, pid, {"progress_weighting": "effort", "notes": "x"})
    with pytest.raises(Boom):
        projects.delete_project(session, empty)
    monkeypatch.undo()
    assert db_fingerprint(session.conn) == before
    assert count(session.conn, "project", "id = ?", (empty,)) == 1


def test_read_only_session_refuses_every_project_mutation_and_changes_no_byte(ro_session):
    before = file_sha256(ro_session.path)
    calls = [
        lambda: projects.create_project(ro_session, "x"),
        lambda: projects.update_project(ro_session, 1, {"name": "x"}),
        lambda: projects.set_state(ro_session, 1, "completed"),
        lambda: projects.set_work_type(ro_session, 1, None),
        lambda: projects.set_leader(ro_session, 1, None),
        lambda: projects.add_member(ro_session, 1, 1, "participant"),
        lambda: projects.remove_member(ro_session, 1, 1, "participant"),
        lambda: projects.set_tags(ro_session, 1, []),
        lambda: projects.add_tag(ro_session, 1, 1),
        lambda: projects.remove_tag(ro_session, 1, 1),
        lambda: projects.add_comment(ro_session, 1, "x"),
        lambda: projects.edit_comment(ro_session, 1, "x"),
        lambda: projects.delete_comment(ro_session, 1),
        lambda: projects.move_project(ro_session, 1, None),
        lambda: projects.archive_project(ro_session, 1),
        lambda: projects.restore_project(ro_session, 1),
        lambda: projects.delete_project(ro_session, 1),
        lambda: projects.duplicate_project(ro_session, 1),
        lambda: projects.add_relation(ro_session, 1, 2),
        lambda: projects.remove_relation(ro_session, 1, 2),
    ]
    for call in calls:
        with pytest.raises(ReadOnlyWorkspace):
            call()
    assert projects.list_projects(ro_session.conn) == [] and projects.project_tree(ro_session.conn) == []
    assert file_sha256(ro_session.path) == before


def test_reads_leave_a_populated_file_untouched(make_workspace):
    from researchmanager.core import workspace as ws

    path = make_workspace()
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    pid = project(writer, "לקריאה", leader_person_id=person(writer), tag_ids=[tag(writer)])
    sub = project(writer, "תת", parent_id=pid)
    task(writer, project_id=sub, state="completed")
    projects.add_comment(writer, pid, "הערה")
    projects.add_relation(writer, pid, project(writer))
    writer.close()
    before = file_sha256(path)
    reader = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        fingerprint = db_fingerprint(reader.conn)
        assert [p.name for p in projects.list_projects(reader.conn, ProjectQuery(text="לקריאה", today=TODAY))] == ["לקריאה"]
        shown = projects.get_project(reader.conn, pid, today=TODAY)
        assert (shown.progress_pct, shown.subproject_count) == (100.0, 1)
        assert projects.project_tree(reader.conn, today=TODAY) and projects.list_members(reader.conn, pid)
        assert len(projects.list_comments(reader.conn, pid)) == 1 and len(projects.list_relations(reader.conn, pid)) == 1
        assert projects.active_items(reader.conn, pid).tasks == 1 and projects.get_tags(reader.conn, pid)
        assert work_progress.check_caches(reader.conn) == []
        assert db_fingerprint(reader.conn) == fingerprint
    finally:
        reader.close()
    assert file_sha256(path) == before


# ------------------------------------------------------------------------------------------------ random operations


@pytest.mark.parametrize("seed", [11, 29, 2026])
def test_the_structure_and_the_caches_stay_consistent_after_random_operations(session, seed):
    rng = random.Random(seed)
    ids = [project(session, unique("שורש")) for _ in range(3)]
    done: Counter[str] = Counter()
    refused: Counter[str] = Counter()
    for _ in range(90):
        live = [p for p in ids if row(session.conn, p)["archived_at"] is None]
        dead = [p for p in ids if row(session.conn, p)["archived_at"] is not None]
        action = rng.choice(["create", "create", "task", "move", "move", "state", "archive", "restore", "restore", "duplicate", "update"])
        if (action != "restore" and not live) or (action == "restore" and not dead):
            continue
        try:
            if action == "create":
                ids.append(project(session, unique("ילד"), parent_id=rng.choice([None, *live])))
            elif action == "task":
                task(session, project_id=rng.choice(live), state=rng.choice(["not_started", "completed", "in_progress"]),
                     estimated_effort_h=rng.choice([None, 2.0, 5.0]))
            elif action == "move":
                projects.move_project(session, rng.choice(live), rng.choice([None, *live]))
            elif action == "state":
                projects.set_state(session, rng.choice(live), rng.choice(["in_progress", "completed", "cancelled", "not_started"]))
            elif action == "archive":
                projects.archive_project(session, rng.choice(live), include_descendants=True)
            elif action == "restore":
                projects.restore_project(
                    session, rng.choice(dead), include_descendants=rng.random() < 0.5, new_parent_id=rng.choice([work_common.KEEP, None])
                )
            elif action == "duplicate" and len(ids) < 40:
                ids.append(projects.duplicate_project(session, rng.choice(live), deep=rng.random() < 0.6))
            elif action == "update":
                projects.update_project(
                    session, rng.choice(live), {"progress_weighting": rng.choice(["equal_tasks", "effort", "custom", "equal_subprojects"])}
                )
            done[action] += 1
        except ValidationError:
            refused[action] += 1  # a legitimate refusal (a loop, the depth limit, a taken name, an archived parent...)
        assert_caches_fresh(session.conn)
    assert all(done[a] >= 1 for a in ("create", "task", "move", "state", "archive", "restore", "duplicate", "update")), (done, refused)
    assert sum(done.values()) > 40, (done, refused)
    paths = work_common.project_paths(session.conn)
    assert all(1 <= len(path) <= MAX_PROJECT_DEPTH for path in paths.values())  # no ring, nothing too deep
    orphans = session.conn.execute(
        "SELECT COUNT(*) FROM project c WHERE c.parent_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM project p WHERE p.id = c.parent_id)"
    ).fetchone()[0]
    assert orphans == 0
    names_by_parent = session.conn.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM project WHERE archived_at IS NULL GROUP BY COALESCE(parent_id, 0), name_norm HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    assert names_by_parent == 0  # names stay unique among active siblings through every operation
