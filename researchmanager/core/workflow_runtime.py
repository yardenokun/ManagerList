"""Workflow runtime - operations: start an instance, move it, decide gates, track deliverables, hold, complete, cancel.

The generic engine (no experiment- or lifecycle-specific code): an instance is pinned to ONE published version and
walks its stages through the transitions that version defines. Reads live in ``workflow_runtime_read`` (the same
checks decide what the screen shows and what the engine refuses), the preview in ``workflow_runtime_preview``, the
migration of an instance to a newer version in ``workflow_migration``; ``core/workflow.py`` is the facade.

Every mutation: requires a writable session (``MUTATORS`` lists them, tests assert each refuses read-only), runs in
ONE transaction (a failure leaves nothing behind), writes an audit row with ``entity_kind='workflow_instance'`` and
records the accountable actor (``session.actor``, a local label - not authentication) in the append-only history.

Semantics
* Pinning: ``start_instance`` pins the latest PUBLISHED version of the definition. Publishing a newer version never
  touches existing instances; only ``workflow_migration.apply_migration`` re-pins (explicit, previewed, recorded).
* One instance per entity, ever: the schema's unique index covers every status, so a cancelled workflow also
  blocks a new one for the same task/project (``instance_exists``).
* Visits: every stage has visit 1 from the start (initial stage ``active``). ``advance``/``branch``/``skip`` complete
  the current visit, mark the stages they jump over ``skipped`` (a ``skip`` may only bypass optional stages, else
  ``stage_not_optional``; the steps of a skipped optional stage become not applicable), and activate the target.
  ``rework``/``reopen`` mark the current visit ``returned`` and open visit ``n+1`` (pending) for every stage from the
  target through the current one (earlier completed/skipped visits become ``superseded``, never rewritten), then
  activate the target. Gates and deliverables belong to a visit, so approvals are obtained again after a rework.
  Steps of the redone stages are reopened only with ``reopen_steps=True``.
* Prerequisites and overrides: see ``workflow_runtime_read``. A transition with unmet prerequisites raises
  ``PrerequisitesUnmet`` (``.unmet``). Only GATES can be overridden, only when their definition allows it, only with
  a reason; the override is recorded as an append-only ``overridden`` gate decision (actor, time, reason) plus the
  ids in the transition event. Nothing else (fields, steps, deliverables) can be overridden.
* Gate decisions are append-only: a later decision is a NEW row and the LATEST wins, so an approval is never
  silently re-decided - it can be rejected or revoked, visibly, in the history. Repeating the identical latest
  decision (same comment) is a no-op that returns the existing row.
* Reaching the terminal stage changes NOTHING about the task/project (execution state, completion date, progress):
  ``InstanceSummary.terminal_reached`` lets the UI offer it. ``complete_instance`` closes the INSTANCE (status
  ``completed``) once the terminal stage's own prerequisites are met; ``reopen`` brings a completed instance back.
* Task steps and progress: starting an instance, skipping an optional stage, reopening steps and migrating change
  rows of ``step``, and every stage change moves the stage-based progress of a project. The engine therefore asks
  ``work_progress`` (the owner of the caches) to refresh the entity's cache inside the same transaction
  (``refresh_progress``); a figure that really changed gets a ``progress_history`` row noted ``wfrt_steps`` /
  ``wfrt_stage``. The steps the engine creates take dense positions after the live steps (as the steps service
  keeps them), and a step it makes not applicable loses its partial credit (as ``steps.set_step_state`` does).
* Archived items are read-only: an instance of an archived task / project refuses EVERY mutation (``item_archived``;
  restore the item first), exactly like the steps and tasks services. Starting one is refused with ``archived_ref``.
* Every accepted mutation moves ``updated_at`` of the task / project (recently-changed lists and conflict checks read
  it), in the same transaction.
* Text hygiene: reasons, comments and notes are trimmed; a text that is empty to the eye (whitespace, direction
  marks, zero-width characters, a lone combining mark ...) counts as empty, so it can never satisfy a mandatory reason;
  a NUL character is refused (``invalid_value``) because the database's own non-blank checks stop reading at it.
"""

from __future__ import annotations

import contextlib
import functools
import sqlite3
from collections.abc import Callable, Collection, Iterator, Sequence

from researchmanager.core import store, work_progress
from researchmanager.core import workflow_runtime_write as w
from researchmanager.core.workflow_defs_text import is_blank
from researchmanager.core.workflow_defs_model import (
    GateInfo,
    StageInfo,
    VersionInfo,
    describe_version,
    get_definition,
    get_version,
    latest_published,
)
from researchmanager.core.workflow_runtime_model import (
    DECISIONS_BY_GATE_KIND,
    DELIVERABLE_EDITABLE_VISIT_STATUSES,
    DELIVERABLE_STATES,
    EDITABLE_VISIT_STATUSES,
    GATE_DECISIONS,
    MAX_LABEL,
    MAX_NOTE,
    MAX_REASON,
    OPEN_STATUSES,
    PrerequisitesUnmet,
    Unmet,
    entity_of,
    instance_row,
    int_id,
)
from researchmanager.core.workflow_runtime_preview import (
    check_entity_kind,
    clean_start_date,
    plan_materialization,
)
from researchmanager.core.workflow_runtime_read import (
    Context,
    exit_unmet,
    find_instance,
    load_context,
    plan_move,
)
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

