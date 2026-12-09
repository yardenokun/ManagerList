"""Progress engine: pure computation of task, project and stage progress (spec section 11).

Pure means: no database, no Qt, no file or network I/O, no clock, no global state. The DB layer builds the
frozen input dataclasses below from rows (``progress_mode -> mode``, ``archived_at IS NOT NULL -> archived``,
``removed_at IS NOT NULL -> removed``, ...) and stores the result (``percent``, ``basis``, ``numerator``,
``denominator``, ``partial``) in the cache columns and in ``progress_history``. The Hebrew presentation
helpers at the end of the module only use the string catalog (``t``).

All percentages are floats in [0, 100]. ``None`` means "not applicable" and is never the same as 0.

Task progress (``task_progress``)
---------------------------------
* ``binary``: 100 when the task is completed, else 0.
* ``equal_steps``: ``100 * done / applicable`` (3 of 5 -> 60; adding 5 unfinished steps -> 30). Only steps in
  state ``done`` count; the partial ``fraction`` of an open step is ignored (and reported).
* ``weighted_steps``: ``100 * sum(w_i * c_i) / sum(w_i)`` with positive weights and completion fractions
  ``c_i`` in [0, 1] (a done step is 1, an open step contributes its ``fraction``). A step without a weight
  gets 1.0 and the issue ``step_weight_missing``. ``TaskProgress.partial`` is True when some step is
  partially complete (the label then says that partial completion is included).
* ``manual``: the entered value (validated to 0..100; missing or invalid -> ``None`` plus an issue). A value
  of ``-0.0`` is normalised to ``0.0``: no figure of this module ever carries a negative zero.
* ``auto``: ``equal_steps`` when at least one applicable step exists, else ``binary`` (no issue: that is the
  definition of auto).
* An applicable step is one whose state is not ``na`` and which is not removed. Removed steps stay in the
  data (scope history) but never count. A step mode without any applicable step falls back to ``binary`` and
  reports ``no_applicable_steps``; there is never a division by zero.
* A completed task is 100 by default. When its own basis already yields 100 the basis is kept; otherwise
  the result is ``percent=100, basis=COMPLETED`` (numerator/denominator ``None``) and the contradiction is
  reported.
* A cancelled task is excluded from active-work progress. It surfaces as ``percent=None,
  basis=CANCELLED`` (never 0, which would drag an average down, and never 100). Aggregation excludes and
  counts it.
* Reopening needs no special handling: the engine is stateless, so a task that is no longer ``completed``
  simply recomputes from its steps. Completion history (``completed_at``, ``progress_history``) lives in the
  DB layer.
* Contradictions between status and progress are REPORTED as issue codes and never corrected. The finite
  list of codes is ``ISSUES`` / ``ISSUE_CODES``.

Project aggregation (``aggregate_progress``)
--------------------------------------------
* The unit of aggregation is the unique eligible task (tasks are the leaves; steps never leak into a
  project). Tasks are deduplicated by id across the whole tree, so nested projects and several collaborators
  never double count. Identical repeats are counted in ``Denominators.duplicates_ignored``; a repeated id
  whose data differs is a feeder bug and raises ``ValueError``.
* Eligible = not cancelled and not (archived and unfinished). An archived completed task still counts as
  done. Cancelled wins over archived when both apply.
* A *container* (sub-project node) follows the same rule through ``ProjectNode.state`` / ``archived``: a
  cancelled sub-project, or an archived one that is not completed, drops out with its whole subtree; an
  archived completed sub-project still counts. A task that is reachable only through dropped sub-projects is
  counted in ``Denominators.excluded_container`` (its own cancelled / archived status wins over this), and a
  task that is also reachable through a live path still counts once. The root is the project being asked
  about: its own ``archived`` flag never prunes anything. An unknown (``None``) sub-project state is neither
  cancelled nor completed.
* Project-level contradictions are reported when the root carries a ``state``: completed with an eligible
  task that is not completed, not started with a task that shows progress or is in progress, and an open
  (in progress / waiting / blocked / on hold) project whose progress is 100. A cancelled root is never checked.
* Weighting (``progress_weighting``): ``equal_tasks`` (default), ``effort`` (``estimated_effort_h``, must
  be > 0), ``custom`` (``agg_weight``, must be > 0) and ``equal_subprojects``. Tasks that lack the weight the
  selected mode needs are excluded from that computation and counted (``excluded_no_weight``), as are tasks
  whose progress is N/A (``excluded_no_progress``), so the UI can say "based on 7 of 9".
* ``equal_subprojects`` is used only when selected: every sub-project result counts once, and the project's
  own direct tasks form one more part (their equal-weight mean) when it has eligible direct tasks. Parts
  without usable tasks are excluded and counted. The default never averages sub-projects of different size
  equally.
* No eligible task -> ``percent=None`` (never 0). The completed task ratio, mean/weighted work progress and
  the remaining effort are separate figures; ``Denominators`` carries every count behind them.
* Remaining effort = ``sum(estimate * (1 - progress))`` over eligible tasks that have an estimate (>= 0)
  and a progress value, independent of the weighting; tasks lacking an estimate are counted.
* Numeric safety: the engine never raises for numeric problems. Non-finite or absurdly large numbers are
  invalid data (an issue, ``None`` or the default weight). Huge but finite weights (sums above about
  1.8e305) are rescaled by the largest weight so that nothing overflows, not even ``100 * numerator`` in a
  consumer; the weighted figure is unchanged, and a task's numerator/denominator are then expressed in units
  of its largest step weight. A sum that cannot be represented saturates at the largest finite float (only
  remaining effort can reach this).

Stage progress (``stage_progress``) is a SEPARATE metric
--------------------------------------------------------
A workflow stage is a position, not a percentage. ``stage_progress`` is computed only on explicit request
(project ``progress_basis = "stages"``) from stage completion (completed stages over counted stages), never
from the position of the active stage. It returns ``StageProgress``, a different type from
``AggregateProgress``; ``project_progress`` selects exactly one of the two metrics, never reads the other
one's input and never combines them, so stage and task progress cannot be double counted. The latest
visit of a stage that is not ``superseded`` is its current visit; a superseded visit (replaced or
invalidated) is treated as if it did not exist, and a stage whose visits are all superseded is excluded
and counted (``superseded_excluded``).

Milestone completion (``milestone_progress``) is a third, separate figure
-------------------------------------------------------------------------
Reached milestones over counted milestones (cancelled ones leave the denominator). It is never part of the
project headline and never combined with the task or stage figure. The schema does not have a milestone
table yet, so ``MilestoneInput`` is the engine's own adapter vocabulary for the future feeder.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from types import MappingProxyType

from researchmanager.core.constants import (
    OPEN_STATES,
    PROGRESS_MODES,
    PROJECT_PROGRESS_BASIS,
    PROJECT_WEIGHTING,
    STAGE_STATUSES,
    STATES,
    STEP_STATES,
)
from researchmanager.i18n import fmt_num, t

__all__ = [
    "ISSUES",
    "ISSUE_CODES",
    "ISSUE_KINDS",
    "MILESTONE_STATES",
    "AggregateProgress",
    "Basis",
    "Denominators",
    "IssueSpec",
    "MilestoneInput",
    "MilestoneProgress",
    "ProjectNode",
    "ProjectProgress",
    "RemainingEffort",
    "StageInput",
    "StageProgress",
    "StepInput",
    "TaskInput",
    "TaskProgress",
    "aggregate_detail_lines",
    "aggregate_progress",
    "basis_label",
    "denominator_text",
    "issue_message",
    "issue_messages",
    "milestone_detail_lines",
    "milestone_progress",
    "project_progress",
    "stage_detail_lines",
    "stage_progress",
    "task_progress",
]


# ------------------------------------------------------------------------------------------------- vocabulary
class Basis(StrEnum):
    """What a progress figure is based on. The value is the stable text stored in ``progress_basis_txt``."""

    BINARY = "binary"
    EQUAL_STEPS = "equal_steps"
    WEIGHTED_STEPS = "weighted_steps"
    MANUAL = "manual"
    COMPLETED = "completed"  # 100 because the task status is completed, not because of its steps
    CANCELLED = "cancelled"  # excluded from active-work progress (percent is None)
    TASKS_EQUAL = "tasks_equal"
    TASKS_EFFORT = "tasks_effort"
    TASKS_CUSTOM = "tasks_custom"
    SUBPROJECTS_EQUAL = "subprojects_equal"
    STAGES = "stages"
    MILESTONES = "milestones"


ISSUE_KINDS = ("contradiction", "invalid_data", "missing_data", "fallback")


@dataclass(frozen=True)
class IssueSpec:
    """One entry of the issue registry: its kind (one of ``ISSUE_KINDS``) and an English description."""

    kind: str
    doc: str


# THE finite list of issue codes. Order is the canonical order of ``TaskProgress.issues`` and friends.
# Every code has a Hebrew message ``progress.issue.<code>`` (tests enforce both directions). Issues are
# always reported and never auto-corrected; "fallback" means the engine used a documented default instead
# of failing.
ISSUES: Mapping[str, IssueSpec] = MappingProxyType(
    {
        # status contradicts progress
        "completed_open_steps": IssueSpec(
            "contradiction", "Task is completed but some applicable steps are not done."
        ),
        "completed_manual_below_full": IssueSpec(
            "contradiction", "Task is completed but its manual progress value is below 100."
        ),
        "not_started_with_progress": IssueSpec(
            "contradiction", "Task is not started but already shows progress or finished steps."
        ),
        "open_at_full_progress": IssueSpec(
            "contradiction", "Task is open (in progress/waiting/blocked/on hold) but its progress is 100."
        ),
        "required_stage_skipped": IssueSpec(
            "contradiction", "A stage that is not optional was skipped; it is counted but not completed."
        ),
        "project_completed_open_tasks": IssueSpec(
            "contradiction", "Project is completed but some eligible tasks are not completed."
        ),
        "project_not_started_with_progress": IssueSpec(
            "contradiction", "Project is not started but a task already shows progress or is in progress."
        ),
        "project_open_at_full_progress": IssueSpec(
            "contradiction", "Project is open (in progress/waiting/blocked/on hold) but its progress is 100."
        ),
        # invalid data
        "manual_out_of_range": IssueSpec(
            "invalid_data", "Manual progress is not a finite number in [0, 100]; progress is N/A."
        ),
        "step_weight_invalid": IssueSpec(
            "invalid_data", "A step weight is not a positive finite number; 1.0 was used for it."
        ),
        "step_fraction_invalid": IssueSpec(
            "invalid_data", "A step completion fraction is outside [0, 1) or contradicts the step state."
        ),
        # missing data
        "manual_missing": IssueSpec("missing_data", "Manual mode without a manual value; progress is N/A."),
        "no_eligible_tasks": IssueSpec("missing_data", "No eligible task in the project; progress is N/A."),
        "no_progress_values": IssueSpec(
            "missing_data", "Eligible tasks exist but none has a progress value; progress is N/A."
        ),
        "no_weighted_tasks": IssueSpec(
            "missing_data", "No eligible task has the weight the selected weighting needs; progress is N/A."
        ),
        "tasks_without_weight": IssueSpec(
            "missing_data", "Some eligible tasks lack the needed weight and were excluded and counted."
        ),
        "tasks_without_progress": IssueSpec(
            "missing_data", "Some eligible tasks have no progress value and were excluded and counted."
        ),
        "no_stages_counted": IssueSpec(
            "missing_data", "No stage is counted (none exist or all are skipped optional); progress is N/A."
        ),
        "no_milestones_counted": IssueSpec(
            "missing_data", "No milestone is counted (none exist or all are cancelled); progress is N/A."
        ),
        # documented fallbacks
        "no_applicable_steps": IssueSpec(
            "fallback", "A step mode was selected but no applicable step exists; binary was used."
        ),
        "step_weight_missing": IssueSpec(
            "fallback", "A step in weighted mode has no weight; the default weight 1.0 was used."
        ),
        "step_fraction_ignored": IssueSpec(
            "fallback", "Partial step completion exists but equal-step mode counts only fully done steps."
        ),
    }
)
ISSUE_CODES: tuple[str, ...] = tuple(ISSUES)
_ISSUE_ORDER = {code: index for index, code in enumerate(ISSUE_CODES)}

_STEP_MODES = ("equal_steps", "weighted_steps")
_STARTED_OPEN_STATES = tuple(state for state in OPEN_STATES if state != "not_started")
_WEIGHTING_BASIS = {
    "equal_tasks": Basis.TASKS_EQUAL,
    "effort": Basis.TASKS_EFFORT,
    "custom": Basis.TASKS_CUSTOM,
    "equal_subprojects": Basis.SUBPROJECTS_EQUAL,
}


# ----------------------------------------------------------------------------------------------------- inputs
@dataclass(frozen=True)
class StepInput:
    """One checklist step. ``fraction=None`` means "implied by the state" (done 1.0, otherwise 0.0)."""

    state: str = "open"  # open | done | na (not applicable)
    fraction: float | None = None
    weight: float | None = None
    removed: bool = False

    def __post_init__(self) -> None:
        if self.state not in STEP_STATES:
            raise ValueError(f"unknown step state: {self.state!r}")


@dataclass(frozen=True)
class TaskInput:
    """Everything the engine needs to know about one task (a plain value, built by the DB layer)."""

    id: int
    state: str = "not_started"
    mode: str = "auto"
    steps: tuple[StepInput, ...] = ()
    manual_percent: float | None = None
    archived: bool = False
    estimated_effort_h: float | None = None
    agg_weight: float | None = None

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"unknown task state: {self.state!r}")
        if self.mode not in PROGRESS_MODES:
            raise ValueError(f"unknown progress mode: {self.mode!r}")
        steps = tuple(self.steps)
        if not all(isinstance(step, StepInput) for step in steps):
            raise TypeError("steps must be StepInput items")
        object.__setattr__(self, "steps", steps)


@dataclass(frozen=True)
class ProjectNode:
    """A project or sub-project holding its direct tasks and nested sub-projects (node ids must be unique).

    ``state`` (one of ``STATES`` or ``None`` = unknown) and ``archived`` describe the container itself. For a
    sub-project they decide whether its subtree takes part (cancelled, or archived and not completed: it does
    not). For the root, ``state`` enables the project-level contradiction checks; its ``archived`` is ignored.
    """

    id: int
    tasks: tuple[TaskInput, ...] = ()
    children: tuple[ProjectNode, ...] = ()
    state: str | None = None
    archived: bool = False

    def __post_init__(self) -> None:
        tasks = tuple(self.tasks)
        children = tuple(self.children)
        if not all(isinstance(item, TaskInput) for item in tasks):
            raise TypeError("tasks must be TaskInput items")
        if not all(isinstance(item, ProjectNode) for item in children):
            raise TypeError("children must be ProjectNode items")
        if self.state is not None and self.state not in STATES:
            raise ValueError(f"unknown project state: {self.state!r}")
        object.__setattr__(self, "tasks", tasks)
        object.__setattr__(self, "children", children)


@dataclass(frozen=True)
class StageInput:
    """The status of one workflow stage visit. Rework loops create further visits of the same ``key``."""

    key: str
    status: str  # one of STAGE_STATUSES
    optional: bool = False
    visit_no: int = 1

    def __post_init__(self) -> None:
        if self.status not in STAGE_STATUSES:
            raise ValueError(f"unknown stage status: {self.status!r}")


MILESTONE_STATES = ("pending", "reached", "cancelled")


@dataclass(frozen=True)
class MilestoneInput:
    """One milestone (a zero-duration marker). The feeder maps its own data onto ``MILESTONE_STATES``."""

    id: int
    state: str = "pending"  # one of MILESTONE_STATES

    def __post_init__(self) -> None:
        if self.state not in MILESTONE_STATES:
            raise ValueError(f"unknown milestone state: {self.state!r}")


# ---------------------------------------------------------------------------------------------------- results
@dataclass(frozen=True)
class TaskProgress:
    """Progress of one task. ``numerator/denominator`` are step counts (equal) or weight sums (weighted)
    and satisfy ``percent == 100 * numerator / denominator``; they are ``None`` for every other basis."""

    percent: float | None
    basis: Basis
    numerator: float | None
    denominator: float | None
    partial: bool
    issues: tuple[str, ...]


@dataclass(frozen=True)
class Denominators:
    """Every count behind an aggregate figure. Invariants:
    ``total == eligible + excluded_cancelled + excluded_archived + excluded_container`` and
    ``eligible == used + excluded_no_weight + excluded_no_progress``."""

    total: int  # unique tasks in the whole tree
    eligible: int  # not cancelled, not archived-unfinished, reachable through a live sub-project
    excluded_cancelled: int
    excluded_archived: int  # archived and not completed
    used: int  # eligible tasks that contributed to the work-progress figure
    excluded_no_weight: int  # eligible but lacking the weight the selected weighting needs
    excluded_no_progress: int  # eligible but with N/A progress (e.g. manual mode without a value)
    completed: int  # eligible tasks in state completed (archived completed included)
    duplicates_ignored: int  # repeated occurrences of an already counted task id
    units_total: int | None = None  # equal_subprojects only: parts that were averaged ...
    units_used: int | None = None  # ... and how many of them had a result
    excluded_container: int = 0  # otherwise eligible tasks that sit only in cancelled / archived sub-projects


@dataclass(frozen=True)
class RemainingEffort:
    """Estimated remaining effort in hours; ``hours`` is ``None`` when no task contributed (unknown)."""

    hours: float | None
    tasks_counted: int  # eligible tasks with an estimate and a progress value
    tasks_without_estimate: int  # eligible tasks with no (valid) estimate


@dataclass(frozen=True)
class AggregateProgress:
    """Task-based progress of a project. ``completed_task_ratio`` is a percentage (0..100) as well."""

    percent: float | None
    basis: Basis
    weighting: str
    denominators: Denominators
    completed_task_ratio: float | None
    remaining: RemainingEffort
    issues: tuple[str, ...]


@dataclass(frozen=True)
class StageProgress:
    """Stage-based progress (completed over counted stages). Meaningful only when explicitly selected."""

    percent: float | None
    basis: Basis
    completed: int
    counted: int  # stages in the denominator (skipped optional stages are excluded)
    skipped_excluded: int  # skipped optional stages
    issues: tuple[str, ...]
    superseded_excluded: int = 0  # stages whose visits are all superseded (replaced or invalidated)


@dataclass(frozen=True)
class MilestoneProgress:
    """Milestone completion (reached over counted). A separate figure, never part of the project headline."""

    percent: float | None
    basis: Basis
    reached: int
    counted: int  # milestones in the denominator (cancelled ones are excluded)
    cancelled_excluded: int
    issues: tuple[str, ...]


@dataclass(frozen=True)
class ProjectProgress:
    """Headline metric of a project: exactly one of ``aggregate`` / ``stage`` is set, per ``basis``."""

    basis: str  # "tasks" | "stages"
    aggregate: AggregateProgress | None
    stage: StageProgress | None

    def __post_init__(self) -> None:
        if (self.aggregate is None) == (self.stage is None):
            raise ValueError("exactly one of aggregate / stage must be set")
        if (self.basis == "tasks") != (self.aggregate is not None):
            raise ValueError("basis does not match the metric that was computed")

    @property
    def percent(self) -> float | None:
        metric = self.aggregate if self.aggregate is not None else self.stage
        return metric.percent if metric is not None else None


# -------------------------------------------------------------------------------------------- numeric helpers
_FLOAT_MAX = 1.7976931348623157e308  # largest finite float (``sys.float_info.max``; no ``sys`` import here)
_SUM_LIMIT = _FLOAT_MAX / 1000  # weight sums above this are rescaled: 100 * sum (and w * 100) stay finite


def _finite(value: object) -> bool:
    """True for a real, finite number (``None``, text, NaN, infinities and ints beyond float range are not)."""
    if not isinstance(value, int | float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an int too large for a float
        return False


def _nz(value: float) -> float:
    """``-0.0`` becomes ``0.0`` (adding positive zero is exact for every other value)."""
    return value + 0.0


def _mul_div(x: float, y: float, z: float) -> float:
    """``x * y / z`` for finite ``x``, ``y`` and ``z > 0`` where ``y <= z``: when the product ``x * y`` would
    overflow, ``x * (y / z)`` is used instead, so a finite result is never lost to an intermediate ``inf``.
    Ordinary values take the plain path, so their results are bit-identical to ``x * y / z``."""
    product = x * y
    return product / z if math.isfinite(product) else x * (y / z)


def _fsum_capped(values: Sequence[float]) -> float:
    """``math.fsum`` of non-negative numbers; a sum beyond float range saturates instead of raising."""
    try:
        return math.fsum(values)
    except OverflowError:
        return _FLOAT_MAX


def _pct(numerator: float, denominator: float) -> float:
    """``100 * n / d`` for ``d > 0`` (``n`` and ``d`` at most ``_SUM_LIMIT``, which ``_weighted_sums``
    guarantees): exactly 0 / 100 at the ends, always inside [0, 100] despite rounding."""
    if numerator <= 0:
        return 0.0
    if numerator >= denominator:
        return 100.0
    return min(100.0, max(0.0, 100.0 * numerator / denominator))


def _weighted_sums(pairs: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """``(sum(w * v), sum(w))`` for positive finite weights and ``v`` in [0, 100], order independent
    (``fsum``). Both sums are at most ``_SUM_LIMIT``, so ``100 * sum`` can never overflow for any caller.

    Weights so large that a sum would exceed that (or overflow) are all divided by the largest weight first;
    both sums are then in units of that weight, which leaves their ratio unchanged."""
    try:
        numerator = math.fsum(w * v for w, v in pairs)
        denominator = math.fsum(w for w, _ in pairs)
    except OverflowError:
        numerator = denominator = math.inf
    if numerator <= _SUM_LIMIT and denominator <= _SUM_LIMIT:
        return numerator, denominator
    scale = max(w for w, _ in pairs)
    return math.fsum(w / scale * v for w, v in pairs), math.fsum(w / scale for w, _ in pairs)


def _weighted_mean(pairs: Sequence[tuple[float, float]]) -> float | None:
    """Mean of ``value`` weighted by ``weight`` (positive, finite). Order independent and clamped to the range
    of the inputs, so equal values give exactly that value. ``None`` with nothing to average."""
    if not pairs:
        return None
    numerator, denominator = _weighted_sums(pairs)
    mean = numerator / denominator
    return _nz(min(max(v for _, v in pairs), max(min(v for _, v in pairs), mean)))


def _ordered(issues: Iterable[str]) -> tuple[str, ...]:
    """Issue codes in canonical (registry) order, without duplicates."""
    found = set(issues)
    unknown = found - set(ISSUE_CODES)
    if unknown:
        raise ValueError(f"unknown issue code(s): {sorted(unknown)}")
    return tuple(code for code in ISSUE_CODES if code in found)


# ---------------------------------------------------------------------------------------------- task progress
@dataclass(frozen=True)
class _Base:
    """The progress a task derives from its own data, before the status override."""

    percent: float | None
    basis: Basis
    numerator: float | None = None
    denominator: float | None = None
    partial: bool = False
    issues: frozenset[str] = frozenset()


_CANCELLED = TaskProgress(None, Basis.CANCELLED, None, None, False, ())


def _applicable_steps(steps: Sequence[StepInput]) -> list[StepInput]:
    """Steps that count: not ``na`` and not removed."""
    return [step for step in steps if step.state != "na" and not step.removed]


def _derive_binary(task: TaskInput) -> _Base:
    return _Base(100.0 if task.state == "completed" else 0.0, Basis.BINARY)


def _derive_equal(applicable: Sequence[StepInput]) -> _Base:
    done = sum(1 for step in applicable if step.state == "done")
    issues = frozenset({"step_fraction_ignored"}) if _has_open_fraction(applicable) else frozenset()
    return _Base(
        _pct(done, len(applicable)), Basis.EQUAL_STEPS, float(done), float(len(applicable)), False, issues
    )


def _has_open_fraction(applicable: Sequence[StepInput]) -> bool:
    """An open step that carries a (valid) partial completion fraction."""
    return any(
        step.state == "open" and step.fraction is not None and _finite(step.fraction) and step.fraction > 0
        for step in applicable
    )


def _step_weight(step: StepInput, issues: set[str]) -> float:
    """The weight of one step: a positive finite number, else 1.0 with an issue."""
    if step.weight is None:
        issues.add("step_weight_missing")
        return 1.0
    if not _finite(step.weight) or step.weight <= 0:
        issues.add("step_weight_invalid")
        return 1.0
    return float(step.weight)


def _step_credit(step: StepInput, issues: set[str]) -> float:
    """The completion fraction c in [0, 1] of one step. Done is 1; an open step contributes its fraction when
    it is a valid value in [0, 1); anything inconsistent earns no (extra) credit and is reported."""
    fraction = step.fraction
    if step.state == "done":
        if fraction is not None and not (_finite(fraction) and fraction == 1.0):
            issues.add("step_fraction_invalid")
        return 1.0
    if fraction is None:
        return 0.0
    if _finite(fraction) and 0.0 <= fraction < 1.0:
        return _nz(float(fraction))
    issues.add("step_fraction_invalid")
    return 0.0


def _derive_weighted(applicable: Sequence[StepInput]) -> _Base:
    issues: set[str] = set()
    weights = [_step_weight(step, issues) for step in applicable]
    credits = [_step_credit(step, issues) for step in applicable]
    numerator, denominator = _weighted_sums(list(zip(weights, credits, strict=True)))
    partial = any(0.0 < c < 1.0 for c in credits)
    return _Base(
        _pct(numerator, denominator),
        Basis.WEIGHTED_STEPS,
        _nz(numerator),
        denominator,
        partial,
        frozenset(issues),
    )


def _derive_manual(task: TaskInput) -> _Base:
    value = task.manual_percent
    if value is None:
        # A completed task is 100 by status, so a missing manual value is not worth a message there.
        issues = frozenset() if task.state == "completed" else frozenset({"manual_missing"})
        return _Base(None, Basis.MANUAL, issues=issues)
    if not _finite(value) or not 0.0 <= value <= 100.0:
        return _Base(None, Basis.MANUAL, issues=frozenset({"manual_out_of_range"}))
    return _Base(_nz(float(value)), Basis.MANUAL)


def _derive(task: TaskInput, applicable: Sequence[StepInput]) -> _Base:
    """Resolve the mode (auto, zero-step fallback) and compute the task's own progress."""
    mode = task.mode
    fallback: frozenset[str] = frozenset()
    if mode == "auto":
        mode = "equal_steps" if applicable else "binary"
    elif mode in _STEP_MODES and not applicable:
        mode, fallback = "binary", frozenset({"no_applicable_steps"})
    if mode == "binary":
        base = _derive_binary(task)
    elif mode == "equal_steps":
        base = _derive_equal(applicable)
    elif mode == "weighted_steps":
        base = _derive_weighted(applicable)
    else:
        base = _derive_manual(task)
    return replace(base, issues=base.issues | fallback)


