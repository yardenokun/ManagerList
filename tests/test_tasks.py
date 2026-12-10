"""Task service (``core/tasks.py``): creation, editing, the date and state rules, archive/restore/delete, duplicate,
transfer, bulk edit, atomicity and read-only behaviour. Relations (people, tags, dependencies, comments, recurrence)
are in ``test_tasks_relations.py``; the list/search reads in ``test_tasks_reads.py``."""

from __future__ import annotations

import math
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
    fake_clock,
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
    task_pct,
    work_type,
)

from researchmanager.core import classification as cls
from researchmanager.core import deadlines, projects, steps, tasks, work_common, work_progress, worktypes
from researchmanager.core.constants import STATES
from researchmanager.errors import ReadOnlyWorkspace


def row(conn, task_id):
    return conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()


# ------------------------------------------------------------------------------------------------ quick add


def test_quick_add_needs_only_a_title_and_inherits_sensible_defaults(session):
    task_id = tasks.create_task(session, "לבדוק את הציוד")
    r = row(session.conn, task_id)
    assert (r["title"], r["state"], r["progress_mode"], r["project_id"]) == ("לבדוק את הציוד", "not_started", "auto", None)
    assert r["uid"] and r["created_at"] == r["updated_at"]
    assert r["status_label_id"] == work_common.default_label_id(session.conn, "not_started")  # the seeded default label
    shown = tasks.get_task(session.conn, task_id, today=TODAY)
    assert (shown.status_label_name, shown.progress_pct, shown.progress_basis_txt) == ("טרם התחיל", 0.0, "binary")
    assert shown.deadline.status.value == "unscheduled" and shown.owner_name is None and shown.project_path == ()
    assert audit_ops(session.conn, "task", task_id) == ["task_created"]
    assert progress_rows(session.conn, "task", task_id) == []  # an item that was only created can still be deleted


def test_quick_add_works_without_any_seeded_classification(bare_session):
    task_id = tasks.create_task(bare_session, "משימה בלי הגדרות")
    r = row(bare_session.conn, task_id)
    assert (r["state"], r["status_label_id"], r["category_id"]) == ("not_started", None, None)


def test_titles_are_stored_clean_and_searchable(session):
    task_id = tasks.create_task(session, "  בדיקת‏   דגימות‎  ")
    r = row(session.conn, task_id)
    assert r["title"] == "בדיקת דגימות"
    assert r["title_norm"] == work_common.name_key("בדיקת דגימות")


def test_a_work_type_brings_its_default_category_and_progress_mode(session):
    default_category = category(session)
    type_id = work_type(session, default_category_id=default_category, default_progress_mode="equal_steps")
    inherited = task(session, work_type_id=type_id)
    r = row(session.conn, inherited)
    assert (r["category_id"], r["progress_mode"], r["work_type_id"]) == (default_category, "equal_steps", type_id)
    other = category(session)
    explicit = task(session, work_type_id=type_id, category_id=other, progress_mode="manual", manual_percent=10)
    r = row(session.conn, explicit)
    assert (r["category_id"], r["progress_mode"], r["manual_percent"]) == (other, "manual", 10.0)
    cls.archive_category(session, default_category)
    stale = task(session, work_type_id=type_id)
    assert row(session.conn, stale)["category_id"] is None  # an archived default is not offered again


def test_a_work_type_fills_the_defaults_of_its_custom_fields(session):
    type_id = work_type(session)
    field_id = worktypes.create_field(session, type_id, "מספר דגימות", "number", default=12)
    task_id = task(session, work_type_id=type_id)
    assert worktypes.get_values(session.conn, "task", task_id) == {field_id: 12.0}
    explicit = task(session, work_type_id=type_id, field_values={field_id: 3})
    assert worktypes.get_values(session.conn, "task", explicit) == {field_id: 3.0}


def test_a_task_inherits_nothing_from_its_project(session):
    pid = project(session, category_id=category(session), priority_id=priority(session))
    task_id = task(session, project_id=pid)
    r = row(session.conn, task_id)
    assert (r["category_id"], r["priority_id"]) == (None, None)


def test_create_with_everything(session):
    pid = project(session)
    owner, helper = person(session), person(session)
    tags = [tag(session), tag(session)]
    type_id = work_type(session)
    field_id = worktypes.create_field(session, type_id, "הערת מעבדה", "text")
    task_id = tasks.create_task(
        session, "ניסוי מלא", project_id=pid, summary="הסבר", description="תיאור\nארוך", category_id=category(session),
        work_type_id=type_id, subject_id=subject(session), priority_id=priority(session),
        state="in_progress", planned_start="2026-06-01", current_due="2026-06-30", forecast_finish="2026-07-02",
        estimated_duration_days=5, estimated_effort_h=40, actual_effort_h=3.5, progress_mode="weighted_steps",
        agg_weight=2, recurrence={"frequency": "weekly", "interval": 2, "weekdays": ["mon", "wed"]},
        external_ref="REQ-17", notes="הערות", owner_person_id=owner, collaborator_ids=[helper], tag_ids=tags,
        field_values={field_id: "תקין"},
    )
    shown = tasks.get_task(session.conn, task_id, today=TODAY)
    assert (shown.title, shown.state, shown.project_name) == ("ניסוי מלא", "in_progress", projects.get_project(session.conn, pid).name)
    assert shown.owner_person_id == owner and len(shown.collaborator_names) == 1 and len(shown.tag_names) == 2
    assert (shown.baseline_due, shown.current_due) == ("2026-06-30", "2026-06-30")  # the first due date is the baseline too
    assert shown.recurrence == {"frequency": "weekly", "interval": 2, "weekdays": ["mon", "wed"]}
    assert shown.external_ref == "REQ-17" and shown.estimated_effort_h == 40 and shown.agg_weight == 2
    assert worktypes.get_values(session.conn, "task", task_id) == {field_id: "תקין"}
    assert audit_ops(session.conn, "task", task_id) == ["task_created", "field_values_set"]
    created = audit_changes(audit_rows(session.conn, "task", task_id, "task_created")[0])
    assert created["owner"][1] and len(created["tags"][1]) == 2 and created["title"] == [None, "ניסוי מלא"]
    assert_caches_fresh(session.conn)


