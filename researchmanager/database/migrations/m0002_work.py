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
"""

VERSION = 2
NAME = "work"

STATES = "'not_started','in_progress','waiting','blocked','on_hold','completed','cancelled'"
PROGRESS_MODES = "'auto','binary','equal_steps','weighted_steps','manual'"


def _dates(*cols: str) -> str:
    return ",\n    ".join(f"CHECK ({c} IS NULL OR date({c}) IS {c})" for c in cols)


_DATE_COLS = ("planned_start", "baseline_due", "current_due", "forecast_finish", "actual_finish")

SQL = (
    """
-- ------------------------------------------------------------------ people
CREATE TABLE person (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    uid          TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL CHECK (length(trim(display_name)) > 0),
    name_norm    TEXT NOT NULL,
    email        TEXT,
    phone        TEXT,
    department   TEXT,
    role_title   TEXT,
    notes        TEXT,
    notify_json  TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(notify_json)),
    archived_at  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
) STRICT;
CREATE INDEX ix_person_name ON person (name_norm);

-- ------------------------------------------------------------------ classification
CREATE TABLE category (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
    name_norm   TEXT NOT NULL,
    color       TEXT,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_category_name ON category (name_norm) WHERE archived_at IS NULL;

CREATE TABLE subject (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    parent_id   INTEGER REFERENCES subject (id) ON DELETE RESTRICT,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
    name_norm   TEXT NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_subject_name ON subject (COALESCE(parent_id, 0), name_norm) WHERE archived_at IS NULL;
CREATE INDEX ix_subject_parent ON subject (parent_id);
CREATE TRIGGER subject_no_cycle BEFORE UPDATE OF parent_id ON subject
WHEN NEW.parent_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'subject_cycle') WHERE NEW.parent_id = NEW.id OR EXISTS (
        WITH RECURSIVE anc(id) AS (
            SELECT NEW.parent_id
            UNION ALL
            SELECT s.parent_id FROM subject s JOIN anc ON s.id = anc.id WHERE s.parent_id IS NOT NULL
        )
        SELECT 1 FROM anc WHERE id = NEW.id
    );
END;

CREATE TABLE tag (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
    name_norm   TEXT NOT NULL,
    color       TEXT,
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
) STRICT;
CREATE UNIQUE INDEX ux_tag_name ON tag (name_norm) WHERE archived_at IS NULL;

CREATE TABLE priority_level (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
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
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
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
CREATE TABLE work_type (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                   TEXT NOT NULL UNIQUE,
    name                  TEXT NOT NULL CHECK (length(trim(name)) > 0),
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

CREATE TABLE field_definition (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    uid          TEXT NOT NULL UNIQUE,
    work_type_id INTEGER NOT NULL REFERENCES work_type (id) ON DELETE CASCADE,
    key          TEXT NOT NULL CHECK (key GLOB '[a-z][a-z0-9_]*'),     -- stable, immutable, machine name
    label        TEXT NOT NULL CHECK (length(trim(label)) > 0),         -- Hebrew label shown in forms/columns
    help_text    TEXT,
    data_type    TEXT NOT NULL CHECK (data_type IN
                   ('text','longtext','number','date','bool','choice','multichoice','person','resource')),
    unit         TEXT,
    required     INTEGER NOT NULL DEFAULT 0 CHECK (required IN (0, 1)),
    default_json TEXT CHECK (default_json IS NULL OR json_valid(default_json)),
    rules_json   TEXT CHECK (rules_json IS NULL OR json_valid(rules_json)),  -- min/max/max_length only; no regex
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

CREATE TABLE field_choice (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    field_id    INTEGER NOT NULL REFERENCES field_definition (id) ON DELETE CASCADE,
    key         TEXT NOT NULL CHECK (key GLOB '[a-z0-9][a-z0-9_]*'),
    label       TEXT NOT NULL CHECK (length(trim(label)) > 0),
    color       TEXT,
    position    INTEGER NOT NULL DEFAULT 0,
    archived_at TEXT,          -- choices are archived, never deleted (history keeps its label)
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (field_id, key)
) STRICT;

-- ------------------------------------------------------------------ projects (nested sub-projects via parent_id)
CREATE TABLE project (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                TEXT NOT NULL UNIQUE,
    parent_id          INTEGER REFERENCES project (id) ON DELETE RESTRICT,
    name               TEXT NOT NULL CHECK (length(trim(name)) > 0),
    name_norm          TEXT NOT NULL,
    summary            TEXT,
    description        TEXT,
    objectives         TEXT,
    category_id        INTEGER REFERENCES category (id) ON DELETE SET NULL,
    work_type_id       INTEGER REFERENCES work_type (id) ON DELETE SET NULL,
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
    budget_planned     REAL CHECK (budget_planned IS NULL OR budget_planned >= 0),
    budget_actual      REAL CHECK (budget_actual IS NULL OR budget_actual >= 0),
    effort_planned_h   REAL CHECK (effort_planned_h IS NULL OR effort_planned_h >= 0),
    effort_actual_h    REAL CHECK (effort_actual_h IS NULL OR effort_actual_h >= 0),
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
CREATE TRIGGER project_no_cycle BEFORE UPDATE OF parent_id ON project
WHEN NEW.parent_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'project_cycle') WHERE NEW.parent_id = NEW.id OR EXISTS (
        WITH RECURSIVE anc(id) AS (
            SELECT NEW.parent_id
            UNION ALL
            SELECT p.parent_id FROM project p JOIN anc ON p.id = anc.id WHERE p.parent_id IS NOT NULL
        )
        SELECT 1 FROM anc WHERE id = NEW.id
    );
END;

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
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                     TEXT NOT NULL UNIQUE,
    project_id              INTEGER REFERENCES project (id) ON DELETE RESTRICT,
    title                   TEXT NOT NULL CHECK (length(trim(title)) > 0),
    title_norm              TEXT NOT NULL,
    summary                 TEXT,
    description             TEXT,
    category_id             INTEGER REFERENCES category (id) ON DELETE SET NULL,
    work_type_id            INTEGER REFERENCES work_type (id) ON DELETE SET NULL,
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
    estimated_duration_days REAL CHECK (estimated_duration_days IS NULL OR estimated_duration_days >= 0),
    estimated_effort_h      REAL CHECK (estimated_effort_h IS NULL OR estimated_effort_h >= 0),
    actual_effort_h         REAL CHECK (actual_effort_h IS NULL OR actual_effort_h >= 0),
    progress_mode           TEXT NOT NULL DEFAULT 'auto' CHECK (progress_mode IN ("""
    + PROGRESS_MODES
    + """)),
    manual_percent          REAL CHECK (manual_percent IS NULL OR (manual_percent >= 0 AND manual_percent <= 100)),
    agg_weight              REAL CHECK (agg_weight IS NULL OR agg_weight > 0),  -- custom weight when a project aggregates
    progress_pct            REAL CHECK (progress_pct IS NULL OR (progress_pct >= 0 AND progress_pct <= 100)),  -- cache
    progress_num            REAL,
    progress_den            REAL,
    progress_basis_txt      TEXT,
    progress_partial        INTEGER NOT NULL DEFAULT 0 CHECK (progress_partial IN (0, 1)),
    recurrence_json         TEXT CHECK (recurrence_json IS NULL OR json_valid(recurrence_json)),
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
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    uid          TEXT NOT NULL UNIQUE,
    task_id      INTEGER NOT NULL REFERENCES task (id) ON DELETE CASCADE,
    name         TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description  TEXT,
    position     INTEGER NOT NULL DEFAULT 0,
    state        TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open','done','na')),   -- na = not applicable
    fraction     REAL NOT NULL DEFAULT 0 CHECK (fraction >= 0 AND fraction <= 1),
    weight       REAL CHECK (weight IS NULL OR weight > 0),
    assignee_id  INTEGER REFERENCES person (id) ON DELETE SET NULL,
    start_date   TEXT CHECK (start_date IS NULL OR date(start_date) IS start_date),
    due_date     TEXT CHECK (due_date IS NULL OR date(due_date) IS due_date),
    notes        TEXT,
    stage_key    TEXT,                    -- workflow stage this step belongs to (stable key), if any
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

CREATE TABLE comment (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    uid          TEXT NOT NULL UNIQUE,
    entity_kind  TEXT NOT NULL CHECK (entity_kind IN ('task','project')),
    entity_id    INTEGER NOT NULL,
    author_label TEXT NOT NULL,
    body         TEXT NOT NULL CHECK (length(trim(body)) > 0),
    created_at   TEXT NOT NULL,
    edited_at    TEXT
) STRICT;
CREATE INDEX ix_comment_entity ON comment (entity_kind, entity_id, created_at);

-- ------------------------------------------------------------------ typed custom-field values
-- Exactly one typed column is set (an empty value is the absence of a row); multichoice uses *_field_choice.
CREATE TABLE task_field_value (
    task_id       INTEGER NOT NULL REFERENCES task (id) ON DELETE CASCADE,
    field_id      INTEGER NOT NULL REFERENCES field_definition (id) ON DELETE RESTRICT,
    v_text        TEXT,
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
    v_text        TEXT,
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
    + "\n".join(
        f"""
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
END;"""
        for tbl in ("task", "project")
        for op in ("INSERT", "UPDATE")
    )
    + "\n"
    + "\n".join(
        f"""
CREATE TRIGGER {tbl}_field_choice_check_{op.lower()} BEFORE {op} ON {tbl}_field_choice
BEGIN
    SELECT RAISE(ABORT, 'field_type_mismatch') WHERE NOT EXISTS (
        SELECT 1 FROM field_definition f WHERE f.id = NEW.field_id AND f.data_type = 'multichoice');
    SELECT RAISE(ABORT, 'field_choice_mismatch') WHERE NOT EXISTS (
        SELECT 1 FROM field_choice c WHERE c.id = NEW.choice_id AND c.field_id = NEW.field_id);
END;"""
        for tbl in ("task", "project")
        for op in ("INSERT", "UPDATE")
    )
    + """

-- ------------------------------------------------------------------ histories (append-only)
CREATE TABLE progress_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_kind TEXT NOT NULL CHECK (entity_kind IN ('task','project')),
    entity_id   INTEGER NOT NULL,
    occurred_at TEXT NOT NULL,
    percent     REAL CHECK (percent IS NULL OR (percent >= 0 AND percent <= 100)),
    numerator   REAL,
    denominator REAL,
    basis       TEXT,
    note        TEXT
) STRICT;
CREATE INDEX ix_progress_history ON progress_history (entity_kind, entity_id, occurred_at);
CREATE TRIGGER progress_history_no_update BEFORE UPDATE ON progress_history
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;
CREATE TRIGGER progress_history_no_delete BEFORE DELETE ON progress_history
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;

CREATE TABLE deadline_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_kind TEXT NOT NULL CHECK (entity_kind IN ('task','project')),
    entity_id   INTEGER NOT NULL,
    occurred_at TEXT NOT NULL,
    field       TEXT NOT NULL CHECK (field IN ('planned_start','baseline_due','current_due','forecast_finish','actual_finish')),
    old_value   TEXT,
    new_value   TEXT,
    reason      TEXT,
    actor_label TEXT NOT NULL
) STRICT;
CREATE INDEX ix_deadline_history ON deadline_history (entity_kind, entity_id, occurred_at);
CREATE TRIGGER deadline_history_no_update BEFORE UPDATE ON deadline_history
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;
CREATE TRIGGER deadline_history_no_delete BEFORE DELETE ON deadline_history
BEGIN SELECT RAISE(ABORT, 'history_append_only'); END;

-- Deadline thresholds. Precedence (most specific first): task > work_type > project chain > workspace > built-in.
CREATE TABLE deadline_policy (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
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
)
