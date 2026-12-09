"""Deadline status engine: pure rules, exact boundaries, independent flags, date handling, catalog coverage."""

from __future__ import annotations

import ast
import dataclasses
import itertools
import re
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from researchmanager import i18n
from researchmanager.core import deadlines as dl
from researchmanager.core.constants import OPEN_STATES, STATES
from researchmanager.core.deadlines import (
    DEFAULT_POLICY,
    DeadlineInput,
    DeadlineStatus,
    Policy,
    PolicyRecord,
    PolicySource,
    SuppressionReason,
    deadline_status,
)
from researchmanager.errors import ValidationError

TODAY = date(2026, 12, 9)
S = DeadlineStatus


def due_in(days: int, today: date = TODAY) -> str:
    return (today + timedelta(days=days)).isoformat()


def open_item(remaining: int | None, *, state: str = "in_progress", **extra) -> DeadlineInput:
    """An open item whose current due date lies ``remaining`` days after TODAY (None = no due date)."""
    due = None if remaining is None else due_in(remaining)
    return DeadlineInput(state=state, current_due=due, **extra)


def status_of(remaining: int | None, policy: Policy = DEFAULT_POLICY, **extra) -> DeadlineStatus:
    return deadline_status(open_item(remaining, **extra), TODAY, policy).status


# --------------------------------------------------------------------------- boundaries


@pytest.mark.parametrize(
    ("remaining", "expected"),
    [
        (100, S.NORMAL),
        (5, S.NORMAL),
        (4, S.NORMAL),
        (3, S.APPROACHING),
        (2, S.APPROACHING),
        (1, S.APPROACHING),
        (0, S.TODAY),
        (-1, S.OVERDUE),
        (-2, S.OVERDUE),
        (-3, S.OVERDUE),
        (-4, S.EXTENDED_DELAY),
        (-5, S.EXTENDED_DELAY),
        (-400, S.EXTENDED_DELAY),
    ],
)
def test_default_thresholds_exact_boundaries(remaining, expected):
    result = deadline_status(open_item(remaining), TODAY)
    assert result.status is expected
    assert result.remaining_days == remaining
    assert result.policy == DEFAULT_POLICY == Policy(3, 3, False)


@pytest.mark.parametrize(
    ("approaching", "extended", "table"),
    [
        (7, 2, {8: S.NORMAL, 7: S.APPROACHING, 1: S.APPROACHING, 0: S.TODAY, -1: S.OVERDUE, -2: S.OVERDUE, -3: S.EXTENDED_DELAY}),
        (1, 1, {2: S.NORMAL, 1: S.APPROACHING, 0: S.TODAY, -1: S.OVERDUE, -2: S.EXTENDED_DELAY}),
        (0, 0, {2: S.NORMAL, 1: S.NORMAL, 0: S.TODAY, -1: S.EXTENDED_DELAY}),
        (0, 5, {1: S.NORMAL, 0: S.TODAY, -1: S.OVERDUE, -5: S.OVERDUE, -6: S.EXTENDED_DELAY}),
        (5, 0, {6: S.NORMAL, 5: S.APPROACHING, 1: S.APPROACHING, 0: S.TODAY, -1: S.EXTENDED_DELAY}),
        (14, 30, {15: S.NORMAL, 14: S.APPROACHING, -30: S.OVERDUE, -31: S.EXTENDED_DELAY}),
        (365, 365, {366: S.NORMAL, 365: S.APPROACHING, 0: S.TODAY, -365: S.OVERDUE, -366: S.EXTENDED_DELAY}),
    ],
)
def test_custom_thresholds_exact_boundaries(approaching, extended, table):
    policy = Policy(approaching, extended)
    for remaining, expected in table.items():
        assert status_of(remaining, policy) is expected, (approaching, extended, remaining)


@pytest.mark.parametrize("approaching", [0, 1, 2, 3, 7, 30])
@pytest.mark.parametrize("extended", [0, 1, 2, 3, 10])
def test_exhaustive_sweep_matches_interval_definition(approaching, extended):
    policy = Policy(approaching, extended)
    for remaining in range(-extended - 4, approaching + 5):
        if remaining > approaching:
            expected = S.NORMAL
        elif remaining in range(1, approaching + 1):
            expected = S.APPROACHING
        elif remaining == 0:
            expected = S.TODAY
        elif remaining in range(-extended, 0):
            expected = S.OVERDUE
        else:
            expected = S.EXTENDED_DELAY
        assert status_of(remaining, policy) is expected, (approaching, extended, remaining)


@pytest.mark.parametrize("today", [date(2026, 12, 30), date(2027, 1, 1), date(2028, 2, 27), date(2026, 3, 1)])
def test_boundaries_hold_across_month_year_and_leap_boundaries(today):
    for remaining, expected in {4: S.NORMAL, 3: S.APPROACHING, 0: S.TODAY, -3: S.OVERDUE, -4: S.EXTENDED_DELAY}.items():
        inp = DeadlineInput(state="in_progress", current_due=due_in(remaining, today))
        assert deadline_status(inp, today).status is expected


def test_status_is_independent_of_which_open_state_the_item_is_in():
    for state in OPEN_STATES:
        for remaining, expected in {9: S.NORMAL, 2: S.APPROACHING, 0: S.TODAY, -2: S.OVERDUE, -9: S.EXTENDED_DELAY}.items():
            assert status_of(remaining, state=state) is expected, (state, remaining)


