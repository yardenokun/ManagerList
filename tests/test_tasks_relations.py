"""Task relations (``core/tasks.py``): people and roles, tags, comments, dependencies and recurrence rules.

The core task rules (create/update/state/archive/delete/duplicate/transfer/bulk) are in ``test_tasks.py``; the
list/search reads in ``test_tasks_reads.py``.
"""

from __future__ import annotations

import json
import random
from datetime import date

import pytest
from helpers_work import (
    assert_caches_fresh,
    audit_changes,
    audit_ops,
    audit_rows,
    count,
    db_fingerprint,
    fake_clock,
    file_sha256,
    person,
    project,
    refuses,
    tag,
    task,
    unique,
)

from researchmanager.core import tasks
from researchmanager.errors import ReadOnlyWorkspace

# ------------------------------------------------------------------------------------------------ owner and members


def test_the_owner_is_a_single_atomic_swap(session):
    task_id = task(session)
    first, second = person(session, "אורי"), person(session, "בני")
    assert tasks.set_owner(session, task_id, first) is True
    assert tasks.set_owner(session, task_id, first) is False  # nothing changed, nothing audited
    assert tasks.set_owner(session, task_id, second, reason="העברת אחריות") is True
    owners = [m for m in tasks.list_members(session.conn, task_id) if m.role == "owner"]
    assert [(m.person_id, m.display_name) for m in owners] == [(second, "בני")]
    rows = audit_rows(session.conn, "task", task_id, "task_owner_changed")
    assert [audit_changes(r)["owner"] for r in rows] == [[None, "אורי"], ["אורי", "בני"]]
    assert rows[1]["reason"] == "העברת אחריות"
    assert tasks.set_owner(session, task_id, None) is True
    assert tasks.set_owner(session, task_id, None) is False
    assert tasks.list_members(session.conn, task_id) == []
    assert_caches_fresh(session.conn)


def test_owner_changes_touch_the_task_and_nothing_else(session, monkeypatch):
    task_id = task(session, "ללא שינוי בכותרת")
    fake_clock(monkeypatch)
    before = session.conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
    tasks.set_owner(session, task_id, person(session))
    after = session.conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
    changed = {k for k in before.keys() if before[k] != after[k]}  # noqa: SIM118
    assert changed == {"updated_at"}


def test_roles_collaborator_reviewer_observer_and_the_owner_role_through_add_member(session):
    task_id = task(session)
    a, b, c, d = (person(session, n) for n in ("אבי", "בתיה", "גילה", "דנה"))
    assert tasks.add_member(session, task_id, a, "collaborator") is True
    assert tasks.add_member(session, task_id, a, "collaborator") is False  # idempotent
    assert tasks.add_member(session, task_id, a, "reviewer") is True  # one person may hold several roles
    tasks.add_member(session, task_id, b, "observer")
    tasks.add_member(session, task_id, c, "owner")
    tasks.add_member(session, task_id, d, "owner")  # the owner role is a swap, not a second owner
    listed = [(m.role, m.display_name) for m in tasks.list_members(session.conn, task_id)]
    assert listed == [("owner", "דנה"), ("collaborator", "אבי"), ("reviewer", "אבי"), ("observer", "בתיה")]
    assert count(session.conn, "task_member", "task_id = ? AND role = 'owner'", (task_id,)) == 1
    ops = audit_ops(session.conn, "task", task_id)
    assert ops.count("task_members_changed") == 3 and ops.count("task_owner_changed") == 2


def test_members_are_listed_in_role_order_then_by_name(session):
    task_id = task(session)
    names = ["תמר", "אילן", "רונית", "בועז"]
    for name in names:
        tasks.add_member(session, task_id, person(session, name), "collaborator")
    assert [m.display_name for m in tasks.list_members(session.conn, task_id)] == sorted(names)


def test_removing_members_and_the_owner(session):
    task_id = task(session)
    owner, helper = person(session), person(session)
    tasks.set_owner(session, task_id, owner)
    tasks.add_member(session, task_id, helper, "collaborator")
    assert tasks.remove_member(session, task_id, helper, "collaborator") is True
    assert tasks.remove_member(session, task_id, helper, "collaborator") is False  # not a member any more
    assert tasks.remove_member(session, task_id, owner, "collaborator") is False  # holds a different role
    assert tasks.remove_member(session, task_id, owner, "owner") is True
    assert tasks.list_members(session.conn, task_id) == []
    last = audit_rows(session.conn, "task", task_id)[-1]
    assert last["operation"] == "task_owner_changed" and audit_changes(last)["owner"][1] is None


