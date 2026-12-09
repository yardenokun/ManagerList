"""Workflow definitions: drafts, immutable versions, publishing - the builder side of the generic engine.

Qt-free. Mutations take a ``WorkspaceSession`` (they refuse read-only sessions, run in one transaction and write
audit rows); reads take a plain connection (see ``workflow_defs_model``). The runtime (instances, transitions) is a
separate module that consumes what is published here.

Lifecycle
* A definition has numbered versions: ``draft`` -> ``published`` -> ``retired``. There is at most one draft.
  ``ensure_draft`` opens it: empty for a definition without versions, otherwise a deep clone of the latest published
  version (same ``stage_key`` values, same item lineage, ``based_on_version_id`` set).
* Only a draft can be edited. Every edit function checks this first and raises ``wf_version_not_draft`` (the
  database triggers are the second line of defence and are translated to the same error).
* ``publish_draft`` validates (``validate_draft``), publishes the draft and retires the previously published
  version. Existing instances stay pinned to the version they were created from. Version numbers are sequential
  per definition (no gaps; the number of a discarded draft is reused).
* ``duplicate_definition`` copies the latest published version (or the draft of a never-published definition) into
  a NEW definition as an unpublished draft: a copy is a new template somebody should review before it is used,
  so it never goes live by itself. Item lineage is not shared with the source (fresh uids).

Conventions
* ``stage_key`` (``[a-z][a-z0-9_]{1,63}``, 2..64 characters) is generated as ``stage_<n>`` where ``n`` exceeds every number ever
  used in ANY version of the definition, so a removed stage's key is never silently re-assigned to a new stage
  (history and migration map by key). Should that key outgrow 64 characters (after an explicit key such as
  ``stage_9999...``) the smallest number no version has ever used is taken instead. An explicit key may be reused
  on purpose ("this is the same stage").
* ``position`` is a dense 1-based order inside its parent (stages in a version, items in a stage, transitions
  leaving a stage); the services renumber after every add/move/remove, also the transitions that a removed stage
  takes with it.
* Text is trimmed, display-only bidi isolates are stripped, control characters are refused. Text that is only
  invisible characters counts as empty. Text that looks like a file path, UNC path or URL is refused (a template
  never carries resources, and what the builder stores must be importable again); version notes are the one free
  text that is not part of a template and may contain anything printable.
* Names are unique among live definitions (and stage names within a version) under ``name_key``: case, niqqud,
  final letters and invisible marks do not make two names different.
* A seed-time caller that only has a connection may pass any object offering ``conn``, ``read_only``,
  ``require_writable()`` and ``record(...)``; nothing else of ``WorkspaceSession`` is used.
"""

from __future__ import annotations

import contextlib
import functools
import itertools
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence

from researchmanager.core import store
from researchmanager.core.audit import new_uid
from researchmanager.core.workflow_defs_diff import (
    Change,
    ItemDiff,
    StageDiff,
    StageMove,
    VersionDiff,
    diff_versions,
)
from researchmanager.core.workflow_defs_model import (
    BACKWARD_KINDS,
    DURATION_BASES,
    FORWARD_KINDS,
    GATE_APPLIES_ON,
    GATE_KINDS,
    LIMITS,
    STAGE_KEY_RE,
    TRANSITION_KINDS,
    VERSION_STATUSES,
    DefinitionInfo,
    DeliverableInfo,
    GateInfo,
    RequiredFieldInfo,
    StageInfo,
    StepTemplateInfo,
    TransitionInfo,
    VersionDescription,
    VersionInfo,
    describe_version,
    draft_version,
    get_definition,
    get_version,
    item_lineage,
    latest_published,
    list_definitions,
    list_versions,
)
from researchmanager.core.workflow_defs_text import (
    display_text,
    is_blank,
    looks_like_resource,
    name_key,
    positive_finite,
    strip_invisible,
)
from researchmanager.core.workflow_defs_validate import PROBLEM_CODES, Problem, validate_draft
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import strip_isolates, t

# --------------------------------------------------------------------------------------------- audit vocabulary

KIND_DEFINITION = "workflow_definition"
KIND_VERSION = "workflow_version"
KIND_STAGE = "stage_def"
KIND_TRANSITION = "transition_def"
KIND_GATE = "gate_def"
KIND_DELIVERABLE = "deliverable_def"
KIND_STEP = "step_template"

OP_CREATED = "workflow_created"
OP_UPDATED = "workflow_updated"
OP_ARCHIVED = "workflow_archived"
OP_RESTORED = "workflow_restored"
OP_DUPLICATED = "workflow_duplicated"
OP_IMPORTED = "workflow_imported"
OP_DRAFT_CREATED = "workflow_draft_created"
OP_DRAFT_UPDATED = "workflow_draft_updated"
OP_DRAFT_DISCARDED = "workflow_draft_discarded"
OP_PUBLISHED = "workflow_published"
OP_RETIRED = "workflow_retired"
OP_STAGE_ADDED = "workflow_stage_added"
OP_STAGE_UPDATED = "workflow_stage_updated"
OP_STAGE_MOVED = "workflow_stage_moved"
OP_STAGE_REMOVED = "workflow_stage_removed"
OP_TRANSITION_ADDED = "workflow_transition_added"
OP_TRANSITION_UPDATED = "workflow_transition_updated"
OP_TRANSITION_MOVED = "workflow_transition_moved"
OP_TRANSITION_REMOVED = "workflow_transition_removed"
OP_GATE_ADDED = "workflow_gate_added"
OP_GATE_UPDATED = "workflow_gate_updated"
OP_GATE_MOVED = "workflow_gate_moved"
OP_GATE_REMOVED = "workflow_gate_removed"
OP_DELIVERABLE_ADDED = "workflow_deliverable_added"
OP_DELIVERABLE_UPDATED = "workflow_deliverable_updated"
OP_DELIVERABLE_MOVED = "workflow_deliverable_moved"
OP_DELIVERABLE_REMOVED = "workflow_deliverable_removed"
OP_STEP_ADDED = "workflow_step_added"
OP_STEP_UPDATED = "workflow_step_updated"
OP_STEP_MOVED = "workflow_step_moved"
OP_STEP_REMOVED = "workflow_step_removed"
OP_REQUIRED_FIELD_ADDED = "workflow_required_field_added"
OP_REQUIRED_FIELD_REMOVED = "workflow_required_field_removed"

# Every operation written by this package; each needs an ``audit.op.<name>`` Hebrew key (tests enforce it).
AUDIT_OPERATIONS = tuple(v for k, v in sorted(globals().items()) if k.startswith("OP_") and isinstance(v, str))

NAME_MAX = 200
TEXT_MAX = 5000
MAX_DURATION_DAYS = 36500
_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
_FORBIDDEN_BIDI = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))
_UNSET: object = object()

MUTATORS: list[str] = []  # names of every public mutating function (tests assert they all refuse read-only)


# --------------------------------------------------------------------------------------------- errors


