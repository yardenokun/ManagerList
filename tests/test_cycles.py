"""Tests of manager_ist/cycles.py (the dates and the wording of a recurring task) and of the repository rules
that use it: saving a recurring task, "למחזור הבא" (Repo.advance_cycle), the recurring flag of a status."""

import sqlite3
from datetime import date, timedelta

import pytest

from manager_ist import cycles, logic
from manager_ist import repo as repo_module
from manager_ist.repo import UserError
from manager_ist.workspace import open_workspace

D = date.fromisoformat
TODAY = date(2026, 6, 15)


# ------------------------------------------------------------------------------------------ the pure functions


@pytest.mark.parametrize(
    ("every", "unit", "text"),
    [
        (1, "day", "כל יום"),
        (3, "day", "כל 3 ימים"),
        (1, "week", "כל שבוע"),
        (2, "week", "כל 2 שבועות"),
        (1, "month", "כל חודש"),
        (2, "month", "כל 2 חודשים"),
        (12, "month", "כל 12 חודשים"),
        (3650, "day", "כל 3650 ימים"),
    ],
)
def test_recurrence_text_is_singular_for_one_and_counted_for_more(every, unit, text):
    assert cycles.recurrence_text(every, unit) == text


@pytest.mark.parametrize(("every", "unit"), [(None, None), (None, "day"), (2, None), (0, "day"), (2, "year")])
def test_recurrence_text_is_empty_without_a_cycle(every, unit):
    assert cycles.recurrence_text(every, unit) == ""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("כל יום", (1, "day")),
        ("כל שבוע", (1, "week")),
        ("כל חודש", (1, "month")),
        ("כל 3 ימים", (3, "day")),
        ("כל 2 שבועות", (2, "week")),
        ("כל 2 חודשים", (2, "month")),
        ("כל 12 חודשים", (12, "month")),
        ("כל 3650 ימים", (3650, "day")),
        ("כל יומיים", (2, "day")),
        ("כל שבועיים", (2, "week")),
        ("כל חודשיים", (2, "month")),
        ("כל 1 חודש", (1, "month")),
        ("כל 3 חודש", (3, "month")),  # the singular after a number is understood
        ("2 חודשים", (2, "month")),  # the word "כל" is optional
        ("חודש", (1, "month")),
        ("  כל   2   שבועות ", (2, "week")),
        ("\u200fכל 2 חודשים\u200f", (2, "month")),  # direction marks that Excel keeps
    ],
)
def test_parse_text_reads_what_recurrence_text_writes(text, expected):
    assert cycles.parse_text(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "כל", "כל 0 ימים", "כל 3651 ימים", "כל -1 ימים", "כל 2.5 ימים", "כל 2 שנים", "כל חודשים", "ימים", "כל יומיים 2",
     "כל 2", "2", "every 2 days", "כל 2 חודשים ועוד", "כל ٣ ימים", "כל " + "9" * 5000 + " ימים", "9" * 7 + " ימים"],  # fmt: skip
)
def test_parse_text_refuses_what_is_not_a_cycle(text):
    assert cycles.parse_text(text) is None


@pytest.mark.parametrize("unit", cycles.UNITS)
@pytest.mark.parametrize("every", [1, 2, 3, 7, 30, 3650])
def test_what_recurrence_text_writes_parse_text_reads_back(every, unit):
    assert cycles.parse_text(cycles.recurrence_text(every, unit)) == (every, unit)


def test_every_unit_has_a_label_and_a_singular():
    assert set(cycles.UNIT_LABELS) == set(cycles.UNITS) == {"day", "week", "month"}
    assert [cycles.recurrence_text(1, unit) for unit in cycles.UNITS] == ["כל יום", "כל שבוע", "כל חודש"]


