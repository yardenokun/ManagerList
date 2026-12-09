"""Adversarial tests for the deadline engine and the deadline_policy store (written by an independent reviewer).

Strategy: re-derive every status, number and flag from section 16 of the spec with a tiny oracle that shares no
code with ``core/deadlines.py``; fuzz the whole state x date x threshold space; attack the date parser with
lookalike strings; build random project/task/work-type worlds and compare ``effective_policy`` and ``PolicyBook``
with an independent resolver; inject faults into the audit table to prove atomicity; hash the file of a
read-only workspace to prove reads write nothing.

Tests under "KNOWN DEFECTS" are expected to fail until the implementation is fixed.
"""

from __future__ import annotations

import copy
import itertools
import json
import pickle
import random
import re
import sqlite3
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from researchmanager import i18n
from researchmanager.core import deadlines as dl
from researchmanager.core import store
from researchmanager.core.constants import STATES
from researchmanager.core.deadlines import (
    DEFAULT_POLICY,
    DeadlineInput,
    DeadlineStatus,
    Policy,
    PolicyBook,
    PolicyRecord,
    PolicySource,
    ResolvedPolicy,
    SuppressionReason,
    checked_policy,
    clear_policy,
    deadline_status,
    effective_policy,
    get_policy,
    iter_project_chain,
    list_policies,
    parse_iso_date,
    resolve_policy,
    set_policy,
)
from researchmanager.database.connection import tx
from researchmanager.errors import ReadOnlyWorkspace, ValidationError

REPO = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 9)


def off(days: int | None, today: date = TODAY) -> date | None:
    return None if days is None else today + timedelta(days=days)


# ======================================================================================== the oracle (spec 16)
def oracle(state, archived, baseline, current, forecast, actual, appr, ext, suppress):
    """Everything the spec says, in plain arithmetic. Dates are ``date`` or None."""
    remaining = None if current is None else (current - TODAY).days
    live = (not archived) and state not in ("completed", "cancelled")
    if archived or state == "cancelled":
        status = "inactive"
    elif state == "completed":
        status = "completed_late" if (current and actual and actual > current) else "completed_on_time"
    elif remaining is None:
        status = "unscheduled"
    elif remaining > appr:
        status = "normal"
    elif remaining == 0:
        status = "today"
    elif remaining >= 1:
        status = "approaching"
    elif remaining >= -ext:
        status = "overdue"
    else:
        status = "extended_delay"
    approved = None if (current is None or baseline is None) else (current - baseline).days
    fdev = None if (current is None or forecast is None) else (forecast - current).days
    lateness = None
    if state == "completed" and actual is not None and current is not None:
        lateness = (actual - current).days
    if archived:
        reason = "archived"
    elif state == "cancelled":
        reason = "cancelled"
    elif state == "completed":
        reason = "completed"
    elif suppress:
        reason = "policy"
    else:
        reason = None
    return {
        "status": status,
        "remaining_days": remaining,
        "approved_deviation_days": approved,
        "forecast_deviation_days": fdev,
        "actual_lateness_days": lateness,
        "at_risk": bool(live and fdev is not None and fdev > 0),
        "schedule_changed": bool(baseline is not None and current != baseline),
        "delayed": bool(approved is not None and approved > 0),
        "blocked": bool(live and state == "blocked"),
        "suppression_reason": reason,
        "alerts_suppressed": reason is not None,
        "actual_date_missing": bool(state == "completed" and actual is None),
    }


def observed(result) -> dict:
    return {
        "status": result.status.value,
        "remaining_days": result.remaining_days,
        "approved_deviation_days": result.approved_deviation_days,
        "forecast_deviation_days": result.forecast_deviation_days,
        "actual_lateness_days": result.actual_lateness_days,
        "at_risk": result.at_risk,
        "schedule_changed": result.schedule_changed,
        "delayed": result.delayed,
        "blocked": result.blocked,
        "suppression_reason": None if result.suppression_reason is None else result.suppression_reason.value,
        "alerts_suppressed": result.alerts_suppressed,
        "actual_date_missing": result.actual_date_missing,
    }


# ======================================================================================== engine: fuzz vs oracle
def test_fuzz_against_the_independent_oracle():
    rng = random.Random(20261209)
    pick = lambda: rng.choice([None, *range(-10, 11)])  # noqa: E731
    for _ in range(40_000):
        state = rng.choice(STATES)
        archived = rng.random() < 0.2
        b, c, f, a = (off(pick()) for _ in range(4))
        appr, ext = rng.choice([0, 1, 2, 3, 5, 9]), rng.choice([0, 1, 2, 3, 5, 9])
        suppress = rng.random() < 0.3
        inp = DeadlineInput(state, archived, b, c, f, a)
        got = deadline_status(inp, TODAY, Policy(appr, ext, suppress))
        want = oracle(state, archived, b, c, f, a, appr, ext, suppress)
        assert observed(got) == want, (inp, appr, ext, suppress)


def test_the_same_item_gives_the_same_result_whatever_mix_of_str_and_date_is_used():
    rng = random.Random(7)
    for _ in range(3000):
        vals = [off(rng.choice([None, *range(-6, 7)])) for _ in range(4)]
        mixed = [None if v is None else (v.isoformat() if rng.random() < 0.5 else v) for v in vals]
        today = TODAY.isoformat() if rng.random() < 0.5 else TODAY
        state = rng.choice(STATES)
        a = deadline_status(DeadlineInput(state, False, *vals), TODAY)
        b = deadline_status(DeadlineInput(state, False, *mixed), today)
        assert a == b


def test_stepping_today_forward_walks_the_bands_in_order_without_gaps():
    """normal -> approaching -> today -> overdue -> extended_delay, one calendar day at a time."""
    order = ["normal", "approaching", "today", "overdue", "extended_delay"]
    for appr, ext in itertools.product([1, 2, 3, 6], [1, 2, 3, 6]):
        due = date(2027, 3, 15)
        seen = []
        for k in range(-30, 30):
            r = deadline_status(
                DeadlineInput("in_progress", current_due=due), due + timedelta(days=k), Policy(appr, ext)
            )
            seen.append((k, r.status.value, r.remaining_days))
            assert r.remaining_days == -k
        names = [s for _, s, _ in seen]
        idx = [order.index(n) for n in names]
        assert idx == sorted(idx), names
        assert set(names) == set(order)
        # band widths come straight from the thresholds
        assert names.count("approaching") == appr
        assert names.count("today") == 1
        assert names.count("overdue") == ext


def test_flags_and_suppression_do_not_depend_on_today_or_on_the_thresholds():
    rng = random.Random(11)
    for _ in range(300):
        state = rng.choice(STATES)
        archived = rng.random() < 0.2
        vals = [off(rng.choice([None, *range(-4, 5)])) for _ in range(4)]
        inp = DeadlineInput(state, archived, *vals)
        base = None
        for today_shift, appr, ext in itertools.product([-50, 0, 3, 90], [0, 3, 30], [0, 3, 30]):
            r = deadline_status(inp, TODAY + timedelta(days=today_shift), Policy(appr, ext))
            key = (r.at_risk, r.delayed, r.schedule_changed, r.blocked, r.approved_deviation_days,
                   r.forecast_deviation_days, r.actual_lateness_days, r.actual_date_missing,
                   r.alerts_suppressed, r.suppression_reason)
            base = base or key
            assert key == base


def test_a_status_is_one_of_the_enum_and_overdue_property_matches_the_two_late_statuses():
    rng = random.Random(3)
    for _ in range(2000):
        inp = DeadlineInput(rng.choice(STATES), rng.random() < 0.1, None, off(rng.choice([None, *range(-9, 9)])))
        r = deadline_status(inp, TODAY)
        assert isinstance(r.status, DeadlineStatus)
        assert r.is_overdue == (r.status.value in ("overdue", "extended_delay"))
        assert set(r.flags) <= set(dl.FLAGS)
        assert list(r.flags) == [f for f in dl.FLAGS if getattr(r, f)]


