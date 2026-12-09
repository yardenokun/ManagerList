"""Adversarial tests for the pure progress engine (written by an independent reviewer).

Strategy: re-derive every figure from the spec with exact ``Fraction`` arithmetic (an oracle that shares no code
with ``core/progress.py``), sweep the whole state x mode x steps space, attack numeric extremes, prove determinism
across interpreter hash seeds and purity of the import, and feed the engine the rows a real database can hold.
Tests under "KNOWN DEFECTS" are expected to fail until the engine is fixed.
"""

from __future__ import annotations

import copy
import itertools
import math
import os
import pickle
import random
import subprocess
import sys
import time
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from researchmanager.core.constants import PROGRESS_MODES, PROJECT_WEIGHTING, STATES
from researchmanager.core.progress import (
    ISSUE_CODES,
    Basis,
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
    project_progress,
    stage_detail_lines,
    stage_progress,
    task_progress,
)

REPO = Path(__file__).resolve().parents[1]
NAN = math.nan
INF = math.inf


# ============================================================================================ local builders
def S(state: str = "open", fraction=None, weight=None, removed: bool = False) -> StepInput:  # noqa: N802
    return StepInput(state=state, fraction=fraction, weight=weight, removed=removed)


def T(task_id: int, state: str = "in_progress", mode: str = "auto", steps=(), **kw) -> TaskInput:  # noqa: N802
    return TaskInput(id=task_id, state=state, mode=mode, steps=tuple(steps), **kw)


def N(node_id: int, tasks=(), children=()) -> ProjectNode:  # noqa: N802
    return ProjectNode(id=node_id, tasks=tuple(tasks), children=tuple(children))


# ======================================================================================== independent oracle
def o_task(task: TaskInput) -> Fraction | None:
    """Spec section 11 for VALID data only, in exact arithmetic. None = N/A (cancelled / manual without value)."""
    if task.state == "cancelled":
        return None
    if task.state == "completed":
        return Fraction(100)
    applicable = [s for s in task.steps if s.state != "na" and not s.removed]
    mode = task.mode
    if mode == "auto":
        mode = "equal_steps" if applicable else "binary"
    elif mode in ("equal_steps", "weighted_steps") and not applicable:
        mode = "binary"
    if mode == "binary":
        return Fraction(0)
    if mode == "equal_steps":
        return Fraction(100 * sum(1 for s in applicable if s.state == "done"), len(applicable))
    if mode == "weighted_steps":
        weights = [Fraction(s.weight) if s.weight is not None else Fraction(1) for s in applicable]
        credits = [Fraction(1) if s.state == "done" else Fraction(s.fraction or 0) for s in applicable]
        return 100 * sum(w * c for w, c in zip(weights, credits, strict=True)) / sum(weights)
    return None if task.manual_percent is None else Fraction(task.manual_percent)


def o_kind(task: TaskInput) -> str:
    if task.state == "cancelled":
        return "cancelled"
    if task.archived and task.state != "completed":
        return "archived"
    return "eligible"


def o_weight(task: TaskInput, weighting: str) -> Fraction | None:
    if weighting == "effort":
        v = task.estimated_effort_h
    elif weighting == "custom":
        v = task.agg_weight
    else:
        return Fraction(1)
    return Fraction(v) if v is not None and v > 0 else None


def o_walk(root: ProjectNode, depth: int = 0, out=None):
    out = [] if out is None else out
    out.append((root, depth))
    for child in root.children:
        o_walk(child, depth + 1, out)
    return out


def o_home(root: ProjectNode) -> dict[int, tuple[int, int, TaskInput]]:
    """task id -> (depth, node id, task) of the shallowest, then lowest-id, node holding it."""
    home: dict[int, tuple[int, int, TaskInput]] = {}
    for node, depth in o_walk(root):
        for task in node.tasks:
            cur = home.get(task.id)
            if cur is None or (depth, node.id) < (cur[0], cur[1]):
                home[task.id] = (depth, node.id, task)
    return home


def o_mean(values: list[Fraction]) -> Fraction | None:
    return sum(values) / len(values) if values else None


def o_subprojects(node: ProjectNode, home) -> Fraction | None:
    own = [o_task(t) for d, nid, t in home.values() if nid == node.id and o_kind(t) == "eligible"]
    parts = [r for c in node.children if (r := o_subprojects(c, home)) is not None]
    own_mean = o_mean([v for v in own if v is not None])
    if own_mean is not None:
        parts.append(own_mean)
    return o_mean(parts)


