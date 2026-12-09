"""Pure progress engine: spec examples, every rule, every issue code, catalog and deterministic properties."""

from __future__ import annotations

import ast
import dataclasses
import inspect
import math
import random
import re
import sys
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest
from helpers_progress import done_task, manual_task, node, open_task, step, steps_from, task

from researchmanager.core import progress as engine
from researchmanager.core.constants import PROGRESS_MODES, PROJECT_WEIGHTING, STATES
from researchmanager.core.progress import (
    ISSUE_CODES,
    ISSUE_KINDS,
    ISSUES,
    MILESTONE_STATES,
    Basis,
    MilestoneInput,
    ProjectNode,
    ProjectProgress,
    StageInput,
    StepInput,
    TaskInput,
    aggregate_detail_lines,
    aggregate_progress,
    basis_label,
    denominator_text,
    issue_message,
    issue_messages,
    milestone_detail_lines,
    milestone_progress,
    project_progress,
    stage_detail_lines,
    stage_progress,
    task_progress,
)
from researchmanager.i18n import has_key, t
from researchmanager.i18n.he import STRINGS
from researchmanager.i18n.he_progress import PART

NAN = math.nan
INF = math.inf
OPEN_STARTED = ("in_progress", "waiting", "blocked", "on_hold")


# ============================================================================== task: spec examples
@pytest.mark.parametrize("mode", ["equal_steps", "auto"])
def test_equal_steps_three_of_five_is_sixty_percent(mode):
    result = task_progress(task(1, "in_progress", mode, "dddoo"))
    assert result.percent == 60.0
    assert result.basis is Basis.EQUAL_STEPS
    assert (result.numerator, result.denominator) == (3.0, 5.0)
    assert result.partial is False
    assert result.issues == ()


@pytest.mark.parametrize("mode", ["equal_steps", "auto"])
def test_adding_five_unfinished_steps_gives_thirty_percent(mode):
    result = task_progress(task(1, "in_progress", mode, "dddoo" + "ooooo"))
    assert result.percent == 30.0
    assert (result.numerator, result.denominator) == (3.0, 10.0)


def test_weighted_example_with_partial_fractions():
    steps = [
        step("done", weight=1),
        step("open", fraction=0.5, weight=2),
        step("open", fraction=0.0, weight=3),
        step("open", fraction=0.25, weight=4),
    ]
    result = task_progress(task(1, "in_progress", "weighted_steps", steps))
    assert result.percent == 30.0  # 100 * (1*1 + 2*0.5 + 3*0 + 4*0.25) / 10
    assert result.basis is Basis.WEIGHTED_STEPS
    assert (result.numerator, result.denominator) == (3.0, 10.0)
    assert result.partial is True
    assert result.issues == ()


def test_weighted_with_whole_steps_only_is_not_partial():
    result = task_progress(
        task(1, "in_progress", "weighted_steps", [step("done", weight=2), step("open", weight=3)])
    )
    assert result.percent == 40.0
    assert result.partial is False


def test_weighted_all_done_is_exactly_one_hundred_even_with_awkward_weights():
    steps = [step("done", weight=w) for w in (0.1, 0.2, 0.7, 1.1)]
    result = task_progress(task(1, "in_progress", "weighted_steps", steps))
    assert result.percent == 100.0 and result.numerator == result.denominator


def test_weighted_equal_weights_matches_equal_mode():
    steps = [step("done", weight=1)] * 3 + [step("open", weight=1)] * 2
    weighted = task_progress(task(1, "in_progress", "weighted_steps", steps))
    assert weighted.percent == task_progress(task(1, "in_progress", "equal_steps", steps)).percent == 60.0


def test_percent_equals_hundred_times_numerator_over_denominator():
    for result in (
        task_progress(task(1, "in_progress", "equal_steps", "ddooooo")),
        task_progress(
            task(1, "in_progress", "weighted_steps", [step("done", weight=3), step("open", 0.3, 7)])
        ),
    ):
        assert result.percent == pytest.approx(100 * result.numerator / result.denominator)


# ====================================================================================== task: steps
@pytest.mark.parametrize(
    ("spec", "percent", "denominator"),
    [
        ("ddn", 100.0, 2.0),  # a not-applicable step leaves the denominator
        ("dnn", 100.0, 1.0),
        ("onn", 0.0, 1.0),
        ("ddx", 100.0, 2.0),  # a removed open step stops counting
        ("oy", 0.0, 1.0),  # a removed DONE step stops counting too (scope change, not progress)
        ("dyx", 100.0, 1.0),
        ("ddoox", 50.0, 4.0),
    ],
)
def test_na_and_removed_steps_never_count(spec, percent, denominator):
    result = task_progress(task(1, "in_progress", "equal_steps", spec))
    assert (result.percent, result.denominator) == (percent, denominator)


def test_na_and_removed_steps_are_ignored_by_weights_and_their_missing_weights_are_no_issue():
    steps = [
        step("done", weight=1),
        step("open", weight=3),
        step("na"),  # no weight, but not applicable
        step("open", removed=True),  # no weight, but removed
        step("done", weight=50, removed=True),
    ]
    result = task_progress(task(1, "in_progress", "weighted_steps", steps))
    assert result.percent == 25.0
    assert result.issues == ()


def test_equal_mode_counts_only_fully_done_steps_and_reports_ignored_fractions():
    result = task_progress(task(1, "in_progress", "equal_steps", [step("done"), step("open", fraction=0.5)]))
    assert result.percent == 50.0
    assert result.issues == ("step_fraction_ignored",)
    assert result.partial is False


def test_auto_mode_picks_equal_steps_when_a_step_applies_else_binary():
    with_steps = task_progress(task(1, "in_progress", "auto", "do"))
    assert with_steps.basis is Basis.EQUAL_STEPS and with_steps.percent == 50.0
    for spec in ("", "nnn", "xx", "nx"):
        result = task_progress(task(1, "in_progress", "auto", spec))
        assert result.basis is Basis.BINARY and result.percent == 0.0 and result.issues == ()
    assert task_progress(task(1, "completed", "auto", "")).percent == 100.0


def test_binary_mode_ignores_steps():
    assert task_progress(task(1, "in_progress", "binary", "ddd")).percent == 0.0
    assert task_progress(task(1, "completed", "binary", "ooo")).percent == 100.0
    assert task_progress(task(1, "in_progress", "binary", "ddd")).numerator is None


# ============================================================================= task: weighted rules
def test_missing_step_weight_defaults_to_one_and_is_reported():
    result = task_progress(task(1, "in_progress", "weighted_steps", [step("done"), step("open", weight=3)]))
    assert result.percent == 25.0  # weights (1, 3)
    assert result.issues == ("step_weight_missing",)


@pytest.mark.parametrize("bad", [0, -2, -0.5, NAN, INF, -INF, "heavy"])
def test_invalid_step_weight_defaults_to_one_and_is_reported(bad):
    result = task_progress(
        task(1, "in_progress", "weighted_steps", [step("done", weight=bad), step("open", weight=1)])
    )
    assert result.percent == 50.0
    assert result.issues == ("step_weight_invalid",)


@pytest.mark.parametrize("bad", [1.0, 1.5, -0.1, NAN, INF])
def test_invalid_open_step_fraction_earns_no_credit_and_is_reported(bad):
    result = task_progress(
        task(
            1, "in_progress", "weighted_steps", [step("done", weight=1), step("open", fraction=bad, weight=1)]
        )
    )
    assert result.percent == 50.0
    assert result.issues == ("step_fraction_invalid",)
    assert result.partial is False


@pytest.mark.parametrize("bad", [0.0, 0.5, NAN])
def test_done_step_with_contradicting_fraction_counts_as_done_and_is_reported(bad):
    result = task_progress(task(1, "in_progress", "weighted_steps", [step("done", fraction=bad, weight=1)]))
    assert result.percent == 100.0
    assert result.issues == ("open_at_full_progress", "step_fraction_invalid")


def test_weighted_partial_only_when_a_valid_fraction_is_between_zero_and_one():
    for fraction, partial in [(0.0, False), (0.5, True), (0.999, True)]:
        result = task_progress(
            task(1, "in_progress", "weighted_steps", [step("open", fraction, 1), step("open", 0, 1)])
        )
        assert result.partial is partial
        assert result.percent == pytest.approx(100 * fraction / 2)


# ========================================================================== task: zero denominators
@pytest.mark.parametrize("mode", ["equal_steps", "weighted_steps"])
@pytest.mark.parametrize("spec", ["", "n", "nnn", "x", "xy", "nxy"])
def test_step_mode_without_applicable_steps_falls_back_to_binary_and_reports(mode, spec):
    open_result = task_progress(task(1, "in_progress", mode, spec))
    assert (open_result.percent, open_result.basis) == (0.0, Basis.BINARY)
    assert open_result.issues == ("no_applicable_steps",)
    assert open_result.numerator is None and open_result.denominator is None
    done_result = task_progress(task(1, "completed", mode, spec))
    assert (done_result.percent, done_result.basis) == (100.0, Basis.BINARY)
    assert done_result.issues == ("no_applicable_steps",)


# ===================================================================================== task: manual
@pytest.mark.parametrize("value", [0, 0.0, -0.0, 0.001, 37.5, 99.999, 100, 100.0])
def test_manual_accepts_the_closed_interval_0_to_100(value):
    result = task_progress(manual_task(1, value))
    assert result.percent == float(value)
    assert result.basis is Basis.MANUAL
    assert result.issues in ((), ("open_at_full_progress",))
    assert result.numerator is None and result.denominator is None


@pytest.mark.parametrize("value", [-0.0001, -1, 100.0001, 101, 1e9, NAN, INF, -INF, "50"])
def test_manual_out_of_bounds_is_not_available_and_reported(value):
    result = task_progress(manual_task(1, value))
    assert result.percent is None
    assert result.basis is Basis.MANUAL
    assert result.issues == ("manual_out_of_range",)


def test_manual_missing_is_not_available_never_zero():
    result = task_progress(manual_task(1, None))
    assert result.percent is None and result.issues == ("manual_missing",)


# ============================================================================ task: status override
def test_completed_binary_task_is_one_hundred():
    result = task_progress(done_task(1))
    assert (result.percent, result.basis, result.issues) == (100.0, Basis.BINARY, ())


def test_completed_task_with_all_steps_done_keeps_its_step_basis():
    result = task_progress(task(1, "completed", "equal_steps", "ddddd"))
    assert (result.percent, result.basis, result.numerator, result.denominator) == (
        100.0,
        Basis.EQUAL_STEPS,
        5.0,
        5.0,
    )
    assert result.issues == ()


def test_completed_task_with_open_steps_is_one_hundred_by_status_and_reports_the_contradiction():
    result = task_progress(task(1, "completed", "equal_steps", "dddoo"))
    assert (result.percent, result.basis) == (100.0, Basis.COMPLETED)
    assert result.numerator is None and result.denominator is None and result.partial is False
    assert result.issues == ("completed_open_steps",)


def test_completed_weighted_task_with_partial_step_is_reported_but_not_corrected():
    steps = [step("done", weight=1), step("open", fraction=0.9, weight=1)]
    result = task_progress(task(1, "completed", "weighted_steps", steps))
    assert (result.percent, result.basis, result.issues) == (
        100.0,
        Basis.COMPLETED,
        ("completed_open_steps",),
    )