def _has_step_work(applicable: Sequence[StepInput]) -> bool:
    """Evidence of work in the steps, whatever the progress mode: a done step or a partially complete one."""
    return any(s.state == "done" or _has_open_fraction([s]) for s in applicable)


def _contradictions(task: TaskInput, base: _Base, applicable: Sequence[StepInput]) -> set[str]:
    """Status-versus-progress contradictions. Reported only; nothing is ever corrected."""
    found: set[str] = set()
    if task.state == "completed":
        if any(step.state != "done" for step in applicable):
            found.add("completed_open_steps")
        if task.mode == "manual" and base.percent is not None and base.percent < 100.0:
            found.add("completed_manual_below_full")
    elif task.state == "not_started":
        if (base.percent or 0.0) > 0.0 or _has_step_work(applicable):
            found.add("not_started_with_progress")
    elif task.state in _STARTED_OPEN_STATES and base.percent == 100.0:
        found.add("open_at_full_progress")
    return found


def task_progress(task: TaskInput) -> TaskProgress:
    """Progress of one task (see the module docstring for the rules).

    Cancelled -> ``percent=None, basis=CANCELLED``. Completed -> 100 (basis kept when its own basis gives 100,
    otherwise ``COMPLETED``). Everything else derives from the mode. Stateless: a reopened task is recomputed
    from its steps. Never raises for numeric problems; they become issues.
    """
    if task.state == "cancelled":
        return _CANCELLED
    applicable = _applicable_steps(task.steps)
    base = _derive(task, applicable)
    issues = _ordered(base.issues | _contradictions(task, base, applicable))
    if task.state == "completed" and base.percent != 100.0:
        return TaskProgress(100.0, Basis.COMPLETED, None, None, False, issues)
    return TaskProgress(base.percent, base.basis, base.numerator, base.denominator, base.partial, issues)