def o_aggregate(root: ProjectNode, weighting: str):
    home = o_home(root)
    uniq = [t for _d, _n, t in home.values()]
    elig = [t for t in uniq if o_kind(t) == "eligible"]
    pairs, no_weight, no_progress = [], 0, 0
    for t in elig:
        w, p = o_weight(t, weighting), o_task(t)
        if w is None:
            no_weight += 1
        elif p is None:
            no_progress += 1
        else:
            pairs.append((w, p))
    if weighting == "equal_subprojects":
        percent = o_subprojects(root, home)
    else:
        percent = sum(w * p for w, p in pairs) / sum(w for w, _ in pairs) if pairs else None
    remaining = [
        Fraction(t.estimated_effort_h) * (100 - o_task(t)) / 100
        for t in elig
        if t.estimated_effort_h is not None and t.estimated_effort_h >= 0 and o_task(t) is not None
    ]
    return {
        "percent": percent,
        "total": len(uniq),
        "eligible": len(elig),
        "cancelled": sum(1 for t in uniq if o_kind(t) == "cancelled"),
        "archived": sum(1 for t in uniq if o_kind(t) == "archived"),
        "used": len(pairs),
        "no_weight": no_weight,
        "no_progress": no_progress,
        "completed": sum(1 for t in elig if t.state == "completed"),
        "ratio": Fraction(100 * sum(1 for t in elig if t.state == "completed"), len(elig)) if elig else None,
        "remaining": sum(remaining) if remaining else None,
        "rem_counted": len(remaining),
        "rem_missing": sum(1 for t in elig if t.estimated_effort_h is None or t.estimated_effort_h < 0),
    }


# ============================================================================================== random inputs
def rand_step(rng: random.Random) -> StepInput:
    state = rng.choice(["open", "open", "done", "done", "na"])
    weight = rng.choice([None, None, 1, 2, 0.5, 3.25, 10])
    removed = rng.random() < 0.15
    fraction = None
    if state == "open" and rng.random() < 0.4:
        fraction = rng.choice([0.0, 0.25, 0.5, 0.9])
    if state == "done" and rng.random() < 0.2:
        fraction = 1.0
    return StepInput(state=state, fraction=fraction, weight=weight, removed=removed)


def rand_task(rng: random.Random, task_id: int) -> TaskInput:
    steps = tuple(rand_step(rng) for _ in range(rng.choice([0, 0, 1, 2, 3, 5, 8])))
    return TaskInput(
        id=task_id,
        state=rng.choice(STATES),
        mode=rng.choice(PROGRESS_MODES),
        steps=steps,
        manual_percent=rng.choice([None, 0, 12.5, 50, 99.9, 100]),
        archived=rng.random() < 0.2,
        estimated_effort_h=rng.choice([None, 0, 0.5, 2, 8, 40]),
        agg_weight=rng.choice([None, 1, 2.5, 7]),
    )


def rand_tree(rng: random.Random, next_task: list[int], next_node: list[int], depth: int = 0) -> ProjectNode:
    node_id = next_node[0]
    next_node[0] += 1
    tasks = []
    for _ in range(rng.choice([0, 1, 2, 4])):
        next_task[0] += 1
        tasks.append(rand_task(rng, next_task[0]))
    children = ()
    if depth < 3:
        children = tuple(
            rand_tree(rng, next_task, next_node, depth + 1) for _ in range(rng.choice([0, 0, 1, 2, 3]))
        )
    return N(node_id, tasks, children)


def with_shared_duplicates(rng: random.Random, root: ProjectNode) -> ProjectNode:
    """Copy some tasks (identical data) into other nodes, the way nested queries / collaborators do."""
    nodes = o_walk(root)
    pool = [t for n, _ in nodes for t in n.tasks]
    if not pool:
        return root
    extra: dict[int, list[TaskInput]] = {}
    for _ in range(rng.choice([0, 1, 3, 6])):
        extra.setdefault(rng.choice(nodes)[0].id, []).append(rng.choice(pool))

    def rebuild(n: ProjectNode) -> ProjectNode:
        return N(n.id, (*n.tasks, *extra.get(n.id, ())), [rebuild(c) for c in n.children])

    return rebuild(root)


# ============================================================================== 1. oracle: single tasks
VALID_TASK_CASES = 4000


def test_task_progress_matches_the_exact_oracle_on_random_valid_tasks():
    rng = random.Random(20260101)
    checked_none = 0
    for i in range(VALID_TASK_CASES):
        task = rand_task(rng, i + 1)
        expected = o_task(task)
        got = task_progress(task)
        if expected is None:
            checked_none += 1
            assert got.percent is None, task
        else:
            assert got.percent is not None, task
            assert abs(Fraction(got.percent) - expected) < Fraction(1, 10**9), (task, got)
    assert checked_none > 50  # the sample really contains N/A cases


# =========================================================================== 2. whole state x mode x steps space
_LETTER = {
    "d": dict(state="done"),
    "o": dict(state="open"),
    "p": dict(state="open", fraction=0.5),
    "n": dict(state="na"),
    "x": dict(state="open", removed=True),
    "y": dict(state="done", removed=True),
}
PATTERNS = (
    [""]
    + ["".join(p) for n in (1, 2) for p in itertools.product("dopnxy", repeat=n)]
    + ["".join(p) for p in itertools.product("dopn", repeat=3)]
)


def _steps(pattern: str, weights: bool) -> tuple[StepInput, ...]:
    return tuple(
        StepInput(**_LETTER[c], weight=(i + 1.5 if weights else None)) for i, c in enumerate(pattern)
    )