@pytest.mark.parametrize(
    ("day", "every", "unit", "expected"),
    [
        ("2026-06-15", 1, "day", "2026-06-16"),
        ("2026-06-30", 1, "day", "2026-07-01"),
        ("2026-12-31", 1, "day", "2027-01-01"),
        ("2028-02-28", 1, "day", "2028-02-29"),  # a leap year
        ("2026-02-28", 1, "day", "2026-03-01"),
        ("2026-06-15", 3, "day", "2026-06-18"),
        ("2026-06-15", 3650, "day", "2036-06-12"),
        ("2026-06-15", 1, "week", "2026-06-22"),
        ("2026-12-28", 2, "week", "2027-01-11"),
        ("2026-06-15", 1, "month", "2026-07-15"),
        ("2026-12-15", 1, "month", "2027-01-15"),  # over the end of the year
        ("2026-11-15", 3, "month", "2027-02-15"),
        ("2026-06-15", 12, "month", "2027-06-15"),
        ("2026-06-15", 25, "month", "2028-07-15"),
        ("2026-01-31", 1, "month", "2026-02-28"),  # cut back to the end of a shorter month
        ("2028-01-31", 1, "month", "2028-02-29"),  # ... which is the 29th in a leap year
        ("2026-03-31", 1, "month", "2026-04-30"),
        ("2026-05-31", 1, "month", "2026-06-30"),
        ("2026-01-30", 1, "month", "2026-02-28"),
        ("2026-01-29", 1, "month", "2026-02-28"),
        ("2028-02-29", 12, "month", "2029-02-28"),  # the leap day a year later
        ("2028-02-29", 48, "month", "2032-02-29"),  # ... and four years later
        ("2026-08-31", 6, "month", "2027-02-28"),
        ("2026-10-31", 4, "month", "2027-02-28"),
        ("2026-12-31", 2, "month", "2027-02-28"),
    ],
)
def test_next_due(day, every, unit, expected):
    assert cycles.next_due(D(day), every, unit) == D(expected)


def test_a_month_series_keeps_its_day_when_it_is_told_which_day_it_falls_on():
    jan31 = D("2026-01-31")
    feb = cycles.next_due(jan31, 1, "month", cycles.series_day_of(jan31, jan31))
    assert feb == D("2026-02-28")
    mar = cycles.next_due(feb, 1, "month", cycles.series_day_of(jan31, feb))
    assert mar == D("2026-03-31")  # not the 28th: the series is on the 31st
    apr = cycles.next_due(mar, 1, "month", cycles.series_day_of(jan31, mar))
    assert apr == D("2026-04-30")
    may = cycles.next_due(apr, 1, "month", cycles.series_day_of(jan31, apr))
    assert may == D("2026-05-31")


def test_without_the_series_day_a_month_series_slides_to_the_end_of_the_short_month():
    feb = cycles.next_due(D("2026-01-31"), 1, "month")
    assert cycles.next_due(feb, 1, "month") == D("2026-03-28")  # what series_day is for


def test_a_whole_year_of_months_from_the_31st():
    first, day, seen = D("2026-01-31"), D("2026-01-31"), []
    for _ in range(12):
        day = cycles.next_due(day, 1, "month", cycles.series_day_of(first, day))
        seen.append(day.isoformat())
    assert seen == [
        "2026-02-28", "2026-03-31", "2026-04-30", "2026-05-31", "2026-06-30", "2026-07-31",
        "2026-08-31", "2026-09-30", "2026-10-31", "2026-11-30", "2026-12-31", "2027-01-31",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("first", "current", "expected"),
    [
        ("2026-01-31", "2026-01-31", 31),
        ("2026-01-31", "2026-02-28", 31),  # the end of a short month stands for the 31st
        ("2026-01-31", "2028-02-29", 31),
        ("2026-01-31", "2026-04-30", 31),
        ("2026-01-30", "2026-02-28", 30),
        ("2026-01-31", "2026-02-15", 15),  # the user moved the series to the 15th: it follows
        ("2026-01-31", "2026-03-30", 30),  # not the end of the month and not the 31st: moved
        ("2026-01-15", "2026-02-15", 15),
        ("2026-01-15", "2026-02-20", 20),
        ("2026-01-31", "2026-02-27", 27),  # earlier than the end of a short month: moved
        (None, "2026-02-28", 28),  # no first date: the day itself
    ],
)
def test_series_day_follows_the_first_date_unless_the_user_moved_the_series(first, current, expected):
    assert cycles.series_day_of(D(first) if first else None, D(current)) == expected


