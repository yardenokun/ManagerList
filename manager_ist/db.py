"""SQLite storage: the schema, creating a new database, opening an existing one, the default configuration.

Opening never creates a database: `connect` uses `mode=rw`. Only `create_database` uses `mode=rwc`, and only for
a temporary file that is renamed into place after it has been verified.
"""

from __future__ import annotations

import json
import os
import sqlite3
import struct
from collections.abc import Callable
from pathlib import Path

from manager_ist import catalog, logic

APPLICATION_ID = 0x52444D31  # "RDM1": tells our workspace databases apart from every other SQLite file
USER_VERSION = 7

_DATE_OK = "CHECK ({col} IS NULL OR date({col}) IS {col})"


def _lookup(table: str, extra: str = "") -> str:
    """The shape shared by every simple list (subjects, priorities, ...)."""
    return f"""
    CREATE TABLE {table} (
        id INTEGER PRIMARY KEY,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE CHECK (trim(name) <> ''),
        sort INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)){extra}
    ) STRICT;"""


_KINDS = ", ".join(f"'{kind}'" for kind in logic.STATUS_KINDS)
_TASK_DATES = ("received_date", "start_date", "original_due", "current_due", "completed_date")
# Columns added in version 4, written once so that a new database and an upgraded one get the very same rules.
_TYPE_CATALOG = "catalog TEXT NOT NULL DEFAULT ''"  # the catalog of stages the type offers ('' = none)
_STEP_KIND = (  # a cross-cutting folder of a catalog is listed with the steps but is never done
    "kind TEXT NOT NULL DEFAULT 'step' CHECK (kind IN ('step', 'folder') AND (kind = 'step' OR done = 0))"
)
_STEP_REF = "ref TEXT NOT NULL DEFAULT ''"  # the catalog entry a step was chosen from ('' = typed by hand)

# Added in version 6 (the owner's requests of 2026-12-13, docs/OWNER_REQUESTS.md), also written once.
_STATUS_RECURRING = "recurring INTEGER NOT NULL DEFAULT 0 CHECK (recurring IN (0, 1))"  # the status of a recurring task
_TASK_RECURRENCE = (  # a recurring task comes back every N days, weeks or months: both columns set, or neither
    "recurrence_every INTEGER CHECK (recurrence_every IS NULL OR recurrence_every BETWEEN 1 AND 3650)",
    "recurrence_unit TEXT CHECK (recurrence_unit IS NULL OR recurrence_unit IN ('day', 'week', 'month')) "
    "CHECK ((recurrence_every IS NULL) = (recurrence_unit IS NULL))",
)
_STEP_DATES = (  # the day a step is due, and the day it was done (only a done step has one; no hour)
    f"due_date TEXT {_DATE_OK.format(col='due_date')}",
    f"done_date TEXT {_DATE_OK.format(col='done_date')} CHECK (done_date IS NULL OR done = 1)",
)
_STEP_TYPE_STEP = (  # the step of the task type this one was made from (its folder and formats); NULL: none
    "type_step_id INTEGER REFERENCES task_type_step(id) ON DELETE SET NULL"
)
_PERSON_COLUMNS = (
    "issuer_rank INTEGER CHECK (issuer_rank IS NULL OR issuer_rank >= 1)",  # 1 = the most senior task giver
    "unit_id INTEGER REFERENCES org_unit(id)",  # the organisational unit of a user
    "role TEXT CHECK (role IS NULL OR (role IN ('branch_head', 'section_head', 'team_head', 'member') "
    "AND unit_id IS NOT NULL))",
    "code_hash TEXT NOT NULL DEFAULT '' CHECK (code_hash = '' OR role IS NOT NULL)",  # never the code itself
)
_TYPE_STEP_COLUMNS = (  # a default step is added to every task of the type ('auto') or only offered ('suggested')
    "mode TEXT NOT NULL DEFAULT 'auto' CHECK (mode IN ('auto', 'suggested'))",
    "folder_name TEXT NOT NULL DEFAULT ''",  # the folder the step may get in the folder of the task
)
_ORG_UNIT_TABLE = """CREATE TABLE org_unit (
        id INTEGER PRIMARY KEY,
        parent_id INTEGER REFERENCES org_unit(id),
        name TEXT COLLATE NOCASE NOT NULL CHECK (trim(name) <> ''),
        root_folder TEXT NOT NULL DEFAULT '',
        sort INTEGER NOT NULL,
        UNIQUE (parent_id, name)
    ) STRICT"""