def test_exhaustive_state_mode_steps_sweep_keeps_every_invariant():
    codes = set(ISSUE_CODES)
    seen = 0
    for state, mode, pattern, weights, manual in itertools.product(
        STATES, PROGRESS_MODES, PATTERNS, (False, True), (None, 0.0, 40.0, 100.0, 101.0, -1.0, NAN)
    ):
        task = T(1, state, mode, _steps(pattern, weights), manual_percent=manual)
        r = task_progress(task)
        seen += 1
        applicable = [s for s in task.steps if s.state != "na" and not s.removed]
        # shape
        assert set(r.issues) <= codes
        assert list(r.issues) == [c for c in ISSUE_CODES if c in r.issues], "canonical order, no duplicates"
        if state == "cancelled":
            assert (r.percent, r.basis, r.issues) == (None, Basis.CANCELLED, ())
            continue
        assert r.basis is not Basis.CANCELLED
        if r.percent is not None:
            assert 0.0 <= r.percent <= 100.0
        elif state != "completed":
            assert r.basis is Basis.MANUAL and mode == "manual"
        if r.numerator is not None:
            assert r.basis in (Basis.EQUAL_STEPS, Basis.WEIGHTED_STEPS)
            assert r.denominator and r.denominator > 0
            assert r.percent == pytest.approx(100 * r.numerator / r.denominator, abs=1e-9)
        else:
            assert r.denominator is None
        assert (not r.partial) or r.basis is Basis.WEIGHTED_STEPS
        # status override
        if state == "completed":
            assert r.percent == 100.0
            if any(s.state != "done" for s in applicable):
                assert "completed_open_steps" in r.issues
        if r.basis is Basis.COMPLETED:
            assert state == "completed" and r.numerator is None
        # contradictions are reported, never corrected
        if state == "not_started" and r.percent:
            assert "not_started_with_progress" in r.issues
        if state in ("in_progress", "waiting", "blocked", "on_hold") and r.percent == 100.0:
            assert "open_at_full_progress" in r.issues
        # statelessness: asking twice gives the same answer
        assert task_progress(task) == r
    assert seen > 40000


def test_reopening_has_no_memory_the_result_equals_a_fresh_computation():
    rng = random.Random(7)
    for i in range(500):
        task = rand_task(rng, i + 1)
        if task.state != "completed":
            continue
        reopened = task_progress(replace(task, state="in_progress"))
        fresh = task_progress(
            T(task.id, "in_progress", task.mode, task.steps, manual_percent=task.manual_percent)
        )
        assert reopened == fresh


# ================================================================================ 3. oracle: aggregation
@pytest.mark.parametrize("weighting", PROJECT_WEIGHTING)
def test_aggregate_matches_the_exact_oracle_on_random_trees_with_shared_tasks(weighting):
    rng = random.Random(424242 + len(weighting))
    na_cases = 0
    for _ in range(400):
        tree = with_shared_duplicates(rng, rand_tree(rng, [0], [1]))
        exp = o_aggregate(tree, weighting)
        got = aggregate_progress(tree, weighting)
        d = got.denominators
        assert (d.total, d.eligible, d.excluded_cancelled, d.excluded_archived) == (
            exp["total"],
            exp["eligible"],
            exp["cancelled"],
            exp["archived"],
        )
        assert (d.used, d.excluded_no_weight, d.excluded_no_progress, d.completed) == (
            exp["used"],
            exp["no_weight"],
            exp["no_progress"],
            exp["completed"],
        )
        if exp["percent"] is None:
            na_cases += 1
            assert got.percent is None
        else:
            assert got.percent is not None
            assert abs(Fraction(got.percent) - exp["percent"]) < Fraction(1, 10**9)
        if exp["ratio"] is None:
            assert got.completed_task_ratio is None
        else:
            assert abs(Fraction(got.completed_task_ratio) - exp["ratio"]) < Fraction(1, 10**9)
        r = got.remaining
        assert (r.tasks_counted, r.tasks_without_estimate) == (exp["rem_counted"], exp["rem_missing"])
        if exp["remaining"] is None:
            assert r.hours is None
        else:
            assert abs(Fraction(r.hours) - exp["remaining"]) < Fraction(1, 10**8)
    assert na_cases > 5


@pytest.mark.parametrize("weighting", PROJECT_WEIGHTING)
def test_denominator_partitions_always_hold(weighting):
    rng = random.Random(99)
    for _ in range(300):
        tree = with_shared_duplicates(rng, rand_tree(rng, [0], [1]))
        d = aggregate_progress(tree, weighting).denominators
        assert d.total == d.eligible + d.excluded_cancelled + d.excluded_archived
        assert d.eligible == d.used + d.excluded_no_weight + d.excluded_no_progress
        assert d.completed <= d.eligible
        assert min(d.total, d.eligible, d.used, d.completed, d.duplicates_ignored) >= 0