# ------------------------------------------------------------------------------------------------ aggregation
@dataclass(frozen=True)
class _Visit:
    """A node of the walked tree. ``live`` is False inside a cancelled or archived-unfinished sub-project."""

    node: ProjectNode
    depth: int
    live: bool


@dataclass(frozen=True)
class _Placed:
    """A unique task and its home node: a live node before a dropped one, then the shallowest, then the lowest
    id (so the input order is irrelevant)."""

    task: TaskInput
    depth: int
    node_id: int
    live: bool

    @property
    def rank(self) -> tuple[bool, int, int]:
        return (not self.live, self.depth, self.node_id)


@dataclass(frozen=True)
class _Row:
    """An eligible task with the numbers the aggregation needs."""

    task: TaskInput
    node_id: int
    percent: float | None
    weight: float | None  # None: the selected weighting cannot use this task


def _container_dropped(node: ProjectNode) -> bool:
    """A sub-project that leaves the figure with its subtree: cancelled, or archived and not completed."""
    return node.state == "cancelled" or (node.archived and node.state != "completed")


def _walk(root: ProjectNode) -> list[_Visit]:
    """Pre-order list of visits (iterative, so any depth works). Node ids must be unique. The root is always
    live; every node below a dropped sub-project is not."""
    visits: list[_Visit] = []
    seen: set[int] = set()
    stack = [(root, 0, True)]
    while stack:
        node, depth, live = stack.pop()
        if node.id in seen:
            raise ValueError(f"project node {node.id} appears more than once in the tree")
        seen.add(node.id)
        visits.append(_Visit(node, depth, live))
        stack.extend(
            (child, depth + 1, live and not _container_dropped(child)) for child in reversed(node.children)
        )
    return visits


