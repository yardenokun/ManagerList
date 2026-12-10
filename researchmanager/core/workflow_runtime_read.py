"""Workflow runtime - reads: context, gate/deliverable state, prerequisites, available transitions, summary.

Every function here takes a plain ``sqlite3.Connection`` (works in read-only sessions) and never writes; the
mutating side (``workflow_runtime``) reuses ``load_context`` / ``plan_move`` so that what the screen shows as
blocked is exactly what the engine refuses.

Prerequisites of a transition (spec section 10: completion, approval and deliverable checks are SEPARATE)
* forward kinds (advance, skip, branch) check the SOURCE stage's exit side - its required fields (completion), its
  steps when ``require_steps_done`` (completion, tasks only), its ``exit`` gates (approval) and its required
  deliverables (deliverables) - and the TARGET stage's ``entry`` gates;
* rework and reopen are returns for correction: nothing is checked (a stage that is sent back is by definition not
  finished), but the definition's ``requires_reason`` (and always for reopen) demands a reason;
* a required field whose field or work type is archived is not demanded (it can no longer be filled), and neither is
  one that belongs to a work type other than the item's own (the item has no way to fill it; a value stored from an
  earlier type still counts);
* a gate is met when its LATEST decision on the visit approves (``approved`` / ``satisfied`` / ``overridden``);
  ``rejected`` and ``revoked`` leave it unmet. A decision recorded against an earlier version of the same gate
  (same lineage) still counts after a migration. A ``deliverable`` gate is derived: met when every required
  deliverable of the stage is accepted (or not applicable), or when an override was decided;
* a required deliverable is delivered when it is ``submitted``, ``accepted`` or ``na``.
Elapsed time never appears here: a stage is never completed, approved or blocked by the clock.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from researchmanager.core import worktypes
from researchmanager.core.progress import StageInput
from researchmanager.core.workflow_defs_model import (
    FORWARD_KINDS,
    GateInfo,
    StageInfo,
    TransitionInfo,
    VersionDescription,
    describe_version,
    item_lineage,
    latest_published,
)
from researchmanager.core.workflow_runtime_model import (
    APPROVING_DECISIONS,
    DeliverableState,
    GateState,
    InstanceSummary,
    StageState,
    StepCounts,
    TimeInStage,
    TransitionOption,
    Unmet,
    Visit,
    entity_of,
    instance_row,
    params,
)
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

# ------------------------------------------------------------------------------------------------ loading

_VISITS_SQL = (
    "SELECT si.id, si.stage_key, si.visit_no, si.status, si.stage_def_id, si.planned_start, si.planned_due, "
    "       si.started_at, si.completed_at, si.updated_at, si.owner_person_id, si.notes, "
    "       sd.name, sd.position, sd.is_optional, sd.is_terminal, sd.version_id "
    "FROM stage_instance si JOIN stage_def sd ON sd.id = si.stage_def_id "
    "WHERE si.instance_id = ? ORDER BY si.id"
)


def load_visits(conn: sqlite3.Connection, instance_id: int) -> list[Visit]:
    """Every visit of the instance (all stages, all loops), oldest row first."""
    return [
        Visit(
            id=r["id"],
            stage_key=r["stage_key"],
            visit_no=r["visit_no"],
            status=r["status"],
            stage_def_id=r["stage_def_id"],
            stage_name=r["name"],
            stage_position=r["position"],
            stage_optional=bool(r["is_optional"]),
            stage_terminal=bool(r["is_terminal"]),
            stage_version_id=r["version_id"],
            planned_start=r["planned_start"],
            planned_due=r["planned_due"],
            started_at=r["started_at"],
            completed_at=r["completed_at"],
            updated_at=r["updated_at"],
            owner_person_id=r["owner_person_id"],
            notes=r["notes"],
        )
        for r in conn.execute(_VISITS_SQL, (instance_id,))
    ]


def latest_visits(visits: list[Visit]) -> dict[str, Visit]:
    """The highest visit number of every stage key."""
    latest: dict[str, Visit] = {}
    for visit in visits:
        known = latest.get(visit.stage_key)
        if known is None or visit.visit_no > known.visit_no:
            latest[visit.stage_key] = visit
    return latest


_DECISIONS_SQL = (
    "SELECT d.*, g.uid AS gate_uid FROM gate_decision d "
    "JOIN gate_def g ON g.id = d.gate_def_id "
    "JOIN stage_instance si ON si.id = d.stage_instance_id WHERE si.instance_id = ? ORDER BY d.id"
)

_DELIVERABLES_SQL = (
    "SELECT di.id, di.deliverable_def_id, di.stage_instance_id, di.status, di.version_label, di.owner_person_id, "
    "       di.due_date, di.notes, dd.name, dd.required, dd.uid AS def_uid, dd.version_id AS def_version_id, "
    "       si.stage_key, si.visit_no, sd.version_id AS visit_version_id "
    "FROM deliverable_instance di "
    "JOIN deliverable_def dd ON dd.id = di.deliverable_def_id "
    "JOIN stage_instance si ON si.id = di.stage_instance_id "
    "JOIN stage_def sd ON sd.id = si.stage_def_id "
    "WHERE si.instance_id = ? ORDER BY si.id, dd.position, dd.id"
)

_STEPS_SQL = (
    "SELECT id, name, state, stage_key FROM step "
    "WHERE task_id = ? AND removed_at IS NULL AND stage_key IS NOT NULL ORDER BY position, id"
)


@dataclass
class Context:
    """One consistent snapshot of an instance (loaded inside the caller's transaction when it writes)."""

    conn: sqlite3.Connection
    row: sqlite3.Row
    desc: VersionDescription
    entity_kind: str
    entity_id: int
    visits: list[Visit]
    latest: dict[str, Visit]
    current: Visit | None
    decisions: dict[tuple[int, str], list[sqlite3.Row]]
    deliverables: dict[int, list[DeliverableState]]
    values: dict[int, object]
    steps: dict[str, list[sqlite3.Row]]
    own_fields: frozenset[int] = frozenset()  # custom fields of the item's CURRENT work type

    @property
    def status(self) -> str:
        return self.row["status"]

    def demands(self, field_id: int) -> bool:
        """True when a required field is still empty AND the item can fill it (it belongs to the item's work type)."""
        return field_id not in self.values and field_id in self.own_fields


def _current_visit(row: sqlite3.Row, visits: list[Visit]) -> Visit | None:
    """The active visit; a completed instance rests on the terminal visit it completed last."""
    active = [v for v in visits if v.status == "active"]
    if active:
        return active[0]
    if row["status"] != "completed":
        return None
    done = [v for v in visits if v.status == "completed" and v.stage_terminal]
    return max(done, key=lambda v: (v.completed_at or "", v.id), default=None)


def _decisions(conn: sqlite3.Connection, instance_id: int) -> dict[tuple[int, str], list[sqlite3.Row]]:
    out: dict[tuple[int, str], list[sqlite3.Row]] = {}
    for r in conn.execute(_DECISIONS_SQL, (instance_id,)):
        out.setdefault((r["stage_instance_id"], item_lineage(r["gate_uid"])), []).append(r)
    return out


def _deliverables(conn: sqlite3.Connection, instance_id: int) -> dict[int, list[DeliverableState]]:
    """Deliverable instances by visit id. ``retired``: the definition is older than the visit's stage (a deliverable
    the new version dropped, kept as history after a migration)."""
    out: dict[int, list[DeliverableState]] = {}
    for r in conn.execute(_DELIVERABLES_SQL, (instance_id,)):
        visit_id = r["stage_instance_id"]
        out.setdefault(visit_id, []).append(
            DeliverableState(
                id=r["id"],
                def_id=r["deliverable_def_id"],
                stage_key=r["stage_key"],
                visit_id=visit_id,
                visit_no=r["visit_no"],
                name=r["name"],
                required=bool(r["required"]),
                status=r["status"],
                version_label=r["version_label"],
                owner_person_id=r["owner_person_id"],
                due_date=r["due_date"],
                notes=r["notes"],
                retired=r["def_version_id"] != r["visit_version_id"],
                lineage=item_lineage(r["def_uid"]),
            )
        )
    return out


def _entity_steps(conn: sqlite3.Connection, kind: str, entity_id: int) -> dict[str, list[sqlite3.Row]]:
    """The live steps of a task by stage key (a project has no steps)."""
    out: dict[str, list[sqlite3.Row]] = {}
    if kind != "task":
        return out
    for r in conn.execute(_STEPS_SQL, (entity_id,)):
        out.setdefault(r["stage_key"], []).append(r)
    return out


_OWN_FIELDS_SQL = {
    "task": "SELECT f.id FROM field_definition f JOIN task e ON e.work_type_id = f.work_type_id WHERE e.id = ?",
    "project": "SELECT f.id FROM field_definition f JOIN project e ON e.work_type_id = f.work_type_id WHERE e.id = ?",
}


def _own_fields(conn: sqlite3.Connection, kind: str, entity_id: int) -> frozenset[int]:
    """Ids of the custom fields the item's current work type owns (a typeless item owns none)."""
    return frozenset(r[0] for r in conn.execute(_OWN_FIELDS_SQL[kind], (entity_id,)))


def load_context(conn: sqlite3.Connection, instance_id: int) -> Context:
    """Read everything the checks need about one instance. Raises ``entity_not_found``."""
    row = instance_row(conn, instance_id)
    kind, entity_id = entity_of(row)
    visits = load_visits(conn, row["id"])
    return Context(
        conn=conn,
        row=row,
        desc=describe_version(conn, row["version_id"]),
        entity_kind=kind,
        entity_id=entity_id,
        visits=visits,
        latest=latest_visits(visits),
        current=_current_visit(row, visits),
        decisions=_decisions(conn, row["id"]),
        deliverables=_deliverables(conn, row["id"]),
        values=worktypes.get_values(conn, kind, entity_id, include_other_types=True),
        steps=_entity_steps(conn, kind, entity_id),
        own_fields=_own_fields(conn, kind, entity_id),
    )


# ------------------------------------------------------------------------------------------------ gates


def _shown(names: list[str], limit: int = 8) -> str:
    shown = ", ".join(names[:limit])
    return shown + ", …" if len(names) > limit else shown


def gate_state(ctx: Context, gate: GateInfo, stage_key: str, visit: Visit | None) -> GateState:
    """Where ``gate`` stands for ``visit`` (``None``: the stage has no visit that can hold decisions yet)."""
    rows = ctx.decisions.get((visit.id, gate.lineage), []) if visit else []
    last = rows[-1] if rows else None
    open_names: tuple[str, ...] = ()
    if gate.kind == "deliverable":
        items = ctx.deliverables.get(visit.id, []) if visit else []
        open_names = tuple(d.name for d in items if d.required and not d.retired and not d.accepted)
        if last is not None and last["decision"] == "overridden":
            state, met = "overridden", True
        else:
            met = not open_names
            state = "satisfied" if met else "pending"
    elif last is None:
        state, met = "pending", False
    else:
        state = last["decision"]
        met = state in APPROVING_DECISIONS
    return GateState(
        gate_id=gate.id,
        name=gate.name,
        kind=gate.kind,
        applies_on=gate.applies_on,
        allow_override=gate.allow_override,
        approver_label=gate.approver_label,
        stage_key=stage_key,
        visit_id=visit.id if visit else None,
        state=state,
        met=met,
        decided_at=last["decided_at"] if last else None,
        actor=last["actor_label"] if last else None,
        comment=last["comment"] if last else None,
        override_reason=last["override_reason"] if last else None,
        open_deliverables=open_names,
    )


def _gate_unmet(stage: StageInfo, gs: GateState) -> Unmet:
    if gs.kind == "deliverable":
        key, category = "wfrt.unmet.gate_deliverables", "deliverable"
        values = params(gate=gs.name, stage=stage.name, names=_shown(list(gs.open_deliverables)))
    else:
        key = {"rejected": "wfrt.unmet.gate_rejected", "revoked": "wfrt.unmet.gate_revoked"}.get(
            gs.state, "wfrt.unmet.gate_pending"
        )
        category = "approval"
        values = params(gate=gs.name, stage=stage.name)
    return Unmet("gate", gs.gate_id, stage.stage_key, key, values, category, gs.allow_override, gs.kind)


def stage_gate_states(ctx: Context, stage: StageInfo, visit: Visit | None) -> tuple[GateState, ...]:
    return tuple(gate_state(ctx, g, stage.stage_key, visit) for g in stage.gates)


# ------------------------------------------------------------------------------------------------ prerequisites


def _field_unmet(ctx: Context, stage: StageInfo) -> list[Unmet]:
    return [
        Unmet(
            "required_field", rf.field_id, stage.stage_key, "wfrt.unmet.required_field",
            params(field=rf.label, stage=stage.name), "completion",
        )
        for rf in stage.required_fields
        if not rf.unavailable and ctx.demands(rf.field_id)
    ]


def _steps_unmet(ctx: Context, stage: StageInfo) -> list[Unmet]:
    if not stage.require_steps_done:
        return []
    open_steps = [s["name"] for s in ctx.steps.get(stage.stage_key, []) if s["state"] == "open"]
    if not open_steps:
        return []
    return [
        Unmet(
            "steps_open", stage.id, stage.stage_key, "wfrt.unmet.steps_open",
            params(stage=stage.name, names=_shown(open_steps)), "completion",
        )
    ]


def _deliverable_unmet(ctx: Context, stage: StageInfo, visit: Visit) -> list[Unmet]:
    return [
        Unmet(
            "deliverable", d.def_id, stage.stage_key, "wfrt.unmet.deliverable",
            params(deliverable=d.name, state=t(f"wfrt.deliverable_state.{d.status}"), stage=stage.name),
            "deliverable",
        )
        for d in ctx.deliverables.get(visit.id, [])
        if d.required and not d.retired and not d.delivered
    ]


def exit_unmet(ctx: Context, stage: StageInfo, visit: Visit) -> list[Unmet]:
    """What still stands between ``visit`` of ``stage`` and its completion (fields, steps, exit gates, deliverables)."""
    out = _field_unmet(ctx, stage) + _steps_unmet(ctx, stage)
    for gate in stage.gates:
        if gate.applies_on == "exit":
            gs = gate_state(ctx, gate, stage.stage_key, visit)
            if not gs.met:
                out.append(_gate_unmet(stage, gs))
    return out + _deliverable_unmet(ctx, stage, visit)


def entry_visit(ctx: Context, stage: StageInfo) -> Visit | None:
    """The visit an entry gate decision attaches to: the stage's pending visit (a stage that was already worked
    gets a NEW visit on entry, with no decisions yet)."""
    latest = ctx.latest.get(stage.stage_key)
    return latest if latest is not None and latest.status == "pending" else None


def entry_unmet(ctx: Context, stage: StageInfo) -> list[Unmet]:
    """The target's entry gates that are not met."""
    visit = entry_visit(ctx, stage)
    out = []
    for gate in stage.gates:
        if gate.applies_on == "entry":
            gs = gate_state(ctx, gate, stage.stage_key, visit)
            if not gs.met:
                out.append(_gate_unmet(stage, gs))
    return out


# ------------------------------------------------------------------------------------------------ moves


@dataclass(frozen=True)
class Move:
    """A transition resolved against the current state: who is bypassed, what is unmet, why it cannot run."""

    tdef: TransitionInfo
    source: StageInfo
    target: StageInfo
    bypassed: tuple[StageInfo, ...]
    unmet: tuple[Unmet, ...]
    refusal: str | None = None
    refusal_params: tuple[tuple[str, object], ...] = ()
    span: tuple[StageInfo, ...] = ()  # rework / reopen: the stages redone, from the target through the current one

    @property
    def kind(self) -> str:
        return self.tdef.kind


def plan_move(ctx: Context, tdef: TransitionInfo) -> Move:
    """Resolve ``tdef`` (a transition of the pinned version leaving the current stage) without changing anything."""
    stages = ctx.desc.stages
    index = {s.stage_key: i for i, s in enumerate(stages)}
    source, target = stages[index[tdef.from_key]], stages[index[tdef.to_key]]
    si, ti = index[tdef.from_key], index[tdef.to_key]
    refusal: str | None = None
    refusal_params: tuple[tuple[str, object], ...] = ()
    bypassed: tuple[StageInfo, ...] = ()
    unmet: list[Unmet] = []
    if tdef.kind in FORWARD_KINDS:
        bypassed = tuple(stages[si + 1 : ti])
        if ti <= si or (tdef.kind == "skip" and not bypassed):
            refusal = "transition_not_allowed"
        elif tdef.kind == "skip" and any(not s.is_optional for s in bypassed):
            refusal = "stage_not_optional"
            refusal_params = params(stage=", ".join(s.name for s in bypassed if not s.is_optional))
        elif ctx.current is not None:
            unmet = exit_unmet(ctx, source, ctx.current) + entry_unmet(ctx, target)
    elif ti > si or (tdef.kind == "reopen" and not source.is_terminal):
        refusal = "transition_not_allowed"
    span = tuple(stages[ti : si + 1]) if tdef.kind not in FORWARD_KINDS and refusal is None else ()
    return Move(tdef, source, target, bypassed, tuple(unmet), refusal, refusal_params, span)


def _redone_steps(ctx: Context, move: Move) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(done steps that a ``reopen_steps`` rework would open again, steps that stay not applicable) of the stages the
    move redoes. Tasks only (a project has no steps)."""
    keys = {s.stage_key for s in move.span}
    rows = [row for key, items in ctx.steps.items() if key in keys for row in items]
    return (
        tuple(r["name"] for r in rows if r["state"] == "done"),
        tuple(r["name"] for r in rows if r["state"] == "na"),
    )


def option_for(ctx: Context, move: Move) -> TransitionOption:
    pending = tuple(
        s.stage_key for s in move.bypassed
        if (v := ctx.latest.get(s.stage_key)) is not None and v.status == "pending"
    )
    reopenable, kept_na = _redone_steps(ctx, move) if move.span else ((), ())
    return TransitionOption(
        transition=move.tdef,
        target=move.target,
        kind=move.kind,
        unmet=move.unmet,
        can_override=bool(move.unmet) and move.refusal is None and all(u.overridable for u in move.unmet),
        requires_reason=move.tdef.requires_reason or move.kind == "reopen",
        bypassed=pending,
        refusal=move.refusal,
        reopenable_steps=reopenable,
        kept_not_applicable=kept_na,
    )


def options(ctx: Context) -> tuple[TransitionOption, ...]:
    """The transitions offered now: those leaving the current stage (only reopen once the instance is completed)."""
    if ctx.status not in ("active", "completed") or ctx.current is None:
        return ()
    out = []
    for tdef in ctx.desc.transitions_from(ctx.current.stage_key):
        if ctx.status == "completed" and tdef.kind != "reopen":
            continue
        out.append(option_for(ctx, plan_move(ctx, tdef)))
    return tuple(out)


def available_transitions(conn: sqlite3.Connection, instance_id: int) -> list[TransitionOption]:
    """The transitions of the pinned version that start at the instance's current stage, each with its unmet
    prerequisites. Empty for an instance that is on hold or cancelled (and, once completed, only reopen is offered)."""
    return list(options(load_context(conn, instance_id)))


# ------------------------------------------------------------------------------------------------ time, progress


def _moment(value: datetime | str | None, field: str = "as_of") -> datetime:
    """``as_of`` as an aware UTC datetime (naive values are read as UTC; ``None`` is now)."""
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationError("bad_date", field=field) from exc
    if not isinstance(value, datetime):
        raise ValidationError("bad_date", field=field)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _time_in_stage(visit: Visit | None, as_of: datetime | str | None, instance_status: str) -> TimeInStage | None:
    """Time in the active visit; none for an instance that is not running (a cancelled instance keeps its last visit
    ``active`` as a record, but no clock runs for it)."""
    if instance_status not in ("active", "on_hold") or visit is None or visit.status != "active" or visit.started_at is None:
        return None
    moment = _moment(as_of)
    since = _moment(visit.started_at, "started_at")
    elapsed = max(timedelta(0), moment - since)
    return TimeInStage(
        stage_key=visit.stage_key,
        visit_no=visit.visit_no,
        since=visit.started_at,
        as_of=moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        elapsed=elapsed,
        days=elapsed.days,
    )


def time_in_stage(
    conn: sqlite3.Connection, instance_id: int, as_of: datetime | str | None = None
) -> TimeInStage | None:
    """How long the instance has been in its current visit, or ``None`` when no stage is active.

    A pure read: elapsed time never completes, approves, blocks or moves a stage (nothing in this engine reads the
    clock to decide anything). ``as_of`` is a datetime or ISO text (naive values are UTC; default: now); an
    ``as_of`` before the start gives zero."""
    row = instance_row(conn, instance_id)
    return _time_in_stage(_current_visit(row, load_visits(conn, row["id"])), as_of, row["status"])


def stage_progress_inputs(conn: sqlite3.Connection, instance_id: int) -> list[StageInput]:
    """The visits of the instance as ``progress.StageInput`` items for the stage-based progress metric.

    ``optional`` comes from the pinned version. A visit of a stage the pinned version no longer has (retired by a
    migration) is reported as ``superseded``, so the progress engine leaves it out of the denominator and counts it
    in ``superseded_excluded``; its history stays in the database. A cancelled instance has no stage figure (the
    cache loader of ``work_progress`` says the same): the result is empty."""
    row = instance_row(conn, instance_id)
    if row["status"] == "cancelled":
        return []
    pinned = {
        r["stage_key"]: bool(r["is_optional"])
        for r in conn.execute("SELECT stage_key, is_optional FROM stage_def WHERE version_id = ?", (row["version_id"],))
    }
    return [
        StageInput(
            key=v.stage_key,
            status=v.status if v.stage_key in pinned else "superseded",
            optional=pinned.get(v.stage_key, v.stage_optional),
            visit_no=v.visit_no,
        )
        for v in load_visits(conn, row["id"])
    ]


# ------------------------------------------------------------------------------------------------ summary


def _step_counts(ctx: Context, stage_key: str) -> StepCounts | None:
    if ctx.entity_kind != "task":
        return None
    items = ctx.steps.get(stage_key, [])
    done = sum(1 for s in items if s["state"] == "done")
    na = sum(1 for s in items if s["state"] == "na")
    return StepCounts(total=len(items), done=done, open=len(items) - done - na, not_applicable=na)


def _stage_state(ctx: Context, stage: StageInfo | None, key: str, visits: list[Visit]) -> StageState:
    latest = max(visits, key=lambda v: v.visit_no)
    live = stage is not None
    name = stage.name if stage else latest.stage_name
    return StageState(
        stage_key=key,
        name=name,
        position=stage.position if stage else latest.stage_position,
        optional=stage.is_optional if stage else latest.stage_optional,
        initial=stage.is_initial if stage else False,
        terminal=stage.is_terminal if stage else latest.stage_terminal,
        status=latest.status,
        visit_no=latest.visit_no,
        visits=tuple(sorted(visits, key=lambda v: v.visit_no)),
        return_count=sum(1 for v in visits if v.status == "returned"),
        started_at=latest.started_at,
        completed_at=latest.completed_at,
        planned_start=latest.planned_start,
        planned_due=latest.planned_due,
        current=ctx.current is not None and ctx.current.stage_key == key,
        retired=not live,
        gates=stage_gate_states(ctx, stage, latest) if stage else (),
        deliverables=tuple(ctx.deliverables.get(latest.id, ())),
        steps=_step_counts(ctx, key),
    )


def _blocked_gates(ctx: Context, opts: tuple[TransitionOption, ...]) -> tuple[GateState, ...]:
    """Gates that stop the instance now: the current stage's exit gates and the entry gates of forward targets."""
    blocked: dict[int, GateState] = {}
    if ctx.current is None or ctx.status not in ("active", "on_hold"):
        return ()
    stage = ctx.desc.stage(ctx.current.stage_key)
    if stage is not None:
        for gate in stage.gates:
            if gate.applies_on == "exit":
                gs = gate_state(ctx, gate, stage.stage_key, ctx.current)
                if not gs.met:
                    blocked[gate.id] = gs
    for opt in opts:
        if opt.kind in FORWARD_KINDS:
            visit = entry_visit(ctx, opt.target)
            for gate in opt.target.gates:
                if gate.applies_on == "entry":
                    gs = gate_state(ctx, gate, opt.target.stage_key, visit)
                    if not gs.met:
                        blocked[gate.id] = gs
    return tuple(blocked.values())


def build_summary(ctx: Context, as_of: datetime | str | None = None) -> InstanceSummary:
    """The summary of a loaded context (``instance_summary`` without the load; used by the migration planner)."""
    by_key: dict[str, list[Visit]] = {}
    for v in ctx.visits:
        by_key.setdefault(v.stage_key, []).append(v)
    pinned = {s.stage_key: s for s in ctx.desc.stages}
    stages = tuple(_stage_state(ctx, s, s.stage_key, by_key[s.stage_key]) for s in ctx.desc.stages if s.stage_key in by_key)
    retired = tuple(
        _stage_state(ctx, None, key, visits)
        for key, visits in sorted(by_key.items(), key=lambda kv: kv[1][0].stage_position)
        if key not in pinned
    )
    opts = options(ctx)
    newest = latest_published(ctx.conn, ctx.row["definition_id"])
    current_stage = ctx.desc.stage(ctx.current.stage_key) if ctx.current else None
    return InstanceSummary(
        instance_id=ctx.row["id"],
        uid=ctx.row["uid"],
        entity_kind=ctx.entity_kind,
        entity_id=ctx.entity_id,
        definition_id=ctx.row["definition_id"],
        definition_name=ctx.conn.execute(
            "SELECT name FROM workflow_definition WHERE id = ?", (ctx.row["definition_id"],)
        ).fetchone()[0],
        version_id=ctx.row["version_id"],
        version_no=ctx.row["version_no"],
        newer_version_id=newest.id if newest is not None and newest.id != ctx.row["version_id"] else None,
        status=ctx.status,
        started_at=ctx.row["started_at"],
        ended_at=ctx.row["ended_at"],
        stages=stages,
        retired_stages=retired,
        current_stages=tuple(s for s in stages if s.current),
        completed_keys=tuple(s.stage_key for s in stages if s.status == "completed"),
        optional_keys=tuple(s.stage_key for s in stages if s.optional),
        skipped_keys=tuple(s.stage_key for s in stages if s.status == "skipped"),
        returned_keys=tuple(s.stage_key for s in stages if s.return_count),
        pending_keys=tuple(s.stage_key for s in stages if s.status == "pending"),
        blocked_gates=_blocked_gates(ctx, opts),
        deliverables=tuple(d for s in stages for d in s.deliverables),
        time_in_stage=_time_in_stage(ctx.current, as_of, ctx.status),
        next_transitions=opts,
        terminal_reached=current_stage is not None and current_stage.is_terminal,
    )


def instance_summary(
    conn: sqlite3.Connection, instance_id: int, *, as_of: datetime | str | None = None
) -> InstanceSummary:
    """Everything the lifecycle screen shows about an instance (see ``InstanceSummary``).

    ``terminal_reached`` is true while the instance is at (or completed in) a terminal stage: the UI may then OFFER
    to mark the task/project completed - the engine never changes the execution state or the progress by itself.
    """
    return build_summary(load_context(conn, instance_id), as_of)


def find_instance(conn: sqlite3.Connection, entity_kind: str, entity_id: int) -> int | None:
    """The instance id of a task/project (the schema allows one per entity, whatever its status), or ``None``."""
    if entity_kind not in ("task", "project"):
        raise ValidationError("invalid_value", field="entity_kind")
    if isinstance(entity_id, bool) or not isinstance(entity_id, int):
        raise ValidationError("invalid_value", field="entity_id")
    sql = (
        "SELECT id FROM workflow_instance WHERE task_id = ?"
        if entity_kind == "task"
        else "SELECT id FROM workflow_instance WHERE project_id = ?"
    )
    try:
        row = conn.execute(sql, (entity_id,)).fetchone()
    except OverflowError:
        return None
    return int(row[0]) if row else None
