"""Workflow definitions - read model: constants, frozen dataclasses and read-only queries.

Everything here takes a plain ``sqlite3.Connection`` so it works in read-only sessions. The mutating side lives
in ``workflow_defs`` (which re-exports this module's public names), validation in ``workflow_defs_validate`` and
version comparison in ``workflow_defs_diff``.

Identity rules used across the builder:

* A *stage* is identified across versions by its immutable ``stage_key``.
* A gate / deliverable / step template / transition has no key column. Rows cloned into a new draft keep their
  *lineage*: the ``uid`` of a clone is ``<root>~<version_no>`` (the root is the uid of the first row ever created),
  so ``item_lineage(uid)`` returns the same value for every version of "the same" gate. Diffs and the runtime's
  migration preview use it to tell "renamed" from "removed + added".
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from researchmanager.core.constants import GATE_KINDS, TRANSITION_KINDS, VERSION_STATUSES
from researchmanager.errors import ValidationError

__all__ = [
    "DURATION_BASES",
    "GATE_APPLIES_ON",
    "GATE_KINDS",
    "FORWARD_KINDS",
    "BACKWARD_KINDS",
    "TRANSITION_KINDS",
    "VERSION_STATUSES",
    "STAGE_KEY_RE",
    "LIMITS",
    "DefinitionInfo",
    "VersionInfo",
    "GateInfo",
    "DeliverableInfo",
    "StepTemplateInfo",
    "RequiredFieldInfo",
    "StageInfo",
    "TransitionInfo",
    "VersionDescription",
    "item_lineage",
    "get_definition",
    "list_definitions",
    "get_version",
    "list_versions",
    "latest_published",
    "draft_version",
    "describe_version",
]

DURATION_BASES = ("calendar", "workdays")
GATE_APPLIES_ON = ("entry", "exit")
FORWARD_KINDS = ("advance", "skip", "branch")  # move to a LATER stage
BACKWARD_KINDS = ("rework", "reopen")  # return to an earlier (or the same) stage

# The migration's CHECK (GLOB '[a-z][a-z0-9_]*') is not a full-pattern match: GLOB's ``*`` is a wildcard, so it only
# constrains the first two characters (and so requires at least two). This is the real rule: 2..64 characters.
STAGE_KEY_RE = re.compile(r"[a-z][a-z0-9_]{1,63}")

# Practical per-definition limits. They keep exports importable and the UI usable.
LIMITS = {
    "stages": 100,
    "transitions": 500,
    "gates": 20,  # per stage
    "deliverables": 40,  # per stage
    "step_templates": 60,  # per stage
    "required_fields": 40,  # per stage
}


# ------------------------------------------------------------------------------------------------ dataclasses


@dataclass(frozen=True)
class VersionInfo:
    id: int
    uid: str
    definition_id: int
    version_no: int
    status: str  # draft | published | retired
    based_on_version_id: int | None
    notes: str | None
    published_at: str | None
    created_at: str


@dataclass(frozen=True)
class DefinitionInfo:
    id: int
    uid: str
    name: str
    description: str | None
    is_builtin: bool
    archived_at: str | None
    created_at: str
    updated_at: str
    draft_version_id: int | None
    published_version_id: int | None
    published_version_no: int | None
    version_count: int
    instance_count: int  # workflow instances pinned to any version of this definition

    @property
    def archived(self) -> bool:
        return self.archived_at is not None


@dataclass(frozen=True)
class GateInfo:
    id: int
    uid: str
    stage_id: int
    kind: str
    applies_on: str
    name: str
    description: str | None
    allow_override: bool
    approver_label: str | None
    position: int

    @property
    def lineage(self) -> str:
        return item_lineage(self.uid)


@dataclass(frozen=True)
class DeliverableInfo:
    id: int
    uid: str
    stage_id: int
    name: str
    description: str | None
    required: bool
    position: int

    @property
    def lineage(self) -> str:
        return item_lineage(self.uid)


@dataclass(frozen=True)
class StepTemplateInfo:
    id: int
    uid: str
    stage_id: int
    name: str
    description: str | None
    weight: float | None
    position: int

    @property
    def lineage(self) -> str:
        return item_lineage(self.uid)


@dataclass(frozen=True)
class RequiredFieldInfo:
    """A custom field that must be filled before the stage can be completed (reference to ``field_definition``)."""

    field_id: int
    field_key: str
    label: str
    data_type: str
    work_type_id: int
    work_type_name: str
    archived: bool  # the field itself is archived
    work_type_archived: bool = False  # its work type is archived (such a field is not assignable either)

    @property
    def unavailable(self) -> bool:
        """True when the requirement cannot be met by a live field (field or work type archived)."""
        return self.archived or self.work_type_archived


@dataclass(frozen=True)
class StageInfo:
    id: int
    uid: str
    version_id: int
    stage_key: str
    name: str
    description: str | None
    position: int
    is_optional: bool
    is_initial: bool
    is_terminal: bool
    duration_days: int | None
    duration_basis: str
    owner_label: str | None
    reviewer_label: str | None
    entry_criteria: str | None
    exit_criteria: str | None
    require_steps_done: bool
    color: str | None
    gates: tuple[GateInfo, ...] = ()
    deliverables: tuple[DeliverableInfo, ...] = ()
    step_templates: tuple[StepTemplateInfo, ...] = ()
    required_fields: tuple[RequiredFieldInfo, ...] = ()


@dataclass(frozen=True)
class TransitionInfo:
    id: int
    uid: str
    from_stage_id: int
    from_key: str
    to_stage_id: int
    to_key: str
    kind: str
    label: str | None
    requires_reason: bool
    position: int

    @property
    def lineage(self) -> str:
        return item_lineage(self.uid)


@dataclass(frozen=True)
class VersionDescription:
    """One version with all its content, stages and transitions in position order (diagrams, forms, diffs)."""

    version: VersionInfo
    stages: tuple[StageInfo, ...]
    transitions: tuple[TransitionInfo, ...]

    def stage(self, stage_key: str) -> StageInfo | None:
        return next((s for s in self.stages if s.stage_key == stage_key), None)

    def stage_by_id(self, stage_id: int) -> StageInfo | None:
        return next((s for s in self.stages if s.id == stage_id), None)

    def stage_keys(self) -> tuple[str, ...]:
        return tuple(s.stage_key for s in self.stages)

    def transitions_from(self, stage_key: str) -> tuple[TransitionInfo, ...]:
        return tuple(t for t in self.transitions if t.from_key == stage_key)

    def transitions_to(self, stage_key: str) -> tuple[TransitionInfo, ...]:
        return tuple(t for t in self.transitions if t.to_key == stage_key)


# ------------------------------------------------------------------------------------------------ helpers


def item_lineage(uid: str) -> str:
    """Identity shared by all clones of one gate/deliverable/step/transition (see the module docstring)."""
    return uid.split("~", 1)[0]


def _not_found(entity: str, row_id: int) -> ValidationError:
    return ValidationError("entity_not_found", entity=entity, id=row_id)


def _fetch_one(conn: sqlite3.Connection, sql: str, row_id: int) -> sqlite3.Row | None:
    """One row by id; an id outside SQLite's 64-bit range cannot exist, so it is "no row" (not an OverflowError)."""
    try:
        return conn.execute(sql, (row_id,)).fetchone()
    except OverflowError:
        return None


