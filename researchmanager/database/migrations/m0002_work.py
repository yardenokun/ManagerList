"""m0002: work model - people, classification, work types with typed custom fields, projects, tasks, steps.

Conventions (shared by every table):
* ``id INTEGER PRIMARY KEY AUTOINCREMENT`` (never reused) plus ``uid TEXT UNIQUE`` (stable, exportable identity).
* Dates are ``YYYY-MM-DD`` validated with ``date(x) IS x``; timestamps are UTC ISO-8601 text.
* ``archived_at`` is independent of the execution ``state`` so a restore brings back the previous state.
* Uniqueness among live rows uses partial unique indexes (``WHERE archived_at IS NULL``).
* ``*_norm`` columns hold ``rm_norm(text)`` (niqqud stripped, final letters folded, casefolded) for search/uniqueness;
  they are written by the services, never by generated columns (a generated column calling a user function would
  make the file unreadable for any tool that does not register ``rm_norm``).
* No hard-coded Hebrew data here: defaults are seeded by ``core/seed.py``.
* The SQL below is written with ``<<rule column>>`` tokens (``sqlparts.expand``): ``nonblank`` trims every Unicode
  whitespace character, not only U+0020, ``machine_key`` is a real identifier check, ``finite_*`` bound REAL values,
  ``json_object`` demands a top-level object, ``timestamp`` demands a canonical UTC moment.
* Machine keys (``field_definition.key``, ``field_choice.key``) are strict identifiers (``sqlparts.machine_key``). The
  services are deliberately stricter (at least two characters, see ``core/worktypes.py``); the database only
  guarantees the alphabet, so a one-letter key written by a trusted importer is legal while garbage never is.
* Every REAL quantity the progress engine adds up is finite and below 1e15 (``sqlparts.FINITE_LIMIT``); ``weight > 0``
  alone also accepts +Infinity.
* Every ``id`` is positive (``CHECK (id > 0)``) and never changes (``<table>_id_frozen``, ``sqlparts.freeze_id``): the
  history/comment rows name their task or project by a bare integer, and the cycle, lock and typed-value triggers
  identify rows by id, so a renumbering (plain, or a three-step swap under ``defer_foreign_keys``) would re-attribute
  history, orphan comments, build parent rings, re-pin a published version or retype stored values.
* Tables that are append-only or locked by trigger (audit_log, the histories, published versions and their children)
  also refuse EVERY ``INSERT`` whose id or uid already exists, whatever the conflict clause (``INSERT OR REPLACE``
  would otherwise delete and re-insert the row; ``connection.connect`` also turns ``recursive_triggers`` on so the
  DELETE triggers fire, but the guard must not depend on a pragma). ``CHECK (id > 0)`` is what makes the guard
  total: inside a BEFORE trigger an auto-assigned id reads as -1, so the guard can only test ``NEW.id > 0``.
* MUTABLE rows (``field_definition``, ``field_choice``, ``workflow_instance``, ``task``, ``project``...) are different:
  a BEFORE INSERT trigger receives the same ``NEW`` row for REPLACE, IGNORE, DO NOTHING and upsert, so a guard that
  refuses a uid / key / task clash also refuses ``INSERT OR IGNORE`` / ``ON CONFLICT DO NOTHING`` / upsert, the
  idempotent seed/import/repair idioms, which destroy nothing. Those tables keep only the explicit-id guard (ids are
  local, never part of idempotent SQL; the uid is the identity); uid / composite-key clashes read as SQLite's own
  "UNIQUE constraint failed" and are handled by the clause. A REPLACE of such a row is still refused where something
  depends on it, on every connection that has ``foreign_keys`` / ``recursive_triggers`` ON (all of the application's):
  the RESTRICT keys, ``field_choice_no_delete``, ``task_delete_has_history`` and ``project_delete_has_history`` fire
  for the row it deletes. What remains: a foreign tool with ``recursive_triggers`` OFF can REPLACE a task/project by
  uid (orphaning its history) or an unreferenced field/choice. ``tests/test_schema_hardening_limits.py`` proves that no
  insert-side trigger can tell that statement from an idempotent one, and pins the behaviour.
* Deleting classification (category, subject, priority, status label) sets the reference to NULL: they are labels,
  the work keeps its own execution state. Deleting a *work type* is RESTRICTed while any task or project uses it: a
  type carries fields and a process, and spec 10 says to archive referenced definitions, not to delete or silently
  strip historical work. The services only archive these rows; the constraint is the backstop for raw SQL.
* ``audit_log`` lives in the released m0001 (its checksum is pinned), so its extra insert validation is a trigger here.
"""

from researchmanager.database.migrations.sqlparts import append_only, expand, freeze_id

VERSION = 2
NAME = "work"

# Tables whose ``id`` is frozen by a trigger here. (The append-only tables refuse every UPDATE already; m0003 freezes
# the ids of its own tables.)
FROZEN_ID_TABLES = (
    "person", "category", "subject", "tag", "priority_level", "status_label", "work_type", "field_definition",
    "field_choice", "project", "task", "step", "comment", "deadline_policy",
)