# --------------------------------------------------------------------------- every status and rule order


@pytest.mark.parametrize("state", STATES)
def test_archived_is_inactive_for_every_state_and_wins_over_everything(state):
    inp = DeadlineInput(state=state, archived=True, current_due=due_in(-30), actual_finish=due_in(-31))
    result = deadline_status(inp, TODAY)
    assert result.status is S.INACTIVE
    assert result.suppression_reason is SuppressionReason.ARCHIVED


def test_cancelled_is_inactive_even_without_dates_or_when_overdue():
    assert deadline_status(DeadlineInput(state="cancelled"), TODAY).status is S.INACTIVE
    assert status_of(-50, state="cancelled") is S.INACTIVE
    assert status_of(1, state="cancelled") is S.INACTIVE


def test_completed_on_time_and_late_compare_actual_finish_with_current_due():
    base = {"state": "completed", "current_due": "2026-12-01"}
    cases = {
        "2026-11-20": S.COMPLETED_ON_TIME,  # early
        "2026-12-01": S.COMPLETED_ON_TIME,  # exactly on the due date is on time
        "2026-12-02": S.COMPLETED_LATE,  # one day late
        "2027-03-01": S.COMPLETED_LATE,
    }
    for actual, expected in cases.items():
        assert deadline_status(DeadlineInput(**base, actual_finish=actual), TODAY).status is expected


def test_completed_uses_current_due_not_baseline():
    inp = DeadlineInput(state="completed", baseline_due="2026-11-01", current_due="2026-12-01", actual_finish="2026-11-20")
    assert deadline_status(inp, TODAY).status is S.COMPLETED_ON_TIME  # late vs baseline, on time vs approved date


def test_completed_without_actual_date_is_on_time_and_says_so():
    result = deadline_status(DeadlineInput(state="completed", current_due="2026-01-01"), TODAY)
    assert result.status is S.COMPLETED_ON_TIME  # never accuse without evidence, even if today is long after the due date
    assert result.actual_lateness_days is None
    assert result.actual_date_missing is True
    assert result.remaining_days is not None and result.remaining_days < 0  # raw arithmetic is still reported


def test_completed_without_current_due_has_nothing_to_be_late_against():
    result = deadline_status(DeadlineInput(state="completed", actual_finish="2026-12-01"), TODAY)
    assert result.status is S.COMPLETED_ON_TIME
    assert result.actual_lateness_days is None
    assert result.actual_date_missing is False
    bare = deadline_status(DeadlineInput(state="completed"), TODAY)
    assert bare.status is S.COMPLETED_ON_TIME and bare.actual_date_missing is True


def test_completed_is_never_overdue_whatever_the_dates():
    inp = DeadlineInput(state="completed", current_due=due_in(-90), actual_finish=due_in(-91))
    assert deadline_status(inp, TODAY).status is S.COMPLETED_ON_TIME


@pytest.mark.parametrize("state", OPEN_STATES)
def test_open_items_without_a_current_due_are_unscheduled(state):
    assert status_of(None, state=state) is S.UNSCHEDULED
    # other dates do not schedule an item
    inp = DeadlineInput(state=state, baseline_due=due_in(5), forecast_finish=due_in(9), actual_finish=due_in(1))
    assert deadline_status(inp, TODAY).status is S.UNSCHEDULED


def test_rule_order_inactive_before_completed_before_unscheduled_before_dates():
    # cancelled+no due: inactive, not unscheduled; completed+no due: completed, not unscheduled
    assert deadline_status(DeadlineInput(state="cancelled"), TODAY).status is S.INACTIVE
    assert deadline_status(DeadlineInput(state="completed"), TODAY).status is S.COMPLETED_ON_TIME
    # archived+completed: inactive, not completed
    assert deadline_status(DeadlineInput(state="completed", archived=True), TODAY).status is S.INACTIVE
    # open + due: dated rules
    assert status_of(0) is S.TODAY


def test_every_status_is_reachable():
    reached = {
        deadline_status(DeadlineInput(state="cancelled"), TODAY).status,
        deadline_status(DeadlineInput(state="completed", current_due="2026-12-01", actual_finish="2026-12-01"), TODAY).status,
        deadline_status(DeadlineInput(state="completed", current_due="2026-12-01", actual_finish="2026-12-02"), TODAY).status,
        status_of(None),
        status_of(10),
        status_of(2),
        status_of(0),
        status_of(-2),
        status_of(-10),
    }
    assert reached == set(S)


# --------------------------------------------------------------------------- computed numbers


def test_computed_numbers_are_signed_calendar_day_differences():
    inp = DeadlineInput(
        state="in_progress",
        baseline_due="2026-12-01",
        current_due="2026-12-12",
        forecast_finish="2026-12-20",
    )
    r = deadline_status(inp, TODAY)
    assert r.remaining_days == 3  # 12 Dec - 9 Dec
    assert r.approved_deviation_days == 11  # current - baseline
    assert r.forecast_deviation_days == 8  # forecast - current
    assert r.actual_lateness_days is None  # not completed


def test_numbers_are_negative_in_the_other_direction():
    inp = DeadlineInput(
        state="in_progress", baseline_due="2026-12-20", current_due="2026-12-05", forecast_finish="2026-12-01"
    )
    r = deadline_status(inp, TODAY)
    assert (r.remaining_days, r.approved_deviation_days, r.forecast_deviation_days) == (-4, -15, -4)