@pytest.mark.parametrize("appr", [0, 1, 3, 365])
@pytest.mark.parametrize("ext", [0, 1, 3, 365])
def test_every_boundary_pair_for_every_threshold_combination(appr, ext):
    expectations = {
        appr + 1: "normal",
        appr: "approaching" if appr >= 1 else "today",
        1: "approaching" if appr >= 1 else "normal",
        0: "today",
        -1: "overdue" if ext >= 1 else "extended_delay",
        -ext: "overdue" if ext >= 1 else "today",
        -ext - 1: "extended_delay",
    }
    for remaining, want in expectations.items():
        got = deadline_status(
            DeadlineInput("in_progress", current_due=off(remaining)), TODAY, Policy(appr, ext)
        ).status.value
        assert got == want, (appr, ext, remaining)


def test_extreme_calendar_distances_do_not_overflow():
    far = deadline_status(DeadlineInput("not_started", current_due=date.max), date.min)
    assert far.status is DeadlineStatus.NORMAL and far.remaining_days == (date.max - date.min).days
    past = deadline_status(DeadlineInput("not_started", current_due=date.min), date.max)
    assert past.status is DeadlineStatus.EXTENDED_DELAY and past.remaining_days == -(date.max - date.min).days
    same = deadline_status(DeadlineInput("not_started", current_due="9999-12-31"), "9999-12-31")
    assert same.status is DeadlineStatus.TODAY
    leap = deadline_status(DeadlineInput("not_started", current_due="2024-03-01"), "2024-02-28")
    assert leap.remaining_days == 2  # 29 February exists


def test_engine_does_not_mutate_or_depend_on_identity_of_its_input_and_is_picklable_and_hashable():
    inp = DeadlineInput("completed", False, "2026-01-01", "2026-02-01", "2026-03-01", "2026-02-05")
    snapshot = copy.deepcopy(inp)
    r1 = deadline_status(inp, "2026-12-09")
    r2 = deadline_status(copy.deepcopy(inp), "2026-12-09")
    assert inp == snapshot and r1 == r2 and hash(r1) == hash(r2)
    assert pickle.loads(pickle.dumps(r1)) == r1  # results may cross a worker boundary
    assert {r1, r2} == {r1}


# ======================================================================================== engine: date attacks
LOOKALIKE_DATES = [
    "2026-01-01\n",
    "2026-01-01 ",
    " 2026-01-01",
    "2026-01-01\x00",
    "\u200e2026-01-01",  # LRM prefix
    i18n.ltr("2026-01-01"),  # display isolate leaking back into logic
    "٢٠٢٦-٠١-٠١",  # Arabic-Indic digits
    "２０２６-０１-０１",  # full-width digits
    "2026-W01-1",  # ISO week date, 10 characters, accepted by date.fromisoformat on 3.12
    "2026-001",
    "20260101",
    "2026/01/01",
    "01/01/2026",
    "2026-1-1",
    "2026-01-1",
    "0000-01-01",
    "0001-00-01",
    "2026-02-29",
    "2026-04-31",
    "2026-13-01",
    "2026-00-10",
    "2026-01-00",
    "2026-12-32",
    "2026-01-01T00:00:00",
    "2026-01-01T",
    "תאריך",
    "null",
    "None",
    "NaN",
    "1e3",
    "-2026-01-01",
    "+2026-01-01",
]
NON_DATES = [
    20260101,
    0,
    1.5,
    float("nan"),
    True,
    False,
    b"2026-01-01",
    bytearray(b"2026-01-01"),
    ["2026-01-01"],
    ("2026-01-01",),
    {"d": 1},
    object(),
    Decimal("20260101"),
    time(12, 0),
    timedelta(days=1),
    datetime(2026, 1, 1),
    datetime(2026, 1, 1, 12, 30),
    datetime.min,
]


@pytest.mark.parametrize("bad", LOOKALIKE_DATES + NON_DATES, ids=lambda v: repr(v)[:28])
def test_parse_iso_date_refuses_every_lookalike_and_every_non_date(bad):
    with pytest.raises(ValidationError) as exc:
        parse_iso_date(bad, field="current_due")
    assert exc.value.code == "bad_date"
    assert exc.value.params["field"] == "current_due"


@pytest.mark.parametrize("bad", LOOKALIKE_DATES + NON_DATES, ids=lambda v: repr(v)[:28])
@pytest.mark.parametrize("field", ["baseline_due", "current_due", "forecast_finish", "actual_finish"])
def test_every_date_field_refuses_the_same_inputs_for_every_state(field, bad):
    for state in ("in_progress", "completed", "cancelled"):
        for archived in (False, True):
            inp = DeadlineInput(state, archived, **{field: bad})
            with pytest.raises(ValidationError) as exc:
                deadline_status(inp, TODAY)
            assert exc.value.code == "bad_date" and exc.value.params["field"] == field


@pytest.mark.parametrize("bad", LOOKALIKE_DATES + NON_DATES, ids=lambda v: repr(v)[:28])
def test_today_refuses_the_same_inputs(bad):
    with pytest.raises(ValidationError) as exc:
        deadline_status(DeadlineInput("in_progress", current_due="2026-12-09"), bad)
    assert exc.value.code == "bad_date" and exc.value.params["field"] == "today"


@pytest.mark.parametrize("good", ["0001-01-01", "2024-02-29", "9999-12-31", "2026-12-09", date.min, date.max])
def test_extreme_but_real_dates_are_accepted(good):
    assert parse_iso_date(good, field="x") == (good if isinstance(good, date) else date.fromisoformat(good))


def test_a_date_the_engine_accepts_is_one_the_store_accepts_and_round_trips():
    """The engine must never be more lenient than ``store.check_date`` for a string it accepts."""
    rng = random.Random(5)
    alphabet = "0123456789-"
    samples = [
        "".join(rng.choice(alphabet) for _ in range(rng.choice([8, 9, 10, 10, 10, 11])))
        for _ in range(20_000)
    ]
    samples += [f"{y:04d}-{m:02d}-{d:02d}" for y in (1, 1999, 2000, 2100, 9999) for m in range(0, 14) for d in range(0, 33)]
    for s in samples:
        try:
            parsed = parse_iso_date(s, field="x")
        except ValidationError:
            continue
        assert parsed.isoformat() == s
        assert store.check_date(s, field="x") == s


def test_empty_markers_mean_absent_but_other_falsy_values_do_not():
    assert parse_iso_date(None, field="x") is None
    assert parse_iso_date("", field="x") is None
    for falsy in (0, 0.0, False, b"", [], (), {}):
        with pytest.raises(ValidationError):
            parse_iso_date(falsy, field="x")
    for blank in (" ", "\t", "\n", "  "):  # whitespace is not "no date": it is garbage
        with pytest.raises(ValidationError):
            parse_iso_date(blank, field="x")


@pytest.mark.parametrize("state", ["", " ", "Completed", "COMPLETED", " completed", "completed ", "done", "archived",
                                   "in-progress", "in progress", None, 0, False, b"completed", ["completed"],
                                   ("completed",), "completed\n", "ｃompleted"])
def test_unknown_or_look_alike_execution_states_are_refused(state):
    with pytest.raises(ValidationError) as exc:
        deadline_status(DeadlineInput(state, current_due="2026-12-09"), TODAY)
    assert exc.value.code == "invalid_value" and exc.value.params["field"] == "state"