class DraftInvalidError(ValidationError):
    """Publishing was refused: ``problems`` lists everything wrong with the draft."""

    def __init__(self, problems: Sequence[Problem]) -> None:
        self.problems = tuple(problems)
        super().__init__(
            "wf_draft_invalid",
            detail="; ".join(f"{p.code}({p.stage_key})" for p in self.problems),
            count=len(self.problems),
        )

    def user_message(self) -> str:
        shown = 12
        lines = [f"• {p.message()}" for p in self.problems[:shown]]
        if len(self.problems) > shown:
            lines.append(t("wfdef.problem.more", count=len(self.problems) - shown))
        return "\n".join([super().user_message(), *lines])


_DB_ERROR_CODES = (
    ("version_immutable", "wf_version_not_draft"),
    ("version_bad_transition", "wf_version_not_draft"),
    ("transition_version_mismatch", "wf_cross_version"),
    ("ux_workflow_definition_name", "duplicate_name"),
    ("workflow_definition.name_norm", "duplicate_name"),
    ("stage_def.version_id, stage_def.stage_key", "wf_stage_key_taken"),
    ("transition_def.from_stage_id", "wf_duplicate_transition"),
)


@contextlib.contextmanager
def _translate_db_errors() -> Iterator[None]:
    """Turn predictable trigger/constraint failures into catalog errors; anything else is a bug and propagates."""
    try:
        yield
    except sqlite3.IntegrityError as exc:
        text = str(exc)
        for marker, code in _DB_ERROR_CODES:
            if marker in text:
                raise ValidationError(code, detail=text) from exc
        raise
    except OverflowError as exc:
        if "SQLite" not in str(exc):  # anything else is a bug, not a refusal
            raise
        # an id beyond SQLite's 64-bit range cannot name a row
        raise ValidationError("entity_not_found", detail=str(exc)) from exc


def _mutation(fn: Callable) -> Callable:
    """Decorator for public mutators: refuse read-only sessions first, translate database errors."""

    @functools.wraps(fn)
    def wrapper(session: WorkspaceSession, *args, **kwargs):
        session.require_writable()
        with _translate_db_errors():
            return fn(session, *args, **kwargs)

    MUTATORS.append(fn.__name__)
    return wrapper


# --------------------------------------------------------------------------------------------- value cleaning


def text_problem(text: str, *, multiline: bool = False, paths: bool = True) -> str | None:
    """Why a string must not be stored: ``control`` / ``surrogate`` / ``bidi`` / ``path`` (else None).

    Multi-line texts may contain newline and tab. Bidi embedding/override/isolate characters are refused (they can
    visually reorder text); the LRM/RLM marks used in Hebrew text are fine. With ``paths`` (the default) text that
    looks like a file path, UNC path or URL is refused as well (see ``workflow_defs_text.looks_like_resource``).
    """
    for ch in text:
        category = unicodedata.category(ch)
        if category == "Cc" and not (multiline and ch in "\n\t"):
            return "control"
        if category == "Cs":
            return "surrogate"
        if ch in _FORBIDDEN_BIDI:
            return "bidi"
    if paths and looks_like_resource(text):
        return "path"
    return None


def _bad(field: str, detail: str) -> ValidationError:
    return ValidationError("invalid_value", field=field, detail=detail)


def _text(
    value: object,
    field: str,
    *,
    required: bool = False,
    max_len: int = TEXT_MAX,
    multiline: bool = False,
    paths: bool = True,
) -> str | None:
    """Trimmed text or None. Raises ``required`` / ``too_long`` / ``invalid_value`` / ``wf_path_like_text``.

    Text of invisible characters only is empty (``required`` for a name, None for optional text).
    """
    if value is not None and not isinstance(value, str):
        raise _bad(field, "text expected")
    text = strip_isolates(value) if value is not None else None
    if text is not None and multiline:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = store.clean_text(text, required=required, field=field, max_len=max_len)
    if text is not None and is_blank(text):
        if required:
            raise ValidationError("required", field=field)
        return None
    if text is not None:
        reason = text_problem(text, multiline=multiline, paths=paths)
        if reason == "path":
            raise ValidationError("wf_path_like_text", field=field, detail="looks like a path or URL")
        if reason:
            raise _bad(field, f"{reason} character")
    return text


def clean_name(value: object, field: str = "name") -> str:
    """A valid definition/stage/item name: trimmed, 1..``NAME_MAX`` chars, no control characters."""
    return _text(value, field, required=True, max_len=NAME_MAX) or ""


def _name(field: str = "name") -> Callable[[object], str | None]:
    return lambda v: _text(v, field, required=True, max_len=NAME_MAX)


def _label(field: str) -> Callable[[object], str | None]:
    return lambda v: _text(v, field, max_len=NAME_MAX)


def _block(field: str) -> Callable[[object], str | None]:
    return lambda v: _text(v, field, multiline=True)


def _flag(value: object, field: str) -> int:
    if not isinstance(value, bool):
        raise _bad(field, "boolean expected")
    return int(value)


def _flag_cleaner(field: str) -> Callable[[object], int]:
    return lambda v: _flag(v, field)


