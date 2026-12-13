"""Tests of manager_ist/today.py: the "tasks for today" list and the once-a-day rule (no Qt)."""

from datetime import date, timedelta

import pytest

from manager_ist import logic, today
from manager_ist.logic import TaskRow
from manager_ist.workspace import DEFAULT_PREFS, open_workspace

TODAY = date(2026, 6, 15)
RULES = ["overdue", "priority", "overdue_days", "days_left"]


def day(offset: int | None) -> str | None:
    return None if offset is None else (TODAY + timedelta(days=offset)).isoformat()


def row(id: int, due: int | None = None, kind: str = "in_progress", step: int | None = None, **fields) -> TaskRow:
    """A derived task whose due date (and the due date of its next open step) are `due`/`step` days from TODAY."""
    fields.setdefault("title", f"משימה {id}")
    return TaskRow(id=id, status_kind=kind, current_due=day(due), next_step_due=day(step), **fields).derive(TODAY)


def ids(rows) -> list[int]:
    return [r.id for r in rows]


def shown(rows, **kwargs) -> tuple[list[int], list[int]]:
    due, fillers = today.today_tasks(rows, TODAY, kwargs.pop("participants", {}), **kwargs)
    return ids(due), ids(fillers)


# ------------------------------------------------------------------------------------------ which tasks are due


def test_a_task_due_today_or_earlier_is_due_and_a_later_one_is_not():
    rows = [row(1, due=0), row(2, due=-1), row(3, due=-400), row(4, due=1), row(5, due=None)]
    assert [today.is_due(r, TODAY) for r in rows] == [True, True, True, False, False]


def test_a_step_due_today_or_earlier_makes_its_task_due():
    rows = [row(1, due=20, step=0), row(2, due=None, step=-3), row(3, due=20, step=1), row(4, due=-1, step=9),
            row(5, due=None, step=None)]  # fmt: skip
    assert [today.is_due(r, TODAY) for r in rows] == [True, True, False, True, False]


def test_an_odd_date_does_not_make_a_task_due():
    odd = TaskRow(id=1, title="x", current_due="not a date", next_step_due="")
    assert not today.is_due(odd, TODAY)


def test_every_due_task_is_listed_even_when_there_are_more_than_five():
    rows = [row(i, due=-i) for i in range(1, 9)] + [row(20, due=3)]
    due, fillers = shown(rows)
    assert sorted(due) == list(range(1, 9)) and fillers == []


def test_exactly_five_due_tasks_need_no_filler():
    rows = [row(i, due=-i) for i in range(1, 6)] + [row(20, due=1), row(21, due=2)]
    due, fillers = shown(rows)
    assert len(due) == 5 and fillers == []


def test_fewer_than_five_due_are_filled_up_to_five_by_urgency():
    rows = [row(1, due=0), row(2, due=-2), row(3, due=9), row(4, due=2), row(5, due=30), row(6, due=None),
            row(7, due=5), row(8, due=1)]  # fmt: skip
    due, fillers = shown(rows, rules=["days_left"])
    assert due == [2, 1]  # most overdue first, then today
    assert fillers == [8, 4, 7]  # the nearest dates: tomorrow, in 2 days, in 5 days
    assert len(due) + len(fillers) == 5


def test_fillers_follow_the_urgency_order_not_the_task_number():
    rows = [
        row(1, due=10, priority_rank=3), row(2, due=10, priority_rank=1), row(3, due=3, priority_rank=2),
        row(4, due=None, priority_rank=1), row(5, due=0),
    ]  # fmt: skip
    due, fillers = shown(rows, rules=["priority", "days_left"])
    assert due == [5]
    assert fillers == [2, 4, 3, 1]  # by priority, then the nearest date (no date last)


def test_with_nobody_due_the_five_most_urgent_are_shown_as_fillers():
    rows = [row(i, due=i) for i in range(1, 10)]
    due, fillers = shown(rows, rules=["days_left"])
    assert due == [] and fillers == [1, 2, 3, 4, 5]


def test_with_fewer_open_tasks_than_the_minimum_all_of_them_are_shown():
    rows = [row(1, due=0), row(2, due=5), row(3, kind="done", due=-1)]
    assert shown(rows) == ([1], [2])
    assert shown([]) == ([], [])
    assert shown([row(1, kind="done"), row(2, kind="cancelled", due=-9)]) == ([], [])


def test_the_minimum_can_be_changed():
    rows = [row(1, due=0), row(2, due=1), row(3, due=2), row(4, due=3)]
    assert shown(rows, minimum=3) == ([1], [2, 3])
    assert shown(rows, minimum=1) == ([1], [])
    assert shown(rows, minimum=0) == ([1], [])
    assert today.MINIMUM == 5


def test_closed_and_archived_tasks_are_never_shown():
    rows = [row(1, kind="done", due=-5), row(2, kind="cancelled", due=0), row(3, due=-1, archived=True),
            row(4, due=-1), row(5, due=3, archived=True)]  # fmt: skip
    assert shown(rows) == ([4], [])


