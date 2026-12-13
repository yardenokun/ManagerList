"""Tests of manager_ist/logic.py: deadlines, progress, summary, distribution, urgency, filters, search."""

import time
from datetime import date, datetime, timedelta

import pytest

from manager_ist import logic
from manager_ist.logic import Filters, TaskRow

TODAY = date(2026, 6, 15)


def due(offset: int | None) -> str | None:
    """ISO date `offset` days from TODAY (None stays None)."""
    return None if offset is None else (TODAY + timedelta(days=offset)).isoformat()


def row(
    id: int = 1, kind: str = "in_progress", offset: int | None = None, warn: int = 3, **fields
) -> TaskRow:
    """A derived TaskRow whose current due date is `offset` days from TODAY."""
    fields.setdefault("title", f"משימה {id}")
    return TaskRow(id=id, status_kind=kind, current_due=due(offset), **fields).derive(TODAY, warn)


# ------------------------------------------------------------------------------------------ dates


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-12-10", date(2026, 12, 10)),
        ("2026-1-5", date(2026, 1, 5)),
        ("10/12/2026", date(2026, 12, 10)),
        ("1.2.2026", date(2026, 2, 1)),
        ("10-12-2026", date(2026, 12, 10)),
        ("  2026-12-10  ", date(2026, 12, 10)),
        ("2026-12-10T08:30:00", date(2026, 12, 10)),
        ("2026-12-10 08:30:00", date(2026, 12, 10)),
        (datetime(2026, 12, 10, 8, 30), date(2026, 12, 10)),
        (date(2026, 12, 10), date(2026, 12, 10)),
        ("29/02/2028", date(2028, 2, 29)),
    ],
)
def test_parse_date_accepts(text, expected):
    assert logic.parse_date(text) == expected


@pytest.mark.parametrize(
    "text",
    [None, "", "   ", "31/02/2026", "29/02/2027", "2026-13-01", "אתמול", "10/12/26", "2026/12/10", 20261210,
     "2026-05-01 xyz", "2026-05-01 בערך", "2026-05-01Tgarbage", "2026-05-01 25:99",
     "0001-01-01", "0099-12-31", "0100-01-01", "1/1/0050"],
)
def test_parse_date_rejects(text):
    assert logic.parse_date(text) is None


def test_iso_and_fmt_date():
    assert logic.iso("10/12/2026") == "2026-12-10"
    assert logic.iso("garbage") is None
    assert logic.iso(None) is None
    assert logic.fmt_date("2026-12-10") == "10/12/2026"
    assert logic.fmt_date("2026-03-05") == "05/03/2026"
    assert logic.fmt_date(None) == ""
    assert logic.fmt_date("bad") == ""


def test_weekday_name():
    assert logic.weekday_name(date(2026, 12, 10)) == "חמישי"  # a Thursday
    assert logic.weekday_name(date(2026, 12, 13)) == "ראשון"
    assert logic.weekday_name(date(2026, 12, 12)) == "שבת"


# ------------------------------------------------------------------------------------------ deadlines


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        (4, logic.DEADLINE_OK),  # warn + 1
        (3, logic.DEADLINE_SOON),  # warn
        (1, logic.DEADLINE_SOON),
        (0, logic.DEADLINE_SOON),  # due today
        (-1, logic.DEADLINE_OVERDUE),
        (-100, logic.DEADLINE_OVERDUE),
        (60, logic.DEADLINE_OK),
        (None, logic.DEADLINE_NONE),
    ],
)
def test_deadline_state_boundaries_default_warning(offset, expected):
    assert logic.deadline_state(due(offset), "in_progress", TODAY, 3) == expected


@pytest.mark.parametrize(("warn", "boundary"), [(0, 0), (1, 1), (3, 3), (7, 7), (30, 30)])
def test_deadline_state_boundaries_for_any_warning(warn, boundary):
    state = lambda offset: logic.deadline_state(due(offset), "waiting", TODAY, warn)  # noqa: E731
    assert state(boundary + 1) == logic.DEADLINE_OK
    assert state(boundary) == logic.DEADLINE_SOON
    assert state(1) == (logic.DEADLINE_SOON if warn >= 1 else logic.DEADLINE_OK)
    assert state(0) == logic.DEADLINE_SOON
    assert state(-1) == logic.DEADLINE_OVERDUE


def test_default_warning_is_three_days():
    assert logic.DEFAULT_WARN_DAYS == 3
    assert logic.deadline_state(due(3), "in_progress", TODAY) == logic.DEADLINE_SOON
    assert logic.deadline_state(due(4), "in_progress", TODAY) == logic.DEADLINE_OK


@pytest.mark.parametrize("kind", ["done", "cancelled"])
@pytest.mark.parametrize("offset", [-30, -1, 0, 2, 10, None])
def test_closed_statuses_are_never_overdue_or_approaching(kind, offset):
    assert logic.deadline_state(due(offset), kind, TODAY) == logic.DEADLINE_CLOSED
    r = row(kind=kind, offset=offset)
    assert r.deadline == logic.DEADLINE_CLOSED
    assert r.days_left is None  # no "overdue by N days" on a finished task


@pytest.mark.parametrize("kind", ["not_started", "in_progress", "waiting", "blocked"])
def test_every_open_kind_can_be_overdue(kind):
    assert row(kind=kind, offset=-2).deadline == logic.DEADLINE_OVERDUE
    assert row(kind=kind, offset=-2).is_open


def test_days_left():
    assert logic.days_left(due(5), TODAY) == 5
    assert logic.days_left(due(0), TODAY) == 0
    assert logic.days_left(due(-4), TODAY) == -4
    assert logic.days_left(None, TODAY) is None
    assert logic.days_left("not a date", TODAY) is None