def test_an_unknown_unit_is_refused():
    with pytest.raises(ValueError):
        cycles.next_due(TODAY, 1, "year")


def test_the_end_of_the_calendar_is_refused_not_wrapped():
    with pytest.raises(OverflowError):
        cycles.next_due(D("9999-12-31"), 1, "day")
    with pytest.raises(OverflowError):
        cycles.next_due(D("9999-12-28"), 1, "week")
    with pytest.raises(ValueError):
        cycles.next_due(D("9999-12-31"), 1, "month")


# ------------------------------------------------------------------------------------------ the database


@pytest.fixture
def repo(ws):
    return ws.repo


def recurring_status(repo, name=None) -> int:
    """The seeded "מחזורי" status, or (with a name) a new open status with the flag on."""
    if name is None:
        return next(s["id"] for s in repo.list_items("status") if s["recurring"])
    return repo.add_item("status", name, kind="in_progress", recurring=True)


def new_task(repo, title="משימה", steps=(), **fields) -> int:
    return repo.save_task({"title": title, **fields}, [], list(steps))


def errors(call, *args, **kwargs) -> str:
    with pytest.raises(UserError) as error:
        call(*args, **kwargs)
    return str(error.value)


def test_the_database_accepts_exactly_the_units_and_bounds_of_cycles(repo):
    task = new_task(repo)
    sql = "UPDATE task SET recurrence_every = ?, recurrence_unit = ? WHERE id = ?"
    for unit in cycles.UNITS:
        with repo.conn:
            repo.conn.execute(sql, (cycles.MAX_EVERY, unit, task))
    for bad in [(0, "day"), (cycles.MAX_EVERY + 1, "day"), (1, "year")]:
        with pytest.raises(sqlite3.IntegrityError), repo.conn:
            repo.conn.execute(sql, (*bad, task))


def test_a_recurring_task_needs_its_cycle(repo):
    status = recurring_status(repo)
    cycle = errors(new_task, repo, "x", status_id=status)
    assert 'כל כמה זמן' in cycle and "3650" in cycle
    for every, unit in [(None, "week"), (2, None), (0, "week"), (3651, "day"), (-1, "day"), (2, "year"), (2, ""),
                        (1.5, "day"), ("2", "day"), (True, "day")]:  # fmt: skip
        assert errors(new_task, repo, "x", status_id=status, recurrence_every=every, recurrence_unit=unit) == cycle
    assert repo.all_tasks(TODAY) == []  # nothing was saved


@pytest.mark.parametrize(("every", "unit"), [(1, "day"), (2, "week"), (3, "month"), (3650, "day"), (1, "month")])
def test_a_recurring_task_keeps_its_cycle(repo, every, unit):
    tid = new_task(repo, status_id=recurring_status(repo), recurrence_every=every, recurrence_unit=unit)
    task = repo.get_task(tid)
    assert (task["recurrence_every"], task["recurrence_unit"]) == (every, unit)


def test_any_other_status_clears_the_cycle(repo):
    recurring = recurring_status(repo)
    other = next(s["id"] for s in repo.list_items("status") if s["kind"] == "in_progress" and s["id"] != recurring)
    tid = new_task(repo, "x", status_id=recurring, recurrence_every=2, recurrence_unit="month")
    task = repo.get_task(tid)
    repo.save_task({**task, "status_id": other}, [], [])  # the cycle is still in the data, and is dropped
    assert (repo.get_task(tid)["recurrence_every"], repo.get_task(tid)["recurrence_unit"]) == (None, None)
    once = new_task(repo, "y", status_id=other, recurrence_every=2, recurrence_unit="month")  # given for no reason
    assert (repo.get_task(once)["recurrence_every"], repo.get_task(once)["recurrence_unit"]) == (None, None)


def test_the_unit_and_the_number_can_change_on_edit(repo):
    status = recurring_status(repo)
    tid = new_task(repo, "x", status_id=status, current_due="2026-06-15", recurrence_every=2, recurrence_unit="month")
    for every, unit in [(1, "week"), (10, "day"), (1, "month")]:
        repo.save_task({**repo.get_task(tid), "recurrence_every": every, "recurrence_unit": unit}, [], [])
        assert (repo.get_task(tid)["recurrence_every"], repo.get_task(tid)["recurrence_unit"]) == (every, unit)
        assert repo.all_tasks(TODAY)[0].recurrence_text == cycles.recurrence_text(every, unit)