def test_creating_a_task_adds_it_to_the_project_progress_immediately(session):
    pid = project(session)
    assert project_pct(session.conn, pid) is None
    task(session, project_id=pid, state="completed")
    assert project_pct(session.conn, pid) == 100.0
    task(session, project_id=pid)
    assert project_pct(session.conn, pid) == pytest.approx(50.0)
    assert [r["note"] for r in progress_rows(session.conn, "project", pid)] == ["task_added", "task_added"]


CREATE_REFUSALS = [
        ({"title": ""}, "required"),
        ({"title": "  ‏ "}, "required"),
        ({"title": "ש" * 301}, "too_long"),
        ({"title": "שבור\x07"}, "invalid_value"),
        ({"title": None}, "required"),
        ({"state": "done"}, "invalid_state"),
        ({"state": ""}, "invalid_state"),
        ({"progress_mode": "magic"}, "invalid_value"),
        ({"progress_mode": "binary", "manual_percent": 5}, "manual_requires_mode"),
        ({"progress_mode": "manual", "manual_percent": 101}, "invalid_value"),
        ({"progress_mode": "manual", "manual_percent": -1}, "invalid_value"),
        ({"progress_mode": "manual", "manual_percent": math.nan}, "invalid_value"),
        ({"estimated_effort_h": -1}, "invalid_value"),
        ({"estimated_effort_h": math.inf}, "invalid_value"),
        ({"estimated_effort_h": 1e15}, "invalid_value"),
        ({"estimated_duration_days": "3"}, "invalid_value"),
        ({"actual_effort_h": True}, "invalid_value"),
        ({"agg_weight": 0}, "invalid_value"),
        ({"planned_start": "2026-02-30"}, "bad_date"),
        ({"current_due": "15/06/2026"}, "bad_date"),
        ({"forecast_finish": "2026-6-5"}, "bad_date"),
        ({"actual_finish": "2026-W01-1"}, "bad_date"),
        ({"project_id": 987654}, "entity_not_found"),
        ({"project_id": "1"}, "invalid_value"),
        ({"project_id": True}, "invalid_value"),
        ({"category_id": 987654}, "entity_not_found"),
        ({"priority_id": 987654}, "entity_not_found"),
        ({"owner_person_id": 987654}, "entity_not_found"),
        ({"collaborator_ids": "12"}, "invalid_value"),
        ({"tag_ids": [987654]}, "entity_not_found"),
        ({"recurrence": {"frequency": "hourly"}}, "bad_recurrence"),
        ({"field_values": [1, 2]}, "invalid_value"),
        ({"summary": "x" * 1001}, "too_long"),
        ({"external_ref": "x" * 201}, "too_long"),
]


def test_create_task_refuses_bad_input_and_writes_nothing(session):
    before = db_fingerprint(session.conn)
    for given, code in CREATE_REFUSALS:
        kwargs = {"title": "משימה", **given}
        title = kwargs.pop("title")
        with refuses(code):
            tasks.create_task(session, title, **kwargs)
        assert db_fingerprint(session.conn) == before, given


def test_archived_references_are_refused_for_new_links_everywhere(session):
    archived = {
        "project_id": project(session),
        "category_id": category(session),
        "priority_id": priority(session),
        "subject_id": subject(session),
        "owner_person_id": person(session),
    }
    projects.archive_project(session, archived["project_id"])
    cls.archive_category(session, archived["category_id"])
    cls.archive_priority(session, archived["priority_id"])
    cls.archive_subject(session, archived["subject_id"])
    from researchmanager.core import people

    people.archive_person(session, archived["owner_person_id"])
    for column, value in archived.items():
        with refuses("archived_ref"):
            tasks.create_task(session, "משימה", **{column: value})
    gone_tag = tag(session, archived=True)
    with refuses("archived_ref"):
        tasks.create_task(session, "משימה", tag_ids=[gone_tag])
    with refuses("archived_ref"):
        tasks.create_task(session, "משימה", collaborator_ids=[archived["owner_person_id"]])
    archived_label = status_label(session, "waiting")
    cls.archive_status_label(session, archived_label)
    with refuses("archived_ref"):
        tasks.create_task(session, "משימה", status_label_id=archived_label)
    archived_type = work_type(session)
    worktypes.archive_work_type(session, archived_type)
    with refuses("archived_ref"):
        tasks.create_task(session, "משימה", work_type_id=archived_type)


def test_a_work_type_must_apply_to_tasks(session):
    only_projects = work_type(session, applies_task=False)
    with refuses("type_not_applicable"):
        tasks.create_task(session, "משימה", work_type_id=only_projects)
    ok = task(session)
    with refuses("type_not_applicable"):
        tasks.update_task(session, ok, {"work_type_id": only_projects})


def test_creating_a_completed_task_records_the_completion_like_a_state_change(session):
    task_id = task(session, state="completed")
    r = row(session.conn, task_id)
    assert r["completed_at"] and r["actual_finish"] == date.today().isoformat()
    rows = deadline_rows(session.conn, "task", task_id, "actual_finish")
    assert [(x["old_value"], x["reason"]) for x in rows] == [(None, work_common.AUTO_FINISH_REASON)]
    assert row(session.conn, task_id)["progress_pct"] == 100.0
    explicit = task(session, state="completed", actual_finish="2026-01-05")
    assert row(session.conn, explicit)["actual_finish"] == "2026-01-05"
    assert deadline_rows(session.conn, "task", explicit) == []  # the user's date at creation is not a "change"


def test_status_label_and_state_are_kept_consistent_at_creation(session):
    label = status_label(session, "blocked", "ממתין לספק")
    task_id = task(session, status_label_id=label)
    r = row(session.conn, task_id)
    assert (r["state"], r["status_label_id"]) == ("blocked", label)
    with refuses("status_label_mismatch"):
        tasks.create_task(session, "משימה", state="completed", status_label_id=label)
    plain = task(session, state="blocked")
    assert row(session.conn, plain)["status_label_id"] == work_common.default_label_id(session.conn, "blocked")


# ------------------------------------------------------------------------------------------------ update_task