def test_effort_remaining_is_consistent_with_the_effort_weighted_percent():
    # With every task estimated and weighted by that estimate: remaining = total * (100 - percent) / 100.
    rng = random.Random(5)
    for _ in range(100):
        tasks = [
            T(
                i,
                "in_progress",
                "manual",
                manual_percent=rng.choice([0, 25, 50, 75, 100]),
                estimated_effort_h=rng.choice([1, 2, 4, 8]),
                agg_weight=1,
            )
            for i in range(1, rng.randint(2, 9))
        ]
        agg = aggregate_progress(N(1, tasks), "effort")
        total = sum(t.estimated_effort_h for t in tasks)
        assert agg.remaining.hours == pytest.approx(total * (100 - agg.percent) / 100, abs=1e-9)


def test_task_and_node_order_never_changes_any_figure_not_even_the_float_bits():
    rng = random.Random(31337)
    for weighting in PROJECT_WEIGHTING:
        for _ in range(60):
            tree = with_shared_duplicates(rng, rand_tree(rng, [0], [1]))
            base = aggregate_progress(tree, weighting)

            def shuffled(n: ProjectNode) -> ProjectNode:
                tasks, kids = list(n.tasks), [shuffled(c) for c in n.children]
                rng.shuffle(tasks)
                rng.shuffle(kids)
                return N(n.id, tasks, kids)

            for _k in range(3):
                assert aggregate_progress(shuffled(tree), weighting) == base


# ========================================================================= 4. hand-made adversarial scenarios
def test_inputs_are_not_mutated_and_results_are_hashable_and_picklable():
    tree = N(
        1,
        [
            T(
                1,
                "in_progress",
                "weighted_steps",
                [S("done", weight=2), S("open", 0.5, 1)],
                estimated_effort_h=3,
            )
        ],
        [N(2, [T(2, "completed", "manual", manual_percent=50, archived=True)])],
    )
    before = copy.deepcopy(tree)
    results = [aggregate_progress(tree, w) for w in PROJECT_WEIGHTING]
    task = tree.tasks[0]
    results.append(task_progress(task))
    results.append(stage_progress([StageInput("a", "completed"), StageInput("b", "active")]))
    assert tree == before
    for r in results:
        assert pickle.loads(pickle.dumps(r)) == r
        hash(r)


def test_zero_percent_is_not_not_applicable_and_vice_versa():
    zero = aggregate_progress(N(1, [T(1, "in_progress", "binary")]))
    assert zero.percent == 0.0 and zero.percent is not None
    empty = aggregate_progress(N(1))
    assert empty.percent is None and empty.completed_task_ratio is None and empty.remaining.hours is None
    assert "no_eligible_tasks" in empty.issues
    only_cancelled = aggregate_progress(N(1, [T(1, "cancelled"), T(2, "cancelled", archived=True)]))
    assert only_cancelled.percent is None and only_cancelled.denominators.excluded_cancelled == 2
    only_archived = aggregate_progress(N(1, [T(1, "in_progress", archived=True)]))
    assert only_archived.percent is None and only_archived.denominators.excluded_archived == 1


def test_a_cancelled_task_never_drags_an_average_down_or_up():
    live = [T(1, "completed", "binary"), T(2, "in_progress", "binary")]
    base = aggregate_progress(N(1, live)).percent
    for extra in (T(3, "cancelled", "manual", manual_percent=0), T(4, "cancelled", "binary", archived=True)):
        assert aggregate_progress(N(1, [*live, extra])).percent == base == 50.0


def test_archived_completed_counts_as_done_archived_open_does_not():
    agg = aggregate_progress(
        N(1, [T(1, "completed", archived=True), T(2, "blocked", archived=True), T(3, "waiting")])
    )
    d = agg.denominators
    assert (d.total, d.eligible, d.excluded_archived, d.completed) == (3, 2, 1, 1)
    assert agg.percent == 50.0


def test_the_same_task_in_every_node_of_a_deep_chain_counts_once_in_every_weighting():
    shared = T(7, "completed", "binary", estimated_effort_h=5, agg_weight=2)
    other = T(8, "in_progress", "binary", estimated_effort_h=5, agg_weight=2)
    chain = N(1, [other])
    for node_id in range(2, 40):
        chain = N(node_id, [shared], [chain])
    chain = N(100, [shared], [chain])
    for weighting in ("equal_tasks", "effort", "custom"):
        agg = aggregate_progress(chain, weighting)
        assert agg.denominators.total == 2 and agg.denominators.duplicates_ignored == 38
        assert agg.percent == 50.0


def test_same_id_with_different_data_raises_even_when_only_one_step_differs():
    a = T(1, "in_progress", "equal_steps", [S("done"), S("open")])
    b = T(1, "in_progress", "equal_steps", [S("done"), S("done")])
    with pytest.raises(ValueError):
        aggregate_progress(N(1, [a], [N(2, [b])]))
    with pytest.raises(ValueError):
        aggregate_progress(N(1, [a, b]))
    with pytest.raises(ValueError):
        aggregate_progress(N(1, [a], [N(1)]))  # node id used twice