def test_saving_a_recurring_task_without_a_cycle_does_not_change_the_stored_one(repo):
    status = recurring_status(repo)
    tid = new_task(repo, "x", status_id=status, recurrence_every=2, recurrence_unit="week")
    errors(repo.save_task, {"id": tid, "title": "x", "status_id": status}, [], [])
    assert repo.get_task(tid)["recurrence_every"] == 2


def test_all_tasks_say_whether_a_task_is_recurring_and_how_often(repo):
    recurring = recurring_status(repo)
    plain = new_task(repo, "רגילה")
    monthly = new_task(repo, "חודשית", status_id=recurring, recurrence_every=2, recurrence_unit="month")
    weekly = new_task(repo, "שבועית", status_id=recurring, recurrence_every=1, recurrence_unit="week")
    daily = new_task(repo, "יומית", status_id=recurring, recurrence_every=3, recurrence_unit="day")
    rows = {r.id: r for r in repo.all_tasks(TODAY)}
    assert [(rows[i].recurring, rows[i].recurrence_text) for i in (plain, monthly, weekly, daily)] == [
        (False, ""), (True, "כל 2 חודשים"), (True, "כל שבוע"), (True, "כל 3 ימים"),
    ]  # fmt: skip
    assert all(type(r.recurring) is bool for r in rows.values())
    assert (rows[monthly].recurrence_every, rows[monthly].recurrence_unit) == (2, "month")


def test_a_task_that_left_the_recurring_status_shows_no_cycle_even_if_the_values_remain(repo):
    status = recurring_status(repo)
    tid = new_task(repo, "x", status_id=status, recurrence_every=2, recurrence_unit="month")
    repo.update_item("status", status, recurring=False)
    row = repo.all_tasks(TODAY)[0]
    assert (row.recurring, row.recurrence_text, row.recurrence_every, row.recurrence_unit) == (False, "", None, None)
    assert errors(repo.advance_cycle, tid) == "המשימה אינה מחזורית"


def test_the_recurring_flag_of_a_status(repo):
    status = recurring_status(repo, "כל כמה")
    assert next(s for s in repo.list_items("status") if s["id"] == status)["recurring"] == 1
    assert [s["name"] for s in repo.list_items("status") if s["recurring"]] == ["מחזורי", "כל כמה"]  # the others are not
    repo.update_item("status", status, recurring=False, name="אחר")
    assert next(s for s in repo.list_items("status") if s["id"] == status)["recurring"] == 0
    repo.update_item("status", status, recurring=True)
    assert next(s for s in repo.list_items("status") if s["id"] == status)["recurring"] == 1
    repo.update_item("status", status, name="שם חדש")  # a rename keeps the flag
    assert next(s for s in repo.list_items("status") if s["id"] == status)["recurring"] == 1


def test_a_recurring_status_must_be_open(repo):
    for kind in ("done", "cancelled"):
        assert "חייב להיות פתוח" in errors(repo.add_item, "status", "מחזורי סגור", kind=kind, recurring=True)
    status = recurring_status(repo)
    assert "חייב להיות פתוח" in errors(repo.update_item, "status", status, kind="done")
    plain = repo.add_item("status", "רגיל", kind="in_progress")
    assert "חייב להיות פתוח" in errors(repo.update_item, "status", plain, recurring=True, kind="cancelled")
    repo.update_item("status", plain, kind="done")
    assert "חייב להיות פתוח" in errors(repo.update_item, "status", plain, recurring=True)
    assert [s["name"] for s in repo.list_items("status") if s["recurring"]] == ["מחזורי"]
    assert errors(repo.update_item, "status", 999, recurring=True) == "הפריט לא נמצא"
    with pytest.raises(ValueError):
        repo.add_item("project", "פרויקט", recurring=True)  # only a status has the flag


# ------------------------------------------------------------------------------------------ "למחזור הבא"


