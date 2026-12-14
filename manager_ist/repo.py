"""All SQL of the application, behind one class. Every validation rule for saved data lives here.

Problems the user can fix (empty or duplicate names, bad dates, archived choices, ...) raise `UserError` with a
Hebrew message; callers show it as is. Identifiers in SQL come only from the fixed tuples and dicts in this module,
values are always bound parameters.
"""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime

from manager_ist import catalog, cycles, logic


class UserError(Exception):
    """A problem the user can fix. The message is natural Hebrew, ready to be shown."""


# Simple lists that share one table shape (id, name, sort, archived).
LOOKUPS = ("subject", "task_type", "priority", "status")
STEP_KINDS = ("step", "folder")  # a step of the work, or a cross-cutting folder of a catalog (not counted)
TYPE_STEP_MODES = ("auto", "suggested")  # a default step of a task type: in every new task, or only offered
FOLDER_NAME_LIMIT = 60  # letters of the folder name of a default step (as the step folders of a task)
UPDATE_LIMIT = 5000  # characters of one update of a task (a free text with a day)
SETTINGS_LOCK_KEY = "settings_lock"  # in the setting table: the hash of the settings password, never the password
_EXTRAS = {"status": ("kind", "recurring")}  # columns besides name/sort/archived
MAX_RANK = 999  # the highest rank number of a task giver (the lowest, 1, is the most senior)

# task column -> (table it points to, label for messages)
_TASK_REFS = {
    "type_id": ("task_type", "סוג משימה"),
    "subject_id": ("subject", "נושא"),
    "subtopic_id": ("subtopic", "תת־נושא"),
    "issuer_id": ("person", "נותן המשימה"),
    "enterer_id": ("person", "מזין המשימה"),
    "responsible_id": ("person", "אחראי משימה"),
    "priority_id": ("priority", "עדיפות"),
    "status_id": ("status", "סטטוס"),
}
_TASK_DATES = {
    "start_date": "תאריך התחלה",
    "original_due": "מועד יעד מקורי",
    "current_due": logic.DUE_LABEL,
    "completed_date": "תאריך השלמה",
}
# The columns notes, project_id and received_date left the program (2026-12-13) but stay in the database: they are in
# none of these tables, so a task is saved without touching them (its stored values are kept, a new task gets none).
_TASK_TEXTS = ("description", "folder")
_REQUIRED_KINDS = ("done", "not_started")  # an active status of each of these kinds must always remain
_USAGE_COLUMN = {table: col for col, (table, _) in _TASK_REFS.items() if table != "person"}
# delete_item: which tasks use an item of a list (":id" is the item), and the task columns that lose it
_USERS = {
    "subject": "subject_id = :id",  # a task with a subtopic always has its subject too (_check_subtopic)
    "subtopic": "subtopic_id = :id",
    "task_type": "type_id = :id",
    "priority": "priority_id = :id",
    "status": "status_id = :id",
    "person": "responsible_id = :id OR issuer_id = :id OR enterer_id = :id "
    "OR id IN (SELECT task_id FROM task_person WHERE person_id = :id)",
}
_CLEARED = {
    "subject": ("subject_id",),
    "subtopic": ("subtopic_id",),
    "task_type": ("type_id",),
    "priority": ("priority_id",),
    "person": ("responsible_id", "issuer_id", "enterer_id"),
}
# SQLite errors that mean "cannot write right now" (as opposed to a bug in a query)
_CANNOT_WRITE = (
    "SQLITE_BUSY",
    "SQLITE_LOCKED",
    "SQLITE_READONLY",
    "SQLITE_FULL",
    "SQLITE_IOERR",
    "SQLITE_CANTOPEN",
)

# The columns are the stored fields of logic.TaskRow in the same order: all_tasks builds a row from a plain tuple
# (a test keeps the two in step).
_TASK_QUERY = """
SELECT t.id, t.title, t.description, t.folder,
       t.type_id, COALESCE(ty.name, '') AS type_name,
       t.subject_id, COALESCE(su.name, '') AS subject_name,
       t.subtopic_id, COALESCE(sb.name, '') AS subtopic_name,
       t.issuer_id, COALESCE(iss.name, '') AS issuer_name, iss.issuer_rank AS issuer_rank,
       t.enterer_id, COALESCE(ent.name, '') AS enterer_name,
       t.responsible_id, COALESCE(res.name, '') AS responsible_name,
       t.priority_id, COALESCE(pi.name, '') AS priority_name, COALESCE(pi.sort, 9999) AS priority_rank,
       t.status_id, st.name AS status_name, st.kind AS status_kind, st.sort AS status_rank,
       t.start_date, t.original_due, t.current_due, t.completed_date,
       t.created_at, t.archived_at IS NOT NULL AS archived,
       COALESCE(s.done, 0) AS steps_done, COALESCE(s.total, 0) AS steps_total, s.next_step_due,
       st.recurring, CASE WHEN st.recurring THEN t.recurrence_every END AS recurrence_every,
       CASE WHEN st.recurring THEN t.recurrence_unit END AS recurrence_unit
FROM task t
JOIN status st ON st.id = t.status_id
LEFT JOIN task_type ty ON ty.id = t.type_id
LEFT JOIN subject su ON su.id = t.subject_id
LEFT JOIN subtopic sb ON sb.id = t.subtopic_id
LEFT JOIN person iss ON iss.id = t.issuer_id
LEFT JOIN person ent ON ent.id = t.enterer_id
LEFT JOIN person res ON res.id = t.responsible_id
LEFT JOIN priority pi ON pi.id = t.priority_id
LEFT JOIN (SELECT task_id, SUM(done) AS done, COUNT(*) AS total,
                  MIN(CASE WHEN done = 0 THEN due_date END) AS next_step_due
           FROM task_step WHERE kind = 'step' GROUP BY task_id) s
       ON s.task_id = t.id
ORDER BY t.id
"""


def _now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _clean_name(name: str | None) -> str:
    name = (name or "").strip()
    if not name:
        raise UserError("השם הוא שדה חובה")
    return name


def _lookup_table(table: str) -> str:
    if table not in LOOKUPS:
        raise ValueError(f"not a lookup table: {table}")
    return table


@contextmanager
def _duplicate_name_is_user_error() -> Iterator[None]:
    try:
        yield
    except sqlite3.IntegrityError as e:
        if e.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
            raise UserError("שם זה כבר קיים") from e
        raise


def _extras(table: str, fields: dict) -> dict:
    """Validated extra columns of a lookup table (the status kind)."""
    unknown = set(fields) - set(_EXTRAS.get(table, ()))
    if unknown:
        raise ValueError(f"unknown field for {table}: {sorted(unknown)}")
    values = dict(fields)
    if "kind" in values and values["kind"] not in logic.STATUS_KINDS:
        raise UserError("סוג הסטטוס אינו תקין")
    if "recurring" in values:
        values["recurring"] = int(bool(values["recurring"]))
    return values


def _recurring_status_must_be_open(kind: str, recurring) -> None:
    if recurring and kind in logic.CLOSED_KINDS:
        raise UserError('סטטוס מחזורי חייב להיות פתוח: לא מסוג "הושלם" ולא מסוג "בוטל"')