def test_unknown_values_fail_fast_with_value_error_everywhere():
    with pytest.raises(ValueError):
        aggregate_progress(N(1), "nonsense")
    with pytest.raises(ValueError):
        aggregate_progress(N(1), "")
    with pytest.raises(ValueError):
        project_progress("percent")
    with pytest.raises(ValueError):
        project_progress("tasks")  # no tree
    with pytest.raises(ValueError):
        StageInput("a", "done")  # not a stage status
    with pytest.raises(ValueError):
        StepInput(state="closed")
    with pytest.raises(ValueError):
        T(1, "archived")  # archived is a flag, not a state
    with pytest.raises(ValueError):
        T(1, "in_progress", "percent")
    with pytest.raises(TypeError):
        T(1, steps=("done",))


def test_dispatcher_never_reads_the_unselected_input():
    def exploding():
        raise AssertionError("the unselected stage input was read")
        yield  # pragma: no cover

    tree = N(1, [T(1, "completed", "binary")])
    assert project_progress("tasks", tree=tree, stages=exploding()).percent == 100.0
    assert project_progress("stages", tree=object(), stages=[StageInput("a", "completed")]).percent == 100.0
    # ... and the two metrics are never blended: the stage figure ignores a 0 % task tree entirely
    open_tree = N(1, [T(1, "in_progress", "binary")])
    assert project_progress("stages", tree=open_tree, stages=[StageInput("a", "completed")]).percent == 100.0
    assert project_progress("tasks", tree=open_tree, stages=[StageInput("a", "completed")]).percent == 0.0


def test_project_progress_exposes_exactly_one_metric():
    pt = project_progress("tasks", tree=N(1, [T(1, "completed", "binary")]))
    ps = project_progress("stages", stages=[StageInput("a", "pending")])
    assert (pt.aggregate is not None, pt.stage is None) == (True, True)
    assert (ps.aggregate is None, ps.stage is not None) == (True, True)
    with pytest.raises(ValueError):
        ProjectProgress("tasks", pt.aggregate, ps.stage)  # both set
    with pytest.raises(ValueError):
        ProjectProgress("stages", pt.aggregate, None)  # basis disagrees with the metric


def test_equal_subprojects_is_not_the_default_and_differs_from_it_on_unequal_subprojects():
    big = N(2, [T(i, "in_progress", "binary") for i in range(10, 19)])  # 9 open tasks
    small = N(3, [T(30, "completed", "binary")])  # 1 done task
    tree = N(1, children=[big, small])
    default = aggregate_progress(tree)
    assert default.percent == pytest.approx(10.0) and default.weighting == "equal_tasks"
    explicit = aggregate_progress(tree, "equal_subprojects")
    assert explicit.percent == pytest.approx(50.0) and explicit.basis is Basis.SUBPROJECTS_EQUAL
    for weighting in ("effort", "custom"):
        assert aggregate_progress(tree, weighting).percent is None  # nothing carries the weight
    assert project_progress("tasks", tree=tree).percent == pytest.approx(10.0)


def test_equal_subprojects_empty_children_are_counted_not_averaged_as_zero():
    done = N(2, [T(1, "completed", "binary")])
    empty = N(3)
    all_cancelled = N(4, [T(2, "cancelled")])
    agg = aggregate_progress(N(1, children=[done, empty, all_cancelled]), "equal_subprojects")
    assert agg.percent == 100.0
    assert (agg.denominators.units_total, agg.denominators.units_used) == (3, 1)


def test_equal_subprojects_never_changes_when_a_task_is_repeated_deeper():
    a = N(2, [T(1, "completed", "binary")])
    b = N(3, [T(2, "in_progress", "binary")])
    base = aggregate_progress(N(1, children=[a, b]), "equal_subprojects")
    deeper = N(1, children=[a, N(3, [T(2, "in_progress", "binary")], [N(4, [T(1, "completed", "binary")])])])
    assert aggregate_progress(deeper, "equal_subprojects").percent == base.percent == 50.0


def test_deep_and_wide_trees_do_not_blow_the_stack_and_stay_fast():
    chain = N(1, [T(1, "completed", "binary")])
    for i in range(2, 3001):
        chain = N(i, [T(i, "in_progress", "binary")], [chain])
    for weighting in PROJECT_WEIGHTING:
        assert aggregate_progress(chain, weighting).denominators.total == 3000
    wide = N(1, children=[N(10 + i, [T(10_000 + i, "completed", "binary")]) for i in range(5000)])
    start = time.perf_counter()
    assert aggregate_progress(wide, "equal_subprojects").percent == 100.0
    assert time.perf_counter() - start < 5.0


# ----------------------------------------------------------------------------------------------- stages
def test_stage_progress_is_independent_of_visit_input_order_and_uses_only_the_latest_visit():
    visits = [
        StageInput("a", "completed", visit_no=1),
        StageInput("a", "returned", visit_no=2),
        StageInput("a", "completed", visit_no=3),
        StageInput("b", "completed", visit_no=1),
        StageInput("b", "pending", visit_no=2),
        StageInput("c", "skipped", optional=True),
        StageInput("d", "active"),
    ]
    expected = stage_progress(visits)
    assert (expected.completed, expected.counted, expected.skipped_excluded, expected.percent) == (
        1,
        3,
        1,
        100 / 3,
    )
    rng = random.Random(3)
    for _ in range(50):
        shuffled = visits[:]
        rng.shuffle(shuffled)
        assert stage_progress(shuffled) == expected