def test_member_refusals(session):
    task_id = task(session)
    active, gone = person(session), person(session, archived=True)
    with refuses("invalid_value"):
        tasks.add_member(session, task_id, active, "leader")  # a project role, not a task role
    with refuses("invalid_value"):
        tasks.add_member(session, task_id, active, None)
    with refuses("invalid_value"):
        tasks.remove_member(session, task_id, active, "boss")
    with refuses("archived_ref"):
        tasks.add_member(session, task_id, gone, "collaborator")
    with refuses("archived_ref"):
        tasks.set_owner(session, task_id, gone)
    with refuses("entity_not_found"):
        tasks.add_member(session, task_id, 987654, "reviewer")
    with refuses("entity_not_found"):
        tasks.set_owner(session, task_id, 987654)
    with refuses("entity_not_found"):
        tasks.add_member(session, 987654, active, "reviewer")
    with refuses("invalid_value"):
        tasks.add_member(session, task_id, "3", "reviewer")
    with refuses("invalid_value"):
        tasks.add_member(session, task_id, True, "reviewer")
    with refuses("invalid_value"):
        tasks.set_owner(session, task_id, 1.5)
    assert count(session.conn, "task_member") == 0
    assert audit_ops(session.conn, "task", task_id) == ["task_created"]


def test_an_archived_person_stays_on_the_task_and_stays_listed(session):
    from researchmanager.core import people

    task_id = task(session)
    leaving = person(session)
    tasks.set_owner(session, task_id, leaving)
    people.archive_person(session, leaving)
    members = tasks.list_members(session.conn, task_id)
    assert [(m.person_id, m.archived) for m in members] == [(leaving, True)]
    assert tasks.set_owner(session, task_id, leaving) is False  # keeping what is already there is fine
    other = person(session)
    tasks.set_owner(session, task_id, other)  # and it can be replaced
    assert [m.person_id for m in tasks.list_members(session.conn, task_id)] == [other]


def test_collaborators_through_update_task_replace_the_set_with_one_audit_row(session):
    task_id = task(session)
    a, b, c = person(session), person(session), person(session)
    tasks.update_task(session, task_id, {"collaborator_ids": [a, b]})
    tasks.update_task(session, task_id, {"collaborator_ids": [b, c]}, reason="החלפה")
    now = {m.person_id for m in tasks.list_members(session.conn, task_id) if m.role == "collaborator"}
    assert now == {b, c}
    rows = audit_rows(session.conn, "task", task_id, "task_members_changed")
    assert len(rows) == 2 and rows[1]["reason"] == "החלפה"
    assert tasks.update_task(session, task_id, {"collaborator_ids": [c, b]}).changed == {}  # the same set: no row
    assert len(audit_rows(session.conn, "task", task_id, "task_members_changed")) == 2


def test_an_archived_task_takes_no_member_tag_comment_or_dependency_changes(session):
    task_id, other, who, label = task(session), task(session), person(session), tag(session)
    comment = tasks.add_comment(session, task_id, "לפני הארכיון")
    tasks.archive_task(session, task_id)
    for call in (
        lambda: tasks.set_owner(session, task_id, who),
        lambda: tasks.add_member(session, task_id, who, "reviewer"),
        lambda: tasks.set_tags(session, task_id, [label]),
        lambda: tasks.add_tag(session, task_id, label),
        lambda: tasks.add_comment(session, task_id, "אחרי"),
        lambda: tasks.edit_comment(session, comment, "ערוך"),
        lambda: tasks.delete_comment(session, comment),
    ):
        with refuses("item_archived"):
            call()
    with refuses("archived_ref"):  # a dependency is a NEW link to the task, on either side
        tasks.add_dependency(session, task_id, other)
    with refuses("archived_ref"):
        tasks.add_dependency(session, other, task_id)
    assert len(tasks.list_comments(session.conn, task_id)) == 1  # reading an archived task is fine
    tasks.restore_task(session, task_id, new_project_id=None)
    tasks.add_comment(session, task_id, "אחרי השחזור")


# ------------------------------------------------------------------------------------------------ tags


