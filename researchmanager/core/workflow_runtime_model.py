"""Workflow runtime - vocabulary shared by the runtime modules: constants, frozen result types, errors.

Qt-free and free of any database access except the two tiny row loaders at the end. The runtime is split in
``workflow_runtime_read`` (pure reads), ``workflow_runtime_preview`` (what a new instance would create),
``workflow_runtime`` (every mutation) and ``workflow_migration``; the public facade is ``core/workflow.py``.

Vocabulary
* A *visit* is one ``stage_instance`` row. Every stage of the pinned version has a visit 1 from the first moment;
  a rework/reopen loop adds visits ``n+1`` and never rewrites an earlier one.
* The *current* visit is the single ``active`` one. A completed instance rests on its completed terminal visit.
* A gate or deliverable belongs to a visit: an approval must be obtained again in a new visit.
* ``Unmet`` is one reason a transition is blocked. ``kind`` says what is missing, ``category`` groups the reasons
  into the three separate checks of spec section 10: *completion* (fields, steps), *approval* (gates) and
  *deliverables* (required deliverables and deliverable gates).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta

from researchmanager.core.workflow_defs_model import StageInfo, TransitionInfo
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

# ------------------------------------------------------------------------------------------------ constants

ENTITY_KINDS = ("task", "project")
INSTANCE_STATUSES = ("active", "on_hold", "completed", "cancelled")
OPEN_STATUSES = ("active", "on_hold")  # gates and deliverables can still change
VISIT_STATUSES = ("pending", "active", "completed", "skipped", "returned", "superseded")
EDITABLE_VISIT_STATUSES = ("pending", "active")  # a gate decision needs a visit that is not history
DELIVERABLE_EDITABLE_VISIT_STATUSES = ("pending", "active", "completed")

GATE_DECISIONS = ("satisfied", "approved", "rejected", "revoked", "overridden")
APPROVING_DECISIONS = ("satisfied", "approved", "overridden")  # the latest decision of a gate counts
# decisions a person may record, per gate kind (a deliverable gate is derived from the deliverables themselves,
# so only an override - and its withdrawal - can be decided)
DECISIONS_BY_GATE_KIND = {
    "approval": ("approved", "satisfied", "rejected", "revoked", "overridden"),
    "checklist": ("satisfied", "approved", "rejected", "revoked", "overridden"),
    "deliverable": ("overridden", "revoked"),
}

DELIVERABLE_STATES = ("missing", "draft", "submitted", "accepted", "na")
DELIVERED_STATES = ("submitted", "accepted", "na")  # a REQUIRED deliverable counts as delivered
ACCEPTED_STATES = ("accepted", "na")  # a deliverable GATE needs the required deliverables approved

UNMET_KINDS = ("required_field", "steps_open", "gate", "deliverable")
CATEGORIES = ("completion", "approval", "deliverable")

# Largest step weight the running ``step`` table accepts is 1e15 (exclusive); templates may be larger (m0003).
STEP_WEIGHT_LIMIT = 1e15
STEP_WEIGHT_TARGET = 1e14  # scaled weights are normalised so that the largest one equals this

MAX_REASON = 2000
MAX_NOTE = 5000
MAX_LABEL = 200

Params = tuple[tuple[str, object], ...]


def params(**values: object) -> Params:
    """Hashable ``{placeholder: value}`` pairs (frozen dataclasses cannot hold a dict)."""
    return tuple(values.items())


# ------------------------------------------------------------------------------------------------ errors


class PrerequisitesUnmet(ValidationError):
    """A transition (or completion) was refused: ``unmet`` lists everything that is still missing."""

    code = "prerequisites_unmet"

    def __init__(self, unmet: tuple[Unmet, ...] | list[Unmet]) -> None:
        self.unmet = tuple(unmet)
        super().__init__(
            "prerequisites_unmet",
            detail="; ".join(f"{u.kind}:{u.ref}" for u in self.unmet),
            count=len(self.unmet),
        )

    def user_message(self) -> str:
        return "\n".join([super().user_message(), *(f"• {u.message()}" for u in self.unmet)])


@dataclass(frozen=True)
class Note:
    """A problem or warning with a Hebrew message built from ``<prefix>.<code>`` and ``params``."""

    code: str
    stage_key: str | None = None
    params: Params = ()
    prefix: str = "wfrt.migration.problem"

    def message(self) -> str:
        return t(f"{self.prefix}.{self.code}", **dict(self.params))


class MigrationBlocked(ValidationError):
    """A migration was refused: ``problems`` lists what must be resolved first."""

    code = "migration_blocked"

    def __init__(self, problems: tuple[Note, ...] | list[Note]) -> None:
        self.problems = tuple(problems)
        super().__init__(
            "migration_blocked", detail="; ".join(p.code for p in self.problems), count=len(self.problems)
        )

    def user_message(self) -> str:
        return "\n".join([super().user_message(), *(f"• {p.message()}" for p in self.problems)])


# ------------------------------------------------------------------------------------------------ results


@dataclass(frozen=True)
class Unmet:
    """One missing prerequisite of a transition.

    ``ref`` is the id of what is missing (``field_definition``, ``stage_def`` for steps, ``gate_def`` or
    ``deliverable_def``). ``overridable`` is true only for a gate whose definition allows an override.
    """

    kind: str  # one of UNMET_KINDS
    ref: int
    stage_key: str
    message_key: str
    params: Params = ()
    category: str = "completion"  # one of CATEGORIES
    overridable: bool = False
    gate_kind: str | None = None

    def message(self) -> str:
        return t(self.message_key, **dict(self.params))


@dataclass(frozen=True)
class TransitionOption:
    """A transition offered from the current stage, with what stops it (``unmet``) and what may be overridden.

    ``bypassed`` are the stages (keys) a forward move jumps over (they become ``skipped``); ``refusal`` is an error
    code when the definition itself cannot be run (a skip over a stage that is not optional). ``requires_reason``
    is true when the definition demands a reason (reopen always does).

    For a rework or reopen of a TASK the option also says what happens to its steps: ``reopenable_steps`` are the
    done steps of the stages that are redone (they open again only when the caller passes ``reopen_steps``) and
    ``kept_not_applicable`` the steps of those stages that are marked not applicable and STAY so (the engine cannot
    tell a step a skip made not applicable from one a person did, so it never revives them).
    """

    transition: TransitionInfo
    target: StageInfo
    kind: str
    unmet: tuple[Unmet, ...]
    can_override: bool
    requires_reason: bool
    bypassed: tuple[str, ...] = ()
    refusal: str | None = None
    reopenable_steps: tuple[str, ...] = ()
    kept_not_applicable: tuple[str, ...] = ()

    @property
    def id(self) -> int:
        return self.transition.id

    @property
    def label(self) -> str:
        return self.transition.label or self.target.name

    @property
    def ready(self) -> bool:
        return not self.unmet and self.refusal is None


@dataclass(frozen=True)
class Visit:
    """One ``stage_instance`` row plus the identity of the stage definition it was created under."""

    id: int
    stage_key: str
    visit_no: int
    status: str
    stage_def_id: int
    stage_name: str
    stage_position: int
    stage_optional: bool
    stage_terminal: bool
    stage_version_id: int
    planned_start: str | None
    planned_due: str | None
    started_at: str | None
    completed_at: str | None
    updated_at: str
    owner_person_id: int | None
    notes: str | None

    @property
    def ended_at(self) -> str | None:
        """When the visit ended: the completion moment (a completed visit that was later superseded keeps it), or
        the last update of a returned / skipped / superseded one that never completed."""
        if self.completed_at is not None and self.status in ("completed", "superseded"):
            return self.completed_at
        return self.updated_at if self.status in ("returned", "skipped", "superseded") else None


@dataclass(frozen=True)
class GateState:
    """Where one gate stands for one visit. ``state`` is ``pending`` / ``approved`` / ``satisfied`` / ``rejected`` /
    ``revoked`` / ``overridden``; ``met`` is what the transition checks use."""

    gate_id: int
    name: str
    kind: str  # approval | checklist | deliverable
    applies_on: str  # entry | exit
    allow_override: bool
    approver_label: str | None
    stage_key: str
    visit_id: int | None
    state: str
    met: bool
    decided_at: str | None = None
    actor: str | None = None
    comment: str | None = None
    override_reason: str | None = None
    open_deliverables: tuple[str, ...] = ()  # derived gates: the required deliverables not yet accepted


@dataclass(frozen=True)
class DeliverableState:
    id: int  # deliverable_instance id
    def_id: int
    stage_key: str
    visit_id: int
    visit_no: int
    name: str
    required: bool
    status: str
    version_label: str | None
    owner_person_id: int | None
    due_date: str | None
    notes: str | None
    retired: bool = False  # the definition belongs to an older version (kept as history after a migration)
    lineage: str = ""  # identity of the definition across versions (``item_lineage`` of its uid)

    @property
    def delivered(self) -> bool:
        return self.status in DELIVERED_STATES

    @property
    def accepted(self) -> bool:
        return self.status in ACCEPTED_STATES


@dataclass(frozen=True)
class StepCounts:
    total: int
    done: int
    open: int
    not_applicable: int


@dataclass(frozen=True)
class StageState:
    """One stage of the pinned version (or a retired one) with its latest visit and what hangs off it."""

    stage_key: str
    name: str
    position: int
    optional: bool
    initial: bool
    terminal: bool
    status: str  # status of the latest visit
    visit_no: int
    visits: tuple[Visit, ...]
    return_count: int  # visits that were sent back for rework
    started_at: str | None
    completed_at: str | None
    planned_start: str | None
    planned_due: str | None
    current: bool
    retired: bool
    gates: tuple[GateState, ...] = ()
    deliverables: tuple[DeliverableState, ...] = ()
    steps: StepCounts | None = None  # None for projects (steps belong to tasks)


@dataclass(frozen=True)
class TimeInStage:
    """Elapsed time in the current visit. Informational only: time never completes or moves a stage."""

    stage_key: str
    visit_no: int
    since: str
    as_of: str
    elapsed: timedelta
    days: int


@dataclass(frozen=True)
class InstanceSummary:
    """Everything the lifecycle screen needs about one instance, read in one consistent pass."""

    instance_id: int
    uid: str
    entity_kind: str
    entity_id: int
    definition_id: int
    definition_name: str
    version_id: int
    version_no: int
    newer_version_id: int | None  # a later published version exists: migration may be offered
    status: str
    started_at: str
    ended_at: str | None
    stages: tuple[StageState, ...]
    retired_stages: tuple[StageState, ...]
    current_stages: tuple[StageState, ...]
    completed_keys: tuple[str, ...]
    optional_keys: tuple[str, ...]
    skipped_keys: tuple[str, ...]
    returned_keys: tuple[str, ...]
    pending_keys: tuple[str, ...]
    blocked_gates: tuple[GateState, ...]
    deliverables: tuple[DeliverableState, ...]
    time_in_stage: TimeInStage | None
    next_transitions: tuple[TransitionOption, ...]
    terminal_reached: bool

    @property
    def current_stage(self) -> StageState | None:
        return self.current_stages[0] if self.current_stages else None


@dataclass(frozen=True)
class WorkflowEvent:
    """One line of the History tab. ``message()`` is Hebrew; ``kind`` is the source (transition, status, gate,
    deliverable, migration), ``subkind`` the specific event (advance, hold, approved, accepted ...)."""

    occurred_at: str
    kind: str
    subkind: str
    actor: str
    summary_key: str
    params: Params
    reason: str | None = None
    stage_key: str | None = None
    ref_id: int | None = None
    detail_key: str | None = None
    detail_params: Params = ()

    def message(self) -> str:
        return t(self.summary_key, **dict(self.params))

    def detail(self) -> str | None:
        return t(self.detail_key, **dict(self.detail_params)) if self.detail_key else None


# ------------------------------------------------------------------------------------------------ preview


@dataclass(frozen=True)
class PreviewStep:
    name: str
    weight: float | None  # as stored in the template
    stored_weight: float | None  # what would be written (scaled when the template weight exceeds the step limit)


@dataclass(frozen=True)
class PreviewDeliverable:
    name: str
    required: bool


@dataclass(frozen=True)
class PreviewGate:
    name: str
    kind: str
    applies_on: str
    allow_override: bool


@dataclass(frozen=True)
class PreviewStage:
    stage_key: str
    name: str
    position: int
    optional: bool
    initial: bool
    terminal: bool
    status: str  # active for the initial stage, pending for the rest
    duration_days: int | None
    duration_basis: str
    planned_start: str | None
    planned_due: str | None
    dates_note: str | None  # why dates are missing: no_start / no_duration / workdays_unknown / out_of_range
    owner_label: str | None
    reviewer_label: str | None
    steps: tuple[PreviewStep, ...]
    deliverables: tuple[PreviewDeliverable, ...]
    gates: tuple[PreviewGate, ...]
    required_fields: tuple[str, ...]  # labels


@dataclass(frozen=True)
class NewInstancePreview:
    """Exactly what ``start_instance`` would create (nothing is written by building this object)."""

    version_id: int
    version_no: int
    definition_id: int
    definition_name: str
    entity_kind: str
    start_date: str | None
    initial_stage_key: str
    stages: tuple[PreviewStage, ...]
    steps_materialized: bool  # steps become task steps; a project has no steps table
    folders: tuple[str, ...]  # later phase (see ``folder_plan``)
    blocking: tuple[Note, ...] = ()  # reasons start_instance would refuse this version (or this item)
    entity_id: int | None = None  # the task / project the preview was made for (None: a version in general)

    @property
    def stage_count(self) -> int:
        return len(self.stages)

    @property
    def step_count(self) -> int:
        return sum(len(s.steps) for s in self.stages) if self.steps_materialized else 0

    @property
    def deliverable_count(self) -> int:
        return sum(len(s.deliverables) for s in self.stages)

    @property
    def gate_count(self) -> int:
        return sum(len(s.gates) for s in self.stages)

    @property
    def optional_keys(self) -> tuple[str, ...]:
        return tuple(s.stage_key for s in self.stages if s.optional)


# ------------------------------------------------------------------------------------------------ row loaders


def fetch_one(conn: sqlite3.Connection, sql: str, *args: object) -> sqlite3.Row | None:
    """One row; an integer beyond SQLite's 64-bit range cannot name a row, so it is "no row"."""
    try:
        return conn.execute(sql, args).fetchone()
    except OverflowError:
        return None


def int_id(value: object, field: str) -> int:
    """A row id: a real ``int`` (not a bool), otherwise ``invalid_value``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError("invalid_value", field=field)
    return value


def instance_row(conn: sqlite3.Connection, instance_id: int) -> sqlite3.Row:
    """The instance with its pinned version's definition id and number. Raises ``entity_not_found``."""
    row = fetch_one(
        conn,
        "SELECT i.*, v.definition_id, v.version_no FROM workflow_instance i "
        "JOIN workflow_version v ON v.id = i.version_id WHERE i.id = ?",
        int_id(instance_id, "instance_id"),
    )
    if row is None:
        raise ValidationError("entity_not_found", entity="workflow_instance", id=instance_id)
    return row


def entity_of(row: sqlite3.Row) -> tuple[str, int]:
    """``("task", id)`` or ``("project", id)`` of an instance row."""
    return ("task", row["task_id"]) if row["task_id"] is not None else ("project", row["project_id"])
