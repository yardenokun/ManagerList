"""Workflow migration: move an existing instance from its pinned version to a newer published one.

Publishing a new version NEVER touches existing instances (they keep the version they were created from, spec 10).
Moving one is explicit: ``plan_migration`` previews it (a pure read), ``apply_migration`` performs it.

Mapping. A stage is identified across versions by its ``stage_key`` (same key = same stage, whatever its name or
position); gates, deliverables and step templates by their lineage (see ``workflow_defs_model``).
* kept stages keep their visits, and every visit of a kept stage is re-pointed to the new version's stage (same key),
  so the instance's stage rows describe one version only: new gate decisions and deliverables are checked against
  the new definitions, and the optional flag of the stage - which decides whether a SKIPPED visit counts in the
  stage-based progress - is the pinned version's, for the engine and for the cache loader of ``work_progress`` alike.
  A finished visit keeps its status, its dates (re-pointing does not touch ``updated_at``, which is when a skipped or
  returned visit ended) and its gate decisions (they match by lineage); its deliverable instances follow the
  definitions of the same lineage, and one the new version dropped stays on the visit as retired history;
* retired stages (not in the new version): their rows stay, but every visit of such a stage becomes ``superseded`` -
  the status the engine already gives a visit that is replaced - because the stage no longer exists in the process: it
  leaves the stage-based progress (denominator and numerator) instead of distorting it. The former statuses are kept
  in the ``workflow_migration`` record (``plan_json``) and the visit keeps ``completed_at``;
* new stages get a ``pending`` visit 1 (with their deliverables) wherever they sit: one placed BEFORE the current
  stage is not skipped on the instance's behalf, it stays ``pending`` and the plan warns about it;
* gate decisions and deliverables of an open visit carry over to the new version's gate/deliverable of the same
  lineage; a deliverable the new version dropped stays on the visit as history and is not required any more;
* step templates added by the new version become task steps (open stages only, no duplicate of a step with the same
  stage and name); removed or renamed templates leave the existing steps alone (steps do not remember their
  template, so nothing is guessed). Planned dates are NOT recomputed: changed durations are listed
  (``schedule_changes``) for the user to review, never applied silently.

Refused (``MigrationBlocked``; the plan lists them in ``blocking``): the current stage no longer exists and no
``stage_mapping`` says where to continue (``current_stage_retired``), a mapping that is unknown or unnecessary, an
instance that is completed or cancelled, an archived task / project (``entity_archived``; ``apply_migration`` raises
``item_archived`` - archived items are read-only), added steps whose weight cannot be stored. The target must be a
PUBLISHED version of the SAME definition and a different version than the pin (``migration_target_invalid``); the
database checks the same. The ``workflow_migration`` row (with the plan as ``plan_json`` and the reason) is written
FIRST, then the pin and the stage rows are updated in the same transaction; the transition history is never
rewritten.

What was previewed is what is applied: the fingerprint of a plan covers the instance's state, the target AND the
stage mapping, and ``apply_migration`` refuses (``migration_plan_stale``) a ``stage_mapping`` that is not the plan's.
The plan also proposes revised planned dates for the stages that are still open (``revised_dates``; a proposal for
the user to review, never applied by the migration).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Collection, Mapping
from dataclasses import dataclass

from researchmanager.core import store
from researchmanager.core import workflow_runtime_write as w
from researchmanager.core.progress import StageInput, StageProgress, stage_progress
from researchmanager.core.workflow_defs_diff import ItemDiff, VersionDiff, diff_versions
from researchmanager.core.workflow_defs_model import (
    StageInfo,
    VersionDescription,
    describe_version,
    get_version,
)
from researchmanager.core.workflow_runtime import (
    actor_of,
    clean_reason,
    entity_archived,
    mutation,
    refresh_progress,
    require_editable,
)
from researchmanager.core.workflow_runtime_model import (
    STEP_WEIGHT_LIMIT,
    MigrationBlocked,
    Note,
    int_id,
    params,
)
from researchmanager.core.workflow_runtime_preview import check_weekend, plan_dates
from researchmanager.core.workflow_runtime_read import Context, load_context, stage_progress_inputs
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

KIND = "workflow_instance"
_WARN = "wfrt.migration.warning"
_PLAN_FORMAT = 1


# ------------------------------------------------------------------------------------------------ plan types


@dataclass(frozen=True)
class RetiredStage:
    """A stage the new version dropped. Its visits (history) stay in the instance."""

    stage_key: str
    name: str
    visits: tuple[tuple[int, str], ...]  # (visit_no, status)
    current: bool  # the instance is in it now: a stage mapping is required
    open_steps: tuple[str, ...] = ()  # steps of the task still open under this stage key (left alone, see warnings)


@dataclass(frozen=True)
class NewStage:
    stage_key: str
    name: str
    position: int
    optional: bool
    relation: str  # before_current | after_current | unknown (the current stage is retired and not mapped)


@dataclass(frozen=True)
class RenamedStage:
    stage_key: str
    old_name: str
    new_name: str


@dataclass(frozen=True)
class StepAddition:
    """A step the migration will create (a step template the new version added to a stage that is still open)."""

    stage_key: str
    stage_name: str
    name: str
    weight: float | None
    description: str | None = None


@dataclass(frozen=True)
class ItemChange:
    """A gate / deliverable / step template / required field that differs (``status``: added, removed, changed)."""

    stage_key: str
    status: str
    name: str
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScheduleChange:
    stage_key: str
    name: str
    old_days: int | None
    new_days: int | None
    old_basis: str
    new_basis: str


@dataclass(frozen=True)
class RevisedDates:
    """Planned dates the new version's durations would propose for a stage that is still open (or new).

    ``old_*`` are the planned dates the stage has now. ``new_*`` are chained from the planned start of the first stage
    exactly as a new instance's dates are (``workflow_runtime_preview.plan_dates``); ``note`` says why a date could
    not be proposed (``no_duration`` ...). A proposal only: the migration never rewrites a planned date."""

    stage_key: str
    name: str
    old_start: str | None
    old_due: str | None
    new_start: str | None
    new_due: str | None
    note: str | None = None


@dataclass(frozen=True)
class CurrentEffect:
    """What the migration means for the stage the instance is in."""

    stage_key: str | None  # the stage the instance is in now (None when no stage is active)
    stage_name: str | None
    retired: bool
    continues_in: str | None  # stage key where the instance continues (the same, or the mapped one)
    new_unmet_fields: tuple[str, ...] = ()  # required fields the new version adds that are still empty
    new_gates: tuple[str, ...] = ()
    new_deliverables: tuple[str, ...] = ()
    transitions: tuple[tuple[str, str, str | None], ...] = ()  # (kind, target key, label) leaving that stage


@dataclass(frozen=True)
class ProgressEffect:
    """Stage-based progress before and after (a separate metric from task progress; see the progress engine)."""

    old_percent: float | None
    new_percent: float | None
    old_counted: int
    new_counted: int
    old_superseded: int
    new_superseded: int

    @property
    def changes(self) -> bool:
        return self.old_percent != self.new_percent


@dataclass(frozen=True)
class MigrationPlan:
    """The preview of moving one instance to a newer published version of its definition (no writes)."""

    instance_id: int
    definition_id: int
    from_version_id: int
    to_version_id: int
    from_version_no: int
    to_version_no: int
    instance_status: str
    kept_stages: tuple[str, ...]
    retired_stages: tuple[RetiredStage, ...]
    new_stages: tuple[NewStage, ...]
    renamed_stages: tuple[RenamedStage, ...]
    moved_stages: tuple[str, ...]
    step_additions: tuple[StepAddition, ...]
    step_changes: tuple[ItemChange, ...]  # added / removed / changed templates (existing steps are left alone)
    field_changes: tuple[ItemChange, ...]
    gate_changes: tuple[ItemChange, ...]
    deliverable_changes: tuple[ItemChange, ...]
    transition_changes: tuple[ItemChange, ...]
    schedule_changes: tuple[ScheduleChange, ...]
    revised_dates: tuple[RevisedDates, ...]
    current: CurrentEffect
    progress: ProgressEffect
    blocking: tuple[Note, ...]
    warnings: tuple[Note, ...]
    stage_mapping: tuple[tuple[str, str], ...]
    fingerprint: str
    diff: VersionDiff

    @property
    def can_apply(self) -> bool:
        return not self.blocking


# ------------------------------------------------------------------------------------------------ planning


def _check_target(ctx: Context, target_version_id: object) -> VersionDescription:
    """The target's content; it must be a published, different version of the pinned version's definition."""
    target = get_version(ctx.conn, int_id(target_version_id, "target_version_id"))
    if target.definition_id != ctx.row["definition_id"]:
        raise ValidationError("migration_target_invalid", detail="other definition")
    if target.status != "published":
        raise ValidationError("migration_target_invalid", detail="not published")
    if target.id == ctx.row["version_id"]:
        raise ValidationError("migration_target_invalid", detail="same version")
    return describe_version(ctx.conn, target.id)


def _fingerprint(ctx: Context, target_id: int, mapping: tuple[tuple[str, str], ...]) -> str:
    """Identity of what a preview was made for: the instance's state, the target version and the stage mapping. A
    later change of the instance, or a different mapping, makes the preview stale (``json`` escapes every non-ASCII
    character, so the text is plain ASCII)."""
    state = [
        ctx.row["id"], ctx.row["version_id"], target_id, ctx.status, [(v.id, v.status) for v in ctx.visits],
        [list(pair) for pair in mapping],
    ]
    return hashlib.sha256(json.dumps(state).encode("ascii")).hexdigest()


def _clean_mapping(mapping: Mapping[str, str] | None) -> tuple[tuple[str, str], ...]:
    if mapping is None:
        return ()
    if not isinstance(mapping, Mapping) or not all(isinstance(k, str) and isinstance(v, str) for k, v in mapping.items()):
        raise ValidationError("invalid_value", field="stage_mapping")
    return tuple(sorted(mapping.items()))


def _item_changes(stage_key: str, items: tuple[ItemDiff, ...]) -> list[ItemChange]:
    return [ItemChange(stage_key, i.status, i.name, tuple(c.field for c in i.changes)) for i in items]


def _step_additions(
    ctx: Context, new_desc: VersionDescription, diff: VersionDiff, open_keys: set[str]
) -> tuple[list[StepAddition], list[str]]:
    """Templates the new version added to KEPT stages: those whose visit is still open become steps; the names of
    the stages that were too far along to receive them are returned separately."""
    additions: list[StepAddition] = []
    closed: list[str] = []
    for sd in diff.changed_stages:
        added = {i.ref for i in sd.step_templates if i.status == "added"}
        stage = new_desc.stage(sd.stage_key)
        if not added or stage is None:
            continue
        if sd.stage_key not in open_keys:
            closed.append(stage.name)
            continue
        existing = {s["name"] for s in ctx.steps.get(sd.stage_key, [])}
        additions += [
            StepAddition(sd.stage_key, stage.name, tpl.name, tpl.weight, tpl.description)
            for tpl in stage.step_templates
            if tpl.lineage in added and tpl.name not in existing
        ]
    return additions, closed


def _next_visit_no(ctx: Context, stage_key: str) -> int:
    """Visit number of the pending visit a NEW stage gets: 1, or after the visits of an earlier life of the same
    key (a stage a previous migration retired and this version brings back)."""
    latest = ctx.latest.get(stage_key)
    return 1 if latest is None else latest.visit_no + 1


def _simulated_inputs(
    ctx: Context, new_desc: VersionDescription, new_keys: list[str], mapped: str | None
) -> list[StageInput]:
    """The stage progress inputs the instance WILL have after the migration (what the apply step produces)."""
    optional = {s.stage_key: s.is_optional for s in new_desc.stages}
    rows = [
        [v.stage_key, v.status if v.stage_key in optional else "superseded", optional.get(v.stage_key, v.stage_optional),
         v.visit_no]
        for v in ctx.visits
    ]
    rows += [[key, "pending", optional[key], _next_visit_no(ctx, key)] for key in new_keys]
    if mapped is not None:  # the instance continues in ``mapped``: its latest visit is activated or replaced
        latest = max((r for r in rows if r[0] == mapped), key=lambda r: r[3])
        if latest[1] == "pending":
            latest[1] = "active"
        else:
            if latest[1] in ("completed", "skipped"):
                latest[1] = "superseded"
            rows.append([mapped, "active", optional[mapped], latest[3] + 1])
    return [StageInput(key, status, opt, no) for key, status, opt, no in rows]


def _progress_effect(before: StageProgress, after: StageProgress) -> ProgressEffect:
    return ProgressEffect(
        before.percent, after.percent, before.counted, after.counted, before.superseded_excluded,
        after.superseded_excluded,
    )


def _mapping_problems(
    ctx: Context, new_desc: VersionDescription, retired: list[RetiredStage], mapping: tuple[tuple[str, str], ...]
) -> list[Note]:
    out: list[Note] = []
    asked = dict(mapping)
    current_retired = next((r for r in retired if r.current), None)
    for key in asked:
        if current_retired is None or key != current_retired.stage_key:
            out.append(Note("mapping_not_needed", key, params(stage=key)))
    if current_retired is not None:
        target = asked.get(current_retired.stage_key)
        if target is None:
            out.append(Note("current_stage_retired", current_retired.stage_key, params(stage=current_retired.name)))
        elif new_desc.stage(target) is None:
            out.append(Note("mapping_target_unknown", current_retired.stage_key, params(target=target)))
    return out


def _current_effect(
    ctx: Context, new_desc: VersionDescription, diff: VersionDiff, continues: str | None
) -> CurrentEffect:
    cur = ctx.current
    key = cur.stage_key if cur else None
    old = ctx.desc.stage(key) if key else None
    target = new_desc.stage(continues) if continues else None
    base = CurrentEffect(key, cur.stage_name if cur else None, old is not None and new_desc.stage(key) is None,
                         continues)
    if target is None:
        return base
    stage_diff = diff.stage(target.stage_key)
    before = ctx.desc.stage(target.stage_key)  # None: the instance moves into a stage it was never in
    known = {f.field_id for f in before.required_fields} if before else set()
    added_gates = [i.name for i in (stage_diff.gates if stage_diff else ()) if i.status == "added"]
    added_deliverables = [i.name for i in (stage_diff.deliverables if stage_diff else ()) if i.status == "added"]
    return CurrentEffect(
        stage_key=base.stage_key, stage_name=base.stage_name, retired=base.retired, continues_in=continues,
        new_unmet_fields=tuple(
            f.label for f in target.required_fields
            if f.field_id not in known and not f.unavailable and f.field_id not in ctx.values
        ),
        new_gates=tuple(added_gates),
        new_deliverables=tuple(added_deliverables),
        transitions=tuple((tr.kind, tr.to_key, tr.label) for tr in new_desc.transitions_from(target.stage_key)),
    )


def _warnings(
    new_stages: list[NewStage], retired: list[RetiredStage], schedule: list[ScheduleChange], effect: CurrentEffect,
    progress: ProgressEffect, additions: list[StepAddition], closed: list[str],
) -> list[Note]:
    out: list[Note] = [
        Note("new_stage_before_current", s.stage_key, params(stage=s.name), _WARN)
        for s in new_stages if s.relation == "before_current"
    ]
    out += [
        Note("retired_stage_history", r.stage_key, params(stage=r.name), _WARN)
        for r in retired if any(status in ("completed", "skipped", "returned") for _no, status in r.visits)
    ]
    out += [
        Note("retired_stage_open_steps", r.stage_key, params(stage=r.name, steps=", ".join(r.open_steps)), _WARN)
        for r in retired if r.open_steps
    ]
    if effect.retired and effect.continues_in:
        out.append(Note("current_stage_replaced", effect.stage_key, params(stage=effect.stage_name or ""), _WARN))
    if effect.new_unmet_fields:
        out.append(Note("required_fields_missing", effect.continues_in, params(fields=", ".join(effect.new_unmet_fields)), _WARN))
    if effect.new_gates:
        out.append(Note("gates_added", effect.continues_in, params(gates=", ".join(effect.new_gates)), _WARN))
    if effect.new_deliverables:
        out.append(Note("deliverables_added", effect.continues_in, params(deliverables=", ".join(effect.new_deliverables)), _WARN))
    out += [
        Note("schedule_revised", c.stage_key, params(stage=c.name), _WARN) for c in schedule
    ]
    if additions:
        out.append(Note("steps_added", None, (), _WARN))
    if closed:
        out.append(Note("steps_not_added", None, params(stages=", ".join(closed)), _WARN))
    if progress.changes:
        out.append(Note("progress_changes", None, (), _WARN))
    return out


def _schedule_changes(diff: VersionDiff, old_desc: VersionDescription, new_desc: VersionDescription) -> list[ScheduleChange]:
    """Stages whose planned duration (days or basis) differs: the user reviews them, nothing is rescheduled."""
    out = []
    for sd in diff.changed_stages:
        fields = {c.field for c in sd.changes}
        if fields & {"duration_days", "duration_basis"}:
            old, new = old_desc.stage(sd.stage_key), new_desc.stage(sd.stage_key)
            out.append(ScheduleChange(
                sd.stage_key, new.name, old.duration_days, new.duration_days, old.duration_basis, new.duration_basis
            ))
    return out


def plan_migration(
    conn: sqlite3.Connection,
    instance_id: int,
    target_version_id: int,
    *,
    stage_mapping: Mapping[str, str] | None = None,
    weekend_days: Collection[int] | None = None,
) -> MigrationPlan:
    """Preview moving an instance to ``target_version_id`` (a pure read; works in read-only sessions).

    Raises ``migration_target_invalid`` unless the target is a published version, of the same definition, different
    from the pin. Everything else is reported IN the plan: ``blocking`` (what must be resolved before it can be
    applied - see the module docstring; ``can_apply`` is false then) and ``warnings`` (what the user should know).
    ``stage_mapping`` ({retired stage key: new stage key}) says where an instance continues whose current stage the
    new version dropped; leave it out to see the plan without it (it then blocks with ``current_stage_retired``).
    ``weekend_days`` (Monday=0) lets the proposed dates of stages counted in working days be computed
    (``revised_dates``); it never changes what is applied.
    """
    ctx = load_context(conn, instance_id)
    new_desc = _check_target(ctx, target_version_id)
    mapping = _clean_mapping(stage_mapping)
    weekend = check_weekend(weekend_days)
    diff = diff_versions(conn, ctx.row["version_id"], new_desc.version.id)
    return _plan(ctx, new_desc, diff, mapping, weekend)


def _revised_dates(ctx: Context, new_desc: VersionDescription, weekend: frozenset[int] | None) -> list[RevisedDates]:
    """Proposed planned dates under the new version's durations for every stage still open (or new) whose dates
    would differ. The chain starts at the planned start of the instance's first stage; without one nothing is
    proposed. A stage counted in working days cannot be judged without a working week (``weekend``): it is left out."""
    first = ctx.desc.stages[0] if ctx.desc.stages else None
    first_visit = next((v for v in ctx.visits if first and v.stage_key == first.stage_key and v.visit_no == 1), None)
    anchor = first_visit.planned_start if first_visit else None
    if anchor is None:
        return []
    out: list[RevisedDates] = []
    for stage, (start, due, note) in zip(new_desc.stages, plan_dates(new_desc.stages, anchor, weekend), strict=True):
        latest = ctx.latest.get(stage.stage_key)
        if latest is not None and latest.status not in ("pending", "active"):
            continue  # a finished stage keeps the dates it was planned with
        if note == "workdays_unknown":
            continue
        old = (latest.planned_start, latest.planned_due) if latest is not None else (None, None)
        if (start, due) != old:
            out.append(RevisedDates(stage.stage_key, stage.name, old[0], old[1], start, due, note))
    return out


def _plan(
    ctx: Context,
    new_desc: VersionDescription,
    diff: VersionDiff,
    mapping: tuple[tuple[str, str], ...],
    weekend: frozenset[int] | None = None,
) -> MigrationPlan:
    old_keys = [s.stage_key for s in ctx.desc.stages]
    new_keys = [s.stage_key for s in new_desc.stages]
    visits_by_key: dict[str, list] = {}
    for v in ctx.visits:
        visits_by_key.setdefault(v.stage_key, []).append(v)
    cur_key = ctx.current.stage_key if ctx.current else None
    retired = [
        RetiredStage(
            k, ctx.desc.stage(k).name, tuple((v.visit_no, v.status) for v in visits_by_key.get(k, [])), k == cur_key,
            tuple(step["name"] for step in ctx.steps.get(k, []) if step["state"] == "open"),
        )
        for k in old_keys if k not in new_keys
    ]
    added_keys = [k for k in new_keys if k not in old_keys]
    asked = dict(mapping)
    continues = cur_key if cur_key in new_keys else asked.get(cur_key or "")
    if continues not in new_keys:
        continues = None
    new_index = {k: i for i, k in enumerate(new_keys)}
    new_stages = [
        NewStage(
            k, new_desc.stage(k).name, new_desc.stage(k).position, new_desc.stage(k).is_optional,
            "unknown" if continues is None else
            ("before_current" if new_index[k] < new_index[continues] else "after_current"),
        )
        for k in added_keys
    ]
    renamed = [
        RenamedStage(s.stage_key, s.old_name or "", s.new_name or "") for s in diff.renamed_stages
    ]
    open_keys = {
        k for k, v in ((k, ctx.latest.get(k)) for k in new_keys) if v is None or v.status in ("pending", "active")
    }
    additions, closed = _step_additions(ctx, new_desc, diff, open_keys)
    before_current = {s.stage_key for s in new_stages if s.relation == "before_current"}
    for key in added_keys:  # a brand new stage: its templates become steps, unless the instance is already past it
        stage = new_desc.stage(key)
        if key in before_current:
            if stage.step_templates:
                closed.append(stage.name)
            continue
        taken = {s["name"] for s in ctx.steps.get(key, [])}  # steps of an earlier life of the same stage key
        additions += [
            StepAddition(key, stage.name, tpl.name, tpl.weight, tpl.description)
            for tpl in stage.step_templates if tpl.name not in taken
        ]
    if ctx.entity_kind != "task":
        additions, closed = [], []
    schedule = _schedule_changes(diff, ctx.desc, new_desc)
    effect = _current_effect(ctx, new_desc, diff, continues)
    before = stage_progress(stage_progress_inputs(ctx.conn, ctx.row["id"]))
    after = stage_progress(_simulated_inputs(ctx, new_desc, added_keys, continues if cur_key not in new_keys else None))
    progress = _progress_effect(before, after)
    blocking = _mapping_problems(ctx, new_desc, retired, mapping)
    if entity_archived(ctx.conn, ctx.entity_kind, ctx.entity_id):
        blocking.insert(0, Note("entity_archived"))
    if ctx.status not in ("active", "on_hold"):
        blocking.insert(0, Note("instance_not_migratable", None, params(status=t(f"wfrt.instance_status.{ctx.status}"))))
    if any(a.weight is not None and a.weight >= STEP_WEIGHT_LIMIT for a in additions):
        blocking.append(Note("step_weights_unrepresentable"))
    warnings = _warnings(new_stages, retired, schedule, effect, progress, additions, closed)
    changes = _changes_by_kind(diff)
    return MigrationPlan(
        instance_id=ctx.row["id"],
        definition_id=ctx.row["definition_id"],
        from_version_id=ctx.row["version_id"],
        to_version_id=new_desc.version.id,
        from_version_no=ctx.row["version_no"],
        to_version_no=new_desc.version.version_no,
        instance_status=ctx.status,
        kept_stages=tuple(k for k in new_keys if k in old_keys),
        retired_stages=tuple(retired),
        new_stages=tuple(new_stages),
        renamed_stages=tuple(renamed),
        moved_stages=tuple(m.stage_key for m in diff.moved_stages),
        step_additions=tuple(additions),
        step_changes=changes["steps"],
        field_changes=changes["fields"],
        gate_changes=changes["gates"],
        deliverable_changes=changes["deliverables"],
        transition_changes=tuple(
            ItemChange(i.ref.split(">", 1)[0], i.status, i.name, tuple(c.field for c in i.changes))
            for i in diff.transitions
        ),
        schedule_changes=tuple(schedule),
        revised_dates=tuple(_revised_dates(ctx, new_desc, weekend)),
        current=effect,
        progress=progress,
        blocking=tuple(blocking),
        warnings=tuple(warnings),
        stage_mapping=mapping,
        fingerprint=_fingerprint(ctx, new_desc.version.id, mapping),
        diff=diff,
    )


def _changes_by_kind(diff: VersionDiff) -> dict[str, tuple[ItemChange, ...]]:
    out: dict[str, list[ItemChange]] = {"steps": [], "fields": [], "gates": [], "deliverables": []}
    for sd in diff.stages:
        out["steps"] += _item_changes(sd.stage_key, sd.step_templates)
        out["fields"] += _item_changes(sd.stage_key, sd.required_fields)
        out["gates"] += _item_changes(sd.stage_key, sd.gates)
        out["deliverables"] += _item_changes(sd.stage_key, sd.deliverables)
    return {k: tuple(v) for k, v in out.items()}


# ------------------------------------------------------------------------------------------------ the record


def plan_json(plan: MigrationPlan, reason: str, mapping: Mapping[str, str]) -> str:
    """The plan as the JSON object stored in ``workflow_migration.plan_json`` (what was decided and why)."""
    data = {
        "format": _PLAN_FORMAT,
        "reason": reason,
        "from_version_id": plan.from_version_id,
        "to_version_id": plan.to_version_id,
        "from_version_no": plan.from_version_no,
        "to_version_no": plan.to_version_no,
        "stage_mapping": dict(mapping),
        "current_stage": {"before": plan.current.stage_key, "after": plan.current.continues_in},
        "kept_stages": list(plan.kept_stages),
        "retired_stages": [
            {"key": r.stage_key, "name": r.name, "visits": [list(v) for v in r.visits]} for r in plan.retired_stages
        ],
        "new_stages": [{"key": s.stage_key, "name": s.name, "relation": s.relation} for s in plan.new_stages],
        "renamed_stages": [{"key": r.stage_key, "old": r.old_name, "new": r.new_name} for r in plan.renamed_stages],
        "steps_added": [{"stage": a.stage_key, "name": a.name, "weight": a.weight} for a in plan.step_additions],
        "schedule_changes": [
            {"stage": c.stage_key, "old_days": c.old_days, "new_days": c.new_days} for c in plan.schedule_changes
        ],
        "warnings": [n.code for n in plan.warnings],
        "stage_progress": {"before": plan.progress.old_percent, "after": plan.progress.new_percent},
    }
    return json.dumps(data, ensure_ascii=False)


# ------------------------------------------------------------------------------------------------ apply


def _follow_new_version(ctx: Context, new_desc: VersionDescription, stamp: str) -> None:
    """Re-base the stage rows on the new version (see the module docstring).

    * every visit of a stage the new version has is re-pointed to that stage (an open one is touched and also gets
      the deliverables the new version added; a finished one keeps ``updated_at``, its status and its dates);
    * every visit of a stage the new version dropped becomes ``superseded`` (an open one can no longer happen; a
      finished one is history of a stage that no longer exists - its former status stays in ``plan_json``)."""
    by_key = {s.stage_key: s for s in new_desc.stages}
    for v in ctx.visits:
        stage = by_key.get(v.stage_key)
        if stage is None:
            if v.status != "superseded":
                w.set_visit_status(ctx.conn, v.id, "superseded", stamp)
        else:
            is_open = v.status in ("pending", "active")
            w.relink_visit(ctx.conn, v.id, stage, stamp if is_open else None)
            _sync_deliverables(ctx, v.id, stage, stamp, is_open=is_open)


def _sync_deliverables(ctx: Context, visit_id: int, stage: StageInfo, stamp: str, *, is_open: bool) -> None:
    """Deliverable instances of a visit follow the new definitions (same lineage). An open visit also gets the ones
    the new version added (``missing``); a finished visit gets none (history does not grow) and keeps its
    ``updated_at``, and a deliverable the new version dropped stays where it is, as retired history."""
    existing = {d.lineage: d for d in ctx.deliverables.get(visit_id, [])}
    for definition in stage.deliverables:
        known = existing.get(definition.lineage)
        if known is None:
            if is_open:
                w.insert_deliverable(ctx.conn, visit_id, definition.id, stamp)
        elif known.def_id != definition.id:
            w.relink_deliverable(ctx.conn, known.id, definition.id, stamp if is_open else None)


def _create_new_stages(ctx: Context, new_desc: VersionDescription, plan: MigrationPlan, stamp: str) -> None:
    """A ``pending`` visit (with its deliverables) for every stage the new version added, wherever it sits."""
    for added in plan.new_stages:
        stage = new_desc.stage(added.stage_key)
        visit_id = w.insert_visit(
            ctx.conn, ctx.row["id"], stage, _next_visit_no(ctx, stage.stage_key), "pending", stamp
        )
        w.insert_deliverables(ctx.conn, visit_id, stage, stamp)


def _create_steps(ctx: Context, plan: MigrationPlan, stamp: str) -> list[str]:
    """The planned step additions as task steps (the plan already left out stages that are closed). Returns their
    names."""
    if ctx.entity_kind != "task":
        return []
    position = w.next_step_position(ctx.conn, ctx.entity_id)
    for offset, add in enumerate(plan.step_additions):
        w.insert_step(
            ctx.conn, ctx.entity_id, add.stage_key, add.name, add.description, add.weight, position + offset, stamp
        )
    return [add.name for add in plan.step_additions]


@mutation
def apply_migration(
    session: WorkspaceSession,
    instance_id: int,
    plan: MigrationPlan,
    *,
    reason: str,
    stage_mapping: Mapping[str, str] | None = None,
) -> int:
    """Move the instance to ``plan.to_version_id``. Returns the ``workflow_migration`` id.

    ``plan`` is the preview the user confirmed; it is re-planned inside the transaction and refused as stale
    (``migration_plan_stale``) if the instance changed since. ``reason`` is mandatory (``reason_required``).
    ``stage_mapping`` ({retired stage key: new stage key}) is the mapping the plan was made with (the one a retired
    current stage needs); it may be left out, and any other mapping is refused as stale - what is applied is exactly
    what was previewed. A plan with problems raises ``MigrationBlocked`` (``.problems``); an archived task / project
    is refused with ``item_archived``. The ``workflow_migration`` row is written FIRST, then the pin and the
    stage/deliverable/step rows are updated, in one transaction with an audit row; history (events, gate decisions,
    the facts of finished visits) is preserved (see the module docstring for what is re-based).
    """
    actor = actor_of(session)
    why = clean_reason(reason)
    if not why:
        raise ValidationError("reason_required")
    if not isinstance(plan, MigrationPlan) or plan.instance_id != instance_id:
        raise ValidationError("invalid_value", field="plan")
    conn = session.conn
    mapping = plan.stage_mapping
    if stage_mapping is not None and _clean_mapping(stage_mapping) != mapping:
        raise ValidationError("migration_plan_stale")
    with tx(conn):
        ctx = load_context(conn, int_id(instance_id, "instance_id"))
        require_editable(conn, ctx.entity_kind, ctx.entity_id)
        new_desc = _check_target(ctx, plan.to_version_id)
        fresh = _plan(ctx, new_desc, diff_versions(conn, ctx.row["version_id"], new_desc.version.id), mapping)
        if fresh.fingerprint != plan.fingerprint:
            raise ValidationError("migration_plan_stale")
        if fresh.blocking:
            raise MigrationBlocked(fresh.blocking)
        stamp = store.now()
        migration_id = int(
            conn.execute(
                "INSERT INTO workflow_migration (instance_id, from_version_id, to_version_id, applied_at, actor_label, "
                "plan_json) VALUES (?,?,?,?,?,?)",
                (ctx.row["id"], fresh.from_version_id, fresh.to_version_id, stamp, actor, plan_json(fresh, why, dict(mapping))),
            ).lastrowid or 0
        )
        conn.execute(
            "UPDATE workflow_instance SET version_id = ?, updated_at = ? WHERE id = ?",
            (fresh.to_version_id, stamp, ctx.row["id"]),
        )
        w.touch_entity(conn, ctx.entity_kind, ctx.entity_id, stamp)
        _follow_new_version(ctx, new_desc, stamp)
        _create_new_stages(ctx, new_desc, fresh, stamp)
        if fresh.current.retired and fresh.current.continues_in:
            w.enter_stage(conn, ctx.row["id"], new_desc.stage(fresh.current.continues_in), stamp)
        created = _create_steps(ctx, fresh, stamp)
        if created:
            session.record(
                "task", ctx.entity_id, "instance_steps_created",
                {"steps": (0, len(created)), "step": (None, created)}, why,
            )
        session.record(
            KIND, ctx.row["id"], "instance_migrated",
            {"version": (fresh.from_version_no, fresh.to_version_no),
             "stage": (fresh.current.stage_key, fresh.current.continues_in)},
            why,
        )
        refresh_progress(session, ctx.entity_kind, ctx.entity_id, steps=bool(created))
    return migration_id