MUTATORS: list[str] = []  # names of every public mutating function (tests assert they all refuse read-only)

KIND = "workflow_instance"
_UNSET: object = object()

_ENTITY_SQL = {
    "task": "SELECT id, work_type_id, archived_at, planned_start FROM task WHERE id = ?",
    "project": "SELECT id, work_type_id, archived_at, planned_start FROM project WHERE id = ?",
}

_ARCHIVED_SQL = {
    "task": "SELECT archived_at FROM task WHERE id = ?",
    "project": "SELECT archived_at FROM project WHERE id = ?",
}

_DB_ERRORS = (
    ("workflow_instance.task_id", "instance_exists"),
    ("workflow_instance.project_id", "instance_exists"),
    ("version_not_published", "version_not_published"),
)


# ------------------------------------------------------------------------------------------------ plumbing


@contextlib.contextmanager
def _translate_db_errors() -> Iterator[None]:
    """Turn the trigger/constraint failures a caller can cause into catalog errors.

    The known ones get their own code; any other ``sqlite3.IntegrityError`` is a refusal of the schema's own guards
    that the validation above did not foresee, and still must not reach the UI raw (``invalid_value`` with the
    database's words in ``detail``, which only the technical pane and the log show)."""
    try:
        yield
    except sqlite3.IntegrityError as exc:
        text = str(exc)
        for marker, code in _DB_ERRORS:
            if marker in text:
                raise ValidationError(code, detail=text) from exc
        raise ValidationError("invalid_value", detail=text) from exc
    except OverflowError as exc:
        if "SQLite" not in str(exc):
            raise
        raise ValidationError("entity_not_found", detail=str(exc)) from exc


def mutation(fn: Callable) -> Callable:
    """Decorator for public mutators: refuse read-only sessions first, translate database errors."""

    @functools.wraps(fn)
    def wrapper(session: WorkspaceSession, *args, **kwargs):
        session.require_writable()
        with _translate_db_errors():
            return fn(session, *args, **kwargs)

    MUTATORS.append(fn.__name__)
    return wrapper


def actor_of(session: WorkspaceSession) -> str:
    """The accountable local actor label; the history refuses a blank one."""
    actor = (session.actor or "").strip()
    if not actor:
        raise ValidationError("actor_required")
    return actor


def clean_text(value: object, field: str, max_len: int) -> str | None:
    """A trimmed free text (reason, comment, note, label), or ``None`` when it is empty to the eye.

    Whitespace, direction marks, zero-width characters, fillers and lone combining marks count as empty
    (``workflow_defs_text.is_blank``, the rule the definitions use for names), so such a text can never satisfy a
    mandatory reason. A NUL character is refused: SQLite's ``length()`` stops reading at it, so a text that starts
    with one would slip past the schema's non-blank checks and a later one be cut off by C-string consumers."""
    if value is None:
        return None
    text = str(value)
    if "\x00" in text:
        raise ValidationError("invalid_value", field=field)
    text = text.strip()
    if is_blank(text):
        return None
    if len(text) > max_len:
        raise ValidationError("too_long", field=field, limit=max_len)
    return text


def clean_reason(value: object, field: str = "reason") -> str | None:
    """A reason or comment (at most ``MAX_REASON`` characters; see ``clean_text``)."""
    return clean_text(value, field, MAX_REASON)


def entity_archived(conn: sqlite3.Connection, kind: str, entity_id: int) -> bool:
    """Whether the task / project of an instance is archived (``entity_not_found`` when it does not exist)."""
    row = conn.execute(_ARCHIVED_SQL[kind], (entity_id,)).fetchone()
    if row is None:
        raise ValidationError("entity_not_found", entity=kind, id=entity_id)
    return row[0] is not None


def require_editable(conn: sqlite3.Connection, kind: str, entity_id: int) -> None:
    """Archived items are read-only: refuse (``item_archived``) any change to the workflow of an archived task /
    project until it is restored (the same rule as the steps and tasks services)."""
    if entity_archived(conn, kind, entity_id):
        raise ValidationError("item_archived", entity=kind, id=entity_id)


def status_label(status: str) -> str:
    return t(f"wfrt.instance_status.{status}")


def require_status(ctx: Context, allowed: Sequence[str]) -> None:
    if ctx.status not in allowed:
        raise ValidationError("instance_bad_status", status=status_label(ctx.status))


def refresh_progress(session: WorkspaceSession, entity_kind: str, entity_id: int, *, steps: bool) -> None:
    """Bring the cached progress of the entity (and of its project chain) in step with what the engine just wrote.

    ``steps``: the engine changed task steps (a task's figure is derived from them); a project's stage-based figure is
    derived from its visits, so a project is always refreshed. ``work_progress`` appends history only when the figure
    really changed, so a refresh that changes nothing leaves no trace."""
    if entity_kind == "task":
        if steps:
            work_progress.refresh_tasks(session, [entity_id], note="wfrt_steps")
    else:
        work_progress.refresh_project_chain(session, entity_id, note="wfrt_stage")