def test_the_engine_never_returns_a_result_for_a_partly_valid_input():
    """One bad value among good ones must fail the whole evaluation, never produce a half-result."""
    for field in ("baseline_due", "current_due", "forecast_finish", "actual_finish"):
        kw = {"baseline_due": "2026-01-01", "current_due": "2026-02-01", "forecast_finish": "2026-03-01",
              "actual_finish": "2026-02-02", field: "2026-02-30"}
        with pytest.raises(ValidationError):
            deadline_status(DeadlineInput("completed", **kw), TODAY)


# ======================================================================================== engine: states x statuses
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("archived", [False, True])
def test_a_missing_due_date_never_produces_a_date_status_for_any_state(state, archived):
    r = deadline_status(DeadlineInput(state, archived), TODAY)
    if archived or state == "cancelled":
        assert r.status is DeadlineStatus.INACTIVE
    elif state == "completed":
        assert r.status is DeadlineStatus.COMPLETED_ON_TIME and r.actual_date_missing
    else:
        assert r.status is DeadlineStatus.UNSCHEDULED
    assert r.remaining_days is None and not r.is_overdue


def test_completed_early_on_the_day_and_one_day_late():
    base = {"state": "completed", "current_due": "2026-06-10"}
    early = deadline_status(DeadlineInput(**base, actual_finish="2026-06-09"), TODAY)
    same = deadline_status(DeadlineInput(**base, actual_finish="2026-06-10"), TODAY)
    late = deadline_status(DeadlineInput(**base, actual_finish="2026-06-11"), TODAY)
    assert [r.status.value for r in (early, same, late)] == [
        "completed_on_time", "completed_on_time", "completed_late"]
    assert [r.actual_lateness_days for r in (early, same, late)] == [-1, 0, 1]
    for r in (early, same, late):
        assert not r.is_overdue and r.remaining_days < 0  # long past, but finished: never overdue


def test_a_completed_item_is_judged_against_current_due_even_if_baseline_would_say_otherwise():
    r = deadline_status(
        DeadlineInput("completed", baseline_due="2026-06-01", current_due="2026-06-30", actual_finish="2026-06-15"),
        TODAY)
    assert r.status is DeadlineStatus.COMPLETED_ON_TIME and r.delayed and r.schedule_changed
    r = deadline_status(
        DeadlineInput("completed", baseline_due="2026-06-30", current_due="2026-06-01", actual_finish="2026-06-15"),
        TODAY)
    assert r.status is DeadlineStatus.COMPLETED_LATE and not r.delayed and r.schedule_changed


def test_an_actual_finish_on_a_non_completed_item_changes_neither_status_nor_lateness():
    r = deadline_status(DeadlineInput("in_progress", current_due="2026-12-10", actual_finish="2027-01-01"), TODAY)
    assert r.status is DeadlineStatus.APPROACHING and r.actual_lateness_days is None
    assert not r.actual_date_missing


def test_state_changes_move_one_item_through_the_documented_statuses_and_back():
    """Concurrency of states: cancel / archive / complete / reopen the same overdue item."""
    inp = DeadlineInput("in_progress", current_due=off(-9), forecast_finish=off(-2), baseline_due=off(-20))
    live = deadline_status(inp, TODAY)
    assert (live.status, live.at_risk, live.delayed, live.alerts_suppressed) == (
        DeadlineStatus.EXTENDED_DELAY, True, True, False)
    done = deadline_status(DeadlineInput("completed", False, off(-20), off(-9), off(-2), off(-12)), TODAY)
    assert (done.status, done.at_risk, done.alerts_suppressed, done.suppression_reason) == (
        DeadlineStatus.COMPLETED_ON_TIME, False, True, SuppressionReason.COMPLETED)
    gone = deadline_status(DeadlineInput("cancelled", False, off(-20), off(-9), off(-2)), TODAY)
    assert (gone.status, gone.at_risk, gone.alerts_suppressed, gone.suppression_reason) == (
        DeadlineStatus.INACTIVE, False, True, SuppressionReason.CANCELLED)
    boxed = deadline_status(DeadlineInput("in_progress", True, off(-20), off(-9), off(-2)), TODAY)
    assert boxed.status is DeadlineStatus.INACTIVE and boxed.suppression_reason is SuppressionReason.ARCHIVED
    # history is retained for every suppressed variant
    for r in (done, gone, boxed):
        assert r.remaining_days == -9 and r.approved_deviation_days == 11 and r.forecast_deviation_days == 7
    back = deadline_status(inp, TODAY)  # restoring the live item restores the live answer
    assert back == live


def test_suppress_policy_alone_never_changes_status_or_flags():
    for state, archived in itertools.product(STATES, (False, True)):
        inp = DeadlineInput(state, archived, off(-4), off(-1), off(3), off(0))
        a = deadline_status(inp, TODAY, Policy(3, 3, False))
        b = deadline_status(inp, TODAY, Policy(3, 3, True))
        assert observed(a)["status"] == observed(b)["status"]
        assert a.flags == b.flags
        assert b.alerts_suppressed
        if not (archived or state in ("cancelled", "completed")):
            assert b.suppression_reason is SuppressionReason.POLICY and not a.alerts_suppressed


# ======================================================================================== policy values
@pytest.mark.parametrize("bad", [-1, -(2**40), 1.0, 0.0, float("nan"), "3", "", None, True, False, [3], Decimal(3)])
def test_policy_constructor_refuses_non_ints_and_negatives_for_both_thresholds(bad):
    with pytest.raises(ValidationError) as exc:
        Policy(bad, 3)
    assert exc.value.code == "bad_approaching_days"
    with pytest.raises(ValidationError) as exc:
        Policy(3, bad)
    assert exc.value.code == "bad_extended_days"


@pytest.mark.parametrize("bad", [366, 10**9, 2**63, -1, 1.0, "7", None, True])
def test_checked_policy_enforces_the_writable_range_on_both_sides(bad):
    with pytest.raises(ValidationError) as exc:
        checked_policy(bad, 3)
    assert exc.value.code == "bad_approaching_days"
    with pytest.raises(ValidationError) as exc:
        checked_policy(3, bad)
    assert exc.value.code == "bad_extended_days"


@pytest.mark.parametrize("bad", [2, -1, "yes", "", None, 1.0, 0.0, [], Decimal(0)])
def test_checked_policy_refuses_a_non_boolean_suppress_flag(bad):
    with pytest.raises(ValidationError) as exc:
        checked_policy(3, 3, bad)
    assert exc.value.code == "invalid_value"


def test_policy_is_immutable_and_replace_revalidates():
    import dataclasses

    p = Policy(3, 3)
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.approaching_days = 9  # type: ignore[misc]
    with pytest.raises(ValidationError):
        dataclasses.replace(p, approaching_days=-5)
    assert dataclasses.replace(p, suppress_alerts=True).suppress_alerts is True


def test_deadline_status_returns_the_policy_it_used_unchanged():
    p = Policy(9, 2, True)
    assert deadline_status(DeadlineInput("in_progress", current_due=off(5)), TODAY, p).policy is p
    assert deadline_status(DeadlineInput("in_progress", current_due=off(5)), TODAY).policy is DEFAULT_POLICY


# ======================================================================================== pure precedence
def rec(scope: str, scope_id: int | None, a: int = 1, e: int = 1, s: bool = False) -> PolicyRecord:
    return PolicyRecord(scope, scope_id, Policy(a, e, s), None)


