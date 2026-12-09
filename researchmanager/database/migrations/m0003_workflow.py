"""m0003: generic workflow engine tables - definitions, immutable published versions, pinned instances, history.

* A *definition* has numbered *versions* (draft -> published -> retired). Exactly one draft per definition.
  A version is always INSERTed as a draft (children are added, then it is published by UPDATE); published and retired
  versions are immutable (triggers on the version row and on every child table).
* ``stage_key`` is stable across versions; instances record it (and the database checks it against the stage
  definition) so history survives template edits.
* An *instance* pins one published version. Changing the pinned version requires a ``workflow_migration`` row, and
  that row is validated against the instance (it must start at the pinned version, change it, stay inside one
  definition and end at a published version). The licence is the instance's LATEST row: an older row that already
  licensed a move cannot license the same move again (v1 -> v2 -> v1 -> v2 needs three rows).
* Transition events, gate decisions and migrations are append-only, validated on the way in (real UTC moment, a
  real accountable actor). Elapsed time never changes a stage.
* ``step_template.weight`` is positive and finite with NO 1e15 bound (``finite_positive_any``): the definition service
  and the import/export accept the whole finite float range and their tests pin it. The weight of a running ``step``
  (m0002) is bounded below 1e15 (pinned too), so the two bounds CANNOT be made equal without breaking one set of pins
  (``tests/test_schema_hardening_limits.py`` lists them): the engine that instantiates templates must scale the
  weights of a stage (they are relative) or refuse a template whose weights it cannot represent. No engine writes
  instances yet.
* Every ``id`` is positive and frozen (see m0002). The definition children and ``workflow_version`` carry the rule in
  their lock trigger (``id_immutable`` last, so a published row still says ``version_immutable``).
* The cross-row triggers are NULL-safe on purpose (a missing parent is the foreign key's refusal, with its own message),
  which ``PRAGMA defer_foreign_keys=ON`` can exploit by creating the parent later in the same transaction. Every parent
  table therefore re-checks, after its own INSERT, the children that already name it (``*_late_refs`` triggers, see
  ``_late_parent_checks``): constant-cost index probes that find nothing unless a foreign key was deferred.
* Workflow rework loops are valid ``transition_def`` rows; scheduling-dependency cycles (task_dependency) are not.
* Several triggers share one body on purpose (version lock, then same-version check, then REPLACE guard): SQLite
  does not define the order in which two triggers of the same event fire, and the message of a refusal should not
  depend on it. ``INSERT OR REPLACE`` deletes the conflicting row first and fires DELETE triggers only with
  ``recursive_triggers=ON``; every immutable/append-only table therefore also refuses, in its BEFORE INSERT trigger,
  an insert that would replace a locked row (see ``sqlparts.append_only``).
"""

from researchmanager.database.migrations.sqlparts import append_only, expand, freeze_id

VERSION = 3
NAME = "workflow"

_CHILDREN = ("stage_def", "transition_def", "gate_def", "deliverable_def", "step_template")
_STAGE_CHILDREN = ("gate_def", "deliverable_def", "step_template")  # carry stage_id + a redundant version_id


def _status(version_ref: str) -> str:
    return f"(SELECT status FROM workflow_version WHERE id = {version_ref})"


def _mismatch(table: str, row: str) -> str:
    """The child's declared ``version_id`` must be the version of the stage(s) it hangs off."""
    if table == "transition_def":
        return (
            "    SELECT RAISE(ABORT, 'transition_version_mismatch') WHERE\n"
            f"        (SELECT version_id FROM stage_def WHERE id = {row}.from_stage_id) <> {row}.version_id\n"
            f"        OR (SELECT version_id FROM stage_def WHERE id = {row}.to_stage_id) <> {row}.version_id;\n"
        )
    if table in _STAGE_CHILDREN:
        return (
            "    SELECT RAISE(ABORT, 'child_version_mismatch')\n"
            f"        WHERE (SELECT version_id FROM stage_def WHERE id = {row}.stage_id) <> {row}.version_id;\n"
        )
    return ""