def test_an_old_skipped_required_visit_is_history_not_a_current_issue():
    r = stage_progress([StageInput("a", "skipped", visit_no=1), StageInput("a", "completed", visit_no=2)])
    assert r.percent == 100.0 and r.issues == ()


def test_stage_position_is_never_a_percentage():
    # eight stages, the sixth active: the position (75 %) must not leak into the figure
    stages = [
        StageInput(f"s{i}", "completed" if i < 5 else ("active" if i == 5 else "pending")) for i in range(8)
    ]
    assert stage_progress(stages).percent == pytest.approx(100 * 5 / 8)
    assert stage_progress([StageInput("a", "active")]).percent == 0.0


def test_stage_progress_edge_cases():
    assert stage_progress([]).percent is None and "no_stages_counted" in stage_progress([]).issues
    only_optional = stage_progress([StageInput("a", "skipped", optional=True)])
    assert only_optional.percent is None and only_optional.skipped_excluded == 1
    required_skip = stage_progress([StageInput("a", "skipped"), StageInput("b", "completed")])
    assert required_skip.percent == 50.0 and "required_stage_skipped" in required_skip.issues
    with pytest.raises(ValueError):
        stage_progress([StageInput("a", "pending"), StageInput("a", "completed")])  # same visit twice
    # a one-shot generator works the same as a list
    assert stage_progress(iter([StageInput("a", "completed")])).percent == 100.0


# ---------------------------------------------------------------------------------------- determinism / purity
_DETERMINISM_SCRIPT = """
import random, sys
sys.path.insert(0, {tests!r})
import test_progress_adversarial as adv
from researchmanager.core.progress import aggregate_progress, task_progress, aggregate_detail_lines
rng = random.Random(1234)
out = []
for i in range(150):
    tree = adv.with_shared_duplicates(rng, adv.rand_tree(rng, [0], [1]))
    for w in ("equal_tasks", "effort", "custom", "equal_subprojects"):
        agg = aggregate_progress(tree, w)
        out.append(repr(agg))
        out.append("|".join(aggregate_detail_lines(agg)))
    out.append(repr(task_progress(adv.rand_task(rng, 1))))
print("\\n".join(out))
"""