def _place_tasks(visits: Sequence[_Visit]) -> tuple[dict[int, _Placed], int]:
    """Deduplicate tasks by id. Returns the unique tasks and the number of ignored repeats."""
    placed: dict[int, _Placed] = {}
    repeats = 0
    for visit in visits:
        for task in visit.node.tasks:
            candidate = _Placed(task, visit.depth, visit.node.id, visit.live)
            known = placed.get(task.id)
            if known is None:
                placed[task.id] = candidate
                continue
            if known.task != task:
                raise ValueError(f"task {task.id} appears more than once with different data")
            repeats += 1
            if candidate.rank < known.rank:
                placed[task.id] = candidate
    return placed, repeats


def _eligibility(task: TaskInput) -> str:
    """``cancelled`` | ``archived`` (archived and unfinished) | ``eligible``. Cancelled wins over archived."""
    if task.state == "cancelled":
        return "cancelled"
    if task.archived and task.state != "completed":
        return "archived"
    return "eligible"


def _task_weight(task: TaskInput, weighting: str) -> float | None:
    """The weight a task has under *weighting*, or ``None`` when it lacks a usable (finite, positive) one."""
    if weighting == "effort":
        value = task.estimated_effort_h
    elif weighting == "custom":
        value = task.agg_weight
    else:
        return 1.0
    return float(value) if value is not None and _finite(value) and value > 0 else None


