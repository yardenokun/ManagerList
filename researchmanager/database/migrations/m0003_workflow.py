"""m0003: generic workflow engine tables - definitions, immutable published versions, pinned instances, history.

* A *definition* has numbered *versions* (draft -> published -> retired). Exactly one draft per definition.
  Published and retired versions are immutable (triggers on the version row and on every child table).
* ``stage_key`` is stable across versions; instances record it so history survives template edits.
* An *instance* pins one published version. Changing the pinned version requires a ``workflow_migration`` row.
* Transition events and gate decisions are append-only. Elapsed time never changes a stage.
* Workflow rework loops are valid ``transition_def`` rows; scheduling-dependency cycles (task_dependency) are not.
"""

VERSION = 3
NAME = "workflow"

_CHILDREN = ("stage_def", "transition_def", "gate_def", "deliverable_def", "step_template")


def _immutability_triggers() -> str:
    out = []
    for table in _CHILDREN:
        out.append(
            f"""
CREATE TRIGGER {table}_version_locked_ins BEFORE INSERT ON {table}
BEGIN
    SELECT RAISE(ABORT, 'version_immutable')
    WHERE (SELECT status FROM workflow_version WHERE id = NEW.version_id) <> 'draft';
END;
CREATE TRIGGER {table}_version_locked_upd BEFORE UPDATE ON {table}
BEGIN
    SELECT RAISE(ABORT, 'version_immutable')
    WHERE (SELECT status FROM workflow_version WHERE id = OLD.version_id) <> 'draft'
       OR (SELECT status FROM workflow_version WHERE id = NEW.version_id) <> 'draft';
END;
CREATE TRIGGER {table}_version_locked_del BEFORE DELETE ON {table}
BEGIN
    SELECT RAISE(ABORT, 'version_immutable')
    WHERE (SELECT status FROM workflow_version WHERE id = OLD.version_id) <> 'draft';
END;"""
        )
    out.append(
        """
CREATE TRIGGER stage_required_field_locked_ins BEFORE INSERT ON stage_required_field
BEGIN
    SELECT RAISE(ABORT, 'version_immutable') WHERE (
        SELECT v.status FROM stage_def s JOIN workflow_version v ON v.id = s.version_id WHERE s.id = NEW.stage_id) <> 'draft';
END;
CREATE TRIGGER stage_required_field_locked_upd BEFORE UPDATE ON stage_required_field
BEGIN
    SELECT RAISE(ABORT, 'version_immutable') WHERE (
        SELECT v.status FROM stage_def s JOIN workflow_version v ON v.id = s.version_id WHERE s.id = OLD.stage_id) <> 'draft'
        OR (SELECT v.status FROM stage_def s JOIN workflow_version v ON v.id = s.version_id WHERE s.id = NEW.stage_id) <> 'draft';
END;
CREATE TRIGGER stage_required_field_locked_del BEFORE DELETE ON stage_required_field
BEGIN
    SELECT RAISE(ABORT, 'version_immutable') WHERE (
        SELECT v.status FROM stage_def s JOIN workflow_version v ON v.id = s.version_id WHERE s.id = OLD.stage_id) <> 'draft';
END;"""
    )
    return "\n".join(out)