def test_results_do_not_depend_on_the_interpreter_hash_seed():
    outputs = []
    for seed in ("0", "1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(REPO), "RM_STRICT_I18N": "1"}
        run = subprocess.run(
            [sys.executable, "-c", _DETERMINISM_SCRIPT.format(tests=str(REPO / "tests"))],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=REPO,
            env=env,
            timeout=120,
            check=False,
        )
        assert run.returncode == 0, run.stderr[-2000:]
        outputs.append(run.stdout)
    assert outputs[0] == outputs[1] == outputs[2]
    assert len(outputs[0]) > 1000


def test_importing_the_engine_pulls_in_no_qt_database_or_network_modules():
    code = (
        "import sys, researchmanager.core.progress\n"
        "banned = ('PySide6', 'shiboken6', 'sqlite3', '_sqlite3', 'socket', '_socket', 'ssl', 'http', 'urllib')\n"
        "print(' '.join(sorted(m for m in sys.modules if m.split('.')[0] in banned)))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    run = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=REPO,
        env=env,
        timeout=60,
        check=False,
    )
    assert run.returncode == 0, run.stderr[-1500:]
    assert run.stdout.strip() == "", run.stdout


# ------------------------------------------------------------------------------------------------- Hebrew
FORBIDDEN_IN_TEXT = ("None", "nan", "inf", "{", "}", "True", "False", "e+", "e-")


def _all_texts():
    for basis in Basis:
        yield basis_label(basis)
    yield basis_label(Basis.WEIGHTED_STEPS, partial=True)
    for code in ISSUE_CODES:
        yield issue_message(code)
    rng = random.Random(8)
    for _ in range(150):
        tree = with_shared_duplicates(rng, rand_tree(rng, [0], [1]))
        for weighting in PROJECT_WEIGHTING:
            yield from aggregate_detail_lines(aggregate_progress(tree, weighting))
        yield from stage_detail_lines(
            stage_progress(
                [
                    StageInput(
                        f"s{i}",
                        rng.choice(["pending", "active", "completed", "skipped", "returned"]),
                        optional=rng.random() < 0.5,
                    )
                    for i in range(rng.randint(0, 6))
                ]
            )
        )
        task = task_progress(rand_task(rng, 1))
        text = denominator_text(task.numerator, task.denominator)
        if text:
            yield text


def test_every_generated_text_is_hebrew_with_no_leaked_python_values():
    count = 0
    for text in _all_texts():
        count += 1
        assert any("א" <= ch <= "ת" for ch in text), text
        assert not any(bad in text for bad in FORBIDDEN_IN_TEXT), text
        latin = [ch for ch in text if ch.isascii() and ch.isalpha()]
        assert not latin, text
    assert count > 500


@pytest.mark.parametrize(
    ("num", "den", "text"),
    [
        (3, 5, "3 מתוך 5"),
        (0, 4, "0 מתוך 4"),
        (2.5, 10, "2.5 מתוך 10"),
        (0.1 + 0.2, 1, "0.3 מתוך 1"),
        (1234, 5000, "1,234 מתוך 5,000"),
    ],
)
def test_denominator_text_pattern(num, den, text):
    assert denominator_text(num, den) == text
    assert denominator_text(None, den) is None and denominator_text(num, None) is None


def test_basis_label_rejects_garbage_and_partial_only_matters_for_weighted():
    for bad in ("", "Weighted", "tasks", None, 3):
        with pytest.raises(ValueError):
            basis_label(bad)  # type: ignore[arg-type]
    for basis in Basis:
        if basis is not Basis.WEIGHTED_STEPS:
            assert basis_label(basis, partial=True) == basis_label(basis)
    assert basis_label(Basis.WEIGHTED_STEPS, True) != basis_label(Basis.WEIGHTED_STEPS, False)
    with pytest.raises(ValueError):
        issue_message("not_a_code")


# ----------------------------------------------------------------------------------- DB-legal rows (DB level)
_DB_STEP_ROWS = [  # (state, fraction, weight, removed) - everything the step CHECK constraints allow
    ("done", 1.0, None, False),
    ("done", 1.0, 2.5, False),
    ("open", 0.0, None, False),
    ("open", 0.0, 4.0, False),
    ("open", 0.5, None, False),
    ("open", 0.5, 3.0, False),
    ("open", 0.999, 1.0, False),
    ("na", 0.0, None, False),
    ("na", 0.7, 2.0, False),
    ("done", 1.0, 1.0, True),
    ("open", 0.3, 1.0, True),
]


def _db_insert_task(conn, i, state, mode, manual, agg, est, archived):
    conn.execute(
        "INSERT INTO task (uid, title, title_norm, state, progress_mode, manual_percent, agg_weight, "
        "estimated_effort_h, archived_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            f"u{i}",
            "משימה # % & ;",
            "משימה",
            state,
            mode,
            manual,
            agg,
            est,
            "2026-01-01T00:00:00Z" if archived else None,
            "2026-01-01T00:00:00Z",
            "2026-01-01T00:00:00Z",
        ),
    )
    return conn.execute("SELECT id FROM task WHERE uid = ?", (f"u{i}",)).fetchone()[0]


def test_engine_accepts_every_database_legal_row_and_its_results_fit_the_cache_columns(bare_session):
    conn = bare_session.conn
    conn.execute("BEGIN IMMEDIATE")  # one transaction: autocommit would fsync every one of the ~1000 inserts
    rng = random.Random(11)
    inputs: dict[int, TaskInput] = {}
    n = 0
    for state, mode in itertools.product(STATES, PROGRESS_MODES):
        for _ in range(6):
            n += 1
            manual = rng.choice([None, 0, 0.0, 33.3, 100])
            est = rng.choice([None, 0, 1.5, 12])
            agg = rng.choice([None, 0.1, 3])
            archived = rng.random() < 0.3
            task_id = _db_insert_task(conn, n, state, mode, manual, agg, est, archived)
            for pos, (s_state, frac, weight, removed) in enumerate(
                rng.sample(_DB_STEP_ROWS, rng.randint(0, 6))
            ):
                conn.execute(
                    "INSERT INTO step (uid, task_id, name, position, state, fraction, weight, removed_at, "
                    "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"s{n}-{pos}",
                        task_id,
                        "צעד",
                        pos,
                        s_state,
                        frac,
                        weight,
                        "2026-01-02T00:00:00Z" if removed else None,
                        "2026-01-01T00:00:00Z",
                        "2026-01-01T00:00:00Z",
                    ),
                )
    steps_by_task: dict[int, list[StepInput]] = {}
    for tid, s_state, frac, weight, removed_at in conn.execute(
        "SELECT task_id, state, fraction, weight, removed_at FROM step ORDER BY task_id, position, id"
    ):
        steps_by_task.setdefault(tid, []).append(StepInput(s_state, frac, weight, removed_at is not None))
    for row in conn.execute(
        "SELECT id, state, progress_mode, manual_percent, agg_weight, estimated_effort_h, archived_at FROM task"
    ).fetchall():
        tid, state, mode, manual, agg, est, archived_at = tuple(row)
        task = TaskInput(
            tid, state, mode, tuple(steps_by_task.get(tid, ())), manual, archived_at is not None, est, agg
        )
        inputs[tid] = task
        r = task_progress(task)
        # DB-legal data is valid data: no data-quality issue codes except the documented ones
        assert not {"manual_out_of_range", "step_weight_invalid", "step_fraction_invalid"} & set(r.issues), (
            task,
            r,
        )
        expected = o_task(task)
        assert (r.percent is None) == (expected is None)
        if expected is not None:
            assert abs(Fraction(r.percent) - expected) < Fraction(1, 10**9)
        # the cache write the DB layer will do must satisfy the CHECK constraints
        conn.execute(
            "UPDATE task SET progress_pct=?, progress_num=?, progress_den=?, progress_basis_txt=?, "
            "progress_partial=? WHERE id=?",
            (r.percent, r.numerator, r.denominator, r.basis.value, int(r.partial), tid),
        )
        conn.execute(
            "INSERT INTO progress_history (entity_kind, entity_id, occurred_at, percent, numerator, denominator, "
            "basis) VALUES ('task', ?, '2026-01-03T00:00:00Z', ?, ?, ?, ?)",
            (tid, r.percent, r.numerator, r.denominator, r.basis.value),
        )
    # a whole project over all of them, in every weighting
    root = N(1, tuple(inputs.values()))
    for weighting in PROJECT_WEIGHTING:
        agg = aggregate_progress(root, weighting)
        exp = o_aggregate(root, weighting)
        assert agg.denominators.total == len(inputs) == exp["total"]
        if exp["percent"] is None:
            assert agg.percent is None
        else:
            assert abs(Fraction(agg.percent) - exp["percent"]) < Fraction(1, 10**9)
        conn.execute(
            "INSERT INTO project (uid, name, name_norm, created_at, updated_at, progress_pct, progress_num,"
            " progress_den, progress_basis_txt) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                f"p-{weighting}",
                f"פרויקט {weighting}",
                f"פרויקט {weighting}",
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
                agg.percent,
                agg.denominators.used,
                agg.denominators.eligible,
                agg.basis.value,
            ),
        )
    conn.execute("COMMIT")