def test_numbers_are_none_when_an_operand_is_missing():
    r = deadline_status(DeadlineInput(state="in_progress", baseline_due="2026-12-01"), TODAY)
    assert (r.remaining_days, r.approved_deviation_days, r.forecast_deviation_days) == (None, None, None)
    r = deadline_status(DeadlineInput(state="in_progress", current_due="2026-12-12"), TODAY)
    assert (r.remaining_days, r.approved_deviation_days, r.forecast_deviation_days) == (3, None, None)


@pytest.mark.parametrize(("actual", "lateness"), [("2026-11-25", -5), ("2026-11-30", 0), ("2026-12-04", 4)])
def test_actual_lateness_is_recorded_for_completed_items_only(actual, lateness):
    done = DeadlineInput(state="completed", current_due="2026-11-30", actual_finish=actual)
    assert deadline_status(done, TODAY).actual_lateness_days == lateness
    still_open = dataclasses.replace(done, state="in_progress")
    assert deadline_status(still_open, TODAY).actual_lateness_days is None


def test_history_is_retained_for_finished_and_inactive_items():
    # numbers and facts are still computed so reports keep working; only alerts go quiet
    inp = DeadlineInput(
        state="completed",
        archived=True,
        baseline_due="2026-11-01",
        current_due="2026-11-10",
        forecast_finish="2026-11-20",
        actual_finish="2026-11-15",
    )
    r = deadline_status(inp, TODAY)
    assert r.status is S.INACTIVE and r.alerts_suppressed
    assert r.remaining_days == -29
    assert r.approved_deviation_days == 9
    assert r.forecast_deviation_days == 10
    assert r.actual_lateness_days == 5
    assert r.schedule_changed and r.delayed


# --------------------------------------------------------------------------- independent flags


@pytest.mark.parametrize(
    ("forecast", "expected"),
    [("2026-12-13", True), ("2026-12-12", False), ("2026-12-11", False), (None, False)],
)
def test_at_risk_means_forecast_later_than_current_due(forecast, expected):
    inp = DeadlineInput(state="in_progress", current_due="2026-12-12", forecast_finish=forecast)
    assert deadline_status(inp, TODAY).at_risk is expected


def test_at_risk_needs_a_current_due_and_live_work():
    assert deadline_status(DeadlineInput(state="in_progress", forecast_finish="2027-01-01"), TODAY).at_risk is False
    for kwargs in ({"state": "completed"}, {"state": "cancelled"}, {"state": "in_progress", "archived": True}):
        inp = DeadlineInput(current_due="2026-12-12", forecast_finish="2027-01-01", **kwargs)
        assert deadline_status(inp, TODAY).at_risk is False, kwargs


@pytest.mark.parametrize(
    ("baseline", "current", "changed", "delayed"),
    [
        ("2026-12-01", "2026-12-01", False, False),  # same
        ("2026-12-01", "2026-12-10", True, True),  # pushed back
        ("2026-12-10", "2026-12-01", True, False),  # pulled in: a change, not a delay
        (None, "2026-12-10", False, False),  # no baseline recorded: first scheduling is not a revision
        ("2026-12-10", None, True, False),  # deadline removed after a baseline existed
        (None, None, False, False),
    ],
)
def test_schedule_changed_and_delayed_definitions(baseline, current, changed, delayed):
    r = deadline_status(DeadlineInput(state="in_progress", baseline_due=baseline, current_due=current), TODAY)
    assert (r.schedule_changed, r.delayed) == (changed, delayed)


def test_schedule_changed_and_delayed_are_historical_facts_kept_for_finished_items():
    for kwargs in ({"state": "completed"}, {"state": "cancelled"}, {"state": "in_progress", "archived": True}):
        inp = DeadlineInput(baseline_due="2026-12-01", current_due="2026-12-10", **kwargs)
        r = deadline_status(inp, TODAY)
        assert r.schedule_changed and r.delayed, kwargs


@pytest.mark.parametrize("state", STATES)
def test_blocked_is_only_the_execution_state_and_only_for_live_work(state):
    r = deadline_status(DeadlineInput(state=state, current_due=due_in(5)), TODAY)
    assert r.blocked is (state == "blocked")
    archived = deadline_status(DeadlineInput(state=state, archived=True, current_due=due_in(5)), TODAY)
    assert archived.blocked is False


def test_blocked_does_not_change_the_date_status_and_combines_with_it():
    plain = deadline_status(open_item(-9), TODAY)
    blocked = deadline_status(open_item(-9, state="blocked"), TODAY)
    assert plain.status is blocked.status is S.EXTENDED_DELAY
    assert blocked.blocked and not plain.blocked
    assert deadline_status(open_item(None, state="blocked"), TODAY).status is S.UNSCHEDULED