def recurring_task(repo, due="2026-06-15", every=1, unit="month", **fields) -> int:
    return new_task(
        repo, "מחזורית", status_id=recurring_status(repo, f"מחזורי {len(repo.list_items('status'))}"),
        current_due=due, recurrence_every=every, recurrence_unit=unit, **fields,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("due", "every", "unit", "expected"),
    [
        ("2026-06-15", 1, "day", "2026-06-16"),
        ("2026-06-15", 2, "week", "2026-06-29"),
        ("2026-06-15", 1, "month", "2026-07-15"),
        ("2026-06-15", 6, "month", "2026-12-15"),
        ("2026-12-20", 1, "month", "2027-01-20"),
        ("2028-01-31", 1, "month", "2028-02-29"),
    ],
)
def test_advance_cycle_moves_the_due_date_by_one_cycle(repo, due, every, unit, expected):
    tid = recurring_task(repo, due, every, unit)
    assert repo.advance_cycle(tid) == expected
    assert repo.get_task(tid)["current_due"] == expected


def test_the_preview_says_what_advancing_would_do_and_changes_nothing(repo):
    tid = recurring_task(repo, "2026-01-31", 1, "month")
    assert repo.cycle_preview(tid) == ("2026-01-31", "2026-02-28")
    assert repo.get_task(tid)["current_due"] == "2026-01-31"
    assert repo.advance_cycle(tid) == "2026-02-28"
    assert repo.cycle_preview(tid) == ("2026-02-28", "2026-03-31")  # the series keeps its day
    assert errors(repo.cycle_preview, 999) == "המשימה לא נמצאה"
    plain = new_task(repo, current_due="2026-06-15")
    assert errors(repo.cycle_preview, plain) == "המשימה אינה מחזורית"


def test_the_cycle_is_counted_from_the_due_date_not_from_today(repo):
    tid = recurring_task(repo, "2026-01-10", 1, "month")  # five months before TODAY: missed
    assert repo.all_tasks(TODAY)[0].deadline == logic.DEADLINE_OVERDUE
    assert repo.advance_cycle(tid) == "2026-02-10"  # one cycle, still in the past: the user presses again
    assert repo.all_tasks(TODAY)[0].deadline == logic.DEADLINE_OVERDUE
    assert repo.advance_cycle(tid) == "2026-03-10"


def test_a_cycle_that_was_not_advanced_stays_overdue_and_open(repo):
    """Nothing advances a cycle by itself: reading the tasks on a later day never changes the due date."""
    tid = recurring_task(repo, "2026-06-15", 1, "week")
    for later in (TODAY, TODAY + timedelta(days=1), TODAY + timedelta(days=400)):
        (row,) = repo.all_tasks(later)
        assert (row.current_due, row.is_open, row.recurring) == ("2026-06-15", True, True)
    (row,) = repo.all_tasks(TODAY + timedelta(days=3))
    assert (row.deadline, row.days_left, row.deadline_label) == (logic.DEADLINE_OVERDUE, -3, "באיחור של 3 ימים")
    assert logic.summarize([row]).overdue == 1
    assert [r.id for r in logic.urgent_tasks([row], logic.DEFAULT_URGENCY)] == [tid]  # it is urgent, like any other


def test_the_original_due_date_stays_the_first_one_ever(repo):
    tid = recurring_task(repo, "2026-01-31", 1, "month")
    for _ in range(3):
        repo.advance_cycle(tid)
    task = repo.get_task(tid)
    assert (task["original_due"], task["current_due"]) == ("2026-01-31", "2026-04-30")


def test_a_month_series_started_on_the_31st_comes_back_to_the_31st(repo):
    tid = recurring_task(repo, "2026-01-31", 1, "month")
    assert [repo.advance_cycle(tid) for _ in range(4)] == ["2026-02-28", "2026-03-31", "2026-04-30", "2026-05-31"]


def test_a_series_the_user_moved_to_another_day_follows_that_day(repo):
    tid = recurring_task(repo, "2026-01-31", 1, "month")
    repo.advance_cycle(tid)  # 28 Feb
    repo.save_task({**repo.get_task(tid), "current_due": "2026-03-15"}, [], [])  # the user moves it to the 15th
    assert repo.advance_cycle(tid) == "2026-04-15"
    assert repo.get_task(tid)["original_due"] == "2026-01-31"