def test_tags_are_replaced_added_and_removed_with_names_in_the_audit(session):
    task_id = task(session)
    red, blue, green = tag(session, "אדום"), tag(session, "כחול"), tag(session, "ירוק")
    assert tasks.set_tags(session, task_id, [blue, red]) is True
    assert [g["name"] for g in tasks.get_tags(session.conn, task_id)] == ["אדום", "כחול"]  # by name, not by id
    assert tasks.set_tags(session, task_id, [red, blue, red]) is False  # the same set (duplicates collapse)
    assert tasks.add_tag(session, task_id, green) is True
    assert tasks.add_tag(session, task_id, green) is False
    assert tasks.remove_tag(session, task_id, red) is True
    assert tasks.remove_tag(session, task_id, red) is False
    assert [g["name"] for g in tasks.get_tags(session.conn, task_id)] == ["ירוק", "כחול"]
    rows = audit_rows(session.conn, "task", task_id, "task_tags_changed")
    assert len(rows) == 3
    assert audit_changes(rows[0])["tags"] == [[], ["כחול", "אדום"]]
    assert tasks.set_tags(session, task_id, []) is True
    assert tasks.get_tags(session.conn, task_id) == []


def test_tag_refusals_and_archived_tags(session):
    task_id = task(session)
    kept, later_gone, fresh = tag(session), tag(session), tag(session)
    tasks.set_tags(session, task_id, [kept, later_gone])
    from researchmanager.core import classification as cls

    cls.archive_tag(session, later_gone)
    assert tasks.set_tags(session, task_id, [kept, later_gone]) is False  # an archived tag already carried may stay
    with refuses("archived_ref"):
        tasks.add_tag(session, task(session), later_gone)
    with refuses("entity_not_found"):
        tasks.set_tags(session, task_id, [987654])
    with refuses("invalid_value"):
        tasks.set_tags(session, task_id, "12")
    with refuses("invalid_value"):
        tasks.set_tags(session, task_id, [1.5])
    with refuses("invalid_value"):
        tasks.add_tag(session, task_id, None)
    with refuses("entity_not_found"):
        tasks.set_tags(session, 987654, [fresh])
    assert [g["id"] for g in tasks.get_tags(session.conn, task_id)] == sorted([kept, later_gone])


# ------------------------------------------------------------------------------------------------ comments


def test_comments_are_kept_in_order_with_the_actor_as_author(session):
    task_id = task(session)
    first = tasks.add_comment(session, task_id, "ההערה הראשונה")
    second = tasks.add_comment(session, task_id, "  ההערה\r\nהשנייה‏  ")
    listed = tasks.list_comments(session.conn, task_id)
    assert [c.id for c in listed] == [first, second]
    assert listed[1].body == "ההערה\nהשנייה"  # trimmed, line breaks normalised, invisible marks removed
    assert (listed[0].author, listed[0].entity_kind, listed[0].entity_id) == ("בודק", "task", task_id)
    assert [c.id for c in tasks.list_comments(session.conn, task_id, newest_first=True)] == [second, first]
    assert listed[0].edited_at is None and listed[0].uid


def test_editing_and_deleting_comments(session):
    task_id = task(session)
    comment = tasks.add_comment(session, task_id, "גרסה א")
    assert tasks.edit_comment(session, comment, "גרסה א") is False
    assert tasks.edit_comment(session, comment, "גרסה ב") is True
    edited = tasks.list_comments(session.conn, task_id)[0]
    assert edited.body == "גרסה ב" and edited.edited_at is not None
    tasks.delete_comment(session, comment)
    assert tasks.list_comments(session.conn, task_id) == []
    ops = audit_ops(session.conn, "task", task_id)
    assert ops[-3:] == ["comment_added", "comment_edited", "comment_deleted"]
    assert "גרסה" not in " ".join(str(r["changes_json"]) for r in audit_rows(session.conn, "task", task_id))  # no free text


def test_comment_refusals(session):
    task_id = task(session)
    with refuses("required"):
        tasks.add_comment(session, task_id, "   ")
    with refuses("required"):
        tasks.add_comment(session, task_id, "‏‎")
    with refuses("required"):
        tasks.add_comment(session, task_id, None)
    with refuses("invalid_value"):
        tasks.add_comment(session, task_id, 5)
    with refuses("too_long"):
        tasks.add_comment(session, task_id, "א" * 20_001)
    with refuses("entity_not_found"):
        tasks.add_comment(session, 987654, "x")
    with refuses("entity_not_found"):
        tasks.edit_comment(session, 987654, "x")
    with refuses("entity_not_found"):
        tasks.delete_comment(session, 987654)
    with refuses("entity_not_found"):
        tasks.list_comments(session.conn, 987654)
    comment = tasks.add_comment(session, task_id, "תקין")
    with refuses("required"):
        tasks.edit_comment(session, comment, "")
    assert tasks.add_comment(session, task_id, "א" * 20_000)  # the limit itself is fine