def _subproject_mean(visits: Sequence[_Visit], rows: Sequence[_Row]) -> tuple[float | None, int, int]:
    """Equal average of the parts of the root: each live sub-project result counts once, and the root's own
    direct tasks (equal-weight mean) count as one more part. Dropped sub-projects are no part at all.
    Returns ``(percent, parts, parts_with_a_result)``."""
    live = [visit for visit in visits if visit.live]
    live_ids = {visit.node.id for visit in live}
    own: dict[int, list[float]] = {}
    for row in rows:
        if row.percent is not None:
            own.setdefault(row.node_id, []).append(row.percent)
    results: dict[int, float | None] = {}
    parts_total = parts_used = 0
    for visit in reversed(live):  # reversed pre-order: children are finished before their parent
        node = visit.node
        children = [child for child in node.children if child.id in live_ids]
        values = [v for child in children if (v := results[child.id]) is not None]
        own_mean = _weighted_mean([(1.0, v) for v in own.get(node.id, ())])
        if own_mean is not None:
            values.append(own_mean)
        results[node.id] = _weighted_mean([(1.0, v) for v in values])
        if visit.depth == 0:
            has_own_group = any(row.node_id == node.id for row in rows)
            parts_total = len(children) + (1 if has_own_group else 0)
            parts_used = len(values)
    return results[live[0].node.id], parts_total, parts_used