def test_deadline_follows_current_due_not_original_due():
    """The original deadline is kept by the repository for history; every calculation uses the current one."""
    r = TaskRow(
        id=1, title="x", status_kind="in_progress", original_due=due(-30), current_due=due(20)
    ).derive(TODAY)
    assert r.deadline == logic.DEADLINE_OK
    assert r.days_left == 20


@pytest.mark.parametrize(
    ("n", "text"),
    [
        (1, "יום אחד"),
        (2, "יומיים"),
        (3, "3 ימים"),
        (11, "11 ימים"),
        (-1, "יום אחד"),
        (-2, "יומיים"),
        (-9, "9 ימים"),
    ],
)
def test_plural_days(n, text):
    assert logic.plural_days(n) == text


@pytest.mark.parametrize(
    ("kind", "offset", "text"),
    [
        ("in_progress", -3, "באיחור של 3 ימים"),
        ("in_progress", -1, "באיחור של יום אחד"),
        ("in_progress", -2, "באיחור של יומיים"),
        ("in_progress", 0, "היום"),
        ("in_progress", 1, "עוד יום אחד"),
        ("in_progress", 2, "עוד יומיים"),
        ("in_progress", 30, "עוד 30 ימים"),
        ("in_progress", None, "ללא מועד יעד"),
        ("done", -3, "הושלם"),
        ("cancelled", 5, "בוטל"),
    ],
)
def test_deadline_label_always_has_text(kind, offset, text):
    assert row(kind=kind, offset=offset).deadline_label == text


# ------------------------------------------------------------------------------------------ progress


@pytest.mark.parametrize(
    ("done", "total", "kind", "expected"),
    [
        (3, 5, "in_progress", 60),  # the example of the specification
        (0, 5, "in_progress", 0),
        (5, 5, "in_progress", 100),
        (1, 3, "in_progress", 33),
        (2, 3, "in_progress", 67),
        (1, 8, "in_progress", 13),  # 12.5 rounds up
        (1, 2, "waiting", 50),
        (1, 4, "done", 25),  # steps decide when there are steps, even for a finished task
        (0, 0, "done", 100),  # no steps: binary
        (0, 0, "in_progress", 0),
        (0, 0, "not_started", 0),
        (0, 0, "blocked", 0),
        (0, 0, "cancelled", 0),
    ],
)
def test_progress(done, total, kind, expected):
    assert logic.progress(done, total, kind) == expected


def test_derive_sets_all_derived_fields():
    r = TaskRow(id=1, title="x", status_kind="in_progress", current_due=due(-2), steps_done=3, steps_total=5)
    assert r.derive(TODAY, 3) is r
    assert (r.progress, r.days_left, r.deadline) == (60, -2, logic.DEADLINE_OVERDUE)


def test_derive_parses_the_stored_due_date_once_and_never_for_a_closed_task(monkeypatch):
    texts = []
    real = logic.parse_date

    def spy(value):
        if isinstance(value, str):
            texts.append(value)
        return real(value)

    monkeypatch.setattr(logic, "parse_date", spy)
    open_row = TaskRow(id=1, title="x", status_kind="in_progress", current_due=due(3))
    assert open_row.derive(TODAY).days_left == 3
    assert texts == [due(3)]  # the text is parsed once; the later steps are handed the parsed date
    texts.clear()
    assert TaskRow(id=2, title="x", status_kind="done", current_due=due(3)).derive(TODAY).days_left is None
    assert texts == []  # a done or cancelled task needs no date: nothing is parsed


@pytest.mark.parametrize("stored", ["20/06/2026", "2026-06-20T08:30:00", " 2026-06-20 ", "2026-02-30", "garbage", "", None])
def test_derive_accepts_every_stored_form_that_parse_date_accepts(stored):
    """A hand-edited database may hold a date in any of the forms parse_date reads (or none a date at all): the
    row must still load, as it always did."""
    r = TaskRow(id=1, title="x", status_kind="in_progress", current_due=stored).derive(TODAY)
    parsed = logic.parse_date(stored)
    assert r.days_left == (None if parsed is None else (parsed - TODAY).days)
    assert r.deadline == logic.deadline_state(stored, "in_progress", TODAY)


def test_a_task_row_has_no_instance_dict():
    """38 attributes would give every row a 1.6 KB dict of its own (20000 tasks = 25 MB): the row uses slots."""
    r = row(1)
    assert not hasattr(r, "__dict__")
    with pytest.raises(AttributeError):
        r.another_field = 1


# ------------------------------------------------------------------------------------------ recurring tasks and steps


def test_a_task_row_has_no_cycle_and_no_step_date_by_default():
    r = row(1)
    assert (r.recurring, r.recurrence_every, r.recurrence_unit, r.recurrence_text) == (False, None, None, "")
    assert r.next_step_due is None


@pytest.mark.parametrize(
    ("every", "unit", "text"),
    [(2, "month", "כל 2 חודשים"), (1, "week", "כל שבוע"), (3, "day", "כל 3 ימים"), (1, "day", "כל יום")],
)
def test_the_recurrence_text_of_a_row_is_hebrew_with_the_right_number(every, unit, text):
    r = row(1, recurring=True, recurrence_every=every, recurrence_unit=unit)
    assert r.recurrence_text == text
    assert row(2, recurring=True).recurrence_text == ""  # a recurring status whose task has no cycle yet


def test_a_recurring_task_whose_date_passed_is_open_and_overdue_like_any_other():
    """Nothing advances a cycle by itself: the date that passed shows as an overdue, open task."""
    r = row(1, "in_progress", offset=-9, recurring=True, recurrence_every=1, recurrence_unit="week")
    assert r.is_open and r.deadline == logic.DEADLINE_OVERDUE and r.days_left == -9
    assert r.deadline_label == "באיחור של 9 ימים"
    assert logic.summarize([r]).overdue == 1
    assert ids(logic.urgent_tasks([r, row(2, offset=5)], logic.DEFAULT_URGENCY)) == [1, 2]  # overdue comes first
    assert ids(logic.apply_filters([r], Filters(date_to=due(-1)))) == [1]  # and the date filters see the old date