def test_resolve_policy_truth_table_over_all_32_presence_combinations():
    for present in itertools.product([False, True], repeat=5):
        task, wtype, near, far, ws = present
        chain = [rec("project", 1, 1, 1) if near else None, rec("project", 2, 2, 2) if far else None]
        resolved = resolve_policy(
            task=rec("task", 9) if task else None,
            work_type=rec("work_type", 8) if wtype else None,
            project_chain=chain,
            workspace=rec("workspace", None) if ws else None,
        )
        if task:
            want = (PolicySource.TASK, 9)
        elif wtype:
            want = (PolicySource.WORK_TYPE, 8)
        elif near:
            want = (PolicySource.PROJECT, 1)
        elif far:
            want = (PolicySource.PROJECT, 2)
        elif ws:
            want = (PolicySource.WORKSPACE, None)
        else:
            want = (PolicySource.BUILTIN, None)
        assert (resolved.source, resolved.source_id) == want, present
        if want[0] is PolicySource.BUILTIN:
            assert resolved.policy is DEFAULT_POLICY


def test_resolve_policy_accepts_any_iterable_for_the_chain_and_never_reads_past_the_winner():
    pulled = []

    def gen():
        for i in range(1000):
            pulled.append(i)
            yield rec("project", i) if i == 3 else None

    assert resolve_policy(project_chain=gen()).source_id == 3
    assert pulled == [0, 1, 2, 3]
    assert resolve_policy(project_chain=iter(())).source is PolicySource.BUILTIN
    assert resolve_policy(project_chain=(None, None)).source is PolicySource.BUILTIN


def test_resolve_policy_is_keyword_only():
    with pytest.raises(TypeError):
        resolve_policy(rec("task", 1))  # type: ignore[misc]


def test_iter_project_chain_attacks():
    assert list(iter_project_chain(None, {}.get)) == []
    assert list(iter_project_chain(1, {}.get)) == [1]
    assert list(iter_project_chain(1, {1: 2, 2: 3, 3: None}.get)) == [1, 2, 3]
    assert list(iter_project_chain(1, {1: 1}.get)) == [1]
    assert list(iter_project_chain(1, {1: 2, 2: 1}.get)) == [1, 2]
    assert list(iter_project_chain(5, {5: 6, 6: 7, 7: 6}.get)) == [5, 6, 7]  # tail into a loop
    long = {i: i + 1 for i in range(1, 50_000)}  # iterative, never recursive: no RecursionError
    assert len(list(iter_project_chain(1, long.get))) == 50_000
    taken = list(itertools.islice(iter_project_chain(1, lambda i: i + 1), 5))  # lazily consumable, unbounded source
    assert taken == [1, 2, 3, 4, 5]


# ======================================================================================== catalog
def _catalog() -> dict[str, str]:
    from researchmanager.i18n.he_deadlines import PART

    return PART


def test_catalog_values_are_clean_hebrew_with_no_display_artifacts():
    for key, value in _catalog().items():
        bare = re.sub(r"\{[a-z_]+\}", "", value)
        assert re.search(r"[\u0590-\u05ff]", bare), key
        assert not re.search(r"[A-Za-z]", bare), (key, value)
        assert value == value.strip() and "  " not in value and "\n" not in value, key
        assert not any(ch in value for ch in (i18n.LRI, i18n.RLI, i18n.FSI, i18n.PDI)), key
        assert not value.endswith(" ."), key


def test_catalog_placeholders_are_exactly_the_documented_ones():
    allowed = {
        "deadline.policy.source_line": {"source"},
        "error.bad_approaching_days": {"minimum", "maximum"},
        "error.bad_extended_days": {"minimum", "maximum"},
    }
    for key, value in _catalog().items():
        assert set(re.findall(r"\{([a-z_]+)\}", value)) == allowed.get(key, set()), key


def test_every_status_flag_reason_and_source_has_label_and_help_and_all_labels_differ():
    labels = [dl.status_label(s) for s in DeadlineStatus]
    labels += [dl.flag_label(f) for f in (*dl.FLAGS, "alerts_suppressed")]
    labels += [dl.suppression_label(r) for r in SuppressionReason]
    labels += [dl.source_label(s) for s in PolicySource]
    assert all(labels)
    assert len(labels[: len(DeadlineStatus)]) == len(set(labels[: len(DeadlineStatus)]))
    flag_labels = [dl.flag_label(f) for f in (*dl.FLAGS, "alerts_suppressed")]
    assert len(set(flag_labels)) == len(flag_labels)
    assert not set(flag_labels) & {dl.status_label(s) for s in DeadlineStatus}  # a flag never reads like a status
    for s in DeadlineStatus:
        assert dl.status_help(s) != dl.status_label(s)
    for f in (*dl.FLAGS, "alerts_suppressed"):
        assert dl.flag_help(f) != dl.flag_label(f)