def _choice(value: object, field: str, allowed: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise _bad(field, f"one of {', '.join(allowed)} expected")
    return value


def _choice_cleaner(field: str, allowed: Sequence[str]) -> Callable[[object], str]:
    return lambda v: _choice(v, field, allowed)


def _duration_days(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_DURATION_DAYS:
        raise _bad("duration_days", f"integer 0..{MAX_DURATION_DAYS} expected")
    return value


def _color(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _COLOR_RE.fullmatch(value):
        raise _bad("color", "#rrggbb expected")
    return value.lower()


def _weight(value: object) -> float | None:
    if value is None:
        return None
    number = positive_finite(value)
    if number is None:
        raise _bad("weight", "positive finite number expected")
    return number


def _position(value: object, upper: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= upper:
        raise _bad("position", f"integer 1..{upper} expected")
    return value


_STAGE_CLEANERS: dict[str, Callable[[object], object]] = {
    "name": _name(),
    "description": _block("description"),
    "is_optional": _flag_cleaner("is_optional"),
    "is_terminal": _flag_cleaner("is_terminal"),
    "duration_days": _duration_days,
    "duration_basis": _choice_cleaner("duration_basis", DURATION_BASES),
    "owner_label": _label("owner_label"),
    "reviewer_label": _label("reviewer_label"),
    "entry_criteria": _block("entry_criteria"),
    "exit_criteria": _block("exit_criteria"),
    "require_steps_done": _flag_cleaner("require_steps_done"),
    "color": _color,
}
_STAGE_EDITABLE = frozenset(_STAGE_CLEANERS) | {"is_initial"}

_GATE_CLEANERS: dict[str, Callable[[object], object]] = {
    "name": _name(),
    "kind": _choice_cleaner("kind", GATE_KINDS),
    "applies_on": _choice_cleaner("applies_on", GATE_APPLIES_ON),
    "description": _block("description"),
    "allow_override": _flag_cleaner("allow_override"),
    "approver_label": _label("approver_label"),
}
_DELIVERABLE_CLEANERS: dict[str, Callable[[object], object]] = {
    "name": _name(),
    "description": _block("description"),
    "required": _flag_cleaner("required"),
}
_STEP_CLEANERS: dict[str, Callable[[object], object]] = {
    "name": _name(),
    "description": _block("description"),
    "weight": _weight,
}
_TRANSITION_CLEANERS: dict[str, Callable[[object], object]] = {
    "kind": _choice_cleaner("kind", TRANSITION_KINDS),
    "label": _label("label"),
    "requires_reason": _flag_cleaner("requires_reason"),
}


def _clean(cleaners: Mapping[str, Callable[[object], object]], values: Mapping[str, object]) -> dict[str, object]:
    unknown = set(values) - set(cleaners)
    if unknown:
        raise ValueError(f"unknown field(s): {sorted(unknown)}")
    return {k: cleaners[k](v) for k, v in values.items()}


# --------------------------------------------------------------------------------------------- guards


def _require_definition(conn: sqlite3.Connection, definition_id: int) -> sqlite3.Row:
    return store.require(conn, "workflow_definition", definition_id)


def _require_live_definition(conn: sqlite3.Connection, definition_id: int) -> sqlite3.Row:
    row = _require_definition(conn, definition_id)
    if row["archived_at"] is not None:
        raise ValidationError("wf_definition_archived", id=definition_id)
    return row


def _editable_version(conn: sqlite3.Connection, version_id: int) -> sqlite3.Row:
    """The version row if it is a draft of a live definition; ``wf_version_not_draft`` otherwise."""
    version = store.require(conn, "workflow_version", version_id)
    if version["status"] != "draft":
        raise ValidationError("wf_version_not_draft", version_no=version["version_no"], status=version["status"])
    _require_live_definition(conn, version["definition_id"])
    return version


def _editable_row(conn: sqlite3.Connection, table: str, row_id: int) -> sqlite3.Row:
    row = store.require(conn, table, row_id)
    _editable_version(conn, row["version_id"])
    return row


def _check_limit(key: str, current: int) -> None:
    if current >= LIMITS[key]:
        raise ValidationError("wf_limit_reached", limit=LIMITS[key], detail=key)


def _require_free_name(conn: sqlite3.Connection, name: str, exclude_id: int | None = None) -> None:
    taken = conn.execute(
        "SELECT 1 FROM workflow_definition WHERE name_norm = ? AND archived_at IS NULL AND id <> ?",
        (name_key(name), exclude_id or 0),
    ).fetchone()
    if taken:
        raise ValidationError("duplicate_name", field="name")


def unique_definition_name(conn: sqlite3.Connection, base: str) -> str:
    """``base`` if no live definition has that name, else the first free "<base> (copy)", "<base> (copy 2)"...

    The patterns live in the catalog (``wfdef.name.copy_first`` / ``wfdef.name.copy_nth``); the base is shortened
    so the result never exceeds ``NAME_MAX``.
    """
    base = _text(base, "name", required=True, max_len=NAME_MAX) or ""
    candidate, copies = base, 0
    while conn.execute(
        "SELECT 1 FROM workflow_definition WHERE name_norm = ? AND archived_at IS NULL", (name_key(candidate),)
    ).fetchone():
        copies += 1
        key = "wfdef.name.copy_first" if copies == 1 else "wfdef.name.copy_nth"
        overhead = len(t(key, name="", n=copies))
        candidate = t(key, name=base[: NAME_MAX - overhead].rstrip(), n=copies)
    return candidate


# --------------------------------------------------------------------------------------------- ordering

_ORDER_SQL = {
    "stage_def": (
        "SELECT id, position FROM stage_def WHERE version_id = ? ORDER BY position, id",
        "UPDATE stage_def SET position = ? WHERE id = ?",
        "version_id",
    ),
    "gate_def": (
        "SELECT id, position FROM gate_def WHERE stage_id = ? ORDER BY position, id",
        "UPDATE gate_def SET position = ? WHERE id = ?",
        "stage_id",
    ),
    "deliverable_def": (
        "SELECT id, position FROM deliverable_def WHERE stage_id = ? ORDER BY position, id",
        "UPDATE deliverable_def SET position = ? WHERE id = ?",
        "stage_id",
    ),
    "step_template": (
        "SELECT id, position FROM step_template WHERE stage_id = ? ORDER BY position, id",
        "UPDATE step_template SET position = ? WHERE id = ?",
        "stage_id",
    ),
    "transition_def": (
        "SELECT id, position FROM transition_def WHERE from_stage_id = ? ORDER BY position, id",
        "UPDATE transition_def SET position = ? WHERE id = ?",
        "from_stage_id",
    ),
}


def _siblings(conn: sqlite3.Connection, table: str, scope_id: int) -> list[sqlite3.Row]:
    return conn.execute(_ORDER_SQL[table][0], (scope_id,)).fetchall()


def _renumber(conn: sqlite3.Connection, table: str, scope_id: int, ids: Sequence[int]) -> None:
    """Make positions dense 1..n in the given order (only rows whose position changes are written)."""
    current = {r["id"]: r["position"] for r in _siblings(conn, table, scope_id)}
    for index, row_id in enumerate(ids, start=1):
        if current.get(row_id) != index:
            conn.execute(_ORDER_SQL[table][1], (index, row_id))


def _place(conn: sqlite3.Connection, table: str, scope_id: int, row_id: int, position: int) -> None:
    ids = [r["id"] for r in _siblings(conn, table, scope_id) if r["id"] != row_id]
    ids.insert(position - 1, row_id)
    _renumber(conn, table, scope_id, ids)


def _compact(conn: sqlite3.Connection, table: str, scope_id: int) -> None:
    _renumber(conn, table, scope_id, [r["id"] for r in _siblings(conn, table, scope_id)])


def _move(session: WorkspaceSession, table: str, row_id: int, position: int, *, kind: str, op: str) -> None:
    conn = session.conn
    row = _editable_row(conn, table, row_id)
    scope_id = row[_ORDER_SQL[table][2]]
    ids = [r["id"] for r in _siblings(conn, table, scope_id)]
    target = _position(position, len(ids))
    old = ids.index(row_id) + 1
    if old == target:
        return
    with tx(conn):
        _place(conn, table, scope_id, row_id, target)
        session.record(kind, row_id, op, {"position": (old, target)})


# --------------------------------------------------------------------------------------------- definitions


@_mutation
def create_definition(
    session: WorkspaceSession, name: str, description: str | None = None, *, is_builtin: bool = False
) -> int:
    """New definition (live name unique) plus its empty first draft. Returns the definition id."""
    conn = session.conn
    clean_name = _text(name, "name", required=True, max_len=NAME_MAX) or ""
    clean_description = _text(description, "description", multiline=True)
    with tx(conn):
        _require_free_name(conn, clean_name)
        definition_id = store.insert(
            session,
            "workflow_definition",
            {
                "name": clean_name,
                "name_norm": name_key(clean_name),
                "description": clean_description,
                "is_builtin": int(bool(is_builtin)),
            },
            kind=KIND_DEFINITION,
            operation=OP_CREATED,
        )
        _insert_draft(session, definition_id, None)
    return definition_id


@_mutation
def update_definition(
    session: WorkspaceSession, definition_id: int, *, name: object = _UNSET, description: object = _UNSET
) -> dict[str, tuple[object, object]]:
    """Rename and/or change the description. Returns the ``{column: (old, new)}`` that actually changed."""
    conn = session.conn
    row = _require_definition(conn, definition_id)
    changes: dict[str, object] = {}
    if name is not _UNSET:
        changes["name"] = _text(name, "name", required=True, max_len=NAME_MAX)
    if description is not _UNSET:
        changes["description"] = _text(description, "description", multiline=True)
    with tx(conn):
        if "name" in changes:
            if row["archived_at"] is None:
                _require_free_name(conn, str(changes["name"]), exclude_id=definition_id)
            changes["name_norm"] = name_key(str(changes["name"]))
        diff = store.update(
            session, "workflow_definition", definition_id, changes, kind=KIND_DEFINITION, operation=OP_UPDATED
        )
    return {k: v for k, v in diff.items() if not k.endswith("_norm")}


@_mutation
def rename_definition(session: WorkspaceSession, definition_id: int, name: str) -> dict[str, tuple[object, object]]:
    """Convenience for ``update_definition(name=...)``."""
    return update_definition(session, definition_id, name=name)


@_mutation
def archive_definition(session: WorkspaceSession, definition_id: int) -> None:
    """Soft-archive (instances and historical versions stay). No-op when already archived."""
    row = _require_definition(session.conn, definition_id)
    if row["archived_at"] is None:
        store.update(
            session, "workflow_definition", definition_id, {"archived_at": store.now()},
            kind=KIND_DEFINITION, operation=OP_ARCHIVED,
        )


@_mutation
def restore_definition(session: WorkspaceSession, definition_id: int) -> None:
    """Bring an archived definition back; refuses when a live definition took its name meanwhile."""
    conn = session.conn
    row = _require_definition(conn, definition_id)
    if row["archived_at"] is None:
        return
    with tx(conn):
        _require_free_name(conn, row["name"], exclude_id=definition_id)
        store.update(
            session, "workflow_definition", definition_id, {"archived_at": None},
            kind=KIND_DEFINITION, operation=OP_RESTORED,
        )


# --------------------------------------------------------------------------------------------- versions


def _insert_draft(session: WorkspaceSession, definition_id: int, based_on: int | None) -> int:
    conn = session.conn
    version_no = conn.execute(
        "SELECT COALESCE(MAX(version_no), 0) + 1 FROM workflow_version WHERE definition_id = ?", (definition_id,)
    ).fetchone()[0]
    return store.insert(
        session,
        "workflow_version",
        {"definition_id": definition_id, "version_no": version_no, "status": "draft", "based_on_version_id": based_on},
        kind=KIND_VERSION,
        operation=OP_DRAFT_CREATED,
    )


def _clone_source(conn: sqlite3.Connection, definition_id: int) -> sqlite3.Row | None:
    """The version a new draft is based on: the newest non-draft version."""
    return conn.execute(
        "SELECT * FROM workflow_version WHERE definition_id = ? AND status IN ('published', 'retired') "
        "ORDER BY version_no DESC LIMIT 1",
        (definition_id,),
    ).fetchone()


_STAGE_COPY_SQL = (
    "INSERT INTO stage_def (uid, version_id, stage_key, name, description, position, is_optional, is_initial, "
    "is_terminal, duration_days, duration_basis, owner_label, reviewer_label, entry_criteria, exit_criteria, "
    "require_steps_done, color) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)


def _copy_stages(conn: sqlite3.Connection, source_id: int, target_id: int, uid: Callable[[str], str]) -> dict[int, int]:
    mapping: dict[int, int] = {}
    for r in conn.execute("SELECT * FROM stage_def WHERE version_id = ? ORDER BY position, id", (source_id,)):
        cursor = conn.execute(
            _STAGE_COPY_SQL,
            (
                uid(r["uid"]), target_id, r["stage_key"], r["name"], r["description"], r["position"],
                r["is_optional"], r["is_initial"], r["is_terminal"], r["duration_days"], r["duration_basis"],
                r["owner_label"], r["reviewer_label"], r["entry_criteria"], r["exit_criteria"],
                r["require_steps_done"], r["color"],
            ),
        )
        mapping[r["id"]] = int(cursor.lastrowid or 0)
    return mapping


def _copy_stage_children(
    conn: sqlite3.Connection, source_id: int, target_id: int, stages: Mapping[int, int], uid: Callable[[str], str]
) -> None:
    for r in conn.execute(
        "SELECT r.stage_id, r.field_id FROM stage_required_field r JOIN stage_def s ON s.id = r.stage_id "
        "WHERE s.version_id = ?",
        (source_id,),
    ).fetchall():
        conn.execute(
            "INSERT INTO stage_required_field (stage_id, field_id) VALUES (?, ?)", (stages[r["stage_id"]], r["field_id"])
        )
    for r in conn.execute("SELECT * FROM gate_def WHERE version_id = ? ORDER BY stage_id, position, id", (source_id,)):
        conn.execute(
            "INSERT INTO gate_def (uid, version_id, stage_id, kind, applies_on, name, description, allow_override, "
            "approver_label, position) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (uid(r["uid"]), target_id, stages[r["stage_id"]], r["kind"], r["applies_on"], r["name"],
             r["description"], r["allow_override"], r["approver_label"], r["position"]),
        )
    for r in conn.execute(
        "SELECT * FROM deliverable_def WHERE version_id = ? ORDER BY stage_id, position, id", (source_id,)
    ):
        conn.execute(
            "INSERT INTO deliverable_def (uid, version_id, stage_id, name, description, required, position) "
            "VALUES (?,?,?,?,?,?,?)",
            (uid(r["uid"]), target_id, stages[r["stage_id"]], r["name"], r["description"], r["required"], r["position"]),
        )
    for r in conn.execute(
        "SELECT * FROM step_template WHERE version_id = ? ORDER BY stage_id, position, id", (source_id,)
    ):
        conn.execute(
            "INSERT INTO step_template (uid, version_id, stage_id, name, description, weight, position) "
            "VALUES (?,?,?,?,?,?,?)",
            (uid(r["uid"]), target_id, stages[r["stage_id"]], r["name"], r["description"], r["weight"], r["position"]),
        )
    for r in conn.execute("SELECT * FROM transition_def WHERE version_id = ? ORDER BY id", (source_id,)):
        conn.execute(
            "INSERT INTO transition_def (uid, version_id, from_stage_id, to_stage_id, kind, label, requires_reason, "
            "position) VALUES (?,?,?,?,?,?,?,?)",
            (uid(r["uid"]), target_id, stages[r["from_stage_id"]], stages[r["to_stage_id"]], r["kind"], r["label"],
             r["requires_reason"], r["position"]),
        )


def _clone_content(
    conn: sqlite3.Connection, source_id: int, target_id: int, *, version_no: int, keep_lineage: bool
) -> None:
    """Deep copy of all content of one version into an (empty) draft; stage keys are always preserved."""
    uid: Callable[[str], str] = (
        (lambda old: f"{item_lineage(old)}~{version_no}") if keep_lineage else (lambda _old: new_uid())
    )
    stages = _copy_stages(conn, source_id, target_id, uid)
    _copy_stage_children(conn, source_id, target_id, stages, uid)


@_mutation
def ensure_draft(session: WorkspaceSession, definition_id: int) -> int:
    """The id of the open draft, creating it when needed (empty, or a clone of the latest published version)."""
    conn = session.conn
    _require_live_definition(conn, definition_id)
    existing = draft_version(conn, definition_id)
    if existing is not None:
        return existing.id
    with tx(conn):
        source = _clone_source(conn, definition_id)
        version_id = _insert_draft(session, definition_id, source["id"] if source else None)
        if source is not None:
            version_no = get_version(conn, version_id).version_no
            _clone_content(conn, source["id"], version_id, version_no=version_no, keep_lineage=True)
    return version_id


@_mutation
def discard_draft(session: WorkspaceSession, definition_id: int) -> None:
    """Delete the open draft with all its content. Published/retired versions are never touched."""
    conn = session.conn
    _require_definition(conn, definition_id)
    draft = draft_version(conn, definition_id)
    if draft is None:
        raise ValidationError("wf_no_draft", id=definition_id)
    with tx(conn):
        conn.execute("DELETE FROM workflow_version WHERE id = ? AND status = 'draft'", (draft.id,))
        session.record(KIND_VERSION, draft.id, OP_DRAFT_DISCARDED, {"version_no": (draft.version_no, None)})


@_mutation
def set_draft_notes(session: WorkspaceSession, version_id: int, notes: str | None) -> None:
    """Change note shown with the version when it is published (draft only)."""
    _editable_version(session.conn, version_id)
    store.update(
        session, "workflow_version", version_id, {"notes": _text(notes, "notes", multiline=True, paths=False)},
        kind=KIND_VERSION, operation=OP_DRAFT_UPDATED,
    )


@_mutation
def publish_draft(session: WorkspaceSession, definition_id: int, *, notes: object = _UNSET) -> int:
    """Validate and publish the draft, retiring the previously published version. Returns the version id.

    Raises ``wf_no_draft`` without a draft and ``DraftInvalidError`` (``.problems``) when the draft is not valid.
    Instances of the retired version keep running on it.
    """
    conn = session.conn
    _require_live_definition(conn, definition_id)
    draft = draft_version(conn, definition_id)
    if draft is None:
        raise ValidationError("wf_no_draft", id=definition_id)
    with tx(conn):
        problems = validate_draft(conn, draft.id)
        if problems:
            raise DraftInvalidError(problems)
        previous = conn.execute(
            "SELECT id FROM workflow_version WHERE definition_id = ? AND status = 'published'", (definition_id,)
        ).fetchall()
        for row in previous:
            store.update(
                session, "workflow_version", row["id"], {"status": "retired"},
                kind=KIND_VERSION, operation=OP_RETIRED,
            )
        changes: dict[str, object] = {"status": "published", "published_at": store.now()}
        if notes is not _UNSET:
            changes["notes"] = _text(notes, "notes", multiline=True, paths=False)
        store.update(session, "workflow_version", draft.id, changes, kind=KIND_VERSION, operation=OP_PUBLISHED)
    return draft.id


@_mutation
def duplicate_definition(session: WorkspaceSession, definition_id: int, new_name: str) -> int:
    """Copy a definition into a new one whose version 1 is an UNPUBLISHED draft clone (see module docstring).

    Source: the latest published version, else the draft of a never-published definition (an empty source gives an
    empty draft). Returns the new definition id.
    """
    conn = session.conn
    source = get_definition(conn, definition_id)
    name = _text(new_name, "name", required=True, max_len=NAME_MAX) or ""
    with tx(conn):
        _require_free_name(conn, name)
        new_id = store.insert(
            session,
            "workflow_definition",
            {"name": name, "name_norm": name_key(name), "description": source.description, "is_builtin": 0},
            kind=KIND_DEFINITION,
            operation=OP_CREATED,
        )
        version_id = _insert_draft(session, new_id, None)
        origin = _clone_source(conn, definition_id)
        if origin is None and source.draft_version_id is not None:
            origin = conn.execute("SELECT * FROM workflow_version WHERE id = ?", (source.draft_version_id,)).fetchone()
        if origin is not None:
            _clone_content(conn, origin["id"], version_id, version_no=1, keep_lineage=False)
        session.record(
            KIND_DEFINITION, new_id, OP_DUPLICATED,
            {"source_definition_id": (None, definition_id), "source_version_id": (None, origin["id"] if origin else None)},
        )
    return new_id


# --------------------------------------------------------------------------------------------- stages


def _next_stage_key(conn: sqlite3.Connection, definition_id: int) -> str:
    """``stage_<n>`` with n above every number used by any version of the definition (never re-assigned).

    After an explicit key like ``stage_99...9`` (the longest legal one) that key would be longer than 64
    characters; the smallest number no version of the definition has ever used is taken then, so the generated
    key is always legal and still never re-assigns the key of a removed stage.
    """
    rows = conn.execute(
        "SELECT s.stage_key FROM stage_def s JOIN workflow_version v ON v.id = s.version_id WHERE v.definition_id = ?",
        (definition_id,),
    ).fetchall()
    used = {int(m.group(1)) for r in rows if (m := re.fullmatch(r"stage_(\d+)", r["stage_key"]))}
    key = f"stage_{max(used, default=0) + 1}"
    if STAGE_KEY_RE.fullmatch(key):
        return key
    return f"stage_{next(n for n in itertools.count(1) if n not in used)}"


def _stage_key_for_new(conn: sqlite3.Connection, version: sqlite3.Row, requested: object) -> str:
    if requested is None:
        return _next_stage_key(conn, version["definition_id"])
    if not isinstance(requested, str) or not STAGE_KEY_RE.fullmatch(requested):
        raise ValidationError("wf_bad_stage_key", detail=display_text(repr(requested), 120))
    taken = conn.execute(
        "SELECT 1 FROM stage_def WHERE version_id = ? AND stage_key = ?", (version["id"], requested)
    ).fetchone()
    if taken:
        raise ValidationError("wf_stage_key_taken", detail=display_text(requested, 120))
    return requested


def _clear_initial(session: WorkspaceSession, version_id: int, except_id: int | None = None) -> None:
    for row in session.conn.execute(
        "SELECT id FROM stage_def WHERE version_id = ? AND is_initial = 1 AND id <> ?", (version_id, except_id or 0)
    ).fetchall():
        store.update(
            session, "stage_def", row["id"], {"is_initial": 0}, kind=KIND_STAGE, operation=OP_STAGE_UPDATED
        )


@_mutation
def add_stage(
    session: WorkspaceSession,
    version_id: int,
    name: str,
    *,
    stage_key: str | None = None,
    description: str | None = None,
    position: int | None = None,
    is_optional: bool = False,
    is_initial: bool | None = None,
    is_terminal: bool = False,
    duration_days: int | None = None,
    duration_basis: str = "calendar",
    owner_label: str | None = None,
    reviewer_label: str | None = None,
    entry_criteria: str | None = None,
    exit_criteria: str | None = None,
    require_steps_done: bool = False,
    color: str | None = None,
) -> int:
    """Add a stage to a draft. Returns the stage id.

    ``position`` is the 1-based target index (default: last). ``is_initial=None`` makes the first stage of a
    version the initial one; ``True`` moves the single initial flag to this stage.
    """
    conn = session.conn
    version = _editable_version(conn, version_id)
    values = _clean(
        _STAGE_CLEANERS,
        {
            "name": name, "description": description, "is_optional": is_optional, "is_terminal": is_terminal,
            "duration_days": duration_days, "duration_basis": duration_basis, "owner_label": owner_label,
            "reviewer_label": reviewer_label, "entry_criteria": entry_criteria, "exit_criteria": exit_criteria,
            "require_steps_done": require_steps_done, "color": color,
        },
    )
    count = len(_siblings(conn, "stage_def", version_id))
    _check_limit("stages", count)
    target = None if position is None else _position(position, count + 1)
    key = _stage_key_for_new(conn, version, stage_key)
    initial = count == 0 if is_initial is None else bool(_flag(is_initial, "is_initial"))
    with tx(conn):
        if initial:
            _clear_initial(session, version_id)
        stage_id = store.insert(
            session,
            "stage_def",
            {"version_id": version_id, "stage_key": key, **values, "is_initial": int(initial), "position": count + 1},
            kind=KIND_STAGE,
            operation=OP_STAGE_ADDED,
        )
        if target is not None and target != count + 1:
            _place(conn, "stage_def", version_id, stage_id, target)
    return stage_id


@_mutation
def update_stage(session: WorkspaceSession, stage_id: int, **changes: object) -> dict[str, tuple[object, object]]:
    """Change stage attributes (any of name, description, is_optional, is_initial, is_terminal, duration_days,
    duration_basis, owner_label, reviewer_label, entry_criteria, exit_criteria, require_steps_done, color).

    ``stage_key`` and ``position`` are not editable here (``move_stage`` reorders; the key is the stage's identity
    across versions). ``is_initial=True`` moves the initial flag. Returns ``{field: (old, new)}``.
    """
    unknown = set(changes) - _STAGE_EDITABLE
    if unknown:
        raise ValueError(f"unknown stage field(s): {sorted(unknown)}")
    conn = session.conn
    stage = _editable_row(conn, "stage_def", stage_id)
    initial = changes.get("is_initial")
    values = _clean(_STAGE_CLEANERS, {k: v for k, v in changes.items() if k != "is_initial"})
    if "is_initial" in changes:
        values["is_initial"] = _flag(initial, "is_initial")
    with tx(conn):
        if values.get("is_initial") == 1:
            _clear_initial(session, stage["version_id"], except_id=stage_id)
        return store.update(session, "stage_def", stage_id, values, kind=KIND_STAGE, operation=OP_STAGE_UPDATED)


@_mutation
def move_stage(session: WorkspaceSession, stage_id: int, position: int) -> None:
    """Move a stage to the 1-based ``position`` among the stages of its draft."""
    _move(session, "stage_def", stage_id, position, kind=KIND_STAGE, op=OP_STAGE_MOVED)


@_mutation
def remove_stage(session: WorkspaceSession, stage_id: int) -> None:
    """Delete a stage from a draft with its transitions (leaving and entering), gates, deliverables, steps and
    required fields; the positions of the remaining stages and of the transitions that stay are made dense again.

    Removing a stage that earlier versions contain retires it from this version on (diffs show it as removed).
    """
    conn = session.conn
    stage = _editable_row(conn, "stage_def", stage_id)
    with tx(conn):
        # Transitions that ENTER the stage are deleted with it: their sources must close the gap they leave.
        sources = [
            r["from_stage_id"]
            for r in conn.execute(
                "SELECT DISTINCT from_stage_id FROM transition_def WHERE to_stage_id = ? AND from_stage_id <> ?",
                (stage_id, stage_id),
            )
        ]
        conn.execute("DELETE FROM stage_def WHERE id = ?", (stage_id,))
        _compact(conn, "stage_def", stage["version_id"])
        for source_id in sources:
            _compact(conn, "transition_def", source_id)
        session.record(
            KIND_STAGE, stage_id, OP_STAGE_REMOVED, {"stage_key": (stage["stage_key"], None), "name": (stage["name"], None)}
        )


# --------------------------------------------------------------------------------------------- transitions


def _check_transition_shape(from_id: int, to_id: int, kind: str) -> None:
    if from_id == to_id and kind != "rework":
        raise ValidationError("wf_self_transition", detail=kind)


def _transition_exists(conn: sqlite3.Connection, from_id: int, to_id: int, kind: str, exclude_id: int = 0) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM transition_def WHERE from_stage_id = ? AND to_stage_id = ? AND kind = ? AND id <> ?",
            (from_id, to_id, kind, exclude_id),
        ).fetchone()
        is not None
    )


@_mutation
def add_transition(
    session: WorkspaceSession,
    from_stage_id: int,
    to_stage_id: int,
    kind: str = "advance",
    *,
    label: str | None = None,
    requires_reason: bool = False,
    position: int | None = None,
) -> int:
    """Allow moving from one stage to another (advance/skip/branch forward, rework/reopen back).

    Both stages must belong to the same draft. Rework loops are valid; a rework may even target its own stage.
    Whether the geometry makes sense (forward kinds forward, skip around optional stages...) is judged by
    ``validate_draft``, because it depends on the final stage order. Returns the transition id.
    """
    conn = session.conn
    source = _editable_row(conn, "stage_def", from_stage_id)
    target_stage = store.require(conn, "stage_def", to_stage_id)
    if target_stage["version_id"] != source["version_id"]:
        raise ValidationError("wf_cross_version", detail="stages of different versions")
    values = _clean(_TRANSITION_CLEANERS, {"kind": kind, "label": label, "requires_reason": requires_reason})
    _check_transition_shape(from_stage_id, to_stage_id, str(values["kind"]))
    if _transition_exists(conn, from_stage_id, to_stage_id, str(values["kind"])):
        raise ValidationError("wf_duplicate_transition", detail="same from/to/kind")
    _check_limit(
        "transitions",
        conn.execute("SELECT COUNT(*) FROM transition_def WHERE version_id = ?", (source["version_id"],)).fetchone()[0],
    )
    count = len(_siblings(conn, "transition_def", from_stage_id))
    target = None if position is None else _position(position, count + 1)
    with tx(conn):
        transition_id = store.insert(
            session,
            "transition_def",
            {
                "version_id": source["version_id"], "from_stage_id": from_stage_id, "to_stage_id": to_stage_id,
                **values, "position": count + 1,
            },
            kind=KIND_TRANSITION,
            operation=OP_TRANSITION_ADDED,
        )
        if target is not None and target != count + 1:
            _place(conn, "transition_def", from_stage_id, transition_id, target)
    return transition_id


@_mutation
def update_transition(session: WorkspaceSession, transition_id: int, **changes: object) -> dict[str, tuple[object, object]]:
    """Change ``kind``, ``label`` and/or ``requires_reason`` (endpoints are fixed: remove and add instead)."""
    conn = session.conn
    row = _editable_row(conn, "transition_def", transition_id)
    values = _clean(_TRANSITION_CLEANERS, changes)
    kind = str(values.get("kind", row["kind"]))
    _check_transition_shape(row["from_stage_id"], row["to_stage_id"], kind)
    if _transition_exists(conn, row["from_stage_id"], row["to_stage_id"], kind, exclude_id=transition_id):
        raise ValidationError("wf_duplicate_transition", detail="same from/to/kind")
    return store.update(
        session, "transition_def", transition_id, values, kind=KIND_TRANSITION, operation=OP_TRANSITION_UPDATED
    )


@_mutation
def move_transition(session: WorkspaceSession, transition_id: int, position: int) -> None:
    """Reorder a transition among those leaving the same stage (display order of the alternatives)."""
    _move(session, "transition_def", transition_id, position, kind=KIND_TRANSITION, op=OP_TRANSITION_MOVED)


@_mutation
def remove_transition(session: WorkspaceSession, transition_id: int) -> None:
    conn = session.conn
    row = _editable_row(conn, "transition_def", transition_id)
    with tx(conn):
        conn.execute("DELETE FROM transition_def WHERE id = ?", (transition_id,))
        _compact(conn, "transition_def", row["from_stage_id"])
        session.record(KIND_TRANSITION, transition_id, OP_TRANSITION_REMOVED, {"kind": (row["kind"], None)})


# --------------------------------------------------------------------------------------------- stage children


def _add_child(
    session: WorkspaceSession,
    table: str,
    stage_id: int,
    values: Mapping[str, object],
    *,
    limit: str,
    position: int | None,
    kind: str,
    op: str,
) -> int:
    conn = session.conn
    stage = _editable_row(conn, "stage_def", stage_id)
    count = len(_siblings(conn, table, stage_id))
    _check_limit(limit, count)
    target = None if position is None else _position(position, count + 1)
    with tx(conn):
        row_id = store.insert(
            session,
            table,
            {"version_id": stage["version_id"], "stage_id": stage_id, **values, "position": count + 1},
            kind=kind,
            operation=op,
        )
        if target is not None and target != count + 1:
            _place(conn, table, stage_id, row_id, target)
    return row_id


def _remove_child(session: WorkspaceSession, table: str, row_id: int, *, kind: str, op: str) -> None:
    conn = session.conn
    row = _editable_row(conn, table, row_id)
    with tx(conn):
        conn.execute(_DELETE_SQL[table], (row_id,))
        _compact(conn, table, row["stage_id"])
        session.record(kind, row_id, op, {"name": (row["name"], None)})


_DELETE_SQL = {
    "gate_def": "DELETE FROM gate_def WHERE id = ?",
    "deliverable_def": "DELETE FROM deliverable_def WHERE id = ?",
    "step_template": "DELETE FROM step_template WHERE id = ?",
}


@_mutation
def add_gate(
    session: WorkspaceSession,
    stage_id: int,
    name: str,
    *,
    kind: str = "approval",
    applies_on: str = "exit",
    description: str | None = None,
    allow_override: bool = False,
    approver_label: str | None = None,
    position: int | None = None,
) -> int:
    """Add a gate (approval / checklist / deliverable check) guarding entry to or exit from a stage.

    ``allow_override`` says whether an authorized person may pass the gate unmet (with reason); the runtime
    records who/when/why. Returns the gate id.
    """
    values = _clean(
        _GATE_CLEANERS,
        {
            "name": name, "kind": kind, "applies_on": applies_on, "description": description,
            "allow_override": allow_override, "approver_label": approver_label,
        },
    )
    return _add_child(
        session, "gate_def", stage_id, values, limit="gates", position=position, kind=KIND_GATE, op=OP_GATE_ADDED
    )


@_mutation
def update_gate(session: WorkspaceSession, gate_id: int, **changes: object) -> dict[str, tuple[object, object]]:
    """Change name, kind, applies_on, description, allow_override and/or approver_label of a gate."""
    _editable_row(session.conn, "gate_def", gate_id)
    return store.update(
        session, "gate_def", gate_id, _clean(_GATE_CLEANERS, changes), kind=KIND_GATE, operation=OP_GATE_UPDATED
    )


@_mutation
def move_gate(session: WorkspaceSession, gate_id: int, position: int) -> None:
    _move(session, "gate_def", gate_id, position, kind=KIND_GATE, op=OP_GATE_MOVED)


@_mutation
def remove_gate(session: WorkspaceSession, gate_id: int) -> None:
    _remove_child(session, "gate_def", gate_id, kind=KIND_GATE, op=OP_GATE_REMOVED)


@_mutation
def add_deliverable(
    session: WorkspaceSession,
    stage_id: int,
    name: str,
    *,
    description: str | None = None,
    required: bool = True,
    position: int | None = None,
) -> int:
    """Add a deliverable (תוצר) a stage is expected to produce. Returns the deliverable id."""
    values = _clean(_DELIVERABLE_CLEANERS, {"name": name, "description": description, "required": required})
    return _add_child(
        session, "deliverable_def", stage_id, values, limit="deliverables", position=position,
        kind=KIND_DELIVERABLE, op=OP_DELIVERABLE_ADDED,
    )


@_mutation
def update_deliverable(session: WorkspaceSession, deliverable_id: int, **changes: object) -> dict[str, tuple[object, object]]:
    _editable_row(session.conn, "deliverable_def", deliverable_id)
    return store.update(
        session, "deliverable_def", deliverable_id, _clean(_DELIVERABLE_CLEANERS, changes),
        kind=KIND_DELIVERABLE, operation=OP_DELIVERABLE_UPDATED,
    )


@_mutation
def move_deliverable(session: WorkspaceSession, deliverable_id: int, position: int) -> None:
    _move(session, "deliverable_def", deliverable_id, position, kind=KIND_DELIVERABLE, op=OP_DELIVERABLE_MOVED)


@_mutation
def remove_deliverable(session: WorkspaceSession, deliverable_id: int) -> None:
    _remove_child(session, "deliverable_def", deliverable_id, kind=KIND_DELIVERABLE, op=OP_DELIVERABLE_REMOVED)


@_mutation
def add_step_template(
    session: WorkspaceSession,
    stage_id: int,
    name: str,
    *,
    description: str | None = None,
    weight: float | None = None,
    position: int | None = None,
) -> int:
    """Add a checklist step (צעד) that every new instance gets for this stage. ``weight`` must be > 0 or None."""
    values = _clean(_STEP_CLEANERS, {"name": name, "description": description, "weight": weight})
    return _add_child(
        session, "step_template", stage_id, values, limit="step_templates", position=position,
        kind=KIND_STEP, op=OP_STEP_ADDED,
    )


@_mutation
def update_step_template(session: WorkspaceSession, step_id: int, **changes: object) -> dict[str, tuple[object, object]]:
    _editable_row(session.conn, "step_template", step_id)
    return store.update(
        session, "step_template", step_id, _clean(_STEP_CLEANERS, changes), kind=KIND_STEP, operation=OP_STEP_UPDATED
    )


@_mutation
def move_step_template(session: WorkspaceSession, step_id: int, position: int) -> None:
    _move(session, "step_template", step_id, position, kind=KIND_STEP, op=OP_STEP_MOVED)


@_mutation
def remove_step_template(session: WorkspaceSession, step_id: int) -> None:
    _remove_child(session, "step_template", step_id, kind=KIND_STEP, op=OP_STEP_REMOVED)


# --------------------------------------------------------------------------------------------- required fields


def _check_required_field(conn: sqlite3.Connection, field_id: int) -> None:
    """The field must exist and be assignable: neither the field nor its work type may be archived."""
    field = store.require(conn, "field_definition", field_id)
    if field["archived_at"] is not None:
        raise ValidationError("archived_ref", entity="field_definition", id=field_id)
    work_type = store.require(conn, "work_type", field["work_type_id"])
    if work_type["archived_at"] is not None:
        raise ValidationError("archived_ref", entity="work_type", id=work_type["id"])


def _has_required_field(conn: sqlite3.Connection, stage_id: int, field_id: int) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM stage_required_field WHERE stage_id = ? AND field_id = ?", (stage_id, field_id)
        ).fetchone()
        is not None
    )