def _remaining_effort(rows: Sequence[_Row]) -> RemainingEffort:
    """``sum(estimate * (1 - progress))`` over eligible tasks with an estimate and a progress value."""
    parts: list[float] = []
    without_estimate = 0
    for row in rows:
        estimate = row.task.estimated_effort_h
        if estimate is None or not _finite(estimate) or estimate < 0:
            without_estimate += 1
        elif row.percent is not None:
            parts.append(_mul_div(float(estimate), 100.0 - row.percent, 100.0))
    return RemainingEffort(_nz(_fsum_capped(parts)) if parts else None, len(parts), without_estimate)


def _aggregate_issues(weighting: str, eligible: int, used: int, no_weight: int, no_progress: int) -> set[str]:
    """Coverage issues of an aggregate: why it is N/A, and what was left out."""
    issues: set[str] = set()
    if eligible == 0:
        issues.add("no_eligible_tasks")
    if no_weight:
        issues.add("tasks_without_weight")
    if no_progress:
        issues.add("tasks_without_progress")
    if eligible and used == 0:
        if no_weight == eligible and weighting in ("effort", "custom"):
            issues.add("no_weighted_tasks")
        elif no_progress == eligible:
            issues.add("no_progress_values")
    return issues


def _project_contradictions(root: ProjectNode, rows: Sequence[_Row], percent: float | None) -> set[str]:
    """Project status versus task progress. Reported only; needs ``root.state`` (``None``: nothing is checked,
    and a cancelled project is never checked)."""
    found: set[str] = set()
    if root.state == "completed":
        if any(row.task.state != "completed" for row in rows):
            found.add("project_completed_open_tasks")
    elif root.state == "not_started":
        if any(row.task.state == "in_progress" or (row.percent or 0.0) > 0.0 for row in rows):
            found.add("project_not_started_with_progress")
    elif root.state in _STARTED_OPEN_STATES and percent == 100.0:
        found.add("project_open_at_full_progress")
    return found