def test_label_helpers_accept_plain_strings_and_refuse_unknown_values():
    assert dl.status_label("overdue") == dl.status_label(DeadlineStatus.OVERDUE)
    assert dl.suppression_label("policy") == dl.suppression_label(SuppressionReason.POLICY)
    assert dl.source_label("builtin") == dl.source_label(PolicySource.BUILTIN)
    for bad in ("", "OVERDUE", "late", None, 3):
        with pytest.raises(ValueError):
            dl.status_label(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            dl.source_label(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            dl.suppression_label(bad)  # type: ignore[arg-type]


def test_user_messages_of_every_refusal_are_hebrew_and_fully_formatted():
    attempts = [
        lambda: parse_iso_date("nope", field="current_due"),
        lambda: deadline_status(DeadlineInput("bogus"), TODAY),
        lambda: checked_policy(999, 3),
        lambda: checked_policy(3, -1),
        lambda: checked_policy(3, 3, "x"),
        lambda: dl._check_target("nope", None),
        lambda: dl._check_target("task", None),
        lambda: dl._check_target("workspace", 4),
    ]
    for attempt in attempts:
        with pytest.raises(ValidationError) as exc:
            attempt()
        msg = exc.value.user_message()
        assert re.search(r"[\u0590-\u05ff]", msg) and "{" not in msg
        assert msg != i18n.t("error.unexpected"), exc.value.code


def test_module_imports_without_qt_or_network_modules():
    code = (
        "import sys, researchmanager.core.deadlines;"
        "banned = ('PySide6', 'shiboken6', 'ssl', 'http', 'urllib.request', 'requests');"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in banned or m in banned);"
        "print('BAD:' + ','.join(bad) if bad else 'CLEAN')"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=REPO, check=True)
    assert out.stdout.strip() == "CLEAN", out.stdout


# ======================================================================================== DB helpers
def add_type(session, name: str) -> int:
    return store.insert(session, "work_type", {"name": name, "name_norm": store.norm(name)}, kind="work_type")


def add_project(session, name: str, parent_id: int | None = None, work_type_id: int | None = None, **extra) -> int:
    values = {"name": name, "name_norm": store.norm(name), "parent_id": parent_id, "work_type_id": work_type_id}
    return store.insert(session, "project", {**values, **extra}, kind="project")


def add_task(session, title: str, project_id: int | None = None, work_type_id: int | None = None, **extra) -> int:
    values = {"title": title, "title_norm": store.norm(title), "project_id": project_id, "work_type_id": work_type_id}
    return store.insert(session, "task", {**values, **extra}, kind="task")


def policy_rows(session) -> list[tuple]:
    return [tuple(r) for r in session.conn.execute("SELECT * FROM deadline_policy ORDER BY id")]


def audit_rows(session) -> list[sqlite3.Row]:
    return session.conn.execute("SELECT * FROM audit_log WHERE entity_kind = 'deadline_policy' ORDER BY id").fetchall()


# ======================================================================================== DB: end to end rows
def test_every_state_of_a_real_task_row_evaluates_like_the_oracle(bare_session):
    s = bare_session
    for state in STATES:
        tid = add_task(s, f"משימה {state}", state=state, baseline_due="2026-12-01", current_due="2026-12-07",
                       forecast_finish="2026-12-12", actual_finish="2026-12-08")
        row = store.require(s.conn, "task", tid)
        got = deadline_status(DeadlineInput.from_row(row), TODAY)
        want = oracle(state, False, date(2026, 12, 1), date(2026, 12, 7), date(2026, 12, 12), date(2026, 12, 8),
                      3, 3, False)
        assert observed(got) == want, state


def test_archive_and_restore_a_real_task_keeps_state_and_restores_the_live_status(bare_session):
    s = bare_session
    tid = add_task(s, "לארכיון", state="blocked", current_due="2026-12-01", forecast_finish="2026-12-20")
    live = deadline_status(DeadlineInput.from_row(store.require(s.conn, "task", tid)), TODAY)
    assert live.status is DeadlineStatus.EXTENDED_DELAY and live.blocked and live.at_risk
    store.set_archived(s, "task", tid, True, kind="task")
    gone = deadline_status(DeadlineInput.from_row(store.require(s.conn, "task", tid)), TODAY)
    assert gone.status is DeadlineStatus.INACTIVE and not gone.blocked and not gone.at_risk
    assert gone.suppression_reason is SuppressionReason.ARCHIVED and gone.remaining_days == -8
    store.set_archived(s, "task", tid, False, kind="task")
    assert deadline_status(DeadlineInput.from_row(store.require(s.conn, "task", tid)), TODAY) == live


def test_from_row_works_for_project_rows_and_plain_mappings(bare_session):
    s = bare_session
    pid = add_project(s, "פרויקט", state="in_progress", current_due="2026-12-10", archived_at=None)
    from_db = DeadlineInput.from_row(store.require(s.conn, "project", pid))
    from_map = DeadlineInput.from_row(
        {"state": "in_progress", "archived_at": None, "baseline_due": None, "current_due": "2026-12-10",
         "forecast_finish": None, "actual_finish": None})
    assert from_db == from_map
    assert deadline_status(from_db, TODAY).status is DeadlineStatus.APPROACHING


def test_db_defaults_agree_with_the_builtin_policy(bare_session):
    s = bare_session
    s.conn.execute(
        "INSERT INTO deadline_policy (scope, scope_id, created_at, updated_at) VALUES ('workspace', NULL, 'x', 'x')")
    rec_ = get_policy(s.conn, "workspace")
    assert rec_.policy == DEFAULT_POLICY


# ======================================================================================== DB: validation attacks
SCOPE_ATTACKS = ["", " task", "task ", "TASK", "Task", "workspace\n", "work-type", "worktype", "global", "tasks",
                 "‏task", "משימה", "builtin", PolicySource.BUILTIN, None, 0, 1, b"task", ["task"], ("task",), object()]


@pytest.mark.parametrize("scope", SCOPE_ATTACKS, ids=lambda v: repr(v)[:24])
def test_unknown_scopes_are_refused_by_every_entry_point_without_writing(bare_session, scope):
    s = bare_session
    tid = add_task(s, "משימה")
    before = (policy_rows(s), len(audit_rows(s)))
    for call in (
        lambda: set_policy(s, scope, tid, 3, 3),
        lambda: set_policy(s, scope, None, 3, 3),
        lambda: clear_policy(s, scope, tid),
        lambda: clear_policy(s, scope),
        lambda: get_policy(s.conn, scope, tid),
        lambda: get_policy(s.conn, scope),
    ):
        with pytest.raises(ValidationError) as exc:
            call()
        assert exc.value.code == "bad_policy_scope"
    assert (policy_rows(s), len(audit_rows(s))) == before


@pytest.mark.parametrize("scope_id", ["1", "", 1.0, True, False, [1], (1,), b"1", Decimal(1), object()],
                         ids=lambda v: repr(v)[:24])
def test_item_scopes_need_a_real_integer_id(bare_session, scope_id):
    s = bare_session
    add_task(s, "משימה")
    for scope in ("project", "work_type", "task"):
        for call in (
            lambda: set_policy(s, scope, scope_id, 3, 3),
            lambda: clear_policy(s, scope, scope_id),
            lambda: get_policy(s.conn, scope, scope_id),
        ):
            with pytest.raises(ValidationError) as exc:
                call()
            assert exc.value.code == "bad_policy_target"
    assert policy_rows(s) == []


@pytest.mark.parametrize("scope_id", [0, 1, -1, 5, True, "1", 1.0])
def test_the_workspace_scope_refuses_any_item_id(bare_session, scope_id):
    s = bare_session
    for call in (
        lambda: set_policy(s, "workspace", scope_id, 3, 3),
        lambda: clear_policy(s, "workspace", scope_id),
        lambda: get_policy(s.conn, "workspace", scope_id),
    ):
        with pytest.raises(ValidationError) as exc:
            call()
        assert exc.value.code == "bad_policy_target"
    assert policy_rows(s) == []


@pytest.mark.parametrize("missing", [0, -1, -7, 999_999, 2**63 - 1, -(2**63)])
def test_missing_targets_in_range_of_sqlite_are_entity_not_found(bare_session, missing):
    s = bare_session
    for scope in ("project", "work_type", "task"):
        with pytest.raises(ValidationError) as exc:
            set_policy(s, scope, missing, 3, 3)
        assert exc.value.code == "entity_not_found"
    assert policy_rows(s) == []


def test_a_policy_row_for_the_workspace_cannot_be_reached_through_an_item_scope_with_id_zero(bare_session):
    """The unique index maps NULL to 0; an item scope with id 0 must not alias the workspace row."""
    s = bare_session
    set_policy(s, "workspace", None, 9, 9)
    assert get_policy(s.conn, "task", 0) is None and get_policy(s.conn, "project", 0) is None
    assert clear_policy(s, "task", 0) is False
    assert get_policy(s.conn, "workspace").policy == Policy(9, 9)


@pytest.mark.parametrize("approaching", [-1, 366, 10**6, 2**63, 3.0, "3", None, True, Decimal(3), float("inf")])
def test_set_policy_refuses_bad_thresholds_everywhere_and_a_refusal_never_touches_an_existing_row(
    bare_session, approaching
):
    s = bare_session
    tid = add_task(s, "משימה")
    set_policy(s, "task", tid, 4, 5, True)
    before = (policy_rows(s), len(audit_rows(s)))
    with pytest.raises(ValidationError) as exc:
        set_policy(s, "task", tid, approaching, 5, True)
    assert exc.value.code == "bad_approaching_days"
    with pytest.raises(ValidationError) as exc:
        set_policy(s, "task", tid, 4, approaching, True)
    assert exc.value.code == "bad_extended_days"
    assert (policy_rows(s), len(audit_rows(s))) == before


def test_scope_enum_members_work_like_their_string_values(bare_session):
    s = bare_session
    tid = add_task(s, "משימה")
    row_id = set_policy(s, PolicySource.TASK, tid, 6, 6)  # type: ignore[arg-type]
    assert get_policy(s.conn, "task", tid).row_id == row_id
    assert policy_rows(s)[0][1] == "task"
    set_policy(s, PolicySource.WORKSPACE, None, 2, 2)  # type: ignore[arg-type]
    assert get_policy(s.conn, "workspace").policy == Policy(2, 2)
    assert clear_policy(s, PolicySource.TASK, tid) is True  # type: ignore[arg-type]


def test_each_scope_checks_its_own_table_not_just_any_table(bare_session):
    s = bare_session
    ty = add_type(s, "סוג")
    pr = add_project(s, "פרויקט")
    ta = add_task(s, "משימה")
    # only ids that exist in exactly one table are used, so a wrong-table lookup would be caught
    only_task = ta + 100
    s.conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'task'", (only_task - 1,))
    ta2 = add_task(s, "משימה רחוקה")
    assert ta2 == only_task and only_task not in (ty, pr)
    for scope in ("project", "work_type"):
        with pytest.raises(ValidationError) as exc:
            set_policy(s, scope, ta2, 1, 1)
        assert exc.value.code == "entity_not_found"
    assert set_policy(s, "task", ta2, 1, 1) > 0


def test_archived_targets_are_refused_for_set_but_an_existing_policy_survives_and_still_resolves(bare_session):
    s = bare_session
    pr = add_project(s, "ארכיון")
    ta = add_task(s, "משימה בארכיון", pr)
    set_policy(s, "project", pr, 8, 8)
    set_policy(s, "task", ta, 5, 5)
    store.set_archived(s, "project", pr, True, kind="project")
    store.set_archived(s, "task", ta, True, kind="task")
    with pytest.raises(ValidationError) as exc:
        set_policy(s, "project", pr, 9, 9)
    assert exc.value.code == "archived_ref"
    with pytest.raises(ValidationError):
        set_policy(s, "task", ta, 9, 9)
    assert get_policy(s.conn, "project", pr).policy == Policy(8, 8)
    assert effective_policy(s.conn, task_id=ta).source is PolicySource.TASK
    assert clear_policy(s, "task", ta) is True  # clean-up of archived items stays possible
    store.set_archived(s, "task", ta, False, kind="task")
    set_policy(s, "task", ta, 9, 9)  # restored: writable again
    assert get_policy(s.conn, "task", ta).policy == Policy(9, 9)


# ======================================================================================== DB: read-only
def test_read_only_refusal_comes_first_and_hides_nothing_else(ro_session):
    s = ro_session
    for call in (
        lambda: set_policy(s, "workspace", None, 3, 3),
        lambda: set_policy(s, "nonsense", "x", -1, "y"),  # invalid AND read-only: read-only wins
        lambda: clear_policy(s, "workspace"),
        lambda: clear_policy(s, "nonsense", object()),
    ):
        with pytest.raises(ReadOnlyWorkspace):
            call()


def test_reads_on_a_read_only_workspace_write_nothing_at_all(ro_session):
    """Invariant 3: not a byte, not a sidecar file."""
    s = ro_session
    path = Path(s.path)
    folder = path.parent
    before_bytes = path.read_bytes()
    before_files = sorted(p.name for p in folder.iterdir())
    before_changes = s.conn.total_changes
    assert get_policy(s.conn, "workspace") is None
    assert list_policies(s.conn) == []
    assert effective_policy(s.conn).source is PolicySource.BUILTIN
    book = PolicyBook.load(s.conn)
    assert book.resolve().source is PolicySource.BUILTIN
    for bad in (lambda: get_policy(s.conn, "task", None), lambda: effective_policy(s.conn, task_id=987654)):
        with pytest.raises(ValidationError):
            bad()
    assert s.conn.total_changes == before_changes
    assert s.conn.in_transaction is False
    assert path.read_bytes() == before_bytes
    assert sorted(p.name for p in folder.iterdir()) == before_files


def test_reads_on_a_writable_session_do_not_leave_a_transaction_open_or_change_rows(bare_session):
    s = bare_session
    tid = add_task(s, "משימה")
    set_policy(s, "task", tid, 2, 2)
    changes = s.conn.total_changes
    effective_policy(s.conn, task_id=tid)
    PolicyBook.load(s.conn).resolve(task_id=tid)
    list_policies(s.conn)
    assert s.conn.total_changes == changes and s.conn.in_transaction is False


# ======================================================================================== DB: audit, idempotence, atomicity
def test_create_update_clear_audit_rows_say_exactly_what_changed(bare_session):
    s = bare_session
    tid = add_task(s, "משימה")
    rid = set_policy(s, "task", tid, 5, 6, False, reason="סיבה ראשונה")
    set_policy(s, "task", tid, 5, 6, True, reason="השתקה")  # only suppress changes
    set_policy(s, "task", tid, 7, 6, True)  # only approaching changes
    assert clear_policy(s, "task", tid, reason="ניקוי") is True
    rows = audit_rows(s)
    assert [r["operation"] for r in rows] == [
        "deadline_policy_created", "deadline_policy_updated", "deadline_policy_updated", "deadline_policy_cleared"]
    assert {r["entity_id"] for r in rows} == {rid}
    assert [r["reason"] for r in rows] == ["סיבה ראשונה", "השתקה", None, "ניקוי"]
    created, upd1, upd2, cleared = (json.loads(r["changes_json"]) for r in rows)
    assert created["approaching_days"] == [None, 5] and created["extended_days"] == [None, 6]
    assert created["scope"] == [None, "task"]
    assert upd1 == {"suppress_alerts": [0, 1]}
    assert upd2 == {"approaching_days": [5, 7]}
    assert cleared["approaching_days"] == [7, None] and cleared["suppress_alerts"] == [1, None]
    assert all(r["actor_label"] == s.actor for r in rows)
    for op in {r["operation"] for r in rows}:
        assert i18n.has_key(f"audit.op.{op}")


def test_idempotence_same_values_many_times_is_one_row_one_audit_and_a_stable_timestamp(bare_session):
    s = bare_session
    tid = add_task(s, "משימה")
    first = set_policy(s, "task", tid, 4, 4, False, reason="x")
    snap = policy_rows(s)
    for _ in range(5):
        assert set_policy(s, "task", tid, 4, 4, False, reason="אחר") == first
        assert set_policy(s, "task", tid, 4, 4, 0) == first  # int 0 means False: still no change
    assert policy_rows(s) == snap  # updated_at untouched
    assert len(audit_rows(s)) == 1
    # A -> B -> A is three audit rows, never collapsed
    set_policy(s, "task", tid, 9, 9)
    set_policy(s, "task", tid, 4, 4)
    assert [r["operation"] for r in audit_rows(s)] == ["deadline_policy_created"] + ["deadline_policy_updated"] * 2
    assert len(policy_rows(s)) == 1


def test_clear_then_set_again_creates_a_new_row_and_audits_a_creation(bare_session):
    s = bare_session
    first = set_policy(s, "workspace", None, 6, 6)
    assert clear_policy(s, "workspace") is True
    assert clear_policy(s, "workspace") is False
    second = set_policy(s, "workspace", None, 6, 6)
    assert second != first  # AUTOINCREMENT: ids are never recycled
    assert [r["operation"] for r in audit_rows(s)] == [
        "deadline_policy_created", "deadline_policy_cleared", "deadline_policy_created"]


@pytest.mark.parametrize(
    "reason",
    ["נימוק", "עִבְרִית בְּנִקּוּד", "מקף‏ ‎ שמאל", i18n.ltr("C:\\data\\שלום"), "אמוג׳י 🙂", "a" * 5000],
)
def test_hebrew_and_odd_reasons_round_trip_into_the_audit_row_verbatim(bare_session, reason):
    s = bare_session
    set_policy(s, "workspace", None, 2, 2, reason=reason)
    assert audit_rows(s)[0]["reason"] == reason


FAULT = "CREATE TRIGGER fault_audit BEFORE INSERT ON audit_log WHEN NEW.reason = 'boom' BEGIN SELECT RAISE(ABORT, 'forced'); END"


def test_a_database_fault_while_auditing_rolls_back_create_update_and_clear(bare_session):
    s = bare_session
    tid = add_task(s, "משימה")
    set_policy(s, "task", tid, 4, 4, False)
    base = (policy_rows(s), len(audit_rows(s)))
    s.conn.execute(FAULT)
    other = add_task(s, "אחרת")
    with pytest.raises(sqlite3.Error):
        set_policy(s, "task", other, 9, 9, reason="boom")  # create path
    assert (policy_rows(s), len(audit_rows(s))) == base
    with pytest.raises(sqlite3.Error):
        set_policy(s, "task", tid, 9, 9, True, reason="boom")  # update path
    assert (policy_rows(s), len(audit_rows(s))) == base
    with pytest.raises(sqlite3.Error):
        clear_policy(s, "task", tid, reason="boom")  # clear path
    assert (policy_rows(s), len(audit_rows(s))) == base
    assert s.conn.in_transaction is False
    # the session is healthy afterwards
    set_policy(s, "task", other, 9, 9)
    assert get_policy(s.conn, "task", other).policy == Policy(9, 9)


def test_a_failed_nested_call_rolls_back_only_itself_inside_a_callers_transaction(bare_session):
    s = bare_session
    tid = add_task(s, "משימה")
    s.conn.execute(FAULT)
    with tx(s.conn):
        set_policy(s, "workspace", None, 1, 1)
        with pytest.raises(sqlite3.Error):
            set_policy(s, "task", tid, 9, 9, reason="boom")
        with pytest.raises(ValidationError):
            set_policy(s, "task", tid, 999, 9)
        set_policy(s, "workspace", None, 2, 2)
    assert [r[1:3] for r in policy_rows(s)] == [("workspace", None)]
    assert get_policy(s.conn, "workspace").policy == Policy(2, 2)
    assert [r["operation"] for r in audit_rows(s)] == ["deadline_policy_created", "deadline_policy_updated"]


def test_everything_in_a_callers_transaction_disappears_together_on_failure(bare_session):
    s = bare_session
    tid = add_task(s, "משימה")
    with pytest.raises(RuntimeError), tx(s.conn):
        set_policy(s, "workspace", None, 1, 1)
        set_policy(s, "task", tid, 2, 2)
        clear_policy(s, "workspace")
        raise RuntimeError("caller failed after three calls")
    assert policy_rows(s) == [] and audit_rows(s) == []


# ======================================================================================== DB: bypasses
def raw_policy(conn, scope, scope_id, a, e, sup=0):
    conn.execute(
        "INSERT INTO deadline_policy (scope, scope_id, approaching_days, extended_days, suppress_alerts, created_at,"
        " updated_at) VALUES (?,?,?,?,?, 'x', 'x')", (scope, scope_id, a, e, sup))


def test_rows_written_outside_the_app_with_huge_thresholds_still_load_and_evaluate(bare_session):
    s = bare_session
    tid = add_task(s, "משימה")
    raw_policy(s.conn, "task", tid, 10**9, 10**9, 1)
    resolved = effective_policy(s.conn, task_id=tid)
    assert resolved.policy == Policy(10**9, 10**9, True)
    assert list_policies(s.conn)[0].policy.approaching_days == 10**9
    assert PolicyBook.load(s.conn).resolve(task_id=tid).policy.extended_days == 10**9
    r = deadline_status(DeadlineInput("in_progress", current_due=off(10**6)), TODAY, resolved.policy)
    assert r.status is DeadlineStatus.APPROACHING and r.alerts_suppressed
    with pytest.raises(ValidationError):  # but the app will not write such a value
        set_policy(s, "task", tid, 10**9, 10**9, True)
    set_policy(s, "task", tid, 3, 3)  # and can repair it
    assert effective_policy(s.conn, task_id=tid).policy == Policy(3, 3, False)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO deadline_policy (scope, scope_id, created_at, updated_at) VALUES ('workspace', 1, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, created_at, updated_at) VALUES ('task', NULL, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, created_at, updated_at) VALUES ('team', 1, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, approaching_days, created_at, updated_at)"
        " VALUES ('task', 1, -1, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, suppress_alerts, created_at, updated_at)"
        " VALUES ('task', 1, 2, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, extended_days, created_at, updated_at)"
        " VALUES ('task', 1, 'abc', 'x', 'x')",
    ],
)
def test_the_table_refuses_illegal_rows_so_the_loader_never_meets_them(bare_session, sql):
    with pytest.raises(sqlite3.IntegrityError):
        bare_session.conn.execute(sql)


