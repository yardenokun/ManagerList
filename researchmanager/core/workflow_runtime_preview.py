"""Workflow runtime - what a new instance would create (and the plan ``start_instance`` executes).

``plan_materialization`` is the single source of truth: ``preview_new_instance`` shows it, ``start_instance`` writes
it, so the new-item preview can never disagree with the result. Nothing here writes.

Decisions (documented because the schema leaves them open)
* Every stage of the version gets a ``stage_instance`` (visit 1) at once: the initial stage ``active``, all others
  ``pending``. Gate decisions and deliverables can therefore be prepared for a later stage.
* Step templates become TASK steps (``step`` rows carrying the stage key, ``state='open'``); a project has no steps
  table, so for a project instance no steps are created (``NewInstancePreview.steps_materialized`` is false and a
  stage's ``require_steps_done`` has nothing to check). Deliverable definitions become ``deliverable_instance``
  rows (``missing``) for tasks and projects alike.
* Step weights are relative. A template weight may be any finite positive float, a running step must stay below
  1e15 (m0003): when the largest template weight reaches that bound ALL weights of the version are scaled by one
  factor (unweighted steps count as 1.0, as in the progress engine), and a template whose scaled weight would
  underflow to zero makes the version unstartable (``step_weights_unrepresentable``).
* Planned dates are a PROPOSAL from the start date and the stage durations, chained in stage order (optional
  stages included): a stage of ``n`` days starting on day ``d`` ends on ``d + n - 1`` (inclusive), the next stage
  starts the following day, a zero-day stage starts and ends on the same day and takes no time. The ``workdays``
  basis needs a working week: nothing here guesses a weekend, so unless ``weekend_days`` is passed (Python weekday
  numbers, Monday=0) those stages get no dates, and neither does anything after a stage whose dates are unknown.
  Holidays are not modelled. Without a start date there are no planned dates at all.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, timedelta

from researchmanager.core import store
from researchmanager.core.workflow_defs_model import (
    StageInfo,
    StepTemplateInfo,
    VersionDescription,
    describe_version,
    get_definition,
    get_version,
)
from researchmanager.core.workflow_runtime_model import (
    ENTITY_KINDS,
    STEP_WEIGHT_LIMIT,
    STEP_WEIGHT_TARGET,
    NewInstancePreview,
    Note,
    PreviewDeliverable,
    PreviewGate,
    PreviewStage,
    PreviewStep,
    int_id,
)
from researchmanager.core.workflow_runtime_read import find_instance
from researchmanager.errors import ValidationError

_NOTE_PREFIX = "wfrt.start.problem"


def folder_plan(conn: sqlite3.Connection, version_id: int, entity_kind: str) -> tuple[str, ...]:
    """HOOK for the folder-generation phase: the relative folders a new instance would create.

    Folder templates arrive with the storage phase (spec 17), so for now this returns an empty tuple and the new-item
    preview shows no folders. A later phase replaces this function (keeping the signature); it must stay a pure read
    - the preview is shown before anything is committed and must never touch the filesystem."""
    return ()


# ------------------------------------------------------------------------------------------------ inputs


def check_entity_kind(entity_kind: object) -> str:
    if entity_kind not in ENTITY_KINDS:
        raise ValidationError("invalid_value", field="entity_kind")
    return str(entity_kind)


def check_weekend(weekend_days: Collection[int] | None) -> frozenset[int] | None:
    """The non-working weekdays (Monday=0 ... Sunday=6), or ``None`` when no working week is known."""
    if weekend_days is None:
        return None
    try:
        days = frozenset(weekend_days)
    except TypeError as exc:
        raise ValidationError("invalid_value", field="weekend_days") from exc
    if any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in days) or len(days) > 6:
        raise ValidationError("invalid_value", field="weekend_days")
    return days


def published_description(conn: sqlite3.Connection, version_id: int) -> VersionDescription:
    """The full content of a PUBLISHED version; any other status raises ``version_not_published``."""
    version = get_version(conn, int_id(version_id, "version_id"))
    if version.status != "published":
        raise ValidationError("version_not_published", id=version.id)
    return describe_version(conn, version.id)


# ------------------------------------------------------------------------------------------------ weights


def scale_step_weights(stages: tuple[StageInfo, ...]) -> dict[int, float | None] | None:
    """``{step_template id: weight to store}`` for the whole version, or ``None`` when it cannot be represented."""
    templates = [tpl for stage in stages for tpl in stage.step_templates]
    weights = [tpl.weight for tpl in templates if tpl.weight is not None]
    if not weights or max(weights) < STEP_WEIGHT_LIMIT:
        return {tpl.id: tpl.weight for tpl in templates}
    factor = STEP_WEIGHT_TARGET / max(weights)
    out: dict[int, float | None] = {}
    for tpl in templates:
        scaled = (1.0 if tpl.weight is None else tpl.weight) * factor
        if not math.isfinite(scaled) or scaled <= 0.0:
            return None
        out[tpl.id] = scaled
    return out


# ------------------------------------------------------------------------------------------------ dates


def _add_workdays(start: date, days: int, weekend: frozenset[int]) -> date:
    """``start`` (a working day) moved forward by ``days`` working days."""
    per_week = 7 - len(weekend)
    weeks, rest = divmod(days, per_week)
    current = start + timedelta(weeks=weeks)
    while rest:
        current += timedelta(days=1)
        if current.weekday() not in weekend:
            rest -= 1
    return current


def _next_workday(day: date, weekend: frozenset[int]) -> date:
    while day.weekday() in weekend:
        day += timedelta(days=1)
    return day


def _span(cursor: date, stage: StageInfo, weekend: frozenset[int] | None) -> tuple[date, date | None, str | None]:
    """(start, due, note) of one stage that starts no earlier than ``cursor``."""
    days = stage.duration_days
    if days is None:
        return cursor, None, "no_duration"
    if stage.duration_basis == "workdays":
        if weekend is None:
            return cursor, None, "workdays_unknown"
        start = _next_workday(cursor, weekend)
        return start, (start if days == 0 else _add_workdays(start, days - 1, weekend)), None
    return cursor, (cursor if days == 0 else cursor + timedelta(days=days - 1)), None


def plan_dates(
    stages: tuple[StageInfo, ...], start_date: str | None, weekend: frozenset[int] | None
) -> list[tuple[str | None, str | None, str | None]]:
    """``(planned_start, planned_due, note)`` for every stage, chained from ``start_date`` (see module docstring).

    ``note`` says why a date is missing: ``no_start`` (no start date), ``no_duration`` (the stage has none),
    ``workdays_unknown`` (workdays basis without a working week) or ``out_of_range`` (past the last calendar day)."""
    out: list[tuple[str | None, str | None, str | None]] = []
    cursor = date.fromisoformat(start_date) if start_date else None
    why = None if cursor else "no_start"
    for stage in stages:
        if cursor is None:
            out.append((None, None, why))
            continue
        try:
            start, due, why = _span(cursor, stage, weekend)
            cursor = None if due is None else (due if (stage.duration_days or 0) == 0 else due + timedelta(days=1))
        except OverflowError:
            start, due, why, cursor = cursor, None, "out_of_range", None
        out.append((start.isoformat(), due.isoformat() if due else None, why))
    return out


# ------------------------------------------------------------------------------------------------ the plan


@dataclass(frozen=True)
class StagePlan:
    """One stage instance to create, with its dates and the step templates to turn into steps."""

    stage: StageInfo
    status: str
    planned_start: str | None
    planned_due: str | None
    dates_note: str | None
    steps: tuple[tuple[StepTemplateInfo, float | None], ...]  # (template, weight to store)


@dataclass(frozen=True)
class Materialization:
    stages: tuple[StagePlan, ...]
    initial: StageInfo | None
    blocking: tuple[Note, ...]


def plan_materialization(
    desc: VersionDescription,
    start_date: str | None = None,
    weekend_days: Collection[int] | None = None,
    *,
    steps: bool = True,
) -> Materialization:
    """What a new instance of ``desc`` consists of (no database access, no writes).

    ``steps`` is false for a project: it has no steps table, so step weights cannot block it."""
    weekend = check_weekend(weekend_days)
    stages = desc.stages
    initial = [s for s in stages if s.is_initial]
    blocking: list[Note] = []
    if len(initial) != 1:
        blocking.append(Note("no_initial_stage", prefix=_NOTE_PREFIX))
    weights = scale_step_weights(stages)
    if weights is None:
        if steps:
            blocking.append(Note("step_weights_unrepresentable", prefix=_NOTE_PREFIX))
        weights = {tpl.id: tpl.weight for s in stages for tpl in s.step_templates}
    dates = plan_dates(stages, start_date, weekend)
    plans = tuple(
        StagePlan(
            stage=stage,
            status="active" if stage.is_initial else "pending",
            planned_start=start,
            planned_due=due,
            dates_note=note,
            steps=tuple((tpl, weights[tpl.id]) for tpl in stage.step_templates),
        )
        for stage, (start, due, note) in zip(stages, dates, strict=True)
    )
    return Materialization(plans, initial[0] if len(initial) == 1 else None, tuple(blocking))


def clean_start_date(value: object) -> str | None:
    """An ISO date or ``None`` (``bad_date`` otherwise)."""
    return store.check_date(value, field="start_date")


# ------------------------------------------------------------------------------------------------ preview


_PREVIEW_ENTITY_SQL = {
    "task": "SELECT id, archived_at, planned_start FROM task WHERE id = ?",
    "project": "SELECT id, archived_at, planned_start FROM project WHERE id = ?",
}


def _preview_entity(conn: sqlite3.Connection, kind: str, entity_id: object) -> sqlite3.Row:
    wanted = int_id(entity_id, "entity_id")
    try:
        row = conn.execute(_PREVIEW_ENTITY_SQL[kind], (wanted,)).fetchone()
    except OverflowError:
        row = None
    if row is None:
        raise ValidationError("entity_not_found", entity=kind, id=wanted)
    return row


def _blocking(
    plan: Materialization, definition_archived: bool, conn: sqlite3.Connection, kind: str, entity: sqlite3.Row | None
) -> tuple[Note, ...]:
    """Every reason ``start_instance`` would refuse: the version's own (no initial stage, weights), an archived
    definition and - when the preview is for a given item - an archived item or one that already has an instance."""
    out = list(plan.blocking)
    if definition_archived:
        out.append(Note("definition_archived", prefix=_NOTE_PREFIX))
    if entity is not None:
        if entity["archived_at"] is not None:
            out.append(Note("entity_archived", prefix=_NOTE_PREFIX))
        if find_instance(conn, kind, entity["id"]) is not None:
            out.append(Note("instance_exists", prefix=_NOTE_PREFIX))
    return tuple(out)


def preview_new_instance(
    conn: sqlite3.Connection,
    entity_kind: str,
    version_id: int,
    *,
    entity_id: int | None = None,
    start_date: str | None = None,
    weekend_days: Collection[int] | None = None,
) -> NewInstancePreview:
    """Exactly what ``start_instance`` would create for ``version_id`` - with NO writes (works read-only).

    Stages in order with their optional/initial/terminal flags, planned durations and (given ``start_date``)
    planned dates, steps, deliverables, gates and required fields, plus the folders hook. ``blocking`` lists why
    ``start_instance`` would refuse: the version cannot be run, its definition is archived and, when ``entity_id``
    names the task / project the preview is for, that the item is archived or already has a workflow. ``entity_id``
    also supplies the start date the way ``start_instance`` does: without an explicit ``start_date`` the item's own
    planned start proposes the dates. (``start_instance`` reads no participants: the stage owners and reviewers of a
    definition are free-text roles, so nothing about people can differ.) Raises ``version_not_published`` for a draft
    or retired version. See the module docstring for how dates are proposed.
    """
    kind = check_entity_kind(entity_kind)
    desc = published_description(conn, version_id)
    entity = None if entity_id is None else _preview_entity(conn, kind, entity_id)
    start = clean_start_date(start_date) or (entity["planned_start"] if entity is not None else None)
    plan = plan_materialization(desc, start, weekend_days, steps=kind == "task")
    definition = get_definition(conn, desc.version.definition_id)
    return NewInstancePreview(
        version_id=desc.version.id,
        version_no=desc.version.version_no,
        definition_id=definition.id,
        definition_name=definition.name,
        entity_kind=kind,
        start_date=start,
        initial_stage_key=plan.initial.stage_key if plan.initial else "",
        stages=tuple(_preview_stage(p) for p in plan.stages),
        steps_materialized=kind == "task",
        folders=folder_plan(conn, desc.version.id, kind),
        blocking=_blocking(plan, definition.archived, conn, kind, entity),
        entity_id=None if entity is None else int(entity["id"]),
    )


def _preview_stage(plan: StagePlan) -> PreviewStage:
    stage = plan.stage
    return PreviewStage(
        stage_key=stage.stage_key,
        name=stage.name,
        position=stage.position,
        optional=stage.is_optional,
        initial=stage.is_initial,
        terminal=stage.is_terminal,
        status=plan.status,
        duration_days=stage.duration_days,
        duration_basis=stage.duration_basis,
        planned_start=plan.planned_start,
        planned_due=plan.planned_due,
        dates_note=plan.dates_note,
        owner_label=stage.owner_label,
        reviewer_label=stage.reviewer_label,
        steps=tuple(PreviewStep(tpl.name, tpl.weight, stored) for tpl, stored in plan.steps),
        deliverables=tuple(PreviewDeliverable(d.name, d.required) for d in stage.deliverables),
        gates=tuple(PreviewGate(g.name, g.kind, g.applies_on, g.allow_override) for g in stage.gates),
        required_fields=tuple(f.label for f in stage.required_fields if not f.unavailable),
    )