def test_overdue_delayed_and_at_risk_are_independent_conditions():
    # overdue only
    r = deadline_status(DeadlineInput(state="in_progress", baseline_due=due_in(-2), current_due=due_in(-2)), TODAY)
    assert r.is_overdue and not r.delayed and not r.at_risk and not r.schedule_changed
    # delayed only: pushed back, comfortably in the future, forecast on the approved date
    r = deadline_status(
        DeadlineInput(
            state="in_progress", baseline_due=due_in(10), current_due=due_in(20), forecast_finish=due_in(20)
        ),
        TODAY,
    )
    assert r.delayed and not r.is_overdue and not r.at_risk
    # at risk only: forecast beyond the due date, never rescheduled
    r = deadline_status(
        DeadlineInput(
            state="in_progress", baseline_due=due_in(20), current_due=due_in(20), forecast_finish=due_in(25)
        ),
        TODAY,
    )
    assert r.at_risk and not r.delayed and not r.is_overdue and not r.schedule_changed
    # all at once
    r = deadline_status(
        DeadlineInput(
            state="blocked", baseline_due=due_in(-10), current_due=due_in(-5), forecast_finish=due_in(7)
        ),
        TODAY,
    )
    assert r.is_overdue and r.delayed and r.at_risk and r.schedule_changed and r.blocked
    assert r.flags == ("at_risk", "delayed", "schedule_changed", "blocked")


def test_flags_property_lists_only_set_flags_in_stable_order():
    assert deadline_status(open_item(5), TODAY).flags == ()
    inp = DeadlineInput(state="in_progress", baseline_due=due_in(1), current_due=due_in(5))
    assert deadline_status(inp, TODAY).flags == ("delayed", "schedule_changed")


# --------------------------------------------------------------------------- alert suppression


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"state": "completed"}, SuppressionReason.COMPLETED),
        ({"state": "cancelled"}, SuppressionReason.CANCELLED),
        ({"state": "in_progress", "archived": True}, SuppressionReason.ARCHIVED),
        ({"state": "completed", "archived": True}, SuppressionReason.ARCHIVED),
        ({"state": "cancelled", "archived": True}, SuppressionReason.ARCHIVED),
    ],
)
def test_alerts_are_suppressed_for_finished_or_inactive_items(kwargs, reason):
    r = deadline_status(DeadlineInput(current_due=due_in(-20), **kwargs), TODAY)
    assert r.alerts_suppressed is True
    assert r.suppression_reason is reason


@pytest.mark.parametrize("state", OPEN_STATES)
def test_open_items_are_not_suppressed_by_default(state):
    r = deadline_status(open_item(-20, state=state), TODAY)
    assert r.alerts_suppressed is False and r.suppression_reason is None


def test_policy_can_suppress_alerts_but_status_is_still_computed():
    r = deadline_status(open_item(-20), TODAY, Policy(3, 3, suppress_alerts=True))
    assert r.alerts_suppressed is True and r.suppression_reason is SuppressionReason.POLICY
    assert r.status is S.EXTENDED_DELAY  # the fact is retained; only alert generation is quiet
    # lifecycle reasons win over the policy reason
    done = deadline_status(DeadlineInput(state="completed"), TODAY, Policy(3, 3, suppress_alerts=True))
    assert done.suppression_reason is SuppressionReason.COMPLETED


# --------------------------------------------------------------------------- dates: formats, validation, injection


def test_dates_may_be_iso_strings_date_objects_or_a_mix():
    as_str = DeadlineInput(state="in_progress", current_due="2026-12-12", forecast_finish="2026-12-14")
    as_date = DeadlineInput(state="in_progress", current_due=date(2026, 12, 12), forecast_finish=date(2026, 12, 14))
    mixed = DeadlineInput(state="in_progress", current_due="2026-12-12", forecast_finish=date(2026, 12, 14))
    results = {deadline_status(i, d) for i in (as_str, as_date, mixed) for d in ("2026-12-09", date(2026, 12, 9))}
    assert len(results) == 1


def test_empty_string_means_no_date_like_the_rest_of_the_app():
    assert deadline_status(DeadlineInput(state="in_progress", current_due=""), TODAY).status is S.UNSCHEDULED


BAD_DATES = [
    "2026-13-01",
    "2026-02-30",
    "2026-00-10",
    "0000-01-01",
    "26-12-09",
    "2026/12/09",
    "09/12/2026",
    "20261209",
    "2026-W50-3",  # an ISO week date that date.fromisoformat would otherwise accept
    " 2026-12-09",
    "2026-12-09 ",
    "2026-12-09T00:00:00",
    "٢٠٢٦-١٢-٠٩",  # non-ASCII digits
    "tomorrow",
    20261209,
    1.5,
    True,
    datetime(2026, 12, 9, 10, 30),
    ["2026-12-09"],
]


@pytest.mark.parametrize("bad", BAD_DATES, ids=[repr(b)[:30] for b in BAD_DATES])
@pytest.mark.parametrize("field", ["baseline_due", "current_due", "forecast_finish", "actual_finish"])
def test_invalid_dates_raise_bad_date_naming_the_field(field, bad):
    inp = DeadlineInput(state="in_progress", **{field: bad})
    with pytest.raises(ValidationError) as exc:
        deadline_status(inp, TODAY)
    assert exc.value.code == "bad_date"
    assert exc.value.params["field"] == field


@pytest.mark.parametrize("bad", [*BAD_DATES, None, ""])
def test_invalid_or_missing_today_raises_bad_date(bad):
    with pytest.raises(ValidationError) as exc:
        deadline_status(DeadlineInput(state="in_progress", current_due="2026-12-12"), bad)
    assert exc.value.code == "bad_date" and exc.value.params["field"] == "today"


def test_dates_are_validated_even_when_the_status_would_not_need_them():
    with pytest.raises(ValidationError):
        deadline_status(DeadlineInput(state="cancelled", forecast_finish="not-a-date"), TODAY)
    with pytest.raises(ValidationError):
        deadline_status(DeadlineInput(state="in_progress", archived=True, actual_finish="2026-02-30"), TODAY)