def _gate_ids(value: object) -> tuple[int, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Collection):
        raise ValidationError("invalid_value", field="override_gate_ids")
    out: list[int] = []
    for item in value:
        gate_id = int_id(item, "override_gate_ids")
        if gate_id not in out:
            out.append(gate_id)
    return tuple(out)


# ------------------------------------------------------------------------------------------------ start


def _live_entity(conn: sqlite3.Connection, kind: str, entity_id: int) -> sqlite3.Row:
    try:
        row = conn.execute(_ENTITY_SQL[kind], (entity_id,)).fetchone()
    except OverflowError:
        row = None
    if row is None:
        raise ValidationError("entity_not_found", entity=kind, id=entity_id)
    if row["archived_at"] is not None:
        raise ValidationError("archived_ref", entity=kind, id=entity_id)
    return row


def _resolve_version(
    conn: sqlite3.Connection, entity: sqlite3.Row, version_id: object, definition_id: object
) -> VersionInfo:
    """The version to pin: an explicit published one, else the latest published of the definition (explicit, or the
    work type's default workflow)."""
    if version_id is not None:
        version = get_version(conn, int_id(version_id, "version_id"))
        if definition_id is not None and definition_id != version.definition_id:
            raise ValidationError("invalid_value", field="definition_id")
        definition = get_definition(conn, version.definition_id)
        if version.status != "published":
            raise ValidationError("version_not_published", id=version.id)
    else:
        if definition_id is None and entity["work_type_id"] is not None:
            row = conn.execute(
                "SELECT default_workflow_id FROM work_type WHERE id = ?", (entity["work_type_id"],)
            ).fetchone()
            definition_id = row["default_workflow_id"] if row else None
        if definition_id is None:
            raise ValidationError("workflow_not_specified")
        definition = get_definition(conn, int_id(definition_id, "definition_id"))
        version = latest_published(conn, definition.id)
        if version is None:
            raise ValidationError("version_not_published", id=definition.id)
    if definition.archived:
        raise ValidationError("definition_archived", id=definition.id)
    return version


@mutation
def start_instance(
    session: WorkspaceSession,
    entity_kind: str,
    entity_id: int,
    version_id: int | None = None,
    *,
    definition_id: int | None = None,
    reason: str | None = None,
    start_date: str | None = None,
    weekend_days: Collection[int] | None = None,
) -> int:
    """Start a workflow instance for a task or project and return its id.

    Pins the LATEST PUBLISHED version of ``definition_id`` (or of the entity's work type default workflow), or
    ``version_id`` when given (it must be published). Refuses an entity that already has an instance (any status), an
    archived entity or definition, and a version that cannot be started. In ONE transaction: the instance, a visit
    for every stage (initial ``active``, the rest ``pending``), deliverable instances, the step templates as task
    steps (tasks only; see ``workflow_runtime_preview``) and the ``start`` event, audited.

    ``start_date`` (default: the entity's planned start) only proposes the planned dates of the stages; without one
    no date is invented. ``weekend_days`` (Monday=0) lets the workdays basis produce dates. Folder generation is a
    later phase (``workflow_runtime_preview.folder_plan``).
    """
    kind = check_entity_kind(entity_kind)
    entity_id = int_id(entity_id, "entity_id")
    actor = actor_of(session)
    note = clean_reason(reason)
    explicit_start = clean_start_date(start_date)
    conn = session.conn
    with tx(conn):
        entity = _live_entity(conn, kind, entity_id)
        if find_instance(conn, kind, entity_id) is not None:
            raise ValidationError("instance_exists", entity=kind, id=entity_id)
        version = _resolve_version(conn, entity, version_id, definition_id)
        desc = describe_version(conn, version.id)
        plan = plan_materialization(desc, explicit_start or entity["planned_start"], weekend_days, steps=kind == "task")
        if plan.blocking or plan.initial is None:
            code = plan.blocking[0].code if plan.blocking else "no_initial_stage"
            raise ValidationError(
                "step_weights_unrepresentable" if code == "step_weights_unrepresentable" else "workflow_invalid",
                detail=code,
            )
        stamp = store.now()
        instance_id = w.insert_instance(conn, kind, entity_id, version.id, stamp)
        session.record(
            KIND, instance_id, "instance_started",
            {"status": (None, "active"), "version": (None, version.version_no), "stage": (None, plan.initial.stage_key)},
            note,
        )
        for sp in plan.stages:
            visit_id = w.insert_visit(
                conn, instance_id, sp.stage, 1, sp.status, stamp, planned_start=sp.planned_start,
                planned_due=sp.planned_due,
            )
            w.insert_deliverables(conn, visit_id, sp.stage, stamp)
        created: list[str] = []
        if kind == "task":
            created = _insert_steps(conn, entity_id, plan.stages, stamp)
            if created:
                session.record(
                    "task", entity_id, "instance_steps_created", {"steps": (0, len(created)), "step": (None, created)}, note
                )
        w.insert_event(conn, instance_id, "start", stamp, actor, to_key=plan.initial.stage_key, reason=note)
        w.touch_entity(conn, kind, entity_id, stamp)
        refresh_progress(session, kind, entity_id, steps=bool(created))
    return instance_id