# ------------------------------------------------------------------------------------------ summary


def test_summary_counts_each_execution_state_once():
    rows = [
        row(1, "done"),
        row(2, "done"),
        row(3, "in_progress"),
        row(4, "waiting"),
        row(5, "blocked"),
        row(6, "not_started"),
        row(7, "cancelled"),
    ]
    s = logic.summarize(rows)
    assert (s.total, s.done, s.in_progress, s.not_started, s.cancelled) == (7, 2, 3, 1, 1)
    assert s.done + s.in_progress + s.not_started + s.cancelled == s.total


def test_summary_overlapping_states_in_progress_and_overdue_count_in_both_cards():
    s = logic.summarize(
        [row(1, "in_progress", offset=-5), row(2, "in_progress", offset=1), row(3, "not_started", offset=-1)]
    )
    assert s.in_progress == 2  # the overdue one is still "in progress"
    assert s.overdue == 2  # ... and also "overdue"
    assert s.soon == 1
    assert s.not_started == 1


def test_summary_deadline_cards_ignore_closed_tasks():
    s = logic.summarize([row(1, "done", offset=-9), row(2, "cancelled", offset=-9), row(3, "done", offset=1)])
    assert (s.overdue, s.soon) == (0, 0)


def test_summary_of_nothing_is_all_zero():
    s = logic.summarize([])
    assert (s.total, s.done, s.in_progress, s.not_started, s.soon, s.overdue, s.cancelled) == (0,) * 7
    assert not hasattr(s, "completion_rate")  # there is no completion-rate card any more


# ------------------------------------------------------------------------------------------ distribution


def test_distribution_counts_every_task_once_and_sorts():
    rows = [
        row(1, subject_id=1, subject_name="ב"),
        row(2, subject_id=2, subject_name="א"),
        row(3, subject_id=1, subject_name="ב"),
        row(4, subject_id=3, subject_name="ג"),
        row(5, subject_id=3, subject_name="ג"),
        row(6, subject_id=1, subject_name="ב"),
    ]
    slices = logic.distribution(rows, "subject")
    assert [(s.key, s.count) for s in slices] == [(1, 3), (3, 2), (2, 1)]
    assert sum(s.count for s in slices) == len(rows)
    assert sum(s.percent for s in slices) == pytest.approx(100.0)
    assert slices[0].percent == pytest.approx(50.0)


def test_distribution_ties_are_ordered_by_label():
    rows = [
        row(1, subject_id=1, subject_name="תל"),
        row(2, subject_id=2, subject_name="אבא"),
        row(3, subject_id=3, subject_name="גן"),
    ]
    assert [s.label for s in logic.distribution(rows, "subject")] == ["אבא", "גן", "תל"]


def test_distribution_unassigned_group():
    rows = [row(1, subject_id=None), row(2, subject_id=None), row(3, subject_id=7, subject_name="אופטיקה")]
    slices = logic.distribution(rows, "subject")
    assert slices[0].key is None
    assert slices[0].label == logic.UNASSIGNED_LABEL
    assert slices[0].count == 2


def test_distribution_by_person_counts_only_the_primary_responsible():
    """Participants are not part of a TaskRow, so a task can only ever land in its responsible person's slice."""
    rows = [row(i, responsible_id=1, responsible_name="דנה") for i in range(1, 4)] + [
        row(9, responsible_id=2, responsible_name="נועם")
    ]
    slices = logic.distribution(rows, "responsible")
    assert sum(s.count for s in slices) == len(rows)


def test_distribution_merges_the_tail_into_others_without_double_counting():
    rows = []
    for category in range(1, 8):  # category n has n tasks: 28 tasks in 7 categories
        rows += [row(len(rows) + i, type_id=category, type_name=f"סוג {category}") for i in range(category)]
    slices = logic.distribution(rows, "type", max_slices=4)
    assert len(slices) == 4
    assert [s.count for s in slices] == [7, 6, 5, 1 + 2 + 3 + 4]
    assert slices[-1].key == "others"
    assert slices[-1].label == logic.OTHERS_LABEL
    assert sum(s.count for s in slices) == len(rows)
    assert sum(s.percent for s in slices) == pytest.approx(100.0)


def test_distribution_exactly_max_slices_is_not_merged():
    rows = [row(i, status_id=i, status_name=f"ס{i}") for i in range(1, 5)]
    slices = logic.distribution(rows, "status", max_slices=4)
    assert len(slices) == 4
    assert all(s.key != "others" for s in slices)


def test_distribution_of_nothing_is_empty():
    assert logic.distribution([], "status") == []


@pytest.mark.parametrize("group_by", list(logic.GROUPINGS))
def test_every_grouping_works_and_is_complete(group_by):
    _label, id_attr, name_attr = logic.GROUPINGS[group_by]
    rows = [row(i, **{id_attr: i % 3 or None, name_attr: f"שם {i % 3}"}) for i in range(1, 10)]
    slices = logic.distribution(rows, group_by)
    assert sum(s.count for s in slices) == 9


def test_the_groupings_offer_no_organisation_unit():
    assert set(logic.GROUPINGS) == {
        "responsible", "issuer", "enterer", "type", "subject", "subtopic", "status", "priority",
    }  # fmt: skip
    for removed in ("branch", "department", "group", "project"):
        assert removed not in logic.GROUPINGS
    assert all(label for label, _id_attr, _name_attr in logic.GROUPINGS.values())


# ------------------------------------------------------------------------------------------ urgent tasks


def ids(rows):
    return [r.id for r in rows]


def test_urgent_tasks_are_unfinished_only():
    rows = [
        row(1, "done", offset=-5),
        row(2, "cancelled", offset=-5),
        row(3, "in_progress", offset=5),
        row(4, "not_started"),
    ]
    assert sorted(ids(logic.urgent_tasks(rows, logic.DEFAULT_URGENCY))) == [3, 4]


