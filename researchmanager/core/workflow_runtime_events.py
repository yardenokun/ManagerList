"""Workflow runtime - the merged history of an instance (the History tab).

One chronological list built from the append-only tables the engine writes: transition events (start, advance, skip,
branch, rework, reopen, hold, resume, complete, cancel), gate decisions, workflow migrations and - because a
deliverable instance and a stage visit's details (owner, notes, planned dates) are mutable - the audit rows of
their changes. A pure read (works in read-only sessions).
Stage names are resolved from the stage definitions of every version of the definition (the newest name wins), so
the history of a stage that a migration retired still reads naturally.
"""

from __future__ import annotations

import json
import sqlite3

from researchmanager.core.workflow_runtime_model import WorkflowEvent, instance_row, params
from researchmanager.i18n import t

_RANK = {"gate": 0, "deliverable": 1, "stage": 1, "migration": 2, "transition": 3, "status": 3}  # same instant: cause first
_STATUS_KINDS = ("hold", "resume", "complete", "cancel")


def _stage_names(conn: sqlite3.Connection, definition_id: int) -> dict[str, str]:
    rows = conn.execute(
        "SELECT sd.stage_key, sd.name FROM stage_def sd JOIN workflow_version v ON v.id = sd.version_id "
        "WHERE v.definition_id = ? ORDER BY v.version_no, sd.id",
        (definition_id,),
    )
    return {r["stage_key"]: r["name"] for r in rows}


def _json_object(text: str | None) -> dict:
    if not text:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _transition_events(conn: sqlite3.Connection, instance_id: int, names: dict[str, str]) -> list[tuple]:
    out = []
    for r in conn.execute("SELECT * FROM transition_event WHERE instance_id = ? ORDER BY id", (instance_id,)):
        kind = r["kind"]
        label = t(f"wfrt.event_kind.{kind}")
        source = names.get(r["from_stage_key"] or "", r["from_stage_key"] or "")
        target = names.get(r["to_stage_key"] or "", r["to_stage_key"] or "")
        detail_key, detail_params = None, ()
        overrides = _json_object(r["overrides_json"])
        if overrides.get("gates"):
            detail_key = "wfrt.event.override_detail"
            detail_params = params(
                gates=", ".join(g.get("gate", "") for g in overrides["gates"]), reason=overrides.get("reason") or ""
            )
        if kind == "start":
            key, values = "wfrt.event.start", params(stage=target)
        elif kind in _STATUS_KINDS:
            key, values = "wfrt.event.status", params(kind=label, stage=source)
        else:
            key, values = "wfrt.event.transition", params(kind=label, from_stage=source, to_stage=target)
        group = "status" if kind in _STATUS_KINDS else "transition"
        out.append((r["occurred_at"], _RANK[group], r["id"], WorkflowEvent(
            occurred_at=r["occurred_at"], kind=group, subkind=kind, actor=r["actor_label"], summary_key=key,
            params=values, reason=r["reason"], stage_key=r["to_stage_key"] or r["from_stage_key"], ref_id=r["id"],
            detail_key=detail_key, detail_params=detail_params,
        )))
    return out


def _gate_events(conn: sqlite3.Connection, instance_id: int, names: dict[str, str]) -> list[tuple]:
    out = []
    rows = conn.execute(
        "SELECT d.*, g.name AS gate_name, si.stage_key, si.visit_no FROM gate_decision d "
        "JOIN gate_def g ON g.id = d.gate_def_id JOIN stage_instance si ON si.id = d.stage_instance_id "
        "WHERE si.instance_id = ? ORDER BY d.id",
        (instance_id,),
    )
    for r in rows:
        text = r["override_reason"] or r["comment"]
        out.append((r["decided_at"], _RANK["gate"], r["id"], WorkflowEvent(
            occurred_at=r["decided_at"], kind="gate", subkind=r["decision"], actor=r["actor_label"],
            summary_key="wfrt.event.gate",
            params=params(
                decision=t(f"wfrt.decision.{r['decision']}"), gate=r["gate_name"],
                stage=names.get(r["stage_key"], r["stage_key"]),
            ),
            reason=r["override_reason"], stage_key=r["stage_key"], ref_id=r["id"],
            detail_key="wfrt.event.comment" if text else None,
            detail_params=params(text=text) if text else (),
        )))
    return out