def _insert_steps(conn: sqlite3.Connection, task_id: int, plans: Sequence, stamp: str) -> list[str]:
    """Turn every stage's step templates into open task steps (after the task's live ones). Returns their names."""
    position = w.next_step_position(conn, task_id)
    names: list[str] = []
    for sp in plans:
        for template, weight in sp.steps:
            w.insert_step(conn, task_id, sp.stage.stage_key, template.name, template.description, weight, position, stamp)
            position += 1
            names.append(template.name)
    return names


# ------------------------------------------------------------------------------------------------ overrides


def _gate_by_id(ctx: Context, gate_id: int) -> tuple[StageInfo, GateInfo]:
    for stage in ctx.desc.stages:
        for gate in stage.gates:
            if gate.id == gate_id:
                return stage, gate
    raise ValidationError("entity_not_found", entity="gate_def", id=gate_id)


def resolve_overrides(
    ctx: Context, unmet: Sequence[Unmet], gate_ids: tuple[int, ...], override_reason: str | None
) -> tuple[list[Unmet], list[Unmet]]:
    """Split ``unmet`` into (overridden, remaining) for the requested gate ids.

    Raises ``entity_not_found`` for an id that is no gate of the pinned version, ``gate_not_overridable`` for a gate
    that is not blocking now or whose definition does not allow an override, and ``override_reason_required``
    when no reason was given. An override reason without gate ids is ignored (nothing is overridden)."""
    if not gate_ids:
        return [], list(unmet)
    blocking = {u.ref: u for u in unmet if u.kind == "gate"}
    for gate_id in gate_ids:
        _stage, gate = _gate_by_id(ctx, gate_id)
        found = blocking.get(gate_id)
        if found is None or not found.overridable:
            raise ValidationError("gate_not_overridable", gate=gate.name)
    if not override_reason:
        raise ValidationError("override_reason_required")
    overridden = [blocking[g] for g in gate_ids]
    return overridden, [u for u in unmet if u not in overridden]


def _write_overrides(
    ctx: Context, overridden: Sequence[Unmet], visits: dict[str, int], stamp: str, actor: str, reason: str | None
) -> dict[str, object] | None:
    """Append an ``overridden`` decision per gate (to the visit of the gate's stage) and describe them for the event."""
    if not overridden:
        return None
    described = []
    for item in overridden:
        _stage, gate = _gate_by_id(ctx, item.ref)
        w.insert_decision(ctx.conn, visits[item.stage_key], gate.id, "overridden", stamp, actor, override_reason=reason)
        described.append({"gate_id": gate.id, "gate": gate.name, "stage": item.stage_key, "kind": gate.kind})
    return {"gates": described, "reason": reason}


# ------------------------------------------------------------------------------------------------ transitions


def _apply_forward(ctx: Context, move, stamp: str, task_id: int | None) -> tuple[int, dict[str, list[str]]]:
    """Complete the current visit, skip what is jumped over, activate the target. Returns (target visit, the names of
    the steps that became not applicable)."""
    conn, cur = ctx.conn, ctx.current
    w.set_visit_status(conn, cur.id, "completed", stamp, completed_at=stamp)
    na_steps: list[str] = []
    for stage in move.bypassed:
        latest = ctx.latest.get(stage.stage_key)
        if latest is not None and latest.status == "pending":
            w.set_visit_status(conn, latest.id, "skipped", stamp)
            if stage.is_optional and task_id is not None:
                na_steps += w.mark_steps_not_applicable(conn, task_id, stage.stage_key, stamp)
    return w.enter_stage(conn, ctx.row["id"], move.target, stamp), {"steps_na": na_steps}


def _apply_backward(
    ctx: Context, move, stamp: str, task_id: int | None, steps_too: bool
) -> tuple[int, dict[str, list[str]]]:
    """Return the current visit, open the next visit of every stage from the target through the current one, and
    activate the target. Earlier completed/skipped visits become ``superseded``; nothing is rewritten."""
    conn, cur = ctx.conn, ctx.current
    w.set_visit_status(conn, cur.id, "returned", stamp)
    for stage in move.span:
        latest = ctx.latest.get(stage.stage_key)
        if latest is None or latest.status == "pending":
            continue
        if latest.id != cur.id and latest.status in ("completed", "skipped"):
            w.set_visit_status(conn, latest.id, "superseded", stamp)
        w.new_pending_visit(conn, ctx.row["id"], stage, latest, stamp)
    reopened: list[str] = []
    if steps_too and task_id is not None:
        reopened = w.reopen_steps(conn, task_id, [s.stage_key for s in move.span], stamp)
    return w.enter_stage(conn, ctx.row["id"], move.target, stamp), {"steps_reopened": reopened}