def test_completed_manual_task_rules():
    full = task_progress(manual_task(1, 100, "completed"))
    assert (full.percent, full.basis, full.issues) == (100.0, Basis.MANUAL, ())
    missing = task_progress(manual_task(1, None, "completed"))
    assert (missing.percent, missing.basis, missing.issues) == (100.0, Basis.COMPLETED, ())
    below = task_progress(manual_task(1, 40, "completed"))
    assert (below.percent, below.basis, below.issues) == (
        100.0,
        Basis.COMPLETED,
        ("completed_manual_below_full",),
    )
    invalid = task_progress(manual_task(1, 140, "completed"))
    assert (invalid.percent, invalid.issues) == (100.0, ("manual_out_of_range",))


def test_completed_task_can_have_several_contradictions_in_canonical_order():
    both = task_progress(task(1, "completed", "manual", "do", manual_percent=40))
    assert both.issues == ("completed_open_steps", "completed_manual_below_full")


def test_completed_with_only_inapplicable_open_steps_is_not_a_contradiction():
    assert task_progress(task(1, "completed", "equal_steps", "ddnx")).issues == ()


@pytest.mark.parametrize("mode", PROGRESS_MODES)
def test_cancelled_task_is_excluded_from_active_work_progress(mode):
    result = task_progress(task(1, "cancelled", mode, "ddo", manual_percent=NAN))
    assert result.percent is None  # never 0 (would drag an average down) and never 100
    assert result.basis is Basis.CANCELLED
    assert (result.numerator, result.denominator, result.partial, result.issues) == (None, None, False, ())
    assert task_progress(task(1, "cancelled", mode, "ddo", archived=True)).percent is None


def test_reopen_recomputes_from_the_steps_and_has_no_memory():
    steps = steps_from("dddoo")
    completed = task_progress(task(1, "completed", "equal_steps", steps))
    reopened = task_progress(task(1, "in_progress", "equal_steps", steps))
    assert (completed.percent, reopened.percent) == (100.0, 60.0)
    assert reopened.issues == () and reopened.basis is Basis.EQUAL_STEPS
    # completing and reopening again: the engine is stateless, the results are identical
    assert task_progress(task(1, "completed", "equal_steps", steps)) == completed
    assert task_progress(task(1, "in_progress", "equal_steps", steps)) == reopened
    # a task reopened after being fully done shows the (reportable) "all done but not completed" situation
    all_done = task_progress(task(1, "in_progress", "equal_steps", "ddd"))
    assert all_done.percent == 100.0 and all_done.issues == ("open_at_full_progress",)
    # a reopened task that gained new steps drops below 100 without any special case
    assert task_progress(task(1, "in_progress", "equal_steps", "dddoo")).percent == 60.0


def test_archived_flag_does_not_change_the_progress_of_the_task_itself():
    assert task_progress(task(1, "in_progress", "equal_steps", "do", archived=True)) == task_progress(
        task(1, "in_progress", "equal_steps", "do")
    )


# ============================================================================= task: contradictions
@pytest.mark.parametrize(
    "candidate",
    [
        task(1, "not_started", "equal_steps", "do"),  # a finished step
        task(1, "not_started", "binary", "do"),  # binary mode, but a step is done: evidence of work
        task(1, "not_started", "weighted_steps", [step("open", 0.5, 1)]),  # partial progress
        task(1, "not_started", "equal_steps", [step("open", 0.5, 1)]),  # partial fraction, equal mode
        manual_task(1, 10, "not_started"),
        manual_task(1, 100, "not_started"),
    ],
)
def test_not_started_with_progress(candidate):
    assert "not_started_with_progress" in task_progress(candidate).issues


@pytest.mark.parametrize(
    "candidate",
    [
        task(1, "not_started", "equal_steps", "ooo"),
        task(1, "not_started", "binary"),
        task(1, "not_started", "equal_steps", "oonx"),
        manual_task(1, 0, "not_started"),
        task(1, "not_started", "auto", "ynx"),  # done but removed / not applicable steps are no work
    ],
)
def test_not_started_without_progress_is_consistent(candidate):
    assert task_progress(candidate).issues == ()


def test_not_started_at_full_progress_reports_only_the_not_started_contradiction():
    assert task_progress(task(1, "not_started", "equal_steps", "dd")).issues == ("not_started_with_progress",)


@pytest.mark.parametrize("state", OPEN_STARTED)
def test_open_task_at_full_progress(state):
    assert task_progress(task(1, state, "equal_steps", "ddd")).issues == ("open_at_full_progress",)
    assert task_progress(manual_task(1, 100, state)).issues == ("open_at_full_progress",)
    assert task_progress(task(1, state, "weighted_steps", [step("done", weight=2)])).issues == (
        "open_at_full_progress",
    )


@pytest.mark.parametrize("state", OPEN_STARTED)
def test_open_task_below_full_progress_is_consistent(state):
    for candidate in (
        task(1, state, "equal_steps", "ddo"),
        task(1, state, "binary", "ddd"),
        manual_task(1, 99, state),
        task(1, state, "auto", ""),
    ):
        assert task_progress(candidate).issues == ()


def test_contradictions_are_reported_never_corrected():
    contradictory = task(1, "not_started", "equal_steps", "ddo")
    result = task_progress(contradictory)
    assert result.percent == pytest.approx(
        200 / 3
    )  # the figure is the data's figure, not "0 because not started"
    assert contradictory.state == "not_started"  # the input is untouched (frozen)


# =================================================================================== issue registry
def test_issue_codes_are_a_documented_finite_list():
    assert len(ISSUE_CODES) == len(set(ISSUE_CODES)) == len(ISSUES)
    for code, spec in ISSUES.items():
        assert spec.kind in ISSUE_KINDS, code
        assert spec.doc.strip().endswith("."), code
        assert re.fullmatch(r"[a-z_]+", code)
        assert not re.search(r"[֐-׿]", spec.doc), "descriptions are English; Hebrew lives in the catalog"
    assert {spec.kind for spec in ISSUES.values()} == set(ISSUE_KINDS)


SCENARIOS = {
    "completed_open_steps": lambda: task_progress(task(1, "completed", "equal_steps", "ddo")).issues,
    "completed_manual_below_full": lambda: task_progress(manual_task(1, 40, "completed")).issues,
    "not_started_with_progress": lambda: task_progress(task(1, "not_started", "equal_steps", "do")).issues,
    "open_at_full_progress": lambda: task_progress(task(1, "in_progress", "equal_steps", "dd")).issues,
    "required_stage_skipped": lambda: stage_progress([StageInput("a", "skipped")]).issues,
    "project_completed_open_tasks": lambda: (
        aggregate_progress(node(1, [open_task(1)], state="completed")).issues
    ),
    "project_not_started_with_progress": lambda: (
        aggregate_progress(node(1, [done_task(1)], state="not_started")).issues
    ),
    "project_open_at_full_progress": lambda: (
        aggregate_progress(node(1, [done_task(1)], state="in_progress")).issues
    ),
    "manual_out_of_range": lambda: task_progress(manual_task(1, 101)).issues,
    "step_weight_invalid": lambda: (
        task_progress(task(1, "in_progress", "weighted_steps", [step(weight=-1)])).issues
    ),
    "step_fraction_invalid": lambda: (
        task_progress(task(1, "in_progress", "weighted_steps", [step("open", fraction=2.0, weight=1)])).issues
    ),
    "manual_missing": lambda: task_progress(manual_task(1, None)).issues,
    "no_eligible_tasks": lambda: aggregate_progress(node(1)).issues,
    "no_progress_values": lambda: aggregate_progress(node(1, [manual_task(1, None)])).issues,
    "no_weighted_tasks": lambda: aggregate_progress(node(1, [open_task(1)]), "effort").issues,
    "tasks_without_weight": lambda: (
        aggregate_progress(node(1, [open_task(1), open_task(2, estimated_effort_h=5)]), "effort").issues
    ),
    "tasks_without_progress": lambda: (
        aggregate_progress(node(1, [open_task(1), manual_task(2, None)])).issues
    ),
    "no_stages_counted": lambda: stage_progress([]).issues,
    "no_milestones_counted": lambda: milestone_progress([]).issues,
    "no_applicable_steps": lambda: task_progress(task(1, "in_progress", "equal_steps", "")).issues,
    "step_weight_missing": lambda: task_progress(task(1, "in_progress", "weighted_steps", [step()])).issues,
    "step_fraction_ignored": lambda: (
        task_progress(task(1, "in_progress", "equal_steps", [step("open", fraction=0.5)])).issues
    ),
}


def test_every_issue_code_has_a_scenario_that_produces_it():
    assert set(SCENARIOS) == set(ISSUE_CODES)


@pytest.mark.parametrize("code", ISSUE_CODES)
def test_every_issue_code_is_reachable(code):
    assert code in SCENARIOS[code]()


def test_issue_tuples_are_in_canonical_order_without_duplicates():
    messy = task(
        1, "completed", "manual", [step("open", weight=0), step("open", weight=0)], manual_percent=40
    )
    issues = task_progress(messy).issues
    assert issues == tuple(sorted(set(issues), key=ISSUE_CODES.index))


# ============================================================================== aggregation: basics
def test_equal_task_weights_are_the_default():
    root = node(1, [done_task(1), manual_task(2, 50), open_task(3)])
    result = aggregate_progress(root)
    assert result.percent == 50.0
    assert result.basis is Basis.TASKS_EQUAL and result.weighting == "equal_tasks"
    assert result.completed_task_ratio == pytest.approx(100 / 3)
    assert result.issues == ()
    d = result.denominators
    assert (d.total, d.eligible, d.used, d.completed) == (3, 3, 3, 1)
    assert (d.excluded_cancelled, d.excluded_archived, d.excluded_no_weight, d.excluded_no_progress) == (
        0,
        0,
        0,
        0,
    )
    assert (d.units_total, d.units_used, d.duplicates_ignored) == (None, None, 0)


def test_tasks_of_nested_projects_count_as_leaves():
    root = node(1, [done_task(1)], [node(2, [open_task(2)], [node(3, [done_task(3), done_task(4)])])])
    result = aggregate_progress(root)
    assert result.percent == 75.0 and result.denominators.eligible == 4


def test_step_based_tasks_contribute_their_own_percentage():
    root = node(
        1, [task(1, "in_progress", "equal_steps", "dddoo"), task(2, "in_progress", "equal_steps", "d")]
    )
    assert aggregate_progress(root).percent == 80.0  # (60 + 100) / 2


def test_aggregation_uses_each_tasks_figure_as_is_contradictions_included():
    root = node(1, [task(1, "not_started", "equal_steps", "dd"), open_task(2)])
    assert aggregate_progress(root).percent == 50.0


def test_equal_values_average_to_exactly_that_value_whatever_the_weights():
    tasks = [
        manual_task(i, 60, estimated_effort_h=w, agg_weight=w)
        for i, w in enumerate((0.1, 0.2, 0.7, 3.3), start=1)
    ]
    for weighting in ("equal_tasks", "effort", "custom", "equal_subprojects"):
        assert aggregate_progress(node(1, tasks), weighting).percent == 60.0
    assert (
        aggregate_progress(
            node(1, [done_task(i, estimated_effort_h=0.1 * i) for i in range(1, 8)]), "effort"
        ).percent
        == 100.0
    )