def test_advance_cycle_changes_nothing_else(repo, monkeypatch):
    person = repo.add_person("דנה")
    tid = recurring_task(
        repo, "2026-06-15", 1, "week", responsible_id=person, description="תיאור", start_date="2026-06-01",
        steps=[{"title": "א", "done": True, "due_date": "2026-06-10", "done_date": "2026-06-09"}, {"title": "ב"}],
    )  # fmt: skip
    before = repo.get_task(tid)
    monkeypatch.setattr(repo_module, "_now", lambda: "2031-02-03T04:05:06")
    repo.advance_cycle(tid)
    after = repo.get_task(tid)
    assert {k for k in before if before[k] != after[k]} == {"current_due", "updated_at"}
    assert after["updated_at"] == "2031-02-03T04:05:06"


def test_advance_cycle_tells_the_workspace_that_data_changed(repo):
    tid = recurring_task(repo)
    calls = []
    repo.on_change = lambda: calls.append(1)
    repo.advance_cycle(tid)
    assert calls == [1] and repo.dirty


def test_advance_cycle_refuses_a_task_that_is_not_recurring(repo):
    tid = new_task(repo, "x", current_due="2026-06-15")
    assert errors(repo.advance_cycle, tid) == "המשימה אינה מחזורית"
    assert repo.get_task(tid)["current_due"] == "2026-06-15"


def test_advance_cycle_refuses_a_task_without_a_due_date(repo):
    tid = recurring_task(repo, None)
    assert "אין מועד יעד" in errors(repo.advance_cycle, tid)
    assert repo.get_task(tid)["current_due"] is None


def test_advance_cycle_refuses_an_archived_task(repo):
    tid = recurring_task(repo)
    repo.set_task_archived(tid, True)
    assert "בארכיון" in errors(repo.advance_cycle, tid)
    assert repo.get_task(tid)["current_due"] == "2026-06-15"
    repo.set_task_archived(tid, False)
    assert repo.advance_cycle(tid) == "2026-07-15"


def test_advance_cycle_refuses_a_task_that_has_no_cycle_yet(repo):
    """A status that became recurring after its tasks were saved (the program refuses that now, a database
    changed by hand may hold it): those tasks have no cycle until they are edited."""
    status = repo.add_item("status", "ישן", kind="in_progress")
    tid = new_task(repo, "x", status_id=status, current_due="2026-06-15")
    with repo.conn:
        repo.conn.execute("UPDATE status SET recurring = 1 WHERE id = ?", (status,))
    assert row_of(repo, tid).recurring and row_of(repo, tid).recurrence_text == ""
    assert 'כל כמה זמן' in errors(repo.advance_cycle, tid)
    repo.save_task({**repo.get_task(tid), "recurrence_every": 1, "recurrence_unit": "day"}, [], [])
    assert repo.advance_cycle(tid) == "2026-06-16"


def row_of(repo, task_id):
    return next(r for r in repo.all_tasks(TODAY) if r.id == task_id)


def test_advance_cycle_refuses_a_missing_task(repo):
    assert errors(repo.advance_cycle, 999) == "המשימה לא נמצאה"


def test_advance_cycle_stops_at_the_end_of_the_calendar_with_a_message(repo):
    tid = recurring_task(repo, "9999-12-30", 3, "day")
    assert "חורג" in errors(repo.advance_cycle, tid)
    assert repo.get_task(tid)["current_due"] == "9999-12-30"
    month = recurring_task(repo, "9999-11-30", 3, "month")
    assert "חורג" in errors(repo.advance_cycle, month)


def test_the_cycle_is_kept_in_the_workspace_database(ws):
    tid = recurring_task(ws.repo, "2026-06-15", 2, "month")
    ws.close()
    reopened = open_workspace(str(ws.folder))
    try:
        assert reopened.repo.advance_cycle(tid) == "2026-08-15"
        (row,) = reopened.repo.all_tasks(TODAY)
        assert (row.recurring, row.recurrence_text) == (True, "כל 2 חודשים")
    finally:
        reopened.close()