SQL = (
    """
CREATE TABLE workflow_definition (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
    name_norm   TEXT NOT NULL,
    description TEXT,
    is_builtin  INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0, 1)),
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_workflow_definition_name ON workflow_definition (name_norm) WHERE archived_at IS NULL;

ALTER TABLE work_type ADD COLUMN default_workflow_id INTEGER REFERENCES workflow_definition (id) ON DELETE SET NULL;

CREATE TABLE workflow_version (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                 TEXT NOT NULL UNIQUE,
    definition_id       INTEGER NOT NULL REFERENCES workflow_definition (id) ON DELETE CASCADE,
    version_no          INTEGER NOT NULL CHECK (version_no > 0),
    status              TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','retired')),
    based_on_version_id INTEGER REFERENCES workflow_version (id) ON DELETE SET NULL,
    notes               TEXT,
    published_at        TEXT,
    created_at          TEXT NOT NULL,
    UNIQUE (definition_id, version_no),
    CHECK ((status = 'draft') = (published_at IS NULL) OR status = 'retired')
) STRICT;
CREATE UNIQUE INDEX ux_workflow_one_draft ON workflow_version (definition_id) WHERE status = 'draft';
CREATE TRIGGER workflow_version_lifecycle BEFORE UPDATE ON workflow_version
BEGIN
    SELECT RAISE(ABORT, 'version_immutable') WHERE OLD.status = 'retired';
    SELECT RAISE(ABORT, 'version_bad_transition') WHERE OLD.status = 'draft' AND NEW.status = 'retired';
    SELECT RAISE(ABORT, 'version_bad_transition') WHERE OLD.status = 'published' AND NEW.status = 'draft';
    SELECT RAISE(ABORT, 'version_immutable') WHERE OLD.status = 'published' AND NOT (
        NEW.definition_id = OLD.definition_id AND NEW.version_no = OLD.version_no
        AND NEW.based_on_version_id IS OLD.based_on_version_id AND NEW.published_at IS OLD.published_at);
END;
CREATE TRIGGER workflow_version_no_delete BEFORE DELETE ON workflow_version
WHEN OLD.status <> 'draft'
BEGIN SELECT RAISE(ABORT, 'version_immutable'); END;

CREATE TABLE stage_def (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                 TEXT NOT NULL UNIQUE,
    version_id          INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE CASCADE,
    stage_key           TEXT NOT NULL CHECK (stage_key GLOB '[a-z][a-z0-9_]*'),
    name                TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description         TEXT,
    position            INTEGER NOT NULL DEFAULT 0,
    is_optional         INTEGER NOT NULL DEFAULT 0 CHECK (is_optional IN (0, 1)),
    is_initial          INTEGER NOT NULL DEFAULT 0 CHECK (is_initial IN (0, 1)),
    is_terminal         INTEGER NOT NULL DEFAULT 0 CHECK (is_terminal IN (0, 1)),
    duration_days       INTEGER CHECK (duration_days IS NULL OR duration_days >= 0),
    duration_basis      TEXT NOT NULL DEFAULT 'calendar' CHECK (duration_basis IN ('calendar','workdays')),
    owner_label         TEXT,
    reviewer_label      TEXT,
    entry_criteria      TEXT,
    exit_criteria       TEXT,
    require_steps_done  INTEGER NOT NULL DEFAULT 0 CHECK (require_steps_done IN (0, 1)),
    color               TEXT,
    UNIQUE (version_id, stage_key)
) STRICT;
CREATE INDEX ix_stage_def_version ON stage_def (version_id, position);
CREATE UNIQUE INDEX ux_stage_def_initial ON stage_def (version_id) WHERE is_initial = 1;

CREATE TABLE stage_required_field (
    stage_id INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE CASCADE,
    field_id INTEGER NOT NULL REFERENCES field_definition (id) ON DELETE RESTRICT,
    PRIMARY KEY (stage_id, field_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE transition_def (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    uid           TEXT NOT NULL UNIQUE,
    version_id    INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE CASCADE,
    from_stage_id INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE CASCADE,
    to_stage_id   INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('advance','skip','branch','rework','reopen')),
    label         TEXT,
    requires_reason INTEGER NOT NULL DEFAULT 0 CHECK (requires_reason IN (0, 1)),
    position      INTEGER NOT NULL DEFAULT 0,
    UNIQUE (from_stage_id, to_stage_id, kind)
) STRICT;
CREATE TRIGGER transition_def_same_version_ins BEFORE INSERT ON transition_def
BEGIN
    SELECT RAISE(ABORT, 'transition_version_mismatch') WHERE
        (SELECT version_id FROM stage_def WHERE id = NEW.from_stage_id) <> NEW.version_id
        OR (SELECT version_id FROM stage_def WHERE id = NEW.to_stage_id) <> NEW.version_id;
END;
CREATE TRIGGER transition_def_same_version_upd BEFORE UPDATE ON transition_def
BEGIN
    SELECT RAISE(ABORT, 'transition_version_mismatch') WHERE
        (SELECT version_id FROM stage_def WHERE id = NEW.from_stage_id) <> NEW.version_id
        OR (SELECT version_id FROM stage_def WHERE id = NEW.to_stage_id) <> NEW.version_id;
END;

CREATE TABLE gate_def (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    uid            TEXT NOT NULL UNIQUE,
    version_id     INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE CASCADE,
    stage_id       INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE CASCADE,
    kind           TEXT NOT NULL CHECK (kind IN ('approval','checklist','deliverable')),
    applies_on     TEXT NOT NULL DEFAULT 'exit' CHECK (applies_on IN ('entry','exit')),
    name           TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description    TEXT,
    allow_override INTEGER NOT NULL DEFAULT 0 CHECK (allow_override IN (0, 1)),
    approver_label TEXT,
    position       INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX ix_gate_def_stage ON gate_def (stage_id, position);

CREATE TABLE deliverable_def (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    version_id  INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE CASCADE,
    stage_id    INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE CASCADE,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT,
    required    INTEGER NOT NULL DEFAULT 1 CHECK (required IN (0, 1)),
    position    INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX ix_deliverable_def_stage ON deliverable_def (stage_id, position);

CREATE TABLE step_template (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    version_id  INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE CASCADE,
    stage_id    INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE CASCADE,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT,
    weight      REAL CHECK (weight IS NULL OR weight > 0),
    position    INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX ix_step_template_stage ON step_template (stage_id, position);
"""
    + _immutability_triggers()
    + """

-- ------------------------------------------------------------------ instances (pinned to a published version)
CREATE TABLE workflow_instance (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    uid        TEXT NOT NULL UNIQUE,
    task_id    INTEGER REFERENCES task (id) ON DELETE RESTRICT,
    project_id INTEGER REFERENCES project (id) ON DELETE RESTRICT,
    version_id INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE RESTRICT,
    status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','on_hold','completed','cancelled')),
    started_at TEXT NOT NULL,
    ended_at   TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK ((task_id IS NULL) + (project_id IS NULL) = 1)
) STRICT;
CREATE UNIQUE INDEX ux_workflow_instance_task ON workflow_instance (task_id) WHERE task_id IS NOT NULL;
CREATE UNIQUE INDEX ux_workflow_instance_project ON workflow_instance (project_id) WHERE project_id IS NOT NULL;
CREATE INDEX ix_workflow_instance_version ON workflow_instance (version_id);
CREATE TRIGGER workflow_instance_published_only BEFORE INSERT ON workflow_instance
BEGIN
    SELECT RAISE(ABORT, 'version_not_published')
    WHERE (SELECT status FROM workflow_version WHERE id = NEW.version_id) <> 'published';
END;

CREATE TABLE workflow_migration (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id     INTEGER NOT NULL REFERENCES workflow_instance (id) ON DELETE RESTRICT,
    from_version_id INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE RESTRICT,
    to_version_id   INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE RESTRICT,
    applied_at      TEXT NOT NULL,
    actor_label     TEXT NOT NULL,
    plan_json       TEXT NOT NULL CHECK (json_valid(plan_json))
) STRICT;
CREATE TRIGGER workflow_migration_no_update BEFORE UPDATE ON workflow_migration
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;
CREATE TRIGGER workflow_migration_no_delete BEFORE DELETE ON workflow_migration
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;
CREATE TRIGGER workflow_instance_version_change BEFORE UPDATE OF version_id ON workflow_instance
WHEN NEW.version_id <> OLD.version_id
BEGIN
    SELECT RAISE(ABORT, 'migration_required') WHERE NOT EXISTS (
        SELECT 1 FROM workflow_migration m
        WHERE m.instance_id = NEW.id AND m.from_version_id = OLD.version_id AND m.to_version_id = NEW.version_id);
    SELECT RAISE(ABORT, 'version_not_published')
    WHERE (SELECT status FROM workflow_version WHERE id = NEW.version_id) <> 'published';
END;

CREATE TABLE stage_instance (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                TEXT NOT NULL UNIQUE,
    instance_id        INTEGER NOT NULL REFERENCES workflow_instance (id) ON DELETE CASCADE,
    stage_def_id       INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE RESTRICT,
    stage_key          TEXT NOT NULL,
    visit_no           INTEGER NOT NULL DEFAULT 1 CHECK (visit_no > 0),
    status             TEXT NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending','active','completed','skipped','returned','superseded')),
    owner_person_id    INTEGER REFERENCES person (id) ON DELETE SET NULL,
    planned_start      TEXT CHECK (planned_start IS NULL OR date(planned_start) IS planned_start),
    planned_due        TEXT CHECK (planned_due IS NULL OR date(planned_due) IS planned_due),
    started_at         TEXT,
    completed_at       TEXT,
    notes              TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    UNIQUE (instance_id, stage_key, visit_no)
) STRICT;
CREATE UNIQUE INDEX ux_stage_instance_active ON stage_instance (instance_id) WHERE status = 'active';
CREATE INDEX ix_stage_instance_def ON stage_instance (stage_def_id);
CREATE TRIGGER stage_instance_same_version_ins BEFORE INSERT ON stage_instance
BEGIN
    SELECT RAISE(ABORT, 'stage_version_mismatch')
    WHERE (SELECT version_id FROM stage_def WHERE id = NEW.stage_def_id)
       <> (SELECT version_id FROM workflow_instance WHERE id = NEW.instance_id);
END;
CREATE TRIGGER stage_instance_same_version_upd BEFORE UPDATE OF stage_def_id ON stage_instance
BEGIN
    SELECT RAISE(ABORT, 'stage_version_mismatch')
    WHERE (SELECT version_id FROM stage_def WHERE id = NEW.stage_def_id)
       <> (SELECT version_id FROM workflow_instance WHERE id = NEW.instance_id);
END;

CREATE TABLE transition_event (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id         INTEGER NOT NULL REFERENCES workflow_instance (id) ON DELETE RESTRICT,
    from_stage_key      TEXT,
    to_stage_key        TEXT,
    kind                TEXT NOT NULL CHECK (kind IN
                          ('start','advance','skip','branch','rework','reopen','hold','resume','complete','cancel')),
    occurred_at         TEXT NOT NULL,
    actor_label         TEXT NOT NULL,
    reason              TEXT,
    overrides_json      TEXT CHECK (overrides_json IS NULL OR json_valid(overrides_json))
) STRICT;
CREATE INDEX ix_transition_event_instance ON transition_event (instance_id, occurred_at);
CREATE TRIGGER transition_event_no_update BEFORE UPDATE ON transition_event
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;
CREATE TRIGGER transition_event_no_delete BEFORE DELETE ON transition_event
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;

CREATE TABLE gate_decision (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    uid               TEXT NOT NULL UNIQUE,
    stage_instance_id INTEGER NOT NULL REFERENCES stage_instance (id) ON DELETE RESTRICT,
    gate_def_id       INTEGER NOT NULL REFERENCES gate_def (id) ON DELETE RESTRICT,
    decision          TEXT NOT NULL CHECK (decision IN ('satisfied','approved','rejected','revoked','overridden')),
    decided_at        TEXT NOT NULL,
    actor_label       TEXT NOT NULL,
    comment           TEXT,
    override_reason   TEXT,
    CHECK (decision <> 'overridden' OR (override_reason IS NOT NULL AND length(trim(override_reason)) > 0))
) STRICT;
CREATE INDEX ix_gate_decision_stage ON gate_decision (stage_instance_id, gate_def_id, id);
CREATE TRIGGER gate_decision_override_allowed BEFORE INSERT ON gate_decision
WHEN NEW.decision = 'overridden'
BEGIN
    SELECT RAISE(ABORT, 'override_not_allowed')
    WHERE (SELECT allow_override FROM gate_def WHERE id = NEW.gate_def_id) <> 1;
END;
CREATE TRIGGER gate_decision_no_update BEFORE UPDATE ON gate_decision
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;
CREATE TRIGGER gate_decision_no_delete BEFORE DELETE ON gate_decision
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;

CREATE TABLE deliverable_instance (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                   TEXT NOT NULL UNIQUE,
    stage_instance_id     INTEGER NOT NULL REFERENCES stage_instance (id) ON DELETE CASCADE,
    deliverable_def_id    INTEGER NOT NULL REFERENCES deliverable_def (id) ON DELETE RESTRICT,
    status                TEXT NOT NULL DEFAULT 'missing' CHECK (status IN ('missing','draft','submitted','accepted','na')),
    version_label         TEXT,
    owner_person_id       INTEGER REFERENCES person (id) ON DELETE SET NULL,
    due_date              TEXT CHECK (due_date IS NULL OR date(due_date) IS due_date),
    resource_id           INTEGER,                      -- references resource(id) once storage exists (phase 3)
    notes                 TEXT,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    UNIQUE (stage_instance_id, deliverable_def_id)
) STRICT;
"""
)