def aggregate_progress(root: ProjectNode, weighting: str = "equal_tasks") -> AggregateProgress:
    """Task-based progress of the project *root* (see the module docstring for the rules).

    *weighting* is one of ``PROJECT_WEIGHTING``; the default ``equal_tasks`` gives every unique eligible
    task the same weight. ``equal_subprojects`` is applied only when passed explicitly. Raises ``ValueError``
    for an unknown weighting, a node id used twice, or a task id carrying different data in different places.
    """
    if weighting not in PROJECT_WEIGHTING:
        raise ValueError(f"unknown progress weighting: {weighting!r}")
    visits = _walk(root)
    placed, repeats = _place_tasks(visits)
    cancelled = archived = container = 0
    rows: list[_Row] = []
    for item in placed.values():
        kind = _eligibility(item.task)
        if kind == "cancelled":
            cancelled += 1
        elif kind == "archived":
            archived += 1
        elif not item.live:
            container += 1
        else:
            percent = task_progress(item.task).percent
            rows.append(_Row(item.task, item.node_id, percent, _task_weight(item.task, weighting)))
    pairs = [(row.weight, row.percent) for row in rows if row.weight is not None and row.percent is not None]
    no_weight = sum(1 for row in rows if row.weight is None)
    no_progress = sum(1 for row in rows if row.weight is not None and row.percent is None)
    completed = sum(1 for row in rows if row.task.state == "completed")

    units_total = units_used = None
    if weighting == "equal_subprojects":
        percent, units_total, units_used = _subproject_mean(visits, rows)
    else:
        percent = _weighted_mean(pairs)
    denominators = Denominators(
        total=len(placed),
        eligible=len(rows),
        excluded_cancelled=cancelled,
        excluded_archived=archived,
        used=len(pairs),
        excluded_no_weight=no_weight,
        excluded_no_progress=no_progress,
        completed=completed,
        duplicates_ignored=repeats,
        units_total=units_total,
        units_used=units_used,
        excluded_container=container,
    )
    issues = _aggregate_issues(weighting, len(rows), len(pairs), no_weight, no_progress)
    return AggregateProgress(
        percent=percent,
        basis=_WEIGHTING_BASIS[weighting],
        weighting=weighting,
        denominators=denominators,
        completed_task_ratio=_pct(completed, len(rows)) if rows else None,
        remaining=_remaining_effort(rows),
        issues=_ordered(issues | _project_contradictions(root, rows, percent)),
    )


# --------------------------------------------------------------------------------------------- stage progress
def _current_visits(stages: Iterable[StageInput]) -> tuple[list[StageInput], int]:
    """The current visit of every stage key: the latest one that is not superseded (earlier visits are history,
    superseded ones are treated as if they did not exist). Independent of the input order. Returns the current
    visits and the number of stage keys whose visits are all superseded."""
    latest: dict[str, StageInput] = {}
    keys: set[str] = set()
    seen: set[tuple[str, int]] = set()
    for stage in stages:
        if not isinstance(stage, StageInput):
            raise TypeError("stages must be StageInput items")
        ident = (stage.key, stage.visit_no)
        if ident in seen:
            raise ValueError(f"stage {stage.key!r} visit {stage.visit_no} appears more than once")
        seen.add(ident)
        keys.add(stage.key)
        if stage.status == "superseded":
            continue
        current = latest.get(stage.key)
        if current is None or stage.visit_no > current.visit_no:
            latest[stage.key] = stage
    return list(latest.values()), len(keys - latest.keys())


def stage_progress(stages: Iterable[StageInput]) -> StageProgress:
    """Stage-based progress: ``100 * completed / counted`` over the current visit of every stage.

    Completed stages count as done; pending, active and returned (sent back for rework) stages count as not
    done; a skipped *optional* stage is excluded from the denominator; a skipped stage that is not optional
    stays in the denominator as not done and is reported (``required_stage_skipped``). A stage whose visits are
    all superseded is excluded and counted (``superseded_excluded``). The active stage earns no credit: its
    position is not a percentage. Use this only when the project's progress basis is explicitly "stages".
    """
    current, superseded = _current_visits(stages)
    excluded = [s for s in current if s.status == "skipped" and s.optional]
    counted = [s for s in current if not (s.status == "skipped" and s.optional)]
    completed = sum(1 for s in counted if s.status == "completed")
    issues: set[str] = set()
    if any(s.status == "skipped" for s in counted):
        issues.add("required_stage_skipped")
    if not counted:
        issues.add("no_stages_counted")
    percent = _pct(completed, len(counted)) if counted else None
    return StageProgress(
        percent, Basis.STAGES, completed, len(counted), len(excluded), _ordered(issues), superseded
    )