def test_parse_iso_date_contract():
    assert dl.parse_iso_date(None, field="x") is None
    assert dl.parse_iso_date("", field="x") is None
    assert dl.parse_iso_date("2028-02-29", field="x") == date(2028, 2, 29)
    assert dl.parse_iso_date(date(2026, 1, 2), field="x") == date(2026, 1, 2)
    with pytest.raises(ValidationError):
        dl.parse_iso_date("2027-02-29", field="x")  # not a leap year


@pytest.mark.parametrize("state", ["", "done", "ARCHIVED", "archived", None, 3])
def test_unknown_execution_state_is_refused(state):
    with pytest.raises(ValidationError) as exc:
        deadline_status(DeadlineInput(state=state), TODAY)
    assert exc.value.code == "invalid_value" and exc.value.params["field"] == "state"


def test_today_is_injected_and_changes_the_outcome():
    inp = DeadlineInput(state="in_progress", current_due="2026-12-20")
    outcomes = {
        d: deadline_status(inp, d).status
        for d in ("2026-12-01", "2026-12-16", "2026-12-17", "2026-12-20", "2026-12-21", "2026-12-23", "2026-12-24")
    }
    assert outcomes == {
        "2026-12-01": S.NORMAL,
        "2026-12-16": S.NORMAL,  # 4 days left
        "2026-12-17": S.APPROACHING,  # 3 days left
        "2026-12-20": S.TODAY,
        "2026-12-21": S.OVERDUE,  # 1 day past
        "2026-12-23": S.OVERDUE,  # 3 days past
        "2026-12-24": S.EXTENDED_DELAY,  # 4 days past
    }


def test_the_engine_never_reads_the_clock():
    tree = ast.parse(Path(dl.__file__).read_text(encoding="utf-8"))
    banned = {"today", "now", "utcnow", "time", "monotonic", "perf_counter", "gmtime", "localtime"}
    calls = [
        n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in banned
    ]
    assert calls == []


def test_result_is_frozen_and_deterministic():
    inp = open_item(2)
    first = deadline_status(inp, TODAY)
    assert deadline_status(inp, TODAY) == first
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.status = S.NORMAL  # type: ignore[misc]


def test_input_from_row_maps_archived_at_and_dates():
    row = {
        "state": "waiting",
        "archived_at": None,
        "baseline_due": "2026-12-01",
        "current_due": "2026-12-12",
        "forecast_finish": None,
        "actual_finish": None,
    }
    inp = DeadlineInput.from_row(row)
    assert inp == DeadlineInput("waiting", False, "2026-12-01", "2026-12-12", None, None)
    assert DeadlineInput.from_row({**row, "archived_at": "2026-12-02T10:00:00Z"}).archived is True


# --------------------------------------------------------------------------- completed_at is a timestamp, not evidence


def completed_row(**extra) -> dict:
    row = {
        "state": "completed",
        "archived_at": None,
        "baseline_due": "2026-12-01",
        "current_due": "2026-12-05",
        "forecast_finish": None,
        "actual_finish": None,
    }
    return {**row, **extra}


def test_a_completion_timestamp_alone_never_makes_an_item_late():
    """``completed_at`` says when completion was ENTERED, so an item recorded on 9 December may have been finished
    on time: lateness needs an actual finish date, and the missing date is reported instead of guessed."""
    row = completed_row(completed_at="2026-12-09T08:00:00.000000Z")
    result = deadline_status(DeadlineInput.from_row(row), TODAY)
    assert result.status is S.COMPLETED_ON_TIME and result.actual_lateness_days is None
    assert result.actual_date_missing is True
    assert DeadlineInput.from_row(row) == DeadlineInput.from_row(completed_row())  # the key is simply not read


def test_the_recommended_default_for_actual_finish_turns_the_timestamp_into_a_late_status():
    row = completed_row(completed_at="2026-12-09T08:00:00.000000Z")
    day = dl.local_day_of(row["completed_at"], UTC)
    result = deadline_status(DeadlineInput.from_row({**row, "actual_finish": day.isoformat()}), TODAY)
    assert (result.status, result.actual_lateness_days, result.actual_date_missing) == (S.COMPLETED_LATE, 4, False)


# --------------------------------------------------------------------------- local_day_of

ISRAEL_WINTER = timezone(timedelta(hours=2))
NEW_YORK_WINTER = timezone(timedelta(hours=-5))


@pytest.mark.parametrize(
    ("stamp", "tz", "expected"),
    [
        ("2026-12-08T10:00:00.000000Z", UTC, date(2026, 12, 8)),
        ("2026-12-08T21:59:59.999999Z", ISRAEL_WINTER, date(2026, 12, 8)),  # 23:59:59 local
        ("2026-12-08T22:00:00.000000Z", ISRAEL_WINTER, date(2026, 12, 9)),  # midnight local: the next day
        ("2026-12-09T00:00:00Z", NEW_YORK_WINTER, date(2026, 12, 8)),  # 19:00 the evening before
        ("2026-12-09T04:59:59Z", NEW_YORK_WINTER, date(2026, 12, 8)),
        ("2026-12-09T05:00:00Z", NEW_YORK_WINTER, date(2026, 12, 9)),
        ("2026-12-31T23:30:00Z", ISRAEL_WINTER, date(2027, 1, 1)),  # across the year
        ("2024-02-28T23:00:00+00:00", ISRAEL_WINTER, date(2024, 2, 29)),  # leap day
        ("2026-12-08T22:00:00+02:00", UTC, date(2026, 12, 8)),  # an offset form converts too (20:00 UTC)
        ("2026-12-09T01:00:00+05:00", UTC, date(2026, 12, 8)),
    ],
)
def test_local_day_of_converts_an_offset_timestamp_to_the_calendar_day_in_the_given_zone(stamp, tz, expected):
    assert dl.local_day_of(stamp, tz) == expected