def test_urgent_limit():
    rows = [row(i, offset=i) for i in range(1, 21)]
    assert len(logic.urgent_tasks(rows, ["days_left"], limit=5)) == 5
    assert len(logic.urgent_tasks(rows, ["days_left"])) == logic.DEFAULT_URGENT_LIMIT
    assert ids(logic.urgent_tasks(rows, ["days_left"], limit=3)) == [1, 2, 3]


def test_urgent_criterion_overdue_first():
    rows = [row(1, offset=5), row(2, offset=-1), row(3, offset=None), row(4, offset=-9)]
    assert ids(logic.urgent_tasks(rows, ["overdue"])) == [2, 4, 1, 3]  # the rest keep task-number order


def test_urgent_criterion_priority():
    rows = [
        row(1, priority_rank=3),
        row(2, priority_rank=1),
        row(3),
        row(4, priority_rank=2),
    ]  # row 3: no priority (9999)
    assert ids(logic.urgent_tasks(rows, ["priority"])) == [2, 4, 1, 3]


def test_urgent_criterion_overdue_days():
    rows = [row(1, offset=-2), row(2, offset=-10), row(3, offset=4), row(4, offset=-5)]
    assert ids(logic.urgent_tasks(rows, ["overdue_days"])) == [2, 4, 1, 3]


def test_urgent_criterion_days_left_puts_no_deadline_last():
    rows = [row(1, offset=None), row(2, offset=9), row(3, offset=-3), row(4, offset=0)]
    assert ids(logic.urgent_tasks(rows, ["days_left"])) == [3, 4, 2, 1]


def test_urgent_criterion_created_oldest_first():
    rows = [
        row(1, created_at="2026-03-01T10:00:00"),
        row(2, created_at="2026-01-01T10:00:00"),
        row(3, created_at="2026-02-01T10:00:00"),
    ]
    assert ids(logic.urgent_tasks(rows, ["created"])) == [2, 3, 1]


def test_urgent_criterion_status_follows_status_order():
    rows = [row(1, status_rank=3), row(2, status_rank=1), row(3, status_rank=2)]
    assert ids(logic.urgent_tasks(rows, ["status"])) == [2, 3, 1]


def test_urgent_combination_order_matters():
    a = row(1, offset=-2, priority_rank=4)  # overdue, low priority
    b = row(2, offset=10, priority_rank=1)  # not overdue, critical
    c = row(3, offset=-8, priority_rank=4)  # overdue more, low priority
    d = row(4, offset=-8, priority_rank=2)  # overdue more, high priority
    rows = [a, b, c, d]
    assert ids(logic.urgent_tasks(rows, ["overdue", "priority"])) == [4, 1, 3, 2]
    assert ids(logic.urgent_tasks(rows, ["priority", "overdue"])) == [2, 4, 1, 3]
    assert ids(logic.urgent_tasks(rows, ["overdue", "overdue_days"])) == [3, 4, 1, 2]
    assert ids(logic.urgent_tasks(rows, ["overdue", "priority", "overdue_days"])) == [4, 3, 1, 2]
    assert ids(logic.urgent_tasks(rows, ["priority", "days_left"])) == [2, 4, 3, 1]


def test_urgent_default_rules():
    """A new workspace sorts by priority, then the rank of the task giver, then the deadline (overdue first, as
    it always did)."""
    assert logic.DEFAULT_URGENCY == ["overdue", "priority", "issuer_rank", "overdue_days", "days_left"]
    rows = [
        row(1, offset=2, priority_rank=1),
        row(2, offset=-1, priority_rank=3),
        row(3, offset=-1, priority_rank=1),
        row(4, offset=-6, priority_rank=3),
        row(5, offset=0, priority_rank=3),
    ]
    assert ids(logic.urgent_tasks(rows, logic.DEFAULT_URGENCY)) == [3, 4, 2, 1, 5]  # nobody has a rank: as before


def test_urgent_criterion_issuer_rank_puts_the_most_senior_first_and_no_rank_last():
    rows = [
        row(1, issuer_rank=3),
        row(2, issuer_rank=1),
        row(3),  # the giver has no rank
        row(4, issuer_rank=2),
        row(5, issuer_rank=1),  # the same rank as task 2: a tie
    ]
    assert ids(logic.urgent_tasks(rows, ["issuer_rank"])) == [2, 5, 4, 1, 3]


def test_issuer_rank_decides_between_equal_priorities_and_never_over_a_higher_priority():
    rows = [
        row(1, priority_rank=2, issuer_rank=1),
        row(2, priority_rank=1, issuer_rank=9),
        row(3, priority_rank=2),
        row(4, priority_rank=2, issuer_rank=2),
    ]
    assert ids(logic.urgent_tasks(rows, ["priority", "issuer_rank"])) == [2, 1, 4, 3]
    assert ids(logic.urgent_tasks(rows, ["issuer_rank", "priority"])) == [1, 4, 2, 3]  # the order of the rules rules


def test_the_rank_comes_before_the_deadline_in_the_default_rules():
    """Same priority, none overdue: the more senior giver first even when the other task is due sooner."""
    rows = [row(1, offset=1, priority_rank=2, issuer_rank=5), row(2, offset=9, priority_rank=2, issuer_rank=1)]
    assert ids(logic.urgent_tasks(rows, logic.DEFAULT_URGENCY)) == [2, 1]
    assert ids(logic.urgent_tasks(rows, ["overdue", "priority", "overdue_days", "days_left"])) == [1, 2]


def test_issuer_rank_key():
    assert logic.issuer_rank_key(row(1, issuer_rank=4)) == 4
    assert logic.issuer_rank_key(row(2)) > logic.issuer_rank_key(row(3, issuer_rank=999))


