-- The schema of version 1 of the program, FROZEN: copied from the commit before "מזין המשימה" was added.
-- Never edit it. Tests that upgrade an old workspace build their database from this file, so a later schema
-- change needs only its own entry in db._UPGRADES and its own test.
    CREATE TABLE setting (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
    CREATE TABLE subject (
        id INTEGER PRIMARY KEY,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE CHECK (trim(name) <> ''),
        sort INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
    ) STRICT;
    CREATE TABLE task_type (
        id INTEGER PRIMARY KEY,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE CHECK (trim(name) <> ''),
        sort INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
    ) STRICT;
    CREATE TABLE priority (
        id INTEGER PRIMARY KEY,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE CHECK (trim(name) <> ''),
        sort INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
    ) STRICT;
    CREATE TABLE status (
        id INTEGER PRIMARY KEY,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE CHECK (trim(name) <> ''),
        sort INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
        kind TEXT NOT NULL CHECK (kind IN ('not_started', 'waiting', 'in_progress', 'blocked', 'done', 'cancelled'))
    ) STRICT;
    CREATE TABLE project (
        id INTEGER PRIMARY KEY,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE CHECK (trim(name) <> ''),
        sort INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
        folder TEXT NOT NULL DEFAULT ''
    ) STRICT;
    CREATE TABLE subtopic (
        id INTEGER PRIMARY KEY,
        subject_id INTEGER NOT NULL REFERENCES subject(id),
        name TEXT COLLATE NOCASE NOT NULL CHECK (trim(name) <> ''),
        sort INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
        UNIQUE (subject_id, name)
    ) STRICT;

    CREATE TABLE person (
        id INTEGER PRIMARY KEY,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE CHECK (trim(name) <> ''),
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
    ) STRICT;

    CREATE TABLE task_type_step (
        id INTEGER PRIMARY KEY,
        type_id INTEGER NOT NULL REFERENCES task_type(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        title TEXT NOT NULL
    ) STRICT;

    CREATE TABLE task (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL CHECK (trim(title) <> ''),
        description TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        folder TEXT NOT NULL DEFAULT '',
        type_id INTEGER REFERENCES task_type(id),
        subject_id INTEGER REFERENCES subject(id),
        subtopic_id INTEGER REFERENCES subtopic(id),
        project_id INTEGER REFERENCES project(id),
        issuer_id INTEGER REFERENCES person(id),
        responsible_id INTEGER REFERENCES person(id),
        priority_id INTEGER REFERENCES priority(id),
        status_id INTEGER NOT NULL REFERENCES status(id),
        received_date TEXT CHECK (received_date IS NULL OR date(received_date) IS received_date),
        start_date TEXT CHECK (start_date IS NULL OR date(start_date) IS start_date),
        original_due TEXT CHECK (original_due IS NULL OR date(original_due) IS original_due),
        current_due TEXT CHECK (current_due IS NULL OR date(current_due) IS current_due),
        completed_date TEXT CHECK (completed_date IS NULL OR date(completed_date) IS completed_date),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        archived_at TEXT
    ) STRICT;

    CREATE TABLE task_person (
        task_id INTEGER NOT NULL REFERENCES task(id) ON DELETE CASCADE,
        person_id INTEGER NOT NULL REFERENCES person(id),
        PRIMARY KEY (task_id, person_id)
    ) STRICT;

    CREATE TABLE task_step (
        id INTEGER PRIMARY KEY,
        task_id INTEGER NOT NULL REFERENCES task(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        title TEXT NOT NULL,
        done INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1))
    ) STRICT;

    CREATE INDEX task_status ON task(status_id);
    CREATE INDEX task_current_due ON task(current_due);
    CREATE INDEX task_responsible ON task(responsible_id);
    CREATE INDEX task_issuer ON task(issuer_id);
    CREATE INDEX task_person_person ON task_person(person_id);
    CREATE INDEX task_step_task ON task_step(task_id);
    