def _migration_events(conn: sqlite3.Connection, instance_id: int) -> list[tuple]:
    out = []
    rows = conn.execute(
        "SELECT m.*, fv.version_no AS from_no, tv.version_no AS to_no FROM workflow_migration m "
        "JOIN workflow_version fv ON fv.id = m.from_version_id JOIN workflow_version tv ON tv.id = m.to_version_id "
        "WHERE m.instance_id = ? ORDER BY m.id",
        (instance_id,),
    )
    for r in rows:
        plan = _json_object(r["plan_json"])
        out.append((r["applied_at"], _RANK["migration"], r["id"], WorkflowEvent(
            occurred_at=r["applied_at"], kind="migration", subkind="migrated", actor=r["actor_label"],
            summary_key="wfrt.event.migration", params=params(from_version=r["from_no"], to_version=r["to_no"]),
            reason=plan.get("reason") if isinstance(plan.get("reason"), str) else None, ref_id=r["id"],
        )))
    return out


def _new_value(changes: dict, key: str) -> object:
    """The new value of one audited change (``changes_json`` maps a field to ``[old, new]``)."""
    pair = changes.get(key)
    return pair[1] if isinstance(pair, list) and len(pair) == 2 else None


def _deliverable_events(conn: sqlite3.Connection, instance_id: int, names: dict[str, str]) -> list[tuple]:
    out = []
    rows = conn.execute(
        "SELECT id, occurred_at, actor_label, changes_json, reason FROM audit_log "
        "WHERE entity_kind = 'workflow_instance' AND entity_id = ? AND operation = 'instance_deliverable_updated' "
        "ORDER BY id",
        (instance_id,),
    )
    for r in rows:
        changes = _json_object(r["changes_json"])
        status = _new_value(changes, "status")
        stage_key = _new_value(changes, "stage")
        out.append((r["occurred_at"], _RANK["deliverable"], r["id"], WorkflowEvent(
            occurred_at=r["occurred_at"], kind="deliverable", subkind=status or "updated", actor=r["actor_label"],
            summary_key="wfrt.event.deliverable",
            params=params(
                deliverable=_new_value(changes, "deliverable") or "",
                stage=names.get(stage_key or "", stage_key or ""),
                state=t(f"wfrt.deliverable_state.{status}") if status else t("wfrt.event.state_unchanged"),
            ),
            reason=r["reason"], stage_key=stage_key, ref_id=_new_value(changes, "deliverable_instance_id"),
        )))
    return out


def _stage_events(conn: sqlite3.Connection, instance_id: int, names: dict[str, str]) -> list[tuple]:
    """Edits of the owner / notes / planned dates of a stage visit (audit rows ``instance_stage_updated``)."""
    out = []
    rows = conn.execute(
        "SELECT id, occurred_at, actor_label, changes_json, reason FROM audit_log "
        "WHERE entity_kind = 'workflow_instance' AND entity_id = ? AND operation = 'instance_stage_updated' "
        "ORDER BY id",
        (instance_id,),
    )
    for r in rows:
        stage_key = _new_value(_json_object(r["changes_json"]), "stage")
        out.append((r["occurred_at"], _RANK["stage"], r["id"], WorkflowEvent(
            occurred_at=r["occurred_at"], kind="stage", subkind="updated", actor=r["actor_label"],
            summary_key="wfrt.event.stage_updated", params=params(stage=names.get(stage_key or "", stage_key or "")),
            reason=r["reason"], stage_key=stage_key,
        )))
    return out


def list_events(conn: sqlite3.Connection, instance_id: int) -> list[WorkflowEvent]:
    """The whole history of an instance, oldest first: transitions and status changes (with actor, time, reason and
    the gates that were overridden), gate decisions, deliverable changes and migrations. ``WorkflowEvent.message()``
    is the Hebrew line; ``detail()`` the optional second line (comment, override reason)."""
    row = instance_row(conn, instance_id)
    names = _stage_names(conn, row["definition_id"])
    merged = (
        _transition_events(conn, row["id"], names)
        + _gate_events(conn, row["id"], names)
        + _deliverable_events(conn, row["id"], names)
        + _stage_events(conn, row["id"], names)
        + _migration_events(conn, row["id"])
    )
    merged.sort(key=lambda item: item[:3])
    return [item[3] for item in merged]