def recurrence_of(data: dict) -> tuple[int, str]:
    """The cycle of a task whose status is recurring: both parts, or a UserError."""
    every, unit = data.get("recurrence_every"), data.get("recurrence_unit")
    valid_every = isinstance(every, int) and not isinstance(every, bool) and 1 <= every <= cycles.MAX_EVERY
    if not valid_every or unit not in cycles.UNITS:
        raise UserError(
            f'משימה מחזורית דורשת "כל כמה זמן": מספר בין 1 ל־{cycles.MAX_EVERY} וימים, שבועות או חודשים'
        )
    return every, unit


def _step_dates(step: dict) -> tuple[str | None, str | None]:
    """(due date, done date) to store for a step, as ISO days. A done date stays only on a step that is done, and
    a cross-cutting folder has no dates. A date that is not a date is a UserError naming the step."""
    days = []
    for key, label in (("due_date", "מועד יעד"), ("done_date", "תאריך ביצוע")):
        value = step.get(key)
        if isinstance(value, str):
            value = value.strip()
        day = logic.iso(value) if value not in (None, "") else None
        if value not in (None, "") and day is None:
            raise UserError(f'השלב "{step["title"].strip()}", {label}: התאריך אינו תקין')
        days.append(day)
    if step.get("kind", "step") != "step":
        return None, None
    return days[0], days[1] if step.get("done") else None


def _update_text(text: str | None) -> str:
    """The text of an update of a task, stripped: with something to read in it (not only control characters, invisible
    marks and spaces) and not longer than UPDATE_LIMIT. A text that shows something is kept exactly as it is."""
    text = (text or "").strip()
    if not any(unicodedata.category(char)[0] not in "CZ" for char in text):
        raise UserError("יש לכתוב את העדכון")
    if len(text) > UPDATE_LIMIT:
        raise UserError(f"העדכון ארוך מדי (עד {UPDATE_LIMIT:,} תווים)")
    return text


def _update_day(day: date | str | None) -> str:
    """The day of an update as ISO text; a UserError when it is not a date."""
    when = logic.iso(day)
    if when is None:
        raise UserError("התאריך אינו תקין")
    return when


def _step_folder_name(name: str | None) -> str:
    """The folder name of a default step with its spaces tidied: "" (no folder) or a name Windows can use."""
    name = " ".join((name or "").split())
    if len(name) > FOLDER_NAME_LIMIT:
        raise UserError(f"שם התיקייה ארוך מדי (עד {FOLDER_NAME_LIMIT} תווים)")
    if name != logic.safe_folder_name(name, FOLDER_NAME_LIMIT):
        raise UserError(
            'שם התיקייה אינו יכול להכיל את התווים \\ / : * ? " < > | או סימני כיוון בלתי נראים (שמועתקים לפעמים '
            "מ־Word או מהאינטרנט), ואינו יכול להסתיים בנקודה או להיות שם שמור למערכת ההפעלה (כמו CON או NUL)"
        )
    return name