@_mutation
def add_required_field(session: WorkspaceSession, stage_id: int, field_id: int) -> None:
    """Require a custom field (``field_definition.id``; field and work type not archived) to be filled before the
    stage completes."""
    conn = session.conn
    _editable_row(conn, "stage_def", stage_id)
    _check_required_field(conn, field_id)
    if _has_required_field(conn, stage_id, field_id):
        raise ValidationError("wf_duplicate_required_field", detail=f"field {field_id}")
    _check_limit(
        "required_fields",
        conn.execute("SELECT COUNT(*) FROM stage_required_field WHERE stage_id = ?", (stage_id,)).fetchone()[0],
    )
    with tx(conn):
        conn.execute("INSERT INTO stage_required_field (stage_id, field_id) VALUES (?, ?)", (stage_id, field_id))
        session.record(KIND_STAGE, stage_id, OP_REQUIRED_FIELD_ADDED, {"field_id": (None, field_id)})


@_mutation
def remove_required_field(session: WorkspaceSession, stage_id: int, field_id: int) -> None:
    conn = session.conn
    _editable_row(conn, "stage_def", stage_id)
    if not _has_required_field(conn, stage_id, field_id):
        raise ValidationError("entity_not_found", entity="stage_required_field", id=field_id)
    with tx(conn):
        conn.execute("DELETE FROM stage_required_field WHERE stage_id = ? AND field_id = ?", (stage_id, field_id))
        session.record(KIND_STAGE, stage_id, OP_REQUIRED_FIELD_REMOVED, {"field_id": (field_id, None)})