def test_local_day_of_defaults_to_this_machines_zone():
    stamp = "2026-06-15T12:34:56.000000Z"
    assert dl.local_day_of(stamp) == datetime.fromisoformat(stamp).astimezone().date()


def test_local_day_of_accepts_what_the_application_writes():
    from researchmanager.core import store

    stamp = store.now()
    assert dl.local_day_of(stamp, UTC) == datetime.fromisoformat(stamp).date()


@pytest.mark.parametrize("empty", [None, ""])
def test_local_day_of_treats_no_timestamp_as_no_day(empty):
    assert dl.local_day_of(empty) is None


@pytest.mark.parametrize(
    "bad",
    [
        "2026-12-08",  # a bare date: which zone?
        "2026-12-08T10:00:00",  # naive: which zone?
        "2026-12-08 10:00:00",
        " 2026-12-08T10:00:00Z",
        "2026-12-08T10:00:00Z ",
        "2026-12-08T25:00:00Z",
        "2026-02-30T10:00:00Z",
        "yesterday",
        "תאריך",
        " ",
        0,
        20261208,
        1.5,
        True,
        b"2026-12-08T10:00:00Z",
        datetime(2026, 12, 8, 10, 0, tzinfo=UTC),  # the stored form is a string
        date(2026, 12, 8),
        ["2026-12-08T10:00:00Z"],
    ],
    ids=lambda v: repr(v)[:30],
)
def test_local_day_of_refuses_everything_that_is_not_an_offset_timestamp(bad):
    with pytest.raises(ValidationError) as exc:
        dl.local_day_of(bad, UTC, field="completed_at")
    assert exc.value.code == "bad_date" and exc.value.params["field"] == "completed_at"


def test_local_day_of_names_the_field_it_was_asked_about_and_survives_the_edge_of_the_calendar():
    with pytest.raises(ValidationError) as exc:
        dl.local_day_of("nope", field="actual_finish")
    assert exc.value.params["field"] == "actual_finish"
    with pytest.raises(ValidationError) as exc:  # year 1 minus five hours does not exist
        dl.local_day_of("0001-01-01T00:00:00Z", NEW_YORK_WINTER)
    assert exc.value.code == "bad_date"
    assert dl.local_day_of("9999-12-31T23:59:59Z", UTC) == date(9999, 12, 31)


# --------------------------------------------------------------------------- the engine refuses a wrong policy object


WRONG_POLICIES = [
    None,
    "garbage",
    3,
    {"approaching_days": 3},
    (3, 3, False),
    dl.ResolvedPolicy(DEFAULT_POLICY, PolicySource.BUILTIN, None),
    PolicyRecord("workspace", None, DEFAULT_POLICY),
]


@pytest.mark.parametrize("bad", WRONG_POLICIES, ids=lambda v: type(v).__name__)
@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_a_policy_that_is_not_a_policy_is_refused_for_every_state(state, archived, bad):
    with pytest.raises(ValidationError) as exc:
        deadline_status(DeadlineInput(state, archived, current_due=due_in(1)), TODAY, bad)  # type: ignore[arg-type]
    assert exc.value.code == "invalid_value" and exc.value.params["field"] == "policy"
    assert "Policy" in exc.value.detail


def test_the_refusal_of_a_resolved_policy_says_how_to_fix_the_call():
    resolved = dl.ResolvedPolicy(DEFAULT_POLICY, PolicySource.BUILTIN, None)
    with pytest.raises(ValidationError) as exc:
        deadline_status(open_item(1), TODAY, resolved)  # type: ignore[arg-type]
    assert "ResolvedPolicy.policy" in exc.value.detail
    assert deadline_status(open_item(1), TODAY, resolved.policy).policy is resolved.policy


def test_the_policy_is_checked_even_when_everything_else_is_also_wrong():
    with pytest.raises(ValidationError) as exc:
        deadline_status(DeadlineInput("bogus", current_due="nope"), "also nope", None)  # type: ignore[arg-type]
    assert exc.value.params["field"] == "policy"  # one stable answer for a broken call, wiring bugs first


def test_a_policy_subclass_is_still_a_policy_and_is_returned_unchanged():
    class Tagged(Policy):
        pass

    tagged = Tagged(1, 2, True)
    assert deadline_status(open_item(1), TODAY, tagged).policy is tagged


# --------------------------------------------------------------------------- writable range of a stored policy


@pytest.mark.parametrize(
    ("approaching", "extended", "writable"),
    [(0, 0, True), (365, 365, True), (3, 3, True), (366, 3, False), (3, 366, False), (10**9, 10**9, False)],
)
def test_in_writable_range_matches_what_checked_policy_accepts(approaching, extended, writable):
    policy = Policy(approaching, extended)
    assert policy.in_writable_range is writable
    if writable:
        assert dl.checked_policy(approaching, extended) == policy
    else:
        with pytest.raises(ValidationError):
            dl.checked_policy(approaching, extended)