def _immutability_triggers() -> str:
    out = []
    for table in _CHILDREN:
        out.append(
            f"""
CREATE TRIGGER {table}_version_locked_ins BEFORE INSERT ON {table}
BEGIN
    SELECT RAISE(ABORT, 'version_immutable') WHERE {_status("NEW.version_id")} <> 'draft';
{_mismatch(table, "NEW")}    SELECT RAISE(ABORT, 'version_immutable') WHERE NEW.id > 0 AND EXISTS (
        SELECT 1 FROM {table} x JOIN workflow_version v ON v.id = x.version_id
        WHERE x.id = NEW.id AND v.status <> 'draft');
    SELECT RAISE(ABORT, 'UNIQUE constraint failed: {table}.uid') WHERE EXISTS (
        SELECT 1 FROM {table} x JOIN workflow_version v ON v.id = x.version_id
        WHERE x.uid = NEW.uid AND v.status <> 'draft');
END;
CREATE TRIGGER {table}_version_locked_upd BEFORE UPDATE ON {table}
BEGIN
    SELECT RAISE(ABORT, 'version_immutable')
    WHERE {_status("OLD.version_id")} <> 'draft' OR {_status("NEW.version_id")} <> 'draft';
{_mismatch(table, "NEW")}{
    "    SELECT RAISE(ABORT, 'stage_version_immutable') WHERE NEW.version_id IS NOT OLD.version_id;" + chr(10)
    if table == "stage_def" else ""
}    SELECT RAISE(ABORT, 'id_immutable') WHERE NEW.id IS NOT OLD.id;
END;
CREATE TRIGGER {table}_version_locked_del BEFORE DELETE ON {table}
BEGIN
    SELECT RAISE(ABORT, 'version_immutable') WHERE {_status("OLD.version_id")} <> 'draft';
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


# A workflow_migration row may only be written for an instance that exists and for two versions that exist (a missing
# reference is the foreign key's refusal, not ours).
_MIGRATION_READY = (
    "EXISTS (SELECT 1 FROM workflow_instance WHERE id = NEW.instance_id)"
    " AND EXISTS (SELECT 1 FROM workflow_version WHERE id = NEW.from_version_id)"
    " AND EXISTS (SELECT 1 FROM workflow_version WHERE id = NEW.to_version_id)"
)

def _late_parent_checks() -> str:
    """Cross-row rules, enforced from BOTH sides.

    The triggers that compare a child with its parent (``child_version_mismatch``, ``stage_version_mismatch``,
    ``override_not_allowed``, ``gate_stage_mismatch``, ``version_not_published``, ``based_on_mismatch``...) are NULL-safe
    on purpose: a parent that does not exist is the foreign key's refusal, with its own message. Under
    ``PRAGMA defer_foreign_keys=ON`` the parent can be created LATER in the same transaction, after the comparison
    already passed. So every parent table also checks, once, the children that name it before it existed. The
    lookups are index probes (constant cost) and find nothing unless a foreign key was deferred; ids never change
    (``id_frozen``), so a parent can only appear by an INSERT and these triggers see every case."""
    return """
CREATE TRIGGER stage_def_late_refs AFTER INSERT ON stage_def
BEGIN
    SELECT RAISE(ABORT, 'child_version_mismatch') WHERE
           EXISTS (SELECT 1 FROM gate_def WHERE stage_id = NEW.id AND version_id <> NEW.version_id)
        OR EXISTS (SELECT 1 FROM deliverable_def WHERE stage_id = NEW.id AND version_id <> NEW.version_id)
        OR EXISTS (SELECT 1 FROM step_template WHERE stage_id = NEW.id AND version_id <> NEW.version_id);
    SELECT RAISE(ABORT, 'transition_version_mismatch') WHERE
           EXISTS (SELECT 1 FROM transition_def WHERE from_stage_id = NEW.id AND version_id <> NEW.version_id)
        OR EXISTS (SELECT 1 FROM transition_def WHERE to_stage_id = NEW.id AND version_id <> NEW.version_id);
    SELECT RAISE(ABORT, 'stage_version_mismatch') WHERE EXISTS (
        SELECT 1 FROM stage_instance si JOIN workflow_instance i ON i.id = si.instance_id
        WHERE si.stage_def_id = NEW.id AND i.version_id <> NEW.version_id);
    SELECT RAISE(ABORT, 'stage_key_mismatch') WHERE EXISTS (
        SELECT 1 FROM stage_instance WHERE stage_def_id = NEW.id AND stage_key <> NEW.stage_key);
END;
CREATE TRIGGER workflow_version_late_refs AFTER INSERT ON workflow_version
BEGIN
    SELECT RAISE(ABORT, 'version_not_published') WHERE
           EXISTS (SELECT 1 FROM workflow_instance WHERE version_id = NEW.id)
        OR EXISTS (SELECT 1 FROM workflow_migration WHERE from_version_id = NEW.id)
        OR EXISTS (SELECT 1 FROM workflow_migration WHERE to_version_id = NEW.id);
    SELECT RAISE(ABORT, 'based_on_mismatch') WHERE EXISTS (
        SELECT 1 FROM workflow_version WHERE based_on_version_id = NEW.id AND definition_id <> NEW.definition_id);
END;
CREATE TRIGGER workflow_instance_late_refs AFTER INSERT ON workflow_instance
BEGIN
    SELECT RAISE(ABORT, 'stage_version_mismatch') WHERE EXISTS (
        SELECT 1 FROM stage_instance si JOIN stage_def s ON s.id = si.stage_def_id
        WHERE si.instance_id = NEW.id AND s.version_id <> NEW.version_id);
    SELECT RAISE(ABORT, 'migration_not_current') WHERE EXISTS (
        SELECT 1 FROM workflow_migration WHERE instance_id = NEW.id);
END;
CREATE TRIGGER stage_instance_late_refs AFTER INSERT ON stage_instance
BEGIN
    SELECT RAISE(ABORT, 'gate_stage_mismatch') WHERE EXISTS (
        SELECT 1 FROM gate_decision d JOIN gate_def g ON g.id = d.gate_def_id
        WHERE d.stage_instance_id = NEW.id AND g.stage_id <> NEW.stage_def_id);
    SELECT RAISE(ABORT, 'deliverable_stage_mismatch') WHERE EXISTS (
        SELECT 1 FROM deliverable_instance di JOIN deliverable_def dd ON dd.id = di.deliverable_def_id
        WHERE di.stage_instance_id = NEW.id AND dd.stage_id <> NEW.stage_def_id);
END;
CREATE TRIGGER gate_def_late_refs AFTER INSERT ON gate_def
BEGIN
    SELECT RAISE(ABORT, 'override_not_allowed') WHERE NEW.allow_override <> 1 AND EXISTS (
        SELECT 1 FROM gate_decision WHERE gate_def_id = NEW.id AND decision = 'overridden');
    SELECT RAISE(ABORT, 'gate_stage_mismatch') WHERE EXISTS (
        SELECT 1 FROM gate_decision d JOIN stage_instance si ON si.id = d.stage_instance_id
        WHERE d.gate_def_id = NEW.id AND si.stage_def_id <> NEW.stage_id);
END;
CREATE TRIGGER deliverable_def_late_refs AFTER INSERT ON deliverable_def
BEGIN
    SELECT RAISE(ABORT, 'deliverable_stage_mismatch') WHERE EXISTS (
        SELECT 1 FROM deliverable_instance di JOIN stage_instance si ON si.id = di.stage_instance_id
        WHERE di.deliverable_def_id = NEW.id AND si.stage_def_id <> NEW.stage_id);
END;"""


# Tables whose ``id`` is frozen by a stand-alone trigger. The lock triggers of the definition children and of
# workflow_version carry the same rule inside their own body (so the message of a refusal never depends on the order of
# two triggers); the append-only tables refuse every UPDATE already.
FROZEN_ID_TABLES = ("workflow_definition", "workflow_instance", "stage_instance", "deliverable_instance")

SQL = expand(
    """
CREATE TABLE workflow_definition (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (<<nonblank name>>),
    name_norm   TEXT NOT NULL,
    description TEXT,
    is_builtin  INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0, 1)),
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_workflow_definition_name ON workflow_definition (name_norm) WHERE archived_at IS NULL;