# ============================================================================== aggregation: dedupe
def test_tasks_are_deduplicated_by_id_across_nested_projects_and_repeats():
    shared = done_task(1)
    root = node(1, [shared, open_task(2)], [node(2, [shared, shared]), node(3, [], [node(4, [shared])])])
    result = aggregate_progress(root)
    assert result.percent == 50.0
    assert (result.denominators.total, result.denominators.eligible, result.denominators.completed) == (
        2,
        2,
        1,
    )
    assert result.denominators.duplicates_ignored == 3  # 4 occurrences, 1 kept


def test_multiple_collaborators_do_not_double_count():
    # a join over task members yields one row per collaborator: same task, same data
    rows = [open_task(7, estimated_effort_h=10)] * 3 + [done_task(8, estimated_effort_h=10)]
    result = aggregate_progress(node(1, rows), "effort")
    assert result.percent == 50.0 and result.denominators.total == 2
    assert result.remaining.hours == 10.0 and result.remaining.tasks_counted == 2


def test_same_task_with_different_data_is_a_feeder_bug_and_raises():
    with pytest.raises(ValueError, match="different data"):
        aggregate_progress(node(1, [open_task(1)], [node(2, [done_task(1)])]))


def test_a_project_node_id_used_twice_raises():
    with pytest.raises(ValueError, match="more than once"):
        aggregate_progress(node(1, [], [node(2), node(2)]))
    with pytest.raises(ValueError, match="more than once"):
        aggregate_progress(node(1, [], [node(2, [], [node(1)])]))


def test_deep_nesting_does_not_hit_the_recursion_limit():
    deepest = node(5000, [done_task(1)])
    for node_id in range(4999, 0, -1):
        deepest = node(node_id, [], [deepest])
    assert aggregate_progress(deepest).percent == 100.0
    assert aggregate_progress(deepest, "equal_subprojects").percent == 100.0


# ========================================================================= aggregation: eligibility
def test_cancelled_tasks_are_excluded_and_counted_not_zero():
    root = node(1, [done_task(1), task(2, "cancelled", "equal_steps", "ooo"), task(3, "cancelled", "binary")])
    result = aggregate_progress(root)
    assert result.percent == 100.0  # the cancelled tasks do not drag the project down
    d = result.denominators
    assert (d.total, d.eligible, d.excluded_cancelled, d.used) == (3, 1, 2, 1)


def test_archived_unfinished_tasks_are_excluded_archived_completed_still_counts_as_done():
    root = node(
        1,
        [
            done_task(1, archived=True),  # counts as done
            open_task(2, archived=True),  # excluded
            task(3, "on_hold", "equal_steps", "do", archived=True),  # excluded, unfinished
            open_task(4),
        ],
    )
    result = aggregate_progress(root)
    d = result.denominators
    assert (d.total, d.eligible, d.excluded_archived, d.completed, d.used) == (4, 2, 2, 1, 2)
    assert result.percent == 50.0 and result.completed_task_ratio == 50.0


def test_cancelled_wins_over_archived_in_the_counts():
    root = node(1, [task(1, "cancelled", "binary", archived=True), open_task(2)])
    d = aggregate_progress(root).denominators
    assert (d.excluded_cancelled, d.excluded_archived, d.eligible) == (1, 0, 1)


def test_completed_ratio_is_over_eligible_tasks_only():
    root = node(1, [done_task(1), done_task(2), open_task(3), open_task(4), task(5, "cancelled")])
    result = aggregate_progress(root)
    assert result.completed_task_ratio == 50.0
    assert result.percent == 50.0


def test_completed_ratio_does_not_depend_on_the_weighting():
    root = node(1, [done_task(1), open_task(2, estimated_effort_h=10)])
    result = aggregate_progress(root, "effort")
    assert result.completed_task_ratio == 50.0  # the task without an estimate still counts as completed
    assert result.percent == 0.0  # ...but only the weighted task feeds the effort-weighted figure


# =============================================================================== aggregation: empty
@pytest.mark.parametrize("weighting", PROJECT_WEIGHTING)
@pytest.mark.parametrize(
    "tasks",
    [
        [],
        [task(1, "cancelled")],
        [open_task(1, archived=True)],
        [task(1, "cancelled", archived=True), open_task(2, archived=True)],
    ],
)
def test_project_without_eligible_tasks_is_not_available_never_zero(weighting, tasks):
    result = aggregate_progress(node(1, tasks, [node(2, [], [node(3)])]), weighting)
    assert result.percent is None
    assert result.completed_task_ratio is None
    assert result.remaining.hours is None and result.remaining.tasks_counted == 0
    assert result.issues == ("no_eligible_tasks",)
    assert result.denominators.eligible == 0 and result.denominators.used == 0


# ===================================================================== aggregation: weighting modes
def test_effort_weighting_uses_estimated_effort():
    root = node(1, [done_task(1, estimated_effort_h=10), open_task(2, estimated_effort_h=30)])
    result = aggregate_progress(root, "effort")
    assert result.percent == 25.0 and result.basis is Basis.TASKS_EFFORT
    assert result.issues == ()
    assert aggregate_progress(root).percent == 50.0  # equal weights would say 50


def test_custom_weighting_uses_agg_weight():
    root = node(1, [done_task(1, agg_weight=1), manual_task(2, 50, agg_weight=3)])
    result = aggregate_progress(root, "custom")
    assert result.percent == pytest.approx(62.5) and result.basis is Basis.TASKS_CUSTOM  # (100 + 150) / 4


@pytest.mark.parametrize(("weighting", "field"), [("effort", "estimated_effort_h"), ("custom", "agg_weight")])
@pytest.mark.parametrize("bad", [None, 0, 0.0, -3, NAN, INF])
def test_tasks_lacking_the_needed_weight_are_excluded_and_counted(weighting, field, bad):
    good = {field: 10}
    root = node(1, [done_task(1, **good), open_task(2, **good), done_task(3, **{field: bad}), open_task(4)])
    result = aggregate_progress(root, weighting)
    d = result.denominators
    assert result.percent == 50.0  # only tasks 1 and 2 feed the figure
    assert (d.eligible, d.used, d.excluded_no_weight, d.excluded_no_progress) == (4, 2, 2, 0)
    assert result.issues == ("tasks_without_weight",)
    assert result.completed_task_ratio == 50.0  # tasks 1 and 3 are completed, out of all four


@pytest.mark.parametrize("weighting", ["effort", "custom"])
def test_no_task_with_the_needed_weight_gives_not_available(weighting):
    result = aggregate_progress(node(1, [done_task(1), open_task(2)]), weighting)
    assert result.percent is None
    assert result.issues == ("no_weighted_tasks", "tasks_without_weight")
    assert result.denominators.eligible == 2 and result.denominators.used == 0
    assert result.completed_task_ratio == 50.0  # the ratio does not need weights


def test_equal_weighting_ignores_weights_entirely():
    root = node(
        1,
        [
            done_task(1, estimated_effort_h=1, agg_weight=100),
            open_task(2, estimated_effort_h=99, agg_weight=1),
        ],
    )
    assert aggregate_progress(root, "equal_tasks").percent == 50.0


def test_tasks_without_a_progress_value_are_excluded_and_counted():
    root = node(1, [done_task(1), manual_task(2, None), manual_task(3, 200), open_task(4)])
    result = aggregate_progress(root)
    d = result.denominators
    assert result.percent == 50.0
    assert (d.eligible, d.used, d.excluded_no_progress, d.excluded_no_weight) == (4, 2, 2, 0)
    assert result.issues == ("tasks_without_progress",)


def test_all_tasks_without_progress_values():
    result = aggregate_progress(node(1, [manual_task(1, None), manual_task(2, None)]))
    assert result.percent is None
    assert result.issues == ("no_progress_values", "tasks_without_progress")


def test_mix_of_missing_weight_and_missing_progress_reports_both_partial_codes():
    root = node(1, [open_task(1), manual_task(2, None, estimated_effort_h=5)])  # 1: no weight, 2: no progress
    result = aggregate_progress(root, "effort")
    assert result.percent is None
    assert result.issues == ("tasks_without_weight", "tasks_without_progress")
    d = result.denominators
    assert (d.excluded_no_weight, d.excluded_no_progress, d.used) == (1, 1, 0)


def test_missing_weight_is_checked_before_missing_progress():
    root = node(1, [manual_task(1, None), done_task(2, estimated_effort_h=5)])
    d = aggregate_progress(root, "effort").denominators
    assert (d.excluded_no_weight, d.excluded_no_progress) == (1, 0)


def test_unknown_weighting_is_rejected():
    with pytest.raises(ValueError, match="weighting"):
        aggregate_progress(node(1), "by_color")


# ========================================================================= aggregation: subprojects
def unequal_subprojects():
    small = node(2, [done_task(1)])  # 1 task, 100%
    large = node(3, [open_task(i) for i in range(2, 11)])  # 9 tasks, 0%
    return node(1, [], [small, large])


def test_default_never_equally_averages_unequal_subprojects():
    root = unequal_subprojects()
    assert aggregate_progress(root).percent == 10.0
    assert aggregate_progress(root, "equal_tasks").percent == 10.0
    assert aggregate_progress(root).denominators.units_total is None


def test_equal_subprojects_only_when_explicitly_selected():
    result = aggregate_progress(unequal_subprojects(), "equal_subprojects")
    assert result.percent == 50.0
    assert result.basis is Basis.SUBPROJECTS_EQUAL and result.weighting == "equal_subprojects"
    d = result.denominators
    assert (d.units_total, d.units_used, d.eligible, d.used, d.total) == (2, 2, 10, 10, 10)
    assert d.excluded_no_weight == 0


def test_equal_subprojects_counts_the_direct_tasks_as_one_more_part():
    root = node(1, [done_task(20), done_task(21)], [node(2, [done_task(1)]), node(3, [open_task(2)])])
    result = aggregate_progress(root, "equal_subprojects")
    assert result.percent == pytest.approx(200 / 3)  # parts: own 100, A 100, B 0
    assert (result.denominators.units_total, result.denominators.units_used) == (3, 3)


def test_equal_subprojects_nested_levels_average_per_level():
    a = node(2, [], [node(3, [done_task(1)]), node(4, [open_task(2)])])  # 50
    root = node(1, [], [a, node(5, [done_task(3)])])  # (50 + 100) / 2
    assert aggregate_progress(root, "equal_subprojects").percent == 75.0
    assert aggregate_progress(root).percent == pytest.approx(200 / 3)


def test_equal_subprojects_excludes_and_counts_parts_without_a_result():
    root = node(
        1,
        [task(30, "cancelled")],  # the own group has no eligible task: not a part
        [node(2, [done_task(1)]), node(3), node(4, [task(2, "cancelled")]), node(5, [manual_task(3, None)])],
    )
    result = aggregate_progress(root, "equal_subprojects")
    d = result.denominators
    assert result.percent == 100.0
    assert (d.units_total, d.units_used) == (4, 1)
    assert (d.eligible, d.used, d.excluded_no_progress, d.excluded_cancelled) == (2, 1, 1, 2)
    assert result.issues == ("tasks_without_progress",)


