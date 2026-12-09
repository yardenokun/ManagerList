"""Structured comparison of two versions of one workflow definition.

The result is keyed by ``stage_key`` (stable across versions) and drives the runtime's migration preview:
which stages are new or retired, renamed, moved; which gates/deliverables/steps/required fields appeared or
disappeared; which durations and flags changed. It is a pure read (works in read-only sessions).

Matching rules
* stages: by ``stage_key``;
* gates, deliverables, step templates, transitions: by lineage (``item_lineage(uid)``; see ``workflow_defs_model``)
  for the first three and by (from, to, kind) for transitions;
* required fields: by ``field_definition.id``.

Ordering: a stage that only moved is reported in ``moved_stages`` (index among the stages both versions share),
a gate/deliverable/step whose relative order changed carries a ``Change("order", old, new)`` (1-based).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from researchmanager.core.workflow_defs_model import (
    StageInfo,
    VersionDescription,
    describe_version,
    get_version,
)
from researchmanager.errors import ValidationError

__all__ = ["Change", "ItemDiff", "StageDiff", "StageMove", "VersionDiff", "diff_versions"]

STAGE_FIELDS = (
    "name",
    "description",
    "is_optional",
    "is_initial",
    "is_terminal",
    "duration_days",
    "duration_basis",
    "owner_label",
    "reviewer_label",
    "entry_criteria",
    "exit_criteria",
    "require_steps_done",
    "color",
)
GATE_FIELDS = ("kind", "applies_on", "name", "description", "allow_override", "approver_label")
DELIVERABLE_FIELDS = ("name", "description", "required")
STEP_FIELDS = ("name", "description", "weight")
TRANSITION_FIELDS = ("label", "requires_reason")


@dataclass(frozen=True)
class Change:
    """One attribute that differs (``field`` is the attribute name, ``old``/``new`` the plain values)."""

    field: str
    old: object
    new: object


@dataclass(frozen=True)
class ItemDiff:
    """A gate / deliverable / step template / required field / transition that was added, removed or changed.

    ``ref`` is the identity inside its collection (lineage, field key, or ``from>to:kind``) and ``name`` the
    display name (the new name for added/changed items, the old name for removed ones).
    """

    status: str  # added | removed | changed
    ref: str
    name: str
    changes: tuple[Change, ...] = ()


@dataclass(frozen=True)
class StageDiff:
    stage_key: str
    status: str  # added | removed | changed
    old_name: str | None
    new_name: str | None
    changes: tuple[Change, ...] = ()
    gates: tuple[ItemDiff, ...] = ()
    deliverables: tuple[ItemDiff, ...] = ()
    step_templates: tuple[ItemDiff, ...] = ()
    required_fields: tuple[ItemDiff, ...] = ()

    @property
    def renamed(self) -> bool:
        return self.status == "changed" and any(c.field == "name" for c in self.changes)

    def changed_fields(self) -> tuple[str, ...]:
        return tuple(c.field for c in self.changes)


@dataclass(frozen=True)
class StageMove:
    stage_key: str
    old_index: int  # 1-based among the stages present in both versions
    new_index: int


@dataclass(frozen=True)
class VersionDiff:
    from_version_id: int
    to_version_id: int
    stages: tuple[StageDiff, ...]
    moved_stages: tuple[StageMove, ...]
    transitions: tuple[ItemDiff, ...]

    @property
    def is_empty(self) -> bool:
        return not (self.stages or self.moved_stages or self.transitions)

    def _by_status(self, status: str) -> tuple[StageDiff, ...]:
        return tuple(s for s in self.stages if s.status == status)

    @property
    def added_stages(self) -> tuple[StageDiff, ...]:
        return self._by_status("added")

    @property
    def removed_stages(self) -> tuple[StageDiff, ...]:
        """Stages retired by the new version (history keeps them by ``stage_key``)."""
        return self._by_status("removed")

    @property
    def changed_stages(self) -> tuple[StageDiff, ...]:
        return self._by_status("changed")

    @property
    def renamed_stages(self) -> tuple[StageDiff, ...]:
        return tuple(s for s in self.stages if s.renamed)

    def stage(self, stage_key: str) -> StageDiff | None:
        return next((s for s in self.stages if s.stage_key == stage_key), None)


# ------------------------------------------------------------------------------------------------ helpers


def _changes(old: object, new: object, fields: Sequence[str]) -> list[Change]:
    return [Change(f, getattr(old, f), getattr(new, f)) for f in fields if getattr(old, f) != getattr(new, f)]


def _order_changes(
    old_items: Sequence[object], new_items: Sequence[object], ident: Callable[[object], str]
) -> dict[str, Change]:
    """``Change("order", ...)`` for items whose index among the items present in both lists differs."""
    old_ids = [ident(i) for i in old_items]
    new_ids = [ident(i) for i in new_items]
    old_set, new_set = set(old_ids), set(new_ids)
    common_old = [i for i in old_ids if i in new_set]
    common_new = [i for i in new_ids if i in old_set]
    return {
        ref: Change("order", common_old.index(ref) + 1, common_new.index(ref) + 1)
        for ref in common_old
        if common_old.index(ref) != common_new.index(ref)
    }


def _diff_items(
    old_items: Sequence[object],
    new_items: Sequence[object],
    *,
    ident: Callable[[object], str],
    name: Callable[[object], str],
    fields: Sequence[str],
    with_order: bool = True,
) -> tuple[ItemDiff, ...]:
    """Added / removed / changed items, in new-version order (removed ones last, in old-version order)."""
    old_by = {ident(i): i for i in old_items}
    new_by = {ident(i): i for i in new_items}
    orders = _order_changes(old_items, new_items, ident) if with_order else {}
    out: list[ItemDiff] = []
    for item in new_items:
        ref = ident(item)
        if ref not in old_by:
            out.append(ItemDiff("added", ref, name(item)))
            continue
        changes = _changes(old_by[ref], item, fields)
        if ref in orders:
            changes.append(orders[ref])
        if changes:
            out.append(ItemDiff("changed", ref, name(item), tuple(changes)))
    out.extend(ItemDiff("removed", ident(i), name(i)) for i in old_items if ident(i) not in new_by)
    return tuple(out)


def _lineage(item: object) -> str:
    return item.lineage  # type: ignore[attr-defined]


def _name(item: object) -> str:
    return item.name  # type: ignore[attr-defined]


def _diff_required_fields(old: StageInfo, new: StageInfo) -> tuple[ItemDiff, ...]:
    old_by = {f.field_id: f for f in old.required_fields}
    new_by = {f.field_id: f for f in new.required_fields}
    out = [ItemDiff("added", f.field_key, f.label) for f in new.required_fields if f.field_id not in old_by]
    out += [ItemDiff("removed", f.field_key, f.label) for f in old.required_fields if f.field_id not in new_by]
    return tuple(out)


def _diff_stage(old: StageInfo, new: StageInfo) -> StageDiff | None:
    changes = _changes(old, new, STAGE_FIELDS)
    gates = _diff_items(old.gates, new.gates, ident=_lineage, name=_name, fields=GATE_FIELDS)
    deliverables = _diff_items(
        old.deliverables, new.deliverables, ident=_lineage, name=_name, fields=DELIVERABLE_FIELDS
    )
    steps = _diff_items(old.step_templates, new.step_templates, ident=_lineage, name=_name, fields=STEP_FIELDS)
    required = _diff_required_fields(old, new)
    if not (changes or gates or deliverables or steps or required):
        return None
    return StageDiff(
        stage_key=new.stage_key,
        status="changed",
        old_name=old.name,
        new_name=new.name,
        changes=tuple(changes),
        gates=gates,
        deliverables=deliverables,
        step_templates=steps,
        required_fields=required,
    )


def _whole_stage(stage: StageInfo, status: str) -> StageDiff:
    """An added/removed stage: its content is listed as added/removed items."""
    return StageDiff(
        stage_key=stage.stage_key,
        status=status,
        old_name=stage.name if status == "removed" else None,
        new_name=stage.name if status == "added" else None,
        gates=tuple(ItemDiff(status, g.lineage, g.name) for g in stage.gates),
        deliverables=tuple(ItemDiff(status, d.lineage, d.name) for d in stage.deliverables),
        step_templates=tuple(ItemDiff(status, s.lineage, s.name) for s in stage.step_templates),
        required_fields=tuple(ItemDiff(status, f.field_key, f.label) for f in stage.required_fields),
    )


def _moved(old: VersionDescription, new: VersionDescription) -> tuple[StageMove, ...]:
    new_keys = set(new.stage_keys())
    old_keys = set(old.stage_keys())
    common_old = [k for k in old.stage_keys() if k in new_keys]
    common_new = [k for k in new.stage_keys() if k in old_keys]
    return tuple(
        StageMove(k, common_old.index(k) + 1, common_new.index(k) + 1)
        for k in common_new
        if common_old.index(k) != common_new.index(k)
    )


def _transition_ref(tr: object) -> str:
    return f"{tr.from_key}>{tr.to_key}:{tr.kind}"  # type: ignore[attr-defined]


def _transition_name(tr: object) -> str:
    return tr.label or _transition_ref(tr)  # type: ignore[attr-defined]


# ------------------------------------------------------------------------------------------------ entry point


def diff_versions(conn: sqlite3.Connection, from_version_id: int, to_version_id: int) -> VersionDiff:
    """What changed going from ``from_version_id`` to ``to_version_id`` (versions of the same definition).

    Raises ``entity_not_found`` for unknown versions and ``wf_diff_other_definition`` when the versions belong to
    different definitions (stage keys are only meaningful inside one definition).
    """
    if get_version(conn, from_version_id).definition_id != get_version(conn, to_version_id).definition_id:
        raise ValidationError("wf_diff_other_definition", detail="versions of different definitions")
    old = describe_version(conn, from_version_id)
    new = describe_version(conn, to_version_id)
    old_by = {s.stage_key: s for s in old.stages}
    new_by = {s.stage_key: s for s in new.stages}
    stages: list[StageDiff] = []
    for stage in new.stages:
        if stage.stage_key not in old_by:
            stages.append(_whole_stage(stage, "added"))
            continue
        changed = _diff_stage(old_by[stage.stage_key], stage)
        if changed is not None:
            stages.append(changed)
    stages.extend(_whole_stage(s, "removed") for s in old.stages if s.stage_key not in new_by)
    transitions = _diff_items(
        old.transitions,
        new.transitions,
        ident=_transition_ref,
        name=_transition_name,
        fields=TRANSITION_FIELDS,
        with_order=False,
    )
    return VersionDiff(
        from_version_id=from_version_id,
        to_version_id=to_version_id,
        stages=tuple(stages),
        moved_stages=_moved(old, new),
        transitions=transitions,
    )