# --------------------------------------------------------------------------- catalog wording


def test_one_phrase_for_the_due_date_across_the_deadline_catalog():
    """The people catalog says "מועד יעד" (due date); the statuses and flags must use the same phrase."""
    from researchmanager.i18n.he_deadlines import PART

    for key in ("approaching", "today", "overdue"):
        assert "מועד" in PART[f"deadline.status.{key}"] and "יעד" in PART[f"deadline.status.{key}"], key
    assert "מועד יעד" in PART["deadline.flag.delayed"]
    for mine, theirs in (
        ("deadline.status.approaching", "people.event.deadline_approaching"),
        ("deadline.status.overdue", "people.event.deadline_missed"),
    ):
        assert "מועד יעד" in i18n.t(mine) and "מועד יעד" in i18n.t(theirs), (mine, theirs)
    # the short form "המועד המאושר" is gone: it is always "מועד היעד המאושר"
    assert [k for k, v in PART.items() if "המועד המאושר" in v] == []


def test_completed_on_time_help_does_not_claim_more_than_the_rule_knows():
    """With no actual finish date (or no due date) the item is only "not known to be late"."""
    text = i18n.t("deadline.status.completed_on_time.help")
    assert "לא אחרי" in text  # "not after", never "by the due date" as a fact
    assert "אי אפשר לקבוע איחור" in text  # "lateness cannot be established"


# --------------------------------------------------------------------------- policy values and pure resolution


@pytest.mark.parametrize("bad", [-1, 1.5, "3", None, True, False, [3]])
def test_policy_rejects_non_integer_or_negative_thresholds(bad):
    with pytest.raises(ValidationError) as exc:
        Policy(approaching_days=bad)
    assert exc.value.code == "bad_approaching_days"
    with pytest.raises(ValidationError) as exc:
        Policy(extended_days=bad)
    assert exc.value.code == "bad_extended_days"


@pytest.mark.parametrize("bad", [1, 0, "yes", None])
def test_policy_suppress_alerts_must_be_a_bool(bad):
    with pytest.raises(ValidationError) as exc:
        Policy(suppress_alerts=bad)
    assert exc.value.code == "invalid_value"


def test_checked_policy_enforces_the_writable_range_but_policy_does_not():
    assert dl.checked_policy(0, 365, True) == Policy(0, 365, True)
    assert dl.checked_policy(365, 0) == Policy(365, 0, False)
    assert dl.checked_policy(3, 3, 1) == Policy(3, 3, True) and dl.checked_policy(3, 3, 0) == Policy(3, 3, False)
    for kwargs, code in (
        ({"approaching_days": -1, "extended_days": 3}, "bad_approaching_days"),
        ({"approaching_days": 366, "extended_days": 3}, "bad_approaching_days"),
        ({"approaching_days": 3, "extended_days": 366}, "bad_extended_days"),
        ({"approaching_days": 3, "extended_days": -1}, "bad_extended_days"),
        ({"approaching_days": 3.0, "extended_days": 3}, "bad_approaching_days"),
        ({"approaching_days": 3, "extended_days": True}, "bad_extended_days"),
        ({"approaching_days": 3, "extended_days": 3, "suppress_alerts": "no"}, "invalid_value"),
        ({"approaching_days": 3, "extended_days": 3, "suppress_alerts": 2}, "invalid_value"),
        ({"approaching_days": 3, "extended_days": 3, "suppress_alerts": 1.0}, "invalid_value"),
    ):
        with pytest.raises(ValidationError) as exc:
            dl.checked_policy(**kwargs)
        assert exc.value.code == code, kwargs
    # a row edited outside the app (>365) must still load and evaluate
    assert deadline_status(open_item(500), TODAY, Policy(1000, 1000)).status is S.APPROACHING


def rec(scope: str, scope_id: int | None, approaching: int = 5, extended: int = 5, suppress: bool = False) -> PolicyRecord:
    return PolicyRecord(scope, scope_id, Policy(approaching, extended, suppress))


def test_resolve_policy_defaults_to_the_builtin_policy_with_no_source_id():
    resolved = dl.resolve_policy()
    assert resolved == dl.ResolvedPolicy(DEFAULT_POLICY, PolicySource.BUILTIN, None)


def test_resolve_policy_precedence_task_type_project_workspace_builtin():
    task, wtype, ws = rec("task", 1, 1, 1), rec("work_type", 2, 2, 2), rec("workspace", None, 4, 4)
    chain = [None, rec("project", 30, 3, 3), rec("project", 40, 9, 9)]
    full = dl.resolve_policy(task=task, work_type=wtype, project_chain=chain, workspace=ws)
    assert (full.source, full.source_id, full.policy.approaching_days) == (PolicySource.TASK, 1, 1)
    no_task = dl.resolve_policy(work_type=wtype, project_chain=chain, workspace=ws)
    assert (no_task.source, no_task.source_id) == (PolicySource.WORK_TYPE, 2)
    no_type = dl.resolve_policy(project_chain=chain, workspace=ws)
    assert (no_type.source, no_type.source_id, no_type.policy.approaching_days) == (PolicySource.PROJECT, 30, 3)
    only_ws = dl.resolve_policy(project_chain=[None, None], workspace=ws)
    assert (only_ws.source, only_ws.source_id) == (PolicySource.WORKSPACE, None)
    assert dl.resolve_policy(project_chain=[None]).source is PolicySource.BUILTIN