def test_update_task_is_a_partial_update_with_old_and_new_values(session, monkeypatch):
    fake_clock(monkeypatch)  # the real clock may tick only every ~15 ms
    task_id = task(session, "כותרת ישנה", summary="ישן")
    before_updated = row(session.conn, task_id)["updated_at"]
    result = tasks.update_task(session, task_id, {"title": "כותרת חדשה", "summary": "חדש", "notes": "הערה"}, reason="תיקון")
    assert result.changed["title"] == ("כותרת ישנה", "כותרת חדשה")
    assert result.changed["summary"] == ("ישן", "חדש") and result.changed["notes"] == (None, "הערה")
    assert result.did_change and result.warnings == ()
    r = row(session.conn, task_id)
    assert (r["title"], r["title_norm"]) == ("כותרת חדשה", work_common.name_key("כותרת חדשה"))
    assert r["updated_at"] > before_updated
    audited = audit_rows(session.conn, "task", task_id, "task_updated")[0]
    assert audited["reason"] == "תיקון" and audit_changes(audited)["summary"] == ["ישן", "חדש"]
    assert "title_norm" not in audit_changes(audited)  # derived columns are not part of the visible history


def test_an_update_that_changes_nothing_writes_and_audits_nothing(session):
    task_id = task(session, summary="קבוע", current_due="2026-07-01")
    before = db_fingerprint(session.conn)
    result = tasks.update_task(session, task_id, {"summary": "קבוע", "current_due": "2026-07-01", "tag_ids": []})
    assert not result.did_change
    assert db_fingerprint(session.conn) == before


def test_protected_and_unknown_keys_are_a_caller_bug(session):
    task_id = task(session)
    for key in ("id", "uid", "progress_pct", "progress_num", "progress_den", "progress_basis_txt", "progress_partial",
                "completed_at", "archived_at", "created_at", "updated_at", "title_norm", "sort_order", "recurrence_json",
                "nonsense"):
        with pytest.raises(ValueError, match=key):
            tasks.update_task(session, task_id, {key: 1})
    with pytest.raises(TypeError):
        tasks.update_task(session, task_id, [("title", "x")])


def test_progress_is_never_a_typed_number_except_in_manual_mode(session):
    task_id = task(session)
    with refuses("manual_requires_mode"):
        tasks.update_task(session, task_id, {"manual_percent": 40})
    tasks.update_task(session, task_id, {"progress_mode": "manual", "manual_percent": 40})
    assert task_pct(session.conn, task_id) == 40.0
    assert row(session.conn, task_id)["progress_basis_txt"] == "manual"
    tasks.update_task(session, task_id, {"manual_percent": 75})
    assert task_pct(session.conn, task_id) == 75.0
    tasks.update_task(session, task_id, {"progress_mode": "binary"})  # leaving manual: the engine ignores the number
    assert task_pct(session.conn, task_id) == 0.0
    manual_empty = task(session, progress_mode="manual")
    assert task_pct(session.conn, manual_empty) is None  # manual without a value: not applicable, never 0
    assert "manual_missing" in tasks.get_task(session.conn, manual_empty).issues


def test_title_is_required_and_updating_unknown_or_bad_ids_is_refused(session):
    task_id = task(session)
    with refuses("required"):
        tasks.update_task(session, task_id, {"title": "  "})
    with refuses("entity_not_found"):
        tasks.update_task(session, 987654, {"title": "x"})
    with refuses("invalid_value"):
        tasks.update_task(session, "5", {"title": "x"})
    with refuses("invalid_state"):
        tasks.update_task(session, task_id, {"state": None})
    with refuses("invalid_value"):
        tasks.update_task(session, task_id, {"title": "x"}, reason="rm:auto_finish")
    with refuses("too_long"):
        tasks.update_task(session, task_id, {"title": "x"}, reason="ר" * 1001)


def test_an_existing_archived_classification_may_stay_but_cannot_be_chosen_again(session):
    kept = category(session)
    task_id = task(session, category_id=kept)
    cls.archive_category(session, kept)
    tasks.update_task(session, task_id, {"category_id": kept, "title": "עוד שינוי"})  # same value: fine
    other = category(session)
    tasks.update_task(session, task_id, {"category_id": other})
    with refuses("archived_ref"):
        tasks.update_task(session, task_id, {"category_id": kept})  # it was released: no way back
    tasks.update_task(session, task_id, {"category_id": None})
    assert row(session.conn, task_id)["category_id"] is None


def test_an_archived_task_is_read_only_until_restored(session):
    task_id = task(session)
    tasks.archive_task(session, task_id)
    for changes in ({"title": "x"}, {"state": "completed"}, {"current_due": "2026-07-01"}):
        with refuses("item_archived"):
            tasks.update_task(session, task_id, changes)
    with refuses("item_archived"):
        tasks.set_state(session, task_id, "completed")
    tasks.restore_task(session, task_id)
    tasks.update_task(session, task_id, {"title": "x"})


# ------------------------------------------------------------------------------------------------ dates


def test_every_date_change_appends_a_deadline_history_row_with_actor_and_reason(session):
    task_id = task(session)
    tasks.update_task(session, task_id, {"current_due": "2026-07-01"}, reason="נקבע מועד")
    tasks.update_task(session, task_id, {"current_due": "2026-07-15", "forecast_finish": "2026-07-20"}, reason="עיכוב ספק")
    tasks.update_task(session, task_id, {"current_due": None})
    rows = [(r["field"], r["old_value"], r["new_value"], r["reason"], r["actor_label"]) for r in deadline_rows(session.conn, "task", task_id)]
    assert rows == [
        ("baseline_due", None, "2026-07-01", "נקבע מועד", "בודק"),
        ("current_due", None, "2026-07-01", "נקבע מועד", "בודק"),
        ("current_due", "2026-07-01", "2026-07-15", "עיכוב ספק", "בודק"),
        ("forecast_finish", None, "2026-07-20", "עיכוב ספק", "בודק"),
        ("current_due", "2026-07-15", None, None, "בודק"),
    ]


def test_the_first_due_date_becomes_the_baseline_and_later_changes_leave_it(session):
    task_id = task(session)
    tasks.update_task(session, task_id, {"current_due": "2026-07-01"})
    tasks.update_task(session, task_id, {"current_due": "2026-08-01"})
    r = row(session.conn, task_id)
    assert (r["baseline_due"], r["current_due"]) == ("2026-07-01", "2026-08-01")
    shown = tasks.get_task(session.conn, task_id, today=TODAY)
    assert shown.deadline.delayed and shown.deadline.schedule_changed and shown.deadline.approved_deviation_days == 31
    explicit = tasks.update_task(session, task(session), {"baseline_due": "2026-01-01", "current_due": "2026-02-01"})
    assert explicit.changed["baseline_due"][1] == "2026-01-01"  # an explicit baseline is respected