def test_comments_do_not_count_as_history_so_a_task_with_only_comments_can_still_be_deleted(session):
    task_id = task(session)
    tasks.add_comment(session, task_id, "הערה")
    tasks.delete_task(session, task_id)
    assert count(session.conn, "comment", "entity_kind = 'task' AND entity_id = ?", (task_id,)) == 0


# ------------------------------------------------------------------------------------------------ dependencies


def test_dependencies_default_to_finish_to_start_and_list_both_ways(session):
    a, b, c = task(session, "א"), task(session, "ב"), task(session, "ג")
    tasks.add_dependency(session, a, b)
    tasks.add_dependency(session, b, c, "SS", 2)
    ins = tasks.list_dependencies(session.conn, b, "in")
    outs = tasks.list_dependencies(session.conn, b, "out")
    both = tasks.list_dependencies(session.conn, b)
    assert [(d.predecessor_title, d.successor_title, d.kind, d.lag_days) for d in ins] == [("א", "ב", "FS", 0)]
    assert [(d.predecessor_title, d.successor_title, d.kind, d.lag_days) for d in outs] == [("ב", "ג", "SS", 2)]
    assert [(d.predecessor_id, d.successor_id) for d in both] == [(a, b), (b, c)]
    assert tasks.list_dependencies(session.conn, a, "in") == []
    for kind in ("FS", "SS", "FF", "SF"):
        x, y = task(session), task(session)
        tasks.add_dependency(session, x, y, kind, -3650)
        assert tasks.list_dependencies(session.conn, y, "in")[0].kind == kind
    with refuses("invalid_value"):
        tasks.list_dependencies(session.conn, a, "sideways")
    with refuses("entity_not_found"):
        tasks.list_dependencies(session.conn, 987654)


def test_dependency_refusals(session):
    a, b, c = task(session), task(session), task(session)
    tasks.add_dependency(session, a, b)
    tasks.add_dependency(session, b, c)
    with refuses("self_dependency"):
        tasks.add_dependency(session, a, a)
    with refuses("duplicate_dependency"):
        tasks.add_dependency(session, a, b, "SS")
    with refuses("cycle"):
        tasks.add_dependency(session, b, a)  # the direct reverse
    with refuses("cycle"):
        tasks.add_dependency(session, c, a)  # through b
    with refuses("invalid_value"):
        tasks.add_dependency(session, a, c, "XX")
    with refuses("invalid_value"):
        tasks.add_dependency(session, a, c, None)
    with refuses("invalid_value"):
        tasks.add_dependency(session, a, c, "FS", 3651)
    with refuses("invalid_value"):
        tasks.add_dependency(session, a, c, "FS", True)
    with refuses("invalid_value"):
        tasks.add_dependency(session, a, c, "FS", 1.5)
    with refuses("invalid_value"):
        tasks.add_dependency(session, a, "3")
    with refuses("entity_not_found"):
        tasks.add_dependency(session, a, 987654)
    with refuses("entity_not_found"):
        tasks.add_dependency(session, 987654, a)
    assert count(session.conn, "task_dependency") == 2


def test_the_dependency_graph_stays_acyclic_over_random_additions(session):
    rng = random.Random(20260615)
    ids = [task(session) for _ in range(12)]
    edges: set[tuple[int, int]] = set()
    for _ in range(80):
        p, s = rng.choice(ids), rng.choice(ids)
        try:
            tasks.add_dependency(session, p, s)
        except Exception as exc:  # the refusals are ValidationError; anything else must fail the test
            assert exc.__class__.__name__ == "ValidationError"
            continue
        edges.add((p, s))
    assert count(session.conn, "task_dependency") == len(edges) > 5
    # a topological order exists <=> no cycle
    remaining, left = set(ids), set(edges)
    while remaining:
        free = {n for n in remaining if not any(s == n for _, s in left)}
        assert free, "the stored dependencies contain a loop"
        remaining -= free
        left = {(p, s) for p, s in left if p not in free}