def _check_move_allowed(ctx: Context, transition_def_id: int):
    tdef = next((tr for tr in ctx.desc.transitions if tr.id == transition_def_id), None)
    if tdef is None or ctx.current is None or tdef.from_key != ctx.current.stage_key:
        raise ValidationError("transition_not_allowed", id=transition_def_id)
    require_status(ctx, ("active", "completed") if tdef.kind == "reopen" else ("active",))
    if ctx.status == "completed" and tdef.kind != "reopen":
        raise ValidationError("instance_bad_status", status=status_label(ctx.status))
    return tdef


@mutation
def transition(
    session: WorkspaceSession,
    instance_id: int,
    transition_def_id: int,
    *,
    reason: str | None = None,
    override_reason: str | None = None,
    override_gate_ids: Sequence[int] = (),
    reopen_steps: bool = False,
) -> int:
    """Take a transition of the pinned version from the current stage. Returns the ``transition_event`` id.

    Refuses with ``transition_not_allowed`` (not a transition of the pinned version, or not leaving the current
    stage), ``instance_bad_status`` (the instance is on hold, cancelled, or completed - then only reopen),
    ``stage_not_optional`` (a skip over a required stage), ``reason_required`` (the definition demands a reason;
    reopen always does) and ``PrerequisitesUnmet`` (its ``.unmet`` lists every missing prerequisite). Gates listed in
    ``override_gate_ids`` are overridden only if their definition allows it (``gate_not_overridable`` otherwise) and
    ``override_reason`` is given (``override_reason_required``); the rest must be met. ``reopen_steps`` reopens the
    done steps of the stages a rework/reopen redoes (tasks). All or nothing, audited.
    """
    actor = actor_of(session)
    why = clean_reason(reason)
    over_why = clean_reason(override_reason, "override_reason")
    gate_ids = _gate_ids(override_gate_ids)
    conn = session.conn
    with tx(conn):
        ctx = load_context(conn, int_id(instance_id, "instance_id"))
        require_editable(conn, ctx.entity_kind, ctx.entity_id)
        tdef = _check_move_allowed(ctx, int_id(transition_def_id, "transition_def_id"))
        move = plan_move(ctx, tdef)
        if move.refusal:
            raise ValidationError(move.refusal, **dict(move.refusal_params))
        if (tdef.requires_reason or tdef.kind == "reopen") and not why:
            raise ValidationError("reason_required")
        overridden, remaining = resolve_overrides(ctx, move.unmet, gate_ids, over_why)
        if remaining:
            raise PrerequisitesUnmet(remaining)
        stamp = store.now()
        task_id = ctx.entity_id if ctx.entity_kind == "task" else None
        source_visit = ctx.current.id
        if tdef.kind in ("advance", "skip", "branch"):
            target_visit, effects = _apply_forward(ctx, move, stamp, task_id)
        else:
            target_visit, effects = _apply_backward(ctx, move, stamp, task_id, bool(reopen_steps))
            if ctx.status == "completed":
                w.touch_instance(conn, ctx.row["id"], stamp, status="active", reopened=True)
        overrides = _write_overrides(
            ctx, overridden, {move.source.stage_key: source_visit, move.target.stage_key: target_visit}, stamp,
            actor, over_why,
        )
        w.touch_instance(conn, ctx.row["id"], stamp)
        event_id = w.insert_event(
            conn, ctx.row["id"], tdef.kind, stamp, actor, from_key=move.source.stage_key,
            to_key=move.target.stage_key, reason=why, overrides=overrides,
        )
        # the kind is stored as its Hebrew name (the History tab shows audit values as stored) and the overridden gates
        # by name: neither a machine word nor a row id means anything to the person reading the history
        changes: dict[str, tuple[object, object]] = {
            "stage": (move.source.stage_key, move.target.stage_key),
            "transition_kind": (None, t(f"wfrt.event_kind.{tdef.kind}")),
        }
        if overrides:
            changes["overridden_gates"] = (None, [g["gate"] for g in overrides["gates"]])  # type: ignore[index]
        session.record(KIND, ctx.row["id"], "instance_transition", changes, why)
        _record_step_effects(session, ctx, effects, why)
        refresh_progress(session, ctx.entity_kind, ctx.entity_id, steps=any(effects.values()))
    return event_id


def _record_step_effects(
    session: WorkspaceSession, ctx: Context, effects: dict[str, list[str]], reason: str | None
) -> None:
    """One audit row on the task per kind of step change a transition caused; it names the steps."""
    if ctx.entity_kind != "task":
        return
    for key, operation in (("steps_na", "instance_steps_na"), ("steps_reopened", "instance_steps_reopened")):
        if effects.get(key):
            names = effects[key]
            session.record("task", ctx.entity_id, operation, {"steps": (None, len(names)), "step": (None, names)}, reason)