def test_date_inconsistencies_are_warnings_never_refusals(session):
    cases = [
        ({"current_due": "2026-05-01"}, "due_before_start"),
        ({"baseline_due": "2026-05-01"}, "baseline_before_start"),
        ({"forecast_finish": "2026-05-01"}, "forecast_before_start"),
        ({"actual_finish": "2026-05-01"}, "actual_before_start"),
        ({"actual_finish": "2026-09-01"}, "actual_in_future"),
    ]
    for changes, warning in cases:
        task_id = task(session, planned_start="2026-06-01")
        result = tasks.update_task(session, task_id, changes, today=TODAY)
        assert warning in result.warnings, changes
        assert result.did_change  # it was saved
        assert work_common.warning_messages(result.warnings)  # Hebrew texts exist for every code


def test_consistent_dates_give_no_warning_and_unrelated_edits_none_either(session):
    task_id = task(session, planned_start="2026-06-01")
    assert tasks.update_task(session, task_id, {"current_due": "2026-06-30"}, today=TODAY).warnings == ()
    assert tasks.update_task(session, task_id, {"notes": "x"}, today=TODAY).warnings == ()


def test_clearing_a_date_is_allowed_and_recorded(session):
    task_id = task(session, planned_start="2026-06-01")
    tasks.update_task(session, task_id, {"planned_start": None})
    assert deadline_rows(session.conn, "task", task_id, "planned_start")[-1]["new_value"] is None


def test_dates_accept_date_objects_but_not_datetimes(session):
    task_id = task(session)
    tasks.update_task(session, task_id, {"current_due": date(2026, 7, 1)})
    assert row(session.conn, task_id)["current_due"] == "2026-07-01"
    from datetime import datetime

    with refuses("bad_date"):
        tasks.update_task(session, task_id, {"current_due": datetime(2026, 7, 1, 8, 0)})
    with refuses("bad_date"):
        tasks.update_task(session, task_id, {"current_due": 20260701})


# ------------------------------------------------------------------------------------------------ state rules


def test_completing_sets_completed_at_and_the_automatic_actual_finish(session):
    task_id = task(session)
    result = tasks.set_state(session, task_id, "completed", reason="הסתיים")
    r = row(session.conn, task_id)
    assert r["state"] == "completed" and r["completed_at"] and r["actual_finish"] == date.today().isoformat()
    assert {"state", "completed_at", "actual_finish", "status_label_id"} <= set(result.changed)
    assert r["status_label_id"] == work_common.default_label_id(session.conn, "completed")
    rows = deadline_rows(session.conn, "task", task_id, "actual_finish")
    assert [(x["old_value"], x["reason"]) for x in rows] == [(None, work_common.AUTO_FINISH_REASON)]
    state_row = audit_rows(session.conn, "task", task_id, "task_state_changed")[0]
    assert state_row["reason"] == "הסתיים"
    assert audit_changes(state_row)["state"] == ["not_started", "completed"]
    assert task_pct(session.conn, task_id) == 100.0


def test_an_actual_finish_given_with_the_completion_wins_over_the_automatic_one(session):
    task_id = task(session)
    tasks.update_task(session, task_id, {"state": "completed", "actual_finish": "2026-06-10"}, today=TODAY)
    r = row(session.conn, task_id)
    assert (r["state"], r["actual_finish"]) == ("completed", "2026-06-10")
    assert [x["reason"] for x in deadline_rows(session.conn, "task", task_id, "actual_finish")] == [None]
    prefilled = task(session, actual_finish="2026-06-01")
    tasks.set_state(session, prefilled, "completed")
    assert row(session.conn, prefilled)["actual_finish"] == "2026-06-01"  # an existing value is never overwritten


def test_reopening_clears_completed_at_and_only_the_automatic_actual_finish(session):
    auto = task(session)
    tasks.set_state(session, auto, "completed")
    tasks.set_state(session, auto, "in_progress")
    r = row(session.conn, auto)
    assert (r["state"], r["completed_at"], r["actual_finish"]) == ("in_progress", None, None)
    reasons = [x["reason"] for x in deadline_rows(session.conn, "task", auto, "actual_finish")]
    assert reasons == [work_common.AUTO_FINISH_REASON, work_common.AUTO_REOPEN_REASON]
    typed = task(session)
    tasks.update_task(session, typed, {"state": "completed", "actual_finish": "2026-06-10"}, today=TODAY)
    tasks.set_state(session, typed, "in_progress")
    assert row(session.conn, typed)["actual_finish"] == "2026-06-10"  # typed by the user: never touched
    corrected = task(session)
    tasks.set_state(session, corrected, "completed")
    tasks.update_task(session, corrected, {"actual_finish": "2026-06-01"}, today=TODAY)  # corrected afterwards
    tasks.set_state(session, corrected, "waiting")
    assert row(session.conn, corrected)["actual_finish"] == "2026-06-01"


def test_reopening_keeps_the_completion_history(session):
    task_id = task(session)
    add_steps(session, task_id, 2, done=2)
    tasks.set_state(session, task_id, "completed")
    tasks.set_state(session, task_id, "in_progress")
    tasks.set_state(session, task_id, "completed")
    ops = audit_ops(session.conn, "task", task_id)
    assert ops.count("task_state_changed") == 3
    assert [x["new_value"] for x in deadline_rows(session.conn, "task", task_id, "actual_finish")][0] == date.today().isoformat()
    assert len(progress_rows(session.conn, "task", task_id)) >= 2


def test_every_state_transition_follows_the_rules(session):
    for old in STATES:
        for new in STATES:
            task_id = task(session)
            if old != "not_started":
                tasks.set_state(session, task_id, old)
            audit_before = len(audit_rows(session.conn, "task", task_id, "task_state_changed"))
            tasks.set_state(session, task_id, new)
            r = row(session.conn, task_id)
            where = f"{old} -> {new}"
            assert r["state"] == new, where
            assert (r["completed_at"] is not None) == (new == "completed"), where
            assert (r["actual_finish"] is not None) == (new == "completed"), where
            assert r["status_label_id"] == work_common.default_label_id(session.conn, new), where
            changed = len(audit_rows(session.conn, "task", task_id, "task_state_changed")) - audit_before
            assert changed == (0 if old == new else 1), where
    assert_caches_fresh(session.conn)