def test_dependency_updates_and_removal_are_audited_on_both_tasks(session):
    a, b = task(session, "קודמת"), task(session, "עוקבת")
    tasks.add_dependency(session, a, b)
    assert tasks.update_dependency(session, a, b, "FS", 0) is False
    assert tasks.update_dependency(session, a, b, "FF", 5) is True
    row = tasks.list_dependencies(session.conn, b, "in")[0]
    assert (row.kind, row.lag_days) == ("FF", 5)
    assert tasks.remove_dependency(session, a, b) is True
    assert tasks.remove_dependency(session, a, b) is False
    for entity in (a, b):
        assert audit_ops(session.conn, "task", entity)[-3:] == [
            "task_dependency_added",
            "task_dependency_updated",
            "task_dependency_removed",
        ]
    added = audit_rows(session.conn, "task", b, "task_dependency_added")[0]
    assert audit_changes(added)["predecessor"] == [None, "קודמת"]  # titles, never raw ids
    updated = audit_rows(session.conn, "task", a, "task_dependency_updated")[0]
    assert audit_changes(updated)["kind"] == ["FS", "FF"] and audit_changes(updated)["successor"] == ["עוקבת", "עוקבת"]
    with refuses("entity_not_found"):
        tasks.update_dependency(session, a, b, "FS")
    with refuses("invalid_value"):
        tasks.update_dependency(session, a, b, "ZZ")
    with refuses("invalid_value"):
        tasks.update_dependency(session, a, b, "FS", 99_999)


def test_dependencies_do_not_change_progress_or_states(session):
    a, b = task(session, state="in_progress"), task(session)
    pid = project(session)
    tasks.transfer_tasks(session, [a, b], pid)
    before = (session.conn.execute("SELECT id, state, progress_pct FROM task ORDER BY id").fetchall(),)
    tasks.add_dependency(session, a, b)
    after = (session.conn.execute("SELECT id, state, progress_pct FROM task ORDER BY id").fetchall(),)
    assert [tuple(r) for r in before[0]] == [tuple(r) for r in after[0]]
    assert_caches_fresh(session.conn)


def test_a_task_with_a_dependency_has_history_so_it_is_archived_not_deleted(session):
    a, b = task(session), task(session)
    tasks.add_dependency(session, a, b)
    with refuses("has_history"):
        tasks.delete_task(session, a)
    tasks.remove_dependency(session, a, b)
    with refuses("has_history"):
        tasks.delete_task(session, a)  # the audit rows of the removed link remain: it is no longer a pristine task


def test_relation_mutations_refuse_a_read_only_session_and_reads_still_work(ro_session):
    before = file_sha256(ro_session.path)
    for call in (
        lambda: tasks.add_dependency(ro_session, 1, 2),
        lambda: tasks.update_dependency(ro_session, 1, 2, "SS"),
        lambda: tasks.remove_dependency(ro_session, 1, 2),
        lambda: tasks.add_comment(ro_session, 1, "x"),
        lambda: tasks.edit_comment(ro_session, 1, "x"),
        lambda: tasks.delete_comment(ro_session, 1),
        lambda: tasks.set_owner(ro_session, 1, None),
        lambda: tasks.set_tags(ro_session, 1, []),
    ):
        with pytest.raises(ReadOnlyWorkspace):
            call()
    with refuses("entity_not_found"):
        tasks.list_dependencies(ro_session.conn, 1)  # a fresh workspace has no task: reads answer, they do not write
    assert file_sha256(ro_session.path) == before


# ------------------------------------------------------------------------------------------------ recurrence rules


@pytest.mark.parametrize(
    ("rule", "canonical"),
    [
        ({"frequency": "daily"}, {"frequency": "daily", "interval": 1}),
        ({"frequency": "weekly", "interval": 2, "weekdays": ["wed", "sun"]},
         {"frequency": "weekly", "interval": 2, "weekdays": ["sun", "wed"]}),  # a Sunday-first week, sorted
        ({"frequency": "monthly", "until": "2027-01-31"}, {"frequency": "monthly", "interval": 1, "until": "2027-01-31"}),
        ({"frequency": "yearly", "count": 3}, {"frequency": "yearly", "interval": 1, "count": 3}),
        ('{"frequency": "daily", "interval": 7}', {"frequency": "daily", "interval": 7}),  # the same as text
    ],
)
def test_valid_rules_are_canonicalised(rule, canonical):
    assert tasks.validate_recurrence(rule) == canonical
    assert tasks.validate_recurrence(canonical) == canonical  # idempotent