# =============================================================================== KNOWN DEFECTS (expected to fail)
def test_defect_finite_but_huge_step_weights_must_not_crash():
    steps = [S("done", weight=1e308), S("open", weight=1e308)]
    result = task_progress(T(1, "in_progress", "weighted_steps", steps))  # OverflowError in math.fsum today
    assert result.percent == pytest.approx(50.0)


def test_defect_huge_step_weights_must_not_saturate_to_one_hundred_percent():
    # 1e307 of 1e307 + 9e307 is 10 %; 100 * numerator overflows to inf and the clamp turns it into 100 %
    steps = [S("done", weight=1e307), S("open", weight=9e307)]
    result = task_progress(T(1, "in_progress", "weighted_steps", steps))
    assert result.percent == pytest.approx(10.0)


def test_defect_huge_custom_weights_must_not_crash_or_collapse_the_mean():
    tasks = [
        T(1, "in_progress", "manual", manual_percent=50, agg_weight=1e308),
        T(2, "in_progress", "manual", manual_percent=100, agg_weight=1e308),
    ]
    assert aggregate_progress(N(1, tasks), "custom").percent == pytest.approx(75.0)  # OverflowError today


def test_defect_huge_custom_weights_mean_is_not_replaced_by_the_minimum():
    tasks = [
        T(1, "in_progress", "manual", manual_percent=0, agg_weight=1e307),
        T(2, "in_progress", "manual", manual_percent=100, agg_weight=1e307),
    ]
    # 1e307 * 100 overflows to inf; the clamp then reports 100 % instead of 50 %
    assert aggregate_progress(N(1, tasks), "custom").percent == pytest.approx(50.0)


def test_defect_huge_estimate_gives_finite_remaining_hours_and_printable_lines():
    agg = aggregate_progress(
        N(1, [T(1, "in_progress", "manual", manual_percent=0, estimated_effort_h=1.7e308)])
    )
    assert agg.remaining.hours == pytest.approx(1.7e308)  # estimate * 100 overflows to inf today
    aggregate_detail_lines(agg)  # OverflowError in _num(inf) today


def test_defect_python_int_beyond_float_range_is_invalid_data_not_a_crash():
    result = task_progress(T(1, "in_progress", "manual", manual_percent=10**400))
    assert result.percent is None and "manual_out_of_range" in result.issues


def test_defect_manual_negative_zero_is_normalised_to_positive_zero():
    result = task_progress(T(1, "in_progress", "manual", manual_percent=-0.0))
    assert result.percent == 0.0 and math.copysign(1.0, result.percent) == 1.0  # "-0.0" would be shown


def test_defect_remaining_effort_line_has_no_number_agreement_error():
    lines = aggregate_detail_lines(
        aggregate_progress(N(1, [T(1, "in_progress", "manual", manual_percent=0, estimated_effort_h=1)]))
    )
    # a plural noun straight after "1" is wrong Hebrew; the contract says to avoid number-agreement grammar
    assert not any("1 שעות" in line for line in lines), lines


def test_defect_project_node_validates_its_members_like_task_input_does():
    with pytest.raises(TypeError):
        ProjectNode(1, tasks=("not a task",))  # today: accepted, then AttributeError deep inside aggregation
    with pytest.raises(TypeError):
        ProjectNode(1, children=("not a node",))