def test_unknown_states_are_refused(session):
    task_id = task(session)
    for state in ("", "done", "archived", None, 3, "COMPLETED"):
        with refuses("invalid_state"):
            tasks.set_state(session, task_id, state)


def test_cancelled_and_waiting_states_are_free_and_set_nothing_else(session):
    for state in ("cancelled", "on_hold", "blocked", "waiting"):
        task_id = task(session, current_due="2026-07-01")
        tasks.set_state(session, task_id, state)
        r = row(session.conn, task_id)
        assert (r["completed_at"], r["actual_finish"], r["current_due"]) == (None, None, "2026-07-01")


def test_choosing_a_status_label_sets_the_state_and_a_state_switches_the_label(session):
    custom = status_label(session, "in_progress", "בבדיקת עמיתים")
    task_id = task(session)
    tasks.update_task(session, task_id, {"status_label_id": custom})
    r = row(session.conn, task_id)
    assert (r["state"], r["status_label_id"]) == ("in_progress", custom)
    tasks.update_task(session, task_id, {"state": "in_progress"})  # same state: the custom label stays
    assert row(session.conn, task_id)["status_label_id"] == custom
    tasks.update_task(session, task_id, {"state": "blocked"})
    assert row(session.conn, task_id)["status_label_id"] == work_common.default_label_id(session.conn, "blocked")
    with refuses("status_label_mismatch"):
        tasks.update_task(session, task_id, {"state": "completed", "status_label_id": custom})


def test_state_and_other_changes_in_one_edit_get_separate_audit_rows(session):
    task_id = task(session)
    tasks.update_task(session, task_id, {"state": "completed", "notes": "סיכום"}, reason="סגירה")
    assert audit_ops(session.conn, "task", task_id) == ["task_created", "task_state_changed", "task_updated"]
    state_changes = audit_changes(audit_rows(session.conn, "task", task_id, "task_state_changed")[0])
    assert {"state", "completed_at", "actual_finish"} <= set(state_changes) and "notes" not in state_changes
    assert set(audit_changes(audit_rows(session.conn, "task", task_id, "task_updated")[0])) == {"notes"}


# ------------------------------------------------------------------------------------------------ archive, restore, delete


def test_archive_is_independent_of_the_state_and_restore_keeps_it(session):
    task_id = task(session, state="blocked")
    assert tasks.archive_task(session, task_id) is True
    assert tasks.archive_task(session, task_id) is False
    r = row(session.conn, task_id)
    assert (r["state"], r["archived_at"] is not None) == ("blocked", True)
    assert tasks.get_task(session.conn, task_id, today=TODAY).deadline.status.value == "inactive"
    assert tasks.restore_task(session, task_id) is True
    assert tasks.restore_task(session, task_id) is False
    r = row(session.conn, task_id)
    assert (r["state"], r["archived_at"]) == ("blocked", None)
    assert audit_ops(session.conn, "task", task_id)[-2:] == ["task_archived", "task_restored"]


def test_archiving_a_task_that_others_depend_on_is_allowed(session):
    first, second = task(session), task(session)
    tasks.add_dependency(session, first, second)
    assert tasks.archive_task(session, first) is True  # dependencies are scheduling hints; they never block clean-up
    assert tasks.list_dependencies(session.conn, second, "in")[0].predecessor_id == first


def test_restoring_needs_a_live_project_or_an_explicit_new_one(session):
    pid = project(session)
    task_id = task(session, project_id=pid)
    tasks.archive_task(session, task_id)
    projects.archive_project(session, pid)
    with refuses("container_archived"):
        tasks.restore_task(session, task_id)
    assert row(session.conn, task_id)["archived_at"] is not None
    new_home = project(session)
    assert tasks.restore_task(session, task_id, new_project_id=new_home) is True
    assert row(session.conn, task_id)["project_id"] == new_home
    assert project_pct(session.conn, new_home) == 0.0
    detached = task(session, project_id=new_home)
    tasks.archive_task(session, detached)
    assert tasks.restore_task(session, detached, new_project_id=None) is True
    assert row(session.conn, detached)["project_id"] is None
    third = task(session, project_id=new_home)
    tasks.archive_task(session, third)
    with refuses("archived_ref"):
        tasks.restore_task(session, third, new_project_id=pid)


def test_archiving_removes_unfinished_work_from_the_project_figure_and_restoring_brings_it_back(session):
    pid = project(session)
    task(session, project_id=pid, state="completed")
    open_task = task(session, project_id=pid)
    assert project_pct(session.conn, pid) == pytest.approx(50.0)
    tasks.archive_task(session, open_task)
    assert project_pct(session.conn, pid) == 100.0
    tasks.restore_task(session, open_task)
    assert project_pct(session.conn, pid) == pytest.approx(50.0)
    assert_caches_fresh(session.conn)


def test_delete_is_allowed_only_while_nothing_but_the_creation_exists(session):
    pid = project(session)
    task_id = task(session, project_id=pid, tag_ids=[tag(session)], owner_person_id=person(session))
    tasks.add_comment(session, task_id, "הערה")
    tasks.delete_task(session, task_id)
    assert count(session.conn, "task", "id = ?", (task_id,)) == 0
    assert count(session.conn, "comment", "entity_id = ?", (task_id,)) == 0
    assert audit_ops(session.conn, "task", task_id)[-1] == "task_deleted"
    assert project_pct(session.conn, pid) is None  # the project figure follows


def test_a_task_with_any_history_cannot_be_deleted_only_archived(session):
    acts = [
        lambda s, t_: tasks.update_task(s, t_, {"title": "שונה"}),
        lambda s, t_: tasks.set_state(s, t_, "in_progress"),
        lambda s, t_: tasks.update_task(s, t_, {"current_due": "2026-07-01"}),
        lambda s, t_: tasks.archive_task(s, t_),
        lambda s, t_: tasks.add_member(s, t_, person(s), "collaborator"),
        lambda s, t_: tasks.set_tags(s, t_, [tag(s)]),
        lambda s, t_: steps.add_step(s, t_, "צעד"),
    ]
    for index, act in enumerate(acts):
        task_id = task(session)
        act(session, task_id)
        before = db_fingerprint(session.conn)
        with refuses("has_history"):
            tasks.delete_task(session, task_id)
        assert db_fingerprint(session.conn) == before, index
        assert row(session.conn, task_id) is not None