@mutation
def complete_instance(
    session: WorkspaceSession,
    instance_id: int,
    *,
    reason: str | None = None,
    override_reason: str | None = None,
    override_gate_ids: Sequence[int] = (),
) -> int:
    """Close the instance (status ``completed``) from its terminal stage. Returns the ``complete`` event id.

    The terminal stage's own exit prerequisites (fields, steps, exit gates, required deliverables) must be met or
    overridden exactly as for a transition. Refuses with ``instance_bad_status`` unless the instance is active and
    ``transition_not_allowed`` unless its current stage is terminal. Does NOT change the task/project (state,
    completion date, progress). ``reopen`` brings a completed instance back.
    """
    actor = actor_of(session)
    why = clean_reason(reason)
    over_why = clean_reason(override_reason, "override_reason")
    gate_ids = _gate_ids(override_gate_ids)
    conn = session.conn
    with tx(conn):
        ctx = load_context(conn, int_id(instance_id, "instance_id"))
        require_editable(conn, ctx.entity_kind, ctx.entity_id)
        require_status(ctx, ("active",))
        stage = ctx.desc.stage(ctx.current.stage_key) if ctx.current else None
        if stage is None or not stage.is_terminal:
            raise ValidationError("transition_not_allowed", id=ctx.row["id"])
        overridden, remaining = resolve_overrides(ctx, exit_unmet(ctx, stage, ctx.current), gate_ids, over_why)
        if remaining:
            raise PrerequisitesUnmet(remaining)
        stamp = store.now()
        w.set_visit_status(conn, ctx.current.id, "completed", stamp, completed_at=stamp)
        overrides = _write_overrides(ctx, overridden, {stage.stage_key: ctx.current.id}, stamp, actor, over_why)
        w.touch_instance(conn, ctx.row["id"], stamp, status="completed", ended=stamp)
        event_id = w.insert_event(
            conn, ctx.row["id"], "complete", stamp, actor, from_key=stage.stage_key, reason=why, overrides=overrides
        )
        session.record(KIND, ctx.row["id"], "instance_completed", {"status": ("active", "completed")}, why)
        refresh_progress(session, ctx.entity_kind, ctx.entity_id, steps=False)
    return event_id


# ------------------------------------------------------------------------------------------------ status


def _change_status(
    session: WorkspaceSession, instance_id: int, allowed: Sequence[str], new_status: str, event: str,
    operation: str, reason: object,
) -> int:
    """Hold / resume / cancel: the INSTANCE status only. Stage visits, gates and deliverables are not touched."""
    actor = actor_of(session)
    why = clean_reason(reason)
    conn = session.conn
    with tx(conn):
        ctx = load_context(conn, int_id(instance_id, "instance_id"))
        require_editable(conn, ctx.entity_kind, ctx.entity_id)
        require_status(ctx, allowed)
        stamp = store.now()
        w.touch_instance(
            conn, ctx.row["id"], stamp, status=new_status, ended=stamp if new_status == "cancelled" else None
        )
        key = ctx.current.stage_key if ctx.current else None
        event_id = w.insert_event(conn, ctx.row["id"], event, stamp, actor, from_key=key, reason=why)
        session.record(KIND, ctx.row["id"], operation, {"status": (ctx.status, new_status)}, why)
        if new_status == "cancelled":  # a cancelled instance no longer feeds the stage-based progress
            refresh_progress(session, ctx.entity_kind, ctx.entity_id, steps=False)
    return event_id


@mutation
def hold_instance(session: WorkspaceSession, instance_id: int, *, reason: str | None = None) -> int:
    """Put an active instance on hold (instance status only; no stage changes). Returns the ``hold`` event id."""
    return _change_status(session, instance_id, ("active",), "on_hold", "hold", "instance_held", reason)


@mutation
def resume_instance(session: WorkspaceSession, instance_id: int, *, reason: str | None = None) -> int:
    """Resume an instance on hold. Returns the ``resume`` event id."""
    return _change_status(session, instance_id, ("on_hold",), "active", "resume", "instance_resumed", reason)


@mutation
def cancel_instance(session: WorkspaceSession, instance_id: int, *, reason: str | None = None) -> int:
    """Cancel an active or held instance (final: the schema allows one instance per entity, so it cannot be
    restarted). Its history stays. Returns the ``cancel`` event id."""
    return _change_status(
        session, instance_id, ("active", "on_hold"), "cancelled", "cancel", "instance_cancelled", reason
    )


# ------------------------------------------------------------------------------------------------ gates


