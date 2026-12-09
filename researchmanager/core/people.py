"""People services: create / edit / archive (inactive) / delete, search, notification preferences, references.

Qt-free. Mutations take a ``WorkspaceSession`` and refuse read-only sessions; reads take a connection.

* A person is bookkeeping, not an account: no login, no password, no permission. Being a project leader, task
  owner, participant, reviewer or observer says who the work is about - it grants no access to anything.
* **Archive = inactive.** An archived person stays in every project/task they belong to and every history; they are
  only refused for NEW assignments (``classification.ensure_active``). Their data can still be edited.
  ``delete_person`` is only for people nothing refers to (``in_use`` otherwise: archive instead). "Nothing" is
  decided from the database's own foreign keys, so a reference added by a later phase blocks it too.
* **Same person twice.** Two colleagues may share a name, so a name alone is not an identity. A live person is a
  duplicate (``duplicate_name``) when another live person has the same normalised name (``classification.name_key``:
  niqqud, final letters, case, invisible characters, quote/dash variants ignored) AND the same e-mail (case ignored)
  AND the same department AND the same role; "empty" counts as a value. Homonyms are therefore told apart by any
  one of e-mail, department or role, and only a record that repeats all of them is refused.
* **Clean storage.** Invisible format characters (bidi marks and isolates, zero-width characters, BOM) are removed
  from names, e-mail and one-line fields before checking and storing (CLAUDE.md invariant 6); a field that shows
  nothing is empty. Control characters and lone surrogates are refused everywhere; notes keep newline and tab.
* Search is niqqud/final-letter/case/bidi-mark insensitive over name, e-mail, department and role; every word of the
  query must match somewhere. Notes are never searched.
* Notification preferences live in ``person.notify_json`` as ``{"channels": {...}, "events": {...}}`` with boolean
  values; missing keys fall back to ``DEFAULT_NOTIFY`` when read (``notification_prefs``), writes are validated.
* **Audit minimises personal data** (specification section 27): the trail records THAT an e-mail, phone or note
  changed, never its value (``AUDIT_WITHHELD`` marks a non-empty value). Name, department and role are recorded; the
  delete row records nothing about the person. The audit log is append-only, so the name written by earlier
  created/renamed rows stays in it by design.
* Audit: entity kind ``person``, operations in ``AUDIT_OPERATIONS`` (each has an ``audit.op.<operation>`` label).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from researchmanager.core import store
from researchmanager.core.audit import new_uid
from researchmanager.core.classification import (
    clean_line,
    clean_name,
    ensure_active,
    illegal_character,
    name_key,
    strip_invisible,
)
from researchmanager.core.constants import PROJECT_ROLES, TASK_ROLES
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import strip_isolates

EMAIL_MAX: Final = 254
EMAIL_LOCAL_MAX: Final = 64
PHONE_MAX: Final = 40
FIELD_MAX: Final = 120
NOTES_MAX: Final = 5000

AUDIT_OPERATIONS: Final = (
    "person_created",
    "person_updated",
    "person_notifications_updated",
    "person_archived",
    "person_restored",
    "person_deleted",
)

NOTIFY_CHANNELS: Final = ("in_app", "windows", "email")
NOTIFY_EVENTS: Final = (
    "assignment",
    "deadline_approaching",
    "deadline_missed",
    "dependency_completed",
    "milestone",
    "schedule_change",
    "stage_review",
    "follow_up",
    "upcoming_review",
    "weekly_summary",
    "monthly_summary",
)
# In-app notifications on, optional Windows notifications and e-mail drafts off (opt-in), summaries off.
DEFAULT_NOTIFY: Final[Mapping[str, Mapping[str, bool]]] = {
    "channels": {"in_app": True, "windows": False, "email": False},
    "events": {
        "assignment": True,
        "deadline_approaching": True,
        "deadline_missed": True,
        "dependency_completed": True,
        "milestone": True,
        "schedule_change": True,
        "stage_review": True,
        "follow_up": True,
        "upcoming_review": True,
        "weekly_summary": False,
        "monthly_summary": False,
    },
}
_NOTIFY_KEYS = {"channels": NOTIFY_CHANNELS, "events": NOTIFY_EVENTS}

# Structure of an address; invisible, control and surrogate characters are dealt with before this is applied.
_EMAIL_RE = re.compile(
    rf"[^@\s\x00-\x1f\x7f-\x9f]{{1,{EMAIL_LOCAL_MAX}}}@[^@\s\x00-\x1f\x7f-\x9f.]+"
    rf"(?:\.[^@\s\x00-\x1f\x7f-\x9f.]+)+"
)
_EDITABLE = frozenset({"display_name", "email", "phone", "department", "role_title", "notes"})
# Columns whose VALUE never goes into the audit trail (only the fact that it is set / changed does).
_WITHHELD_COLUMNS: Final = frozenset({"email", "phone", "notes"})
AUDIT_WITHHELD: Final = "•••"  # what the audit trail shows for a non-empty withheld value (empty stays None)
_FIELD_COLUMNS: Final = ("display_name", "name_norm", "email", "phone", "department", "role_title", "notes")
_INSERT_SQL: Final = (
    "INSERT INTO person (uid, display_name, name_norm, email, phone, department, role_title, notes, notify_json,"
    " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_UPDATE_SQL: Final = (
    "UPDATE person SET display_name = ?, name_norm = ?, email = ?, phone = ?, department = ?, role_title = ?,"
    " notes = ?, updated_at = ? WHERE id = ?"
)


# ------------------------------------------------------------------------------------------------ validation


def clean_email(value: object) -> str | None:
    """Light validation: ``local@domain.tld``, no spaces/controls, one ``@``, a dotted domain without empty labels.

    Invisible characters (an RLM from a Hebrew document, isolates from an ``ltr()`` display) are dropped first, so
    the stored address is exactly the deliverable one. Returns the trimmed address (case kept) or None when empty.
    Raises ``too_long`` / ``invalid_email`` (also for non-text values).
    """
    if value is not None and not isinstance(value, str):
        raise ValidationError("invalid_email", field="email")
    text = strip_invisible(value or "").strip()
    if not text:
        return None
    if len(text) > EMAIL_MAX:
        raise ValidationError("too_long", field="email", limit=EMAIL_MAX)
    if illegal_character(text) or not _EMAIL_RE.fullmatch(text):
        raise ValidationError("invalid_email", field="email")
    return text


def _single_line(value: object, field_name: str, max_len: int) -> str | None:
    """Optional one-line text: invisible characters dropped, whitespace collapsed, nothing visible -> None."""
    return clean_line(value, field=field_name, max_len=max_len)


def _notes(value: object) -> str | None:
    """Free text: line breaks unified to ``\\n``, isolates dropped; newline and tab are the only control characters
    allowed (anything else would make the XLSX/DOCX export fail). Nothing visible -> None."""
    if value is not None and not isinstance(value, str):
        raise ValidationError("invalid_value", field="notes")
    text = strip_isolates(value or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\u2029", "\n")
    if illegal_character(text, multiline=True):
        raise ValidationError("invalid_value", field="notes")
    if not name_key(text):  # whitespace, invisible characters and bare combining marks only
        return None
    return store.clean_text(text, field="notes", max_len=NOTES_MAX)


def _person_values(fields: Mapping[str, object]) -> dict[str, object]:
    """Validate the given editable fields (only those present) into column values."""
    values: dict[str, object] = {}
    if "display_name" in fields:
        name = clean_name(fields["display_name"])
        values.update(display_name=name, name_norm=name_key(name))
    if "email" in fields:
        values["email"] = clean_email(fields["email"])
    if "phone" in fields:
        values["phone"] = _single_line(fields["phone"], "phone", PHONE_MAX)
    if "department" in fields:
        values["department"] = _single_line(fields["department"], "department", FIELD_MAX)
    if "role_title" in fields:
        values["role_title"] = _single_line(fields["role_title"], "role_title", FIELD_MAX)
    if "notes" in fields:
        values["notes"] = _notes(fields["notes"])
    return values


def _identity(name_norm: object, email: object, department: object, role_title: object) -> tuple[str, str, str, str]:
    """What makes two records the same person: name key, e-mail, department and role (missing = empty)."""
    return (
        str(name_norm or ""),
        strip_invisible(str(email or "")).casefold(),
        name_key(department),
        name_key(role_title),
    )


def _ensure_not_duplicate(
    conn: sqlite3.Connection,
    name_norm: object,
    email: object,
    department: object = None,
    role_title: object = None,
    exclude_id: int = 0,
) -> None:
    """Refuse a second live person with the same name, e-mail, department and role (see the module docstring)."""
    wanted = _identity(name_norm, email, department, role_title)
    rows = conn.execute(
        "SELECT name_norm, email, department, role_title FROM person"
        " WHERE name_norm = ? AND archived_at IS NULL AND id <> ?",
        (wanted[0], exclude_id),
    ).fetchall()
    if any(_identity(r["name_norm"], r["email"], r["department"], r["role_title"]) == wanted for r in rows):
        raise ValidationError("duplicate_name", entity="person", name=wanted[0])


# ------------------------------------------------------------------------------------------------ audited writes


def _audit_view(diff: Mapping[str, tuple[object, object]]) -> dict[str, tuple[object, object]] | None:
    """The audit rendering of a ``{column: (old, new)}`` change: no ``*_norm`` columns, and withheld columns
    reduced to "empty" (None) or ``AUDIT_WITHHELD``."""
    shown: dict[str, tuple[object, object]] = {}
    for column, (old, new) in diff.items():
        if column.endswith("_norm"):
            continue
        if column in _WITHHELD_COLUMNS:
            old, new = (AUDIT_WITHHELD if old else None), (AUDIT_WITHHELD if new else None)
        shown[column] = (old, new)
    return shown or None


def _insert_person(session: WorkspaceSession, values: Mapping[str, object]) -> int:
    """Insert one person row and its audit row (``store.insert`` would copy e-mail/phone/notes into the audit).

    *values* holds every column of ``_FIELD_COLUMNS`` plus ``notify_json``.
    """
    conn = session.conn
    stamp = store.now()
    with tx(conn):
        person_id = int(
            conn.execute(
                _INSERT_SQL,
                [new_uid(), *(values[c] for c in _FIELD_COLUMNS), values["notify_json"], stamp, stamp],
            ).lastrowid
            or 0
        )
        given = {c: (None, values[c]) for c in _FIELD_COLUMNS if values[c] is not None}
        if values["notify_json"] != "{}":
            given["notify_json"] = (None, values["notify_json"])
        session.record("person", person_id, "person_created", _audit_view(given))
    return person_id


def _update_person_row(
    session: WorkspaceSession, row: sqlite3.Row, values: Mapping[str, object], operation: str
) -> dict[str, tuple[object, object]]:
    """Write the fields of *values* that differ from *row*, with one audit row. Returns ``{column: (old, new)}``."""
    diff = {k: (row[k], v) for k, v in values.items() if row[k] != v}
    if not diff:
        return {}
    merged = {c: diff[c][1] if c in diff else row[c] for c in _FIELD_COLUMNS}
    with tx(session.conn):
        session.conn.execute(_UPDATE_SQL, [*(merged[c] for c in _FIELD_COLUMNS), store.now(), row["id"]])
        session.record("person", row["id"], operation, _audit_view(diff))
    return diff


# ------------------------------------------------------------------------------------------------ notifications


def default_notification_prefs() -> dict[str, dict[str, bool]]:
    """A fresh copy of ``DEFAULT_NOTIFY``."""
    return {group: dict(values) for group, values in DEFAULT_NOTIFY.items()}


def notification_prefs(person: Mapping[str, object] | sqlite3.Row | str | None) -> dict[str, dict[str, bool]]:
    """Effective preferences: defaults overlaid with what is stored (unknown or non-boolean entries are ignored).

    Accepts a person row, the raw ``notify_json`` text, or None (defaults).
    """
    if person is not None and not isinstance(person, str):
        person = person["notify_json"]  # type: ignore[index]
    prefs = default_notification_prefs()
    try:
        stored = json.loads(person) if person else {}
    except (TypeError, ValueError):
        stored = {}
    if isinstance(stored, dict):
        for group, known in _NOTIFY_KEYS.items():
            section = stored.get(group)
            if isinstance(section, dict):
                prefs[group].update({k: v for k, v in section.items() if k in known and isinstance(v, bool)})
    return prefs


def _merged_prefs(base: dict[str, dict[str, bool]], update: object) -> dict[str, dict[str, bool]]:
    """*base* with a partial ``{"channels": {...}, "events": {...}}`` applied; anything unknown is ``invalid_notify``."""
    if not isinstance(update, Mapping) or set(update) - set(_NOTIFY_KEYS):
        raise ValidationError("invalid_notify")
    for group, section in update.items():
        if not isinstance(section, Mapping) or set(section) - set(_NOTIFY_KEYS[group]):
            raise ValidationError("invalid_notify", field=group)
        if not all(isinstance(v, bool) for v in section.values()):
            raise ValidationError("invalid_notify", field=group)
        base[group].update(section)
    return base


def _notify_json(prefs: Mapping[str, object]) -> str:
    return json.dumps(prefs, ensure_ascii=True, sort_keys=True)


def set_notification_prefs(
    session: WorkspaceSession, person_id: int, prefs: Mapping[str, Mapping[str, bool]]
) -> dict[str, dict[str, bool]]:
    """Apply a (partial) preference change and return the full effective preferences.

    ``prefs`` looks like ``{"channels": {"email": True}, "events": {"weekly_summary": True}}``; unknown groups or
    keys and non-boolean values are refused (``invalid_notify``). The complete normalised set is stored.
    """
    session.require_writable()
    conn = session.conn
    with tx(conn):
        row = store.require(conn, "person", person_id)
        merged = _merged_prefs(notification_prefs(row), prefs)
        store.update(
            session, "person", person_id, {"notify_json": _notify_json(merged)},
            kind="person", operation="person_notifications_updated",
        )
    return merged


# ------------------------------------------------------------------------------------------------ CRUD


def create_person(
    session: WorkspaceSession,
    display_name: str,
    *,
    email: str | None = None,
    phone: str | None = None,
    department: str | None = None,
    role_title: str | None = None,
    notes: str | None = None,
    notify: Mapping[str, Mapping[str, bool]] | None = None,
) -> int:
    """Add a person (active). Returns the id. ``notify`` is an optional (partial) preference set."""
    session.require_writable()
    conn = session.conn
    values = _person_values(
        {"display_name": display_name, "email": email, "phone": phone, "department": department,
         "role_title": role_title, "notes": notes}
    )
    values["notify_json"] = (
        _notify_json(_merged_prefs(default_notification_prefs(), notify)) if notify is not None else "{}"
    )
    with tx(conn):
        _ensure_not_duplicate(
            conn, values["name_norm"], values["email"], values["department"], values["role_title"]
        )
        return _insert_person(session, values)


def update_person(session: WorkspaceSession, person_id: int, changes: Mapping[str, object]) -> bool:
    """Change fields (keys: display_name, email, phone, department, role_title, notes). True when something changed.

    Optional fields are cleared with None or an empty string. Archived people may be edited. Use
    ``set_notification_prefs`` for notification preferences.
    """
    session.require_writable()
    unknown = set(changes) - _EDITABLE
    if unknown:
        raise ValueError(f"unknown field(s): {sorted(unknown)}")
    conn = session.conn
    values = _person_values(changes)
    with tx(conn):
        row = store.require(conn, "person", person_id)
        if row["archived_at"] is None:
            def after(column: str) -> object:  # the value the person will have once the change is applied
                return values[column] if column in values else row[column]

            _ensure_not_duplicate(
                conn, after("name_norm"), after("email"), after("department"), after("role_title"),
                exclude_id=person_id,
            )
        return bool(_update_person_row(session, row, values, "person_updated"))


def archive_person(session: WorkspaceSession, person_id: int) -> None:
    """Make a person inactive. References stay intact; new assignments are refused. Idempotent."""
    session.require_writable()
    with tx(session.conn):
        row = store.require(session.conn, "person", person_id)
        if row["archived_at"] is None:
            store.update(
                session, "person", person_id, {"archived_at": store.now()}, kind="person", operation="person_archived"
            )


def restore_person(session: WorkspaceSession, person_id: int) -> None:
    """Make an inactive person active again (``duplicate_name`` if the same person was entered meanwhile)."""
    session.require_writable()
    conn = session.conn
    with tx(conn):
        row = store.require(conn, "person", person_id)
        if row["archived_at"] is None:
            return
        _ensure_not_duplicate(
            conn, row["name_norm"], row["email"], row["department"], row["role_title"], exclude_id=person_id
        )
        store.update(session, "person", person_id, {"archived_at": None}, kind="person", operation="person_restored")


def delete_person(session: WorkspaceSession, person_id: int) -> None:
    """Delete a person nothing refers to. ``in_use`` otherwise (archive them instead).

    "Refers" is every foreign key that points at ``person`` (found in the schema), archived work included. The audit
    row says only that the person was deleted.
    """
    session.require_writable()
    conn = session.conn
    with tx(conn):
        store.require(conn, "person", person_id)
        if person_references(conn, person_id, include_archived=True).total_references:
            raise ValidationError("in_use", entity="person", id=person_id)
        try:
            conn.execute("DELETE FROM person WHERE id = ?", (person_id,))
        except sqlite3.IntegrityError as exc:  # a reference the count above does not know about
            raise ValidationError("in_use", entity="person", id=person_id, detail=str(exc)) from exc
        session.record("person", person_id, "person_deleted")


def ensure_active_person(conn: sqlite3.Connection, person_id: int) -> sqlite3.Row:
    """The person row for a NEW assignment: ``entity_not_found`` / ``archived_ref`` (inactive person)."""
    return ensure_active(conn, "person", person_id)


# ------------------------------------------------------------------------------------------------ reads


def get_person(conn: sqlite3.Connection, person_id: int) -> sqlite3.Row | None:
    return store.get(conn, "person", person_id)


def list_people(
    conn: sqlite3.Connection, include_archived: bool = False, query: str | None = None
) -> list[sqlite3.Row]:
    """People ordered by name (then id), inactive ones last. ``query`` filters: every word must occur in the name,
    e-mail, department or role (niqqud, final letters, case, quote variants and bidi marks ignored, so text pasted
    from an ``ltr()`` display still finds the person)."""
    rows = conn.execute(
        "SELECT * FROM person WHERE (? OR archived_at IS NULL) ORDER BY archived_at IS NOT NULL, name_norm, id",
        (int(include_archived),),
    ).fetchall()
    words = name_key(query).split()
    if not words:
        return rows
    return [r for r in rows if _matches(r, words)]


def _matches(row: sqlite3.Row, words: Sequence[str]) -> bool:
    haystack = " ".join(
        name_key(row[col]) for col in ("display_name", "email", "department", "role_title") if row[col]
    )
    return all(word in haystack for word in words)


# ------------------------------------------------------------------------------------------------ references


@dataclass(frozen=True)
class PersonReferences:
    """Where a person is attached. Role counts are per role (a person may hold several roles in one project)."""

    person_id: int
    project_roles: Mapping[str, int]  # leader / participant / reviewer / observer -> number of projects
    task_roles: Mapping[str, int]  # owner / collaborator / reviewer / observer -> number of tasks
    projects_total: int  # distinct projects with any role
    projects_led: int  # distinct projects they lead
    tasks_total: int  # distinct tasks with any role
    tasks_owned: int  # distinct tasks they own
    steps_assigned: int
    stages_owned: int
    deliverables_owned: int
    field_values: int  # custom-field values that point at this person
    # "table.column" -> rows, for every other foreign key to ``person`` the schema has (non-zero entries only)
    other_references: Mapping[str, int] = field(default_factory=dict)

    @property
    def projects_involved(self) -> int:
        """Projects where they hold only non-leader roles (``projects_led + projects_involved == projects_total``)."""
        return self.projects_total - self.projects_led

    @property
    def tasks_involved(self) -> int:
        """Tasks where they hold only non-owner roles (``tasks_owned + tasks_involved == tasks_total``)."""
        return self.tasks_total - self.tasks_owned

    @property
    def total_references(self) -> int:
        """Every kind of reference (with ``include_archived=True``, archived work included): what blocks deleting
        the person."""
        return (
            self.projects_total + self.tasks_total + self.steps_assigned + self.stages_owned
            + self.deliverables_owned + self.field_values + sum(self.other_references.values())
        )


_PROJECT_ROLE_SQL = (
    "SELECT pm.role AS role, COUNT(*) AS n FROM project_member pm JOIN project p ON p.id = pm.project_id"
    " WHERE pm.person_id = ? AND (? OR p.archived_at IS NULL) GROUP BY pm.role"
)
_TASK_ROLE_SQL = (
    "SELECT tm.role AS role, COUNT(*) AS n FROM task_member tm JOIN task k ON k.id = tm.task_id"
    " WHERE tm.person_id = ? AND (? OR k.archived_at IS NULL) GROUP BY tm.role"
)
_PROJECT_DISTINCT_SQL = (
    "SELECT COUNT(DISTINCT pm.project_id) AS total,"
    " COUNT(DISTINCT CASE WHEN pm.role = 'leader' THEN pm.project_id END) AS own"
    " FROM project_member pm JOIN project p ON p.id = pm.project_id"
    " WHERE pm.person_id = ? AND (? OR p.archived_at IS NULL)"
)
_TASK_DISTINCT_SQL = (
    "SELECT COUNT(DISTINCT tm.task_id) AS total,"
    " COUNT(DISTINCT CASE WHEN tm.role = 'owner' THEN tm.task_id END) AS own"
    " FROM task_member tm JOIN task k ON k.id = tm.task_id"
    " WHERE tm.person_id = ? AND (? OR k.archived_at IS NULL)"
)
# "Current work" (:all = 0) leaves out steps that were removed and anything that belongs to an archived task or
# project; stage and deliverable instances belong to the task or project their workflow instance runs on.
_OTHER_REFERENCES_SQL = (
    "SELECT (SELECT COUNT(*) FROM step s JOIN task k ON k.id = s.task_id"
    "         WHERE s.assignee_id = :id AND (:all OR (s.removed_at IS NULL AND k.archived_at IS NULL))) AS steps,"
    " (SELECT COUNT(*) FROM stage_instance si JOIN workflow_instance wi ON wi.id = si.instance_id"
    "         LEFT JOIN task k ON k.id = wi.task_id LEFT JOIN project p ON p.id = wi.project_id"
    "         WHERE si.owner_person_id = :id AND (:all OR (k.archived_at IS NULL AND p.archived_at IS NULL)))"
    "   AS stages,"
    " (SELECT COUNT(*) FROM deliverable_instance di JOIN stage_instance si ON si.id = di.stage_instance_id"
    "         JOIN workflow_instance wi ON wi.id = si.instance_id"
    "         LEFT JOIN task k ON k.id = wi.task_id LEFT JOIN project p ON p.id = wi.project_id"
    "         WHERE di.owner_person_id = :id AND (:all OR (k.archived_at IS NULL AND p.archived_at IS NULL)))"
    "   AS deliverables,"
    " (SELECT COUNT(*) FROM task_field_value f JOIN task k ON k.id = f.task_id"
    "         WHERE f.v_person_id = :id AND (:all OR k.archived_at IS NULL))"
    " + (SELECT COUNT(*) FROM project_field_value f JOIN project p ON p.id = f.project_id"
    "         WHERE f.v_person_id = :id AND (:all OR p.archived_at IS NULL)) AS field_values"
)
# Every foreign key that points at ``person`` (a later phase adds more: the delete check must not miss them).
_PERSON_FOREIGN_KEYS_SQL = (
    'SELECT m.name AS tbl, f."from" AS col FROM sqlite_master AS m, pragma_foreign_key_list(m.name) AS f'
    " WHERE m.type = 'table' AND lower(f.\"table\") = 'person' ORDER BY m.name, f.id"
)
# The foreign keys the counts above already cover.
_COUNTED_FOREIGN_KEYS: Final = frozenset(
    {
        ("project_member", "person_id"),
        ("task_member", "person_id"),
        ("step", "assignee_id"),
        ("stage_instance", "owner_person_id"),
        ("deliverable_instance", "owner_person_id"),
        ("task_field_value", "v_person_id"),
        ("project_field_value", "v_person_id"),
    }
)


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _other_references(conn: sqlite3.Connection, person_id: int) -> dict[str, int]:
    """Rows in tables/columns that reference ``person`` but are not counted individually (non-zero only)."""
    found: dict[str, int] = {}
    for row in conn.execute(_PERSON_FOREIGN_KEYS_SQL).fetchall():
        if (row["tbl"], row["col"]) in _COUNTED_FOREIGN_KEYS:
            continue
        # Identifiers come from the database's own schema and are quoted; the value is a parameter.
        sql = "SELECT COUNT(*) FROM " + _quote_identifier(row["tbl"]) + " WHERE " + _quote_identifier(row["col"]) + " = ?"  # noqa: S608
        rows = int(conn.execute(sql, (person_id,)).fetchone()[0])
        if rows:
            found[f"{row['tbl']}.{row['col']}"] = rows
    return found


def person_references(
    conn: sqlite3.Connection, person_id: int, *, include_archived: bool = True
) -> PersonReferences:
    """Counts of what a person is attached to, split by role, plus every other reference.

    ``include_archived=False`` is the "current work" view of a person page: archived projects/tasks, everything
    that belongs to them (steps, stage and deliverable instances, custom-field values) and removed steps are left
    out. The default counts everything, which is what deletion must check. ``other_references`` (foreign keys a
    later phase added) is always complete.
    """
    store.require(conn, "person", person_id)
    flag = int(include_archived)
    project_roles = dict.fromkeys(PROJECT_ROLES, 0)
    task_roles = dict.fromkeys(TASK_ROLES, 0)
    for row in conn.execute(_PROJECT_ROLE_SQL, (person_id, flag)):
        project_roles[row["role"]] = row["n"]
    for row in conn.execute(_TASK_ROLE_SQL, (person_id, flag)):
        task_roles[row["role"]] = row["n"]
    projects = conn.execute(_PROJECT_DISTINCT_SQL, (person_id, flag)).fetchone()
    tasks = conn.execute(_TASK_DISTINCT_SQL, (person_id, flag)).fetchone()
    other = conn.execute(_OTHER_REFERENCES_SQL, {"id": person_id, "all": flag}).fetchone()
    return PersonReferences(
        person_id=person_id,
        project_roles=project_roles,
        task_roles=task_roles,
        projects_total=projects["total"],
        projects_led=projects["own"],
        tasks_total=tasks["total"],
        tasks_owned=tasks["own"],
        steps_assigned=other["steps"],
        stages_owned=other["stages"],
        deliverables_owned=other["deliverables"],
        field_values=other["field_values"],
        other_references=_other_references(conn, person_id),
    )


# ------------------------------------------------------------------------------------------------ person page data


@dataclass(frozen=True)
class WorkItem:
    """One project or task a person is attached to, with the roles they hold in it (canonical role order)."""

    kind: str  # "project" | "task"
    id: int
    title: str
    state: str  # one of ``constants.STATES``
    current_due: str | None  # ISO date; judge it with ``core.deadlines``
    progress_pct: float | None  # the cached figure stored on the record (None = never computed)
    effort_h: float | None  # planned (projects) / estimated (tasks) effort in hours: the workload measure
    parent_id: int | None  # parent project (projects) / owning project (tasks)
    roles: tuple[str, ...]
    archived: bool


@dataclass(frozen=True)
class PersonWork:
    """Everything a person page lists: projects and tasks, with ownership told apart from collaboration."""

    projects: tuple[WorkItem, ...]
    tasks: tuple[WorkItem, ...]

    @property
    def projects_led(self) -> tuple[WorkItem, ...]:
        return tuple(item for item in self.projects if "leader" in item.roles)

    @property
    def projects_involved(self) -> tuple[WorkItem, ...]:
        return tuple(item for item in self.projects if "leader" not in item.roles)

    @property
    def tasks_owned(self) -> tuple[WorkItem, ...]:
        return tuple(item for item in self.tasks if "owner" in item.roles)

    @property
    def tasks_collaborative(self) -> tuple[WorkItem, ...]:
        """Tasks the person is on without owning them (collaborator, reviewer or observer)."""
        return tuple(item for item in self.tasks if "owner" not in item.roles)


_PROJECT_WORK_SQL = (
    "SELECT p.id AS id, p.name AS title, p.state AS state, p.current_due AS due, p.progress_pct AS pct,"
    " p.effort_planned_h AS effort, p.parent_id AS parent_id, p.archived_at IS NOT NULL AS archived, pm.role AS role"
    " FROM project_member pm JOIN project p ON p.id = pm.project_id"
    " WHERE pm.person_id = ? AND (? OR p.archived_at IS NULL)"
    " ORDER BY p.archived_at IS NOT NULL, p.current_due IS NULL, p.current_due, p.name_norm, p.id"
)
_TASK_WORK_SQL = (
    "SELECT k.id AS id, k.title AS title, k.state AS state, k.current_due AS due, k.progress_pct AS pct,"
    " k.estimated_effort_h AS effort, k.project_id AS parent_id, k.archived_at IS NOT NULL AS archived,"
    " tm.role AS role"
    " FROM task_member tm JOIN task k ON k.id = tm.task_id"
    " WHERE tm.person_id = ? AND (? OR k.archived_at IS NULL)"
    " ORDER BY k.archived_at IS NOT NULL, k.current_due IS NULL, k.current_due, k.title_norm, k.id"
)


def _work_items(
    conn: sqlite3.Connection, sql: str, kind: str, role_order: Sequence[str], person_id: int, flag: int
) -> tuple[WorkItem, ...]:
    """Fold the one-row-per-role result of *sql* into one ``WorkItem`` per record, keeping the SQL order."""
    by_id: dict[int, dict[str, object]] = {}
    for row in conn.execute(sql, (person_id, flag)):
        entry = by_id.setdefault(row["id"], {"row": row, "roles": set()})
        entry["roles"].add(row["role"])  # type: ignore[union-attr]
    return tuple(
        WorkItem(
            kind=kind, id=row_id, title=entry["row"]["title"], state=entry["row"]["state"],  # type: ignore[index]
            current_due=entry["row"]["due"], progress_pct=entry["row"]["pct"],  # type: ignore[index]
            effort_h=entry["row"]["effort"], parent_id=entry["row"]["parent_id"],  # type: ignore[index]
            roles=tuple(r for r in role_order if r in entry["roles"]),  # type: ignore[operator]
            archived=bool(entry["row"]["archived"]),  # type: ignore[index]
        )
        for row_id, entry in by_id.items()
    )


def person_work(conn: sqlite3.Connection, person_id: int, *, include_archived: bool = False) -> PersonWork:
    """The projects and tasks a person is attached to (``entity_not_found`` for an unknown person).

    Ordered by due date (undated last), then name; archived work (only with ``include_archived``) comes last.
    Figures are read from the records as stored: the service invents nothing, so ``progress_pct`` may be None.
    Follow-ups are not part of this result: the workspace has no follow-up records yet.
    """
    store.require(conn, "person", person_id)
    flag = int(include_archived)
    return PersonWork(
        projects=_work_items(conn, _PROJECT_WORK_SQL, "project", PROJECT_ROLES, person_id, flag),
        tasks=_work_items(conn, _TASK_WORK_SQL, "task", TASK_ROLES, person_id, flag),
    )