def test_resolve_policy_takes_the_nearest_project_and_stops_consuming_the_chain():
    consumed = []

    def chain():
        for record in (None, rec("project", 7, 1, 1), rec("project", 8, 2, 2)):
            consumed.append(record)
            yield record

    resolved = dl.resolve_policy(project_chain=chain())
    assert resolved.source_id == 7
    assert len(consumed) == 2  # the farther ancestor was never looked at


def test_resolve_policy_overrides_all_three_values_at_once():
    # a task row equal to the defaults still wins over a workspace row: rows never merge field by field
    resolved = dl.resolve_policy(task=rec("task", 1, 3, 3, False), workspace=rec("workspace", None, 9, 9, True))
    assert resolved.policy == DEFAULT_POLICY and resolved.source is PolicySource.TASK


def test_resolve_policy_refuses_a_record_in_the_wrong_slot():
    with pytest.raises(ValueError):
        dl.resolve_policy(task=rec("project", 1))


def test_resolved_policy_changes_the_status_boundaries_in_the_engine():
    resolved = dl.resolve_policy(work_type=rec("work_type", 1, 7, 1))
    assert deadline_status(open_item(7), TODAY, resolved.policy).status is S.APPROACHING
    assert deadline_status(open_item(7), TODAY).status is S.NORMAL
    assert deadline_status(open_item(-2), TODAY, resolved.policy).status is S.EXTENDED_DELAY
    assert deadline_status(open_item(-2), TODAY).status is S.OVERDUE


def walk(start, parents) -> list[int]:
    """The chain walk, bounded so that a missing cycle guard fails the test instead of exhausting memory."""
    return list(itertools.islice(dl.iter_project_chain(start, parents.get), 25))


def test_iter_project_chain_is_nearest_first_and_cycle_safe():
    parents = {1: 2, 2: 3, 3: None}
    assert walk(1, parents) == [1, 2, 3]
    assert walk(None, parents) == []
    assert walk(99, parents) == [99]  # unknown id: just itself, then no parent
    loop = {1: 2, 2: 3, 3: 1}
    assert walk(1, loop) == [1, 2, 3]
    assert walk(2, loop) == [2, 3, 1]
    assert walk(5, {5: 5}) == [5]  # self parent
    assert walk(10, {10: 1, 1: 2, 2: 1}) == [10, 1, 2]  # a tail hanging off a loop


# --------------------------------------------------------------------------- Hebrew catalog coverage

HEBREW = re.compile(r"[֐-׿]")


def test_every_status_flag_source_and_reason_has_a_hebrew_label_and_help():
    for status in S:
        assert HEBREW.search(dl.status_label(status)) and HEBREW.search(dl.status_help(status))
    for flag in (*dl.FLAGS, "alerts_suppressed"):
        assert HEBREW.search(dl.flag_label(flag)) and HEBREW.search(dl.flag_help(flag))
    for source in PolicySource:
        assert HEBREW.search(dl.source_label(source))
    for reason in SuppressionReason:
        assert HEBREW.search(dl.suppression_label(reason))


def test_status_labels_are_distinct_so_the_ui_never_shows_two_states_alike():
    labels = [dl.status_label(s) for s in S]
    assert len(set(labels)) == len(labels)
    flags = [dl.flag_label(f) for f in (*dl.FLAGS, "alerts_suppressed")]
    assert len(set(flags)) == len(flags)
    assert len(set(labels) & set(flags)) == 0


def test_policy_source_line_names_the_source():
    line = dl.policy_source_line(dl.ResolvedPolicy(DEFAULT_POLICY, PolicySource.WORK_TYPE, 4))
    assert dl.source_label(PolicySource.WORK_TYPE) in line


def test_computed_number_and_policy_field_labels_exist():
    for key in (
        "deadline.remaining_days",
        "deadline.approved_deviation",
        "deadline.forecast_deviation",
        "deadline.actual_lateness",
        "deadline.actual_date_missing",
        "deadline.policy.approaching_days",
        "deadline.policy.extended_days",
        "deadline.policy.suppress_alerts",
        "audit.op.deadline_policy_created",
        "audit.op.deadline_policy_updated",
        "audit.op.deadline_policy_cleared",
    ):
        assert HEBREW.search(i18n.t(key)), key


@pytest.mark.parametrize(
    ("code", "params"),
    [
        ("bad_date", {"field": "current_due"}),
        ("invalid_value", {"field": "state"}),
        ("entity_not_found", {"entity": "task", "id": 3}),
        ("archived_ref", {"entity": "task", "id": 3}),
        ("bad_approaching_days", {"minimum": 0, "maximum": 365}),
        ("bad_extended_days", {"minimum": 0, "maximum": 365}),
        ("bad_policy_scope", {}),
        ("bad_policy_target", {}),
    ],
)
def test_every_error_code_this_module_raises_has_a_hebrew_message(code, params):
    message = ValidationError(code, **params).user_message()
    assert HEBREW.search(message)
    assert not re.search(r"[A-Za-z]", message)


def test_error_messages_state_the_allowed_range():
    message = ValidationError("bad_approaching_days", minimum=0, maximum=365).user_message()
    assert "0" in message and "365" in message