def test_equal_subprojects_without_any_result_is_not_available():
    result = aggregate_progress(node(1, [], [node(2), node(3)]), "equal_subprojects")
    assert result.percent is None and result.issues == ("no_eligible_tasks",)
    assert (result.denominators.units_total, result.denominators.units_used) == (2, 0)


def test_equal_subprojects_attributes_a_duplicate_task_to_one_part_deterministically():
    shared = done_task(1)
    forward = node(1, [], [node(2, [shared]), node(3, [shared, open_task(2)])])
    backward = node(1, [], [node(3, [open_task(2), shared]), node(2, [shared])])
    for root in (forward, backward):
        result = aggregate_progress(root, "equal_subprojects")
        assert result.percent == 50.0  # task 1 belongs to node 2 (lowest id); node 3 keeps only task 2
        assert result.denominators.duplicates_ignored == 1 and result.denominators.total == 2
    # the shallowest occurrence wins over a lower id deeper down
    root = node(1, [], [node(9, [shared], []), node(2, [], [node(4, [shared, open_task(2)])])])
    deeper = aggregate_progress(root, "equal_subprojects")
    assert deeper.percent == 50.0  # node 9 (depth 1) owns the shared task; node 4 has only the open task


def test_equal_subprojects_ignores_effort_and_custom_weights():
    root = node(
        1,
        [],
        [node(2, [done_task(1, estimated_effort_h=1)]), node(3, [open_task(2, estimated_effort_h=999)])],
    )
    result = aggregate_progress(root, "equal_subprojects")
    assert result.percent == 50.0 and result.denominators.excluded_no_weight == 0


# ==================================================================== aggregation: remaining effort
def test_remaining_effort_uses_estimate_times_one_minus_progress():
    root = node(
        1,
        [
            manual_task(1, 60, estimated_effort_h=10),  # 4 h left
            done_task(2, estimated_effort_h=5),  # 0 h left
            open_task(3),  # no estimate
            task(4, "in_progress", "equal_steps", "dddoo", estimated_effort_h=20),  # 8 h left
            task(5, "cancelled", estimated_effort_h=100),  # excluded
            open_task(6, archived=True, estimated_effort_h=100),  # excluded
            done_task(7, archived=True, estimated_effort_h=2),  # archived completed: 0 h left, counted
            manual_task(
                8, None, estimated_effort_h=3
            ),  # estimate but no progress value: not counted, not "missing"
        ],
    )
    result = aggregate_progress(root)
    assert result.remaining.hours == pytest.approx(12.0)
    assert result.remaining.tasks_counted == 4
    assert result.remaining.tasks_without_estimate == 1
    assert result.denominators.eligible == 6


def test_remaining_effort_is_unknown_not_zero_without_estimates():
    result = aggregate_progress(node(1, [open_task(1), done_task(2)]))
    assert result.remaining.hours is None
    assert (result.remaining.tasks_counted, result.remaining.tasks_without_estimate) == (0, 2)


def test_zero_estimate_is_a_known_zero_and_invalid_estimates_count_as_missing():
    result = aggregate_progress(node(1, [open_task(1, estimated_effort_h=0)]))
    assert result.remaining.hours == 0.0 and result.remaining.tasks_counted == 1
    invalid = aggregate_progress(
        node(1, [open_task(1, estimated_effort_h=-5), open_task(2, estimated_effort_h=NAN)])
    )
    assert invalid.remaining.hours is None and invalid.remaining.tasks_without_estimate == 2


@pytest.mark.parametrize("weighting", PROJECT_WEIGHTING)
def test_remaining_effort_is_independent_of_the_weighting(weighting):
    root = node(
        1,
        [manual_task(1, 50, estimated_effort_h=10), open_task(2, estimated_effort_h=4)],
        [node(2, [open_task(3)])],
    )
    remaining = aggregate_progress(root, weighting).remaining
    assert remaining.hours == 9.0 and remaining.tasks_counted == 2 and remaining.tasks_without_estimate == 1


# =================================================================================== stage progress
def stages(spec: str, **optional: bool):
    """``stages("ccapp")``: c completed, a active, p pending, s skipped, r returned; keys s1, s2, ..."""
    names = {"c": "completed", "a": "active", "p": "pending", "s": "skipped", "r": "returned"}
    return [
        StageInput(f"s{i}", names[letter], optional.get(f"s{i}", False)) for i, letter in enumerate(spec, 1)
    ]


def test_stage_progress_counts_completed_stages_not_the_position_of_the_active_one():
    result = stage_progress(stages("ccccappp"))  # stage 5 of 8 is active
    assert result.percent == 50.0  # 4 completed of 8; NOT 5/8 = 62.5 from the position
    assert (result.completed, result.counted, result.skipped_excluded) == (4, 8, 0)
    assert result.basis is Basis.STAGES and result.issues == ()


def test_active_pending_and_returned_stages_earn_no_credit():
    assert stage_progress(stages("ca")).percent == 50.0
    assert stage_progress(stages("cr")).percent == 50.0
    assert stage_progress(stages("ppp")).percent == 0.0
    assert stage_progress(stages("ccc")).percent == 100.0


def test_skipped_optional_stages_leave_the_denominator():
    result = stage_progress(stages("ccsp", s3=True))
    assert result.percent == pytest.approx(200 / 3)
    assert (result.completed, result.counted, result.skipped_excluded) == (2, 3, 1)
    assert result.issues == ()


def test_skipped_required_stage_is_counted_not_completed_and_reported():
    result = stage_progress(stages("ccsp"))  # s3 is not optional
    assert result.percent == 50.0
    assert (result.counted, result.skipped_excluded) == (4, 0)
    assert result.issues == ("required_stage_skipped",)


def test_stage_progress_without_countable_stages_is_not_available():
    for given in ([], stages("ss", s1=True, s2=True)):
        result = stage_progress(given)
        assert result.percent is None and result.issues == ("no_stages_counted",)
        assert result.counted == 0


def test_rework_visits_use_the_latest_visit_of_each_stage():
    visits = [
        StageInput("design", "superseded", visit_no=1),
        StageInput("design", "active", visit_no=2),
        StageInput("run", "completed"),
    ]
    assert stage_progress(visits).percent == 50.0
    assert stage_progress(list(reversed(visits))).percent == 50.0
    redone = [StageInput("design", "completed", visit_no=1), StageInput("design", "returned", visit_no=2)]
    assert stage_progress(redone).percent == 0.0  # the earlier completion is history, not progress


def test_stage_input_validation():
    with pytest.raises(ValueError, match="stage status"):
        StageInput("a", "halfway")
    with pytest.raises(ValueError, match="more than once"):
        stage_progress([StageInput("a", "pending"), StageInput("a", "completed")])
    with pytest.raises(TypeError, match="StageInput"):
        stage_progress(["completed"])  # type: ignore[list-item]


# =============================================================================== project dispatcher
def test_project_progress_selects_exactly_one_explicit_metric():
    tree = node(1, [done_task(1), open_task(2)])
    by_tasks = project_progress("tasks", tree=tree, stages=stages("cc"))
    assert by_tasks.basis == "tasks" and by_tasks.stage is None and by_tasks.aggregate is not None
    assert by_tasks.percent == 50.0
    by_stages = project_progress("stages", tree=tree, stages=stages("cpp"))
    assert by_stages.basis == "stages" and by_stages.aggregate is None and by_stages.stage is not None
    assert by_stages.percent == pytest.approx(100 / 3)


def test_the_unselected_metric_never_influences_the_result():
    stage_sets = [stages("cccc"), stages("pppp"), []]
    trees = [node(1, [done_task(1)]), node(1, [open_task(1)]), node(1)]
    assert len({project_progress("tasks", tree=trees[0], stages=s).percent for s in stage_sets}) == 1
    assert (
        len({project_progress("stages", tree=tr, stages=stages("cp")).percent for tr in trees + [None]}) == 1
    )


def test_project_progress_validation():
    with pytest.raises(ValueError, match="tree is required"):
        project_progress("tasks")
    with pytest.raises(ValueError, match="basis"):
        project_progress("milestones", tree=node(1))
    with pytest.raises(ValueError):
        ProjectProgress("tasks", None, None)
    both = (aggregate_progress(node(1)), stage_progress([]))
    with pytest.raises(ValueError):
        ProjectProgress("tasks", *both)
    with pytest.raises(ValueError, match="does not match"):
        ProjectProgress("stages", both[0], None)
    assert project_progress("tasks", tree=node(1)).percent is None  # N/A propagates, not 0
    assert project_progress("stages").percent is None


def test_no_public_function_takes_both_task_and_stage_input_except_the_dispatcher():
    assert list(inspect.signature(aggregate_progress).parameters) == ["root", "weighting"]
    assert list(inspect.signature(stage_progress).parameters) == ["stages"]
    assert list(inspect.signature(task_progress).parameters) == ["task"]
    for name in engine.__all__:
        obj = getattr(engine, name)
        if inspect.isfunction(obj) and name != "project_progress":
            params = set(inspect.signature(obj).parameters)
            assert not ({"tree", "root"} & params and "stages" in params), name


# ================================================================================= input validation
def test_inputs_validate_closed_vocabularies_and_are_immutable():
    with pytest.raises(ValueError, match="task state"):
        TaskInput(1, state="archived")
    with pytest.raises(ValueError, match="progress mode"):
        TaskInput(1, mode="guess")
    with pytest.raises(ValueError, match="step state"):
        StepInput(state="skipped")
    with pytest.raises(TypeError):
        TaskInput(1, steps=("done",))  # type: ignore[arg-type]
    for state in STATES:
        TaskInput(1, state=state)
    frozen_targets = [task(1), step(), node(1), stage_progress([]), task_progress(task(1))]
    for target in frozen_targets:
        with pytest.raises(dataclasses.FrozenInstanceError):
            target.id = 2  # type: ignore[misc]  # any attribute assignment must fail
    assert TaskInput(1, steps=[step()]).steps == (step(),)  # lists are normalised to tuples
    assert node(1, [open_task(1)], [node(2)]).children == (node(2),)


def test_every_state_and_mode_combination_computes_without_error():
    for state in STATES:
        for mode in PROGRESS_MODES:
            for spec in ("", "n", "ddo", "ooo", "ddd"):
                result = task_progress(task(1, state, mode, spec, manual_percent=50))
                assert result.percent is None or 0.0 <= result.percent <= 100.0


# ========================================================================= Hebrew catalog and texts
HEBREW = re.compile(r"[֐-׿]")
LATIN = re.compile(r"[A-Za-z]")


def test_catalog_has_a_label_for_every_basis_and_a_message_for_every_issue():
    for basis in Basis:
        assert has_key(f"progress.basis.{basis.value}"), basis
    assert has_key("progress.basis.weighted_steps_partial")
    assert {k for k in PART if k.startswith("progress.issue.")} == {
        f"progress.issue.{c}" for c in ISSUE_CODES
    }
    expected_basis = {f"progress.basis.{b.value}" for b in Basis} | {"progress.basis.weighted_steps_partial"}
    assert {k for k in PART if k.startswith("progress.basis.")} == expected_basis
    assert all(k.startswith("progress.") and k in STRINGS for k in PART)