# ------------------------------------------------------------------------------------------ milestone progress
def milestone_progress(milestones: Iterable[MilestoneInput]) -> MilestoneProgress:
    """Milestone completion: ``100 * reached / counted``. Pending milestones count as not reached; cancelled
    ones leave the denominator and are counted. Nothing to count -> ``percent=None`` (never 0). Raises
    ``ValueError`` when a milestone id appears twice and ``TypeError`` for items that are not inputs."""
    seen: set[int] = set()
    reached = pending = cancelled = 0
    for milestone in milestones:
        if not isinstance(milestone, MilestoneInput):
            raise TypeError("milestones must be MilestoneInput items")
        if milestone.id in seen:
            raise ValueError(f"milestone {milestone.id} appears more than once")
        seen.add(milestone.id)
        if milestone.state == "reached":
            reached += 1
        elif milestone.state == "pending":
            pending += 1
        else:
            cancelled += 1
    counted = reached + pending
    percent = _pct(reached, counted) if counted else None
    issues = _ordered(() if counted else ("no_milestones_counted",))
    return MilestoneProgress(percent, Basis.MILESTONES, reached, counted, cancelled, issues)


def project_progress(
    basis: str,
    *,
    tree: ProjectNode | None = None,
    weighting: str = "equal_tasks",
    stages: Iterable[StageInput] = (),
) -> ProjectProgress:
    """The headline progress of a project for its explicitly chosen *basis* (``PROJECT_PROGRESS_BASIS``).

    ``"tasks"`` aggregates *tree* (required); ``"stages"`` evaluates *stages*. The input of the metric that
    was not selected is never read and the two are never combined, so nothing is counted twice.
    """
    if basis not in PROJECT_PROGRESS_BASIS:
        raise ValueError(f"unknown progress basis: {basis!r}")
    if basis == "stages":
        return ProjectProgress("stages", None, stage_progress(stages))
    if tree is None:
        raise ValueError("a project tree is required for task-based progress")
    return ProjectProgress("tasks", aggregate_progress(tree, weighting), None)


# ----------------------------------------------------------------------------------------------- Hebrew texts
def _num(value: float) -> str:
    """A count or hours figure for display: whole numbers without decimals, otherwise up to two decimals.
    A value that is not a finite number (which the engine itself never produces) reads as "not applicable"."""
    if not math.isfinite(value):
        return fmt_num(None)
    if math.isclose(value, round(value), abs_tol=1e-9):
        return fmt_num(round(value))
    return fmt_num(value, 2).rstrip("0").rstrip(".")


def basis_label(basis: Basis | str, partial: bool = False) -> str:
    """Hebrew label of what a figure is based on. ``partial=True`` selects the weighted-steps label that
    states partial completion is included (``TaskProgress.partial``). Raises ``ValueError`` for an unknown
    basis."""
    value = Basis(basis)
    if value is Basis.WEIGHTED_STEPS and partial:
        return t("progress.basis.weighted_steps_partial")
    return t(f"progress.basis.{value.value}")


def denominator_text(numerator: float | None, denominator: float | None) -> str | None:
    """The "{done} מתוך {total}" text, or ``None`` when the basis has no denominator (binary, manual...)."""
    if numerator is None or denominator is None:
        return None
    return t("progress.denominator", done=_num(numerator), total=_num(denominator))


def issue_message(code: str) -> str:
    """Hebrew message of one issue code. Raises ``ValueError`` for a code that is not in ``ISSUES``."""
    if code not in ISSUES:
        raise ValueError(f"unknown issue code: {code!r}")
    return t(f"progress.issue.{code}")


def issue_messages(codes: Iterable[str]) -> list[str]:
    """Hebrew messages for several codes, in the given order."""
    return [issue_message(code) for code in codes]


def aggregate_detail_lines(aggregate: AggregateProgress) -> list[str]:
    """The denominators of a project figure as Hebrew lines (zero exclusions are not listed)."""
    d = aggregate.denominators
    lines: list[str] = []
    if d.eligible:
        lines.append(t("progress.based_on", used=_num(d.used), total=_num(d.eligible)))
        lines.append(t("progress.completed_ratio", done=_num(d.completed), total=_num(d.eligible)))
    if d.units_total:
        lines.append(t("progress.units_used", used=_num(d.units_used or 0), total=_num(d.units_total)))
    for count, key in (
        (d.excluded_cancelled, "progress.excluded_cancelled"),
        (d.excluded_archived, "progress.excluded_archived"),
        (d.excluded_container, "progress.excluded_container"),
        (d.excluded_no_weight, "progress.excluded_no_weight"),
        (d.excluded_no_progress, "progress.excluded_no_progress"),
    ):
        if count:
            lines.append(t(key, n=_num(count)))
    remaining = aggregate.remaining
    if remaining.hours is not None:
        lines.append(t("progress.remaining_effort", hours=_num(remaining.hours)))
        lines.append(
            t("progress.remaining_effort_basis", used=_num(remaining.tasks_counted), total=_num(d.eligible))
        )
    if remaining.tasks_without_estimate:
        lines.append(t("progress.without_estimate", n=_num(remaining.tasks_without_estimate)))
    return lines


def stage_detail_lines(stage: StageProgress) -> list[str]:
    """The denominators of a stage-based figure as Hebrew lines."""
    lines: list[str] = []
    if stage.counted:
        lines.append(t("progress.stages_completed", done=_num(stage.completed), total=_num(stage.counted)))
    if stage.skipped_excluded:
        lines.append(t("progress.stages_skipped", n=_num(stage.skipped_excluded)))
    if stage.superseded_excluded:
        lines.append(t("progress.stages_superseded", n=_num(stage.superseded_excluded)))
    return lines


def milestone_detail_lines(milestone: MilestoneProgress) -> list[str]:
    """The denominators of a milestone figure as Hebrew lines."""
    lines: list[str] = []
    if milestone.counted:
        lines.append(
            t("progress.milestones_reached", done=_num(milestone.reached), total=_num(milestone.counted))
        )
    if milestone.cancelled_excluded:
        lines.append(t("progress.milestones_cancelled", n=_num(milestone.cancelled_excluded)))
    return lines
