"""History of tasks and projects (``core/history.py``): the merged time-ordered list, its filters, the Hebrew texts, the
raw readers behind charts, catalog coverage, scale and read-only behaviour."""

from __future__ import annotations

import json
import re
import time

import pytest
from helpers_work import (
    add_steps,
    assert_caches_fresh,
    audit_ops,
    category,
    count,
    db_fingerprint,
    fake_clock,
    file_sha256,
    person,
    priority,
    project,
    refuses,
    tag,
    task,
    work_type,
)

from researchmanager.core import history, projects, steps, tasks, work_common
from researchmanager.core import workspace as ws
from researchmanager.core.constants import DATE_FIELDS
from researchmanager.core.history import HistoryEvent
from researchmanager.i18n import fmt_iso_date, fmt_iso_datetime, has_key, t

LATIN = re.compile("[A-Za-z]")
T0 = "2026-06-01T10:00:00.000000Z"


def kinds(events) -> list[str]:
    return [e.kind for e in events]


def raw_audit(conn, kind, entity_id, when, operation, changes=None, *, actor="בודק", reason=None, batch=None) -> int:
    conn.execute(
        "INSERT INTO audit_log(occurred_at, actor_label, entity_kind, entity_id, operation, changes_json, reason, batch_uid)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (when, actor, kind, entity_id, operation, None if changes is None else json.dumps(changes, ensure_ascii=False), reason, batch),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def raw_deadline(conn, kind, entity_id, when, field="current_due", old=None, new="2026-07-01", reason=None, actor="בודק") -> int:
    conn.execute(
        "INSERT INTO deadline_history (entity_kind, entity_id, occurred_at, field, old_value, new_value, reason, actor_label)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, entity_id, when, field, old, new, reason, actor),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def raw_progress(conn, kind, entity_id, when, percent=50.0, num=1.0, den=2.0, basis="equal_steps", note=None) -> int:
    conn.execute(
        "INSERT INTO progress_history (entity_kind, entity_id, occurred_at, percent, numerator, denominator, basis, note)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, entity_id, when, percent, num, den, basis, note),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


# ------------------------------------------------------------------------------------------------ merge ordering


def test_events_are_ordered_by_moment_then_source_then_row(session):
    task_id = task(session, "מיון")
    conn = session.conn
    # inserted in the WORST order for a naive merge: progress first, audit last, all at the very same moment
    p1 = raw_progress(conn, "task", task_id, T0, 10.0)
    p2 = raw_progress(conn, "task", task_id, T0, 20.0)
    d1 = raw_deadline(conn, "task", task_id, T0)
    a1 = raw_audit(conn, "task", task_id, T0, "task_updated", {"notes": [None, "א"]})
    a2 = raw_audit(conn, "task", task_id, T0, "task_updated", {"notes": ["א", "ב"]})
    events = [e for e in history.entity_history(conn, "task", task_id) if e.when == T0]
    assert [(e.source, e.row_id) for e in events] == [("audit", a1), ("audit", a2), ("deadline", d1), ("progress", p1), ("progress", p2)]


def test_moments_are_compared_as_times_not_as_text(session):
    task_id = task(session, "זמנים")
    conn = session.conn
    whole = raw_audit(conn, "task", task_id, "2026-06-01T10:00:00Z", "task_updated", {"notes": [None, "שלם"]})
    half = raw_audit(conn, "task", task_id, "2026-06-01T10:00:00.500000Z", "task_updated", {"notes": [None, "חצי"]})
    before = raw_audit(conn, "task", task_id, "2026-06-01T09:59:59.999999Z", "task_updated", {"notes": [None, "לפני"]})
    same = raw_progress(conn, "task", task_id, "2026-06-01T10:00:00.000000Z")
    events = [e for e in history.entity_history(conn, "task", task_id) if e.when.startswith("2026-06-01T")]
    # as TEXT "...00Z" sorts after "...00.5Z" and after "...00.000000Z"; as TIMES it ties with the progress row (audit first)
    assert [(e.source, e.row_id) for e in events] == [("audit", before), ("audit", whole), ("progress", same), ("audit", half)]
    assert events[0].moment < events[1].moment == events[2].moment < events[3].moment


def test_newest_first_is_exactly_the_reverse_and_limit_keeps_the_nearest_end(session):
    task_id = task(session, "הפוך")
    conn = session.conn
    for second in range(6):
        raw_audit(conn, "task", task_id, f"2026-06-01T10:00:0{second}.000000Z", "task_updated", {"notes": [None, str(second)]})
        raw_progress(conn, "task", task_id, f"2026-06-01T10:00:0{second}.000000Z", float(second))
    oldest = history.entity_history(conn, "task", task_id)
    newest = history.entity_history(conn, "task", task_id, newest_first=True)
    assert newest == list(reversed(oldest))
    assert history.entity_history(conn, "task", task_id, limit=3) == oldest[:3]
    assert history.entity_history(conn, "task", task_id, newest_first=True, limit=3) == newest[:3]
    assert history.entity_history(conn, "task", task_id, limit=0) == []
    assert history.entity_history(conn, "task", task_id, limit=10_000) == oldest
    assert history.entity_history(conn, "task", task_id) == oldest  # reading changes nothing


def test_filters_by_source_and_argument_validation(session):
    task_id = task(session, "מסנן", current_due="2026-06-30")
    tasks.update_task(session, task_id, {"current_due": "2026-07-05"}, reason="נדחה")
    add_steps(session, task_id, 2, done=1)
    conn = session.conn
    everything = history.entity_history(conn, "task", task_id)
    assert {e.source for e in everything} == {"audit", "deadline", "progress"}
    for source in history.SOURCES:
        only = history.entity_history(conn, "task", task_id, sources=[source])
        assert only and {e.source for e in only} == {source}
        assert only == [e for e in everything if e.source == source]
    both = history.entity_history(conn, "task", task_id, sources=("progress", "audit", "audit"))
    assert both == [e for e in everything if e.source != "deadline"]  # order does not depend on the order asked for
    assert history.entity_history(conn, "task", task_id, sources=[]) == []
    with refuses("invalid_value"):
        history.entity_history(conn, "task", task_id, sources=["audit", "gossip"])
    with refuses("invalid_value"):
        history.entity_history(conn, "task", task_id, limit=-1)
    with refuses("invalid_value"):
        history.entity_history(conn, "task", task_id, limit=True)
    with refuses("invalid_value"):
        history.entity_history(conn, "step", task_id)
    with refuses("invalid_value"):
        history.entity_history(conn, None, task_id)
    with refuses("invalid_value"):
        history.entity_history(conn, "task", "1")
    with refuses("invalid_value"):
        history.entity_history(conn, "task", True)
    with refuses("entity_not_found"):
        history.entity_history(conn, "task", 987654)
    with refuses("entity_not_found"):
        history.entity_history(conn, "project", task_id + 987654)


def test_each_item_sees_only_its_own_history(session):
    one, two = task(session, "אחת"), task(session, "שתיים")
    pid = project(session, "פרויקט")
    assert pid == one == two - 1  # ids collide across kinds: the (kind, id) pair is what counts
    tasks.update_task(session, one, {"notes": "שייך לראשונה"})
    projects.update_project(session, pid, {"notes": "שייך לפרויקט"})
    assert kinds(history.entity_history(session.conn, "task", two)) == ["task_created"]
    assert kinds(history.entity_history(session.conn, "task", one)) == ["task_created", "task_updated"]
    assert kinds(history.entity_history(session.conn, "project", pid)) == ["project_created", "project_updated"]
    assert history.entity_history(session.conn, "project", pid)[-1].changes[0].new_text == "שייך לפרויקט"
    assert history.entity_history(session.conn, "task", one)[-1].changes[0].new_text == "שייך לראשונה"


def test_workflow_instance_events_are_part_of_the_projects_history(session):
    from helpers_workflow import make_linear

    built = make_linear(session, "תהליך להיסטוריה", ("א", "ב"), publish=True)
    pid = project(session, "עם תהליך")
    other = project(session, "בלי תהליך")
    conn = session.conn
    stamp = "2030-06-02T08:00:00.000000Z"  # after the project was created
    instance = conn.execute(
        "INSERT INTO workflow_instance (uid, project_id, version_id, status, started_at, created_at, updated_at)"
        " VALUES ('uid-hist', ?, ?, 'active', ?, ?, ?)",
        (pid, built.version_id, stamp, stamp, stamp),
    ).lastrowid
    raw_audit(conn, "workflow_instance", instance, stamp, "instance_started")
    raw_audit(conn, "workflow_instance", instance, "2030-06-03T08:00:00.000000Z", "instance_transition", {"stage": ["א", "ב"]})
    events = history.entity_history(conn, "project", pid)
    assert kinds(events)[-2:] == ["instance_started", "instance_transition"]
    assert events[-2].summary == t("audit.op.instance_started") and events[-1].changes[0].new_text == "ב"
    assert "instance_started" not in kinds(history.entity_history(conn, "project", other))
    assert "instance_started" not in kinds(history.entity_history(conn, "task", task(session)))


# ------------------------------------------------------------------------------------------------ what the events say


@pytest.fixture
def story(session, monkeypatch):
    """A task with a rich life, one second between operations. Returns ``(task_id, project_id, helpers)``."""
    clock = fake_clock(monkeypatch)
    pid = project(session, "פרויקט הסיפור")
    owner, helper = person(session, "אורי"), person(session, "דנה")
    label = tag(session, "דחוף מאוד")
    chosen = category(session, "ביולוגיה")
    task_id = task(session, "משימת הסיפור", project_id=pid)
    clock.set("2026-06-02T09:00:00")
    tasks.update_task(session, task_id, {"current_due": "2026-06-30", "category_id": chosen, "state": "in_progress"}, reason="התחלנו")
    tasks.update_task(session, task_id, {"current_due": "2026-07-14"}, reason="הוארך בשבועיים")
    ids = add_steps(session, task_id, 3, done=1)
    tasks.set_owner(session, task_id, owner)
    tasks.add_member(session, task_id, helper, "collaborator")
    tasks.set_tags(session, task_id, [label])
    tasks.add_comment(session, task_id, "הערה")
    other = task(session, "משימה אחרת")
    tasks.add_dependency(session, other, task_id, "SS", 2)
    steps.remove_step(session, ids[2])
    tasks.set_state(session, task_id, "completed")
    tasks.set_state(session, task_id, "on_hold")
    tasks.archive_task(session, task_id)
    tasks.restore_task(session, task_id)
    return task_id, pid, {"owner": owner, "helper": helper, "tag": label, "category": chosen, "steps": ids, "other": other}


def test_a_tasks_story_reads_as_one_ordered_hebrew_list(session, story):
    task_id, _, _ = story
    events = history.entity_history(session.conn, "task", task_id)
    assert events[0].kind == "task_created" and events[0].actor == "בודק" and events[0].source == "audit"
    audit_kinds = [e.kind for e in events if e.source == "audit"]
    assert audit_kinds == [
        "task_created", "task_state_changed", "task_updated", "task_updated", "step_added", "step_added", "step_added",
        "step_state_changed", "task_owner_changed", "task_members_changed", "task_tags_changed", "comment_added",
        "task_dependency_added", "step_removed", "task_state_changed", "task_state_changed", "task_archived", "task_restored",
    ]
    assert [e.field for e in events if e.source == "deadline"] == ["baseline_due", "current_due", "current_due", "actual_finish", "actual_finish"]
    assert [e.source for e in events].count("progress") == 7  # 3 steps, 1 done, 1 removed, completed, reopened
    moments = [e.moment for e in events]
    assert moments == sorted(moments)
    assert all(e.summary and not LATIN.search(e.summary) for e in events), [e.summary for e in events if LATIN.search(e.summary)]
    assert all("{" not in e.summary and "}" not in e.summary for e in events)
    assert all(not (e.detail and LATIN.search(e.detail)) for e in events)


def test_a_date_change_appears_as_an_audit_row_and_as_a_deadline_row_with_the_typed_reason(session, story):
    task_id, _, _ = story
    events = history.entity_history(session.conn, "task", task_id)
    moves = [e for e in events if e.source == "deadline" and e.field == "current_due"]
    assert [(e.old, e.new, e.reason, e.actor) for e in moves] == [
        (None, "2026-06-30", "התחלנו", "בודק"), ("2026-06-30", "2026-07-14", "הוארך בשבועיים", "בודק")]
    assert moves[1].summary == t("history.deadline_changed", label=t("history.field.current_due"),
                                 old=fmt_iso_date("2026-06-30"), new=fmt_iso_date("2026-07-14"))
    assert moves[0].summary == t("history.deadline_changed", label=t("history.field.current_due"),
                                 old=t("history.value.none"), new=fmt_iso_date("2026-06-30"))
    updated = [e for e in events if e.kind == "task_updated" and any(c.field == "current_due" for c in e.changes)][-1]
    assert (updated.field, updated.old, updated.new, updated.reason) == ("current_due", "2026-06-30", "2026-07-14", "הוארך בשבועיים")
    change = updated.changes[0]
    assert (change.old, change.new) == ("2026-06-30", "2026-07-14")
    assert change.new_text == fmt_iso_date("2026-07-14") and change.label == t("history.field.current_due")
    assert change.text == t("history.change", label=change.label, old=change.old_text, new=change.new_text)


def test_ids_are_shown_as_names_states_in_hebrew_and_archive_as_words(session, story):
    task_id, pid, h = story
    events = history.entity_history(session.conn, "task", task_id)
    created = events[0]
    project_change = next(c for c in created.changes if c.field == "project_id")
    assert project_change.new_text == "פרויקט הסיפור" and project_change.old_text is None
    first_edit = next(e for e in events if e.kind == "task_updated")
    category_change = next(c for c in first_edit.changes if c.field == "category_id")
    assert (category_change.old_text, category_change.new_text) == (None, "ביולוגיה")
    state_event = next(e for e in events if e.kind == "task_state_changed")
    state_change = next(c for c in state_event.changes if c.field == "state")
    assert (state_change.old_text, state_change.new_text) == (t("classification.state.not_started"), t("classification.state.in_progress"))
    archived = next(e for e in events if e.kind == "task_archived")
    assert archived.changes[0].new_text == t("history.value.archived")
    assert archived.summary == t("history.summary_with_change", summary=t("audit.op.task_archived"), change=archived.changes[0].text)
    restored = next(e for e in events if e.kind == "task_restored")
    assert restored.changes[0].new_text == t("history.value.active")
    owner = next(e for e in events if e.kind == "task_owner_changed")
    assert (owner.field, owner.old, owner.new) == ("owner", None, "אורי") and owner.changes[0].label == t("history.field.owner")
    assert pid and h


def test_single_value_events_expose_old_and_new_and_multi_value_events_do_not(session, story):
    task_id, _, _ = story
    events = history.entity_history(session.conn, "task", task_id)
    owner = next(e for e in events if e.kind == "task_owner_changed")
    assert owner.summary.startswith(t("audit.op.task_owner_changed")) and "אורי" in owner.summary
    created = events[0]
    assert len(created.changes) > 1 and (created.old, created.new, created.field) == (None, None, None)
    assert created.summary == t("audit.op.task_created")


def test_steps_are_named_in_the_summary_and_scope_changes_are_visible(session, story):
    task_id, _, h = story
    events = history.entity_history(session.conn, "task", task_id)
    step_names = [steps.get_step(session.conn, s).name for s in h["steps"]]
    added = [e for e in events if e.kind == "step_added"]
    assert [e.summary for e in added] == [t("history.summary_step", summary=t("audit.op.step_added"), step=n) for n in step_names]
    removed = next(e for e in events if e.kind == "step_removed")
    assert step_names[2] in removed.summary
    done = next(e for e in events if e.kind == "step_state_changed")
    state = next(c for c in done.changes if c.field == "state")
    assert (state.old_text, state.new_text) == (t("history.value.step_state.open"), t("history.value.step_state.done"))
    assert state.label == t("history.field.step_state")


def test_members_tags_comments_and_dependencies_are_audited_under_the_task(session, story):
    task_id, _, h = story
    events = history.entity_history(session.conn, "task", task_id)
    by_kind = {e.kind: e for e in events}
    assert by_kind["task_members_changed"].changes[0].new_text == "דנה"
    assert by_kind["task_tags_changed"].changes[0].new_text == "דחוף מאוד"
    comment = by_kind["comment_added"]
    assert comment.changes == () and comment.summary == t("audit.op.comment_added")  # the id is hidden, the text never copied
    dependency = by_kind["task_dependency_added"]
    assert {c.field for c in dependency.changes} == {"predecessor", "kind", "lag_days"}
    kind_change = next(c for c in dependency.changes if c.field == "kind")
    assert kind_change.new_text == t("history.value.dependency_kind.SS")
    other_events = history.entity_history(session.conn, "task", h["other"])
    assert "task_dependency_added" in kinds(other_events)  # the predecessor sees it too


def test_automatic_reasons_are_sentences_never_tokens(session, monkeypatch):
    fake_clock(monkeypatch)
    task_id = task(session, "סיום אוטומטי")
    tasks.set_state(session, task_id, "completed")
    tasks.set_state(session, task_id, "in_progress")
    tasks.update_task(session, task_id, {"state": "completed", "actual_finish": "2026-06-01"}, reason="דווח ידנית")
    events = [e for e in history.entity_history(session.conn, "task", task_id) if e.field == "actual_finish"]
    assert [e.reason for e in events if e.source == "deadline"] == [
        t("history.reason.auto_finish"), t("history.reason.auto_finish_cleared"), "דווח ידנית"]
    everything = json.dumps([(e.reason, e.summary, e.detail) for e in history.entity_history(session.conn, "task", task_id)], ensure_ascii=False)
    assert work_common.AUTO_FINISH_REASON not in everything and "rm:" not in everything
    raw = [d.reason for d in history.deadline_history(session.conn, "task", task_id, field_name="actual_finish")]
    assert raw[0] == work_common.AUTO_FINISH_REASON  # the raw reader keeps the stored token


def test_progress_events_describe_what_changed_and_why(session, monkeypatch):
    fake_clock(monkeypatch)
    pid = project(session, "התקדמות")
    task_id = task(session, "עם צעדים", project_id=pid)
    ids = add_steps(session, task_id, 4)
    steps.set_step_state(session, ids[0], "done")
    steps.set_step_state(session, ids[1], "done")
    events = history.entity_history(session.conn, "task", task_id, sources=["progress"])
    assert events and events[0].old is None
    assert events[0].summary == t("history.progress_first", new="0%")
    figures = [e.new for e in events]
    assert figures == [0.0, 0.0, 0.0, 0.0, 25.0, 50.0]  # created empty, three more open steps, then two done
    assert events[1].summary == t("history.progress_same", value="0%")  # a bigger denominator, the same 0%
    last = events[-1]
    assert last.old == pytest.approx(25.0) and last.actor is None and last.reason is None
    assert last.summary == t("history.progress_changed", old="25%", new="50%")
    assert last.detail.endswith(t("history.note.step_state")) and "2" in last.detail and "4" in last.detail  # "2 of 4"
    project_events = history.entity_history(session.conn, "project", pid, sources=["progress"])
    assert project_events and project_events[-1].new == pytest.approx(50.0)
    assert any(t("history.note.task_added") in (e.detail or "") for e in project_events)


def test_a_figure_that_becomes_not_applicable_is_shown_as_such(session, monkeypatch):
    fake_clock(monkeypatch)
    pid = project(session, "ריק בסוף")
    task_id = task(session, "היחידה", project_id=pid)
    tasks.archive_task(session, task_id)
    points = history.progress_history(session.conn, "project", pid)
    assert [p.percent for p in points] == [0.0, None]
    events = history.entity_history(session.conn, "project", pid, sources=["progress"])
    assert events[-1].new is None and t("common.not_applicable") in events[-1].summary
    assert events[-1].detail and t("history.note.archived") in events[-1].detail


def test_raw_readers_return_the_rows_in_time_order(session):
    task_id = task(session, "גולמי")
    conn = session.conn
    raw_deadline(conn, "task", task_id, "2026-06-03T00:00:00.000000Z", "current_due", "2026-07-01", "2026-07-09", "דחייה")
    raw_deadline(conn, "task", task_id, "2026-06-01T00:00:00.000000Z", "planned_start", None, "2026-06-05", None)
    raw_deadline(conn, "task", task_id, "2026-06-02T00:00:00Z", "current_due", None, "2026-07-01", None)
    changes = history.deadline_history(conn, "task", task_id)
    assert [(c.field, c.old, c.new) for c in changes] == [
        ("planned_start", None, "2026-06-05"), ("current_due", None, "2026-07-01"), ("current_due", "2026-07-01", "2026-07-09")]
    assert changes[2].reason == "דחייה" and changes[2].actor == "בודק"
    assert [c.new for c in history.deadline_history(conn, "task", task_id, field_name="current_due")] == ["2026-07-01", "2026-07-09"]
    assert history.deadline_history(conn, "task", task_id, field_name="actual_finish") == []
    for field_name in DATE_FIELDS:
        history.deadline_history(conn, "task", task_id, field_name=field_name)
    with refuses("invalid_value"):
        history.deadline_history(conn, "task", task_id, field_name="title")
    raw_progress(conn, "task", task_id, "2026-06-02T00:00:00.000000Z", 40.0, 2.0, 5.0, "equal_steps", "step_state")
    raw_progress(conn, "task", task_id, "2026-06-01T00:00:00.000000Z", None, None, None, None, None)
    points = history.progress_history(conn, "task", task_id)
    assert [(p.percent, p.numerator, p.denominator, p.basis, p.note) for p in points] == [
        (None, None, None, None, None), (40.0, 2.0, 5.0, "equal_steps", "step_state")]
    for call in (history.deadline_history, history.progress_history):
        with refuses("entity_not_found"):
            call(conn, "task", 987654)
        with refuses("invalid_value"):
            call(conn, "step", 1)


def test_the_same_numbers_in_two_kinds_never_mix(session):
    pid = project(session, "פרויקט")
    task_id = task(session, "משימה")
    assert pid == task_id  # both are id 1 in a fresh workspace
    raw_deadline(session.conn, "project", pid, T0, "current_due", None, "2026-08-01")
    raw_progress(session.conn, "task", task_id, T0)
    assert [c.new for c in history.deadline_history(session.conn, "project", pid)] == ["2026-08-01"]
    assert history.deadline_history(session.conn, "task", task_id) == []
    assert history.progress_history(session.conn, "project", pid) == []
    assert len(history.progress_history(session.conn, "task", task_id)) == 1


def test_a_bulk_edit_shares_one_batch_across_the_tasks_it_touched(session):
    ids = [task(session) for _ in range(3)]
    result = tasks.bulk_update_tasks(session, ids, {"state": "in_progress"}, reason="התחלה משותפת")
    batches = set()
    for task_id in ids:
        event = next(e for e in history.entity_history(session.conn, "task", task_id) if e.kind == "task_state_changed")
        assert event.reason == "התחלה משותפת" and event.batch_uid
        batches.add(event.batch_uid)
    assert batches == {result.batch_uid}


def test_texts_are_clipped_but_the_raw_value_is_kept_and_spaces_collapse(session):
    task_id = task(session, "ארוך")
    long_note = "מילה " * 60
    tasks.update_task(session, task_id, {"notes": long_note})
    tasks.update_task(session, task_id, {"notes": "שורה\n\nשנייה    ושלישית"})
    events = [e for e in history.entity_history(session.conn, "task", task_id) if e.kind == "task_updated"]
    first, second = events[0].changes[0], events[1].changes[0]
    assert first.new_text.endswith("…") and len(first.new_text) == 100 and first.new == long_note.strip()
    assert second.new_text == "שורה שנייה ושלישית" and second.old_text.endswith("…")
    assert second.old == long_note.strip()


def test_numbers_percentages_enums_and_recurrence_have_readable_values(session):
    task_id = task(session, "ערכים")
    tasks.update_task(session, task_id, {
        "estimated_effort_h": 12.5, "estimated_duration_days": 4, "progress_mode": "manual", "manual_percent": 37.5,
        "recurrence": {"frequency": "daily"},
    })
    updated = next(e for e in history.entity_history(session.conn, "task", task_id) if e.kind == "task_updated")
    shown = {c.field: c for c in updated.changes}
    assert shown["estimated_effort_h"].new_text == "12.5" and shown["estimated_duration_days"].new_text == "4"
    assert shown["progress_mode"].new_text == t("history.value.progress_mode.manual")
    assert shown["recurrence_json"].new_text == t("history.value.recurrence_set")
    assert shown["manual_percent"].new_text == "37.5"
    project_id = project(session, "הגדרות")
    projects.update_project(session, project_id, {"progress_weighting": "effort", "budget_planned": 1000.0})
    event = next(e for e in history.entity_history(session.conn, "project", project_id) if e.kind == "project_updated")
    values = {c.field: c.new_text for c in event.changes}
    assert values["progress_weighting"] == t("history.value.progress_weighting.effort") and values["budget_planned"] == "1,000"


def test_a_deleted_reference_and_an_unknown_operation_never_break_the_list(session):
    task_id = task(session, "שבור")
    gone = category(session, "זמני")
    tasks.update_task(session, task_id, {"category_id": gone})
    session.conn.execute("DELETE FROM category WHERE id = ?", (gone,))
    raw_audit(session.conn, "task", task_id, "2026-07-01T00:00:00.000000Z", "operation_from_the_future", {"mystery_column": [1, 2]})
    raw_audit(session.conn, "task", task_id, "2026-07-02T00:00:00.000000Z", "task_updated", None)
    session.conn.execute("INSERT INTO audit_log(occurred_at, actor_label, entity_kind, entity_id, operation, changes_json)"
                         " VALUES ('2026-07-03T00:00:00.000000Z', ' ', 'task', ?, 'task_updated', '[1, 2]')", (task_id,))
    session.conn.execute("INSERT INTO audit_log(occurred_at, actor_label, entity_kind, entity_id, operation, changes_json)"
                         " VALUES ('2026-07-04T00:00:00.000000Z', 'בודק', 'task', ?, 'task_updated', '{\"notes\": \"not a pair\"}')", (task_id,))
    events = history.entity_history(session.conn, "task", task_id)
    category_change = next(c for e in events for c in e.changes if c.field == "category_id")
    assert category_change.new_text == t("history.value.deleted")
    future = next(e for e in events if e.kind == "operation_from_the_future")
    assert future.changes[0].label == "mystery_column"  # the raw name, as a last resort
    assert (future.changes[0].old_text, future.changes[0].new_text) == ("1", "2")
    assert future.summary == t("history.summary_with_change", summary=t("audit.op.unknown"), change=future.changes[0].text)
    blanks = [e for e in events if e.when.startswith("2026-07-0") and e.kind == "task_updated"]
    assert [e.changes for e in blanks] == [(), (), ()] and blanks[1].actor is None  # a blank actor is "unknown", not " "
    assert [e.summary for e in blanks] == [t("audit.op.task_updated")] * 3  # malformed details read as no details


def test_when_text_is_the_local_time_in_the_standard_format(session):
    task_id = task(session, "זמן")
    event = history.entity_history(session.conn, "task", task_id)[0]
    assert event.when_text == fmt_iso_datetime(event.when)
    assert re.search(r"\d{2}/\d{2}/\d{4} \d{2}:\d{2}", event.when_text)
    assert isinstance(event, HistoryEvent) and event.moment.tzinfo is not None
    garbage = HistoryEvent("audit", "x", "not a time", None, "x")
    assert garbage.moment.year == 1  # unparseable sorts first instead of crashing a view
    assert garbage.when_text == "not a time"


# ------------------------------------------------------------------------------------------------ catalog coverage


def test_every_audit_operation_the_services_write_has_a_hebrew_label():
    from researchmanager.core import projects as p, steps as s, tasks as t_mod

    wanted = {*t_mod.AUDIT_OPERATIONS, *p.AUDIT_OPERATIONS, *s.AUDIT_OPERATIONS,
              "comment_added", "comment_edited", "comment_deleted", "field_values_set"}
    missing = sorted(op for op in wanted if not has_key(f"audit.op.{op}"))
    assert missing == []
    assert has_key("audit.op.unknown")
    for op in wanted:
        assert not LATIN.search(t(f"audit.op.{op}"))


def test_every_progress_note_and_enum_value_has_a_label():
    notes = {"task_added", "task_removed", "subproject_added", "subproject_removed", "project_moved", "step_added",
             "step_removed", "step_restored", "step_state", "step_scope", "step_weight", "state", "mode", "transfer",
             "weight", "update", "archived", "restored", "bulk", "recompute", "wfrt_steps", "wfrt_stage"}
    assert sorted(n for n in notes if not has_key(f"history.note.{n}")) == []
    from researchmanager.core.constants import PROGRESS_MODES, STATES

    assert all(has_key(f"history.value.progress_mode.{m}") for m in PROGRESS_MODES if m != "auto") and has_key("history.value.progress_mode.auto")
    assert all(has_key(f"classification.state.{s}") for s in STATES)
    assert all(has_key(f"history.value.dependency_kind.{k}") for k in ("FS", "SS", "FF", "SF"))
    assert all(has_key(f"history.value.step_state.{s}") for s in ("open", "done", "na"))


def test_every_column_a_service_audits_has_a_label(session, monkeypatch):
    """Runs every audited operation of tasks, steps and projects once and checks that no field falls back to its raw
    column name (the Hebrew catalog covers everything the services can write)."""
    fake_clock(monkeypatch)
    a, b = person(session), person(session)
    t1, t2 = tag(session), tag(session)
    wt = work_type(session)
    pid, other = project(session, "ראשי"), project(session, "משני")
    sub = project(session, "תת", parent_id=pid)
    task_id = tasks.create_task(
        session, "מקיפה", project_id=pid, summary="א", description="ב", category_id=category(session), work_type_id=wt,
        priority_id=priority(session), state="in_progress", planned_start="2026-06-01", current_due="2026-06-30",
        forecast_finish="2026-07-01", estimated_duration_days=3, estimated_effort_h=8, actual_effort_h=1,
        progress_mode="weighted_steps", agg_weight=2, recurrence={"frequency": "weekly"}, external_ref="ר1", notes="נ",
        owner_person_id=a, collaborator_ids=[b], tag_ids=[t1],
    )
    tasks.update_task(session, task_id, {"title": "שם חדש", "manual_percent": None, "actual_finish": "2026-06-20", "state": "completed"})
    tasks.update_task(session, task_id, {"state": "blocked"})
    tasks.transfer_tasks(session, [task_id], other)
    tasks.bulk_update_tasks(session, [task_id], {"priority_id": priority(session), "add_tag_ids": [t2]})
    dup = tasks.duplicate_task(session, task_id)
    tasks.add_dependency(session, task_id, dup, "FF", 1)
    tasks.update_dependency(session, task_id, dup, "SF", 2)
    tasks.remove_dependency(session, task_id, dup)
    tasks.add_comment(session, task_id, "הערה")
    step = steps.add_step(session, task_id, "צעד", weight=2)
    steps.update_step(session, step, {"name": "צעד חדש", "weight": 3, "assignee_id": a, "start_date": "2026-06-02", "due_date": "2026-06-05", "notes": "הערה"})
    steps.set_step_state(session, step, "done")
    steps.set_step_state(session, step, "na")
    steps.set_step_state(session, step, "open")
    steps.reorder_steps(session, task_id, [steps.add_step(session, task_id, "שני"), step])
    steps.remove_step(session, step)
    steps.restore_step(session, step)
    tasks.archive_task(session, task_id)
    tasks.restore_task(session, task_id, new_project_id=pid)
    projects.update_project(session, pid, {"name": "ראשי חדש", "summary": "ס", "objectives": "מ", "budget_planned": 5, "budget_actual": 1,
                                           "effort_planned_h": 2, "effort_actual_h": 1, "progress_weighting": "effort",
                                           "current_due": "2026-09-01", "state": "completed", "leader_person_id": a,
                                           "participant_ids": [b], "tag_ids": [t1]})
    projects.move_project(session, sub, other)
    projects.add_relation(session, pid, other, "קשר")
    projects.remove_relation(session, pid, other)
    projects.add_comment(session, pid, "הערה")
    projects.archive_project(session, sub)
    projects.restore_project(session, sub)
    copy = projects.duplicate_project(session, pid, deep=True)
    unlabeled: set[str] = set()
    audited = 0
    for kind, entity_ids in (("task", [task_id, dup]), ("project", [pid, sub, other, copy])):
        for entity_id in entity_ids:
            for event in history.entity_history(session.conn, kind, entity_id):
                assert not LATIN.search(event.summary), event.summary  # no operation name leaks into the text
                for change in event.changes:
                    audited += 1
                    if not has_key(f"history.field.{change.field}"):
                        unlabeled.add(change.field)
                    assert not LATIN.search(change.text), change
    assert unlabeled == set(), unlabeled
    assert audited > 60  # the run really did exercise the audit rows
    assert_caches_fresh(session.conn)


def test_every_field_label_is_a_hebrew_word():
    from researchmanager.i18n import he

    labels = {k: t(k) for k in sorted(he.STRINGS) if k.startswith("history.field.")}
    assert len(labels) > 40
    assert all(v.strip() and not LATIN.search(v) for v in labels.values())


# ------------------------------------------------------------------------------------------------ scale and read-only


def test_a_long_history_is_merged_quickly(session):
    task_id = task(session, "הרבה היסטוריה")
    conn = session.conn
    conn.execute("BEGIN IMMEDIATE")
    for n in range(1500):
        stamp = f"2026-01-{1 + n % 28:02d}T{n % 24:02d}:{n % 60:02d}:00.{n:06d}Z"
        conn.execute(
            "INSERT INTO audit_log(occurred_at, actor_label, entity_kind, entity_id, operation, changes_json)"
            " VALUES (?, 'בודק', 'task', ?, 'task_updated', ?)",
            (stamp, task_id, json.dumps({"notes": [f"ישן {n}", f"חדש {n}"]}, ensure_ascii=False)),
        )
    for n in range(500):
        raw_progress(conn, "task", task_id, f"2026-02-{1 + n % 28:02d}T{n % 24:02d}:00:00.{n:06d}Z", float(n % 100))
        raw_deadline(conn, "task", task_id, f"2026-03-{1 + n % 28:02d}T{n % 24:02d}:00:00.{n:06d}Z", "current_due", f"2026-04-{1 + n % 28:02d}", f"2026-05-{1 + n % 28:02d}")
    conn.execute("COMMIT")
    started = time.perf_counter()
    events = history.entity_history(conn, "task", task_id)
    elapsed = time.perf_counter() - started
    assert len(events) == 1 + 1500 + 500 + 500
    moments = [e.moment for e in events]
    assert moments == sorted(moments)
    assert elapsed < 5, f"merging 2500 events took {elapsed:.2f}s"
    assert len(history.entity_history(conn, "task", task_id, newest_first=True, limit=50)) == 50


def test_history_of_a_read_only_workspace_is_readable_and_changes_no_byte(make_workspace):
    path = make_workspace()
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    pid = project(writer, "לקריאה")
    task_id = task(writer, "משימה", project_id=pid, current_due="2026-06-30")
    tasks.update_task(writer, task_id, {"current_due": "2026-07-30"}, reason="נדחה")
    add_steps(writer, task_id, 2, done=1)
    writer.close()
    before = file_sha256(path)
    reader = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        fingerprint = db_fingerprint(reader.conn)
        for kind, entity_id in (("task", task_id), ("project", pid)):
            events = history.entity_history(reader.conn, kind, entity_id)
            assert events and history.entity_history(reader.conn, kind, entity_id, newest_first=True) == list(reversed(events))
            history.progress_history(reader.conn, kind, entity_id)
            history.deadline_history(reader.conn, kind, entity_id)
        assert db_fingerprint(reader.conn) == fingerprint
    finally:
        reader.close()
    assert file_sha256(path) == before


def test_history_never_writes_even_in_a_writable_session(session):
    task_id = task(session, "קריאה בלבד")
    tasks.update_task(session, task_id, {"notes": "x"})
    before = db_fingerprint(session.conn)
    history.entity_history(session.conn, "task", task_id)
    history.progress_history(session.conn, "task", task_id)
    history.deadline_history(session.conn, "task", task_id)
    assert db_fingerprint(session.conn) == before
    assert audit_ops(session.conn, "task", task_id) == ["task_created", "task_updated"]
    assert count(session.conn, "audit_log", "entity_kind = 'task' AND entity_id = ?", (task_id,)) == 2