def test_urgent_ties_are_broken_by_task_number_and_are_stable():
    rows = [row(i, offset=3, priority_rank=2) for i in (5, 2, 9, 1)]
    assert ids(logic.urgent_tasks(rows, logic.DEFAULT_URGENCY)) == [1, 2, 5, 9]
    assert ids(logic.urgent_tasks(list(reversed(rows)), logic.DEFAULT_URGENCY)) == [1, 2, 5, 9]


def test_urgent_without_rules_or_with_unknown_rule_falls_back_to_task_number():
    rows = [row(3, offset=-5), row(1, offset=9), row(2, offset=0)]
    assert ids(logic.urgent_tasks(rows, [])) == [1, 2, 3]
    assert ids(logic.urgent_tasks(rows, ["no_such_rule"])) == [1, 2, 3]


def test_every_urgency_criterion_has_a_hebrew_label():
    assert set(logic.URGENCY_CRITERIA) == {
        "overdue",
        "priority",
        "issuer_rank",
        "overdue_days",
        "days_left",
        "created",
        "status",
    }
    assert set(logic.DEFAULT_URGENCY) <= set(logic.URGENCY_CRITERIA)
    assert list(logic.URGENCY_CRITERIA)[:3] == ["overdue", "priority", "issuer_rank"]  # the order the settings list them


# ------------------------------------------------------------------------------------------ filters


@pytest.fixture
def table():
    """Eight tasks with a bit of everything."""
    return [
        row(
            1,
            responsible_id=1,
            responsible_name="דנה",
            issuer_id=2,
            issuer_name="נועם",
            enterer_id=3,
            enterer_name="עידו",
            type_id=1,
            subject_id=1,
            subtopic_id=1,
            status_id=1,
            priority_id=1,
            offset=-100,
        ),
        row(
            2,
            responsible_id=2,
            responsible_name="נועם",
            issuer_id=1,
            type_id=2,
            subject_id=1,
            subtopic_id=2,
            status_id=2,
            priority_id=2,
            offset=-40,
        ),
        row(
            3,
            responsible_id=3,
            responsible_name="הילה",
            type_id=1,
            subject_id=2,
            status_id=1,
            priority_id=2,
            offset=0,
        ),
        row(
            4,
            responsible_id=1,
            responsible_name="דנה",
            type_id=3,
            subject_id=2,
            status_id=3,
            offset=30,
        ),
        row(
            5,
            responsible_id=1,
            responsible_name="דנה",
            status_id=1,
            priority_id=1,
            offset=None,
        ),
        row(6, kind="done", status_id=5, priority_id=3, offset=-20),
        row(7, kind="cancelled", status_id=6, offset=75),
        row(8, archived=True, responsible_id=1, responsible_name="דנה", status_id=1, offset=10),
    ]


def result(rows, filters=None, include_archived=False, **kw):
    return ids(logic.apply_filters(rows, filters or Filters(**kw), include_archived))


def test_no_filters_returns_everything_but_archived(table):
    assert result(table) == [1, 2, 3, 4, 5, 6, 7]
    assert result(table, include_archived=True) == [1, 2, 3, 4, 5, 6, 7, 8]
    assert logic.apply_filters(table, Filters()) == [r for r in table if not r.archived]


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("responsible_id", 1, [1, 4, 5]),
        ("issuer_id", 2, [1]),
        ("enterer_id", 3, [1]),
        ("enterer_id", 1, []),  # the enterer is a field of its own: person 1 is responsible, not enterer
        ("type_id", 1, [1, 3]),
        ("subject_id", 2, [3, 4]),
        ("subtopic_id", 2, [2]),
        ("status_id", 1, [1, 3, 5]),
        ("priority_id", 2, [2, 3]),
        ("priority_id", 99, []),
    ],
)
def test_each_id_filter(table, field, value, expected):
    assert result(table, **{field: value}) == expected


@pytest.fixture
def involved():
    """Who is on which task: responsible person and additional participants."""
    return [
        row(1, responsible_id=1, participant_ids=(2, 3)),
        row(2, responsible_id=2),
        row(3, responsible_id=3, participant_ids=(1,)),
        row(4, responsible_id=None, participant_ids=(2,)),
        row(5, responsible_id=1, participant_ids=(1,)),  # responsible and a participant: still one task
        row(6, responsible_id=2, participant_ids=(1,), archived=True),
    ]


def test_a_task_has_no_participants_unless_told_so():
    assert TaskRow(id=1, title="x").participant_ids == ()
    assert row(1).participant_ids == ()


@pytest.mark.parametrize(
    ("person", "expected"),
    [(1, [1, 3, 5]), (2, [1, 2, 4]), (3, [1, 3]), (99, [])],
)
def test_the_involved_filter_finds_the_responsible_person_and_the_participants(involved, person, expected):
    assert result(involved, involved_id=person) == expected


def test_the_involved_filter_follows_the_archive_rule_and_combines_with_the_others(involved):
    assert result(involved, involved_id=1, include_archived=True) == [1, 3, 5, 6]
    assert result(involved, involved_id=2, responsible_id=2) == [2]  # AND with the responsible filter
    assert result(involved, involved_id=2, responsible_id=1) == [1]


def test_the_involved_filter_does_not_change_the_groupings(involved):
    plain = logic.distribution(logic.apply_filters(involved, Filters()), "responsible")
    kept = logic.apply_filters(involved, Filters(involved_id=3))
    assert [r.id for r in kept] == [1, 3]
    assert sum(s.count for s in logic.distribution(kept, "responsible")) == 2
    assert sum(s.count for s in plain) == 5  # every task is still counted once in its group


def test_the_involved_filter_is_counted_and_reset():
    f = Filters(involved_id=2)
    assert f.active_count() == 1
    assert Filters(involved_id=2, responsible_id=2).active_count() == 2  # they are two filters
    assert f.copy(involved_id=None).active_count() == 0
    assert not hasattr(Filters(), "project_id")


