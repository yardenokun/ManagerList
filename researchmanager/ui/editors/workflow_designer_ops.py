"""Compound draft operations of the workflow designer (Qt-free; they only call the definition services).

The service layer edits one row at a time. Three things the designer offers need several calls that must succeed or
fail together, so they live here and run inside ONE transaction (a failure midway leaves the draft untouched):

* ``duplicate_stage``   a copy of a stage (details, steps, gates, deliverables, required fields) right after it.
                        Transitions are not copied: a copy that silently joined the flow would change the process.
* ``restore_stage``     brings back a stage that an earlier version had and the draft dropped, with the SAME
                        ``stage_key`` (so history and migration still recognise it), its content and the
                        transitions whose other end still exists.  The re-created gates / deliverables / steps are
                        new items (the service cannot re-use the old lineage), so the comparison reports them as
                        replaced, which is true.
* ``linked_work_types`` / ``field_options``  the custom fields a stage may require: the fields of the work types
                        whose default workflow is this definition.

Mutations take a ``WorkspaceSession`` and refuse read-only sessions (``require_writable``); reads take a connection.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from researchmanager.core import workflow_defs as wd
from researchmanager.core import worktypes
from researchmanager.core.workflow_defs_model import StageInfo, VersionDescription, describe_version, get_version
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.ui.editors.workflow_designer_text import unique_stage_name


def _stage_values(stage: StageInfo) -> dict[str, object]:
    """The attributes ``add_stage`` takes, copied from a stage (never the key, the position or the initial flag)."""
    return {
        "description": stage.description,
        "is_optional": stage.is_optional,
        "is_terminal": stage.is_terminal,
        "duration_days": stage.duration_days,
        "duration_basis": stage.duration_basis,
        "owner_label": stage.owner_label,
        "reviewer_label": stage.reviewer_label,
        "entry_criteria": stage.entry_criteria,
        "exit_criteria": stage.exit_criteria,
        "require_steps_done": stage.require_steps_done,
        "color": stage.color,
    }


def _copy_children(session: WorkspaceSession, source: StageInfo, stage_id: int) -> None:
    """Steps, deliverables and gates of ``source`` onto ``stage_id`` (required fields are the caller's business)."""
    for step in source.step_templates:
        wd.add_step_template(session, stage_id, step.name, description=step.description, weight=step.weight)
    for deliverable in source.deliverables:
        wd.add_deliverable(
            session, stage_id, deliverable.name, description=deliverable.description, required=deliverable.required
        )
    for gate in source.gates:
        wd.add_gate(
            session,
            stage_id,
            gate.name,
            kind=gate.kind,
            applies_on=gate.applies_on,
            description=gate.description,
            allow_override=gate.allow_override,
            approver_label=gate.approver_label,
        )


def _live_field_ids(source: StageInfo) -> list[int]:
    """The required fields of ``source`` that can still be required (neither the field nor its type archived)."""
    return [f.field_id for f in source.required_fields if not f.unavailable]


def duplicate_stage(session: WorkspaceSession, stage_id: int) -> int:
    """Copy a draft stage right after the original; returns the id of the copy.

    The copy gets a generated ``stage_key``, the name "<name> (copy)" (first free among the stages of the draft) and
    is never the initial stage. Raises ``entity_not_found`` / ``wf_version_not_draft`` like the services.
    """
    session.require_writable()
    conn = session.conn
    row = conn.execute("SELECT version_id FROM stage_def WHERE id = ?", (stage_id,)).fetchone()
    if row is None:
        raise ValidationError("entity_not_found", entity="stage_def", id=stage_id)
    desc = describe_version(conn, row["version_id"])
    source = desc.stage_by_id(stage_id)
    assert source is not None
    name = unique_stage_name((s.name for s in desc.stages), source.name)
    with tx(conn):
        new_id = wd.add_stage(
            session, desc.version.id, name, position=source.position + 1, is_initial=False, **_stage_values(source)
        )
        _copy_children(session, source, new_id)
        fields = _live_field_ids(source)
        if fields:
            wd.set_required_fields(session, new_id, fields)
    return new_id


def base_version_id(conn: sqlite3.Connection, version_id: int) -> int | None:
    """The version a draft was cloned from; for a draft without one, the newest non-draft version (else None)."""
    version = get_version(conn, version_id)
    if version.based_on_version_id is not None:
        return version.based_on_version_id
    row = conn.execute(
        "SELECT id FROM workflow_version WHERE definition_id = ? AND status IN ('published', 'retired') "
        "ORDER BY version_no DESC LIMIT 1",
        (version.definition_id,),
    ).fetchone()
    return None if row is None else int(row["id"])


def removed_stages(conn: sqlite3.Connection, version_id: int) -> list[StageInfo]:
    """Stages the base version has and the draft ``version_id`` does not (by ``stage_key``), in base order."""
    if get_version(conn, version_id).status != "draft":
        return []
    base = base_version_id(conn, version_id)
    if base is None:
        return []
    have = {s.stage_key for s in describe_version(conn, version_id).stages}
    return [s for s in describe_version(conn, base).stages if s.stage_key not in have]


def _restore_position(base: VersionDescription, draft: VersionDescription, stage_key: str) -> int:
    """Where a restored stage goes: right after the nearest earlier stage of the base that the draft still has."""
    keys = base.stage_keys()
    for earlier in reversed(keys[: keys.index(stage_key)]):
        survivor = draft.stage(earlier)
        if survivor is not None:
            return survivor.position + 1
    return 1


def _restore_transitions(
    session: WorkspaceSession, base: VersionDescription, draft_id: int, stage_key: str, new_id: int
) -> None:
    """Transitions of the base that touch the restored stage and whose other end exists in the draft."""
    draft = describe_version(session.conn, draft_id)
    for tr in base.transitions:
        if stage_key not in (tr.from_key, tr.to_key):
            continue
        source, target = draft.stage(tr.from_key), draft.stage(tr.to_key)
        if source is None or target is None:
            continue
        exists = any(
            d.to_key == tr.to_key and d.kind == tr.kind for d in draft.transitions_from(tr.from_key)
        )
        if not exists:
            wd.add_transition(
                session, source.id, target.id, tr.kind, label=tr.label, requires_reason=tr.requires_reason
            )


def restore_stage(session: WorkspaceSession, version_id: int, stage_key: str) -> int:
    """Re-create the removed stage ``stage_key`` in the draft ``version_id``; returns the new stage id.

    Raises ``entity_not_found`` when the base version has no such stage (or the draft already has it).
    """
    session.require_writable()
    conn = session.conn
    base_id = base_version_id(conn, version_id)
    if base_id is None:
        raise ValidationError("entity_not_found", entity="stage_def", id=0)
    base = describe_version(conn, base_id)
    source = base.stage(stage_key)
    draft = describe_version(conn, version_id)
    if source is None or draft.stage(stage_key) is not None:
        raise ValidationError("entity_not_found", entity="stage_def", id=0)
    position = _restore_position(base, draft, stage_key)
    needs_initial = source.is_initial and not any(s.is_initial for s in draft.stages)
    with tx(conn):
        new_id = wd.add_stage(
            session, version_id, source.name, stage_key=stage_key, position=position, is_initial=needs_initial,
            **_stage_values(source),
        )
        _copy_children(session, source, new_id)
        fields = _live_field_ids(source)
        if fields:
            wd.set_required_fields(session, new_id, fields)
        _restore_transitions(session, base, version_id, stage_key, new_id)
    return new_id


# -------------------------------------------------------------------------------------------------- fields


@dataclass(frozen=True)
class FieldOption:
    """A custom field a stage may require. ``linked`` is False for a requirement the stage already holds on a field
    of a work type that is not (or no longer) linked to the definition, or whose field / type is archived."""

    field_id: int
    label: str
    data_type: str
    work_type_id: int
    work_type_name: str
    required: bool
    linked: bool
    unavailable: bool


def linked_work_types(conn: sqlite3.Connection, definition_id: int) -> list[sqlite3.Row]:
    """Live work types whose default workflow is ``definition_id`` (in the order the types are listed)."""
    return [
        row for row in worktypes.list_work_types(conn) if row["default_workflow_id"] == definition_id
    ]


def field_options(conn: sqlite3.Connection, definition_id: int, stage: StageInfo) -> list[FieldOption]:
    """Every field the stage may require now (live fields of the linked types) plus the requirements it already
    holds that are no longer offered (they stay listed so removing them is the user's decision)."""
    held = {f.field_id: f for f in stage.required_fields}
    options: list[FieldOption] = []
    seen: set[int] = set()
    for work_type in linked_work_types(conn, definition_id):
        for spec in worktypes.describe_fields(conn, work_type["id"]):
            seen.add(spec.id)
            options.append(
                FieldOption(spec.id, spec.label, spec.data_type, work_type["id"], work_type["name"],
                            spec.id in held, True, False)
            )
    for field_id, info in held.items():
        if field_id not in seen:
            options.append(
                FieldOption(field_id, info.label, info.data_type, info.work_type_id, info.work_type_name,
                            True, False, info.unavailable)
            )
    return options