@mutation
def decide_gate(
    session: WorkspaceSession,
    instance_id: int,
    gate_def_id: int,
    decision: str,
    *,
    comment: str | None = None,
    reason: str | None = None,
) -> int:
    """Record a decision on a gate of the pinned version for its stage's current visit. Returns the decision id.

    ``decision``: ``approved`` or ``satisfied`` (approving), ``rejected`` or ``revoked`` (not approving),
    ``overridden`` (met without approval: only for a gate whose definition allows it, and ``reason`` is then the
    mandatory override reason). A ``deliverable`` gate is derived from the deliverables, so only ``overridden`` and
    ``revoked`` can be decided on it (``gate_decision_invalid`` otherwise). The row is APPENDED with actor and
    time; the latest decision of a gate wins, so an approval is never silently replaced - it stays in the history.
    Repeating the identical latest decision is a no-op returning the existing row. The visit must still be
    ``pending`` or ``active`` (``stage_not_open``) and the instance active or on hold.
    """
    actor = actor_of(session)
    note = clean_reason(comment, "comment")
    why = clean_reason(reason)
    if decision not in GATE_DECISIONS:
        raise ValidationError("invalid_value", field="decision")
    conn = session.conn
    with tx(conn):
        ctx = load_context(conn, int_id(instance_id, "instance_id"))
        require_editable(conn, ctx.entity_kind, ctx.entity_id)
        require_status(ctx, OPEN_STATUSES)
        stage, gate = _gate_by_id(ctx, int_id(gate_def_id, "gate_def_id"))
        if decision not in DECISIONS_BY_GATE_KIND[gate.kind]:
            raise ValidationError("gate_decision_invalid", gate=gate.name)
        visit = ctx.latest.get(stage.stage_key)
        if visit is None or visit.status not in EDITABLE_VISIT_STATUSES:
            raise ValidationError("stage_not_open", stage=stage.name)
        if decision == "overridden":
            if not gate.allow_override:
                raise ValidationError("gate_not_overridable", gate=gate.name)
            if not why:
                raise ValidationError("override_reason_required")
        override_reason = why if decision == "overridden" else None
        earlier = ctx.decisions.get((visit.id, gate.lineage), [])
        last = earlier[-1] if earlier else None
        if (
            last is not None
            and last["decision"] == decision
            and last["comment"] == note
            and last["override_reason"] == override_reason
        ):
            return int(last["id"])
        stamp = store.now()
        decision_id = w.insert_decision(
            conn, visit.id, gate.id, decision, stamp, actor, comment=note, override_reason=override_reason
        )
        w.touch_instance(conn, ctx.row["id"], stamp)
        session.record(
            KIND, ctx.row["id"], "instance_gate_decided",
            {"gate": (None, gate.name), "stage": (None, stage.stage_key),
             "decision": (last["decision"] if last else None, decision)},
            why,
        )
    return decision_id


# ------------------------------------------------------------------------------------------------ deliverables

_DELIVERABLE_SQL = (
    "SELECT di.*, dd.name AS def_name, si.instance_id, si.status AS visit_status, si.stage_key "
    "FROM deliverable_instance di JOIN deliverable_def dd ON dd.id = di.deliverable_def_id "
    "JOIN stage_instance si ON si.id = di.stage_instance_id WHERE di.id = ?"
)

_UPDATE_DELIVERABLE = (
    "UPDATE deliverable_instance SET status = ?, version_label = ?, owner_person_id = ?, due_date = ?, notes = ?, "
    "updated_at = ? WHERE id = ?"
)


def _owner(conn: sqlite3.Connection, person_id: object, current: int | None = None) -> int | None:
    """The person to store as an owner: an existing one, and an active one unless it is the CURRENT owner (keeping
    the person that is already there is always allowed, as everywhere else: an edit form sends the whole row back)."""
    if person_id is None:
        return None
    wanted = int_id(person_id, "owner_person_id")
    person = conn.execute("SELECT id, archived_at FROM person WHERE id = ?", (wanted,)).fetchone()
    if person is None:
        raise ValidationError("entity_not_found", entity="person", id=person_id)
    if person["archived_at"] is not None and wanted != current:
        raise ValidationError("archived_ref", entity="person", id=person_id)
    return int(person["id"])


@mutation
def set_deliverable_state(
    session: WorkspaceSession,
    deliverable_instance_id: int,
    state: str,
    *,
    note: object = _UNSET,
    version_label: object = _UNSET,
    owner_person_id: object = _UNSET,
    due_date: object = _UNSET,
) -> dict[str, tuple[object, object]]:
    """Set the state (``missing`` / ``draft`` / ``submitted`` / ``accepted`` / ``na``) of a deliverable instance and,
    optionally, its note, version label, owner and due date (an omitted keyword is left alone; ``None`` clears).

    Returns ``{field: (old, new)}`` of what changed (empty and nothing written when nothing differs). The
    instance must be active or on hold and the deliverable's visit ``pending``, ``active`` or ``completed``. The
    change - who and when - is in the audit log and shown by ``list_events``. Required deliverables are checked at
    transition time (``submitted``/``accepted``/``na`` count as delivered; ``accepted``/``na`` satisfy a
    deliverable gate), so this call never moves a stage.
    """
    actor_of(session)
    if state not in DELIVERABLE_STATES:
        raise ValidationError("invalid_value", field="state")
    conn = session.conn
    with tx(conn):
        row = _fetch_deliverable(conn, int_id(deliverable_instance_id, "deliverable_instance_id"))
        owner_row = instance_row(conn, row["instance_id"])
        require_editable(conn, *entity_of(owner_row))
        if owner_row["status"] not in OPEN_STATUSES:
            raise ValidationError("instance_bad_status", status=status_label(owner_row["status"]))
        if row["visit_status"] not in DELIVERABLE_EDITABLE_VISIT_STATUSES:
            raise ValidationError("stage_not_open", stage=row["stage_key"])
        new = {
            "status": state,
            "version_label": row["version_label"] if version_label is _UNSET
            else clean_text(version_label, "version_label", MAX_LABEL),
            "owner_person_id": row["owner_person_id"] if owner_person_id is _UNSET
            else _owner(conn, owner_person_id, row["owner_person_id"]),
            "due_date": row["due_date"] if due_date is _UNSET else store.check_date(due_date, field="due_date"),
            "notes": row["notes"] if note is _UNSET else clean_text(note, "note", MAX_NOTE),
        }
        diff = {k: (row[k], v) for k, v in new.items() if row[k] != v}
        if not diff:
            return {}
        stamp = store.now()
        conn.execute(
            _UPDATE_DELIVERABLE,
            (new["status"], new["version_label"], new["owner_person_id"], new["due_date"], new["notes"], stamp, row["id"]),
        )
        w.touch_instance(conn, row["instance_id"], stamp)
        session.record(
            KIND, row["instance_id"], "instance_deliverable_updated",
            {"deliverable_instance_id": (row["id"], row["id"]), "deliverable": (row["def_name"], row["def_name"]),
             "stage": (row["stage_key"], row["stage_key"]), **diff},
        )
    return diff