STATES = "'not_started','in_progress','waiting','blocked','on_hold','completed','cancelled'"
PROGRESS_MODES = "'auto','binary','equal_steps','weighted_steps','manual'"


def _dates(*cols: str) -> str:
    return ",\n    ".join(f"CHECK ({c} IS NULL OR date({c}) IS {c})" for c in cols)


_DATE_COLS = ("planned_start", "baseline_due", "current_due", "forecast_finish", "actual_finish")


def _no_cycle(table: str) -> str:
    """The ancestor walk uses UNION (not UNION ALL): on a damaged file that already holds a parent ring the walk
    still terminates instead of looping forever. The AFTER INSERT trigger sees the final id, so a row inserted as its
    own parent, or a ring closed by the second of two inserts under ``defer_foreign_keys``, is refused too."""
    body = f"""SELECT RAISE(ABORT, '{table}_cycle') WHERE NEW.parent_id = NEW.id OR EXISTS (
        WITH RECURSIVE anc(id) AS (
            SELECT NEW.parent_id
            UNION
            SELECT t.parent_id FROM {table} t JOIN anc ON t.id = anc.id WHERE t.parent_id IS NOT NULL
        )
        SELECT 1 FROM anc WHERE id = NEW.id
    );"""
    return f"""
CREATE TRIGGER {table}_no_cycle BEFORE UPDATE OF parent_id ON {table}
WHEN NEW.parent_id IS NOT NULL
BEGIN
    {body}
END;
CREATE TRIGGER {table}_no_cycle_ins AFTER INSERT ON {table}
WHEN NEW.parent_id IS NOT NULL
BEGIN
    {body}
END;"""


def _entity_must_exist(table: str, *, on_update: bool = False) -> str:
    """``entity_kind``/``entity_id`` name a row of one of two tables, so no foreign key can express it. AFTER triggers
    keep the CHECK constraints' (more specific) messages for malformed rows."""
    when = (
        "WHEN (NEW.entity_kind = 'task' AND NOT EXISTS (SELECT 1 FROM task WHERE id = NEW.entity_id))\n"
        "  OR (NEW.entity_kind = 'project' AND NOT EXISTS (SELECT 1 FROM project WHERE id = NEW.entity_id))"
    )
    out = f"""
CREATE TRIGGER {table}_entity_exists AFTER INSERT ON {table}
{when}
BEGIN SELECT RAISE(ABORT, 'entity_missing'); END;"""
    if on_update:
        out += f"""
CREATE TRIGGER {table}_entity_exists_upd AFTER UPDATE OF entity_kind, entity_id ON {table}
{when}
BEGIN SELECT RAISE(ABORT, 'entity_missing'); END;"""
    return out


def _work_item_triggers(kind: str) -> str:
    """Hard deleting a task/project: refused while history rows exist (history is append-only audit: archive
    instead); its comments are cleaned up with it (free text with no meaning without its entity)."""
    return f"""
CREATE TRIGGER {kind}_delete_has_history BEFORE DELETE ON {kind}
WHEN EXISTS (SELECT 1 FROM progress_history WHERE entity_kind = '{kind}' AND entity_id = OLD.id)
  OR EXISTS (SELECT 1 FROM deadline_history WHERE entity_kind = '{kind}' AND entity_id = OLD.id)
BEGIN SELECT RAISE(ABORT, 'has_history'); END;
CREATE TRIGGER {kind}_delete_comments AFTER DELETE ON {kind}
BEGIN DELETE FROM comment WHERE entity_kind = '{kind}' AND entity_id = OLD.id; END;"""


def _value_triggers() -> str:
    parts = []
    for tbl in ("task", "project"):
        for op in ("INSERT", "UPDATE"):
            parts.append(f"""
CREATE TRIGGER {tbl}_field_value_type_{op.lower()} BEFORE {op} ON {tbl}_field_value
BEGIN
    SELECT RAISE(ABORT, 'field_type_mismatch') WHERE NOT EXISTS (
        SELECT 1 FROM field_definition f WHERE f.id = NEW.field_id AND (
            (f.data_type IN ('text','longtext') AND NEW.v_text IS NOT NULL) OR
            (f.data_type = 'number'   AND NEW.v_num IS NOT NULL) OR
            (f.data_type = 'date'     AND NEW.v_date IS NOT NULL) OR
            (f.data_type = 'bool'     AND NEW.v_bool IS NOT NULL) OR
            (f.data_type = 'person'   AND NEW.v_person_id IS NOT NULL) OR
            (f.data_type = 'choice'   AND NEW.v_choice_id IS NOT NULL) OR
            (f.data_type = 'resource' AND NEW.v_resource_id IS NOT NULL)));
    SELECT RAISE(ABORT, 'field_choice_mismatch') WHERE NEW.v_choice_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM field_choice c WHERE c.id = NEW.v_choice_id AND c.field_id = NEW.field_id);
END;""")
    for tbl in ("task", "project"):
        for op in ("INSERT", "UPDATE"):
            parts.append(f"""
CREATE TRIGGER {tbl}_field_choice_check_{op.lower()} BEFORE {op} ON {tbl}_field_choice
BEGIN
    SELECT RAISE(ABORT, 'field_type_mismatch') WHERE NOT EXISTS (
        SELECT 1 FROM field_definition f WHERE f.id = NEW.field_id AND f.data_type = 'multichoice');
    SELECT RAISE(ABORT, 'field_choice_mismatch') WHERE NOT EXISTS (
        SELECT 1 FROM field_choice c WHERE c.id = NEW.choice_id AND c.field_id = NEW.field_id);
END;""")
    return "\n".join(parts)