def test_orphaned_policies_of_hard_deleted_items_are_visible_cleanable_and_never_inherited(bare_session):
    s = bare_session
    tid = add_task(s, "זמנית")
    set_policy(s, "task", tid, 9, 9)
    s.conn.execute("DELETE FROM task WHERE id = ?", (tid,))
    assert get_policy(s.conn, "task", tid) is not None  # orphan remains
    with pytest.raises(ValidationError) as exc:
        effective_policy(s.conn, task_id=tid)
    assert exc.value.code == "entity_not_found"
    newer = add_task(s, "חדשה")
    assert newer != tid
    assert effective_policy(s.conn, task_id=newer).source is PolicySource.BUILTIN
    assert clear_policy(s, "task", tid) is True and list_policies(s.conn) == []


def test_a_project_archived_after_children_were_given_policies_still_passes_its_policy_down(bare_session):
    s = bare_session
    top = add_project(s, "עליון")
    mid = add_project(s, "אמצע", top)
    set_policy(s, "project", top, 11, 12)
    store.set_archived(s, "project", top, True, kind="project")
    r = effective_policy(s.conn, project_id=mid)
    assert (r.source, r.source_id, r.policy) == (PolicySource.PROJECT, top, Policy(11, 12))


# ======================================================================================== DB: random world vs resolver
class World:
    """Random but valid world; the independent resolver below shares no code with the module under test."""

    def __init__(self, session, seed: int) -> None:
        rng = random.Random(seed)
        s = session
        self.types: list[int] = []
        self.projects: dict[int, dict] = {}
        self.tasks: dict[int, dict] = {}
        self.pol: dict[tuple[str, int | None], tuple[int, int, bool]] = {}
        with tx(s.conn):
            self.types = [add_type(s, f"סוג {i}") for i in range(5)]
            for i in range(45):
                parent = rng.choice([None, *self.projects]) if rng.random() < 0.85 else None
                wt = rng.choice([None, *self.types])
                pid = add_project(s, f"פרויקט {i}", parent, wt)
                self.projects[pid] = {"parent_id": parent, "work_type_id": wt}
            for i in range(45):
                pr = rng.choice([None, *self.projects])
                wt = rng.choice([None, *self.types])
                tid = add_task(s, f"משימה {i}", pr, wt)
                self.tasks[tid] = {"project_id": pr, "work_type_id": wt}
            keys: list[tuple[str, int | None]] = [("workspace", None)]
            keys += [("project", p) for p in self.projects]
            keys += [("work_type", t_) for t_ in self.types]
            keys += [("task", t_) for t_ in self.tasks]
            for key in keys:
                if rng.random() < (0.5 if key[0] == "workspace" else 0.22):
                    val = (rng.randint(0, 20), rng.randint(0, 20), rng.random() < 0.3)
                    self.pol[key] = val
                    raw_policy(s.conn, key[0], key[1], val[0], val[1], int(val[2]))
        self.rng = rng

    def resolve(self, task_id=None, project_id=None, work_type_id=None):
        if task_id is not None:
            task = self.tasks[task_id]
            project_id = task["project_id"] if project_id is None else project_id
            work_type_id = task["work_type_id"] if work_type_id is None else work_type_id
        elif project_id is not None and work_type_id is None:
            work_type_id = self.projects[project_id]["work_type_id"]
        if task_id is not None and ("task", task_id) in self.pol:
            return "task", task_id, self.pol[("task", task_id)]
        if work_type_id is not None and ("work_type", work_type_id) in self.pol:
            return "work_type", work_type_id, self.pol[("work_type", work_type_id)]
        node = project_id
        while node is not None:
            if ("project", node) in self.pol:
                return "project", node, self.pol[("project", node)]
            node = self.projects[node]["parent_id"]
        if ("workspace", None) in self.pol:
            return "workspace", None, self.pol[("workspace", None)]
        return "builtin", None, (3, 3, False)