class Repo:
    """Reads and writes one workspace database. Use on the GUI thread only (the connection is not shared).

    `on_change` (assignable) is called after every committed write; `dirty` is True once anything was written.
    """

    def __init__(self, conn: sqlite3.Connection, on_change: Callable[[], None] | None = None):
        self.conn = conn
        self.on_change = on_change
        self.dirty = False

    # ----------------------------------------------------------------------------------------- writing

    @contextmanager
    def _write(self, notify: bool = True) -> Iterator[None]:
        """Run the block as one transaction: commit when it ends, roll everything back when it fails. `notify` False is
        for a write that changes nothing a page or the Excel workbook shows (the journal of updates): `on_change` is
        not called, but `dirty` is set, so the backup at close still happens."""
        if self.conn.in_transaction:  # inside transaction(): the outer block commits
            yield
            return
        before = self.conn.total_changes
        try:
            with self.conn:
                yield
        except sqlite3.OperationalError as e:
            if not e.sqlite_errorname.startswith(_CANNOT_WRITE):
                raise
            raise UserError(
                "לא ניתן לשמור את השינויים: מסד הנתונים נעול, מוגן מפני כתיבה או שאין מקום בדיסק"
            ) from e
        if self.conn.total_changes != before:
            self.dirty = True
            if self.on_change and notify:
                self.on_change()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Group several repository calls into one all-or-nothing change (used by the Excel import)."""
        with self._write():
            self.conn.execute("BEGIN")
            yield

    def _require(self, table: str, item_id: int | None, message: str = "הפריט לא נמצא") -> None:
        if self.conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (item_id,)).fetchone() is None:
            raise UserError(message)

    # ----------------------------------------------------------------------------------------- settings

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._write():
            self.conn.execute(
                "INSERT INTO setting (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def has_settings_password(self) -> bool:
        return bool(self.get_setting(SETTINGS_LOCK_KEY))

    def settings_password_ok(self, password: str) -> bool:
        """True when `password` opens the settings. With no password set everything opens them."""
        stored = self.get_setting(SETTINGS_LOCK_KEY)
        return not stored or logic.check_password(password, stored)

    def set_settings_password(self, current: str, new: str) -> None:
        """Sets, changes or (`new` empty) removes the settings password. When one is set, `current` must match it.

        This only guards the settings page of the program: the database file itself is not encrypted."""
        if not self.settings_password_ok(current):
            raise UserError("הסיסמה הנוכחית שגויה")
        if new and len(new) < logic.MIN_PASSWORD_LENGTH:
            raise UserError(f"הסיסמה חייבת להכיל לפחות {logic.MIN_PASSWORD_LENGTH} תווים")
        if new:
            self.set_setting(SETTINGS_LOCK_KEY, logic.hash_password(new))
        else:
            with self._write():
                self.conn.execute("DELETE FROM setting WHERE key = ?", (SETTINGS_LOCK_KEY,))

    def _int_setting(self, key: str, default: int) -> int:
        try:
            return int(self.get_setting(key, str(default)))
        except ValueError:
            return default

    def warn_days(self) -> int:
        return self._int_setting("warn_days", logic.DEFAULT_WARN_DAYS)

    def set_warn_days(self, n: int) -> None:
        if not isinstance(n, int) or not 0 <= n <= 365:
            raise UserError("מספר הימים חייב להיות בין 0 ל־365")
        self.set_setting("warn_days", str(n))

    def urgency_rules(self) -> list[str]:
        raw = self.get_setting("urgency_rules")
        try:
            rules = json.loads(raw) if raw is not None else None
        except ValueError:
            rules = None
        if not isinstance(rules, list):
            return list(logic.DEFAULT_URGENCY)
        return [r for r in rules if r in logic.URGENCY_CRITERIA]

    def set_urgency_rules(self, rules: list[str]) -> None:
        if any(r not in logic.URGENCY_CRITERIA for r in rules) or len(set(rules)) != len(rules):
            raise UserError("כללי הדחיפות אינם תקינים: כל כלל יכול להופיע פעם אחת בלבד")
        self.set_setting("urgency_rules", json.dumps(list(rules)))

    def urgent_limit(self) -> int:
        return self._int_setting("urgent_limit", logic.DEFAULT_URGENT_LIMIT)

    def set_urgent_limit(self, n: int) -> None:
        if not isinstance(n, int) or not 1 <= n <= 100:
            raise UserError("מספר המשימות הדחופות חייב להיות בין 1 ל־100")
        self.set_setting("urgent_limit", str(n))

    def workspace_name(self) -> str:
        return self.get_setting("workspace_name", "") or ""

    def set_workspace_name(self, name: str) -> None:
        self.set_setting("workspace_name", _clean_name(name))

    # ----------------------------------------------------------------------------------------- lookups

    def list_items(self, table: str, include_archived: bool = False) -> list[dict]:
        """Items in their sort order: id, name, sort, archived (+ kind for a status, catalog for a task type)."""
        where = "" if include_archived else "WHERE archived = 0"
        sql = f"SELECT * FROM {_lookup_table(table)} {where} ORDER BY sort, id"
        return [dict(r) for r in self.conn.execute(sql)]

    def add_item(self, table: str, name: str, **extras) -> int:
        """Append an item to the end of the list. A status needs `kind=` and may be `recurring=True` (not for the
        kinds done and cancelled)."""
        values = {"name": _clean_name(name), **_extras(_lookup_table(table), extras)}
        if table == "status" and "kind" not in values:
            raise UserError("יש לבחור את סוג הסטטוס")
        if table == "status":
            _recurring_status_must_be_open(values["kind"], values.get("recurring"))
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        sql = (
            f"INSERT INTO {table} ({columns}, sort) VALUES ({marks}, "
            f"(SELECT COALESCE(MAX(sort), 0) + 1 FROM {table}))"
        )
        with self._write(), _duplicate_name_is_user_error():
            return self.conn.execute(sql, list(values.values())).lastrowid

    def update_item(self, table: str, item_id: int, **fields) -> None:
        """Change name and/or the extra columns (the status kind and the recurring flag)."""
        values = _extras(_lookup_table(table), {k: v for k, v in fields.items() if k != "name"})
        if "name" in fields:
            values["name"] = _clean_name(fields["name"])
        if "kind" in values:
            self._keep_required_status(item_id, new_kind=values["kind"])
        if table == "status" and values.keys() & {"kind", "recurring"}:
            now = self.conn.execute("SELECT kind, recurring FROM status WHERE id = ?", (item_id,)).fetchone()
            if now is not None:
                _recurring_status_must_be_open(
                    values.get("kind", now["kind"]), values.get("recurring", now["recurring"])
                )
                if values.get("recurring") and not now["recurring"] and self.usage_count("status", item_id):
                    raise UserError(
                        'יש משימות בסטטוס הזה, ולמשימה מחזורית חייב להיות "כל כמה זמן". '
                        "יש להעביר אותן קודם לסטטוס אחר"
                    )
        with self.transaction():
            self._update(table, item_id, values)
            if "kind" in values:  # the completion date exists exactly while the status is of kind 'done'
                if values["kind"] == "done":
                    self.conn.execute(
                        "UPDATE task SET completed_date = ? WHERE status_id = ? AND completed_date IS NULL",
                        (date.today().isoformat(), item_id),
                    )
                else:
                    self.conn.execute(
                        "UPDATE task SET completed_date = NULL WHERE status_id = ?", (item_id,)
                    )

    def set_archived(self, table: str, item_id: int, flag: bool) -> None:
        """Archive or restore an item. The last active 'done' / 'not_started' status cannot be archived."""
        if table == "status" and flag:
            self._keep_required_status(item_id, new_kind=None)
        self._update(_lookup_table(table), item_id, {"archived": int(flag)})

    def _keep_required_status(self, status_id: int, new_kind: str | None) -> None:
        """Refuse archiving (new_kind None) or re-typing the only active status of kind done / not_started."""
        row = self.conn.execute("SELECT kind, archived FROM status WHERE id = ?", (status_id,)).fetchone()
        if row is None or row["archived"] or row["kind"] not in _REQUIRED_KINDS or new_kind == row["kind"]:
            return
        others = self.conn.execute(
            "SELECT COUNT(*) FROM status WHERE kind = ? AND archived = 0 AND id <> ?",
            (row["kind"], status_id),
        ).fetchone()[0]
        if not others:
            label = logic.KIND_LABELS[row["kind"]]
            raise UserError(f'חייב להישאר לפחות סטטוס פעיל אחד מסוג "{label}"')

    def move_item(self, table: str, item_id: int, delta: int) -> None:
        """Move one step up (-1) or down (+1) among the items with the same archived state."""
        self._move(_lookup_table(table), item_id, delta)

    def project_type_ids(self) -> set[int]:
        """The task types that stand for a project: those that carry the engineering-project guide."""
        rows = self.conn.execute("SELECT id FROM task_type WHERE catalog = ?", (catalog.ENGINEERING,))
        return {r["id"] for r in rows}

    def usage_count(self, table: str, item_id: int) -> int:
        """How many tasks (archived ones included) use this item. Works for lookups, subtopics and people."""
        if table not in _USERS:
            raise ValueError(f"no tasks refer to table: {table}")
        return self.conn.execute(f"SELECT COUNT(*) FROM task WHERE {_USERS[table]}", {"id": item_id}).fetchone()[0]

    def usage_counts(self, table: str) -> dict[int, int]:
        """item id -> how many tasks (archived ones included) use it, for a whole list in one pass (the same
        numbers as usage_count); an item that no task uses is absent."""
        if table == "person":
            sql = (
                "SELECT person_id, COUNT(DISTINCT task_id) FROM ("
                "SELECT responsible_id AS person_id, id AS task_id FROM task UNION ALL "
                "SELECT issuer_id, id FROM task UNION ALL SELECT enterer_id, id FROM task UNION ALL "
                "SELECT person_id, task_id FROM task_person) WHERE person_id IS NOT NULL GROUP BY person_id"
            )
        elif table in _USAGE_COLUMN:
            column = _USAGE_COLUMN[table]
            sql = f"SELECT {column}, COUNT(*) FROM task WHERE {column} IS NOT NULL GROUP BY {column}"
        else:
            raise ValueError(f"no tasks refer to table: {table}")
        return dict(self.conn.execute(sql).fetchall())

    def _update(self, table: str, item_id: int, values: dict) -> None:
        self._require(table, item_id)
        if not values:
            return
        assignments = ", ".join(f"{column} = ?" for column in values)
        with self._write(), _duplicate_name_is_user_error():
            self.conn.execute(f"UPDATE {table} SET {assignments} WHERE id = ?", [*values.values(), item_id])

    def _move(self, table: str, item_id: int, delta: int, scope: str = "1 = 1", args: tuple = ()) -> None:
        """Swap an item with its neighbour and renumber `sort` 1..n (robust against gaps and ties)."""
        if delta not in (-1, 1):
            raise ValueError("an item moves one step at a time (-1 or +1)")
        self._require(table, item_id)
        rows = self.conn.execute(
            f"SELECT id, archived FROM {table} WHERE {scope} ORDER BY sort, id", args
        ).fetchall()
        ids = [r["id"] for r in rows]
        archived = {r["id"]: r["archived"] for r in rows}
        peers = [i for i in ids if archived[i] == archived[item_id]]
        target = peers.index(item_id) + delta
        if not 0 <= target < len(peers):
            return
        a, b = ids.index(item_id), ids.index(peers[target])
        ids[a], ids[b] = ids[b], ids[a]
        with self._write():
            self.conn.executemany(f"UPDATE {table} SET sort = ? WHERE id = ?", list(enumerate(ids, 1)))

    # ----------------------------------------------------------------------------------------- subtopics

    def list_subtopics(self, subject_id: int | None = None, include_archived: bool = False) -> list[dict]:
        """Subtopics (id, subject_id, name, sort, archived), all subjects or only one."""
        conditions, args = [], []
        if subject_id is not None:
            conditions.append("subject_id = ?")
            args.append(subject_id)
        if not include_archived:
            conditions.append("archived = 0")
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        sql = f"SELECT * FROM subtopic {where} ORDER BY subject_id, sort, id"
        return [dict(r) for r in self.conn.execute(sql, args)]

    def add_subtopic(self, subject_id: int, name: str) -> int:
        name = _clean_name(name)
        self._require("subject", subject_id, "הנושא לא נמצא")
        sql = (
            "INSERT INTO subtopic (subject_id, name, sort) "
            "VALUES (?, ?, (SELECT COALESCE(MAX(sort), 0) + 1 FROM subtopic WHERE subject_id = ?))"
        )
        with self._write(), _duplicate_name_is_user_error():
            return self.conn.execute(sql, (subject_id, name, subject_id)).lastrowid

    def update_subtopic(self, item_id: int, name: str) -> None:
        self._update("subtopic", item_id, {"name": _clean_name(name)})

    def set_subtopic_archived(self, item_id: int, flag: bool) -> None:
        self._update("subtopic", item_id, {"archived": int(flag)})

    def move_subtopic(self, item_id: int, delta: int) -> None:
        """Move within its subject, among the subtopics with the same archived state."""
        self._require("subtopic", item_id)
        row = self.conn.execute("SELECT subject_id FROM subtopic WHERE id = ?", (item_id,)).fetchone()
        self._move("subtopic", item_id, delta, "subject_id = ?", (row["subject_id"],))

    # ----------------------------------------------------------------------------------------- people

    def list_people(self, include_archived: bool = False) -> list[dict]:
        """People alphabetically (Hebrew final letters folded): id, name, archived, issuer_rank (None = none)."""
        where = "" if include_archived else "WHERE archived = 0"
        sql = f"SELECT id, name, archived, issuer_rank FROM person {where}"
        people = [dict(r) for r in self.conn.execute(sql)]
        return sorted(people, key=lambda p: (logic.norm(p["name"]), p["id"]))

    def add_person(self, name: str) -> int:
        with self._write(), _duplicate_name_is_user_error():
            return self.conn.execute("INSERT INTO person (name) VALUES (?)", (_clean_name(name),)).lastrowid

    def update_person(self, item_id: int, name: str) -> None:
        self._update("person", item_id, {"name": _clean_name(name)})

    def set_person_archived(self, item_id: int, flag: bool) -> None:
        """An archived person is not offered any more. A person of the organisation (in a unit, with or without a
        role) is not archived: a user would still log in with his code but vanish from the lists and from the
        recovery, and a unit could not be emptied of someone nobody sees."""
        row = self.conn.execute("SELECT role, unit_id FROM person WHERE id = ?", (item_id,)).fetchone()
        if flag and row is not None and (row["role"] or row["unit_id"] is not None):
            raise UserError(
                'האדם משויך ליחידה במבנה הארגוני. יש להוציא אותו משם קודם בסעיף "מבנה ארגוני ומשתמשים"'
            )
        self._update("person", item_id, {"archived": int(flag)})

    def set_issuer_rank(self, person_id: int, rank: int | None) -> None:
        """The rank of a task giver: a whole number from 1 (the most senior) to MAX_RANK, the same rank for
        several people is fine; None = no rank (he comes after everyone who has one)."""
        if rank is not None and (type(rank) is not int or not 1 <= rank <= MAX_RANK):
            raise UserError(f"הדרגה חייבת להיות מספר שלם בין 1 ל־{MAX_RANK}, או ריקה")
        self._update("person", person_id, {"issuer_rank": rank})

    # ------------------------------------------------------------------------------------- personal report order

    def person_task_order(self, person_id: int) -> list[int]:
        """The task ids in the order the person dragged them into in his personal report (empty = none saved)."""
        rows = self.conn.execute(
            "SELECT task_id FROM person_task_order WHERE person_id = ? ORDER BY position, task_id", (person_id,)
        )
        return [r["task_id"] for r in rows]

    def set_person_task_order(self, person_id: int, task_ids: list[int]) -> None:
        """Saves the order of the person's tasks, replacing the saved one (a repeated or unknown id is skipped)."""
        self._require("person", person_id)
        with self._write():
            self.conn.execute("DELETE FROM person_task_order WHERE person_id = ?", (person_id,))
            self.conn.executemany(
                "INSERT OR IGNORE INTO person_task_order (person_id, task_id, position) "
                "SELECT ?, id, ? FROM task WHERE id = ?",
                [(person_id, position, task_id) for position, task_id in enumerate(task_ids, 1)],
            )

    def reset_person_task_order(self, person_id: int) -> None:
        """Forgets the saved order of the person: his tasks follow the default order again."""
        with self._write():
            self.conn.execute("DELETE FROM person_task_order WHERE person_id = ?", (person_id,))

    # ----------------------------------------------------------------------------------------- default steps

    def type_steps(self, type_id: int) -> list[str]:
        """The default execution steps of a task type, in order."""
        rows = self.conn.execute(
            "SELECT title FROM task_type_step WHERE type_id = ? ORDER BY position, id", (type_id,)
        )
        return [r["title"] for r in rows]

    def set_type_steps(self, type_id: int, titles: list[str]) -> None:
        """Replace the default steps of a task type with these titles (blank titles are dropped). A step whose title
        stays keeps its mode, folder name and formats; the others are new. Existing tasks keep their steps."""
        self._require("task_type", type_id)
        unused: dict[str, list[int]] = {}
        for step in self.conn.execute(
            "SELECT id, title FROM task_type_step WHERE type_id = ? ORDER BY position DESC, id DESC", (type_id,)
        ):
            unused.setdefault(step["title"], []).append(step["id"])
        rows = []
        for title in (t.strip() for t in titles if t and t.strip()):
            same = unused.get(title)
            rows.append({"id": same.pop() if same else None, "title": title})
        self.set_type_step_rows(type_id, rows)

    def type_step_rows(self, type_id: int) -> list[dict]:
        """The default steps of a task type in order, with what hangs on them: [{"id", "title", "mode" ("auto": every
        new task of the type gets the step; "suggested": it is offered), "folder_name" ("" = none), "formats": [{"id",
        "rel_path"}] (the files and folders attached to the step, in order; the path is relative to the formats
        library of the workspace)}]."""
        steps = [
            dict(r, formats=[])
            for r in self.conn.execute(
                "SELECT id, title, mode, folder_name FROM task_type_step WHERE type_id = ? ORDER BY position, id",
                (type_id,),
            )
        ]
        by_id = {step["id"]: step for step in steps}
        for f in self.conn.execute(
            "SELECT f.id, f.type_step_id, f.rel_path FROM type_step_format f "
            "JOIN task_type_step s ON s.id = f.type_step_id WHERE s.type_id = ? ORDER BY f.position, f.id",
            (type_id,),
        ):
            by_id[f["type_step_id"]]["formats"].append({"id": f["id"], "rel_path": f["rel_path"]})
        return steps

    def set_type_step_rows(self, type_id: int, rows: list[dict]) -> list[int]:
        """Replace the default steps of a task type IN PLACE; returns the ids of the steps, in order.

        A row is {"id", "title", "mode", "folder_name"}. With the "id" of a step of this type the step is kept, with
        its formats and the links of the tasks that were made from it, and gets the new title, mode, folder name and
        place; a row without an "id" is a new step. A key that is left out keeps the value of a kept step (a new step
        is "auto", with no folder). A blank title drops the row. A step that is not among the rows is deleted with the
        rows of its formats (no file is touched, and tasks that were made from it only lose the link). The folder
        name must be "" or a name Windows can use. Existing tasks keep their steps."""
        self._require("task_type", type_id)
        current = {r["id"]: r for r in self.conn.execute(
            "SELECT id, mode, folder_name FROM task_type_step WHERE type_id = ?", (type_id,)
        )}  # fmt: skip
        kept, seen = [], set()
        for row in rows:
            title = (row.get("title") or "").strip()
            if not title:
                continue
            step_id = row.get("id")
            if step_id is not None:
                if step_id not in current or step_id in seen:
                    raise UserError("השלב לא נמצא")
                seen.add(step_id)
            old = current.get(step_id) or {"mode": "auto", "folder_name": ""}  # what a new step starts with
            mode = row.get("mode", old["mode"])
            if mode not in TYPE_STEP_MODES:
                raise UserError("אופן הוספת השלב אינו תקין")
            folder = _step_folder_name(row["folder_name"]) if "folder_name" in row else old["folder_name"]
            kept.append((step_id, title, mode, folder))
        ids = []
        with self._write():
            for position, (step_id, title, mode, folder) in enumerate(kept, 1):
                if step_id is None:
                    step_id = self.conn.execute(
                        "INSERT INTO task_type_step (type_id, position, title, mode, folder_name) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (type_id, position, title, mode, folder),
                    ).lastrowid
                else:
                    self.conn.execute(
                        "UPDATE task_type_step SET position = ?, title = ?, mode = ?, folder_name = ? WHERE id = ?",
                        (position, title, mode, folder, step_id),
                    )
                ids.append(step_id)
            self.conn.executemany("DELETE FROM task_type_step WHERE id = ?", [(i,) for i in current if i not in ids])
        return ids

    def add_step_format(self, type_step_id: int, rel_path: str) -> int:
        """Attach a format to a default step; returns the id of the new format. `rel_path` is where the copy is in the
        formats library, relative to it, as `step_formats.attach` returns it (the copy is made before, in a worker
        thread: this only writes the row). A path that is not a clean relative one is refused, and so is a format
        that the step has already."""
        self._require("task_type_step", type_step_id, "השלב לא נמצא")
        path = logic.relative_path(rel_path)
        if not path:
            raise UserError("נתיב הפורמט אינו תקין")
        try:
            with self._write():
                return self.conn.execute(
                    "INSERT INTO type_step_format (type_step_id, position, rel_path) VALUES "
                    "(?, (SELECT COALESCE(MAX(position), 0) + 1 FROM type_step_format WHERE type_step_id = ?), ?)",
                    (type_step_id, type_step_id, path),
                ).lastrowid
        except sqlite3.IntegrityError as e:
            if e.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
                raise UserError("הפורמט כבר מצורף לשלב") from e
            raise

    def remove_step_format(self, format_id: int) -> None:
        """Take a format off a default step. Only its row goes: the copy in the formats library stays."""
        self._require("type_step_format", format_id, "הפורמט לא נמצא")
        with self._write():
            self.conn.execute("DELETE FROM type_step_format WHERE id = ?", (format_id,))

    # ----------------------------------------------------------------------------------------- reading tasks

    def all_tasks(self, today: date, warn_days: int | None = None) -> list[logic.TaskRow]:
        """Every task (archived included) as a TaskRow with its derived fields set, from one query for the tasks and one
        for their additional participants."""
        if warn_days is None:
            warn_days = self.warn_days()
        participants = self.task_participants()
        rows = []
        cursor = self.conn.cursor()
        cursor.row_factory = None  # plain tuples: much faster than a dict per row
        for values in cursor.execute(_TASK_QUERY):
            row = logic.TaskRow(*values)
            row.archived, row.recurring = bool(row.archived), bool(row.recurring)
            row.participant_ids = tuple(participants.get(row.id, ()))
            rows.append(row.derive(today, warn_days))
        return rows

    def duplicate_keys(self) -> list[sqlite3.Row]:
        """(title, responsible's name, current due date, archived) of every task, archived ones too, in id order:
        all the Excel import needs to spot duplicates, without loading whole tasks."""
        return self.conn.execute(
            "SELECT t.title, COALESCE(res.name, ''), t.current_due, t.archived_at IS NOT NULL "
            "FROM task t LEFT JOIN person res ON res.id = t.responsible_id ORDER BY t.id"
        ).fetchall()

    def task_participants(self) -> dict[int, list[int]]:
        """The additional participants (person ids, in id order) of every task, by task id, from one query."""
        participants: dict[int, list[int]] = {}
        for r in self.conn.execute("SELECT task_id, person_id FROM task_person ORDER BY task_id, person_id"):
            participants.setdefault(r["task_id"], []).append(r["person_id"])
        return participants

    def task_work_steps(self) -> dict[int, list[tuple[str, bool, str | None, str | None]]]:
        """(title, done, due date, done date) of the steps of every task in display order, by task id, from one
        query (the dates are ISO days or None). The cross-cutting folders of a catalog are not steps and are left
        out."""
        steps: dict[int, list[tuple[str, bool, str | None, str | None]]] = {}
        for r in self.conn.execute(
            "SELECT task_id, title, done, due_date, done_date FROM task_step WHERE kind = 'step' "
            "ORDER BY task_id, position, id"
        ):
            steps.setdefault(r["task_id"], []).append((r["title"], bool(r["done"]), r["due_date"], r["done_date"]))
        return steps

    def get_task(self, task_id: int) -> dict:
        """The task's columns (among them the cycle: "recurrence_every", "recurrence_unit") plus "participants"
        (person ids) and "steps" ([{id, title, done, documents, kind, ref, type_step_id, due_date, done_date}]:
        the locations of the documents and folders linked to the step, in order; kind "step" or "folder" (a
        cross-cutting folder of a catalog, never done); ref: the catalog entry, "" for a step typed by hand;
        type_step_id: the default step of the task type it was made from, None for no one; the dates are ISO days
        or None)."""
        row = self.conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise UserError("המשימה לא נמצאה")
        task = dict(row)
        people = self.conn.execute(
            "SELECT person_id FROM task_person WHERE task_id = ? ORDER BY person_id", (task_id,)
        )
        task["participants"] = [r["person_id"] for r in people]
        steps = self.conn.execute(
            "SELECT id, title, done, kind, ref, type_step_id, due_date, done_date FROM task_step "
            "WHERE task_id = ? ORDER BY position, id", (task_id,)
        ).fetchall()
        documents: dict[int, list[str]] = {}
        for d in self.conn.execute(
            "SELECT step_id, path FROM step_document "
            "WHERE step_id IN (SELECT id FROM task_step WHERE task_id = ?) ORDER BY position, id", (task_id,)
        ):
            documents.setdefault(d["step_id"], []).append(d["path"])
        task["steps"] = [
            {"id": s["id"], "title": s["title"], "done": bool(s["done"]), "documents": documents.get(s["id"], []),
             "kind": s["kind"], "ref": s["ref"], "type_step_id": s["type_step_id"], "due_date": s["due_date"],
             "done_date": s["done_date"]}
            for s in steps
        ]  # fmt: skip
        return task

    # ----------------------------------------------------------------------------------------- writing tasks

    def save_task(self, data: dict, participants: list[int], steps: list[dict]) -> int:
        """Insert a task (no "id" in data) or replace an existing one; returns its id.

        `data` holds the task columns, `participants` the additional people, `steps` [{"id", "title", "done",
        "documents", "kind", "ref", "type_step_id", "due_date", "done_date"}] in display order (they replace the
        task's steps and their documents; blank titles and blank or repeated document locations are dropped;
        everything but the title may be left out; a folder is never done; for the dates see _step_dates;
        "type_step_id" is the default step of the task type the step was made from: it is dropped when that step
        does not exist).

        A step keeps its identity: with the "id" of one of the steps the task has (as `get_task` gives it) the step
        is changed in place, so its updates stay with it whatever its new title and place. A step without an "id",
        with an id that is not a step of this task (a new task has none) or with an id that an earlier step of the
        list already has is a new step. A step of the task that is not in the list is deleted, and so is the link of
        its updates, which keep the title it had (`task_updates`: "step_removed"); a step that becomes a folder
        loses its updates the same way.

        A task whose status is recurring needs "recurrence_every" (1..3650) and "recurrence_unit" ('day', 'week'
        or 'month') in `data`; for any other status both are stored empty.
        """
        old = self.get_task(data["id"]) if data.get("id") is not None else None
        row = self._validated_task_row(data, old)
        people = self._validated_participants(participants, row["responsible_id"], old)
        kept = [s for s in steps if (s.get("title") or "").strip()]
        if any(s.get("kind", "step") not in STEP_KINDS for s in kept):
            raise ValueError("a step is either a 'step' or a 'folder'")
        step_dates = [_step_dates(s) for s in kept]
        now = _now()
        with self._write():
            if old is None:
                columns = ", ".join([*row, "created_at", "updated_at"])
                marks = ", ".join("?" for _ in range(len(row) + 2))
                cursor = self.conn.execute(
                    f"INSERT INTO task ({columns}) VALUES ({marks})", [*row.values(), now, now]
                )
                task_id = cursor.lastrowid
            else:
                task_id = old["id"]
                assignments = ", ".join(f"{column} = ?" for column in row)
                self.conn.execute(
                    f"UPDATE task SET {assignments}, updated_at = ? WHERE id = ?",
                    [*row.values(), now, task_id],
                )
            self.conn.execute("DELETE FROM task_person WHERE task_id = ?", (task_id,))
            self.conn.executemany(
                "INSERT INTO task_person (task_id, person_id) VALUES (?, ?)", [(task_id, p) for p in people]
            )
            self._save_steps(task_id, kept, step_dates)
        return task_id

    def _save_steps(self, task_id: int, steps: list[dict], dates: list[tuple[str | None, str | None]]) -> None:
        """Make the steps of the task the list `steps` (checked, with their `dates`), as save_task describes."""
        stored = {r["id"]: r["title"] for r in self.conn.execute(
            "SELECT id, title FROM task_step WHERE task_id = ?", (task_id,)
        )}  # fmt: skip
        ids: list[int | None] = []
        for step in steps:
            step_id = step.get("id")
            ids.append(step_id if type(step_id) is int and step_id in stored and step_id not in ids else None)
        gone = [i for i in stored if i not in ids]
        folders = [i for i, step in zip(ids, steps, strict=True) if i is not None and step.get("kind") == "folder"]
        self.conn.executemany(  # the updates of a step that goes keep its title, then the link is cut by the delete
            "UPDATE task_update SET former_step = (SELECT title FROM task_step WHERE id = :id), step_id = NULL "
            "WHERE step_id = :id",
            [{"id": i} for i in (*gone, *folders)],
        )
        self.conn.executemany("DELETE FROM task_step WHERE id = ?", [(i,) for i in gone])  # and their documents
        for position, (step_id, step, (due_date, done_date)) in enumerate(zip(ids, steps, dates, strict=True), 1):
            kind = step.get("kind", "step")
            values = (position, step["title"].strip(), int(kind == "step" and bool(step.get("done"))), kind,
                      str(step.get("ref") or ""), step.get("type_step_id"), due_date, done_date)  # fmt: skip
            if step_id is None:
                step_id = self.conn.execute(
                    "INSERT INTO task_step (task_id, position, title, done, kind, ref, type_step_id, due_date, "
                    "done_date) VALUES (?, ?, ?, ?, ?, ?, (SELECT id FROM task_type_step WHERE id = ?), ?, ?)",
                    (task_id, *values),
                ).lastrowid
            else:
                self.conn.execute(
                    "UPDATE task_step SET position = ?, title = ?, done = ?, kind = ?, ref = ?, "
                    "type_step_id = (SELECT id FROM task_type_step WHERE id = ?), due_date = ?, done_date = ? "
                    "WHERE id = ?",
                    (*values, step_id),
                )
                self.conn.execute("DELETE FROM step_document WHERE step_id = ?", (step_id,))
            self.conn.executemany(
                "INSERT INTO step_document (step_id, position, path) VALUES (?, ?, ?)",
                [(step_id, i, path) for i, path in enumerate(logic.clean_paths(step.get("documents")), 1)],
            )

    def _validated_task_row(self, data: dict, old: dict | None) -> dict:
        """The column values to store, after every rule of save_task has been applied."""
        title = (data.get("title") or "").strip()
        if not title:
            raise UserError("שם המשימה הוא שדה חובה")
        row = {"title": title}
        for column in _TASK_TEXTS:
            row[column] = str(data.get(column) or "")
        row["folder"] = row["folder"].strip()
        for column, label in _TASK_DATES.items():
            value = data.get(column)
            if isinstance(value, str):
                value = value.strip()
            row[column] = logic.iso(value) if value not in (None, "") else None
            if value not in (None, "") and row[column] is None:
                raise UserError(f"{label}: התאריך אינו תקין")
        for column, (table, _label) in _TASK_REFS.items():
            row[column] = data.get(column)
            if row[column] is not None:
                self._check_choice(
                    table, row[column], already_on_task=old is not None and old[column] == row[column]
                )
        if row["status_id"] is None:
            first = self.conn.execute(
                "SELECT id FROM status WHERE archived = 0 ORDER BY sort, id LIMIT 1"
            ).fetchone()
            if first is None:
                raise UserError("לא הוגדרו סטטוסים פעילים. יש להגדיר סטטוס בהגדרות")
            row["status_id"] = first["id"]
        self._check_subtopic(row, old)
        # The original deadline is set once (from the first current deadline) and never follows later revisions.
        row["original_due"] = row["original_due"] or (old or {}).get("original_due") or row["current_due"]
        status = self.conn.execute(
            "SELECT kind, recurring FROM status WHERE id = ?", (row["status_id"],)
        ).fetchone()
        row["completed_date"] = (
            (row["completed_date"] or date.today().isoformat()) if status["kind"] == "done" else None
        )
        cycle = recurrence_of(data) if status["recurring"] else (None, None)
        row["recurrence_every"], row["recurrence_unit"] = cycle
        return row

    def _check_choice(self, table: str, item_id: int, already_on_task: bool) -> None:
        """The item must exist; an archived item may stay on a task but cannot be newly chosen."""
        found = self.conn.execute(f"SELECT archived FROM {table} WHERE id = ?", (item_id,)).fetchone()
        if found is None:
            raise UserError("הפריט שנבחר אינו קיים")
        if found["archived"] and not already_on_task:
            raise UserError("לא ניתן לבחור פריט שהועבר לארכיון")

    def _check_subtopic(self, row: dict, old: dict | None) -> None:
        """A subtopic belongs to one subject: fill in the subject when missing, refuse a mismatch."""
        if row["subtopic_id"] is None:
            return
        owner = self.conn.execute(
            "SELECT subject_id FROM subtopic WHERE id = ?", (row["subtopic_id"],)
        ).fetchone()[0]
        if row["subject_id"] is None:
            self._check_choice(
                "subject", owner, already_on_task=old is not None and old["subject_id"] == owner
            )
            row["subject_id"] = owner
        elif row["subject_id"] != owner:
            raise UserError("תת־הנושא אינו שייך לנושא שנבחר")

    def _validated_participants(
        self, participants: list[int], responsible_id: int | None, old: dict | None
    ) -> list[int]:
        people: list[int] = []
        for person_id in participants:
            if person_id == responsible_id or person_id in people:
                continue  # the responsible person is not an "additional" participant
            self._check_choice(
                "person", person_id, already_on_task=old is not None and person_id in old["participants"]
            )
            people.append(person_id)
        return people

    def set_task_done(self, task_id: int) -> None:
        """Mark a task completed: the first active status of kind 'done', and today's completion date if empty."""
        task = self.get_task(task_id)
        kind = self.conn.execute("SELECT kind FROM status WHERE id = ?", (task["status_id"],)).fetchone()[
            "kind"
        ]
        if kind == "done":
            return
        done = self.conn.execute(
            "SELECT id FROM status WHERE kind = 'done' AND archived = 0 ORDER BY sort, id LIMIT 1"
        ).fetchone()
        if done is None:
            raise UserError("אין סטטוס פעיל מסוג הושלם. יש להגדיר סטטוס כזה בהגדרות")
        with self._write():
            self.conn.execute(
                "UPDATE task SET status_id = ?, completed_date = COALESCE(completed_date, ?), updated_at = ? "
                "WHERE id = ?",
                (done["id"], date.today().isoformat(), _now(), task_id),
            )

    def cycle_preview(self, task_id: int) -> tuple[str, str]:
        """(the current due date, the due date `advance_cycle` would set), both ISO: for the question that is asked
        before the user moves a task to the next cycle. Refused (UserError) exactly like `advance_cycle`."""
        task = self.conn.execute(
            "SELECT t.original_due, t.current_due, t.recurrence_every, t.recurrence_unit, "
            "t.archived_at IS NOT NULL AS archived, st.recurring "
            "FROM task t JOIN status st ON st.id = t.status_id WHERE t.id = ?",
            (task_id,),
        ).fetchone()
        if task is None:
            raise UserError("המשימה לא נמצאה")
        if task["archived"]:
            raise UserError("משימה בארכיון אינה עוברת למחזור הבא")
        if not task["recurring"]:
            raise UserError("המשימה אינה מחזורית")
        if not task["recurrence_every"]:
            raise UserError('לא הוגדר "כל כמה זמן" למשימה')
        due = logic.parse_date(task["current_due"])
        if due is None:
            raise UserError('למשימה אין מועד יעד (תג"ב), ולכן אי אפשר להעביר אותה למחזור הבא')
        series_day = cycles.series_day_of(logic.parse_date(task["original_due"]), due)
        try:
            new_due = cycles.next_due(due, task["recurrence_every"], task["recurrence_unit"], series_day)
        except (ValueError, OverflowError) as e:
            raise UserError("המועד הבא חורג מהתאריכים שהתוכנה מכירה") from e
        return due.isoformat(), new_due.isoformat()

    def advance_cycle(self, task_id: int) -> str:
        """The command "למחזור הבא": moves the due date of a recurring task forward by ONE cycle, counted from the
        current due date and not from today (a cycle nobody moved on stays overdue until the user presses again).
        The original due date, the first one ever, stays. Returns the new due date (ISO). Nothing calls this by
        itself.

        Refused (UserError): a task that is archived, whose status is not recurring, or that has no cycle or no
        due date."""
        new_due = self.cycle_preview(task_id)[1]
        with self._write():
            self.conn.execute(
                "UPDATE task SET current_due = ?, updated_at = ? WHERE id = ?",
                (new_due, _now(), task_id),
            )
        return new_due

    def set_step_done(self, step_id: int, done: bool, day: date | str | None = None) -> None:
        """Ticks a step off (or back). Ticking sets the day it was done (`day`, today when None) unless the step has
        one already; unticking clears it. A cross-cutting folder is never done: it is left as it is."""
        self._require("task_step", step_id, "השלב לא נמצא")
        when = date.today().isoformat() if day is None else logic.iso(day)
        if when is None:
            raise UserError("תאריך הביצוע אינו תקין")
        with self._write():
            self.conn.execute(
                "UPDATE task_step SET done = ?, done_date = CASE WHEN ? THEN COALESCE(done_date, ?) END "
                "WHERE id = ? AND kind = 'step'",
                (int(done), int(done), when, step_id),
            )
            self.conn.execute(
                "UPDATE task SET updated_at = ? WHERE id = (SELECT task_id FROM task_step WHERE id = ?)",
                (_now(), step_id),
            )

    def set_task_archived(self, task_id: int, flag: bool) -> None:
        self._require("task", task_id, "המשימה לא נמצאה")
        now = _now()
        with self._write():
            self.conn.execute(
                "UPDATE task SET archived_at = ?, updated_at = ? WHERE id = ?",
                (now if flag else None, now, task_id),
            )

    # ----------------------------------------------------------------------------------------- updates of a task

    def task_updates(self, task_id: int) -> list[dict]:
        """The updates of a task, the newest day first and, within a day, the newest entered first: [{"id", "task_id",
        "step_id" (None = the whole task, or a step that was removed), "step" (the current title of the step; for an
        update of a removed step the title it had, with "step_removed" True; None = the whole task), "step_removed",
        "day" (ISO), "text", "created_at"}]. A task that does not exist has none."""
        rows = self.conn.execute(
            "SELECT u.id, u.task_id, u.step_id, s.title AS title, u.former_step, u.day, u.text, u.created_at "
            "FROM task_update u LEFT JOIN task_step s ON s.id = u.step_id WHERE u.task_id = ? "
            "ORDER BY u.day DESC, u.id DESC",
            (task_id,),
        )
        return [
            {"id": r["id"], "task_id": r["task_id"], "step_id": r["step_id"],
             "step": r["title"] if r["step_id"] is not None else r["former_step"] or None,
             "step_removed": r["step_id"] is None and bool(r["former_step"]),
             "day": r["day"], "text": r["text"], "created_at": r["created_at"]}
            for r in rows
        ]  # fmt: skip

    def add_update(self, task_id: int, text: str, day: date | str | None = None, step_id: int | None = None) -> int:
        """Log an update of a task, or of one of its steps (`step_id`, a step of the work, not a folder); returns its
        id. `day` is the day it is about (today when None; a day that has not come yet is fine). The text is stripped,
        not empty and at most UPDATE_LIMIT characters. Marks the task as changed. A journal write does not call `on_change`
        (no page and no part of the workbook shows an update), but the workspace is dirty for the backup at close."""
        self._require("task", task_id, "המשימה לא נמצאה")
        text, when = _update_text(text), _update_day(date.today() if day is None else day)
        self._require_step_of(task_id, step_id)
        now = _now()
        with self._write(notify=False):
            update_id = self.conn.execute(
                "INSERT INTO task_update (task_id, step_id, day, text, created_at) VALUES (?, ?, ?, ?, ?)",
                (task_id, step_id, when, text, now),
            ).lastrowid
            self.conn.execute("UPDATE task SET updated_at = ? WHERE id = ?", (now, task_id))
        return update_id

    def change_update(self, update_id: int, text: str, day: date | str, step_id: int | None) -> None:
        """Change the text, the day and the step of an update (the rules of `add_update`; `step_id` None = the whole
        task). An update of a step that was removed stays with the title that step had when `step_id` is None; a
        step is what moves it away from that title. Marks the task as changed."""
        row = self.conn.execute("SELECT task_id FROM task_update WHERE id = ?", (update_id,)).fetchone()
        if row is None:
            raise UserError("העדכון לא נמצא")
        text, when = _update_text(text), _update_day(day)
        self._require_step_of(row["task_id"], step_id)
        with self._write(notify=False):
            self.conn.execute(
                "UPDATE task_update SET text = ?, day = ?, step_id = ?, "
                "former_step = CASE WHEN ? IS NULL THEN former_step ELSE '' END WHERE id = ?",
                (text, when, step_id, step_id, update_id),
            )
            self.conn.execute("UPDATE task SET updated_at = ? WHERE id = ?", (_now(), row["task_id"]))

    def delete_update(self, update_id: int) -> None:
        """Delete an update for good. Marks the task as changed."""
        row = self.conn.execute("SELECT task_id FROM task_update WHERE id = ?", (update_id,)).fetchone()
        if row is None:
            raise UserError("העדכון לא נמצא")
        with self._write(notify=False):
            self.conn.execute("DELETE FROM task_update WHERE id = ?", (update_id,))
            self.conn.execute("UPDATE task SET updated_at = ? WHERE id = ?", (_now(), row["task_id"]))

    def _require_step_of(self, task_id: int, step_id: int | None) -> None:
        """An update is of a step of THAT task and of kind 'step' (None = the task as a whole)."""
        if step_id is not None and self.conn.execute(
            "SELECT 1 FROM task_step WHERE id = ? AND task_id = ? AND kind = 'step'", (step_id, task_id)
        ).fetchone() is None:
            raise UserError("השלב אינו שייך למשימה הזו")

    # ----------------------------------------------------------------------------------------- deleting

    def delete_tasks(self, task_ids: list[int]) -> int:
        """Deletes for good the tasks among `task_ids`, archived or not, with their steps, the locations of their
        documents and their participants. No file or folder on the disk is ever touched. Returns how many tasks were
        deleted."""
        with self._write():
            deleted = self.conn.executemany("DELETE FROM task WHERE id = ?", [(i,) for i in task_ids]).rowcount
        return max(deleted, 0)

    def delete_item(self, table: str, item_id: int, replacement_id: int | None = None) -> int:
        """Deletes an item of a list for good: a subject, subtopic, priority, task type, status (the lookup tables) or
        a "person". The tasks that use it lose it (the field becomes empty) and the item goes, in one transaction;
        returns how many tasks were changed (`usage_count` before the call: ask the user with it).

        A subject takes its subtopics with it, a task type its default steps (the formats copied for them stay on the
        disk: only database rows go) and a person also leaves the participants of every task. A status is the one field
        a task cannot be without: when tasks use it, `replacement_id` (another active status) is where they go, and
        the status can never be the last active one of kind done or not started."""
        self.ensure_deletable(table, item_id)
        new_status = None
        if table == "status" and self.usage_count("status", item_id):
            new_status = self._replacement_status(item_id, replacement_id)
        args = {"id": item_id, "now": _now()}
        with self._write():
            changed = self.conn.execute(
                f"UPDATE task SET updated_at = :now WHERE {_USERS[table]}", args
            ).rowcount  # every task that loses the item or moves to another status
            if new_status is not None:
                done = new_status["kind"] == "done"
                self.conn.execute(  # as in update_item: a completion date exists exactly while the status is done
                    "UPDATE task SET status_id = :new, completed_date = "
                    "CASE WHEN :done THEN COALESCE(completed_date, :today) END WHERE status_id = :id",
                    {**args, "new": new_status["id"], "done": done, "today": date.today().isoformat()},
                )
            if table == "subject":
                self.conn.execute(
                    "UPDATE task SET subtopic_id = NULL "
                    "WHERE subtopic_id IN (SELECT id FROM subtopic WHERE subject_id = ?)", (item_id,)
                )
                self.conn.execute("DELETE FROM subtopic WHERE subject_id = ?", (item_id,))
            if table == "person":
                self.conn.execute("DELETE FROM task_person WHERE person_id = ?", (item_id,))
            for column in _CLEARED.get(table, ()):
                self.conn.execute(f"UPDATE task SET {column} = NULL WHERE {column} = ?", (item_id,))
            self.conn.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))
        return changed

    def ensure_deletable(self, table: str, item_id: int) -> None:
        """Raises UserError when `delete_item` would refuse the item whatever else is chosen: it does not exist, it
        is the last active status of kind done or not started, or it is a person who has a place in the organisation
        (the tasks of a unit are found through its people: he leaves the unit first, in the organisation section).
        Lets a screen say so before it asks anything."""
        if table not in (*LOOKUPS, "subtopic", "person"):
            raise ValueError(f"not a list that can be deleted from: {table}")
        self._require(table, item_id)
        if table == "status":
            self._keep_required_status(item_id, new_kind=None)
        if table == "person" and self.conn.execute("SELECT unit_id FROM person WHERE id = ?", (item_id,)).fetchone()[0]:
            raise UserError('האדם משויך ליחידה במבנה הארגוני. יש להוציא אותו קודם מהיחידה בסעיף "מבנה ארגוני ומשתמשים"')

    def _replacement_status(self, status_id: int, replacement_id: int | None) -> dict:
        """The active status (a row of the table) that the tasks of a deleted status move to; UserError when none."""
        if replacement_id is None:
            raise UserError("הסטטוס בשימוש. יש לבחור סטטוס אחר שאליו יועברו המשימות")
        found = self.conn.execute(
            "SELECT id, kind FROM status WHERE id = ? AND archived = 0 AND recurring = 0 AND id <> ?",
            (replacement_id, status_id),  # (a recurring status needs a cycle that the moved tasks do not have)
        ).fetchone()
        if found is None:
            raise UserError("הסטטוס שנבחר אינו פעיל, הוא מחזורי או שאינו קיים. יש לבחור סטטוס אחר")
        return dict(found)