def test_every_catalog_text_of_this_area_is_hebrew_without_latin_letters():
    for key, text in PART.items():
        stripped = re.sub(r"\{[a-z_]+\}", "", text)
        assert HEBREW.search(stripped), key
        assert not LATIN.search(stripped), key


def test_basis_labels():
    labels = {basis: basis_label(basis) for basis in Basis}
    assert len(set(labels.values())) == len(Basis)  # every basis reads differently
    assert all(HEBREW.search(text) for text in labels.values())
    assert basis_label("equal_steps") == basis_label(Basis.EQUAL_STEPS) == t("progress.basis.equal_steps")
    partial = basis_label(Basis.WEIGHTED_STEPS, partial=True)
    assert partial != basis_label(Basis.WEIGHTED_STEPS) and "חלקית" in partial
    assert basis_label(Basis.EQUAL_STEPS, partial=True) == basis_label(
        Basis.EQUAL_STEPS
    )  # partial is weighted-only
    with pytest.raises(ValueError):
        basis_label("telepathy")


def test_basis_label_follows_the_task_result():
    weighted = task_progress(task(1, "in_progress", "weighted_steps", [step("open", 0.5, 1)]))
    assert basis_label(weighted.basis, weighted.partial) == t("progress.basis.weighted_steps_partial")
    whole = task_progress(task(1, "in_progress", "weighted_steps", [step("open", 0, 1)]))
    assert basis_label(whole.basis, whole.partial) == t("progress.basis.weighted_steps")


def test_denominator_text_uses_the_done_of_total_pattern():
    assert denominator_text(3, 5) == "3 מתוך 5"
    assert denominator_text(0, 7) == "0 מתוך 7"
    assert denominator_text(2.5, 6) == "2.5 מתוך 6"
    assert denominator_text(1 / 3, 2) == "0.33 מתוך 2"
    assert denominator_text(3000, 5000) == "3,000 מתוך 5,000"
    assert denominator_text(None, 5) is None and denominator_text(3, None) is None
    steps = task_progress(task(1, "in_progress", "equal_steps", "dddoo"))
    assert denominator_text(steps.numerator, steps.denominator) == "3 מתוך 5"
    manual = task_progress(manual_task(1, 50))
    assert denominator_text(manual.numerator, manual.denominator) is None  # manual has no denominator


@pytest.mark.parametrize("code", ISSUE_CODES)
def test_issue_messages_are_hebrew(code):
    message = issue_message(code)
    assert message == t(f"progress.issue.{code}") and HEBREW.search(message) and not LATIN.search(message)


def test_issue_message_helpers_validate_codes():
    assert issue_messages(["manual_missing", "no_applicable_steps"]) == [
        issue_message("manual_missing"),
        issue_message("no_applicable_steps"),
    ]
    assert issue_messages(()) == []
    with pytest.raises(ValueError, match="unknown issue code"):
        issue_message("everything_is_fine")


def test_aggregate_detail_lines_show_every_denominator():
    tasks = [done_task(i, estimated_effort_h=10) for i in range(1, 4)]
    tasks += [open_task(i, estimated_effort_h=10) for i in range(4, 8)]  # 7 weighted tasks
    tasks += [done_task(8), open_task(9)]  # 9 eligible, two without an estimate
    tasks += [task(10, "cancelled"), open_task(11, archived=True)]
    result = aggregate_progress(node(1, tasks), "effort")
    lines = aggregate_detail_lines(result)
    assert t("progress.based_on", used=7, total=9) in lines
    assert t("progress.completed_ratio", done=4, total=9) in lines
    assert t("progress.excluded_cancelled", n=1) in lines
    assert t("progress.excluded_archived", n=1) in lines
    assert t("progress.excluded_no_weight", n=2) in lines
    assert t("progress.remaining_effort", hours=40) in lines
    assert t("progress.remaining_effort_basis", used=7, total=9) in lines
    assert t("progress.without_estimate", n=2) in lines
    assert all(HEBREW.search(line) and not LATIN.search(line) for line in lines)


def test_aggregate_detail_lines_for_empty_and_subproject_averages():
    assert aggregate_detail_lines(aggregate_progress(node(1))) == []
    lines = aggregate_detail_lines(aggregate_progress(unequal_subprojects(), "equal_subprojects"))
    assert t("progress.units_used", used=2, total=2) in lines
    assert not any("שבוטלו" in line for line in lines)  # zero exclusions are not listed


def test_stage_detail_lines():
    lines = stage_detail_lines(stage_progress(stages("ccsap", s3=True)))
    assert lines == [t("progress.stages_completed", done=2, total=4), t("progress.stages_skipped", n=1)]
    assert stage_detail_lines(stage_progress([])) == []


