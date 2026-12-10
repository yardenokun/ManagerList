"""Workflow engine facade: the one module the rest of the application imports for workflow INSTANCES.

Definitions (building and publishing processes) live in ``core/workflow_defs.py``; this module re-exports the
runtime that walks an item (task or project) through a pinned, published version:

* ``workflow_runtime``          operations (start, transition, gates, deliverables, stage details, hold/resume/cancel/complete)
* ``workflow_runtime_read``     pure reads (summary, available transitions, time in stage, progress inputs)
* ``workflow_runtime_preview``  what ``start_instance`` would create (no writes)
* ``workflow_runtime_events``   the history (transitions, gate decisions, deliverable changes, migrations)
* ``workflow_migration``        preview and apply moving an instance to a newer published version

``MUTATORS`` lists the name of every public function that writes; tests assert each refuses a read-only session.
Every other function is a read and works on a read-only workspace.
"""

from __future__ import annotations

from researchmanager.core.workflow_migration import (
    MigrationPlan,
    apply_migration,
    plan_migration,
)
from researchmanager.core.workflow_runtime import (
    MUTATORS,
    cancel_instance,
    complete_instance,
    decide_gate,
    hold_instance,
    resume_instance,
    set_deliverable_state,
    set_stage_details,
    start_instance,
    transition,
)
from researchmanager.core.workflow_runtime_events import list_events
from researchmanager.core.workflow_runtime_model import (
    DeliverableState,
    GateState,
    InstanceSummary,
    MigrationBlocked,
    NewInstancePreview,
    PrerequisitesUnmet,
    StageState,
    TimeInStage,
    TransitionOption,
    Unmet,
    WorkflowEvent,
)
from researchmanager.core.workflow_runtime_preview import preview_new_instance
from researchmanager.core.workflow_runtime_read import (
    available_transitions,
    find_instance,
    instance_summary,
    stage_progress_inputs,
    time_in_stage,
)

__all__ = [
    "MUTATORS",
    "DeliverableState",
    "GateState",
    "InstanceSummary",
    "MigrationBlocked",
    "MigrationPlan",
    "NewInstancePreview",
    "PrerequisitesUnmet",
    "StageState",
    "TimeInStage",
    "TransitionOption",
    "Unmet",
    "WorkflowEvent",
    "apply_migration",
    "available_transitions",
    "cancel_instance",
    "complete_instance",
    "decide_gate",
    "find_instance",
    "hold_instance",
    "instance_summary",
    "list_events",
    "plan_migration",
    "preview_new_instance",
    "resume_instance",
    "set_deliverable_state",
    "set_stage_details",
    "stage_progress_inputs",
    "start_instance",
    "time_in_stage",
    "transition",
]
