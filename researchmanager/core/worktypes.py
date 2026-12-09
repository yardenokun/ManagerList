"""User-defined work types, typed custom fields and their values (service layer, Qt-free).

Scope (spec section 10, plus the "type-specific fields in filters" sentence of section 12)

* **Work types**: create / update / duplicate / archive / restore / list, default workflow link. Names are unique
  among live types. Archived types stay readable and keep serving the records that already use them, but they are
  not editable until restored (``worktype_archived_edit``). A type's icon must be one of the bundled icons
  (``icon_names()``), so a stored icon can always be drawn; ``worktype_icon_unknown`` otherwise.
* **Fields** (``field_definition``): typed, with a stable machine ``key`` and ``data_type`` that never change
  (service refusal *and* DB trigger ``field_immutable``). Archive/restore instead of delete: a field that was ever
  defined keeps its stored values readable. Positions are plain sort keys (ties resolve by creation order).
* **Choices** (``field_choice``): added, renamed, recoloured, reordered and archived - never deleted. An archived
  choice keeps its label for history, is not offered for new values and may stay on records that already hold it.
* **Validation rules**: a closed vocabulary - ``min`` / ``max`` (number, date) and ``max_length`` (text, longtext).
  Anything else (regex, expressions, unknown keys) is refused; nothing here ever executes user content.
* **Values** (``set_values`` / ``get_values``): strict per-type validation and the typed storage columns declared by
  ``constants.FIELD_VALUE_COLUMN`` (multichoice uses ``*_field_choice``). ``None`` (or a blank string / empty list)
  clears a value: an empty value is the absence of a row.
* **Metadata** (``describe_fields``): frozen ``FieldSpec`` / ``ChoiceSpec`` objects in position order. Forms, filter
  bars, table columns and Excel columns are generated from them.

Behaviours worth knowing (each one is covered by a test)

* Required fields are *not* enforced on save: a draft task must always be saveable, and clearing a required value is
  allowed. ``missing_required`` reports the unmet ones; ``require_complete`` raises with a Hebrew message. The
  workflow engine (stage gates) and the UI call them when they want enforcement. ``field_ids`` lets a stage demand
  fields that are optional elsewhere.
* A reference that is *already stored* (an archived choice, an archived person) may stay when the record is saved
  again unchanged; choosing an archived choice/person as a NEW value is refused (``archived_ref``).
* ``resource`` values are positive integers; the ``resource`` table arrives in phase 3, so only the type is
  validated here (the column has no foreign key yet).
* Values of fields that belong to a type the record no longer has stay stored but are hidden from ``get_values``
  (``include_other_types=True`` shows them). They come back when the record gets that type again.
* Rule changes and archived choices never rewrite stored values; rules apply to values that are set from then on.
  A value that equals the stored one is therefore accepted by ``set_values`` even when it would no longer pass the
  (tightened) rules - a form that re-submits every field can still save the others. A changed value is checked.
* Ids that no row can have (beyond the database's 64-bit range) mean "not found" / "not a valid value", never a
  driver ``OverflowError``; ``bool`` / ``str`` / ``float`` ids are ``invalid_value``. Text containing NUL or a lone
  UTF-16 surrogate is refused (``invalid_value`` / ``fieldvalue_type``) before it reaches the driver.
* Readers tolerate what direct writers (the seed, a template import) may have stored: ``rules_json`` /
  ``default_json`` of the wrong shape read as "no such rule / default" (logged) instead of failing the form.
* ``FieldSpec`` is immutable *and hashable* (``rules`` is a ``FrozenRules``), so forms can key widgets by spec.
* ``set_values`` is a modification of the record: it moves the task's / project's ``updated_at`` (one audit row
  ``field_values_set`` carries the change; no second row for the parent).
* Everything that writes takes a writable session, is audited and atomic (a failure midway rolls everything back).
  Reads take a plain connection and work in read-only sessions.
* ``duplicate_work_type`` copies live fields and live choices. Keys are scoped to their type / field, so the copy
  keeps them; ids and uids are new. The ``is_builtin`` flag is not copied.

Storage formats (for code that writes rows directly, such as the seed)

* ``field_definition.key``: ``[a-z][a-z0-9_]+`` (two or more characters), ``field_choice.key``:
  ``[a-z0-9][a-z0-9_]+``. Generated keys are ``f<n>`` / ``c<n>``.
* ``rules_json``: a JSON object with only ``min`` / ``max`` (number: numbers, date: ISO date strings) or
  ``max_length`` (integer); ``NULL`` when there are no rules.
* ``default_json``: JSON of the value in its natural form - string (text, longtext, date), number, boolean, person
  or resource id; a choice default is the choice *key* (string), a multichoice default a list of choice keys.
* Typed value rows follow ``constants.FIELD_VALUE_COLUMN``; numbers are REAL, booleans 0/1.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import re
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from types import MappingProxyType
from typing import Any

from researchmanager import app_paths
from researchmanager.core import store
from researchmanager.core.constants import FIELD_TYPES, FIELD_VALUE_COLUMN, PROGRESS_MODES
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import fmt_iso_date, t

__all__ = [
    "ChoiceSpec",
    "FieldSpec",
    "FrozenRules",
    "add_choice",
    "apply_defaults",
    "archive_choice",
    "archive_field",
    "archive_work_type",
    "create_field",
    "create_work_type",
    "default_values",
    "describe_fields",
    "duplicate_work_type",
    "entity_fields",
    "field_type_choices",
    "field_type_label",
    "get_field",
    "get_values",
    "get_work_type",
    "icon_names",
    "list_choices",
    "list_work_types",
    "missing_required",
    "normalize_rules",
    "recolor_choice",
    "rename_choice",
    "reorder_choices",
    "reorder_fields",
    "require_complete",
    "restore_choice",
    "restore_field",
    "restore_work_type",
    "set_default_workflow",
    "set_values",
    "update_field",
    "update_work_type",
    "usage_counts",
]

ENTITY_KINDS = ("task", "project")
APPLIES_TO = {"task": "applies_task", "project": "applies_project", "subproject": "applies_subproject"}

# Machine keys: at least two characters. The schema's CHECK (``GLOB '[a-z][a-z0-9_]*'``) is a glob, not a regex: it
# demands a letter plus ONE more [a-z0-9_] character and then accepts anything, so a one-character key cannot be
# stored and "ab C!" would pass. The service enforces the intended full pattern (and the two-character minimum).
KEY_RE = re.compile(r"[a-z][a-z0-9_]+")
CHOICE_KEY_RE = re.compile(r"[a-z0-9][a-z0-9_]+")
GENERATED_FIELD_KEY_RE = re.compile(r"f(\d+)")
GENERATED_CHOICE_KEY_RE = re.compile(r"c(\d+)")
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
ICON_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
NUMBER_RE = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")
ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

NAME_MAX = 200
DESCRIPTION_MAX = 5000
HELP_MAX = 2000
UNIT_MAX = 50
KEY_MAX = 40
TEXT_MAX = 1000
LONGTEXT_MAX = 50_000
POSITION_MAX = 1_000_000
AUDIT_TEXT_MAX = 200
REASON_MAX = 1000

# The database stores ids as signed 64-bit integers: anything outside is a value no row can have (and the driver
# raises OverflowError for it), so it is treated as "not found" / "not a valid id" instead of reaching SQLite.
DB_INT_MIN = -(2**63)
DB_INT_MAX = 2**63 - 1

_LOG = logging.getLogger(__name__)

# Which rule keys each data type understands (everything else is refused).
RULE_KEYS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "number": frozenset({"min", "max"}),
        "date": frozenset({"min", "max"}),
        "text": frozenset({"max_length"}),
        "longtext": frozenset({"max_length"}),
    }
)

_VALUE_COLUMNS = ("v_text", "v_num", "v_date", "v_bool", "v_person_id", "v_choice_id", "v_resource_id")
_COPIED_FIELD_COLUMNS = (
    "key", "label", "help_text", "data_type", "unit", "required", "default_json", "rules_json", "position",
)  # fmt: skip
_TYPE_UPDATABLE = frozenset(
    {
        "name", "description", "applies_task", "applies_project", "applies_subproject", "color", "icon",
        "default_category_id", "default_progress_mode", "sort_order",
    }
)  # fmt: skip
_FIELD_UPDATABLE = frozenset({"label", "help_text", "unit", "required", "default", "rules", "position"})
_FIELD_IMMUTABLE = frozenset({"key", "data_type", "work_type_id"})
_CHOICE_TYPES = ("choice", "multichoice")


# ======================================================================================================== metadata


@dataclass(frozen=True)
class ChoiceSpec:
    """One option of a choice / multichoice field. Archived options are only listed on request."""

    id: int
    uid: str
    key: str
    label: str
    color: str | None
    position: int
    archived: bool


class FrozenRules(Mapping[str, Any]):
    """Read-only, hashable view of a field's validation rules (what ``FieldSpec.rules`` holds).

    A ``MappingProxyType`` would do for immutability, but it is not hashable and would make every ``FieldSpec``
    unhashable (forms key their widgets by spec). Equality is the ``Mapping`` one: ``rules == {"min": 1}`` works.
    """

    __slots__ = ("_items",)

    def __init__(self, rules: Mapping[str, object] | None = None) -> None:
        self._items: tuple[tuple[str, object], ...] = tuple(sorted((rules or {}).items()))

    def __getitem__(self, key: str) -> Any:
        for name, value in self._items:
            if name == key:
                return value
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return (name for name, _ in self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __hash__(self) -> int:
        return hash(self._items)

    def __repr__(self) -> str:
        return f"FrozenRules({dict(self._items)!r})"


@dataclass(frozen=True)
class FieldSpec:
    """Everything a generated form, filter, table column or Excel column needs to know about one field.

    ``default`` is the decoded stored default: scalars as-is, choice defaults are choice *keys* (``set_values``
    accepts keys, so a default can be passed straight through), multichoice defaults a tuple of keys.
    ``rules`` is read-only (and hashable, so a spec can be a dict key or set member). ``choices`` is ordered by
    position (archived ones, when included, come last).
    """

    id: int
    uid: str
    work_type_id: int
    key: str
    label: str
    help: str | None
    data_type: str
    unit: str | None
    required: bool
    default: object
    rules: Mapping[str, object]
    position: int
    archived: bool
    choices: tuple[ChoiceSpec, ...] = ()

    @property
    def type_label(self) -> str:
        """Hebrew display name of the data type."""
        return field_type_label(self.data_type)

    def choice(self, ref: int | str) -> ChoiceSpec | None:
        """Look a choice up by id (int) or key (str); None when it is not one of this field's choices."""
        for item in self.choices:
            if (isinstance(ref, int) and item.id == ref) or (isinstance(ref, str) and item.key == ref):
                return item
        return None