# =========================================================================================== purity
def test_engine_is_pure_no_database_qt_or_io():
    tree = ast.parse(Path(engine.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    names: set[str] = set()
    for item in ast.walk(tree):
        if isinstance(item, ast.Import):
            imported |= {alias.name for alias in item.names}
        elif isinstance(item, ast.ImportFrom) and item.module:
            imported.add(item.module)
        elif isinstance(item, ast.Name):
            names.add(item.id)
    assert imported <= {
        "__future__",
        "math",
        "collections.abc",
        "dataclasses",
        "enum",
        "types",
        "researchmanager.core.constants",
        "researchmanager.i18n",
    }
    assert not names & {"open", "print", "input", "exec", "eval", "__import__"}


# ========================================================================= deterministic properties
def rand_step(rng: random.Random) -> StepInput:
    state = rng.choice(["open", "open", "done", "done", "na"])
    fraction = rng.choice([0, 0.1, 0.25, 0.5, 0.9]) if state == "open" and rng.random() < 0.4 else None
    return StepInput(state, fraction, rng.choice([None, 0.5, 1, 2, 3.7, 10]), rng.random() < 0.15)


def rand_task(rng: random.Random, task_id: int) -> TaskInput:
    return TaskInput(
        task_id,
        state=rng.choice(STATES),
        mode=rng.choice(PROGRESS_MODES),
        steps=tuple(rand_step(rng) for _ in range(rng.randint(0, 8))),
        manual_percent=rng.choice([None, 0, 12.5, 50, 99.9, 100]),
        archived=rng.random() < 0.15,
        estimated_effort_h=rng.choice([None, 0, 2, 8.5, 40]),
        agg_weight=rng.choice([None, 1, 2.5, 5]),
    )


class _Draft:
    def __init__(self, node_id: int) -> None:
        self.id = node_id
        self.tasks: list[TaskInput] = []
        self.children: list[_Draft] = []

    def freeze(self):
        return node(self.id, self.tasks, [child.freeze() for child in self.children])


def rand_tree(rng: random.Random, *, duplicates: bool = True):
    """A random project tree (depth <= 3) with unique node ids; repeated tasks are identical copies."""
    counters = {"node": 0, "task": 0}
    drafts: list[_Draft] = []

    def build(depth: int) -> _Draft:
        counters["node"] += 1
        draft = _Draft(counters["node"])
        drafts.append(draft)
        for _ in range(rng.randint(0, 5)):
            counters["task"] += 1
            draft.tasks.append(rand_task(rng, counters["task"]))
        if depth < 3:
            draft.children = [build(depth + 1) for _ in range(rng.randint(0, 3))]
        return draft

    root = build(0)
    if duplicates:
        known = [t_ for d in drafts for t_ in d.tasks]
        for _ in range(rng.randint(0, 6)):
            if known:
                rng.choice(drafts).tasks.append(rng.choice(known))
    return root.freeze()


def shuffled(tree, rng: random.Random):
    tasks = list(tree.tasks)
    children = [shuffled(child, rng) for child in tree.children]
    rng.shuffle(tasks)
    rng.shuffle(children)
    return node(tree.id, tasks, children)


def test_property_percent_is_always_within_bounds_and_issues_are_canonical():
    rng = random.Random(20260101)
    for number in range(600):
        result = task_progress(rand_task(rng, number))
        assert result.percent is None or 0.0 <= result.percent <= 100.0
        assert result.issues == tuple(sorted(set(result.issues), key=ISSUE_CODES.index))
        if result.numerator is not None:
            assert result.percent == pytest.approx(100 * result.numerator / result.denominator)
            assert 0 <= result.numerator <= result.denominator
        if result.percent is None:
            assert result.basis in (Basis.CANCELLED, Basis.MANUAL)


def test_property_adding_a_done_step_never_lowers_equal_mode_progress():
    rng = random.Random(7)
    for _ in range(400):
        state = rng.choice([s for s in STATES if s != "cancelled"])
        steps = tuple(rand_step(rng) for _ in range(rng.randint(0, 8)))
        before = task_progress(TaskInput(1, state, "equal_steps", steps)).percent
        after = task_progress(TaskInput(1, state, "equal_steps", (*steps, StepInput("done")))).percent
        assert after >= before
        # steps that do not apply change nothing
        for inert in (StepInput("na"), StepInput("open", removed=True), StepInput("done", removed=True)):
            assert task_progress(TaskInput(1, state, "equal_steps", (*steps, inert))) == task_progress(
                TaskInput(1, state, "equal_steps", steps)
            )
        # an unfinished applicable step never raises it
        worse = task_progress(TaskInput(1, state, "equal_steps", (*steps, StepInput("open")))).percent
        assert worse <= after


def test_property_inert_steps_change_nothing_even_without_other_steps():
    for mode in ("equal_steps", "weighted_steps", "auto"):
        base = task_progress(TaskInput(1, "in_progress", mode, ()))
        for inert in (StepInput("na"), StepInput("open", removed=True)):
            assert task_progress(TaskInput(1, "in_progress", mode, (inert,))) == base


def test_property_step_order_never_changes_the_result():
    rng = random.Random(11)
    for _ in range(500):
        candidate = rand_task(rng, 1)
        steps = list(candidate.steps)
        rng.shuffle(steps)
        assert task_progress(replace(candidate, steps=tuple(steps))) == task_progress(candidate)


def test_property_task_and_project_order_never_changes_an_aggregate():
    rng = random.Random(23)
    for _ in range(120):
        tree = rand_tree(rng)
        mixed = shuffled(tree, rng)
        for weighting in PROJECT_WEIGHTING:
            assert aggregate_progress(mixed, weighting) == aggregate_progress(tree, weighting)


def test_property_aggregate_invariants():
    rng = random.Random(31)
    for _ in range(150):
        tree = rand_tree(rng)
        for weighting in PROJECT_WEIGHTING:
            result = aggregate_progress(tree, weighting)
            d = result.denominators
            assert d.total == d.eligible + d.excluded_cancelled + d.excluded_archived + d.excluded_container
            assert d.excluded_container == 0  # these trees carry no container state
            assert d.eligible == d.used + d.excluded_no_weight + d.excluded_no_progress
            assert 0 <= d.completed <= d.eligible
            assert result.percent is None or 0.0 <= result.percent <= 100.0
            assert (result.percent is None) == (d.used == 0)
            assert (result.completed_task_ratio is None) == (d.eligible == 0)
            if d.eligible:
                assert result.completed_task_ratio == pytest.approx(100 * d.completed / d.eligible)
            assert result.remaining.hours is None or result.remaining.hours >= 0.0
            assert result.remaining.tasks_counted <= d.eligible
            assert result.issues == tuple(sorted(set(result.issues), key=ISSUE_CODES.index))


def test_property_equal_mean_lies_between_the_task_extremes_and_matches_a_manual_computation():
    rng = random.Random(41)
    for _ in range(150):
        tree = rand_tree(rng, duplicates=False)
        tasks: list[TaskInput] = []
        pending = [tree]
        while pending:
            current = pending.pop()
            tasks.extend(current.tasks)
            pending.extend(current.children)
        values = [
            task_progress(t_).percent
            for t_ in tasks
            if t_.state != "cancelled" and not (t_.archived and t_.state != "completed")
        ]
        values = [v for v in values if v is not None]
        result = aggregate_progress(tree)
        if not values:
            assert result.percent is None
        else:
            assert min(values) <= result.percent <= max(values)
            assert result.percent == pytest.approx(sum(values) / len(values))


def test_property_repeating_a_task_never_changes_task_based_figures():
    rng = random.Random(53)
    for _ in range(100):
        tree = rand_tree(rng, duplicates=False)
        flat: list[TaskInput] = []
        pending = [tree]
        while pending:
            current = pending.pop()
            flat.extend(current.tasks)
            pending.extend(current.children)
        if not flat:
            continue
        extra = [rng.choice(flat) for _ in range(rng.randint(1, 5))]
        repeated = node(tree.id, [*tree.tasks, *extra], tree.children)
        for weighting in ("equal_tasks", "effort", "custom"):
            plain = aggregate_progress(tree, weighting)
            again = aggregate_progress(repeated, weighting)
            assert (again.percent, again.completed_task_ratio, again.remaining) == (
                plain.percent,
                plain.completed_task_ratio,
                plain.remaining,
            )
            assert again.denominators == replace(plain.denominators, duplicates_ignored=len(extra))


def test_property_stage_progress_is_bounded_and_order_independent():
    rng = random.Random(67)
    statuses = ["pending", "active", "completed", "skipped", "returned"]
    for _ in range(300):
        given = [
            StageInput(f"s{i}", rng.choice(statuses), rng.random() < 0.3) for i in range(rng.randint(0, 9))
        ]
        result = stage_progress(given)
        assert result.percent is None or 0.0 <= result.percent <= 100.0
        assert result.counted + result.skipped_excluded == len(given)
        mixed = list(given)
        rng.shuffle(mixed)
        assert stage_progress(mixed) == result


# =================================================================================== numeric safety
FLOAT_MAX = sys.float_info.max
HUGE_WEIGHTS = (1e300, 1e307, 1e308, 1.7e308, FLOAT_MAX)


def _exact_weighted_mean(pairs):
    """sum(w * v) / sum(w) in exact rational arithmetic (the oracle shares no code with the engine)."""
    pairs = list(pairs)
    return sum(Fraction(w) * Fraction(v) for w, v in pairs) / sum(Fraction(w) for w, _ in pairs)


@pytest.mark.parametrize("weight", HUGE_WEIGHTS)
def test_huge_step_weights_do_not_overflow_the_weighted_figure(weight):
    steps = [step("done", weight=weight), step("open", weight=weight)]
    result = task_progress(task(1, "in_progress", "weighted_steps", steps))
    assert result.percent == pytest.approx(50.0)
    assert result.basis is Basis.WEIGHTED_STEPS and result.issues == ()
    assert math.isfinite(result.numerator) and math.isfinite(result.denominator)
    assert result.percent == pytest.approx(100 * result.numerator / result.denominator)
    assert 0 <= result.numerator <= result.denominator


def test_huge_step_weights_are_never_rounded_up_to_one_hundred_percent():
    steps = [step("done", weight=1e307), step("open", weight=9e307)]  # 100 * numerator alone overflows
    result = task_progress(task(1, "in_progress", "weighted_steps", steps))
    assert result.percent == pytest.approx(10.0)
    assert result.issues == ()  # in particular no open_at_full_progress


def test_huge_step_weights_with_partial_steps_and_a_sum_beyond_float_range():
    steps = [
        step("done", weight=4e307),
        step("done", weight=2e307),
        step("open", weight=2e307),
        step("open", weight=1.5e308),
    ]  # the weights add up to 2.3e308: more than a float can hold
    result = task_progress(task(1, "in_progress", "weighted_steps", steps))
    assert result.percent == pytest.approx(600 / 23)
    half = task_progress(
        task(1, "in_progress", "weighted_steps", [step("open", 0.5, 1e308), step("open", 0.0, 1e308)])
    )
    assert half.percent == pytest.approx(25.0) and half.partial is True


def test_huge_step_weights_do_not_depend_on_the_step_order():
    rng = random.Random(5)
    steps = [step("done", weight=w) for w in (4e307, 2e307)] + [
        step("open", weight=w) for w in (2e307, 1.5e308)
    ]
    expected = task_progress(task(1, "in_progress", "weighted_steps", steps))
    for _ in range(20):
        rng.shuffle(steps)
        assert task_progress(task(1, "in_progress", "weighted_steps", steps)) == expected


@pytest.mark.parametrize("weighting", ["custom", "effort"])
@pytest.mark.parametrize("weight", HUGE_WEIGHTS)
def test_huge_task_weights_give_the_true_weighted_mean(weighting, weight):
    field = "agg_weight" if weighting == "custom" else "estimated_effort_h"
    tasks = [manual_task(1, 0, **{field: weight}), manual_task(2, 100, **{field: weight})]
    assert aggregate_progress(node(1, tasks), weighting).percent == pytest.approx(50.0)
    uneven = [manual_task(1, 50, **{field: weight}), manual_task(2, 100, **{field: weight})]
    assert aggregate_progress(node(1, uneven), weighting).percent == pytest.approx(75.0)
    three = [manual_task(i, v, **{field: weight}) for i, v in ((1, 0), (2, 30), (3, 90))]
    assert aggregate_progress(node(1, three), weighting).percent == pytest.approx(40.0)


def test_huge_weights_keep_the_mean_inside_the_range_of_the_values():
    same = [manual_task(1, 37.5, agg_weight=1e307), manual_task(2, 37.5, agg_weight=3e307)]
    assert aggregate_progress(node(1, same), "custom").percent == 37.5  # exactly, not 37.50000000000001
    full = [manual_task(i, 100, agg_weight=1e307) for i in (1, 2, 3)]
    assert aggregate_progress(node(1, full), "custom").percent == 100.0


def test_huge_task_weights_do_not_depend_on_task_order():
    rng = random.Random(9)
    tasks = [
        manual_task(i, v, agg_weight=w) for i, (v, w) in enumerate([(0, 1e307), (100, 5e307), (40, 1e308)], 1)
    ]
    expected = aggregate_progress(node(1, tasks), "custom")
    for _ in range(20):
        rng.shuffle(tasks)
        assert aggregate_progress(node(1, tasks), "custom") == expected


def test_weights_over_a_huge_range_match_the_exact_rational_oracle():
    rng = random.Random(20261209)
    for _ in range(300):
        count = rng.randint(1, 6)
        weights = [10 ** rng.uniform(-300, 308) for _ in range(count)]
        values = [rng.choice([0.0, 12.5, 50.0, 99.0, 100.0]) for _ in range(count)]
        tasks = [
            manual_task(i, v, agg_weight=w) for i, (v, w) in enumerate(zip(values, weights, strict=True), 1)
        ]
        got = aggregate_progress(node(1, tasks), "custom").percent
        assert got is not None and 0.0 <= got <= 100.0
        assert abs(Fraction(got) - _exact_weighted_mean(zip(weights, values, strict=True))) < Fraction(
            1, 10**9
        )
        kinds = [
            rng.choice([("done", None), ("open", 0.0), ("open", 0.25), ("open", 0.5)]) for _ in range(count)
        ]
        steps = [step(state, fraction, w) for (state, fraction), w in zip(kinds, weights, strict=True)]
        result = task_progress(task(1, "in_progress", "weighted_steps", steps))
        credits = [1 if state == "done" else fraction for state, fraction in kinds]
        exact = 100 * _exact_weighted_mean(zip(weights, credits, strict=True))
        assert result.percent is not None and 0.0 <= result.percent <= 100.0
        assert abs(Fraction(result.percent) - exact) < Fraction(1, 10**9)
        assert result.percent == pytest.approx(100 * result.numerator / result.denominator, abs=1e-9)


def test_huge_estimates_keep_remaining_effort_finite_and_printable():
    one = aggregate_progress(node(1, [manual_task(1, 0, estimated_effort_h=1.7e308)]))
    assert one.remaining.hours == pytest.approx(1.7e308)
    half = aggregate_progress(node(1, [manual_task(1, 50, estimated_effort_h=FLOAT_MAX)]))
    assert half.remaining.hours == pytest.approx(FLOAT_MAX / 2)
    for aggregate in (one, half):
        lines = aggregate_detail_lines(aggregate)
        assert lines and all(HEBREW.search(line) and not LATIN.search(line) for line in lines)
        assert not any("inf" in line or "nan" in line for line in lines)


def test_a_remaining_effort_sum_beyond_float_range_saturates_instead_of_raising():
    tasks = [manual_task(i, 0, estimated_effort_h=1.7e308) for i in (1, 2, 3)]
    aggregate = aggregate_progress(node(1, tasks))
    assert aggregate.remaining.hours == FLOAT_MAX and aggregate.remaining.tasks_counted == 3
    assert aggregate.percent == 0.0  # the progress figure itself is unaffected
    assert all(HEBREW.search(line) for line in aggregate_detail_lines(aggregate))


def test_remaining_effort_of_ordinary_values_is_unchanged_by_the_overflow_guard():
    tasks = [manual_task(1, 25, estimated_effort_h=8), manual_task(2, 0, estimated_effort_h=0.1)]
    assert aggregate_progress(node(1, tasks)).remaining.hours == pytest.approx(6.1)
    assert aggregate_progress(node(1, [manual_task(1, 50, estimated_effort_h=8)])).remaining.hours == 4.0


BEYOND_FLOAT = [10**400, -(10**400), 2**1024]


@pytest.mark.parametrize("big", BEYOND_FLOAT)
def test_ints_beyond_float_range_are_invalid_data_not_a_crash(big):
    manual = task_progress(manual_task(1, big))
    assert manual.percent is None and "manual_out_of_range" in manual.issues
    weight = task_progress(
        task(1, "in_progress", "weighted_steps", [step("done", weight=big), step(weight=1)])
    )
    assert weight.percent == 50.0 and "step_weight_invalid" in weight.issues  # the default weight 1 was used
    fraction = task_progress(task(1, "in_progress", "weighted_steps", [step("open", fraction=big, weight=1)]))
    assert fraction.percent == 0.0 and "step_fraction_invalid" in fraction.issues
    ignored = task_progress(task(1, "in_progress", "equal_steps", [step("open", fraction=big)]))
    assert (
        ignored.percent == 0.0 and ignored.issues == ()
    )  # not a valid partial fraction, so nothing to ignore
    custom = aggregate_progress(node(1, [open_task(1, agg_weight=big), open_task(2, agg_weight=1)]), "custom")
    assert custom.denominators.excluded_no_weight == 1 and custom.denominators.used == 1
    effort = aggregate_progress(node(1, [open_task(1, estimated_effort_h=big)]), "effort")
    assert effort.percent is None and effort.denominators.excluded_no_weight == 1
    assert effort.remaining.tasks_without_estimate == 1 and effort.remaining.hours is None


def test_negative_zero_never_leaks_into_any_figure():
    manual = task_progress(manual_task(1, -0.0))
    assert manual.percent == 0.0 and math.copysign(1.0, manual.percent) == 1.0
    weighted = task_progress(
        task(
            1,
            "in_progress",
            "weighted_steps",
            [step("open", fraction=-0.0, weight=1), step("open", weight=2)],
        )
    )
    assert weighted.percent == 0.0 and math.copysign(1.0, weighted.numerator) == 1.0
    aggregate = aggregate_progress(node(1, [manual_task(1, -0.0, estimated_effort_h=-0.0, agg_weight=2)]))
    for figure in (aggregate.percent, aggregate.completed_task_ratio, aggregate.remaining.hours):
        assert figure == 0.0 and math.copysign(1.0, figure) == 1.0
    custom = aggregate_progress(node(1, [manual_task(1, -0.0, agg_weight=2)]), "custom")
    assert math.copysign(1.0, custom.percent) == 1.0
    assert (
        math.copysign(1.0, aggregate_progress(node(1, [manual_task(1, -0.0)]), "equal_subprojects").percent)
        == 1.0
    )


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan])
def test_display_helpers_never_raise_for_a_non_finite_number(value):
    text = denominator_text(value, 2)
    assert text is not None and t("common.not_applicable") in text and not LATIN.search(text)