def test_the_due_label_is_one_text_everywhere():
    assert logic.DUE_LABEL == 'מועד יעד (תג"ב)'


def test_filters_combine_with_and(table):
    assert result(table, responsible_id=1, status_id=1) == [1, 5]
    assert result(table, responsible_id=1, subject_id=2, status_id=3) == [4]
    assert result(table, responsible_id=1, status_id=1, priority_id=1, type_id=1) == [1]
    assert result(table, responsible_id=1, type_id=2) == []


def test_archived_tasks_follow_the_filters_when_included(table):
    assert result(table, responsible_id=1, status_id=1) == [1, 5]
    assert result(table, include_archived=True, responsible_id=1, status_id=1) == [1, 5, 8]


def test_year_month_and_range_filters_use_the_current_due_date():
    rows = [
        row(1, offset=None),
        TaskRow(id=2, title="a", current_due="2025-12-31"),
        TaskRow(id=3, title="b", current_due="2026-01-01"),
        TaskRow(id=4, title="c", current_due="2026-01-31"),
        TaskRow(id=5, title="d", current_due="2026-02-01"),
        TaskRow(id=6, title="e", current_due="2027-01-15"),
        TaskRow(id=7, title="f", original_due="2026-01-10", current_due="2026-03-10"),
    ]
    assert result(rows, year=2026) == [3, 4, 5, 7]
    assert result(rows, month=1) == [3, 4, 6]  # January of any year
    assert result(rows, year=2026, month=1) == [3, 4]
    assert result(rows, date_from="2026-01-31") == [4, 5, 6, 7]  # inclusive
    assert result(rows, date_to="2026-01-01") == [2, 3]  # inclusive
    assert result(rows, date_from="2026-01-01", date_to="2026-01-31") == [3, 4]
    assert result(rows, date_from="2026-02-01", date_to="2026-02-01") == [5]
    assert result(rows, month=3) == [7]  # the original due date (January) is not used


def test_month_year_and_range_combine():
    rows = [
        TaskRow(id=i, title="x", current_due=f"2026-0{m}-{d:02d}")
        for i, (m, d) in enumerate([(1, 5), (1, 20), (1, 28), (2, 10)], 1)
    ]
    assert result(rows, year=2026, month=1, date_from="2026-01-10", date_to="2026-01-25") == [2]
    assert result(rows, year=2026, month=2, date_from="2026-01-10", date_to="2026-01-25") == []
    assert result(rows, year=2025, month=1, date_from="2026-01-10") == []
    assert result(rows, month=1, date_to="2026-01-20") == [1, 2]


def test_tasks_without_a_due_date_never_match_a_date_filter(table):
    no_due = [r for r in table if r.current_due is None]
    assert no_due
    for kw in ({"year": 2026}, {"month": 6}, {"date_from": "2000-01-01"}, {"date_to": "2100-01-01"}):
        assert all(r not in logic.apply_filters(table, Filters(**kw)) for r in no_due)


def test_text_search_covers_many_fields():
    rows = [
        row(1, title="הזמנת ציוד", responsible_name="דנה"),
        row(2, title="כיול", description="חיבור לרשת האורון"),
        row(3, title="ניתוח", description="תיאור ארוך על מדידות"),
        row(4, title="סקירה", status_name="בתהליך", priority_name="קריטית", type_name="מחקר ופיתוח"),
        row(
            5,
            title="דוח",
            subject_name="אופטיקה",
            subtopic_name="סיבים",
            issuer_name="גיל",
        ),
        row(6, title="סיכום", enterer_name="מאיה"),
    ]
    assert result(rows, text="מאיה") == [6]  # the text search also looks at who entered the task
    assert result(rows, text="הזמנת") == [1]
    assert result(rows, text="דנה") == [1]
    assert result(rows, text="אורון") == [2]
    assert result(rows, text="מדידות") == [3]
    assert result(rows, text="קריטית") == [4]
    assert result(rows, text="ופיתוח") == [4]
    assert result(rows, text="סיבים") == [5]
    assert result(rows, text="גיל") == [5]
    assert result(rows, text="לא קיים") == []


def test_text_search_by_task_number():
    rows = [row(7, title="א"), row(12, title="ב"), row(70, title="ג")]
    assert result(rows, text="12") == [12]
    assert result(rows, text="7") == [7, 70]


def test_text_search_all_words_must_match_in_any_order():
    rows = [row(1, title="כיול מד הספק"), row(2, title="כיול מצלמה"), row(3, title="מד טמפרטורה")]
    assert result(rows, text="כיול מד") == [1]
    assert result(rows, text="מד כיול") == [1]
    assert result(rows, text="  כיול   ") == [1, 2]
    assert result(rows, text="כיול מד מצלמה") == []


def test_text_search_ignores_niqqud_final_letters_case_and_spacing():
    rows = [
        row(1, title="שָׁלוֹם עולם"),
        row(2, title="סיכום חודשי"),
        row(3, title="Review of PLC Firmware"),
        row(4, title="מנהלים"),
    ]
    assert result(rows, text="שלום") == [1]
    assert result(rows, text="שָׁלוֹם") == [1]
    assert result(rows, text="סיכומ") == [2]  # typed with a regular mem instead of the final one
    assert result(rows, text="סיכום") == [2]
    assert result(rows, text="plc FIRMWARE") == [3]
    assert result(rows, text="מנהלימ") == [4]
    assert result(rows, text="מנהלים") == [4]
    assert result(rows, text="ךםןףץ") == []


@pytest.mark.parametrize(("final", "regular"), [("ך", "כ"), ("ם", "מ"), ("ן", "נ"), ("ף", "פ"), ("ץ", "צ")])
def test_each_final_letter_is_the_same_as_its_regular_letter_in_a_search(final, regular):
    assert logic.norm(final) == regular
    rows = [row(1, title=f"אב{final}"), row(2, title=f"אב{regular}ג"), row(3, title="אבד")]
    assert result(rows, text=f"אב{regular}") == [1, 2]  # typed with the regular letter, the final one is found
    assert result(rows, text=f"אב{final}") == [1, 2]  # and the other way round