@pytest.mark.parametrize(
    "rule",
    [
        None, 5, [], "", "not json", "[1]", {},
        {"frequency": "hourly"},
        {"frequency": "daily", "interval": 0},
        {"frequency": "daily", "interval": 1001},
        {"frequency": "daily", "interval": True},
        {"frequency": "daily", "interval": 1.5},
        {"frequency": "daily", "weekdays": ["mon"]},
        {"frequency": "weekly", "weekdays": []},
        {"frequency": "weekly", "weekdays": ["mon", "mon"]},
        {"frequency": "weekly", "weekdays": ["funday"]},
        {"frequency": "weekly", "weekdays": "mon"},
        {"frequency": "daily", "until": "2026-01-01", "count": 2},
        {"frequency": "daily", "until": "31/01/2026"},
        {"frequency": "daily", "until": None},
        {"frequency": "daily", "count": 0},
        {"frequency": "daily", "count": 10_001},
        {"frequency": "daily", "count": False},
        {"frequency": "daily", "colour": "red"},
    ],
)
def test_bad_rules_are_refused_with_a_specific_hebrew_reason(rule):
    with refuses("bad_recurrence") as info:
        tasks.validate_recurrence(rule)
    reason = info.value.params["reason"]
    assert reason and all("א" <= ch <= "ת" or not ch.isalpha() for ch in reason)  # Hebrew text, no code word


def test_next_occurrences_daily_weekly_monthly_yearly():
    start = "2026-06-15"  # a Monday
    assert tasks.next_occurrences({"frequency": "daily", "interval": 3}, start, 3) == [
        date(2026, 6, 15), date(2026, 6, 18), date(2026, 6, 21)]
    assert tasks.next_occurrences({"frequency": "weekly"}, start, 3) == [
        date(2026, 6, 15), date(2026, 6, 22), date(2026, 6, 29)]
    # a Sunday-first week: Sunday 21st comes after Monday 15th of the SAME week only when asked for
    assert tasks.next_occurrences({"frequency": "weekly", "weekdays": ["sun", "mon", "fri"]}, start, 5) == [
        date(2026, 6, 15), date(2026, 6, 19), date(2026, 6, 21), date(2026, 6, 22), date(2026, 6, 26)]
    assert tasks.next_occurrences({"frequency": "weekly", "interval": 2, "weekdays": ["mon"]}, start, 3) == [
        date(2026, 6, 15), date(2026, 6, 29), date(2026, 7, 13)]
    assert tasks.next_occurrences({"frequency": "weekly", "weekdays": ["mon"]}, "2026-06-17", 2) == [
        date(2026, 6, 22), date(2026, 6, 29)]  # the first listed day on/after the start
    assert tasks.next_occurrences({"frequency": "monthly", "interval": 2}, start, 3) == [
        date(2026, 6, 15), date(2026, 8, 15), date(2026, 10, 15)]
    assert tasks.next_occurrences({"frequency": "yearly"}, start, 2) == [date(2026, 6, 15), date(2027, 6, 15)]


def test_month_ends_are_clamped_not_skipped_or_drifted():
    jan31 = tasks.next_occurrences({"frequency": "monthly"}, "2027-01-31", 4)
    assert jan31 == [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30)]
    leap = tasks.next_occurrences({"frequency": "monthly"}, "2028-01-31", 2)
    assert leap[1] == date(2028, 2, 29)
    assert tasks.next_occurrences({"frequency": "yearly"}, "2028-02-29", 3) == [
        date(2028, 2, 29), date(2029, 2, 28), date(2030, 2, 28)]
    assert tasks.next_occurrences({"frequency": "monthly"}, "2026-12-31", 2) == [date(2026, 12, 31), date(2027, 1, 31)]