SQL = expand(
    """
-- ------------------------------------------------------------------ people
CREATE TABLE person (
    id           INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid          TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL CHECK (<<nonblank display_name>>),
    name_norm    TEXT NOT NULL,
    email        TEXT,
    phone        TEXT,
    department   TEXT,
    role_title   TEXT,
    notes        TEXT,
    notify_json  TEXT NOT NULL DEFAULT '{}' CHECK (<<json_object notify_json>>),
    archived_at  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
) STRICT;
CREATE INDEX ix_person_name ON person (name_norm);

-- ------------------------------------------------------------------ classification
-- Category, subject, priority and status label are optional *labels* on a task/project: deleting one sets the
-- reference to NULL and the work keeps everything else (its execution ``state`` is a column of its own, a status
-- label only names it). The services never delete them, they archive; ON DELETE SET NULL is the backstop for raw SQL.
-- A WORK TYPE is different (see work_type below): it is RESTRICTed.
CREATE TABLE category (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (<<nonblank name>>),
    name_norm   TEXT NOT NULL,
    color       TEXT,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_category_name ON category (name_norm) WHERE archived_at IS NULL;

CREATE TABLE subject (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid         TEXT NOT NULL UNIQUE,
    parent_id   INTEGER REFERENCES subject (id) ON DELETE RESTRICT,
    name        TEXT NOT NULL CHECK (<<nonblank name>>),
    name_norm   TEXT NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_subject_name ON subject (COALESCE(parent_id, 0), name_norm) WHERE archived_at IS NULL;
CREATE INDEX ix_subject_parent ON subject (parent_id);
"""
    + _no_cycle("subject")
    + """

CREATE TABLE tag (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (<<nonblank name>>),
    name_norm   TEXT NOT NULL,
    color       TEXT,
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_tag_name ON tag (name_norm) WHERE archived_at IS NULL;

CREATE TABLE priority_level (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (<<nonblank name>>),
    name_norm   TEXT NOT NULL,
    rank        INTEGER NOT NULL CHECK (rank > 0),   -- 1 = most urgent
    color       TEXT,
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_priority_name ON priority_level (name_norm) WHERE archived_at IS NULL;

-- A status label is a user-visible name mapped to a stable execution state.
CREATE TABLE status_label (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (<<nonblank name>>),
    name_norm   TEXT NOT NULL,
    semantic    TEXT NOT NULL CHECK (semantic IN ("""
    + STATES
    + """)),
    color       TEXT,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    is_default  INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_status_label_name ON status_label (name_norm) WHERE archived_at IS NULL;
CREATE UNIQUE INDEX ux_status_label_default ON status_label (semantic) WHERE is_default = 1 AND archived_at IS NULL;

-- ------------------------------------------------------------------ work types and typed custom fields
-- A work type carries the typed fields whose values tasks/projects store (RESTRICTed references) and the default
-- process they run. Deleting one that work still uses would silently strip that meaning from historical work, so
-- task.work_type_id / project.work_type_id are ON DELETE RESTRICT: archive a referenced type instead.
CREATE TABLE work_type (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid                   TEXT NOT NULL UNIQUE,
    name                  TEXT NOT NULL CHECK (<<nonblank name>>),
    name_norm             TEXT NOT NULL,
    description           TEXT,
    applies_task          INTEGER NOT NULL DEFAULT 1 CHECK (applies_task IN (0, 1)),
    applies_project       INTEGER NOT NULL DEFAULT 0 CHECK (applies_project IN (0, 1)),
    applies_subproject    INTEGER NOT NULL DEFAULT 0 CHECK (applies_subproject IN (0, 1)),
    color                 TEXT,
    icon                  TEXT,
    default_category_id   INTEGER REFERENCES category (id) ON DELETE SET NULL,
    default_progress_mode TEXT NOT NULL DEFAULT 'auto' CHECK (default_progress_mode IN ("""
    + PROGRESS_MODES
    + """)),
    is_builtin            INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0, 1)),  -- shipped example, still editable
    sort_order            INTEGER NOT NULL DEFAULT 0,
    archived_at           TEXT,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    CHECK (applies_task + applies_project + applies_subproject >= 1)
) STRICT;
CREATE UNIQUE INDEX ux_work_type_name ON work_type (name_norm) WHERE archived_at IS NULL;

-- ``key`` is the stable machine name (exports, templates, columns): a real identifier, any length >= 1. The
-- services require two characters or more (core/worktypes.py); the database only guarantees the alphabet.
CREATE TABLE field_definition (
    id           INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid          TEXT NOT NULL UNIQUE,
    work_type_id INTEGER NOT NULL REFERENCES work_type (id) ON DELETE CASCADE,
    key          TEXT NOT NULL CHECK (<<machine_key key>>),
    label        TEXT NOT NULL CHECK (<<nonblank label>>),            -- Hebrew label shown in forms/columns
    help_text    TEXT,
    data_type    TEXT NOT NULL CHECK (data_type IN
                   ('text','longtext','number','date','bool','choice','multichoice','person','resource')),
    unit         TEXT,
    required     INTEGER NOT NULL DEFAULT 0 CHECK (required IN (0, 1)),
    default_json TEXT CHECK (<<json_text_or_null default_json>>),
    rules_json   TEXT CHECK (<<json_object_or_null rules_json>>),     -- min/max/max_length only; no regex
    position     INTEGER NOT NULL DEFAULT 0,
    archived_at  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    UNIQUE (work_type_id, key)
) STRICT;
CREATE INDEX ix_field_definition_type ON field_definition (work_type_id, position);
CREATE TRIGGER field_definition_immutable BEFORE UPDATE ON field_definition
WHEN NEW.key IS NOT OLD.key OR NEW.data_type IS NOT OLD.data_type OR NEW.work_type_id IS NOT OLD.work_type_id
BEGIN SELECT RAISE(ABORT, 'field_immutable'); END;
-- INSERT OR REPLACE onto an existing id would delete the old row (cascading to its choices) and re-insert it with
-- another key/type, so an explicit id that already exists is refused. The uid and (work_type_id, key) clashes are
-- deliberately left to SQLite: ``INSERT OR IGNORE`` / ``ON CONFLICT DO NOTHING`` / upsert must keep their meaning (a
-- trigger cannot see the clause), a plain duplicate still reads "UNIQUE constraint failed", and a REPLACE of a
-- referenced field is stopped by the RESTRICT foreign keys of its values and requirements.
CREATE TRIGGER field_definition_no_replace BEFORE INSERT ON field_definition
WHEN NEW.id > 0 AND EXISTS (SELECT 1 FROM field_definition WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'field_immutable'); END;

CREATE TABLE field_choice (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid         TEXT NOT NULL UNIQUE,
    field_id    INTEGER NOT NULL REFERENCES field_definition (id) ON DELETE CASCADE,
    key         TEXT NOT NULL CHECK (<<machine_key_alnum key>>),
    label       TEXT NOT NULL CHECK (<<nonblank label>>),
    color       TEXT,
    position    INTEGER NOT NULL DEFAULT 0,
    archived_at TEXT,          -- choices are archived, never deleted (history keeps its label)
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (field_id, key)
) STRICT;
-- Values store ids of choices; moving or re-keying a choice would leave values whose choice no longer belongs to
-- their field (the state ``field_choice_mismatch`` exists to prevent).
CREATE TRIGGER field_choice_immutable BEFORE UPDATE ON field_choice
WHEN NEW.field_id IS NOT OLD.field_id OR NEW.key IS NOT OLD.key
BEGIN SELECT RAISE(ABORT, 'field_immutable'); END;
-- Same rule as field_definition: only an explicit existing id is refused here; a uid / (field_id, key) clash is
-- SQLite's to handle (ignore, upsert, or the plain "UNIQUE constraint failed"), and a REPLACE that deletes a choice is
-- refused by ``field_choice_no_delete`` below (recursive_triggers ON) or by the RESTRICT keys of its values.
CREATE TRIGGER field_choice_no_replace BEFORE INSERT ON field_choice
WHEN NEW.id > 0 AND EXISTS (SELECT 1 FROM field_choice WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'field_immutable'); END;
-- Choices are archived, never deleted (history keeps their label): a direct DELETE of a choice whose field still
-- exists is refused (``choice_in_use`` when values reference it, else ``choice_archive_only``). The RESTRICT foreign
-- keys of the value tables already refuse a used choice with their own message while foreign keys are ON (an AFTER
-- trigger runs after that check); the triggers keep the rule when a tool deletes with foreign_keys=OFF. Deleting
-- the whole field or work type is not a direct delete: through ON DELETE CASCADE the field row is already gone.
CREATE TRIGGER field_choice_no_delete AFTER DELETE ON field_choice
WHEN EXISTS (SELECT 1 FROM field_definition WHERE id = OLD.field_id)
BEGIN
    SELECT RAISE(ABORT, 'choice_in_use') WHERE
           EXISTS (SELECT 1 FROM task_field_value WHERE v_choice_id = OLD.id)
        OR EXISTS (SELECT 1 FROM project_field_value WHERE v_choice_id = OLD.id)
        OR EXISTS (SELECT 1 FROM task_field_choice WHERE choice_id = OLD.id)
        OR EXISTS (SELECT 1 FROM project_field_choice WHERE choice_id = OLD.id);
    SELECT RAISE(ABORT, 'choice_archive_only');
END;

-- ------------------------------------------------------------------ projects (nested sub-projects via parent_id)
CREATE TABLE project (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid                TEXT NOT NULL UNIQUE,
    parent_id          INTEGER REFERENCES project (id) ON DELETE RESTRICT,
    name               TEXT NOT NULL CHECK (<<nonblank name>>),
    name_norm          TEXT NOT NULL,
    summary            TEXT,
    description        TEXT,
    objectives         TEXT,
    category_id        INTEGER REFERENCES category (id) ON DELETE SET NULL,
    work_type_id       INTEGER REFERENCES work_type (id) ON DELETE RESTRICT,
    subject_id         INTEGER REFERENCES subject (id) ON DELETE SET NULL,
    priority_id        INTEGER REFERENCES priority_level (id) ON DELETE SET NULL,
    status_label_id    INTEGER REFERENCES status_label (id) ON DELETE SET NULL,
    state              TEXT NOT NULL DEFAULT 'not_started' CHECK (state IN ("""
    + STATES
    + """)),
    planned_start      TEXT,
    baseline_due       TEXT,
    current_due        TEXT,
    forecast_finish    TEXT,
    actual_finish      TEXT,
    budget_planned     REAL CHECK (<<finite_nonnegative budget_planned>>),
    budget_actual      REAL CHECK (<<finite_nonnegative budget_actual>>),
    effort_planned_h   REAL CHECK (<<finite_nonnegative effort_planned_h>>),
    effort_actual_h    REAL CHECK (<<finite_nonnegative effort_actual_h>>),
    progress_basis     TEXT NOT NULL DEFAULT 'tasks' CHECK (progress_basis IN ('tasks','stages')),
    progress_weighting TEXT NOT NULL DEFAULT 'equal_tasks'
                       CHECK (progress_weighting IN ('equal_tasks','effort','custom','equal_subprojects')),
    progress_pct       REAL CHECK (progress_pct IS NULL OR (progress_pct >= 0 AND progress_pct <= 100)),  -- cache
    progress_num       REAL,
    progress_den       REAL,
    progress_basis_txt TEXT,
    notes              TEXT,
    sort_order         INTEGER NOT NULL DEFAULT 0,
    completed_at       TEXT,
    archived_at        TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    """
    + _dates(*_DATE_COLS)
    + """
) STRICT;
CREATE INDEX ix_project_parent ON project (parent_id);
CREATE INDEX ix_project_state ON project (state, archived_at);
CREATE INDEX ix_project_type ON project (work_type_id);
CREATE UNIQUE INDEX ux_project_name ON project (COALESCE(parent_id, 0), name_norm) WHERE archived_at IS NULL;
"""
    + _no_cycle("project")
    + _work_item_triggers("project")
    + """

CREATE TABLE project_member (
    project_id INTEGER NOT NULL REFERENCES project (id) ON DELETE CASCADE,
    person_id  INTEGER NOT NULL REFERENCES person (id) ON DELETE RESTRICT,
    role       TEXT NOT NULL CHECK (role IN ('leader','participant','reviewer','observer')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, person_id, role)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX ux_project_leader ON project_member (project_id) WHERE role = 'leader';
CREATE INDEX ix_project_member_person ON project_member (person_id);

CREATE TABLE project_relation (
    project_id INTEGER NOT NULL REFERENCES project (id) ON DELETE CASCADE,
    related_id INTEGER NOT NULL REFERENCES project (id) ON DELETE CASCADE,
    note       TEXT,
    PRIMARY KEY (project_id, related_id),
    CHECK (project_id < related_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE project_tag (
    project_id INTEGER NOT NULL REFERENCES project (id) ON DELETE CASCADE,
    tag_id     INTEGER NOT NULL REFERENCES tag (id) ON DELETE RESTRICT,
    PRIMARY KEY (project_id, tag_id)
) STRICT, WITHOUT ROWID;

-- ------------------------------------------------------------------ tasks and steps
CREATE TABLE task (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid                     TEXT NOT NULL UNIQUE,
    project_id              INTEGER REFERENCES project (id) ON DELETE RESTRICT,
    title                   TEXT NOT NULL CHECK (<<nonblank title>>),
    title_norm              TEXT NOT NULL,
    summary                 TEXT,
    description             TEXT,
    category_id             INTEGER REFERENCES category (id) ON DELETE SET NULL,
    work_type_id            INTEGER REFERENCES work_type (id) ON DELETE RESTRICT,
    subject_id              INTEGER REFERENCES subject (id) ON DELETE SET NULL,
    priority_id             INTEGER REFERENCES priority_level (id) ON DELETE SET NULL,
    status_label_id         INTEGER REFERENCES status_label (id) ON DELETE SET NULL,
    state                   TEXT NOT NULL DEFAULT 'not_started' CHECK (state IN ("""
    + STATES
    + """)),
    planned_start           TEXT,
    baseline_due            TEXT,
    current_due             TEXT,
    forecast_finish         TEXT,
    actual_finish           TEXT,
    estimated_duration_days REAL CHECK (<<finite_nonnegative estimated_duration_days>>),
    estimated_effort_h      REAL CHECK (<<finite_nonnegative estimated_effort_h>>),
    actual_effort_h         REAL CHECK (<<finite_nonnegative actual_effort_h>>),
    progress_mode           TEXT NOT NULL DEFAULT 'auto' CHECK (progress_mode IN ("""
    + PROGRESS_MODES
    + """)),
    manual_percent          REAL CHECK (manual_percent IS NULL OR (manual_percent >= 0 AND manual_percent <= 100)),
    agg_weight              REAL CHECK (<<finite_positive agg_weight>>),  -- custom weight when a project aggregates
    progress_pct            REAL CHECK (progress_pct IS NULL OR (progress_pct >= 0 AND progress_pct <= 100)),  -- cache
    progress_num            REAL,
    progress_den            REAL,
    progress_basis_txt      TEXT,
    progress_partial        INTEGER NOT NULL DEFAULT 0 CHECK (progress_partial IN (0, 1)),
    recurrence_json         TEXT CHECK (<<json_text_or_null recurrence_json>>),
    external_ref            TEXT,
    notes                   TEXT,
    sort_order              INTEGER NOT NULL DEFAULT 0,
    completed_at            TEXT,
    archived_at             TEXT,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL,
    """
    + _dates(*_DATE_COLS)
    + """
) STRICT;
CREATE INDEX ix_task_project ON task (project_id);
CREATE INDEX ix_task_state ON task (state, archived_at);
CREATE INDEX ix_task_due ON task (current_due);
CREATE INDEX ix_task_type ON task (work_type_id);
CREATE INDEX ix_task_category ON task (category_id);
CREATE INDEX ix_task_title ON task (title_norm);
"""
    + _work_item_triggers("task")
    + """

CREATE TABLE task_member (
    task_id    INTEGER NOT NULL REFERENCES task (id) ON DELETE CASCADE,
    person_id  INTEGER NOT NULL REFERENCES person (id) ON DELETE RESTRICT,
    role       TEXT NOT NULL CHECK (role IN ('owner','collaborator','reviewer','observer')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, person_id, role)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX ux_task_owner ON task_member (task_id) WHERE role = 'owner';
CREATE INDEX ix_task_member_person ON task_member (person_id);

CREATE TABLE task_tag (
    task_id INTEGER NOT NULL REFERENCES task (id) ON DELETE CASCADE,
    tag_id  INTEGER NOT NULL REFERENCES tag (id) ON DELETE RESTRICT,
    PRIMARY KEY (task_id, tag_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE step (
    id           INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid          TEXT NOT NULL UNIQUE,
    task_id      INTEGER NOT NULL REFERENCES task (id) ON DELETE CASCADE,
    name         TEXT NOT NULL CHECK (<<nonblank name>>),
    description  TEXT,
    position     INTEGER NOT NULL DEFAULT 0,
    state        TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open','done','na')),   -- na = not applicable
    fraction     REAL NOT NULL DEFAULT 0 CHECK (fraction >= 0 AND fraction <= 1),
    weight       REAL CHECK (<<finite_positive weight>>),
    assignee_id  INTEGER REFERENCES person (id) ON DELETE SET NULL,
    start_date   TEXT CHECK (start_date IS NULL OR date(start_date) IS start_date),
    due_date     TEXT CHECK (due_date IS NULL OR date(due_date) IS due_date),
    notes        TEXT,
    stage_key    TEXT CHECK (<<machine_key_or_null stage_key>>),   -- workflow stage (stable key, same alphabet as stage_def)
    completed_at TEXT,
    removed_at   TEXT,                    -- scope history: removed steps stay, but stop counting
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    CHECK (state <> 'done' OR fraction = 1),
    CHECK (state <> 'open' OR fraction < 1)
) STRICT;
CREATE INDEX ix_step_task ON step (task_id, position);

CREATE TABLE task_dependency (
    predecessor_id INTEGER NOT NULL REFERENCES task (id) ON DELETE CASCADE,
    successor_id   INTEGER NOT NULL REFERENCES task (id) ON DELETE CASCADE,
    kind           TEXT NOT NULL DEFAULT 'FS' CHECK (kind IN ('FS','SS','FF','SF')),
    lag_days       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (predecessor_id, successor_id),
    CHECK (predecessor_id <> successor_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX ix_task_dependency_succ ON task_dependency (successor_id);
-- Scheduling dependencies must stay acyclic (workflow rework loops live in transition_def, not here).
CREATE TRIGGER task_dependency_no_cycle BEFORE INSERT ON task_dependency
BEGIN
    SELECT RAISE(ABORT, 'dependency_cycle') WHERE EXISTS (
        WITH RECURSIVE reach(id) AS (
            SELECT NEW.predecessor_id
            UNION
            SELECT d.predecessor_id FROM task_dependency d JOIN reach r ON d.successor_id = r.id
        )
        SELECT 1 FROM reach WHERE id = NEW.successor_id
    );
END;
CREATE TRIGGER task_dependency_no_update BEFORE UPDATE OF predecessor_id, successor_id ON task_dependency
BEGIN SELECT RAISE(ABORT, 'dependency_immutable'); END;

-- Comments belong to a task or a project (no foreign key can name two tables, so triggers do): a comment must
-- point at an existing entity and goes away with it.
CREATE TABLE comment (
    id           INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    uid          TEXT NOT NULL UNIQUE,
    entity_kind  TEXT NOT NULL CHECK (entity_kind IN ('task','project')),
    entity_id    INTEGER NOT NULL,
    author_label TEXT NOT NULL CHECK (<<nonblank author_label>>),
    body         TEXT NOT NULL CHECK (<<nonblank body>>),
    created_at   TEXT NOT NULL,
    edited_at    TEXT
) STRICT;
CREATE INDEX ix_comment_entity ON comment (entity_kind, entity_id, created_at);
"""
    + _entity_must_exist("comment", on_update=True)
    + """

-- ------------------------------------------------------------------ typed custom-field values
-- Exactly one typed column is set (an empty value is the absence of a row, so a blank text is refused);
-- multichoice uses *_field_choice.
CREATE TABLE task_field_value (
    task_id       INTEGER NOT NULL REFERENCES task (id) ON DELETE CASCADE,
    field_id      INTEGER NOT NULL REFERENCES field_definition (id) ON DELETE RESTRICT,
    v_text        TEXT CHECK (<<nonblank_or_null v_text>>),
    v_num         REAL,
    v_date        TEXT CHECK (v_date IS NULL OR date(v_date) IS v_date),
    v_bool        INTEGER CHECK (v_bool IS NULL OR v_bool IN (0, 1)),
    v_person_id   INTEGER REFERENCES person (id) ON DELETE RESTRICT,
    v_choice_id   INTEGER REFERENCES field_choice (id) ON DELETE RESTRICT,
    v_resource_id INTEGER,                          -- references resource(id) once storage exists (phase 3)
    PRIMARY KEY (task_id, field_id),
    CHECK ((v_text IS NOT NULL) + (v_num IS NOT NULL) + (v_date IS NOT NULL) + (v_bool IS NOT NULL)
           + (v_person_id IS NOT NULL) + (v_choice_id IS NOT NULL) + (v_resource_id IS NOT NULL) = 1)
) STRICT, WITHOUT ROWID;
CREATE INDEX ix_tfv_num ON task_field_value (field_id, v_num) WHERE v_num IS NOT NULL;
CREATE INDEX ix_tfv_date ON task_field_value (field_id, v_date) WHERE v_date IS NOT NULL;
CREATE INDEX ix_tfv_choice ON task_field_value (field_id, v_choice_id) WHERE v_choice_id IS NOT NULL;
CREATE INDEX ix_tfv_person ON task_field_value (field_id, v_person_id) WHERE v_person_id IS NOT NULL;

CREATE TABLE project_field_value (
    project_id    INTEGER NOT NULL REFERENCES project (id) ON DELETE CASCADE,
    field_id      INTEGER NOT NULL REFERENCES field_definition (id) ON DELETE RESTRICT,
    v_text        TEXT CHECK (<<nonblank_or_null v_text>>),
    v_num         REAL,
    v_date        TEXT CHECK (v_date IS NULL OR date(v_date) IS v_date),
    v_bool        INTEGER CHECK (v_bool IS NULL OR v_bool IN (0, 1)),
    v_person_id   INTEGER REFERENCES person (id) ON DELETE RESTRICT,
    v_choice_id   INTEGER REFERENCES field_choice (id) ON DELETE RESTRICT,
    v_resource_id INTEGER,
    PRIMARY KEY (project_id, field_id),
    CHECK ((v_text IS NOT NULL) + (v_num IS NOT NULL) + (v_date IS NOT NULL) + (v_bool IS NOT NULL)
           + (v_person_id IS NOT NULL) + (v_choice_id IS NOT NULL) + (v_resource_id IS NOT NULL) = 1)
) STRICT, WITHOUT ROWID;
CREATE INDEX ix_pfv_num ON project_field_value (field_id, v_num) WHERE v_num IS NOT NULL;
CREATE INDEX ix_pfv_date ON project_field_value (field_id, v_date) WHERE v_date IS NOT NULL;
CREATE INDEX ix_pfv_choice ON project_field_value (field_id, v_choice_id) WHERE v_choice_id IS NOT NULL;

CREATE TABLE task_field_choice (
    task_id   INTEGER NOT NULL REFERENCES task (id) ON DELETE CASCADE,
    field_id  INTEGER NOT NULL REFERENCES field_definition (id) ON DELETE RESTRICT,
    choice_id INTEGER NOT NULL REFERENCES field_choice (id) ON DELETE RESTRICT,
    PRIMARY KEY (task_id, field_id, choice_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE project_field_choice (
    project_id INTEGER NOT NULL REFERENCES project (id) ON DELETE CASCADE,
    field_id   INTEGER NOT NULL REFERENCES field_definition (id) ON DELETE RESTRICT,
    choice_id  INTEGER NOT NULL REFERENCES field_choice (id) ON DELETE RESTRICT,
    PRIMARY KEY (project_id, field_id, choice_id)
) STRICT, WITHOUT ROWID;

-- A typed value must live in the column matching its field's data_type, and a choice must belong to its field.
"""
    + _value_triggers()
    + """

-- ------------------------------------------------------------------ histories (append-only)
-- Rows are permanent, so they are validated on the way in: a real UTC moment, a real accountable actor, real dates.
-- A task/project with history rows cannot be hard-deleted (``has_history``): archive it. audit_log (m0001) is
-- append-only too; its UPDATE/DELETE triggers are in m0001, the REPLACE guard is here.
-- m0001 is released (its checksum is pinned), so audit_log cannot get CHECK constraints: insert-time triggers play that
-- role. One trigger body, in this order, so the message never depends on the order two triggers would fire in: an id
-- that already exists first (REPLACE guard), then the timestamp, then the JSON. ``audit()`` always writes
-- ``utc_now()`` and a ``json.dumps`` payload, so no writer is affected; the actor is NOT validated (``copy_workspace``
-- writes audit rows with an empty actor). An id that is not positive cannot be seen here (an auto-assigned id reads
-- -1 in a BEFORE trigger), so the final id is checked after the insert; that ABORT also undoes the row a REPLACE removed.
CREATE TRIGGER audit_log_no_replace BEFORE INSERT ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_append_only') WHERE NEW.id > 0 AND EXISTS (SELECT 1 FROM audit_log WHERE id = NEW.id);
    SELECT RAISE(ABORT, 'audit_bad_timestamp')
        WHERE NEW.occurred_at IS NOT NULL AND NOT (<<timestamp NEW.occurred_at>>);
    SELECT RAISE(ABORT, 'audit_bad_json')
        WHERE NEW.changes_json IS NOT NULL AND NOT (<<no_nul NEW.changes_json>>);
END;
CREATE TRIGGER audit_log_positive_id AFTER INSERT ON audit_log
WHEN NEW.id <= 0
BEGIN SELECT RAISE(ABORT, 'audit_append_only'); END;

CREATE TABLE progress_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    entity_kind TEXT NOT NULL CHECK (entity_kind IN ('task','project')),
    entity_id   INTEGER NOT NULL,
    occurred_at TEXT NOT NULL CHECK (<<timestamp occurred_at>>),
    percent     REAL CHECK (percent IS NULL OR (percent >= 0 AND percent <= 100)),
    numerator   REAL CHECK (<<finite_nonnegative numerator>>),
    denominator REAL CHECK (<<finite_nonnegative denominator>>),
    basis       TEXT,
    note        TEXT,
    CHECK (percent IS NULL OR denominator IS NULL OR denominator > 0)   -- a percentage needs a real denominator
) STRICT;
CREATE INDEX ix_progress_history ON progress_history (entity_kind, entity_id, occurred_at);
"""
    + append_only("progress_history", "history_append_only")
    + _entity_must_exist("progress_history")
    + """

CREATE TABLE deadline_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    entity_kind TEXT NOT NULL CHECK (entity_kind IN ('task','project')),
    entity_id   INTEGER NOT NULL,
    occurred_at TEXT NOT NULL CHECK (<<timestamp occurred_at>>),
    field       TEXT NOT NULL CHECK (field IN ('planned_start','baseline_due','current_due','forecast_finish','actual_finish')),
    old_value   TEXT CHECK (old_value IS NULL OR date(old_value) IS old_value),
    new_value   TEXT CHECK (new_value IS NULL OR date(new_value) IS new_value),
    reason      TEXT,
    actor_label TEXT NOT NULL CHECK (<<nonblank actor_label>>)
) STRICT;
CREATE INDEX ix_deadline_history ON deadline_history (entity_kind, entity_id, occurred_at);
"""
    + append_only("deadline_history", "history_append_only")
    + _entity_must_exist("deadline_history")
    + """

-- Deadline thresholds. Precedence (most specific first): task > work_type > project chain > workspace > built-in.
-- scope_id names a row of one of three tables (no foreign key possible) and is deliberately NOT validated or
-- cleaned up here: core/deadlines.py owns that policy (find_orphan_policies / purge_orphan_policies, audited) and
-- its tests pin that a policy may outlive, or pre-date, its item. The services bound the editable range (365 days).
CREATE TABLE deadline_policy (
    id               INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    scope            TEXT NOT NULL CHECK (scope IN ('workspace','project','work_type','task')),
    scope_id         INTEGER,
    approaching_days INTEGER NOT NULL DEFAULT 3 CHECK (approaching_days >= 0),
    extended_days    INTEGER NOT NULL DEFAULT 3 CHECK (extended_days >= 0),
    suppress_alerts  INTEGER NOT NULL DEFAULT 0 CHECK (suppress_alerts IN (0, 1)),
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    CHECK ((scope = 'workspace') = (scope_id IS NULL))
) STRICT;
CREATE UNIQUE INDEX ux_deadline_policy ON deadline_policy (scope, COALESCE(scope_id, 0));
"""
    + "".join(freeze_id(table) for table in FROZEN_ID_TABLES)
)