def test_norm_gives_the_text_translate_gave_and_is_much_faster():
    """The search normalises every field of every task on each change; five str.replace() calls are about 5x
    faster than one str.translate() over Hebrew text (CPython 3.12), so norm must not go back to translate()."""
    finals = str.maketrans("ךםןףץ", "כמנפצ")

    def with_translate(text: str) -> str:
        return " ".join(logic._NIQQUD.sub("", text or "").translate(finals).casefold().split())

    for text in ("", None, "ךםןףץ", "  שָׁלוֹם   עוֹלָם ", "Review of PLC ‏Firmware\t2", "ſ ẞ İ Σς ﬁ"):
        assert logic.norm(text) == with_translate(text)
    haystack = " ".join(["הזמנת ציוד לבדיקת מדידות בפרויקט אורון, סיכום חודשי ודוח שבועי למנהלים"] * 8)

    def best(fn) -> float:
        runs = []
        for _ in range(7):
            start = time.perf_counter()
            for _ in range(200):
                fn(haystack)
            runs.append(time.perf_counter() - start)
        return min(runs)

    assert best(logic.norm) * 2 < best(with_translate)


def test_text_search_is_combined_with_other_filters(table):
    assert result(table, text="דנה", status_id=1) == [1, 5]
    assert result(table, text="דנה", status_id=3) == [4]


def test_whitespace_text_is_no_filter(table):
    assert result(table, text="   ") == result(table)


# ------------------------------------------------------------------------------------------ title filter


@pytest.fixture
def titled():
    return [
        row(1, title="הזמנת ציוד למעבדה"),
        row(2, title="כיול מד לחץ"),
        row(3, title="כיול מצלמה", responsible_name="דנה", description="ציוד ישן"),
        row(4, title="סיכום חודשי", subject_name="מעבדה", status_name="בתהליך"),
        row(5, title="Review of PLC Firmware"),
    ]


def test_title_filter_matches_a_part_of_the_name(titled):
    assert result(titled, title="כיול") == [2, 3]
    assert result(titled, title="עבד") == [1]  # the middle of a word
    assert result(titled, title="הזמנת ציוד למעבדה") == [1]  # the whole name
    assert result(titled, title="אין כזה") == []


def test_title_filter_needs_every_word_in_any_order(titled):
    assert result(titled, title="כיול לחץ") == [2]
    assert result(titled, title="לחץ כיול") == [2]
    assert result(titled, title="  כיול   מד  ") == [2]
    assert result(titled, title="כיול מד מצלמה") == []  # no single name has all three words
    assert result(titled, title="ציוד מעבדה") == [1]


def test_title_filter_ignores_niqqud_final_letters_and_case():
    rows = [
        row(1, title="שָׁלוֹם עולם"),
        row(2, title="סיכום חודשי"),
        row(3, title="Review of PLC Firmware"),
        row(4, title="מנהלים"),
    ]
    assert result(rows, title="שלום") == [1]
    assert result(rows, title="שָׁלוֹם") == [1]
    assert result(rows, title="סיכומ") == [2]  # a regular mem instead of the final one
    assert result(rows, title="מנהלימ חדשים") == []
    assert result(rows, title="מנהלימ") == [4]
    assert result(rows, title="plc FIRMWARE") == [3]
    assert result(rows, title="ךםןףץ") == []


def test_title_filter_looks_only_at_the_name(titled):
    assert result(titled, title="דנה") == []  # the responsible person
    assert result(titled, title="ישן") == []  # the description
    assert result(titled, title="בתהליך") == []  # the status
    assert result(titled, title="3") == []  # the task number
    assert result(titled, text="דנה") == [3]  # the free-text search is the one that looks everywhere


def test_title_filter_combines_with_the_other_filters(table):
    for r in table:
        r.title = f"דוח {'חודשי' if r.id % 2 else 'שבועי'} {r.id}"
    assert result(table, title="חודשי") == [1, 3, 5, 7]
    assert result(table, title="חודשי", responsible_id=1) == [1, 5]
    assert result(table, title="חודשי", status_id=1) == [1, 3, 5]
    assert result(table, title="שבועי", responsible_id=1) == [4]
    assert result(table, title="חודשי", text="דנה") == [1, 5]  # the title and the free text must both match
    assert result(table, title="חודשי", responsible_id=3, status_id=3) == []


def test_title_filter_hides_archived_tasks_as_before(table):
    table[7].title = "דוח חודשי מארכיון"  # row 8 is the archived one
    assert table[7].archived
    assert result(table, title="מארכיון") == []
    assert result(table, title="מארכיון", include_archived=True) == [8]
    assert result(table, title="חודשי") == []
    assert result(table, title="חודשי", include_archived=True) == [8]


def test_empty_or_blank_title_is_no_filter(table):
    assert result(table, title="") == result(table)
    assert result(table, title="   \t ") == result(table)
    assert result(table, title="", include_archived=True) == result(table, include_archived=True)


def test_title_is_counted_as_a_filter_of_its_own():
    assert Filters(title="דוח").active_count() == 1
    assert Filters(title="   ").active_count() == 0
    assert Filters(title="דוח", text="דנה").active_count() == 2  # the title and the free text are separate
    assert Filters(title="דוח", responsible_id=1, year=2026).active_count() == 3
    assert Filters(title="דוח").copy(title="").active_count() == 0


def test_norm():
    assert logic.norm("  שָׁלוֹם   עוֹלָם ") == "שלומ עולמ"
    assert logic.norm("ךםןףץ") == "כמנפצ"
    assert logic.norm("ABC def") == "abc def"
    assert logic.norm(None) == ""
    assert logic.norm("") == ""