def test_until_is_inclusive_count_counts_the_start_and_the_limits_hold():
    assert tasks.next_occurrences({"frequency": "daily", "until": "2026-06-17"}, "2026-06-15", 10) == [
        date(2026, 6, 15), date(2026, 6, 16), date(2026, 6, 17)]
    assert tasks.next_occurrences({"frequency": "daily", "count": 2}, "2026-06-15", 10) == [
        date(2026, 6, 15), date(2026, 6, 16)]
    assert tasks.next_occurrences({"frequency": "daily", "until": "2026-06-01"}, "2026-06-15", 3) == []
    assert tasks.next_occurrences({"frequency": "daily"}, "2026-06-15", 0) == []
    assert len(tasks.next_occurrences({"frequency": "daily"}, "2026-06-15", tasks.MAX_OCCURRENCES)) == 1000
    for bad in (-1, tasks.MAX_OCCURRENCES + 1, True, 1.5, "3"):
        with pytest.raises(ValueError):
            tasks.next_occurrences({"frequency": "daily"}, "2026-06-15", bad)
    with refuses("bad_date"):
        tasks.next_occurrences({"frequency": "daily"}, "2026-13-01", 1)
    with refuses("bad_recurrence"):
        tasks.next_occurrences({"frequency": "never"}, "2026-06-15", 1)
    assert tasks.next_occurrences({"frequency": "daily"}, date(2026, 6, 15), 1) == [date(2026, 6, 15)]


def test_the_end_of_the_calendar_gives_fewer_dates_instead_of_an_error():
    found = tasks.next_occurrences({"frequency": "yearly"}, "9998-03-01", 5)
    assert found == [date(9998, 3, 1), date(9999, 3, 1)]
    assert tasks.next_occurrences({"frequency": "daily"}, "9999-12-30", 5) == [date(9999, 12, 30), date(9999, 12, 31)]


def test_occurrences_are_increasing_and_never_before_the_start_for_random_rules():
    rng = random.Random(7)
    weekdays = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]
    for _ in range(200):
        frequency = rng.choice(["daily", "weekly", "monthly", "yearly"])
        rule: dict[str, object] = {"frequency": frequency, "interval": rng.randint(1, 5)}
        if frequency == "weekly" and rng.random() < 0.7:
            rule["weekdays"] = rng.sample(weekdays, rng.randint(1, 4))
        start = date(2024, 1, 1).toordinal() + rng.randint(0, 1500)
        first = date.fromordinal(start)
        found = tasks.next_occurrences(rule, first, 12)
        assert len(found) == 12
        assert found == sorted(set(found)) and found[0] >= first
        if frequency != "weekly" or "weekdays" not in rule:
            assert found[0] == first


def test_a_rule_is_stored_canonically_read_back_and_never_spawns_tasks(session):
    rule = {"frequency": "weekly", "weekdays": ["thu", "mon"], "count": 4}
    task_id = task(session, recurrence=rule, current_due="2026-06-15")
    stored = session.conn.execute("SELECT recurrence_json FROM task WHERE id = ?", (task_id,)).fetchone()[0]
    assert json.loads(stored) == {"frequency": "weekly", "interval": 1, "weekdays": ["mon", "thu"], "count": 4}
    assert tasks.get_task(session.conn, task_id).recurrence == json.loads(stored)
    before = count(session.conn, "task")
    tasks.set_state(session, task_id, "completed")  # completing an occurrence creates nothing by itself
    tasks.archive_task(session, task_id)
    assert count(session.conn, "task") == before


def test_recurrence_can_be_changed_cleared_and_a_bad_rule_changes_nothing(session):
    task_id = task(session, recurrence={"frequency": "daily"})
    result = tasks.update_task(session, task_id, {"recurrence": {"frequency": "monthly"}})
    assert "recurrence_json" in result.changed
    assert tasks.update_task(session, task_id, {"recurrence": '{"interval":1,"frequency":"monthly"}'}).changed == {}
    before = db_fingerprint(session.conn)
    with refuses("bad_recurrence"):
        tasks.update_task(session, task_id, {"recurrence": {"frequency": "monthly", "count": 0}, "notes": "x"})
    assert db_fingerprint(session.conn) == before
    tasks.update_task(session, task_id, {"recurrence": None})
    assert tasks.get_task(session.conn, task_id).recurrence is None
    assert session.conn.execute("SELECT recurrence_json FROM task WHERE id = ?", (task_id,)).fetchone()[0] is None
    with refuses("bad_recurrence"):
        task(session, recurrence={"frequency": unique("x")})


def test_a_duplicate_keeps_the_rule(session):
    source = task(session, recurrence={"frequency": "yearly", "count": 2})
    copy = tasks.duplicate_task(session, source)
    assert tasks.get_task(session.conn, copy).recurrence == tasks.get_task(session.conn, source).recurrence