def test_delete_refuses_unknown_tasks_and_clears_the_deadline_policy(session):
    with refuses("entity_not_found"):
        tasks.delete_task(session, 987654)
    task_id = task(session)
    deadlines.set_policy(session, "task", task_id, approaching_days=7, extended_days=1)
    tasks.delete_task(session, task_id)
    assert deadlines.get_policy(session.conn, "task", task_id) is None


# ------------------------------------------------------------------------------------------------ duplicate


def test_duplicate_copies_the_definition_but_no_history(session):
    pid = project(session)
    type_id = work_type(session)
    field_id = worktypes.create_field(session, type_id, "ערך", "text")
    helper = person(session)
    source = tasks.create_task(
        session, "מקור", project_id=pid, summary="הסבר", category_id=category(session), work_type_id=type_id,
        priority_id=priority(session), estimated_effort_h=10, progress_mode="weighted_steps", agg_weight=3,
        recurrence={"frequency": "daily"}, owner_person_id=person(session), collaborator_ids=[helper],
        tag_ids=[tag(session)], field_values={field_id: "ערך מקור"}, planned_start="2026-06-01", current_due="2026-06-30",
        external_ref="EXT-1", notes="הערות",
    )
    kept = steps.add_step(session, source, "צעד ראשון", weight=2)
    steps.add_step(session, source, "צעד שני")
    gone = steps.add_step(session, source, "הוסר")
    steps.set_step_state(session, kept, "done")
    steps.remove_step(session, gone)
    tasks.add_comment(session, source, "תגובה")
    other = task(session)
    tasks.add_dependency(session, other, source)
    tasks.set_state(session, source, "in_progress")
    copy_id = tasks.duplicate_task(session, source)
    assert copy_id != source
    c, s = row(session.conn, copy_id), row(session.conn, source)
    assert c["uid"] != s["uid"] and c["title"] == "מקור - עותק"
    for column in ("summary", "category_id", "work_type_id", "priority_id", "estimated_effort_h", "progress_mode", "agg_weight",
                   "recurrence_json", "notes", "project_id"):
        assert c[column] == s[column], column
    assert (c["state"], c["external_ref"], c["planned_start"], c["current_due"], c["completed_at"]) == ("not_started", None, None, None, None)
    copy = tasks.get_task(session.conn, copy_id)
    assert copy.owner_person_id == tasks.get_task(session.conn, source).owner_person_id
    assert len(copy.collaborator_names) == 1 and len(copy.tag_names) == 1
    assert worktypes.get_values(session.conn, "task", copy_id) == {field_id: "ערך מקור"}
    listed = steps.list_steps(session.conn, copy_id, include_removed=True)
    assert [(x.name, x.state, x.fraction, x.weight) for x in listed] == [("צעד ראשון", "open", 0.0, 2.0), ("צעד שני", "open", 0.0, None)]
    assert tasks.list_comments(session.conn, copy_id) == [] and tasks.list_dependencies(session.conn, copy_id) == []
    assert progress_rows(session.conn, "task", copy_id) == [] and deadline_rows(session.conn, "task", copy_id) == []
    assert audit_ops(session.conn, "task", copy_id) == ["task_duplicated"]
    assert audit_changes(audit_rows(session.conn, "task", copy_id)[0])["source_task_id"] == [None, source]
    assert task_pct(session.conn, copy_id) == 0.0
    assert_caches_fresh(session.conn)


def test_duplicate_options(session):
    pid, other_project = project(session), project(session)
    source = task(session, project_id=pid, current_due="2026-06-30", planned_start="2026-06-01")
    add_steps(session, source, 2, done=1)
    with_dates = tasks.duplicate_task(session, source, title="  בכותרת אחרת ", keep_dates=True, project_id=other_project)
    r = row(session.conn, with_dates)
    assert (r["title"], r["project_id"], r["current_due"], r["baseline_due"], r["planned_start"]) == ("בכותרת אחרת", other_project, "2026-06-30", "2026-06-30", "2026-06-01")
    bare = tasks.duplicate_task(session, source, with_steps=False, project_id=None)
    assert row(session.conn, bare)["project_id"] is None and steps.list_steps(session.conn, bare) == []
    with refuses("required"):
        tasks.duplicate_task(session, source, title="   ")
    with refuses("entity_not_found"):
        tasks.duplicate_task(session, 987654)
    projects.archive_project(session, other_project, include_descendants=True)
    with refuses("archived_ref"):
        tasks.duplicate_task(session, source, project_id=other_project)
    assert project_pct(session.conn, pid) == pytest.approx(50.0)  # only the untouched source (1 of 2 steps) stays in it
    assert_caches_fresh(session.conn)


def test_duplicate_does_not_carry_archived_labels_or_people(session):
    gone_person, gone_category = person(session), category(session)
    source = task(session, category_id=gone_category, owner_person_id=gone_person)
    cls.archive_category(session, gone_category)
    from researchmanager.core import people

    people.archive_person(session, gone_person)
    copy = tasks.get_task(session.conn, tasks.duplicate_task(session, source))
    assert copy.category_id is None and copy.owner_person_id is None  # a copy is a NEW link


# ------------------------------------------------------------------------------------------------ transfer


def test_transfer_moves_tasks_and_recomputes_the_old_and_new_chains(session):
    root = project(session)
    leaf = project(session, parent_id=root)
    elsewhere = project(session)
    done = task(session, project_id=leaf, state="completed")
    open_one = task(session, project_id=leaf)
    assert project_pct(session.conn, root) == pytest.approx(50.0)
    assert tasks.transfer_tasks(session, [open_one], elsewhere) == 1
    assert project_pct(session.conn, leaf) == 100.0 and project_pct(session.conn, root) == 100.0
    assert project_pct(session.conn, elsewhere) == 0.0
    assert tasks.transfer_tasks(session, [done, open_one], None) == 2
    assert project_pct(session.conn, root) is None and project_pct(session.conn, elsewhere) is None
    moved = audit_changes(audit_rows(session.conn, "task", open_one, "task_transferred")[0])
    assert moved["project_id"] == [leaf, elsewhere] and moved["project"][1] is not None
    assert_caches_fresh(session.conn)