def test_a_task_is_due_by_its_step_even_when_its_own_date_is_far_or_missing():
    rows = [row(1, due=40, step=0), row(2, due=None, step=-2), row(3, due=40, step=2), row(4, due=-1)]
    due, fillers = shown(rows, rules=["days_left"])
    assert sorted(due) == [1, 2, 4]
    assert fillers == [3]  # its step is only due in two days: a filler


def test_the_due_tasks_come_first_in_urgency_order_then_the_fillers():
    rows = [row(i, due=-1, priority_rank=r) for i, r in [(1, 3), (2, 1), (3, 2)]] + [row(4, due=9), row(5, due=8)]
    due, fillers = shown(rows, rules=["priority"])
    assert (due, fillers) == ([2, 3, 1], [4, 5])  # the fillers tie on priority: by task number
    both = today.today_tasks(rows, TODAY, {}, rules=["priority"])
    assert [r.id for r in [*both[0], *both[1]]] == [2, 3, 1, 4, 5]


def test_the_rules_default_to_the_default_urgency_and_an_empty_list_means_task_number_order():
    rows = [row(1, due=-1, priority_rank=3), row(2, due=-1, priority_rank=1)]
    assert shown(rows) == (ids(logic.urgent_tasks(rows, logic.DEFAULT_URGENCY)), [])
    assert shown(rows, rules=[]) == ([1, 2], [])


def test_the_order_is_the_one_of_logic_urgent_tasks(monkeypatch):
    """The window never re-implements the ordering: when logic.urgent_tasks changes, the window follows."""
    rows = [row(1, due=-1), row(2, due=-1), row(3, due=5), row(4, due=6)]
    calls = []

    def reversed_order(rows, rules, limit=0):
        calls.append((rules, limit))
        return sorted(rows, key=lambda r: -r.id)[:limit]

    monkeypatch.setattr(logic, "urgent_tasks", reversed_order)
    assert shown(rows, rules=["days_left"]) == ([2, 1], [4, 3])
    assert calls == [(["days_left"], 4)]  # asked for every candidate once


def test_the_rows_are_not_changed_or_copied():
    rows = [row(1, due=-1), row(2, due=4)]
    before = [(r.id, r.current_due, r.days_left, r.deadline) for r in rows]
    due, fillers = today.today_tasks(rows, TODAY, {})
    assert due[0] is rows[0] and fillers[0] is rows[1]
    assert [(r.id, r.current_due, r.days_left, r.deadline) for r in rows] == before


# ------------------------------------------------------------------------------------------ "me"


def test_with_me_only_the_tasks_where_that_person_is_responsible_or_a_participant_are_shown():
    rows = [row(1, due=-1, responsible_id=7), row(2, due=-1, responsible_id=8), row(3, due=-1),
            row(4, due=-1, responsible_id=8), row(5, due=9, responsible_id=8)]  # fmt: skip
    participants = {2: [7, 9], 3: [7], 4: [9], 5: [7]}
    due, fillers = shown(rows, participants=participants, me_id=7)
    assert sorted(due) == [1, 2, 3] and fillers == [5]  # 4 is not mine; 5 is mine through a participant
    assert shown(rows, participants=participants, me_id=9) == ([2, 4], [])
    assert shown(rows, participants=participants, me_id=99) == ([], [])


def test_without_me_everybody_is_shown():
    rows = [row(1, due=-1, responsible_id=7), row(2, due=-1, responsible_id=8), row(3, due=-1)]
    assert shown(rows, participants={3: [7]}) == ([1, 2, 3], [])
    assert shown(rows, participants={}, me_id=None) == ([1, 2, 3], [])


def test_the_fillers_are_also_only_mine():
    rows = [row(1, due=0, responsible_id=7), row(2, due=3, responsible_id=8), row(3, due=4, responsible_id=7)]
    assert shown(rows, me_id=7, rules=["days_left"]) == ([1], [3])


def test_a_closed_task_of_mine_is_not_shown():
    rows = [row(1, kind="done", due=-1, responsible_id=7), row(2, due=-1, responsible_id=7)]
    assert shown(rows, me_id=7) == ([2], [])


# ------------------------------------------------------------------------------------------ with the repository


@pytest.fixture
def repo(ws):
    return ws.repo


def test_recurring_tasks_whose_cycle_was_not_advanced_are_listed_as_due(repo):
    status = repo.add_item("status", "מחזורי", kind="in_progress", recurring=True)
    missed = repo.save_task(
        {"title": "דוח שבועי", "status_id": status, "current_due": day(-10), "recurrence_every": 1,
         "recurrence_unit": "week"}, [], [])  # fmt: skip
    advanced = repo.save_task(
        {"title": "דוח חודשי", "status_id": status, "current_due": day(-10), "recurrence_every": 1,
         "recurrence_unit": "month"}, [], [])  # fmt: skip
    for _ in range(2):
        repo.advance_cycle(advanced)  # now 2026-07-05: two cycles, and the next one is in the future
    far = repo.save_task({"title": "בעתיד", "current_due": day(60)}, [], [])
    due, fillers = today.today_tasks(repo.all_tasks(TODAY), TODAY, repo.task_participants(), rules=RULES)
    assert ids(due) == [missed] and ids(fillers) == [advanced, far]