def _version_info(row: sqlite3.Row) -> VersionInfo:
    return VersionInfo(
        id=row["id"],
        uid=row["uid"],
        definition_id=row["definition_id"],
        version_no=row["version_no"],
        status=row["status"],
        based_on_version_id=row["based_on_version_id"],
        notes=row["notes"],
        published_at=row["published_at"],
        created_at=row["created_at"],
    )


_DEFINITION_SQL = """
SELECT d.*,
       (SELECT v.id FROM workflow_version v WHERE v.definition_id = d.id AND v.status = 'draft') AS draft_version_id,
       (SELECT v.id FROM workflow_version v WHERE v.definition_id = d.id AND v.status = 'published'
         ORDER BY v.version_no DESC LIMIT 1) AS published_version_id,
       (SELECT v.version_no FROM workflow_version v WHERE v.definition_id = d.id AND v.status = 'published'
         ORDER BY v.version_no DESC LIMIT 1) AS published_version_no,
       (SELECT COUNT(*) FROM workflow_version v WHERE v.definition_id = d.id) AS version_count,
       (SELECT COUNT(*) FROM workflow_instance i JOIN workflow_version v ON v.id = i.version_id
         WHERE v.definition_id = d.id) AS instance_count
  FROM workflow_definition d
"""


def _definition_info(row: sqlite3.Row) -> DefinitionInfo:
    return DefinitionInfo(
        id=row["id"],
        uid=row["uid"],
        name=row["name"],
        description=row["description"],
        is_builtin=bool(row["is_builtin"]),
        archived_at=row["archived_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        draft_version_id=row["draft_version_id"],
        published_version_id=row["published_version_id"],
        published_version_no=row["published_version_no"],
        version_count=row["version_count"],
        instance_count=row["instance_count"],
    )


# ------------------------------------------------------------------------------------------------ definitions


def get_definition(conn: sqlite3.Connection, definition_id: int) -> DefinitionInfo:
    """One definition with its version summary. Raises ``entity_not_found``."""
    row = _fetch_one(conn, _DEFINITION_SQL + " WHERE d.id = ?", definition_id)
    if row is None:
        raise _not_found("workflow_definition", definition_id)
    return _definition_info(row)


def list_definitions(conn: sqlite3.Connection, include_archived: bool = False) -> list[DefinitionInfo]:
    """Definitions ordered by normalized name; archived ones only when asked for."""
    where = "" if include_archived else " WHERE d.archived_at IS NULL"
    rows = conn.execute(_DEFINITION_SQL + where + " ORDER BY d.name_norm, d.id").fetchall()
    return [_definition_info(r) for r in rows]


# ------------------------------------------------------------------------------------------------ versions


def get_version(conn: sqlite3.Connection, version_id: int) -> VersionInfo:
    row = _fetch_one(conn, "SELECT * FROM workflow_version WHERE id = ?", version_id)
    if row is None:
        raise _not_found("workflow_version", version_id)
    return _version_info(row)


def list_versions(conn: sqlite3.Connection, definition_id: int) -> list[VersionInfo]:
    """All versions of a definition in chronological order (oldest first, the draft - if any - last)."""
    get_definition(conn, definition_id)
    rows = conn.execute(
        "SELECT * FROM workflow_version WHERE definition_id = ? ORDER BY version_no", (definition_id,)
    ).fetchall()
    return [_version_info(r) for r in rows]


def latest_published(conn: sqlite3.Connection, definition_id: int) -> VersionInfo | None:
    """The version new instances are created from (at most one version is published at a time)."""
    row = _fetch_one(
        conn,
        "SELECT * FROM workflow_version WHERE definition_id = ? AND status = 'published' "
        "ORDER BY version_no DESC LIMIT 1",
        definition_id,
    )
    return _version_info(row) if row else None


def draft_version(conn: sqlite3.Connection, definition_id: int) -> VersionInfo | None:
    """The open draft of a definition, if there is one (the database allows at most one)."""
    row = _fetch_one(
        conn, "SELECT * FROM workflow_version WHERE definition_id = ? AND status = 'draft'", definition_id
    )
    return _version_info(row) if row else None


# ------------------------------------------------------------------------------------------------ description


def _group(rows: list[sqlite3.Row], key: str) -> dict[int, list[sqlite3.Row]]:
    out: dict[int, list[sqlite3.Row]] = {}
    for row in rows:
        out.setdefault(row[key], []).append(row)
    return out


def _gates(conn: sqlite3.Connection, version_id: int) -> dict[int, tuple[GateInfo, ...]]:
    rows = conn.execute(
        "SELECT g.* FROM gate_def g JOIN stage_def s ON s.id = g.stage_id WHERE s.version_id = ? "
        "ORDER BY g.stage_id, g.position, g.id",
        (version_id,),
    ).fetchall()
    return {
        sid: tuple(
            GateInfo(
                id=r["id"],
                uid=r["uid"],
                stage_id=r["stage_id"],
                kind=r["kind"],
                applies_on=r["applies_on"],
                name=r["name"],
                description=r["description"],
                allow_override=bool(r["allow_override"]),
                approver_label=r["approver_label"],
                position=r["position"],
            )
            for r in group
        )
        for sid, group in _group(rows, "stage_id").items()
    }


def _deliverables(conn: sqlite3.Connection, version_id: int) -> dict[int, tuple[DeliverableInfo, ...]]:
    rows = conn.execute(
        "SELECT d.* FROM deliverable_def d JOIN stage_def s ON s.id = d.stage_id WHERE s.version_id = ? "
        "ORDER BY d.stage_id, d.position, d.id",
        (version_id,),
    ).fetchall()
    return {
        sid: tuple(
            DeliverableInfo(
                id=r["id"],
                uid=r["uid"],
                stage_id=r["stage_id"],
                name=r["name"],
                description=r["description"],
                required=bool(r["required"]),
                position=r["position"],
            )
            for r in group
        )
        for sid, group in _group(rows, "stage_id").items()
    }


def _steps(conn: sqlite3.Connection, version_id: int) -> dict[int, tuple[StepTemplateInfo, ...]]:
    rows = conn.execute(
        "SELECT t.* FROM step_template t JOIN stage_def s ON s.id = t.stage_id WHERE s.version_id = ? "
        "ORDER BY t.stage_id, t.position, t.id",
        (version_id,),
    ).fetchall()
    return {
        sid: tuple(
            StepTemplateInfo(
                id=r["id"],
                uid=r["uid"],
                stage_id=r["stage_id"],
                name=r["name"],
                description=r["description"],
                weight=r["weight"],
                position=r["position"],
            )
            for r in group
        )
        for sid, group in _group(rows, "stage_id").items()
    }


def _required_fields(conn: sqlite3.Connection, version_id: int) -> dict[int, tuple[RequiredFieldInfo, ...]]:
    # Ordered by content (work type name, field key) so that exports are identical in any workspace.
    rows = conn.execute(
        "SELECT r.stage_id, f.id AS field_id, f.key, f.label, f.data_type, f.archived_at, "
        "       w.id AS work_type_id, w.name AS work_type_name, w.archived_at AS work_type_archived_at "
        "  FROM stage_required_field r "
        "  JOIN stage_def s ON s.id = r.stage_id "
        "  JOIN field_definition f ON f.id = r.field_id "
        "  JOIN work_type w ON w.id = f.work_type_id "
        " WHERE s.version_id = ? ORDER BY r.stage_id, w.name_norm, f.key",
        (version_id,),
    ).fetchall()
    return {
        sid: tuple(
            RequiredFieldInfo(
                field_id=r["field_id"],
                field_key=r["key"],
                label=r["label"],
                data_type=r["data_type"],
                work_type_id=r["work_type_id"],
                work_type_name=r["work_type_name"],
                archived=r["archived_at"] is not None,
                work_type_archived=r["work_type_archived_at"] is not None,
            )
            for r in group
        )
        for sid, group in _group(rows, "stage_id").items()
    }


def describe_version(conn: sqlite3.Connection, version_id: int) -> VersionDescription:
    """Complete content of one version (any status), stages/transitions in display order."""
    version = get_version(conn, version_id)
    gates = _gates(conn, version_id)
    deliverables = _deliverables(conn, version_id)
    steps = _steps(conn, version_id)
    required = _required_fields(conn, version_id)
    stage_rows = conn.execute(
        "SELECT * FROM stage_def WHERE version_id = ? ORDER BY position, id", (version_id,)
    ).fetchall()
    stages = tuple(
        StageInfo(
            id=r["id"],
            uid=r["uid"],
            version_id=r["version_id"],
            stage_key=r["stage_key"],
            name=r["name"],
            description=r["description"],
            position=r["position"],
            is_optional=bool(r["is_optional"]),
            is_initial=bool(r["is_initial"]),
            is_terminal=bool(r["is_terminal"]),
            duration_days=r["duration_days"],
            duration_basis=r["duration_basis"],
            owner_label=r["owner_label"],
            reviewer_label=r["reviewer_label"],
            entry_criteria=r["entry_criteria"],
            exit_criteria=r["exit_criteria"],
            require_steps_done=bool(r["require_steps_done"]),
            color=r["color"],
            gates=gates.get(r["id"], ()),
            deliverables=deliverables.get(r["id"], ()),
            step_templates=steps.get(r["id"], ()),
            required_fields=required.get(r["id"], ()),
        )
        for r in stage_rows
    )
    transition_rows = conn.execute(
        "SELECT t.*, f.stage_key AS from_key, f.position AS from_pos, g.stage_key AS to_key "
        "  FROM transition_def t "
        "  JOIN stage_def f ON f.id = t.from_stage_id "
        "  JOIN stage_def g ON g.id = t.to_stage_id "
        " WHERE t.version_id = ? ORDER BY f.position, f.id, t.position, t.id",
        (version_id,),
    ).fetchall()
    transitions = tuple(
        TransitionInfo(
            id=r["id"],
            uid=r["uid"],
            from_stage_id=r["from_stage_id"],
            from_key=r["from_key"],
            to_stage_id=r["to_stage_id"],
            to_key=r["to_key"],
            kind=r["kind"],
            label=r["label"],
            requires_reason=bool(r["requires_reason"]),
            position=r["position"],
        )
        for r in transition_rows
    )
    return VersionDescription(version=version, stages=stages, transitions=transitions)