def test_transfer_is_all_or_nothing_and_ignores_tasks_already_there(session):
    target, source_project = project(session), project(session)
    first = task(session, project_id=source_project)
    already = task(session, project_id=target)
    archived = task(session, project_id=source_project)
    tasks.archive_task(session, archived)
    before = db_fingerprint(session.conn)
    with refuses("item_archived"):
        tasks.transfer_tasks(session, [first, archived], target)
    with refuses("entity_not_found"):
        tasks.transfer_tasks(session, [first, 987654], target)
    with refuses("entity_not_found"):
        tasks.transfer_tasks(session, [first], 987654)
    assert db_fingerprint(session.conn) == before
    assert tasks.transfer_tasks(session, [already], target) == 0
    assert tasks.transfer_tasks(session, [], target) == 0
    archived_target = project(session)
    projects.archive_project(session, archived_target)
    before = db_fingerprint(session.conn)
    with refuses("archived_ref"):
        tasks.transfer_tasks(session, [first], archived_target)
    with refuses("invalid_value"):
        tasks.transfer_tasks(session, "12", target)
    with refuses("invalid_value"):
        tasks.transfer_tasks(session, [first], "7")
    assert db_fingerprint(session.conn) == before


# ------------------------------------------------------------------------------------------------ bulk edit


def test_bulk_preview_shows_old_new_and_the_reasons_a_task_is_skipped(session):
    pid = project(session)
    a = task(session, title="א", project_id=pid)
    b = task(session, title="ב", state="in_progress")
    c = task(session, title="ג")
    tasks.archive_task(session, c)
    rows = tasks.preview_bulk_update(session.conn, [a, b, c, 987654], {"state": "in_progress"}, today=TODAY)
    by_id = {r.task_id: r for r in rows}
    assert (by_id[a].status, by_id[a].old["state"], by_id[a].new["state"]) == ("change", "not_started", "in_progress")
    assert by_id[b].status == "unchanged" and by_id[b].new == {}
    assert (by_id[c].status, by_id[c].skip_code) == ("skip", "item_archived")
    assert (by_id[987654].status, by_id[987654].skip_code) == ("skip", "entity_not_found")
    assert by_id[c].skip_error.user_message()
    assert [r.title for r in rows[:2]] == ["א", "ב"]
    before = db_fingerprint(session.conn)
    tasks.preview_bulk_update(session.conn, [a], {"state": "completed"})
    assert db_fingerprint(session.conn) == before  # a preview never writes


def test_bulk_update_applies_everything_atomically_with_a_shared_batch(session):
    pid, target = project(session), project(session)
    a = task(session, project_id=pid)
    b = task(session, project_id=pid)
    owner, high = person(session), priority(session)
    result = tasks.bulk_update_tasks(
        session, [a, b], {"state": "in_progress", "priority_id": high, "owner_person_id": owner, "project_id": target},
        reason="תכנון מחדש",
    )
    assert (result.changed, result.unchanged, result.skipped) == (2, 0, 0) and result.batch_uid
    for task_id in (a, b):
        r = row(session.conn, task_id)
        assert (r["state"], r["priority_id"], r["project_id"]) == ("in_progress", high, target)
        assert tasks.get_task(session.conn, task_id).owner_person_id == owner
    batches = {r["batch_uid"] for task_id in (a, b) for r in audit_rows(session.conn, "task", task_id) if r["operation"] != "task_created"}
    assert batches == {result.batch_uid}
    assert all(r["reason"] == "תכנון מחדש" for r in audit_rows(session.conn, "task", a, "task_state_changed"))
    assert project_pct(session.conn, pid) is None and project_pct(session.conn, target) == 0.0
    again = tasks.bulk_update_tasks(session, [a, b], {"state": "in_progress"})
    assert (again.changed, again.unchanged, again.batch_uid) == (0, 2, None)
    assert_caches_fresh(session.conn)


def test_bulk_update_is_all_or_nothing_unless_skipping_is_asked_for(session):
    ok, archived = task(session), task(session)
    tasks.archive_task(session, archived)
    before = db_fingerprint(session.conn)
    with refuses("bulk_blocked"):
        tasks.bulk_update_tasks(session, [ok, archived], {"state": "completed"})
    assert db_fingerprint(session.conn) == before
    result = tasks.bulk_update_tasks(session, [ok, archived], {"state": "completed"}, skip_blocked=True)
    assert (result.changed, result.skipped) == (1, 1)
    assert row(session.conn, ok)["state"] == "completed"


def test_a_task_independent_refusal_is_reported_as_itself(session):
    gone = category(session, archived=True)
    ids = [task(session), task(session)]
    with refuses("archived_ref"):
        tasks.bulk_update_tasks(session, ids, {"category_id": gone})
    with refuses("type_not_applicable"):
        tasks.bulk_update_tasks(session, ids, {"work_type_id": work_type(session, applies_task=False)})


def test_bulk_due_date_set_clear_and_shift(session):
    dated, undated = task(session, current_due="2026-06-30"), task(session)
    with refuses("bulk_blocked"):
        tasks.bulk_update_tasks(session, [dated, undated], {"shift_due_days": 7})
    result = tasks.bulk_update_tasks(session, [dated, undated], {"shift_due_days": 7}, skip_blocked=True, reason="הזזה")
    assert (result.changed, result.skipped) == (1, 1)
    assert row(session.conn, dated)["current_due"] == "2026-07-07"
    assert row(session.conn, dated)["baseline_due"] == "2026-06-30"  # shifting is a schedule change
    assert deadline_rows(session.conn, "task", dated, "current_due")[-1]["reason"] == "הזזה"
    tasks.bulk_update_tasks(session, [dated], {"shift_due_days": -10})
    assert row(session.conn, dated)["current_due"] == "2026-06-27"
    tasks.bulk_update_tasks(session, [dated, undated], {"current_due": "2026-12-24"})
    assert {row(session.conn, i)["current_due"] for i in (dated, undated)} == {"2026-12-24"}
    tasks.bulk_update_tasks(session, [dated, undated], {"current_due": None})
    assert {row(session.conn, i)["current_due"] for i in (dated, undated)} == {None}
    for bad in (0, 1.5, True, "3", 4000, -4000):
        with refuses("invalid_value"):
            tasks.bulk_update_tasks(session, [dated], {"shift_due_days": bad})
    with refuses("invalid_value"):
        tasks.bulk_update_tasks(session, [dated], {"shift_due_days": 1, "current_due": "2026-01-01"})