def test_the_saturation_constant_is_the_largest_finite_float():
    # it replaces ``sys.float_info.max``: the pure engine does not import ``sys``
    assert engine._FLOAT_MAX == sys.float_info.max
    assert math.isinf(engine._FLOAT_MAX * 2)


# ======================================================================================= ProjectNode input
def test_project_node_validates_its_members_like_task_input_does():
    with pytest.raises(TypeError, match="TaskInput"):
        ProjectNode(1, tasks=("not a task",))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="TaskInput"):
        ProjectNode(1, tasks=(step(),))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="ProjectNode"):
        ProjectNode(1, children=("not a node",))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="ProjectNode"):
        ProjectNode(1, children=(open_task(1),))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="project state"):
        ProjectNode(1, state="archived")  # archived is a flag, not a state
    with pytest.raises(ValueError, match="project state"):
        ProjectNode(1, state="")
    for state in (None, *STATES):
        assert ProjectNode(1, state=state).state == state
    plain = ProjectNode(1, tasks=[open_task(1)], children=[ProjectNode(2)])  # lists are normalised
    assert plain.tasks == (open_task(1),) and plain.children == (ProjectNode(2),)
    assert (plain.state, plain.archived) == (None, False)


# =================================================================== containers: cancelled / archived sub-projects
def test_a_cancelled_subproject_drops_its_whole_subtree_and_counts_it():
    grandchild = node(3, [open_task(4)])
    cancelled = node(2, [open_task(2), open_task(3)], [grandchild], state="cancelled")
    aggregate = aggregate_progress(node(1, [done_task(1)], [cancelled]))
    d = aggregate.denominators
    assert aggregate.percent == 100.0
    assert (d.total, d.eligible, d.excluded_container, d.excluded_cancelled, d.excluded_archived) == (
        4,
        1,
        3,
        0,
        0,
    )
    assert aggregate.completed_task_ratio == 100.0 and aggregate.remaining.hours is None


@pytest.mark.parametrize(
    ("state", "archived", "dropped"),
    [
        ("cancelled", False, True),
        ("cancelled", True, True),
        ("in_progress", True, True),
        ("not_started", True, True),
        ("on_hold", True, True),
        (None, True, True),  # unknown state: not completed, so an archived container is unfinished
        ("completed", True, False),  # an archived finished sub-project still counts as done work
        ("completed", False, False),
        ("in_progress", False, False),
        ("blocked", False, False),
        (None, False, False),
    ],
)
def test_container_eligibility_follows_the_task_rule(state, archived, dropped):
    child = node(2, [open_task(2)], state=state, archived=archived)
    aggregate = aggregate_progress(node(1, [done_task(1)], [child]))
    d = aggregate.denominators
    assert d.total == 2
    if dropped:
        assert (aggregate.percent, d.eligible, d.excluded_container) == (100.0, 1, 1)
    else:
        assert (aggregate.percent, d.eligible, d.excluded_container) == (50.0, 2, 0)


def test_a_live_subproject_below_a_dropped_one_is_dropped_too():
    inner = node(3, [open_task(2)], state="in_progress")
    aggregate = aggregate_progress(node(1, [done_task(1)], [node(2, [], [inner], state="cancelled")]))
    assert aggregate.percent == 100.0 and aggregate.denominators.excluded_container == 1


def test_a_task_that_is_also_reachable_through_a_live_path_counts_once():
    shared = open_task(5)
    for dropped_id, live_id in (
        (2, 3),
        (3, 2),
    ):  # which sibling comes first (or has the lower id) is irrelevant
        dropped = node(dropped_id, [shared], state="cancelled")
        live = node(live_id, [shared])
        for children in ([dropped, live], [live, dropped]):
            aggregate = aggregate_progress(node(1, [done_task(1)], children))
            d = aggregate.denominators
            assert (d.total, d.eligible, d.excluded_container, d.duplicates_ignored) == (2, 2, 0, 1)
            assert aggregate.percent == 50.0


def test_the_tasks_own_status_wins_over_the_container():
    cancelled = node(
        2, [task(2, "cancelled"), open_task(3, archived=True), done_task(4), open_task(5)], state="cancelled"
    )
    d = aggregate_progress(node(1, [done_task(1)], [cancelled])).denominators
    assert (d.total, d.eligible, d.excluded_cancelled, d.excluded_archived, d.excluded_container) == (
        5,
        1,
        1,
        1,
        2,
    )
    assert d.total == d.eligible + d.excluded_cancelled + d.excluded_archived + d.excluded_container


def test_the_root_is_the_project_being_asked_about_its_own_flags_never_prune():
    root = node(1, [done_task(1), open_task(2)], [node(2, [open_task(3)])], state="cancelled", archived=True)
    aggregate = aggregate_progress(root)
    assert aggregate.denominators.eligible == 3 and aggregate.denominators.excluded_container == 0
    assert aggregate.percent == pytest.approx(100 / 3)
    assert aggregate.issues == ()  # a cancelled project is never checked for status contradictions


def test_a_dropped_subproject_is_no_part_of_the_equal_subproject_average():
    done = node(2, [done_task(1)])
    dropped = node(3, [open_task(2), open_task(3)], state="cancelled")
    open_part = node(4, [open_task(4)])
    archived_done = node(5, [done_task(5)], state="completed", archived=True)
    aggregate = aggregate_progress(node(1, [], [done, dropped, open_part]), "equal_subprojects")
    assert aggregate.percent == 50.0  # not 100/3: the cancelled sub-project is not a part
    d = aggregate.denominators
    assert (d.units_total, d.units_used, d.excluded_container) == (2, 2, 2)
    kept = aggregate_progress(node(1, [], [done, dropped, open_part, archived_done]), "equal_subprojects")
    assert kept.percent == pytest.approx(200 / 3) and kept.denominators.units_total == 3


def test_a_dropped_subproject_below_a_live_one_leaves_that_one_unchanged():
    inner_dropped = node(3, [open_task(2)], state="in_progress", archived=True)
    outer = node(2, [done_task(1)], [inner_dropped])
    aggregate = aggregate_progress(node(1, [], [outer]), "equal_subprojects")
    assert aggregate.percent == 100.0 and aggregate.denominators.units_total == 1


def test_container_flags_never_hide_data_errors_in_dropped_subtrees():
    dropped = node(2, [done_task(1)], state="cancelled")
    with pytest.raises(ValueError, match="different data"):
        aggregate_progress(node(1, [open_task(1)], [dropped]))
    with pytest.raises(ValueError, match="more than once"):
        aggregate_progress(node(1, [], [dropped, node(2)]))
    same = aggregate_progress(node(1, [done_task(1)], [dropped]))
    assert (same.denominators.total, same.denominators.duplicates_ignored) == (1, 1)


def test_container_exclusions_are_shown_as_a_denominator_line():
    root = node(1, [done_task(1)], [node(2, [open_task(2), open_task(3)], state="cancelled")])
    lines = aggregate_detail_lines(aggregate_progress(root))
    assert t("progress.excluded_container", n=2) in lines
    assert all(HEBREW.search(line) and not LATIN.search(line) for line in lines)
    plain = aggregate_detail_lines(aggregate_progress(node(1, [done_task(1)])))
    assert not any("תת-פרויקט שבוטל" in line for line in plain)  # zero exclusions are not listed


def _with_container_states(rng: random.Random, tree: ProjectNode, *, root: bool = True) -> ProjectNode:
    state = None if root else rng.choice([None, "not_started", "in_progress", "completed", "cancelled"])
    return node(
        tree.id,
        tree.tasks,
        [_with_container_states(rng, child, root=False) for child in tree.children],
        state=state,
        archived=False if root else rng.random() < 0.3,
    )


def _reference_figures(tree: ProjectNode):
    """Independent recursive reference for the equal-weight figures of a tree with container states."""
    everything: dict[int, TaskInput] = {}
    reachable: set[int] = set()

    def visit(current: ProjectNode, live: bool) -> None:
        for item in current.tasks:
            everything[item.id] = item
            if live:
                reachable.add(item.id)
        for child in current.children:
            dropped = child.state == "cancelled" or (child.archived and child.state != "completed")
            visit(child, live and not dropped)

    visit(tree, True)
    cancelled = {i for i, item in everything.items() if item.state == "cancelled"}
    archived = {
        i
        for i, item in everything.items()
        if i not in cancelled and item.archived and item.state != "completed"
    }
    container = {i for i in everything if i not in cancelled | archived and i not in reachable}
    eligible = [everything[i] for i in everything if i not in cancelled | archived | container]
    values = [v for item in eligible if (v := task_progress(item).percent) is not None]
    return len(everything), len(cancelled), len(archived), len(container), len(eligible), values


def test_property_container_pruning_matches_an_independent_reference():
    rng = random.Random(20261210)
    for _ in range(250):
        tree = _with_container_states(rng, rand_tree(rng))
        total, cancelled, archived, container, eligible, values = _reference_figures(tree)
        for weighting in PROJECT_WEIGHTING:
            aggregate = aggregate_progress(tree, weighting)
            d = aggregate.denominators
            assert (d.total, d.excluded_cancelled, d.excluded_archived, d.excluded_container, d.eligible) == (
                total,
                cancelled,
                archived,
                container,
                eligible,
            )
            assert d.total == d.eligible + d.excluded_cancelled + d.excluded_archived + d.excluded_container
            assert d.eligible == d.used + d.excluded_no_weight + d.excluded_no_progress
        plain = aggregate_progress(tree)
        if values:
            assert plain.percent == pytest.approx(sum(values) / len(values))
        else:
            assert plain.percent is None