def field_type_label(data_type: str) -> str:
    """Hebrew display name of a field data type (``constants.FIELD_TYPES``)."""
    if data_type not in FIELD_TYPES:
        raise ValueError(f"unknown field data type {data_type!r}")
    return t("worktype.fieldtype." + data_type)


def field_type_choices() -> list[tuple[str, str]]:
    """``[(data_type, Hebrew label), ...]`` in the canonical order, for combo boxes."""
    return [(name, field_type_label(name)) for name in FIELD_TYPES]


# ======================================================================================================== helpers


def _guard[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """Turn a predictable database failure into a Hebrew-mapped ``ValidationError``.

    ``IntegrityError`` (a unique name, the immutability trigger) is the expected one. ``OverflowError`` and
    ``UnicodeEncodeError`` are the driver refusing a value it cannot store (an integer beyond 64 bits, a lone
    UTF-16 surrogate); the validators below catch those up front, this is the last line of defence so that a
    value nobody thought of still reaches the user as a Hebrew message instead of a crash (the transaction has
    already been rolled back when it gets here).
    """

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return func(*args, **kwargs)
        except sqlite3.IntegrityError as exc:
            raise _integrity_error(exc) from exc
        except (OverflowError, UnicodeEncodeError) as exc:
            raise ValidationError("invalid_value", detail=f"{type(exc).__name__}: {exc}") from exc

    return wrapper


def _integrity_error(exc: sqlite3.IntegrityError) -> ValidationError:
    text = str(exc)
    if "field_immutable" in text:
        return ValidationError("worktype_field_immutable", detail=text)
    if "UNIQUE constraint failed" in text:
        return ValidationError("duplicate_name", detail=text)
    return ValidationError("invalid_value", detail=text)


def _storable(text: str) -> bool:
    """True when the text can be written to the database: no NUL, and no lone UTF-16 surrogate (a Qt clipboard
    string can carry one; it cannot be encoded as UTF-8, so the sqlite3 driver would raise)."""
    if "\x00" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _text(value: object, *, required: bool, field: str, max_len: int) -> str | None:
    """Trimmed text, ``None`` when blank. Only ``str`` is accepted; NUL and lone surrogates are refused."""
    if value is not None and (not isinstance(value, str) or not _storable(value)):
        raise ValidationError("invalid_value", field=field)
    return store.clean_text(value, required=required, field=field, max_len=max_len)


def _int_id(value: object, field: str) -> int:
    """A positive integer (never a ``bool``). Whether a row has that id is ``_require``'s question: an id beyond the
    database range is simply "not found", like any other id nobody has."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError("invalid_value", field=field)
    return value


def _is_row_id(value: object) -> bool:
    """True for an ``int`` (not ``bool``) within the database's 64-bit range."""
    return isinstance(value, int) and not isinstance(value, bool) and DB_INT_MIN <= value <= DB_INT_MAX


def _require(conn: sqlite3.Connection, table: str, row_id: object) -> sqlite3.Row:
    """``store.require`` for ids that come from callers: a non-integer id (``bool``, ``str``, ``float``, objects)
    is ``invalid_value`` instead of matching by SQLite affinity or raising ``ProgrammingError``, and an integer no
    row can have (beyond 64 bits) is ``entity_not_found`` instead of the driver's ``OverflowError``."""
    if isinstance(row_id, bool) or not isinstance(row_id, int):
        raise ValidationError("invalid_value", field="id", detail=f"{table} id must be an integer")
    if not _is_row_id(row_id):
        raise ValidationError("entity_not_found", entity=table, id=row_id)
    return store.require(conn, table, row_id)


def _flag(value: object, field: str) -> int:
    """A boolean flag stored as 0/1; accepts ``bool`` or the integers 0/1."""
    if isinstance(value, bool) or (isinstance(value, int) and value in (0, 1)):
        return int(value)
    raise ValidationError("invalid_value", field=field)


def _position(value: object, field: str = "position") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= POSITION_MAX:
        raise ValidationError("invalid_value", field=field)
    return value


def _pattern_text(value: object, pattern: re.Pattern[str], field: str) -> str | None:
    """Trimmed text that must match ``pattern`` entirely; ``None`` when blank."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError("invalid_value", field=field)
    text = value.strip()
    if not text:
        return None
    if not pattern.fullmatch(text):
        raise ValidationError("invalid_value", field=field)
    return text


def _color(value: object) -> str | None:
    """``#rrggbb`` (stored lower-case) or None."""
    text = _pattern_text(value, COLOR_RE, "color")
    return text.lower() if text else None


def icon_names() -> list[str]:
    """Names of the bundled icons (``resources/icons/<name>.svg``), sorted: what a work type may use as its icon."""
    folder = app_paths.icons_dir()
    return sorted(p.stem for p in folder.glob("*.svg") if ICON_RE.fullmatch(p.stem)) if folder.is_dir() else []


def _icon(value: object, current: object = None) -> str | None:
    """An icon of the bundled set (``icon_names()``) or None. The name pattern is checked first, so it can never
    point outside the icon folder; the icon the type already holds is kept even if the bundle changed since."""
    name = _pattern_text(value, ICON_RE, "icon")
    if name is None or name == current:
        return name
    if not (app_paths.icons_dir() / f"{name}.svg").is_file():
        raise ValidationError("worktype_icon_unknown", field="icon")
    return name


def _fmt_number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _ensure_unique_label(rows: Iterable[sqlite3.Row], label: str, exclude_id: int | None = None) -> None:
    target = store.norm(label)
    for row in rows:
        if row["id"] != exclude_id and store.norm(row["label"]) == target:
            raise ValidationError("duplicate_name", field="label")


def _check_permutation(requested: object, live: Sequence[int]) -> list[int]:
    """The requested order must name every live item exactly once."""
    if isinstance(requested, (str, bytes)) or not isinstance(requested, Iterable):
        raise ValidationError("worktype_reorder_mismatch")
    order = list(requested)
    bad_type = any(isinstance(i, bool) or not isinstance(i, int) for i in order)
    if bad_type or len(order) != len(set(order)) or set(order) != set(live):
        raise ValidationError("worktype_reorder_mismatch")
    return order


# ======================================================================================================== work types


def get_work_type(conn: sqlite3.Connection, work_type_id: int) -> sqlite3.Row:
    """One work type row (archived types included). Raises ``entity_not_found``."""
    return _require(conn, "work_type", work_type_id)


def list_work_types(
    conn: sqlite3.Connection, *, include_archived: bool = False, applies_to: str | None = None
) -> list[sqlite3.Row]:
    """Work types ordered by ``sort_order`` then name; ``applies_to`` is "task", "project" or "subproject"."""
    if applies_to is not None and (not isinstance(applies_to, str) or applies_to not in APPLIES_TO):
        raise ValidationError("invalid_value", field="applies_to")
    rows = conn.execute(
        "SELECT * FROM work_type WHERE (? = 1 OR archived_at IS NULL) ORDER BY sort_order, name_norm, id",
        (int(include_archived),),
    ).fetchall()
    if applies_to is None:
        return rows
    column = APPLIES_TO[applies_to]
    return [row for row in rows if row[column]]


def usage_counts(conn: sqlite3.Connection, work_type_id: int) -> dict[str, int]:
    """How many records use the type: ``{"task": n, "project": n, "subproject": n}`` (archived records count)."""
    _require(conn, "work_type", work_type_id)
    tasks = conn.execute("SELECT COUNT(*) FROM task WHERE work_type_id = ?", (work_type_id,)).fetchone()[0]
    projects = conn.execute(
        "SELECT COALESCE(SUM(parent_id IS NULL), 0), COALESCE(SUM(parent_id IS NOT NULL), 0) "
        "FROM project WHERE work_type_id = ?",
        (work_type_id,),
    ).fetchone()
    return {"task": int(tasks), "project": int(projects[0]), "subproject": int(projects[1])}


def _live_type(conn: sqlite3.Connection, work_type_id: int) -> sqlite3.Row:
    row = _require(conn, "work_type", work_type_id)
    if row["archived_at"] is not None:
        raise ValidationError("worktype_archived_edit", entity="work_type", id=work_type_id)
    return row


def _name_taken(conn: sqlite3.Connection, name: str, exclude_id: int | None = None) -> bool:
    row = conn.execute(
        "SELECT 1 FROM work_type WHERE name_norm = ? AND archived_at IS NULL AND id IS NOT ?",
        (store.norm(name), exclude_id),
    ).fetchone()
    return row is not None


def _ensure_unique_name(conn: sqlite3.Connection, name: str, exclude_id: int | None = None) -> None:
    if _name_taken(conn, name, exclude_id):
        raise ValidationError("duplicate_name", field="name")


def _live_category_id(conn: sqlite3.Connection, value: object, current: object = None) -> int | None:
    """Default category: must exist and be live (a category that was archived later may stay)."""
    if value is None:
        return None
    category_id = _int_id(value, "default_category_id")
    if category_id == current:
        return category_id
    row = _require(conn, "category", category_id)
    if row["archived_at"] is not None:
        raise ValidationError("archived_ref", entity="category", id=category_id)
    return category_id


def _clean_type_values(
    conn: sqlite3.Connection, raw: Mapping[str, object], current: sqlite3.Row | None = None
) -> dict[str, object]:
    """Validate the supplied work type attributes only (partial dict for update, full dict for create)."""
    unknown = set(raw) - _TYPE_UPDATABLE
    if unknown:
        raise ValueError(f"unknown work type attribute(s): {sorted(unknown)}")
    out: dict[str, object] = {}
    for key, value in raw.items():
        if key == "name":
            out[key] = _text(value, required=True, field="name", max_len=NAME_MAX)
        elif key == "description":
            out[key] = _text(value, required=False, field="description", max_len=DESCRIPTION_MAX)
        elif key in APPLIES_TO.values():
            out[key] = _flag(value, key)
        elif key == "color":
            out[key] = _color(value)
        elif key == "icon":
            out[key] = _icon(value, current[key] if current is not None else None)
        elif key == "default_category_id":
            out[key] = _live_category_id(conn, value, current[key] if current is not None else None)
        elif key == "default_progress_mode":
            if value not in PROGRESS_MODES:
                raise ValidationError("invalid_value", field=key)
            out[key] = value
        else:  # sort_order
            out[key] = _position(value, key)
    return out


def _check_applies(conn: sqlite3.Connection, before: Mapping[str, object] | None, after: Mapping[str, object]) -> None:
    """At least one entity kind; no kind may be dropped while records of that kind use the type."""
    if sum(int(bool(after[column])) for column in APPLIES_TO.values()) < 1:
        raise ValidationError("worktype_applies_none")
    if before is None:
        return
    usage = usage_counts(conn, int(before["id"]))
    for kind, column in APPLIES_TO.items():
        if before[column] and not after[column] and usage[kind] > 0:
            raise ValidationError("worktype_applies_in_use", entity=t("worktype.entity." + kind))


@_guard
def create_work_type(
    session: WorkspaceSession,
    name: str,
    *,
    description: str | None = None,
    applies_task: bool = True,
    applies_project: bool = False,
    applies_subproject: bool = False,
    color: str | None = None,
    icon: str | None = None,
    default_category_id: int | None = None,
    default_progress_mode: str = "auto",
) -> int:
    """Create a work type and return its id. The name must be unique among live types."""
    session.require_writable()
    conn = session.conn
    clean = _clean_type_values(
        conn,
        {
            "name": name,
            "description": description,
            "applies_task": applies_task,
            "applies_project": applies_project,
            "applies_subproject": applies_subproject,
            "color": color,
            "icon": icon,
            "default_category_id": default_category_id,
            "default_progress_mode": default_progress_mode,
        },
    )
    _check_applies(conn, None, clean)
    _ensure_unique_name(conn, str(clean["name"]))
    clean["sort_order"] = _next_type_order(conn)
    return store.insert(
        session, "work_type", store.add_norm(clean), kind="work_type", operation="work_type_created"
    )


def _next_type_order(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM work_type").fetchone()[0])


@_guard
def update_work_type(session: WorkspaceSession, work_type_id: int, **changes: object) -> dict[str, tuple[object, object]]:
    """Change attributes of a live work type; returns ``{column: (old, new)}`` for what really changed.

    Accepted: name, description, applies_task / applies_project / applies_subproject, color, icon,
    default_category_id, default_progress_mode, sort_order. An entity kind cannot be dropped while records of that
    kind use the type. ``None`` clears the optional attributes.
    """
    session.require_writable()
    conn = session.conn
    row = _live_type(conn, work_type_id)
    clean = _clean_type_values(conn, changes, current=row)
    _check_applies(conn, row, {**dict(row), **clean})
    if "name" in clean:
        _ensure_unique_name(conn, str(clean["name"]), exclude_id=work_type_id)
    return store.update(
        session, "work_type", work_type_id, store.add_norm(clean), kind="work_type", operation="work_type_updated"
    )


@_guard
def archive_work_type(session: WorkspaceSession, work_type_id: int) -> None:
    """Archive a type (no-op when already archived). Existing records keep it and its fields stay readable."""
    session.require_writable()
    row = _require(session.conn, "work_type", work_type_id)
    if row["archived_at"] is None:
        store.update(
            session, "work_type", work_type_id, {"archived_at": store.now()},
            kind="work_type", operation="work_type_archived",
        )  # fmt: skip


@_guard
def restore_work_type(session: WorkspaceSession, work_type_id: int) -> None:
    """Restore an archived type; refused when a live type has taken its name meanwhile."""
    session.require_writable()
    conn = session.conn
    row = _require(conn, "work_type", work_type_id)
    if row["archived_at"] is None:
        return
    _ensure_unique_name(conn, row["name"], exclude_id=work_type_id)
    store.update(
        session, "work_type", work_type_id, {"archived_at": None}, kind="work_type", operation="work_type_restored"
    )


@_guard
def set_default_workflow(session: WorkspaceSession, work_type_id: int, workflow_definition_id: int | None) -> None:
    """Link (or, with ``None``, unlink) the workflow definition new records of this type start with."""
    session.require_writable()
    conn = session.conn
    _live_type(conn, work_type_id)
    if workflow_definition_id is not None:
        definition_id = _int_id(workflow_definition_id, "workflow_definition_id")
        definition = _require(conn, "workflow_definition", definition_id)
        if definition["archived_at"] is not None:
            raise ValidationError("archived_ref", entity="workflow_definition", id=definition_id)
    store.update(
        session, "work_type", work_type_id, {"default_workflow_id": workflow_definition_id},
        kind="work_type", operation="work_type_workflow_set",
    )  # fmt: skip


def _copy_name(conn: sqlite3.Connection, source_name: str) -> str:
    """"העתק של X", then "העתק של X (2)", ... until the name is free among live types."""
    base = source_name[: NAME_MAX - 12].rstrip()
    candidate = t("worktype.copy_name", name=base)
    number = 2
    while _name_taken(conn, candidate):
        candidate = t("worktype.copy_name_n", name=base, n=number)
        number += 1
    return candidate


def _live_category_or_none(conn: sqlite3.Connection, category_id: int | None) -> int | None:
    """The category id while that category still exists and is live, else None."""
    if category_id is None:
        return None
    row = conn.execute("SELECT 1 FROM category WHERE id = ? AND archived_at IS NULL", (category_id,)).fetchone()
    return category_id if row else None


def _live_workflow_or_none(conn: sqlite3.Connection, definition_id: int | None) -> int | None:
    """The workflow definition id while that definition still exists and is live, else None."""
    if definition_id is None:
        return None
    row = conn.execute(
        "SELECT 1 FROM workflow_definition WHERE id = ? AND archived_at IS NULL", (definition_id,)
    ).fetchone()
    return definition_id if row else None


@_guard
def duplicate_work_type(session: WorkspaceSession, work_type_id: int, *, name: str | None = None) -> int:
    """Copy a type with its live fields and live choices; returns the new type's id (atomic).

    The copy is live and not built-in, named "העתק של ..." (made unique) unless ``name`` is given. The category and
    default workflow links are kept only while those are still live. Any source type may be copied, archived too.
    """
    session.require_writable()
    conn = session.conn
    source = _require(conn, "work_type", work_type_id)
    if name is None:
        new_name = _copy_name(conn, source["name"])
    else:
        new_name = str(_text(name, required=True, field="name", max_len=NAME_MAX))
        _ensure_unique_name(conn, new_name)
    values: dict[str, object] = {
        "name": new_name,
        "description": source["description"],
        "applies_task": source["applies_task"],
        "applies_project": source["applies_project"],
        "applies_subproject": source["applies_subproject"],
        "color": source["color"],
        "icon": source["icon"],
        "default_category_id": _live_category_or_none(conn, source["default_category_id"]),
        "default_progress_mode": source["default_progress_mode"],
        "default_workflow_id": _live_workflow_or_none(conn, source["default_workflow_id"]),
        "is_builtin": 0,
    }
    with tx(conn):
        values["sort_order"] = _next_type_order(conn)
        new_id = store.insert(
            session, "work_type", store.add_norm(values), kind="work_type", operation="work_type_created"
        )
        copied = _copy_fields(session, work_type_id, new_id)
        session.record(
            "work_type", new_id, "work_type_duplicated",
            {"source_id": (None, work_type_id), "fields": (None, copied)},
        )  # fmt: skip
    return new_id


def _copy_fields(session: WorkspaceSession, source_id: int, new_id: int) -> int:
    conn = session.conn
    copied = 0
    for spec in describe_fields(conn, source_id):
        row = conn.execute("SELECT * FROM field_definition WHERE id = ?", (spec.id,)).fetchone()
        values = {col: row[col] for col in _COPIED_FIELD_COLUMNS}
        # What the copy stores is what the readers understood (and re-encoded in the service's own format), so a
        # malformed value a direct writer left in the source is not carried over into a new row.
        values["rules_json"] = _rules_json(spec.rules)
        values["default_json"] = _encode_default(spec.default)
        new_field = _insert_field(session, new_id, values)
        for choice in spec.choices:
            _insert_choice(session, new_field, choice.key, choice.label, choice.color, choice.position)
        copied += 1
    return copied


# ======================================================================================================== rules


def normalize_rules(data_type: str, rules: Mapping[str, object] | None) -> dict[str, object]:
    """Validate validation rules for a data type; returns the canonical dict (``{}`` for none).

    Vocabulary: ``min``/``max`` for number (finite numbers) and date (ISO dates), ``max_length`` for text and
    longtext (positive integer within the type's hard limit). Any other key, or a rule on a type that has none,
    raises ``worktype_field_rules_invalid``.
    """
    if data_type not in FIELD_TYPES:
        raise ValidationError("invalid_value", field="data_type")
    if rules is None:
        return {}
    if not isinstance(rules, Mapping):
        raise ValidationError("worktype_field_rules_invalid", detail="rules must be an object")
    allowed = RULE_KEYS.get(data_type, frozenset())
    out: dict[str, object] = {}
    for key, value in rules.items():
        if key not in allowed:
            raise ValidationError("worktype_field_rules_invalid", detail=f"rule {key!r} not allowed for {data_type}")
        out[key] = _rule_value(data_type, key, value)
    if "min" in out and "max" in out and out["min"] > out["max"]:
        raise ValidationError("worktype_field_rules_invalid", detail="min is greater than max")
    return out


def _rule_value(data_type: str, key: str, value: object) -> object:
    if key == "max_length":
        hard = TEXT_MAX if data_type == "text" else LONGTEXT_MAX
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= hard:
            raise ValidationError("worktype_field_rules_invalid", detail="max_length out of range")
        return value
    if data_type == "number":
        if not _is_finite_number(value):
            raise ValidationError("worktype_field_rules_invalid", detail=f"{key} must be a finite number")
        return value
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value):
        raise ValidationError("worktype_field_rules_invalid", detail=f"{key} must be an ISO date")
    try:
        return store.check_date(value, field=key)
    except ValidationError as exc:
        raise ValidationError("worktype_field_rules_invalid", detail=f"{key} is not a valid date") from exc


def _is_finite_number(value: object) -> bool:
    """A real number (not a ``bool``) that fits a float: ``10**400`` is an int but cannot be a number rule."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _rules_json(rules: Mapping[str, object]) -> str | None:
    return json.dumps(dict(rules), ensure_ascii=False, sort_keys=True) if rules else None


# ======================================================================================================== field specs


def _row_to_choice(row: sqlite3.Row) -> ChoiceSpec:
    return ChoiceSpec(
        id=row["id"], uid=row["uid"], key=row["key"], label=row["label"], color=row["color"],
        position=row["position"], archived=row["archived_at"] is not None,
    )  # fmt: skip


def _is_scalar(value: object) -> bool:
    return isinstance(value, (str, int, float))  # bool is an int


def _decode_default(row: sqlite3.Row) -> object:
    """The stored default as a scalar or a tuple of scalars; anything else (a JSON object, nested lists) is not a
    default any validator would accept, so it reads as "no default" instead of breaking the whole field list."""
    if row["default_json"] is None:
        return None
    try:
        value = json.loads(row["default_json"])
    except ValueError:  # the schema checks json_valid; a direct writer could still bypass it
        return None
    if isinstance(value, list):
        return tuple(value) if all(_is_scalar(item) for item in value) else None
    return value if _is_scalar(value) else None


def _decode_rules(data_type: str, rules_json: str | None) -> dict[str, object]:
    """The validation rules stored in ``rules_json``, read leniently (the schema only checks ``json_valid``).

    Writers that bypass ``normalize_rules`` (the seed, a template import) can leave valid JSON of the wrong shape
    behind. A reader must never fail on that: a non-object, a rule the data type does not know, a malformed value
    or a contradictory ``min`` > ``max`` pair is dropped (and logged), the well-formed rules still apply.
    """
    if not rules_json:
        return {}
    try:
        raw = json.loads(rules_json)
    except ValueError:
        raw = None
    if not isinstance(raw, dict):
        _LOG.warning("ignoring stored rules that are not a JSON object: %.80r", rules_json)
        return {}
    kept: dict[str, object] = {}
    for key, value in raw.items():
        try:
            if key not in RULE_KEYS.get(data_type, frozenset()):
                raise ValidationError("worktype_field_rules_invalid", detail=f"rule {key!r} not allowed")
            kept[key] = _rule_value(data_type, key, value)
        except ValidationError:
            _LOG.warning("ignoring malformed stored rule %.40r=%.40r for a %s field", key, value, data_type)
    if "min" in kept and "max" in kept and kept["min"] > kept["max"]:  # type: ignore[operator]
        _LOG.warning("ignoring contradictory stored min/max rules (min > max)")
        del kept["min"], kept["max"]
    return kept


def _row_to_spec(row: sqlite3.Row, choices: Sequence[ChoiceSpec]) -> FieldSpec:
    return FieldSpec(
        id=row["id"], uid=row["uid"], work_type_id=row["work_type_id"], key=row["key"], label=row["label"],
        help=row["help_text"], data_type=row["data_type"], unit=row["unit"], required=bool(row["required"]),
        default=_decode_default(row), rules=FrozenRules(_decode_rules(row["data_type"], row["rules_json"])),
        position=row["position"], archived=row["archived_at"] is not None, choices=tuple(choices),
    )  # fmt: skip


def _load_specs(
    conn: sqlite3.Connection, work_type_id: int, include_archived: bool, field_id: int | None = None
) -> list[FieldSpec]:
    flag = int(include_archived)
    fields = conn.execute(
        "SELECT * FROM field_definition WHERE work_type_id = ? AND (? = 1 OR archived_at IS NULL) "
        "AND (? IS NULL OR id = ?) ORDER BY archived_at IS NOT NULL, position, id",
        (work_type_id, flag, field_id, field_id),
    ).fetchall()
    choice_rows = conn.execute(
        "SELECT c.* FROM field_choice c JOIN field_definition f ON f.id = c.field_id "
        "WHERE f.work_type_id = ? AND (? = 1 OR (f.archived_at IS NULL AND c.archived_at IS NULL)) "
        "AND (? IS NULL OR f.id = ?) ORDER BY c.archived_at IS NOT NULL, c.position, c.id",
        (work_type_id, flag, field_id, field_id),
    ).fetchall()
    grouped: dict[int, list[ChoiceSpec]] = {}
    for row in choice_rows:
        grouped.setdefault(row["field_id"], []).append(_row_to_choice(row))
    return [_row_to_spec(row, grouped.get(row["id"], [])) for row in fields]


def describe_fields(conn: sqlite3.Connection, work_type_id: int, include_archived: bool = False) -> list[FieldSpec]:
    """Field metadata of a work type in position order (archived types are readable too).

    By default archived fields and archived choices are left out (they are not offered for new values). With
    ``include_archived`` they are included, after the live ones, flagged ``archived``.
    """
    _require(conn, "work_type", work_type_id)
    return _load_specs(conn, work_type_id, include_archived)


def get_field(conn: sqlite3.Connection, field_id: int) -> FieldSpec:
    """One field with all its choices (archived ones flagged). Raises ``entity_not_found``."""
    row = _require(conn, "field_definition", field_id)
    return _load_specs(conn, row["work_type_id"], True, field_id)[0]


def list_choices(conn: sqlite3.Connection, field_id: int, *, include_archived: bool = False) -> list[ChoiceSpec]:
    """Choices of a field in position order."""
    return [c for c in get_field(conn, field_id).choices if include_archived or not c.archived]


def entity_fields(
    conn: sqlite3.Connection, entity_kind: str, entity_id: int, include_archived: bool = False
) -> list[FieldSpec]:
    """The fields that apply to a task / project: those of its current work type (none when it has no type)."""
    entity = _require(conn, _entity(entity_kind).table, entity_id)
    if entity["work_type_id"] is None:
        return []
    return _load_specs(conn, entity["work_type_id"], include_archived)


# ======================================================================================================== fields


def _live_field(conn: sqlite3.Connection, field_id: int) -> sqlite3.Row:
    row = _require(conn, "field_definition", field_id)
    _live_type(conn, row["work_type_id"])
    if row["archived_at"] is not None:
        raise ValidationError("worktype_archived_edit", entity="field_definition", id=field_id)
    return row


def _live_field_rows(conn: sqlite3.Connection, work_type_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, label FROM field_definition WHERE work_type_id = ? AND archived_at IS NULL", (work_type_id,)
    ).fetchall()


def _slug(label: str) -> str | None:
    """A machine key from an ASCII label ("Sample ID" -> "sample_id"); None for anything else (e.g. Hebrew)."""
    if not label.isascii():
        return None
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:KEY_MAX].rstrip("_")
    return slug if slug and KEY_RE.fullmatch(slug) else None


def _next_field_key(conn: sqlite3.Connection, work_type_id: int, label: str) -> str:
    """Stable key for a field created without one: the label's slug when free, else ``f<n>`` (never reused)."""
    keys = [r[0] for r in conn.execute("SELECT key FROM field_definition WHERE work_type_id = ?", (work_type_id,))]
    slug = _slug(label)
    if slug is not None and slug not in keys:
        return slug
    numbers = [int(m.group(1)) for k in keys if (m := GENERATED_FIELD_KEY_RE.fullmatch(k))]
    return f"f{max(numbers, default=0) + 1}"


def _clean_key(conn: sqlite3.Connection, work_type_id: int, key: object) -> str:
    if not isinstance(key, str) or len(key) > KEY_MAX or not KEY_RE.fullmatch(key):
        raise ValidationError("worktype_key_invalid", field="key")
    taken = conn.execute(
        "SELECT 1 FROM field_definition WHERE work_type_id = ? AND key = ?", (work_type_id, key)
    ).fetchone()
    if taken:
        raise ValidationError("worktype_key_duplicate", field="key")
    return key


def _clean_unit(data_type: str, value: object) -> str | None:
    unit = _text(value, required=False, field="unit", max_len=UNIT_MAX)
    if unit is not None and data_type != "number":
        raise ValidationError("invalid_value", field="unit")
    return unit


def _draft_spec(work_type_id: int, key: str, label: str, data_type: str, rules: Mapping[str, object]) -> FieldSpec:
    """A not-yet-stored spec, used to validate a default value with the same code as real values."""
    return FieldSpec(
        id=0, uid="", work_type_id=work_type_id, key=key, label=label, help=None, data_type=data_type, unit=None,
        required=False, default=None, rules=FrozenRules(rules), position=0, archived=False, choices=(),
    )  # fmt: skip


def _default_json(conn: sqlite3.Connection, spec: FieldSpec, default: object) -> str | None:
    """Validate a default with the value validators and return its JSON (choices are stored as keys)."""
    value = _coerce(conn, spec, default, None)
    if value is None:
        return None
    if spec.data_type == "choice":
        value = _choice_key(spec, int(value))
    elif spec.data_type == "multichoice":
        value = [_choice_key(spec, cid) for cid in value]
    return json.dumps(value, ensure_ascii=False)


def _encode_default(default: object) -> str | None:
    """JSON of a decoded default (``FieldSpec.default``): the inverse of ``_decode_default``."""
    if default is None:
        return None
    return json.dumps(list(default) if isinstance(default, tuple) else default, ensure_ascii=False)


def _choice_key(spec: FieldSpec, choice_id: int) -> str:
    return next(c.key for c in spec.choices if c.id == choice_id)


def _insert_field(session: WorkspaceSession, work_type_id: int, values: Mapping[str, object]) -> int:
    return store.insert(
        session, "field_definition", {"work_type_id": work_type_id, **values},
        kind="field_definition", operation="field_created",
    )  # fmt: skip


@_guard
def create_field(
    session: WorkspaceSession,
    work_type_id: int,
    label: str,
    data_type: str,
    *,
    key: str | None = None,
    help_text: str | None = None,
    unit: str | None = None,
    required: bool = False,
    default: object = None,
    rules: Mapping[str, object] | None = None,
    position: int | None = None,
) -> int:
    """Add a custom field to a live work type and return its id.

    ``key`` is generated when omitted (``f1``, ``f2``... or the label's slug for ASCII labels) and never changes.
    ``default`` is validated like a value; for choice / multichoice fields add the choices first and set the
    default afterwards with ``update_field`` (a new field has no choices yet).
    """
    session.require_writable()
    conn = session.conn
    _live_type(conn, work_type_id)
    clean_label = str(_text(label, required=True, field="label", max_len=NAME_MAX))
    if data_type not in FIELD_TYPES:
        raise ValidationError("invalid_value", field="data_type")
    _ensure_unique_label(_live_field_rows(conn, work_type_id), clean_label)
    clean_key = _clean_key(conn, work_type_id, key) if key is not None else _next_field_key(conn, work_type_id, clean_label)
    clean_rules = normalize_rules(data_type, rules)
    spec = _draft_spec(work_type_id, clean_key, clean_label, data_type, clean_rules)
    values = {
        "key": clean_key,
        "label": clean_label,
        "help_text": _text(help_text, required=False, field="help_text", max_len=HELP_MAX),
        "data_type": data_type,
        "unit": _clean_unit(data_type, unit),
        "required": _flag(required, "required"),
        "default_json": _default_json(conn, spec, default),
        "rules_json": _rules_json(clean_rules),
        "position": store.next_position(conn, "field_definition", "work_type_id", work_type_id)
        if position is None
        else _position(position),
    }
    return _insert_field(session, work_type_id, values)


@_guard
def update_field(session: WorkspaceSession, field_id: int, **changes: object) -> dict[str, tuple[object, object]]:
    """Change a live field; returns ``{column: (old, new)}`` for what really changed.

    Accepted: label, help_text (or ``help``), unit (number only), required, default, rules, position. ``key``, ``data_type`` and
    ``work_type_id`` are immutable: passing a different value raises ``worktype_field_immutable`` (the database
    trigger ``field_immutable`` is the backstop). Rule changes never touch stored values.
    """
    session.require_writable()
    conn = session.conn
    row = _live_field(conn, field_id)
    if "help" in changes:  # FieldSpec calls it ``help``: accept that spelling too
        if "help_text" in changes:
            raise ValueError("pass either help or help_text, not both")
        changes = {("help_text" if name == "help" else name): value for name, value in changes.items()}
    unknown = set(changes) - _FIELD_UPDATABLE - _FIELD_IMMUTABLE
    if unknown:
        raise ValueError(f"unknown field attribute(s): {sorted(unknown)}")
    for name in _FIELD_IMMUTABLE & set(changes):
        if changes[name] != row[name]:
            raise ValidationError("worktype_field_immutable", field=name)
    spec = get_field(conn, field_id)
    columns = _field_columns(conn, row, spec, changes)
    return store.update(
        session, "field_definition", field_id, columns, kind="field_definition", operation="field_updated"
    )


def _field_columns(
    conn: sqlite3.Connection, row: sqlite3.Row, spec: FieldSpec, changes: Mapping[str, object]
) -> dict[str, object]:
    """Validated column values for ``update_field`` (only what was asked for)."""
    columns: dict[str, object] = {}
    if "label" in changes:
        label = str(_text(changes["label"], required=True, field="label", max_len=NAME_MAX))
        _ensure_unique_label(_live_field_rows(conn, row["work_type_id"]), label, exclude_id=row["id"])
        columns["label"] = label
        spec = replace(spec, label=label)
    if "help_text" in changes:
        columns["help_text"] = _text(changes["help_text"], required=False, field="help_text", max_len=HELP_MAX)
    if "unit" in changes:
        columns["unit"] = _clean_unit(spec.data_type, changes["unit"])
    if "required" in changes:
        columns["required"] = _flag(changes["required"], "required")
    if "position" in changes:
        columns["position"] = _position(changes["position"])
    if "rules" in changes:
        rules = normalize_rules(spec.data_type, changes["rules"])
        columns["rules_json"] = _rules_json(rules)
        spec = replace(spec, rules=FrozenRules(rules))
    if "default" in changes:
        columns["default_json"] = _default_json(conn, spec, changes["default"])
    elif "rules" in changes and spec.default is not None and spec.data_type in RULE_KEYS:
        _default_json(conn, spec, spec.default)  # the existing default must still satisfy the new rules
    return columns


@_guard
def archive_field(session: WorkspaceSession, field_id: int) -> None:
    """Archive a field (no-op when archived). Its stored values stay; it is no longer offered or enforced."""
    session.require_writable()
    conn = session.conn
    row = _require(conn, "field_definition", field_id)
    _live_type(conn, row["work_type_id"])
    if row["archived_at"] is None:
        store.update(
            session, "field_definition", field_id, {"archived_at": store.now()},
            kind="field_definition", operation="field_archived",
        )  # fmt: skip


@_guard
def restore_field(session: WorkspaceSession, field_id: int) -> None:
    """Restore an archived field (placed last); refused when a live field has taken its label meanwhile."""
    session.require_writable()
    conn = session.conn
    row = _require(conn, "field_definition", field_id)
    _live_type(conn, row["work_type_id"])
    if row["archived_at"] is None:
        return
    _ensure_unique_label(_live_field_rows(conn, row["work_type_id"]), row["label"])
    position = store.next_position(conn, "field_definition", "work_type_id", row["work_type_id"])
    store.update(
        session, "field_definition", field_id, {"archived_at": None, "position": position},
        kind="field_definition", operation="field_restored",
    )  # fmt: skip


@_guard
def reorder_fields(session: WorkspaceSession, work_type_id: int, field_ids: Sequence[int]) -> None:
    """Give the live fields of a type the order of ``field_ids`` (every live field exactly once)."""
    session.require_writable()
    conn = session.conn
    _live_type(conn, work_type_id)
    live = [
        r[0]
        for r in conn.execute(
            "SELECT id FROM field_definition WHERE work_type_id = ? AND archived_at IS NULL ORDER BY position, id",
            (work_type_id,),
        )
    ]
    order = _check_permutation(field_ids, live)
    if order == live:
        return
    with tx(conn):
        stamp = store.now()
        for position, field_id in enumerate(order, start=1):
            conn.execute(
                "UPDATE field_definition SET position = ?, updated_at = ? WHERE id = ? AND position <> ?",
                (position, stamp, field_id, position),
            )
        session.record("work_type", work_type_id, "fields_reordered", {"order": (live, order)})


# ======================================================================================================== choices


def _choice_field(conn: sqlite3.Connection, field_id: int) -> sqlite3.Row:
    """A live choice / multichoice field of a live type."""
    row = _live_field(conn, field_id)
    if row["data_type"] not in _CHOICE_TYPES:
        raise ValidationError("worktype_field_not_choice", field_id=field_id)
    return row


def _live_choice(conn: sqlite3.Connection, choice_id: int) -> sqlite3.Row:
    """A live choice of a live field (the label of an archived choice is frozen)."""
    row = _require(conn, "field_choice", choice_id)
    _choice_field(conn, row["field_id"])
    if row["archived_at"] is not None:
        raise ValidationError("worktype_archived_edit", entity="field_choice", id=choice_id)
    return row


def _live_choice_rows(conn: sqlite3.Connection, field_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, label FROM field_choice WHERE field_id = ? AND archived_at IS NULL", (field_id,)
    ).fetchall()


def _next_choice_key(conn: sqlite3.Connection, field_id: int) -> str:
    keys = [r[0] for r in conn.execute("SELECT key FROM field_choice WHERE field_id = ?", (field_id,))]
    numbers = [int(m.group(1)) for k in keys if (m := GENERATED_CHOICE_KEY_RE.fullmatch(k))]
    return f"c{max(numbers, default=0) + 1}"


def _clean_choice_key(conn: sqlite3.Connection, field_id: int, key: object) -> str:
    if not isinstance(key, str) or len(key) > KEY_MAX or not CHOICE_KEY_RE.fullmatch(key):
        raise ValidationError("worktype_key_invalid", field="key")
    if conn.execute("SELECT 1 FROM field_choice WHERE field_id = ? AND key = ?", (field_id, key)).fetchone():
        raise ValidationError("worktype_key_duplicate", field="key")
    return key


def _insert_choice(
    session: WorkspaceSession, field_id: int, key: str, label: str, color: str | None, position: int
) -> int:
    return store.insert(
        session, "field_choice",
        {"field_id": field_id, "key": key, "label": label, "color": color, "position": position},
        kind="field_choice", operation="choice_added",
    )  # fmt: skip


@_guard
def add_choice(
    session: WorkspaceSession,
    field_id: int,
    label: str,
    *,
    key: str | None = None,
    color: str | None = None,
    position: int | None = None,
) -> int:
    """Add an option to a choice / multichoice field and return its id. The key (``c1``, ``c2``...) is stable."""
    session.require_writable()
    conn = session.conn
    _choice_field(conn, field_id)
    clean_label = str(_text(label, required=True, field="label", max_len=NAME_MAX))
    _ensure_unique_label(_live_choice_rows(conn, field_id), clean_label)
    clean_key = _clean_choice_key(conn, field_id, key) if key is not None else _next_choice_key(conn, field_id)
    where = store.next_position(conn, "field_choice", "field_id", field_id) if position is None else _position(position)
    return _insert_choice(session, field_id, clean_key, clean_label, _color(color), where)


@_guard
def rename_choice(session: WorkspaceSession, choice_id: int, label: str) -> None:
    """Change the label of a live choice (archived choices keep their label for history)."""
    session.require_writable()
    conn = session.conn
    row = _live_choice(conn, choice_id)
    clean_label = str(_text(label, required=True, field="label", max_len=NAME_MAX))
    _ensure_unique_label(_live_choice_rows(conn, row["field_id"]), clean_label, exclude_id=choice_id)
    store.update(
        session, "field_choice", choice_id, {"label": clean_label}, kind="field_choice", operation="choice_renamed"
    )


@_guard
def recolor_choice(session: WorkspaceSession, choice_id: int, color: str | None) -> None:
    """Set (``#rrggbb``) or clear the colour of a live choice."""
    session.require_writable()
    _live_choice(session.conn, choice_id)
    store.update(
        session, "field_choice", choice_id, {"color": _color(color)}, kind="field_choice", operation="choice_recolored"
    )


@_guard
def archive_choice(session: WorkspaceSession, choice_id: int) -> None:
    """Archive a choice (never deleted; no-op when archived). It also leaves the field's default, if it was one."""
    session.require_writable()
    conn = session.conn
    row = _require(conn, "field_choice", choice_id)
    field = _choice_field(conn, row["field_id"])
    if row["archived_at"] is not None:
        return
    with tx(conn):
        store.update(
            session, "field_choice", choice_id, {"archived_at": store.now()},
            kind="field_choice", operation="choice_archived",
        )  # fmt: skip
        _drop_default_choice(session, field, row["key"])


def _drop_default_choice(session: WorkspaceSession, field: sqlite3.Row, choice_key: str) -> None:
    """Remove an archived choice from the field's stored default (choice defaults are stored as keys)."""
    if field["default_json"] is None:
        return
    default = json.loads(field["default_json"])
    if isinstance(default, list):
        remaining = [k for k in default if k != choice_key]
        new_default = json.dumps(remaining) if remaining else None
    else:
        new_default = None if default == choice_key else field["default_json"]
    if new_default != field["default_json"]:
        store.update(
            session, "field_definition", field["id"], {"default_json": new_default},
            kind="field_definition", operation="field_updated",
        )  # fmt: skip


@_guard
def restore_choice(session: WorkspaceSession, choice_id: int) -> None:
    """Restore an archived choice (placed last); refused when a live choice has taken its label meanwhile."""
    session.require_writable()
    conn = session.conn
    row = _require(conn, "field_choice", choice_id)
    _choice_field(conn, row["field_id"])
    if row["archived_at"] is None:
        return
    _ensure_unique_label(_live_choice_rows(conn, row["field_id"]), row["label"])
    position = store.next_position(conn, "field_choice", "field_id", row["field_id"])
    store.update(
        session, "field_choice", choice_id, {"archived_at": None, "position": position},
        kind="field_choice", operation="choice_restored",
    )  # fmt: skip


@_guard
def reorder_choices(session: WorkspaceSession, field_id: int, choice_ids: Sequence[int]) -> None:
    """Give the live choices of a field the order of ``choice_ids`` (every live choice exactly once)."""
    session.require_writable()
    conn = session.conn
    _choice_field(conn, field_id)
    live = [
        r[0]
        for r in conn.execute(
            "SELECT id FROM field_choice WHERE field_id = ? AND archived_at IS NULL ORDER BY position, id",
            (field_id,),
        )
    ]
    order = _check_permutation(choice_ids, live)
    if order == live:
        return
    with tx(conn):
        stamp = store.now()
        for position, choice_id in enumerate(order, start=1):
            conn.execute(
                "UPDATE field_choice SET position = ?, updated_at = ? WHERE id = ? AND position <> ?",
                (position, stamp, choice_id, position),
            )
        session.record("field_definition", field_id, "choices_reordered", {"order": (live, order)})


# ======================================================================================================== value coercion

_Coercer = Callable[[sqlite3.Connection, FieldSpec, object, object], object]


def _type_error(spec: FieldSpec) -> ValidationError:
    return ValidationError("fieldvalue_type", field=spec.label)


def _coerce(conn: sqlite3.Connection, spec: FieldSpec, raw: object, current: object) -> object:
    """Validate ``raw`` for the field and return its canonical form (``None`` = clear).

    Canonical forms: text -> str, number -> float, date -> ISO str, bool -> bool, person / choice / resource -> int
    id, multichoice -> tuple of choice ids. ``current`` is the stored canonical value: an already stored archived
    reference may stay, and a text / number / date that equals it is kept without re-checking the *rules* (rules
    apply to values that are set from then on and never rewrite what is stored, so re-saving a record whose rule
    was tightened later must not fail on the fields nobody changed). ``None``, a blank string and an empty
    list/set all clear.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    return _COERCERS[spec.data_type](conn, spec, raw, current)


def _coerce_text(conn: sqlite3.Connection, spec: FieldSpec, raw: object, current: object) -> object:
    if not isinstance(raw, str) or not _storable(raw):
        raise _type_error(spec)
    text = raw.strip()
    if text == current:
        return text  # unchanged: the rules never rewrite stored values
    hard = TEXT_MAX if spec.data_type == "text" else LONGTEXT_MAX
    limit = min(int(spec.rules.get("max_length", hard)), hard)
    if len(text) > limit:
        raise ValidationError("fieldvalue_too_long", field=spec.label, limit=limit)
    return text


def _coerce_number(conn: sqlite3.Connection, spec: FieldSpec, raw: object, current: object) -> object:
    if isinstance(raw, bool):
        raise _type_error(spec)
    try:
        if isinstance(raw, (int, float)):
            number = float(raw)
        elif isinstance(raw, str) and NUMBER_RE.fullmatch(raw.strip()):
            number = float(raw.strip())
        else:
            raise _type_error(spec)
    except OverflowError as exc:
        raise _type_error(spec) from exc
    if not math.isfinite(number):
        raise _type_error(spec)
    if number == current:
        return number  # unchanged: the rules never rewrite stored values
    low, high = spec.rules.get("min"), spec.rules.get("max")
    if low is not None and number < low:
        raise ValidationError("fieldvalue_too_small", field=spec.label, limit=_fmt_number(low))
    if high is not None and number > high:
        raise ValidationError("fieldvalue_too_large", field=spec.label, limit=_fmt_number(high))
    return number


def _coerce_date(conn: sqlite3.Connection, spec: FieldSpec, raw: object, current: object) -> object:
    if isinstance(raw, datetime):
        raise _type_error(spec)
    text = raw.isoformat() if isinstance(raw, date) else raw
    if not isinstance(text, str):
        raise _type_error(spec)
    text = text.strip()
    if not ISO_DATE_RE.fullmatch(text):
        raise ValidationError("bad_date", field=spec.label)
    iso = store.check_date(text, field=spec.label)
    if iso == current:
        return iso  # unchanged: the rules never rewrite stored values
    low, high = spec.rules.get("min"), spec.rules.get("max")
    if low is not None and iso < low:
        raise ValidationError("fieldvalue_too_small", field=spec.label, limit=fmt_iso_date(str(low)))
    if high is not None and iso > high:
        raise ValidationError("fieldvalue_too_large", field=spec.label, limit=fmt_iso_date(str(high)))
    return iso


def _coerce_bool(conn: sqlite3.Connection, spec: FieldSpec, raw: object, current: object) -> object:
    if not isinstance(raw, bool):
        raise _type_error(spec)
    return raw


def _as_id(spec: FieldSpec, raw: object) -> int:
    """A positive integer id that fits the database column (beyond 2**63-1 no row, and no value, can exist)."""
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 < raw <= DB_INT_MAX:
        raise _type_error(spec)
    return raw


def _coerce_person(conn: sqlite3.Connection, spec: FieldSpec, raw: object, current: object) -> object:
    person_id = _as_id(spec, raw)
    row = conn.execute("SELECT archived_at FROM person WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        raise ValidationError("entity_not_found", entity="person", id=person_id)
    if row["archived_at"] is not None and person_id != current:
        raise ValidationError("archived_ref", entity="person", id=person_id)
    return person_id


def _coerce_resource(conn: sqlite3.Connection, spec: FieldSpec, raw: object, current: object) -> object:
    return _as_id(spec, raw)  # the resource table arrives in phase 3: only the type is validated here


def _resolve_choice(spec: FieldSpec, ref: object, allowed_existing: frozenset[int]) -> int:
    if isinstance(ref, bool) or not isinstance(ref, (int, str)):
        raise _type_error(spec)
    choice = spec.choice(ref.strip() if isinstance(ref, str) else ref)
    if choice is None:
        raise ValidationError("fieldvalue_choice_unknown", field=spec.label)
    if choice.archived and choice.id not in allowed_existing:
        raise ValidationError("archived_ref", entity="field_choice", id=choice.id)
    return choice.id


def _coerce_choice(conn: sqlite3.Connection, spec: FieldSpec, raw: object, current: object) -> object:
    allowed = frozenset({current}) if isinstance(current, int) else frozenset()
    return _resolve_choice(spec, raw, allowed)


def _coerce_multichoice(conn: sqlite3.Connection, spec: FieldSpec, raw: object, current: object) -> object:
    if not isinstance(raw, (list, tuple, set, frozenset)):
        raise _type_error(spec)
    allowed = frozenset(current) if isinstance(current, tuple) else frozenset()
    ids = {_resolve_choice(spec, ref, allowed) for ref in raw}
    if not ids:
        return None
    rank = {c.id: (c.position, c.id) for c in spec.choices}
    return tuple(sorted(ids, key=rank.__getitem__))


_COERCERS: Mapping[str, _Coercer] = MappingProxyType(
    {
        "text": _coerce_text,
        "longtext": _coerce_text,
        "number": _coerce_number,
        "date": _coerce_date,
        "bool": _coerce_bool,
        "choice": _coerce_choice,
        "multichoice": _coerce_multichoice,
        "person": _coerce_person,
        "resource": _coerce_resource,
    }
)


# ======================================================================================================== value storage


@dataclass(frozen=True)
class _EntitySql:
    """Static SQL for one entity kind (identifiers come from the fixed ``ENTITY_KINDS`` mapping, never from input)."""

    table: str
    select_values: str
    select_choices: str
    insert_value: str
    update_value: str
    delete_value: str
    insert_choice: str
    delete_choice: str
    touch: str


def _build_entity_sql(table: str) -> _EntitySql:
    fk, values, choices = table + "_id", table + "_field_value", table + "_field_choice"
    columns = ", ".join(_VALUE_COLUMNS)
    return _EntitySql(
        table=table,
        select_values="SELECT field_id, " + columns + " FROM " + values + " WHERE " + fk + " = ?",  # noqa: S608
        select_choices=(
            "SELECT c.field_id, c.choice_id FROM " + choices + " c JOIN field_choice fc ON fc.id = c.choice_id "  # noqa: S608
            "WHERE c." + fk + " = ? ORDER BY fc.position, fc.id"
        ),
        insert_value=(
            "INSERT INTO " + values + " (" + fk + ", field_id, " + columns + ") VALUES (?, ?"  # noqa: S608
            + ", ?" * len(_VALUE_COLUMNS)
            + ")"
        ),
        update_value=(
            "UPDATE " + values + " SET " + ", ".join(c + " = ?" for c in _VALUE_COLUMNS)  # noqa: S608
            + " WHERE " + fk + " = ? AND field_id = ?"
        ),
        delete_value="DELETE FROM " + values + " WHERE " + fk + " = ? AND field_id = ?",  # noqa: S608
        insert_choice="INSERT INTO " + choices + " (" + fk + ", field_id, choice_id) VALUES (?, ?, ?)",  # noqa: S608
        delete_choice=(
            "DELETE FROM " + choices + " WHERE " + fk + " = ? AND field_id = ? AND choice_id = ?"  # noqa: S608
        ),
        touch="UPDATE " + table + " SET updated_at = ? WHERE id = ?",  # noqa: S608
    )


_ENTITY_SQL: Mapping[str, _EntitySql] = MappingProxyType({kind: _build_entity_sql(kind) for kind in ENTITY_KINDS})


def _entity(entity_kind: object) -> _EntitySql:
    sql = _ENTITY_SQL.get(entity_kind) if isinstance(entity_kind, str) else None
    if sql is None:
        raise ValidationError("invalid_value", field="entity_kind")
    return sql


def _decode_value(row: sqlite3.Row) -> object:
    """The one non-NULL typed column of a stored row as a Python value."""
    for column in _VALUE_COLUMNS:
        value = row[column]
        if value is not None:
            return bool(value) if column == "v_bool" else value
    raise ValueError("value row without a typed column")  # pragma: no cover - the table CHECK forbids it


def _read_stored(conn: sqlite3.Connection, sql: _EntitySql, entity_id: int) -> dict[int, object]:
    """Every stored value of a record, keyed by field id (multichoice as a tuple of choice ids)."""
    stored: dict[int, object] = {row["field_id"]: _decode_value(row) for row in conn.execute(sql.select_values, (entity_id,))}
    grouped: dict[int, list[int]] = {}
    for row in conn.execute(sql.select_choices, (entity_id,)):
        grouped.setdefault(row["field_id"], []).append(row["choice_id"])
    stored.update({field_id: tuple(ids) for field_id, ids in grouped.items()})
    return stored


def get_values(
    conn: sqlite3.Connection, entity_kind: str, entity_id: int, *, include_other_types: bool = False
) -> dict[int, object]:
    """Stored custom-field values of a task / project, keyed by field id (works on read-only sessions).

    Values: text -> str, number -> float, date -> ISO str, bool -> bool, person / choice / resource -> int id,
    multichoice -> tuple of choice ids. Fields of the record's current type are returned, archived fields too
    (they keep their history). Values of fields of a type the record no longer has stay stored but are hidden
    unless ``include_other_types`` is true.
    """
    sql = _entity(entity_kind)
    entity = _require(conn, sql.table, entity_id)
    stored = _read_stored(conn, sql, entity_id)
    if include_other_types:
        return stored
    if entity["work_type_id"] is None:
        return {}
    own = {r[0] for r in conn.execute("SELECT id FROM field_definition WHERE work_type_id = ?", (entity["work_type_id"],))}
    return {field_id: value for field_id, value in stored.items() if field_id in own}


def _value_params(data_type: str, value: object) -> tuple[object, ...]:
    """The seven typed columns with ``value`` in the one that belongs to the data type."""
    target = _VALUE_COLUMNS.index(FIELD_VALUE_COLUMN[data_type])
    stored = int(value) if data_type == "bool" else value
    return tuple(stored if i == target else None for i in range(len(_VALUE_COLUMNS)))


def _write_value(
    conn: sqlite3.Connection, sql: _EntitySql, entity_id: int, spec: FieldSpec, old: object, new: object
) -> None:
    """Apply one value change (set, replace or clear) - multichoice as a row diff in the choice table."""
    if spec.data_type == "multichoice":
        before, after = frozenset(old or ()), frozenset(new or ())
        for choice_id in sorted(before - after):
            conn.execute(sql.delete_choice, (entity_id, spec.id, choice_id))
        for choice_id in sorted(after - before):
            conn.execute(sql.insert_choice, (entity_id, spec.id, choice_id))
    elif new is None:
        conn.execute(sql.delete_value, (entity_id, spec.id))
    elif old is None:
        conn.execute(sql.insert_value, (entity_id, spec.id, *_value_params(spec.data_type, new)))
    else:
        conn.execute(sql.update_value, (*_value_params(spec.data_type, new), entity_id, spec.id))


def _same(spec: FieldSpec, old: object, new: object) -> bool:
    if spec.data_type == "multichoice":
        return frozenset(old or ()) == frozenset(new or ())
    return old == new


def _ref_text(ref: object) -> str:
    """Display text of a field reference the caller gave us. ``str(int)`` raises ``ValueError`` for an integer of
    more than 4300 digits, so an absurd number is shown by its size (``2^bits``) instead of its digits."""
    if isinstance(ref, int) and not isinstance(ref, bool) and not -(10**30) < ref < 10**30:
        return f"2^{abs(ref).bit_length()}"
    return str(ref)


def _field_label_row(conn: sqlite3.Connection, ref: object) -> sqlite3.Row | None:
    """``label`` / ``archived_at`` of the field definition with this id, ``None`` when there is none (or when
    ``ref`` is not an id the database can hold, e.g. a field key or an integer beyond 64 bits)."""
    if not _is_row_id(ref):
        return None
    return conn.execute("SELECT label, archived_at FROM field_definition WHERE id = ?", (ref,)).fetchone()


def _resolve_targets(
    conn: sqlite3.Connection, values: Mapping[object, object], by_id: Mapping[int, FieldSpec], by_key: Mapping[str, FieldSpec]
) -> dict[int, object]:
    """Map the caller's keys (field key or id) to field ids; refuse unknown, foreign and duplicated fields."""
    resolved: dict[int, object] = {}
    for ref, raw in values.items():
        if isinstance(ref, bool) or not isinstance(ref, (int, str)):
            raise ValidationError("invalid_value", field="field")
        spec = by_id.get(ref) if isinstance(ref, int) else by_key.get(ref)
        if spec is None:
            other = _field_label_row(conn, ref)
            if other is not None:
                raise ValidationError("fieldvalue_not_applicable", field=other["label"])
            raise ValidationError("fieldvalue_unknown_field", name_ltr=_ref_text(ref))
        if spec.id in resolved:
            raise ValidationError("fieldvalue_duplicate", field=spec.label)
        resolved[spec.id] = raw
    return resolved


def _audit_value(conn: sqlite3.Connection, spec: FieldSpec, value: object) -> object:
    """A human-readable, JSON-safe form of a value for the audit log (labels instead of ids, long text cut)."""
    if value is None:
        return None
    if spec.data_type in ("text", "longtext"):
        text = str(value)
        return text if len(text) <= AUDIT_TEXT_MAX else text[:AUDIT_TEXT_MAX] + "…"
    if spec.data_type == "person":
        row = conn.execute("SELECT display_name FROM person WHERE id = ?", (value,)).fetchone()
        return row["display_name"] if row else value
    if spec.data_type == "choice":
        found = spec.choice(int(value))
        return found.label if found else value
    if spec.data_type == "multichoice":
        return [c.label for cid in value if (c := spec.choice(cid))]
    return value


@_guard
def set_values(
    session: WorkspaceSession,
    entity_kind: str,
    entity_id: int,
    values: Mapping[int | str, object],
    *,
    reason: str | None = None,
) -> dict[int, tuple[object, object]]:
    """Set or clear custom-field values of a task / project, all or nothing; returns ``{field_id: (old, new)}``.

    ``values`` is keyed by field key (``"f1"``) or field id. ``None`` (or a blank string / empty list) clears the
    value. Fields must belong to the record's current work type and not be archived. Everything is validated
    before anything is written; the write and its audit row share one transaction. Required fields are not
    enforced here (see ``missing_required``). Only fields whose value really changes are written, and a value
    equal to the stored one is accepted even if the field's rules were tightened since (rules apply to values
    that are set from then on). Editing custom fields is modifying the record: when something changed, the
    task's / project's ``updated_at`` moves with it.
    """
    session.require_writable()
    conn = session.conn
    if not isinstance(values, Mapping):
        raise TypeError("values must be a mapping of field key/id to value")
    sql = _entity(entity_kind)
    clean_reason = _text(reason, required=False, field="reason", max_len=REASON_MAX)
    entity = _require(conn, sql.table, entity_id)
    if entity["archived_at"] is not None:
        raise ValidationError("worktype_archived_edit", entity=sql.table, id=entity_id)
    if not values:
        return {}
    specs = _load_specs(conn, entity["work_type_id"], True) if entity["work_type_id"] is not None else []
    by_id = {s.id: s for s in specs}
    targets = _resolve_targets(conn, values, by_id, {s.key: s for s in specs})
    stored = _read_stored(conn, sql, entity_id)
    changes: dict[int, tuple[object, object]] = {}
    for field_id, raw in targets.items():
        spec = by_id[field_id]
        if spec.archived:
            raise ValidationError("worktype_archived_edit", entity="field_definition", id=field_id)
        new = _coerce(conn, spec, raw, stored.get(field_id))
        if not _same(spec, stored.get(field_id), new):
            changes[field_id] = (stored.get(field_id), new)
    if not changes:
        return {}
    with tx(conn):
        for field_id, (old, new) in changes.items():
            _write_value(conn, sql, entity_id, by_id[field_id], old, new)
        shown = {
            by_id[fid].label: (_audit_value(conn, by_id[fid], old), _audit_value(conn, by_id[fid], new))
            for fid, (old, new) in changes.items()
        }
        conn.execute(sql.touch, (store.now(), entity_id))
        session.record(sql.table, entity_id, "field_values_set", shown, clean_reason)
    return changes


# ======================================================================================================== required / defaults


def missing_required(
    conn: sqlite3.Connection, entity_kind: str, entity_id: int, field_ids: Iterable[int] | None = None
) -> list[FieldSpec]:
    """The unmet required fields of a task / project, in position order (works on read-only sessions).

    Without ``field_ids``: the live fields of the record's type flagged ``required``. With ``field_ids`` (for
    example the fields a workflow stage demands): exactly those, whether or not they are flagged required; an id
    that is not a field of the record's current type raises ``fieldvalue_not_applicable``. Archived fields are
    never reported. A field is met when it holds a value (``False`` and ``0`` count; an empty multichoice does not).
    """
    sql = _entity(entity_kind)
    entity = _require(conn, sql.table, entity_id)
    specs = _load_specs(conn, entity["work_type_id"], False) if entity["work_type_id"] is not None else []
    if field_ids is None:
        wanted = [s for s in specs if s.required]
    else:
        wanted = _stage_fields(conn, specs, field_ids)
    filled = _read_stored(conn, sql, entity_id).keys()
    return [s for s in wanted if s.id not in filled]


def _stage_fields(conn: sqlite3.Connection, live_specs: Sequence[FieldSpec], field_ids: Iterable[int]) -> list[FieldSpec]:
    if isinstance(field_ids, (str, bytes)) or not isinstance(field_ids, Iterable):
        raise ValidationError("invalid_value", field="field_ids")
    live = {s.id: s for s in live_specs}
    wanted: set[int] = set()
    for field_id in field_ids:
        if isinstance(field_id, bool) or not isinstance(field_id, int):
            raise ValidationError("invalid_value", field="field_ids")
        if field_id not in live:
            row = _field_label_row(conn, field_id)
            if row is None or row["archived_at"] is None:
                raise ValidationError("fieldvalue_not_applicable", field=row["label"] if row else _ref_text(field_id))
            continue  # an archived field can neither be filled nor demanded
        wanted.add(field_id)
    return [s for s in live_specs if s.id in wanted]


def require_complete(
    conn: sqlite3.Connection, entity_kind: str, entity_id: int, field_ids: Iterable[int] | None = None
) -> None:
    """Raise ``fieldvalue_required_missing`` (Hebrew, listing the labels) unless ``missing_required`` is empty."""
    missing = missing_required(conn, entity_kind, entity_id, field_ids)
    if missing:
        raise ValidationError(
            "fieldvalue_required_missing",
            fields=", ".join(s.label for s in missing),
            field_ids=tuple(s.id for s in missing),
        )


def default_values(conn: sqlite3.Connection, work_type_id: int) -> dict[int, object]:
    """Defaults of the live fields as ``{field_id: value}``, ready for ``set_values`` / a new-item form.

    Choice defaults are resolved to choice ids; a default whose choice or person is no longer live is skipped.
    """
    out: dict[int, object] = {}
    for spec in describe_fields(conn, work_type_id):
        if spec.default is None:
            continue
        try:
            value = _coerce(conn, spec, spec.default if not isinstance(spec.default, tuple) else list(spec.default), None)
        except ValidationError:
            continue  # the referenced choice / person was archived since the default was set
        if value is not None:
            out[spec.id] = value
    return out


def apply_defaults(session: WorkspaceSession, entity_kind: str, entity_id: int) -> dict[int, tuple[object, object]]:
    """Fill the record's still empty fields with their defaults (existing values are never overwritten)."""
    session.require_writable()
    conn = session.conn
    sql = _entity(entity_kind)
    entity = _require(conn, sql.table, entity_id)
    if entity["work_type_id"] is None:
        return {}
    stored = _read_stored(conn, sql, entity_id)
    wanted = {fid: v for fid, v in default_values(conn, entity["work_type_id"]).items() if fid not in stored}
    return set_values(session, entity_kind, entity_id, wanted)