def shape(resolved: ResolvedPolicy):
    p = resolved.policy
    return resolved.source.value, resolved.source_id, (p.approaching_days, p.extended_days, p.suppress_alerts)


@pytest.mark.parametrize("seed", range(6))
def test_effective_policy_and_policybook_agree_with_the_independent_resolver_on_random_worlds(bare_session, seed):
    w = World(bare_session, seed)
    conn = bare_session.conn
    book = PolicyBook.load(conn)
    for tid, row in w.tasks.items():
        want = w.resolve(task_id=tid)
        assert shape(effective_policy(conn, task_id=tid)) == want, ("task", tid)
        assert shape(book.resolve(task_id=tid, project_id=row["project_id"], work_type_id=row["work_type_id"])) == want
    for pid, row in w.projects.items():
        want = w.resolve(project_id=pid)
        assert shape(effective_policy(conn, project_id=pid)) == want, ("project", pid)
        assert shape(book.resolve(project_id=pid, work_type_id=row["work_type_id"])) == want
    for wt in w.types:
        want = w.resolve(work_type_id=wt)
        assert shape(effective_policy(conn, work_type_id=wt)) == want, ("type", wt)
        assert shape(book.resolve(work_type_id=wt)) == want
    # explicit overrides
    for _ in range(150):
        tid = w.rng.choice([None, *w.tasks])
        pid = w.rng.choice([None, *w.projects])
        wt = w.rng.choice([None, *w.types])
        want = w.resolve(tid, pid, wt)
        assert shape(effective_policy(conn, tid, pid, wt)) == want, (tid, pid, wt)
    assert shape(effective_policy(conn)) == w.resolve()