def test_a_step_due_today_brings_its_task_and_a_done_step_does_not(repo):
    open_step = repo.save_task({"title": "א", "current_due": day(50)}, [], [{"title": "ש", "due_date": day(0)}])
    done_step = repo.save_task(
        {"title": "ב", "current_due": day(50)}, [],
        [{"title": "ש", "due_date": day(-1), "done": True, "done_date": day(-1)}, {"title": "ש2", "due_date": day(5)}],
    )  # fmt: skip
    due, fillers = today.today_tasks(repo.all_tasks(TODAY), TODAY, repo.task_participants(), rules=RULES)
    assert ids(due) == [open_step] and ids(fillers) == [done_step]
    step = repo.get_task(open_step)["steps"][0]
    repo.set_step_done(step["id"], True)  # done: it no longer brings the task
    due, fillers = today.today_tasks(repo.all_tasks(TODAY), TODAY, repo.task_participants(), rules=RULES)
    assert due == [] and sorted(ids(fillers)) == sorted([open_step, done_step])


def test_the_participants_of_the_repository_decide_who_is_involved(repo):
    me, other = repo.add_person("אני"), repo.add_person("אחר")
    mine = repo.save_task({"title": "שלי", "responsible_id": me, "current_due": day(-1)}, [], [])
    shared = repo.save_task({"title": "משותפת", "responsible_id": other, "current_due": day(0)}, [me], [])
    theirs = repo.save_task({"title": "שלו", "responsible_id": other, "current_due": day(-3)}, [], [])
    rows, participants = repo.all_tasks(TODAY), repo.task_participants()
    assert sorted(ids(today.today_tasks(rows, TODAY, participants, me_id=me)[0])) == sorted([mine, shared])
    assert sorted(ids(today.today_tasks(rows, TODAY, participants, me_id=other)[0])) == sorted([shared, theirs])
    assert ids(today.today_tasks(rows, TODAY, participants)[0]) == ids(
        logic.urgent_tasks(rows, repo.urgency_rules(), limit=3)
    )


# ------------------------------------------------------------------------------------------ once a day


@pytest.mark.parametrize(
    ("last", "enabled", "expected"),
    [
        (None, True, True),  # never shown
        ("", True, True),
        ("2026-06-14", True, True),  # yesterday
        ("2026-06-15", True, False),  # today: once a day
        ("2026-06-15T09:30:00", True, False),
        ("2026-06-16", True, True),  # the clock was set back: it is a new day as far as we can tell
        ("garbage", True, True),
        (None, False, False),  # switched off
        ("2026-06-14", False, False),
        ("2026-06-15", False, False),
    ],
)
def test_the_window_opens_once_a_day_unless_it_is_switched_off(last, enabled, expected):
    assert today.should_show(last, TODAY, enabled) is expected


def test_the_window_opens_again_the_next_day():
    assert not today.should_show(TODAY.isoformat(), TODAY, True)
    assert today.should_show(TODAY.isoformat(), TODAY + timedelta(days=1), True)


# ------------------------------------------------------------------------------------------ the preferences


def test_the_preference_keys_are_the_ones_the_workspace_keeps():
    for key in (today.PREF_ENABLED, today.PREF_LAST_SHOWN, today.PREF_ME):
        assert key in DEFAULT_PREFS
    assert (DEFAULT_PREFS[today.PREF_ENABLED], DEFAULT_PREFS[today.PREF_LAST_SHOWN]) == (True, "")
    assert DEFAULT_PREFS[today.PREF_ME] is None


def test_a_new_workspace_shows_the_window_for_everybody(ws):
    assert today.me_id(ws.prefs) is None
    assert today.should_show_now(ws.prefs, TODAY)


def test_me_and_the_day_of_the_last_showing_are_kept_with_the_workspace(ws):
    me = ws.repo.add_person("דנה")
    ws.prefs[today.PREF_ME] = me
    ws.prefs[today.PREF_LAST_SHOWN] = TODAY.isoformat()
    ws.save_prefs()
    ws.close()
    reopened = open_workspace(str(ws.folder))
    try:
        assert today.me_id(reopened.prefs) == me
        assert not today.should_show_now(reopened.prefs, TODAY)
        assert today.should_show_now(reopened.prefs, TODAY + timedelta(days=1))
        reopened.prefs[today.PREF_ENABLED] = False
        reopened.save_prefs()
    finally:
        reopened.close()
    again = open_workspace(str(ws.folder))
    try:
        assert again.prefs[today.PREF_ENABLED] is False
        assert not today.should_show_now(again.prefs, TODAY + timedelta(days=1))
    finally:
        again.close()


def test_should_show_now_works_on_a_bare_dictionary():
    assert today.should_show_now({}, TODAY)
    assert today.should_show_now({today.PREF_LAST_SHOWN: "2026-06-14"}, TODAY)
    assert not today.should_show_now({today.PREF_LAST_SHOWN: "2026-06-15"}, TODAY)
    assert not today.should_show_now({today.PREF_ENABLED: False}, TODAY)
    assert today.me_id({}) is None and today.me_id({today.PREF_ME: 4}) == 4