_TASK_ORDER_TABLE = """CREATE TABLE person_task_order (
        person_id INTEGER NOT NULL REFERENCES person(id) ON DELETE CASCADE,
        task_id INTEGER NOT NULL REFERENCES task(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        PRIMARY KEY (person_id, task_id)
    ) STRICT"""  # the order a person gave his tasks by dragging them in his personal report
_STEP_FORMAT_TABLE = """CREATE TABLE type_step_format (
        id INTEGER PRIMARY KEY,
        type_step_id INTEGER NOT NULL REFERENCES task_type_step(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        rel_path TEXT NOT NULL CHECK (trim(rel_path) <> ''),
        UNIQUE (type_step_id, rel_path)
    ) STRICT"""  # a file or folder copied into the formats folder of the workspace (the path is relative to it)
_URGENCY_V5 = json.dumps(["overdue", "priority", "overdue_days", "days_left"])  # the rules a version-5 workspace stored
_V6_INDEXES = (
    "CREATE INDEX org_unit_parent ON org_unit(parent_id)",
    "CREATE INDEX person_unit ON person(unit_id)",
    "CREATE INDEX person_task_order_task ON person_task_order(task_id)",
    "CREATE INDEX type_step_format_step ON type_step_format(type_step_id)",
)

# Added in version 7 (the owner's request of 2026-12-14), also written once: the updates the user logs on a task
# or on one of its steps. When a step goes (or becomes a folder) its updates stay with the title it had.
_UPDATE_TABLE = f"""CREATE TABLE task_update (
        id INTEGER PRIMARY KEY,
        task_id INTEGER NOT NULL REFERENCES task(id) ON DELETE CASCADE,
        step_id INTEGER REFERENCES task_step(id) ON DELETE SET NULL,
        former_step TEXT NOT NULL DEFAULT '',
        day TEXT NOT NULL {_DATE_OK.format(col='day')},
        text TEXT NOT NULL CHECK (trim(text) <> ''),
        created_at TEXT NOT NULL
    ) STRICT"""
_V7_INDEXES = (
    "CREATE INDEX task_update_task ON task_update(task_id, day, id)",
    "CREATE INDEX task_update_step ON task_update(step_id)",  # a step that goes finds its updates without a scan
)


def _script(*statements: str) -> str:
    return "".join(f"\n    {statement};\n" for statement in statements)

SCHEMA = (
    """
    CREATE TABLE setting (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;"""
    + "".join(_lookup(t) for t in ("subject", "priority"))
    + _lookup("task_type", f",\n        {_TYPE_CATALOG}")
    + _lookup("status", f",\n        kind TEXT NOT NULL CHECK (kind IN ({_KINDS})),\n        {_STATUS_RECURRING}")
    + _lookup("project", ",\n        folder TEXT NOT NULL DEFAULT ''")
    + """
    CREATE TABLE subtopic (
        id INTEGER PRIMARY KEY,
        subject_id INTEGER NOT NULL REFERENCES subject(id),
        name TEXT COLLATE NOCASE NOT NULL CHECK (trim(name) <> ''),
        sort INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
        UNIQUE (subject_id, name)
    ) STRICT;

    """
    + _script(_ORG_UNIT_TABLE)
    + """
    CREATE TABLE person (
        id INTEGER PRIMARY KEY,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE CHECK (trim(name) <> ''),
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
        """
    + ",\n        ".join(_PERSON_COLUMNS)
    + """
    ) STRICT;

    CREATE TABLE task_type_step (
        id INTEGER PRIMARY KEY,
        type_id INTEGER NOT NULL REFERENCES task_type(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        title TEXT NOT NULL,
        """
    + ",\n        ".join(_TYPE_STEP_COLUMNS)
    + """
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
        enterer_id INTEGER REFERENCES person(id),
        responsible_id INTEGER REFERENCES person(id),
        priority_id INTEGER REFERENCES priority(id),
        status_id INTEGER NOT NULL REFERENCES status(id),
        """
    + ",\n        ".join(f"{col} TEXT {_DATE_OK.format(col=col)}" for col in _TASK_DATES)
    + """,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        archived_at TEXT,
        """
    + ",\n        ".join(_TASK_RECURRENCE)
    + """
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
        done INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
        """
    + ",\n        ".join((_STEP_KIND, _STEP_REF, *_STEP_DATES, _STEP_TYPE_STEP))
    + """
    ) STRICT;

    CREATE TABLE step_document (
        id INTEGER PRIMARY KEY,
        step_id INTEGER NOT NULL REFERENCES task_step(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        path TEXT NOT NULL CHECK (trim(path) <> '')
    ) STRICT;

    CREATE INDEX task_status ON task(status_id);
    CREATE INDEX task_current_due ON task(current_due);
    CREATE INDEX task_responsible ON task(responsible_id);
    CREATE INDEX task_issuer ON task(issuer_id);
    CREATE INDEX task_enterer ON task(enterer_id);
    CREATE INDEX task_person_person ON task_person(person_id);
    CREATE INDEX task_step_task ON task_step(task_id);
    CREATE INDEX step_document_step ON step_document(step_id);
    """
    + _script(_TASK_ORDER_TABLE, _STEP_FORMAT_TABLE, *_V6_INDEXES, _UPDATE_TABLE, *_V7_INDEXES)
)