-- A work type's default process is a preference, not history: deleting the definition clears it.
ALTER TABLE work_type ADD COLUMN default_workflow_id INTEGER REFERENCES workflow_definition (id) ON DELETE SET NULL;

CREATE TABLE workflow_version (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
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
CREATE INDEX ix_workflow_version_based_on ON workflow_version (based_on_version_id);
-- A version is born a draft. Published/retired rows are never replaced (a REPLACE conflict on the id, the uid or
-- (definition_id, version_no) with a non-draft row is refused); drafts are freely editable and replaceable.
CREATE TRIGGER workflow_version_insert_guard BEFORE INSERT ON workflow_version
BEGIN
    SELECT RAISE(ABORT, 'version_bad_transition') WHERE NEW.status <> 'draft';
    SELECT RAISE(ABORT, 'based_on_mismatch') WHERE NEW.based_on_version_id IS NOT NULL
        AND (SELECT definition_id FROM workflow_version WHERE id = NEW.based_on_version_id) <> NEW.definition_id;
    SELECT RAISE(ABORT, 'version_immutable')
        WHERE NEW.id > 0 AND EXISTS (SELECT 1 FROM workflow_version WHERE id = NEW.id AND status <> 'draft');
    SELECT RAISE(ABORT, 'UNIQUE constraint failed: workflow_version.uid')
        WHERE EXISTS (SELECT 1 FROM workflow_version WHERE uid = NEW.uid AND status <> 'draft');
    SELECT RAISE(ABORT, 'UNIQUE constraint failed: workflow_version.definition_id, workflow_version.version_no')
        WHERE EXISTS (SELECT 1 FROM workflow_version
                      WHERE definition_id = NEW.definition_id AND version_no = NEW.version_no AND status <> 'draft');
END;
CREATE TRIGGER workflow_version_lifecycle BEFORE UPDATE ON workflow_version
BEGIN
    SELECT RAISE(ABORT, 'version_immutable') WHERE OLD.status = 'retired';
    SELECT RAISE(ABORT, 'id_immutable') WHERE NEW.id IS NOT OLD.id;
    SELECT RAISE(ABORT, 'version_bad_transition') WHERE OLD.status = 'draft' AND NEW.status = 'retired';
    SELECT RAISE(ABORT, 'version_bad_transition') WHERE OLD.status = 'published' AND NEW.status = 'draft';
    SELECT RAISE(ABORT, 'version_immutable') WHERE OLD.status = 'published' AND NOT (
        NEW.definition_id = OLD.definition_id AND NEW.version_no = OLD.version_no
        AND NEW.based_on_version_id IS OLD.based_on_version_id AND NEW.published_at IS OLD.published_at
        AND NEW.uid IS OLD.uid AND NEW.created_at IS OLD.created_at);
    SELECT RAISE(ABORT, 'based_on_mismatch') WHERE NEW.based_on_version_id IS NOT NULL
        AND (SELECT definition_id FROM workflow_version WHERE id = NEW.based_on_version_id) <> NEW.definition_id;
END;
CREATE TRIGGER workflow_version_no_delete BEFORE DELETE ON workflow_version
WHEN OLD.status <> 'draft'
BEGIN SELECT RAISE(ABORT, 'version_immutable'); END;

CREATE TABLE stage_def (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid                 TEXT NOT NULL UNIQUE,
    version_id          INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE CASCADE,
    stage_key           TEXT NOT NULL CHECK (<<machine_key stage_key>>),
    name                TEXT NOT NULL CHECK (<<nonblank name>>),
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
    id            INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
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
CREATE INDEX ix_transition_def_to ON transition_def (to_stage_id);

CREATE TABLE gate_def (
    id             INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid            TEXT NOT NULL UNIQUE,
    version_id     INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE CASCADE,
    stage_id       INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE CASCADE,
    kind           TEXT NOT NULL CHECK (kind IN ('approval','checklist','deliverable')),
    applies_on     TEXT NOT NULL DEFAULT 'exit' CHECK (applies_on IN ('entry','exit')),
    name           TEXT NOT NULL CHECK (<<nonblank name>>),
    description    TEXT,
    allow_override INTEGER NOT NULL DEFAULT 0 CHECK (allow_override IN (0, 1)),
    approver_label TEXT,
    position       INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX ix_gate_def_stage ON gate_def (stage_id, position);

CREATE TABLE deliverable_def (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid         TEXT NOT NULL UNIQUE,
    version_id  INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE CASCADE,
    stage_id    INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE CASCADE,
    name        TEXT NOT NULL CHECK (<<nonblank name>>),
    description TEXT,
    required    INTEGER NOT NULL DEFAULT 1 CHECK (required IN (0, 1)),
    position    INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX ix_deliverable_def_stage ON deliverable_def (stage_id, position);

CREATE TABLE step_template (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid         TEXT NOT NULL UNIQUE,
    version_id  INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE CASCADE,
    stage_id    INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE CASCADE,
    name        TEXT NOT NULL CHECK (<<nonblank name>>),
    description TEXT,
    weight      REAL CHECK (<<finite_positive_any weight>>),
    position    INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX ix_step_template_stage ON step_template (stage_id, position);
"""
    + _immutability_triggers()
    + """

-- ------------------------------------------------------------------ instances (pinned to a published version)
CREATE TABLE workflow_instance (
    id         INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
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
-- Pins a published version only (a version that does not exist yet is a foreign-key matter, and the
-- ``workflow_version_late_refs`` trigger refuses it when it appears later in the same transaction). An INSERT OR REPLACE
-- onto an explicit id of an existing instance would re-pin it without a migration row (delete + insert), so that is
-- refused. The uid / task / project clashes are left to SQLite on purpose: ``INSERT OR IGNORE`` and ``ON CONFLICT DO
-- NOTHING`` must keep their meaning (a trigger cannot see the clause), a plain duplicate still reads "UNIQUE
-- constraint failed: workflow_instance.task_id", and a REPLACE that deletes an instance with history is stopped by
-- the RESTRICT keys of its events and migrations.
CREATE TRIGGER workflow_instance_published_only BEFORE INSERT ON workflow_instance
BEGIN
    SELECT RAISE(ABORT, 'version_not_published')
    WHERE (SELECT status FROM workflow_version WHERE id = NEW.version_id) <> 'published';
    SELECT RAISE(ABORT, 'UNIQUE constraint failed: workflow_instance.id')
        WHERE NEW.id > 0 AND EXISTS (SELECT 1 FROM workflow_instance WHERE id = NEW.id);
END;

CREATE TABLE workflow_migration (
    id              INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    instance_id     INTEGER NOT NULL REFERENCES workflow_instance (id) ON DELETE RESTRICT,
    from_version_id INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE RESTRICT,
    to_version_id   INTEGER NOT NULL REFERENCES workflow_version (id) ON DELETE RESTRICT,
    applied_at      TEXT NOT NULL CHECK (<<timestamp applied_at>>),
    actor_label     TEXT NOT NULL CHECK (<<nonblank actor_label>>),
    plan_json       TEXT NOT NULL CHECK (<<json_object plan_json>>)
) STRICT;
CREATE INDEX ix_workflow_migration_instance ON workflow_migration (instance_id, id);
CREATE INDEX ix_workflow_migration_from ON workflow_migration (from_version_id);
CREATE INDEX ix_workflow_migration_to ON workflow_migration (to_version_id);
"""
    + append_only("workflow_migration", "history_append_only")
    + """
-- A migration row is the licence to move an instance's pin, so it must describe a real move: it starts at the
-- version the instance is on now, it changes version, both versions belong to one definition, the target is published.
CREATE TRIGGER workflow_migration_valid BEFORE INSERT ON workflow_migration
BEGIN
    SELECT RAISE(ABORT, 'migration_not_current') WHERE """
    + _MIGRATION_READY
    + """
        AND NEW.from_version_id <> (SELECT version_id FROM workflow_instance WHERE id = NEW.instance_id);
    SELECT RAISE(ABORT, 'migration_noop') WHERE """
    + _MIGRATION_READY
    + """
        AND NEW.to_version_id = NEW.from_version_id;
    SELECT RAISE(ABORT, 'migration_definition_mismatch') WHERE """
    + _MIGRATION_READY
    + """
        AND (SELECT definition_id FROM workflow_version WHERE id = NEW.from_version_id)
            <> (SELECT definition_id FROM workflow_version WHERE id = NEW.to_version_id);
    SELECT RAISE(ABORT, 'version_not_published') WHERE """
    + _MIGRATION_READY
    + """
        AND (SELECT status FROM workflow_version WHERE id = NEW.to_version_id) <> 'published';
END;
-- The licence is the LATEST migration row of the instance: an older row that already licensed a move (v1 -> v2 -> v1
-- leaves two rows) must not license the same move a second time, or the history would under-report the re-pins.
CREATE TRIGGER workflow_instance_version_change BEFORE UPDATE OF version_id ON workflow_instance
WHEN NEW.version_id <> OLD.version_id
BEGIN
    SELECT RAISE(ABORT, 'migration_required') WHERE NOT EXISTS (
        SELECT 1 FROM (
            SELECT from_version_id, to_version_id FROM workflow_migration
            WHERE instance_id = NEW.id ORDER BY id DESC LIMIT 1
        ) m
        WHERE m.from_version_id = OLD.version_id AND m.to_version_id = NEW.version_id);
    SELECT RAISE(ABORT, 'version_not_published')
    WHERE (SELECT status FROM workflow_version WHERE id = NEW.version_id) <> 'published';
END;

CREATE TABLE stage_instance (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid                TEXT NOT NULL UNIQUE,
    instance_id        INTEGER NOT NULL REFERENCES workflow_instance (id) ON DELETE CASCADE,
    stage_def_id       INTEGER NOT NULL REFERENCES stage_def (id) ON DELETE RESTRICT,
    stage_key          TEXT NOT NULL CHECK (<<machine_key stage_key>>),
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
-- The stage must belong to the version the instance is pinned to, and the redundant ``stage_key`` must be the key
-- of that stage (transition events, reports and migrations identify a stage by it). A missing stage/instance is the
-- foreign key's refusal, hence the NULL-safe ``<>`` comparisons.
CREATE TRIGGER stage_instance_same_version_ins BEFORE INSERT ON stage_instance
BEGIN
    SELECT RAISE(ABORT, 'stage_version_mismatch')
    WHERE (SELECT version_id FROM stage_def WHERE id = NEW.stage_def_id)
       <> (SELECT version_id FROM workflow_instance WHERE id = NEW.instance_id);
    SELECT RAISE(ABORT, 'stage_key_mismatch')
    WHERE NEW.stage_key <> (SELECT stage_key FROM stage_def WHERE id = NEW.stage_def_id);
END;
CREATE TRIGGER stage_instance_same_version_upd BEFORE UPDATE OF stage_def_id, instance_id, stage_key ON stage_instance
BEGIN
    SELECT RAISE(ABORT, 'stage_version_mismatch')
    WHERE (SELECT version_id FROM stage_def WHERE id = NEW.stage_def_id)
       <> (SELECT version_id FROM workflow_instance WHERE id = NEW.instance_id);
    SELECT RAISE(ABORT, 'stage_key_mismatch')
    WHERE NEW.stage_key <> (SELECT stage_key FROM stage_def WHERE id = NEW.stage_def_id);
END;

CREATE TABLE transition_event (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    instance_id         INTEGER NOT NULL REFERENCES workflow_instance (id) ON DELETE RESTRICT,
    from_stage_key      TEXT CHECK (<<machine_key_or_null from_stage_key>>),
    to_stage_key        TEXT CHECK (<<machine_key_or_null to_stage_key>>),
    kind                TEXT NOT NULL CHECK (kind IN
                          ('start','advance','skip','branch','rework','reopen','hold','resume','complete','cancel')),
    occurred_at         TEXT NOT NULL CHECK (<<timestamp occurred_at>>),
    actor_label         TEXT NOT NULL CHECK (<<nonblank actor_label>>),
    reason              TEXT,
    overrides_json      TEXT CHECK (<<json_text_or_null overrides_json>>)
) STRICT;
CREATE INDEX ix_transition_event_instance ON transition_event (instance_id, occurred_at);
"""
    + append_only("transition_event", "history_append_only")
    + """

CREATE TABLE gate_decision (
    id                INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid               TEXT NOT NULL UNIQUE,
    stage_instance_id INTEGER NOT NULL REFERENCES stage_instance (id) ON DELETE RESTRICT,
    gate_def_id       INTEGER NOT NULL REFERENCES gate_def (id) ON DELETE RESTRICT,
    decision          TEXT NOT NULL CHECK (decision IN ('satisfied','approved','rejected','revoked','overridden')),
    decided_at        TEXT NOT NULL CHECK (<<timestamp decided_at>>),
    actor_label       TEXT NOT NULL CHECK (<<nonblank actor_label>>),
    comment           TEXT,
    override_reason   TEXT,
    CHECK (decision <> 'overridden' OR (override_reason IS NOT NULL AND <<nonblank override_reason>>))
) STRICT;
CREATE INDEX ix_gate_decision_stage ON gate_decision (stage_instance_id, gate_def_id, id);
CREATE INDEX ix_gate_decision_gate ON gate_decision (gate_def_id);
CREATE TRIGGER gate_decision_override_allowed BEFORE INSERT ON gate_decision
WHEN NEW.decision = 'overridden'
BEGIN
    SELECT RAISE(ABORT, 'override_not_allowed')
    WHERE (SELECT allow_override FROM gate_def WHERE id = NEW.gate_def_id) <> 1;
END;
-- The gate must be one of the gates of the decided stage instance's stage. AFTER INSERT: the more specific CHECK /
-- override messages and the foreign keys' refusals of malformed rows come first (a NULL lookup never fires it).
CREATE TRIGGER gate_decision_stage_match AFTER INSERT ON gate_decision
WHEN (SELECT stage_id FROM gate_def WHERE id = NEW.gate_def_id)
  <> (SELECT stage_def_id FROM stage_instance WHERE id = NEW.stage_instance_id)
BEGIN SELECT RAISE(ABORT, 'gate_stage_mismatch'); END;
"""
    + append_only("gate_decision", "history_append_only", uid=True)
    + """

CREATE TABLE deliverable_instance (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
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
CREATE INDEX ix_deliverable_instance_def ON deliverable_instance (deliverable_def_id);
-- The deliverable must belong to the stage the stage instance is in.
CREATE TRIGGER deliverable_instance_stage_match_ins AFTER INSERT ON deliverable_instance
WHEN (SELECT stage_id FROM deliverable_def WHERE id = NEW.deliverable_def_id)
  <> (SELECT stage_def_id FROM stage_instance WHERE id = NEW.stage_instance_id)
BEGIN SELECT RAISE(ABORT, 'deliverable_stage_mismatch'); END;
CREATE TRIGGER deliverable_instance_stage_match_upd AFTER UPDATE OF stage_instance_id, deliverable_def_id
ON deliverable_instance
WHEN (SELECT stage_id FROM deliverable_def WHERE id = NEW.deliverable_def_id)
  <> (SELECT stage_def_id FROM stage_instance WHERE id = NEW.stage_instance_id)
BEGIN SELECT RAISE(ABORT, 'deliverable_stage_mismatch'); END;
"""
    + _late_parent_checks()
    + "".join(freeze_id(table) for table in FROZEN_ID_TABLES)
)