def test_bulk_tag_add_and_remove(session):
    keep, add, drop = tag(session), tag(session), tag(session)
    a = task(session, tag_ids=[keep, drop])
    b = task(session)
    tasks.bulk_update_tasks(session, [a, b], {"add_tag_ids": [add], "remove_tag_ids": [drop]})
    assert {t_["id"] for t_ in tasks.get_tags(session.conn, a)} == {keep, add}
    assert {t_["id"] for t_ in tasks.get_tags(session.conn, b)} == {add}
    unchanged = tasks.bulk_update_tasks(session, [a], {"add_tag_ids": [add]})
    assert unchanged.changed == 0


def test_bulk_edit_validates_the_request_itself(session):
    a = task(session)
    with pytest.raises(ValueError, match="title"):
        tasks.bulk_update_tasks(session, [a], {"title": "x"})
    with pytest.raises(ValueError, match="progress_pct"):
        tasks.preview_bulk_update(session.conn, [a], {"progress_pct": 5})
    with refuses("invalid_value"):
        tasks.bulk_update_tasks(session, [a], {})
    with refuses("invalid_value"):
        tasks.bulk_update_tasks(session, "12", {"state": "completed"})
    with refuses("invalid_state"):
        tasks.bulk_update_tasks(session, [a], {"state": "finished"}, skip_blocked=False)


def test_bulk_edit_recomputes_every_affected_project_once(session):
    pids = [project(session) for _ in range(3)]
    ids = [task(session, project_id=pid) for pid in pids for _ in range(2)]
    tasks.bulk_update_tasks(session, ids, {"state": "completed"})
    assert [project_pct(session.conn, p) for p in pids] == [100.0, 100.0, 100.0]
    # one "bulk" history row per project, not one per task
    assert all([r["note"] for r in progress_rows(session.conn, "project", p)].count("bulk") == 1 for p in pids)
    assert_caches_fresh(session.conn)


# ------------------------------------------------------------------------------------------------ atomic rollback


def test_a_failure_midway_rolls_back_create_duplicate_transfer_and_bulk(session, monkeypatch):
    pid, other, high, owner = project(session), project(session), priority(session), person(session)
    source = task(session, project_id=pid)
    add_steps(session, source, 2)
    before = db_fingerprint(session.conn)
    explode_in(monkeypatch, work_progress, "refresh_project_chain")
    with pytest.raises(Boom):
        tasks.create_task(session, "לא תישמר", project_id=pid, owner_person_id=owner)
    with pytest.raises(Boom):
        tasks.duplicate_task(session, source)
    monkeypatch.undo()
    assert db_fingerprint(session.conn) == before
    explode_in(monkeypatch, work_progress, "refresh_tasks")
    with pytest.raises(Boom):
        tasks.transfer_tasks(session, [source], other)
    with pytest.raises(Boom):
        tasks.bulk_update_tasks(session, [source], {"state": "completed", "priority_id": high})
    with pytest.raises(Boom):
        tasks.update_task(session, source, {"state": "completed", "current_due": "2026-07-01", "notes": "x"})
    with pytest.raises(Boom):
        tasks.archive_task(session, source)
    monkeypatch.undo()
    assert db_fingerprint(session.conn) == before
    r = row(session.conn, source)
    assert (r["state"], r["project_id"], r["current_due"], r["archived_at"], r["priority_id"]) == ("not_started", pid, None, None, None)
    assert deadline_rows(session.conn, "task", source) == []
    assert_caches_fresh(session.conn)


def test_a_failure_inside_delete_keeps_the_task_and_its_policy(session, monkeypatch):
    task_id = task(session)
    deadlines.set_policy(session, "task", task_id, approaching_days=5, extended_days=2)
    before = db_fingerprint(session.conn)
    explode_in(monkeypatch, work_progress, "refresh_project_chain")
    with pytest.raises(Boom):
        tasks.delete_task(session, task_id)
    monkeypatch.undo()
    assert db_fingerprint(session.conn) == before
    assert deadlines.get_policy(session.conn, "task", task_id) is not None


# ------------------------------------------------------------------------------------------------ read-only


def test_read_only_session_refuses_every_task_mutation_and_changes_no_byte(ro_session):
    before = file_sha256(ro_session.path)
    calls = [
        lambda: tasks.create_task(ro_session, "x"),
        lambda: tasks.update_task(ro_session, 1, {"title": "x"}),
        lambda: tasks.set_state(ro_session, 1, "completed"),
        lambda: tasks.archive_task(ro_session, 1),
        lambda: tasks.restore_task(ro_session, 1),
        lambda: tasks.delete_task(ro_session, 1),
        lambda: tasks.duplicate_task(ro_session, 1),
        lambda: tasks.transfer_tasks(ro_session, [1], None),
        lambda: tasks.bulk_update_tasks(ro_session, [1], {"state": "completed"}),
        lambda: tasks.set_owner(ro_session, 1, None),
        lambda: tasks.add_member(ro_session, 1, 1, "collaborator"),
        lambda: tasks.remove_member(ro_session, 1, 1, "collaborator"),
        lambda: tasks.set_tags(ro_session, 1, []),
        lambda: tasks.add_tag(ro_session, 1, 1),
        lambda: tasks.remove_tag(ro_session, 1, 1),
        lambda: tasks.add_dependency(ro_session, 1, 2),
        lambda: tasks.update_dependency(ro_session, 1, 2, "SS"),
        lambda: tasks.remove_dependency(ro_session, 1, 2),
        lambda: tasks.add_comment(ro_session, 1, "x"),
        lambda: tasks.edit_comment(ro_session, 1, "x"),
        lambda: tasks.delete_comment(ro_session, 1),
    ]
    for call in calls:
        with pytest.raises(ReadOnlyWorkspace):
            call()
    assert tasks.list_tasks(ro_session.conn) == [] and tasks.count_tasks(ro_session.conn) == 0
    assert file_sha256(ro_session.path) == before


def test_titles_are_not_unique(session):
    first, second = task(session, "זהה"), task(session, "זהה")
    assert first != second and row(session.conn, first)["title"] == row(session.conn, second)["title"]