# Configuration every new workspace starts with (the user can edit all of it). Never organisational data.
DEFAULT_PRIORITIES = ("מיידי", "גבוה", "בינוני", "נמוך", "ללא דחיפות")
DEFAULT_TASK_TYPES = (
    "משימה כללית", "ניהול פרויקט", "ניהול ניסויים", "בחינה", "ביקורת", "רכש",
    "מכרז", "אחזקה", "מנהלה", "משימה אישית", "תיעוד ודוחות", "קביעת פגישה",
)  # fmt: skip
EXPERIMENT_TYPE = "ניהול ניסויים"
EXPERIMENT_STEPS = (
    "הגדרת מטרת הניסוי",
    "תכנון הניסוי",
    "הכנות",
    "ביצוע הניסוי",
    "ניתוח תוצאות",
    "סיכום ותיעוד",
)


def _uri(path: Path | str, mode: str) -> str:
    """SQLite URI for a path. as_uri() percent-encodes spaces, Hebrew and # % & ; = + correctly.

    A network path (\\\\server\\share\\x) comes out as file://server/share/x, and SQLite refuses a host there
    ("invalid uri authority"); with four slashes the authority is empty and the path is //server/share/x.
    """
    uri = Path(path).absolute().as_uri()
    if not uri.startswith("file:///"):
        uri = "file:////" + uri[len("file://") :]
    return f"{uri}?mode={mode}"