@_mutation
def set_required_fields(session: WorkspaceSession, stage_id: int, field_ids: Sequence[int]) -> None:
    """Replace the stage's required fields by exactly ``field_ids`` (duplicates ignored), atomically.

    Only fields that are NEW for the stage must be assignable (not archived): a requirement that is already there
    and has become stale is kept as it is (``validate_draft`` reports it) instead of blocking every other change.
    """
    conn = session.conn
    _editable_row(conn, "stage_def", stage_id)
    wanted = list(dict.fromkeys(field_ids))
    current = {r["field_id"] for r in conn.execute("SELECT field_id FROM stage_required_field WHERE stage_id = ?", (stage_id,))}
    for field_id in wanted:
        if field_id not in current:
            _check_required_field(conn, field_id)
    if len(wanted) > LIMITS["required_fields"]:
        raise ValidationError("wf_limit_reached", limit=LIMITS["required_fields"], detail="required_fields")
    with tx(conn):
        for field_id in sorted(current - set(wanted)):
            remove_required_field(session, stage_id, field_id)
        for field_id in wanted:
            if field_id not in current:
                add_required_field(session, stage_id, field_id)


__all__ = [
    # read model
    "DefinitionInfo", "VersionInfo", "GateInfo", "DeliverableInfo", "StepTemplateInfo", "RequiredFieldInfo",
    "StageInfo", "TransitionInfo", "VersionDescription", "describe_version", "get_definition",
    "list_definitions", "get_version", "list_versions", "latest_published", "draft_version", "item_lineage",
    "DURATION_BASES", "GATE_APPLIES_ON", "GATE_KINDS", "TRANSITION_KINDS", "VERSION_STATUSES", "FORWARD_KINDS",
    "BACKWARD_KINDS", "STAGE_KEY_RE", "LIMITS",
    # validation and diff
    "PROBLEM_CODES", "Problem", "validate_draft", "Change", "ItemDiff", "StageDiff", "StageMove", "VersionDiff",
    "diff_versions",
    # mutations
    "DraftInvalidError", "MUTATORS", "AUDIT_OPERATIONS", "text_problem", "clean_name", "unique_definition_name",
    "is_blank", "name_key", "looks_like_resource", "positive_finite", "strip_invisible",
    "create_definition", "update_definition", "rename_definition", "archive_definition", "restore_definition",
    "ensure_draft", "discard_draft", "set_draft_notes", "publish_draft", "duplicate_definition",
    "add_stage", "update_stage", "move_stage", "remove_stage",
    "add_transition", "update_transition", "move_transition", "remove_transition",
    "add_gate", "update_gate", "move_gate", "remove_gate",
    "add_deliverable", "update_deliverable", "move_deliverable", "remove_deliverable",
    "add_step_template", "update_step_template", "move_step_template", "remove_step_template",
    "add_required_field", "remove_required_field", "set_required_fields",
]