def test_a_1500_level_deep_chain_resolves_without_recursion_and_finds_the_root_policy(bare_session):
    s = bare_session
    ids: list[int] = []
    with tx(s.conn):
        for i in range(1500):
            ids.append(add_project(s, f"עומק {i}", ids[-1] if ids else None))
    set_policy(s, "project", ids[0], 17, 18)
    r = effective_policy(s.conn, project_id=ids[-1])
    assert (r.source, r.source_id, r.policy) == (PolicySource.PROJECT, ids[0], Policy(17, 18))
    book = PolicyBook.load(s.conn)
    assert book.resolve(project_id=ids[-1]).source_id == ids[0]


def test_a_two_project_loop_and_its_tail_terminate_and_fall_through_to_the_workspace(bare_session):
    s = bare_session
    a, b = add_project(s, "א"), add_project(s, "ב")
    tail = add_project(s, "זנב", a)
    s.conn.execute("DROP TRIGGER project_no_cycle")
    s.conn.execute("UPDATE project SET parent_id = ? WHERE id = ?", (b, a))
    s.conn.execute("UPDATE project SET parent_id = ? WHERE id = ?", (a, b))
    used = {"n": 0}

    def budget() -> int:  # every SQL VM step counts: a runaway walk fails the test instead of hanging the suite
        used["n"] += 1
        return 1 if used["n"] > 200_000 else 0

    s.conn.set_progress_handler(budget, 1)
    try:
        set_policy(s, "workspace", None, 4, 4)
        for pid in (a, b, tail):
            assert effective_policy(s.conn, project_id=pid).source is PolicySource.WORKSPACE
        set_policy(s, "project", b, 6, 6)
        for pid in (a, b, tail):
            assert effective_policy(s.conn, project_id=pid).source_id == b
    finally:
        s.conn.set_progress_handler(None, 0)


# ======================================================================================== KNOWN DEFECTS
@pytest.mark.parametrize("huge", [2**63, 2**64, 10**30, -(2**63) - 1])
def test_DEFECT_ids_beyond_sqlite_integer_range_leak_overflowerror_instead_of_a_validation_error(bare_session, huge):
    """Every other bad id is a ValidationError; an id that does not fit in 64 bits must be one too
    (``entity_not_found``/``bad_policy_target``), never a raw ``OverflowError`` from the sqlite3 binding."""
    s = bare_session
    calls = [
        lambda: set_policy(s, "task", huge, 3, 3),
        lambda: set_policy(s, "project", huge, 3, 3),
        lambda: set_policy(s, "work_type", huge, 3, 3),
        lambda: clear_policy(s, "task", huge),
        lambda: get_policy(s.conn, "project", huge),
        lambda: effective_policy(s.conn, task_id=huge),
        lambda: effective_policy(s.conn, project_id=huge),
        lambda: effective_policy(s.conn, work_type_id=huge),
    ]
    for call in calls:
        try:
            call()
        except ValidationError:
            continue
        except Exception as exc:  # noqa: BLE001
            pytest.fail(f"raw {type(exc).__name__} leaked: {exc}")
        # get_policy/clear_policy may legitimately return None/False for an id that cannot exist


def test_DEFECT_policybook_resolve_with_only_a_project_id_disagrees_with_effective_policy(bare_session):
    """The module promises the book 'always agrees with effective_policy'. ``effective_policy(project_id=P)``
    consults P's own work-type policy; ``PolicyBook.resolve(project_id=P)`` silently skips that layer."""
    s = bare_session
    ty = add_type(s, "סוג עם ספים")
    pr = add_project(s, "פרויקט מסוג", work_type_id=ty)
    set_policy(s, "work_type", ty, 9, 9)
    from_db = effective_policy(s.conn, project_id=pr)
    assert from_db.source is PolicySource.WORK_TYPE
    assert PolicyBook.load(s.conn).resolve(project_id=pr) == from_db


def test_DEFECT_policybook_resolve_with_only_a_task_id_ignores_the_tasks_project_and_type(bare_session):
    """Same promise, task flavour: a task row names its project and type; ``effective_policy(task_id=T)`` uses
    them, ``PolicyBook.resolve(task_id=T)`` returns the workspace/built-in policy instead."""
    s = bare_session
    pr = add_project(s, "פרויקט")
    ta = add_task(s, "משימה", pr)
    set_policy(s, "project", pr, 9, 9)
    from_db = effective_policy(s.conn, task_id=ta)
    assert from_db.source is PolicySource.PROJECT
    assert PolicyBook.load(s.conn).resolve(task_id=ta) == from_db


@pytest.mark.parametrize("state", ["in_progress", "completed", "cancelled"])
@pytest.mark.parametrize(
    "bad_policy",
    [None, "garbage", 3, {"approaching_days": 3}, ResolvedPolicy(DEFAULT_POLICY, PolicySource.BUILTIN, None)],
    ids=["none", "str", "int", "dict", "resolved"],
)
def test_DEFECT_a_result_never_carries_a_policy_that_is_not_a_policy(state, bad_policy):
    """``effective_policy`` returns a ``ResolvedPolicy`` (not a ``Policy``): passing it straight to the engine is the
    obvious wiring slip. For a live item it blows up with an incidental AttributeError, but for completed/cancelled
    (and archived) items the engine silently returns a ``DeadlineResult`` whose ``.policy`` is the wrong object. The
    engine validates every other input strictly (dates, state), so a wrong policy must be refused for every state."""
    try:
        result = deadline_status(DeadlineInput(state, current_due="2026-12-10"), TODAY, bad_policy)
    except Exception:  # noqa: BLE001  raising is acceptable; returning garbage is not
        return
    assert isinstance(result.policy, Policy), f"result.policy is {type(result.policy).__name__}"