def test_filter_counting_and_copy():
    assert Filters().active_count() == 0
    assert Filters().active_count() == 0
    f = Filters(responsible_id=1, issuer_id=2)
    assert f.active_count() == 2
    assert Filters(enterer_id=3).active_count() == 1 and Filters(issuer_id=2, enterer_id=3).active_count() == 2
    assert Filters(year=2026, month=5).active_count() == 1  # month and year are one filter
    assert Filters(year=2026).active_count() == 1
    assert Filters(date_from="2026-01-01", date_to="2026-02-01").active_count() == 1
    assert Filters(text="x").active_count() == 1
    assert Filters(text="   ").active_count() == 0
    assert Filters(responsible_id=1, year=2026, date_from="2026-01-01", text="x").active_count() == 4
    g = f.copy(responsible_id=None, status_id=3)
    assert (g.responsible_id, g.issuer_id, g.status_id) == (None, 2, 3)
    assert f.responsible_id == 1  # the original is untouched
    assert f.active_count() > 0


def test_status_kinds_and_labels_are_consistent():
    assert set(logic.KIND_LABELS) == set(logic.STATUS_KINDS)
    assert set(logic.CLOSED_KINDS) <= set(logic.STATUS_KINDS)
    assert logic.KIND_LABELS["done"] == "הושלם"


# ------------------------------------------------------------------------------------------ folder names


def test_clean_paths_strips_drops_blanks_and_keeps_a_location_once():
    assert logic.clean_paths(None) == [] and logic.clean_paths([]) == []
    assert logic.clean_paths(["  C:/a.docx ", "", "   ", "\t"]) == ["C:/a.docx"]
    assert logic.clean_paths(["C:/A.docx", "c:/a.DOCX", "C:/b.docx", " C:/A.docx"]) == ["C:/A.docx", "C:/b.docx"]
    assert logic.clean_paths(iter(["x", "y", "x"])) == ["x", "y"]  # any iterable; the first place wins
    assert logic.clean_paths(["C:\\a\\b.docx", "C:/a/b.docx", "c:/A\\B.docx"]) == ["C:\\a\\b.docx"]  # slash direction
    assert logic.clean_paths(["D:\\Straße.docx", "D:\\strasse.docx"]) == ["D:\\Straße.docx", "D:\\strasse.docx"]  # NTFS: two
    assert logic.clean_paths(["\\\\srv\\share\\א", "\\\\SRV\\share\\א"]) == ["\\\\srv\\share\\א"]  # Hebrew too


def test_safe_folder_name_drops_what_windows_forbids():
    assert logic.safe_folder_name('בדיקה: "יציבות" / שלב 2?') == "בדיקה יציבות שלב 2"
    assert logic.safe_folder_name("  שני   רווחים\t וטאב ") == "שני רווחים וטאב"
    assert logic.safe_folder_name("a<b>c|d*e\\f") == "a b c d e f"
    assert logic.safe_folder_name("עם\u2067בקרה\u2069 ו\x07פעמון") == "עם בקרה ו פעמון"  # bidi and control characters


def test_safe_folder_name_drops_the_characters_that_a_displayed_path_or_name_carries():
    """What `ui.widgets.ltr` and `path_text` put around a text (a message box can be copied into a task title)."""
    rlm, lrm = "\N{RIGHT-TO-LEFT MARK}", "\N{LEFT-TO-RIGHT MARK}"
    lre, pdf = "\N{LEFT-TO-RIGHT EMBEDDING}", "\N{POP DIRECTIONAL FORMATTING}"
    assert logic.safe_folder_name(f"{rlm}{lre}דוח סופי{pdf}{rlm}") == "דוח סופי"
    assert logic.safe_folder_name(f"דוח{lrm}") == "דוח" and logic.safe_folder_name(f"{rlm}{lrm}") == ""


def test_safe_folder_name_has_no_trailing_dots_or_spaces_and_no_device_names():
    assert logic.safe_folder_name("דוח...") == "דוח"
    assert logic.safe_folder_name("...") == "" and logic.safe_folder_name("   ") == "" and logic.safe_folder_name("???") == ""
    assert logic.safe_folder_name("con") == "_con" and logic.safe_folder_name("LPT1") == "_LPT1"
    assert logic.safe_folder_name("nul.txt") == "_nul.txt"  # Windows treats it as the device as well
    assert logic.safe_folder_name("console") == "console" and logic.safe_folder_name("COM10") == "COM10"


def test_safe_folder_name_is_short_enough_for_a_path():
    long = "א" * 200
    assert logic.safe_folder_name(long) == "א" * 80
    assert logic.safe_folder_name("ב" * 79 + " . ") == "ב" * 79
    assert logic.safe_folder_name(None) == ""


# ------------------------------------------------------------------------------------------ passwords


def test_a_password_is_checked_against_what_was_stored():
    stored = logic.hash_password("סיסמה סודית 123")
    assert logic.check_password("סיסמה סודית 123", stored)
    assert not logic.check_password("סיסמה סודית 124", stored)
    assert not logic.check_password("", stored)
    assert not logic.check_password("סיסמה סודית 123 ", stored)  # spaces count


def test_the_stored_value_is_salted_and_never_holds_the_password():
    first, second = logic.hash_password("abcd"), logic.hash_password("abcd")
    assert first != second  # a new random salt each time
    assert "abcd" not in first
    rounds, salt, digest = first.split("$")
    assert int(rounds) == logic.PASSWORD_ROUNDS and len(salt) == 32 and len(digest) == 64
    assert logic.check_password("abcd", first) and logic.check_password("abcd", second)


def test_a_damaged_stored_value_never_matches():
    for stored in ("", "abc", "1$2$3", "x$y$z", "200000$zz$00", "200000$00$zz", "$$", "a$b"):
        assert logic.check_password("abcd", stored) is False, stored