def test_property_container_pruning_does_not_depend_on_the_input_order():
    rng = random.Random(77)
    for _ in range(80):
        tree = _with_container_states(rng, rand_tree(rng))

        def mixed(current: ProjectNode) -> ProjectNode:
            tasks, children = list(current.tasks), [mixed(child) for child in current.children]
            rng.shuffle(tasks)
            rng.shuffle(children)
            return node(current.id, tasks, children, state=current.state, archived=current.archived)

        for weighting in PROJECT_WEIGHTING:
            assert aggregate_progress(mixed(tree), weighting) == aggregate_progress(tree, weighting)


# ============================================================================ project-level contradictions
@pytest.mark.parametrize(
    ("state", "tasks", "expected"),
    [
        ("completed", [done_task(1), open_task(2)], ("project_completed_open_tasks",)),
        ("completed", [done_task(1), task(2, "not_started", "binary")], ("project_completed_open_tasks",)),
        ("completed", [done_task(1), done_task(2)], ()),
        (
            "completed",
            [done_task(1), task(2, "cancelled"), open_task(3, archived=True)],
            (),
        ),  # excluded tasks
        ("completed", [done_task(1), open_task(2, archived=True)], ()),
        ("completed", [], ()),
        ("not_started", [open_task(1)], ("project_not_started_with_progress",)),  # a task is in progress
        ("not_started", [manual_task(1, 30, "waiting")], ("project_not_started_with_progress",)),
        ("not_started", [done_task(1)], ("project_not_started_with_progress",)),
        ("not_started", [task(1, "not_started", "binary"), task(2, "on_hold", "binary")], ()),
        ("not_started", [open_task(1, archived=True), task(2, "cancelled")], ()),
        ("not_started", [], ()),
        ("in_progress", [done_task(1), open_task(2)], ()),
        ("in_progress", [], ()),
        ("in_progress", [task(1, "cancelled")], ()),  # N/A is not 100
        ("in_progress", [done_task(1)], ("project_open_at_full_progress",)),
        ("waiting", [done_task(1)], ("project_open_at_full_progress",)),
        ("blocked", [done_task(1)], ("project_open_at_full_progress",)),
        ("on_hold", [done_task(1), done_task(2)], ("project_open_at_full_progress",)),
        ("cancelled", [open_task(1)], ()),
        ("cancelled", [done_task(1)], ()),
        (None, [done_task(1)], ()),  # no state: nothing to contradict
        (None, [open_task(1)], ()),
    ],
)
def test_project_level_contradictions(state, tasks, expected):
    aggregate = aggregate_progress(node(1, tasks, state=state))
    assert tuple(code for code in aggregate.issues if code.startswith("project_")) == expected


def test_project_contradictions_are_reported_never_corrected():
    tasks = [done_task(1), open_task(2)]
    plain = aggregate_progress(node(1, tasks))
    for state in STATES:
        checked = aggregate_progress(node(1, tasks, state=state))
        assert replace(checked, issues=()) == replace(plain, issues=())


def test_project_contradictions_use_the_unique_eligible_tasks_of_the_whole_tree():
    deep = node(2, [], [node(3, [open_task(7)])])
    assert aggregate_progress(node(1, [done_task(1)], [deep], state="completed")).issues == (
        "project_completed_open_tasks",
    )
    dropped = node(2, [open_task(7)], state="cancelled")  # a cancelled sub-project does not contradict
    assert aggregate_progress(node(1, [done_task(1)], [dropped], state="completed")).issues == ()


def test_project_contradictions_join_the_coverage_issues_in_canonical_order():
    tasks = [done_task(1), manual_task(2, None), open_task(3, archived=True)]
    issues = aggregate_progress(node(1, tasks, state="not_started")).issues
    assert issues == ("project_not_started_with_progress", "tasks_without_progress")
    assert issues == tuple(sorted(issues, key=ISSUE_CODES.index))


def test_project_contradictions_follow_the_selected_weighting_for_the_full_progress_check():
    tasks = [done_task(1, estimated_effort_h=2), open_task(2)]  # only the first task carries an effort weight
    assert (
        "project_open_at_full_progress"
        in aggregate_progress(node(1, tasks, state="in_progress"), "effort").issues
    )
    assert aggregate_progress(node(1, tasks, state="in_progress")).issues == ()


# ====================================================================================== superseded stages
def test_a_superseded_latest_visit_is_history_and_never_crashes_the_figure():
    visits = [
        StageInput("a", "completed", visit_no=1),
        StageInput("a", "superseded", visit_no=2),
        StageInput("b", "pending"),
    ]
    result = stage_progress(visits)
    assert (result.completed, result.counted, result.superseded_excluded, result.percent) == (1, 2, 0, 50.0)
    assert result.issues == ()


def test_a_stage_whose_visits_are_all_superseded_is_excluded_and_counted():
    visits = [
        StageInput("a", "superseded", visit_no=1),
        StageInput("a", "superseded", visit_no=2),
        StageInput("b", "completed"),
        StageInput("c", "superseded"),
    ]
    result = stage_progress(visits)
    assert (result.completed, result.counted, result.skipped_excluded, result.superseded_excluded) == (
        1,
        1,
        0,
        2,
    )
    assert result.percent == 100.0 and result.issues == ()
    assert stage_detail_lines(result) == [
        t("progress.stages_completed", done=1, total=1),
        t("progress.stages_superseded", n=2),
    ]


def test_only_superseded_stages_mean_not_applicable_not_zero():
    result = stage_progress([StageInput("a", "superseded"), StageInput("b", "superseded", visit_no=4)])
    assert result.percent is None and result.counted == 0 and result.superseded_excluded == 2
    assert result.issues == ("no_stages_counted",)
    assert stage_detail_lines(result) == [t("progress.stages_superseded", n=2)]


def test_superseded_visits_do_not_hide_the_duplicate_visit_check():
    with pytest.raises(ValueError, match="more than once"):
        stage_progress([StageInput("a", "superseded", visit_no=2), StageInput("a", "completed", visit_no=2)])


def test_property_stage_progress_with_superseded_visits_matches_a_reference():
    rng = random.Random(90210)
    statuses = ["pending", "active", "completed", "skipped", "returned", "superseded"]
    for _ in range(300):
        given = []
        for key in range(rng.randint(0, 6)):
            for visit in rng.sample(range(1, 6), rng.randint(1, 4)):
                given.append(StageInput(f"k{key}", rng.choice(statuses), rng.random() < 0.3, visit))
        result = stage_progress(given)
        current = {}
        for item in given:
            if item.status != "superseded" and (
                item.key not in current or item.visit_no > current[item.key].visit_no
            ):
                current[item.key] = item
        counted = [s for s in current.values() if not (s.status == "skipped" and s.optional)]
        assert result.counted == len(counted)
        assert result.completed == sum(1 for s in counted if s.status == "completed")
        assert result.skipped_excluded == len(current) - len(counted)
        assert result.superseded_excluded == len({s.key for s in given}) - len(current)
        mixed = list(given)
        rng.shuffle(mixed)
        assert stage_progress(mixed) == result


# ===================================================================================== milestone progress
def milestones(spec: str):
    """``milestones("rrpc")``: r reached, p pending, c cancelled; ids 1, 2, ..."""
    names = {"r": "reached", "p": "pending", "c": "cancelled"}
    return [MilestoneInput(i, names[letter]) for i, letter in enumerate(spec, 1)]


@pytest.mark.parametrize(
    ("spec", "percent", "reached", "counted", "cancelled"),
    [
        ("rrp", 200 / 3, 2, 3, 0),
        ("rrrrp", 80.0, 4, 5, 0),
        ("p", 0.0, 0, 1, 0),
        ("r", 100.0, 1, 1, 0),
        ("rrcp", 200 / 3, 2, 3, 1),  # a cancelled milestone leaves the denominator
        ("cc", None, 0, 0, 2),
        ("", None, 0, 0, 0),
    ],
)
def test_milestone_completion_is_reached_over_counted(spec, percent, reached, counted, cancelled):
    result = milestone_progress(milestones(spec))
    if percent is None:
        assert result.percent is None
    else:
        assert result.percent == pytest.approx(percent)
    assert (result.reached, result.counted, result.cancelled_excluded) == (reached, counted, cancelled)
    assert result.basis is Basis.MILESTONES
    assert result.issues == (() if counted else ("no_milestones_counted",))


def test_milestone_completion_is_a_separate_figure_from_task_and_stage_progress():
    assert type(milestone_progress([])) is not type(stage_progress([]))
    assert type(milestone_progress([])) is not type(aggregate_progress(node(1)))
    assert list(inspect.signature(milestone_progress).parameters) == ["milestones"]
    tree = node(1, [done_task(1)])
    before = aggregate_progress(tree)
    milestone_progress(milestones("rp"))
    assert aggregate_progress(tree) == before  # pure: nothing is shared or blended


def test_milestone_progress_validation():
    with pytest.raises(ValueError, match="milestone state"):
        MilestoneInput(1, "done")
    with pytest.raises(ValueError, match="more than once"):
        milestone_progress([MilestoneInput(1, "reached"), MilestoneInput(1, "pending")])
    with pytest.raises(TypeError, match="MilestoneInput"):
        milestone_progress(["reached"])  # type: ignore[list-item]
    assert milestone_progress(iter(milestones("rp"))).percent == 50.0  # any iterable, including a generator
    for state in MILESTONE_STATES:
        assert MilestoneInput(1, state).state == state


def test_milestone_progress_is_independent_of_the_input_order():
    rng = random.Random(3)
    given = milestones("rrrpppcc")
    expected = milestone_progress(given)
    for _ in range(20):
        mixed = list(given)
        rng.shuffle(mixed)
        assert milestone_progress(mixed) == expected


def test_milestone_detail_lines_and_label():
    lines = milestone_detail_lines(milestone_progress(milestones("rrpc")))
    assert lines == [
        t("progress.milestones_reached", done=2, total=3),
        t("progress.milestones_cancelled", n=1),
    ]
    assert milestone_detail_lines(milestone_progress(milestones("rr"))) == [
        t("progress.milestones_reached", done=2, total=2)
    ]
    assert milestone_detail_lines(milestone_progress([])) == []
    assert milestone_detail_lines(milestone_progress(milestones("c"))) == [
        t("progress.milestones_cancelled", n=1)
    ]
    assert basis_label(Basis.MILESTONES) == t("progress.basis.milestones")
    for line in lines:
        assert HEBREW.search(line) and not LATIN.search(line)


# ============================================================================================ Hebrew wording
@pytest.mark.parametrize("hours", [0.5, 1, 2, 3, 10, 11, 100])
def test_remaining_effort_line_has_no_number_agreement(hours):
    line = t("progress.remaining_effort", hours=hours)
    assert not re.search(r"\d\s*שעות", line), line  # a plural noun straight after a number is wrong for 1
    assert str(hours) in line


def test_new_issue_messages_name_the_project_and_the_milestone():
    for code in (
        "project_completed_open_tasks",
        "project_not_started_with_progress",
        "project_open_at_full_progress",
    ):
        assert "פרויקט" in issue_message(code) and ISSUES[code].kind == "contradiction"
    assert (
        "אבני דרך" in issue_message("no_milestones_counted")
        and ISSUES["no_milestones_counted"].kind == "missing_data"
    )