def _fetch_deliverable(conn: sqlite3.Connection, deliverable_instance_id: int) -> sqlite3.Row:
    try:
        row = conn.execute(_DELIVERABLE_SQL, (deliverable_instance_id,)).fetchone()
    except OverflowError:
        row = None
    if row is None:
        raise ValidationError("entity_not_found", entity="deliverable_instance", id=deliverable_instance_id)
    return row


# ------------------------------------------------------------------------------------------------ stage details

_VISIT_SQL = (
    "SELECT si.*, sd.name AS stage_name FROM stage_instance si JOIN stage_def sd ON sd.id = si.stage_def_id "
    "WHERE si.id = ?"
)


def _fetch_visit(conn: sqlite3.Connection, visit_id: int) -> sqlite3.Row:
    try:
        row = conn.execute(_VISIT_SQL, (visit_id,)).fetchone()
    except OverflowError:
        row = None
    if row is None:
        raise ValidationError("entity_not_found", entity="stage_instance", id=visit_id)
    return row


@mutation
def set_stage_details(
    session: WorkspaceSession,
    stage_instance_id: int,
    *,
    owner_person_id: object = _UNSET,
    notes: object = _UNSET,
    planned_start: object = _UNSET,
    planned_due: object = _UNSET,
) -> dict[str, tuple[object, object]]:
    """Set the owner, notes and planned dates of a stage visit (an omitted keyword is left alone; ``None`` clears).

    Only what a person decides is editable. The ACTUAL dates (when the visit started and completed) are facts the
    transitions record and the history is built on; they are never typed in. The instance must be active or on hold
    and the visit ``pending`` or ``active`` (``stage_not_open`` otherwise); the planned due date may not precede the
    planned start (``stage_dates_order``); an owner must be an active person unless it is the one already there.
    Returns ``{field: (old, new)}`` of what changed (empty and nothing written when nothing differs); audited as
    ``instance_stage_updated`` and shown by ``list_events``.
    """
    actor_of(session)
    conn = session.conn
    with tx(conn):
        row = _fetch_visit(conn, int_id(stage_instance_id, "stage_instance_id"))
        inst = instance_row(conn, row["instance_id"])
        require_editable(conn, *entity_of(inst))
        if inst["status"] not in OPEN_STATUSES:
            raise ValidationError("instance_bad_status", status=status_label(inst["status"]))
        if row["status"] not in EDITABLE_VISIT_STATUSES:
            raise ValidationError("stage_not_open", stage=row["stage_name"])
        new = {
            "owner_person_id": row["owner_person_id"] if owner_person_id is _UNSET
            else _owner(conn, owner_person_id, row["owner_person_id"]),
            "notes": row["notes"] if notes is _UNSET else clean_text(notes, "notes", MAX_NOTE),
            "planned_start": row["planned_start"] if planned_start is _UNSET
            else store.check_date(planned_start, field="planned_start"),
            "planned_due": row["planned_due"] if planned_due is _UNSET
            else store.check_date(planned_due, field="planned_due"),
        }
        if new["planned_start"] and new["planned_due"] and new["planned_due"] < new["planned_start"]:
            raise ValidationError("stage_dates_order")
        diff = {k: (row[k], v) for k, v in new.items() if row[k] != v}
        if not diff:
            return {}
        stamp = store.now()
        w.update_visit_details(conn, row["id"], {k: v[1] for k, v in diff.items()}, stamp)
        w.touch_instance(conn, inst["id"], stamp)
        session.record(KIND, inst["id"], "instance_stage_updated", {"stage": (row["stage_key"], row["stage_key"]), **diff})
    return diff