def _open(path: Path | str, mode: str) -> sqlite3.Connection:
    conn = sqlite3.connect(_uri(path, mode), uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # DELETE journal: no -wal/-shm side files, which is friendlier to cloud and network folders
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def connect(path: Path | str) -> sqlite3.Connection:
    """Open an EXISTING database for reading and writing. Fails (never creates) when the file is missing."""
    return _open(path, "rw")


def connect_readonly(path: Path | str) -> sqlite3.Connection:
    """Open an EXISTING database for reading only (`mode=ro`): nothing in the file can change, no journal file is
    made and no pragma is run that could write. For looking into a backup and copying from it."""
    conn = sqlite3.connect(_uri(path, "ro"), uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def create_database(path: Path | str, name: str) -> None:
    """Create a new workspace database at `path`, which must not exist yet.

    The database is built in `<path>.creating`, verified, and only then renamed into place (the rename fails if
    the target appeared in the meantime), so a half-built file is never mistaken for a workspace.
    """
    path = Path(path)
    if path.exists():
        raise FileExistsError(str(path))
    building = path.with_name(path.name + ".creating")
    building.unlink(missing_ok=True)  # left over from an interrupted creation
    conn = _open(building, "rwc")
    try:
        conn.executescript(SCHEMA)
        _seed(conn, name)
        conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        conn.execute(f"PRAGMA user_version = {USER_VERSION}")
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("integrity check failed for the new database")
        conn.close()
        os.rename(building, path)
    except BaseException:
        conn.close()
        building.unlink(missing_ok=True)
        raise


def _seed(conn: sqlite3.Connection, name: str) -> None:
    with conn:
        conn.executemany(
            "INSERT INTO status (name, sort, kind) VALUES (?, ?, ?)",
            [(label, i, kind) for i, (kind, label) in enumerate(logic.KIND_LABELS.items(), 1)],
        )
        conn.execute(*_recurring_status())
        conn.executemany(
            "INSERT INTO priority (name, sort) VALUES (?, ?)",
            [(p, i) for i, p in enumerate(DEFAULT_PRIORITIES, 1)],
        )
        conn.executemany(
            "INSERT INTO task_type (name, sort) VALUES (?, ?)",
            [(t, i) for i, t in enumerate(DEFAULT_TASK_TYPES, 1)],
        )
        type_id = conn.execute("SELECT id FROM task_type WHERE name = ?", (EXPERIMENT_TYPE,)).fetchone()[0]
        conn.executemany(
            "INSERT INTO task_type_step (type_id, position, title) VALUES (?, ?, ?)",
            [(type_id, i, title) for i, title in enumerate(EXPERIMENT_STEPS, 1)],
        )
        for statement, parameters in _CATALOG_TYPES:
            conn.execute(statement, parameters)
        conn.executemany(
            "INSERT INTO setting (key, value) VALUES (?, ?)",
            [
                ("workspace_name", name),
                ("warn_days", str(logic.DEFAULT_WARN_DAYS)),
                ("urgency_rules", json.dumps(logic.DEFAULT_URGENCY)),
                ("urgent_limit", str(logic.DEFAULT_URGENT_LIMIT)),
            ],
        )


RECURRING_STATUS = "מחזורי"  # the status of a recurring task that every workspace has (the user may rename it)


def _recurring_status() -> tuple[str, tuple[str, str]]:
    """A statement that adds the status "מחזורי" (an open, recurring one) at the end of the list, unless a status of
    that name exists."""
    return (
        "INSERT INTO status (name, sort, kind, recurring) "
        "SELECT ?, (SELECT COALESCE(MAX(sort), 0) + 1 FROM status), 'in_progress', 1 "
        "WHERE NOT EXISTS (SELECT 1 FROM status WHERE name = ?)",
        (RECURRING_STATUS, RECURRING_STATUS),
    )


def _add_type(name: str) -> tuple[str, tuple[str, str]]:
    """A statement that adds the task type `name` at the end of the list, unless a type of that name exists."""
    return (
        "INSERT INTO task_type (name, sort) SELECT ?, (SELECT COALESCE(MAX(sort), 0) + 1 FROM task_type) "
        "WHERE NOT EXISTS (SELECT 1 FROM task_type WHERE name = ?)",
        (name, name),
    )


# Every catalog has its task type, with that name: added at the end of the list unless a type of that name exists
# (which then offers the catalog). Run for a new database and by the upgrades to versions 4 and 5.
_CATALOG_TYPES = tuple(
    pair
    for key, offered in catalog.CATALOGS.items()
    for pair in (
        _add_type(offered.type_name),
        ("UPDATE task_type SET catalog = ? WHERE name = ? AND catalog = ''", (key, offered.type_name)),
    )
)

# What each schema version added to the one before it: version -> statements (a text, or a statement with its
# parameters). SCHEMA always describes the newest.
_UPGRADES = {
    2: (  # the person who entered the task (the issuer is who gave it)
        "ALTER TABLE task ADD COLUMN enterer_id INTEGER REFERENCES person(id)",
        "CREATE INDEX task_enterer ON task(enterer_id)",
    ),
    3: (  # the documents and folders linked to a step of a task (only their locations)
        """CREATE TABLE step_document (
            id INTEGER PRIMARY KEY,
            step_id INTEGER NOT NULL REFERENCES task_step(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            path TEXT NOT NULL CHECK (trim(path) <> '')
        ) STRICT""",
        "CREATE INDEX step_document_step ON step_document(step_id)",
    ),
    4: (  # stages and cross-cutting folders chosen from a catalog (the folders do not count in the progress)
        f"ALTER TABLE task_type ADD COLUMN {_TYPE_CATALOG}",
        f"ALTER TABLE task_step ADD COLUMN {_STEP_KIND}",
        f"ALTER TABLE task_step ADD COLUMN {_STEP_REF}",
        *_CATALOG_TYPES,
    ),
    5: (  # the owner's list of task types: the missing ones are added at the end, none is renamed or removed
        *(_add_type(name) for name in DEFAULT_TASK_TYPES),
        *_CATALOG_TYPES,  # the engineering guide goes with "ניהול פרויקט"; an old "פרויקט הנדסי" keeps it too
    ),
    6: (  # recurring tasks, dates of steps, the rank of task givers, the organisation, suggested steps with formats
        f"ALTER TABLE status ADD COLUMN {_STATUS_RECURRING}",
        _recurring_status(),
        *(f"ALTER TABLE task ADD COLUMN {column}" for column in _TASK_RECURRENCE),
        *(f"ALTER TABLE task_step ADD COLUMN {column}" for column in (*_STEP_DATES, _STEP_TYPE_STEP)),
        _ORG_UNIT_TABLE,  # before the columns of person that point at it
        *(f"ALTER TABLE person ADD COLUMN {column}" for column in _PERSON_COLUMNS),
        *(f"ALTER TABLE task_type_step ADD COLUMN {column}" for column in _TYPE_STEP_COLUMNS),
        _TASK_ORDER_TABLE,
        _STEP_FORMAT_TABLE,
        *_V6_INDEXES,
        (  # rules that are still the old defaults get the rank of the task giver too; a list the user changed is his
            "UPDATE setting SET value = ? WHERE key = 'urgency_rules' AND value = ?",
            (json.dumps(logic.DEFAULT_URGENCY), _URGENCY_V5),
        ),
    ),
    7: (_UPDATE_TABLE, *_V7_INDEXES),  # the updates of a task and of its steps
}


def upgrade(conn: sqlite3.Connection, before: Callable[[int], None] = lambda version: None) -> bool:
    """Bring an existing database of an older version up to USER_VERSION; True when something changed.

    The write lock is taken first and the version is read inside it, so an instance that was slower than another
    one finds the work done. `before(version)` runs under the lock, before anything changes: the caller makes its
    backup there, and if it raises, nothing is upgraded. All steps and the new version number are written in one
    transaction: a failure leaves the file as it was.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version >= USER_VERSION:
            conn.execute("ROLLBACK")
            return False
        conn.execute(f"PRAGMA user_version = {version}")  # changes nothing, but fails here when the file is write-protected
        before(version)
        for target in range(version + 1, USER_VERSION + 1):
            for statement in _UPGRADES[target]:
                conn.execute(*statement) if isinstance(statement, tuple) else conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {USER_VERSION}")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return True


def read_header(path: Path | str) -> tuple[int, int] | None:
    """(application_id, user_version) from the first bytes of the file; None when it is not a SQLite database.

    Reads the file header only: nothing is opened as a database, so nothing can be created or changed.
    """
    with open(path, "rb") as f:
        header = f.read(100)
    if len(header) < 100 or not header.startswith(b"SQLite format 3\x00"):
        return None
    (user_version,) = struct.unpack(">i", header[60:64])
    (application_id,) = struct.unpack(">I", header[68:72])
    return application_id, user_version


def is_intact(path: Path | str, readonly: bool = False) -> bool:
    """True when SQLite's quick_check passes, False when SQLite finds the file damaged.

    Uses its own short-lived connection (safe in a worker thread; `readonly` opens it with connect_readonly).
    Anything that is not evidence of damage (the file is locked by another program, no permission, the drive went
    away) raises sqlite3.Error instead, so a healthy database is never reported as corrupt.
    """
    conn = None
    try:
        conn = connect_readonly(path) if readonly else _open(path, "rw")
        return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    except sqlite3.DatabaseError as e:
        if e.sqlite_errorname.startswith(("SQLITE_CORRUPT", "SQLITE_NOTADB")):
            return False
        raise
    finally:
        if conn is not None:
            conn.close()
