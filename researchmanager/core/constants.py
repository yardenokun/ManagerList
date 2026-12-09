"""Stable machine values shared by the services, the engines and the UI (never shown to users directly)."""

from __future__ import annotations

# Execution states of tasks and projects. "archived" is NOT a state: it is ``archived_at`` (restore keeps the state).
STATES = ("not_started", "in_progress", "waiting", "blocked", "on_hold", "completed", "cancelled")
OPEN_STATES = ("not_started", "in_progress", "waiting", "blocked", "on_hold")
DONE_STATES = ("completed",)
INACTIVE_STATES = ("cancelled",)

PROGRESS_MODES = ("auto", "binary", "equal_steps", "weighted_steps", "manual")
PROJECT_PROGRESS_BASIS = ("tasks", "stages")
PROJECT_WEIGHTING = ("equal_tasks", "effort", "custom", "equal_subprojects")

STEP_STATES = ("open", "done", "na")

PROJECT_ROLES = ("leader", "participant", "reviewer", "observer")
TASK_ROLES = ("owner", "collaborator", "reviewer", "observer")
SINGLE_ROLE = {"project": "leader", "task": "owner"}  # at most one per entity (partial unique index)

DATE_FIELDS = ("planned_start", "baseline_due", "current_due", "forecast_finish", "actual_finish")

FIELD_TYPES = ("text", "longtext", "number", "date", "bool", "choice", "multichoice", "person", "resource")
# value column used by each field type in task_field_value / project_field_value (multichoice uses *_field_choice)
FIELD_VALUE_COLUMN = {
    "text": "v_text",
    "longtext": "v_text",
    "number": "v_num",
    "date": "v_date",
    "bool": "v_bool",
    "person": "v_person_id",
    "choice": "v_choice_id",
    "resource": "v_resource_id",
}

DEP_KINDS = ("FS", "SS", "FF", "SF")

STAGE_STATUSES = ("pending", "active", "completed", "skipped", "returned", "superseded")
TRANSITION_KINDS = ("advance", "skip", "branch", "rework", "reopen")
GATE_KINDS = ("approval", "checklist", "deliverable")
VERSION_STATUSES = ("draft", "published", "retired")
