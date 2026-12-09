"""Classification services: categories, nested subjects, tags, priorities and status labels.

Qt-free. Mutations take a ``WorkspaceSession`` and refuse read-only sessions; reads take a connection.

Rules (every one of them has a test in ``tests/test_classification.py``):

* **Archive, never break.** Records reference classification rows by id. Renaming, recoloring, reordering or
  archiving a row never touches those records, and archived rows stay readable. ``ensure_active`` /
  ``check_assignment`` are what *new* assignments call: an archived row is refused with ``archived_ref``.
* **Independent.** A category (and every other classification) belongs to the record that carries it: a purchasing
  task inside an R&D project keeps the purchasing category. No function here reads or writes task/project
  classification columns, and none takes a task or project id (``usage_counts`` only *counts* references).
* **Names** are unique among non-archived rows (subjects: among siblings), compared through ``name_key``: niqqud,
  final letters, case, invisible format characters (bidi marks and isolates, zero-width characters, BOM, soft
  hyphen) and the typographic variants of quotes and dashes (gershayim ``״`` = ``"``, geresh ``׳`` = ``'``, maqaf
  ``־`` = ``-``) do not matter. Restoring a row whose name is taken is refused.
* **Names are stored clean**: invisible format characters are removed before anything is checked or stored (pasted
  Hebrew text routinely carries an RLM, text copied from an ``ltr()`` display carries isolates - CLAUDE.md invariant
  6), so a name made only of such characters is an empty name (``required``). Control characters, lone surrogates
  and the XML-illegal noncharacters are refused (``invalid_value``): every text must be exportable to XLSX/DOCX.
* **Order** is deterministic everywhere: ``sort_order`` (``rank`` for priorities), then ``name_norm``, then id;
  archived rows always last. Priorities keep a contiguous rank ``1..n`` among the active rows (1 = most urgent).
  A restored category/subject/status label returns where it was (its remembered ``sort_order``); when a live row
  has meanwhile been numbered the same, the restored row goes first among them and the list is renumbered, so a
  restored row never lands at an arbitrary place. A restored priority returns at the rank it had.
* **Subjects** form a tree. Re-parenting refuses cycles (``cycle``) and trees deeper than ``MAX_SUBJECT_DEPTH``
  levels (``subject_too_deep``, counted over the whole moved subtree). Archiving a subject archives its active
  subtree in one transaction (a live child under an archived parent would be unreachable); restoring restores only
  that subject and needs a live parent (``archived_ref`` otherwise).
* **Status labels** map a user-visible name to one of the seven stable execution states (``constants.STATES``);
  that mapping is fixed for the life of the label (``semantic_locked``) because records already carry the state.
  At most one *active* label per state is the default (DB-enforced). A state never ends up without a usable label:
  the first active label of a state becomes its default automatically; archiving the default promotes the next
  active label of that state (``sort_order``, ``name_norm``, id); archiving the only active label of a state is
  refused (``state_needs_label``); restoring a label makes it the default only when its state has none.
* Everything is audited with entity-specific operation names (``AUDIT_OPERATIONS``; each has an
  ``audit.op.<operation>`` Hebrew label). Compound operations run in one transaction (savepoint when nested), so a
  failure midway leaves nothing behind. DB integrity errors that can be predicted never leak raw.
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
import unicodedata
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from researchmanager.core import store
from researchmanager.core.constants import STATES
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

NAME_MAX: Final = 120
MAX_SUBJECT_DEPTH: Final = 6  # levels, the root level being 1
UP: Final = "up"  # toward the start of the list (for priorities: more urgent)
DOWN: Final = "down"
PATH_SEPARATOR: Final = " › "  # mirrored automatically in right-to-left text

CLASSIFICATION_TABLES: Final = ("category", "subject", "tag", "priority_level", "status_label")

AUDIT_OPERATIONS: Final = (
    "category_created",
    "category_updated",
    "category_moved",
    "category_archived",
    "category_restored",
    "subject_created",
    "subject_updated",
    "subject_moved",
    "subject_reparented",
    "subject_archived",
    "subject_restored",
    "tag_created",
    "tag_updated",
    "tag_archived",
    "tag_restored",
    "priority_created",
    "priority_updated",
    "priority_moved",
    "priority_archived",
    "priority_restored",
    "status_label_created",
    "status_label_updated",
    "status_label_moved",
    "status_label_default_changed",
    "status_label_archived",
    "status_label_restored",
)

_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
_PREFIX = {
    "category": "category",
    "subject": "subject",
    "tag": "tag",
    "priority_level": "priority",
    "status_label": "status_label",
}
_ORDER_COLUMN = {"category": "sort_order", "subject": "sort_order", "priority_level": "rank", "status_label": "sort_order"}


# ------------------------------------------------------------------------------------------------ validation


# Characters that show nothing although they are not "format" characters (Hangul fillers, Braille blank).
_BLANK_GLYPHS: Final = frozenset("\u115f\u1160\u3164\uffa0\u2800")
_NONCHARACTERS: Final = frozenset("\ufffe\uffff")  # illegal in XML 1.0 (so in XLSX/DOCX parts)
# Typographic variants of the characters a Hebrew keyboard types: they fold to the plain ASCII character.
_FOLD: Final = str.maketrans(
    {
        "\u05f4": '"', "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',  # gershayim, curly double quotes
        "\u05f3": "'", "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u02bc": "'",  # geresh, curly single
        "\u05be": "-", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
        "\u2015": "-", "\u2212": "-",  # maqaf, hyphens, dashes, minus
    }
)


def strip_invisible(text: str) -> str:
    """*text* without invisible format characters (category Cf: bidi marks/isolates/overrides, ZWSP/ZWJ/ZWNJ,
    word joiner, BOM, soft hyphen...); the few blank-looking glyphs outside Cf become plain spaces.

    A zero-width joiner inside an emoji sequence goes too: names are labels, and the sequence merely falls apart
    into its single emoji.
    """
    return "".join(" " if ch in _BLANK_GLYPHS else ch for ch in text if unicodedata.category(ch) != "Cf")


def name_key(value: object) -> str:
    """The comparison/search key of a name: ``store.norm`` after dropping invisible characters, with the
    typographic quotes and dashes folded to ASCII. Two names with the same key look the same to a person.

    This is what ``name_norm`` holds for classification rows and people; use it for queries over those columns.
    """
    text = " ".join(strip_invisible("" if value is None else str(value)).split())
    return store.norm(text).translate(_FOLD)


def illegal_character(text: str, *, multiline: bool = False) -> bool:
    """True when *text* holds a character no stored text may hold: a control character (newline and tab only when
    *multiline*), a lone surrogate (it cannot even be encoded) or an XML noncharacter."""
    for ch in text:
        category = unicodedata.category(ch)
        if category == "Cs" or ch in _NONCHARACTERS:
            return True
        if category == "Cc" and not (multiline and ch in "\n\t"):
            return True
    return False


def clean_line(
    value: object, *, field: str = "name", required: bool = False, max_len: int = NAME_MAX
) -> str | None:
    """One-line text: invisible characters dropped, whitespace runs collapsed, at most *max_len* characters.

    ``None`` stays None; a non-text value raises ``invalid_value``. Text with nothing visible left (empty, only
    invisible characters, only niqqud marks) is None, or ``required`` when *required*. Control characters and lone
    surrogates raise ``invalid_value``; too long raises ``too_long``.
    """
    if value is not None and not isinstance(value, str):
        raise ValidationError("invalid_value", field=field)
    text = " ".join(strip_invisible(value or "").split())
    if illegal_character(text):
        raise ValidationError("invalid_value", field=field)
    if not name_key(text):
        if required:
            raise ValidationError("required", field=field)
        return None
    if len(text) > max_len:
        raise ValidationError("too_long", field=field, limit=max_len)
    return text


def clean_name(value: object) -> str:
    """Display name: invisible characters dropped, whitespace runs collapsed, 1..``NAME_MAX`` characters.

    Raises ``required`` (empty, or nothing visible left), ``too_long`` or ``invalid_value``.
    """
    return clean_line(value, field="name", required=True, max_len=NAME_MAX) or ""


def _clean_color(value: object) -> str | None:
    """``#rrggbb`` (stored lowercase) or None; anything else raises ``invalid_color``."""
    text = None if value is None else str(value).strip()
    if not text:
        return None
    if not _COLOR_RE.fullmatch(text):
        raise ValidationError("invalid_color", field="color")
    return text.lower()


def _check_keys(changes: Mapping[str, object], allowed: Collection[str]) -> None:
    unknown = set(changes) - set(allowed)
    if unknown:
        raise ValueError(f"unknown field(s): {sorted(unknown)}")


@contextlib.contextmanager
def _db_guard(entity: str) -> Iterator[None]:
    """Translate predictable DB integrity failures into ``ValidationError`` (after the transaction rolled back)."""
    try:
        yield
    except sqlite3.IntegrityError as exc:
        text = str(exc)
        if "subject_cycle" in text:
            raise ValidationError("cycle", entity=entity, detail=text) from exc
        if "name_norm" in text or "ux_" in text:
            raise ValidationError("duplicate_name", entity=entity, detail=text) from exc
        raise ValidationError("invalid_value", entity=entity, detail=text) from exc


# ------------------------------------------------------------------------------------------------ SQL (static)

_DUP_SQL = {
    "category": "SELECT 1 FROM category WHERE name_norm = ? AND archived_at IS NULL AND id <> ?",
    "tag": "SELECT 1 FROM tag WHERE name_norm = ? AND archived_at IS NULL AND id <> ?",
    "priority_level": "SELECT 1 FROM priority_level WHERE name_norm = ? AND archived_at IS NULL AND id <> ?",
    "status_label": "SELECT 1 FROM status_label WHERE name_norm = ? AND archived_at IS NULL AND id <> ?",
    "subject": (
        "SELECT 1 FROM subject WHERE name_norm = ? AND archived_at IS NULL AND id <> ?"
        " AND COALESCE(parent_id, 0) = ?"
    ),
}

_NEXT_ORDER_SQL = {
    "category": "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM category",
    "status_label": "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM status_label",
    "subject": "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM subject WHERE COALESCE(parent_id, 0) = ?",
}

_ACTIVE_ROWS_SQL = {
    "category": "SELECT id, sort_order FROM category WHERE archived_at IS NULL ORDER BY sort_order, name_norm, id",
    "subject": (
        "SELECT id, sort_order FROM subject WHERE archived_at IS NULL AND COALESCE(parent_id, 0) = ?"
        " ORDER BY sort_order, name_norm, id"
    ),
    "priority_level": (
        "SELECT id, rank AS sort_order FROM priority_level WHERE archived_at IS NULL ORDER BY rank, name_norm, id"
    ),
    "status_label": (
        "SELECT id, sort_order FROM status_label WHERE archived_at IS NULL ORDER BY sort_order, name_norm, id"
    ),
}

_LIST_SQL = {
    "category": (
        "SELECT * FROM category WHERE (? OR archived_at IS NULL)"
        " ORDER BY archived_at IS NOT NULL, sort_order, name_norm, id"
    ),
    "tag": "SELECT * FROM tag WHERE (? OR archived_at IS NULL) ORDER BY archived_at IS NOT NULL, name_norm, id",
    "priority_level": (
        "SELECT * FROM priority_level WHERE (? OR archived_at IS NULL)"
        " ORDER BY archived_at IS NOT NULL, rank, name_norm, id"
    ),
    "status_label": (
        "SELECT * FROM status_label WHERE (? OR archived_at IS NULL)"
        " ORDER BY archived_at IS NOT NULL, sort_order, name_norm, id"
    ),
}
_LIST_STATUS_LABELS_OF_STATE_SQL = (
    "SELECT * FROM status_label WHERE semantic = ? AND (? OR archived_at IS NULL)"
    " ORDER BY archived_at IS NOT NULL, sort_order, name_norm, id"
)

_USAGE_SQL = {
    "category": (
        "SELECT (SELECT COUNT(*) FROM project WHERE category_id = :id) AS projects,"
        " (SELECT COUNT(*) FROM task WHERE category_id = :id) AS tasks,"
        " (SELECT COUNT(*) FROM work_type WHERE default_category_id = :id) AS work_types"
    ),
    "subject": (
        "SELECT (SELECT COUNT(*) FROM project WHERE subject_id = :id) AS projects,"
        " (SELECT COUNT(*) FROM task WHERE subject_id = :id) AS tasks,"
        " (SELECT COUNT(*) FROM subject WHERE parent_id = :id) AS subjects"
    ),
    "tag": (
        "SELECT (SELECT COUNT(*) FROM project_tag WHERE tag_id = :id) AS projects,"
        " (SELECT COUNT(*) FROM task_tag WHERE tag_id = :id) AS tasks"
    ),
    "priority_level": (
        "SELECT (SELECT COUNT(*) FROM project WHERE priority_id = :id) AS projects,"
        " (SELECT COUNT(*) FROM task WHERE priority_id = :id) AS tasks"
    ),
    "status_label": (
        "SELECT (SELECT COUNT(*) FROM project WHERE status_label_id = :id) AS projects,"
        " (SELECT COUNT(*) FROM task WHERE status_label_id = :id) AS tasks"
    ),
}

_ANCESTORS_SQL = (
    "WITH RECURSIVE anc(id, parent_id, name, lvl) AS ("
    " SELECT id, parent_id, name, 1 FROM subject WHERE id = ?"
    " UNION ALL"
    " SELECT s.id, s.parent_id, s.name, anc.lvl + 1 FROM subject s JOIN anc ON s.id = anc.parent_id)"
    " SELECT name FROM anc ORDER BY lvl DESC"
)
_IN_CHAIN_SQL = (
    "WITH RECURSIVE anc(id) AS ("
    " SELECT ? UNION SELECT s.parent_id FROM subject s JOIN anc ON s.id = anc.id WHERE s.parent_id IS NOT NULL)"
    " SELECT 1 FROM anc WHERE id = ?"
)
_SUBTREE_SQL = (
    "WITH RECURSIVE sub(id, lvl) AS ("
    " SELECT id, 1 FROM subject WHERE id = ?"
    " UNION ALL"
    " SELECT s.id, sub.lvl + 1 FROM subject s JOIN sub ON s.parent_id = sub.id)"
    " SELECT id, lvl FROM sub"
)


# ------------------------------------------------------------------------------------------------ shared helpers


def _next_order(conn: sqlite3.Connection, table: str, parent_id: int | None = None) -> int:
    params = (parent_id or 0,) if table == "subject" else ()
    return int(conn.execute(_NEXT_ORDER_SQL[table], params).fetchone()[0])


def _ensure_unique(
    conn: sqlite3.Connection, table: str, name: str, *, exclude_id: int = 0, parent_id: int | None = None
) -> None:
    """Refuse a name already used by another live row (subjects: another live sibling)."""
    params: list[object] = [name_key(name), exclude_id]
    if table == "subject":
        params.append(parent_id or 0)
    if conn.execute(_DUP_SQL[table], params).fetchone():
        raise ValidationError("duplicate_name", entity=table, name=name)


def _active_rows(conn: sqlite3.Connection, table: str, parent_id: int | None = None) -> list[tuple[int, int]]:
    """``(id, order value)`` of the active rows in list order (subjects: the children of *parent_id*)."""
    params = (parent_id or 0,) if table == "subject" else ()
    return [(int(r[0]), int(r[1])) for r in conn.execute(_ACTIVE_ROWS_SQL[table], params)]


def _active_ids(conn: sqlite3.Connection, table: str, parent_id: int | None = None) -> list[int]:
    return [row_id for row_id, _order in _active_rows(conn, table, parent_id)]


def _op(table: str, verb: str) -> str:
    return f"{_PREFIX[table]}_{verb}"


def _update_named(
    session: WorkspaceSession, table: str, row_id: int, changes: Mapping[str, object], allowed: Collection[str]
) -> bool:
    """Rename / recolor one row (archived rows may be edited, e.g. to resolve a name clash before restoring)."""
    session.require_writable()
    _check_keys(changes, allowed)
    conn = session.conn
    with _db_guard(table), tx(conn):
        row = store.require(conn, table, row_id)
        values: dict[str, object] = {}
        if "name" in changes:
            name = clean_name(changes["name"])
            values.update(name=name, name_norm=name_key(name))
            if row["archived_at"] is None:
                parent = row["parent_id"] if table == "subject" else None
                _ensure_unique(conn, table, name, exclude_id=row_id, parent_id=parent)
        if "color" in changes:
            values["color"] = _clean_color(changes["color"])
        return bool(store.update(session, table, row_id, values, kind=table, operation=_op(table, "updated")))


def _flip_archive(
    session: WorkspaceSession, table: str, row: sqlite3.Row, archived: bool, extra: Mapping[str, object] | None = None
) -> bool:
    """Archive/restore one row; False when it is already in the requested state."""
    if archived == (row["archived_at"] is not None):
        return False
    changes: dict[str, object] = {"archived_at": store.now() if archived else None}
    changes.update(extra or {})
    verb = "archived" if archived else "restored"
    store.update(session, table, row["id"], changes, kind=table, operation=_op(table, verb))
    return True


def _apply_order(session: WorkspaceSession, table: str, ordered_ids: Sequence[int]) -> None:
    """Number the rows 1..n in the given order; only rows whose number changes are written (and audited)."""
    column = _ORDER_COLUMN[table]
    for position, row_id in enumerate(ordered_ids, start=1):
        store.update(
            session, table, row_id, {column: position}, kind=table, operation=_op(table, "moved")
        )


def _restore_row(
    session: WorkspaceSession,
    table: str,
    row: sqlite3.Row,
    extra: Mapping[str, object] | None = None,
    parent_id: int | None = None,
) -> None:
    """Restore an archived row of an ordered table (not priorities) to its remembered place.

    The row keeps its ``sort_order``. Only when a live row carries the same number is the list renumbered, with
    the restored row first among the tied ones (it was ahead of them when it was archived).
    """
    if row["archived_at"] is None:
        return
    active = _active_rows(session.conn, table, parent_id)
    remembered = int(row["sort_order"])
    _flip_archive(session, table, row, False, extra)
    if any(order == remembered for _id, order in active):
        ids = [row_id for row_id, _order in active]
        ids.insert(sum(order < remembered for _id, order in active), int(row["id"]))
        _apply_order(session, table, ids)


def _shifted(order: Sequence[int], item: int, direction: str, members: Collection[int] | None = None) -> list[int] | None:
    """*order* with *item* exchanged with its neighbour among *members* (default: everyone); None at the edge."""
    if direction not in (UP, DOWN):
        raise ValidationError("invalid_value", field="direction")
    pool = [i for i in order if members is None or i in members]
    index = pool.index(item)
    other_index = index - 1 if direction == UP else index + 1
    if other_index < 0 or other_index >= len(pool):
        return None
    result = list(order)
    a, b = result.index(item), result.index(pool[other_index])
    result[a], result[b] = result[b], result[a]
    return result


def _move(session: WorkspaceSession, table: str, row_id: int, direction: str) -> bool:
    """Move one active row up/down among its peers (siblings / same-state labels). False at the boundary."""
    session.require_writable()
    if direction not in (UP, DOWN):
        raise ValidationError("invalid_value", field="direction")
    conn = session.conn
    with tx(conn):
        row = store.require(conn, table, row_id)
        if row["archived_at"] is not None:
            raise ValidationError("archived_item", entity=table, id=row_id)
        parent = row["parent_id"] if table == "subject" else None
        members = None
        if table == "status_label":
            members = {r[0] for r in conn.execute(
                "SELECT id FROM status_label WHERE semantic = ? AND archived_at IS NULL", (row["semantic"],)
            )}
        new_order = _shifted(_active_ids(conn, table, parent), row_id, direction, members)
        if new_order is None:
            return False
        _apply_order(session, table, new_order)
    return True


def _id_list(value: object, field: str) -> list[int]:
    """*value* as a list of ids; anything but a list/tuple of real integers is ``invalid_value``.

    Strings (``"12"`` is not ids 1 and 2), sets and mappings (no order), floats, booleans and None are refused.
    """
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValidationError("invalid_value", field=field)
    if not all(isinstance(i, int) and not isinstance(i, bool) for i in value):
        raise ValidationError("invalid_value", field=field)
    return list(value)


def _reorder(
    session: WorkspaceSession, table: str, ordered_ids: Sequence[int], parent_id: int | None = None
) -> None:
    """Set the full order of the active rows; *ordered_ids* must be exactly those rows."""
    session.require_writable()
    wanted = _id_list(ordered_ids, "order")
    if parent_id is not None and (isinstance(parent_id, bool) or not isinstance(parent_id, int)):
        raise ValidationError("invalid_value", field="parent_id")
    conn = session.conn
    with tx(conn):
        if table == "subject" and parent_id is not None:
            store.require(conn, "subject", parent_id)
        if len(wanted) != len(set(wanted)) or set(wanted) != set(_active_ids(conn, table, parent_id)):
            raise ValidationError("invalid_value", field="order")
        _apply_order(session, table, wanted)


def _list(conn: sqlite3.Connection, table: str, include_archived: bool) -> list[sqlite3.Row]:
    return conn.execute(_LIST_SQL[table], (int(include_archived),)).fetchall()


# ------------------------------------------------------------------------------------------------ references


def ensure_active(conn: sqlite3.Connection, table: str, row_id: int) -> sqlite3.Row:
    """The row for a NEW assignment: ``entity_not_found`` when missing, ``archived_ref`` when archived.

    Works for any table with an ``archived_at`` column (classification tables, ``person``, ``work_type``...).
    """
    if "archived_at" not in store.columns(conn, table):
        raise ValueError(f"table {table!r} has no archive state")
    row = store.require(conn, table, row_id)
    if row["archived_at"] is not None:
        raise ValidationError("archived_ref", entity=table, id=row_id)
    return row


def check_assignment(conn: sqlite3.Connection, table: str, new_id: int | None, current_id: int | None = None) -> None:
    """Validate a classification value being set on a record.

    ``None`` clears it and is always fine; keeping the value the record already has is fine even when it has been
    archived since (existing records never break); any other value must be an existing, non-archived row.
    """
    if new_id is None or new_id == current_id:
        return
    ensure_active(conn, table, new_id)


def usage_counts(conn: sqlite3.Connection, table: str, row_id: int) -> dict[str, int]:
    """How many records reference a classification row, e.g. ``{"projects": 2, "tasks": 14}`` (read only)."""
    if table not in _USAGE_SQL:
        raise ValueError(f"not a classification table: {table!r}")
    store.require(conn, table, row_id)
    row = conn.execute(_USAGE_SQL[table], {"id": row_id}).fetchone()
    return {key: int(row[key]) for key in row.keys()}


# ------------------------------------------------------------------------------------------------ categories


def create_category(session: WorkspaceSession, name: str, *, color: str | None = None) -> int:
    """Add a category at the end of the list. Returns its id."""
    session.require_writable()
    conn = session.conn
    clean = clean_name(name)
    values = {"name": clean, "name_norm": name_key(clean), "color": _clean_color(color)}
    with _db_guard("category"), tx(conn):
        _ensure_unique(conn, "category", clean)
        values["sort_order"] = _next_order(conn, "category")
        return store.insert(session, "category", values, kind="category", operation="category_created")


def update_category(session: WorkspaceSession, category_id: int, changes: Mapping[str, object]) -> bool:
    """Rename and/or recolor (``changes`` keys: ``name``, ``color``). True when something changed."""
    return _update_named(session, "category", category_id, changes, {"name", "color"})


def move_category(session: WorkspaceSession, category_id: int, direction: str) -> bool:
    """Move one step ``UP``/``DOWN`` among the active categories. False at the boundary."""
    return _move(session, "category", category_id, direction)


def reorder_categories(session: WorkspaceSession, ordered_ids: Sequence[int]) -> None:
    """Set the order of ALL active categories (``invalid_value`` unless exactly that set)."""
    _reorder(session, "category", ordered_ids)


def archive_category(session: WorkspaceSession, category_id: int) -> None:
    """Retire a category. Records keep it; new assignments are refused. Idempotent."""
    session.require_writable()
    with tx(session.conn):
        _flip_archive(session, "category", store.require(session.conn, "category", category_id), True)


def restore_category(session: WorkspaceSession, category_id: int) -> None:
    """Bring an archived category back to its place (``duplicate_name`` when its name is now taken). Idempotent."""
    session.require_writable()
    conn = session.conn
    with _db_guard("category"), tx(conn):
        row = store.require(conn, "category", category_id)
        if row["archived_at"] is not None:
            _ensure_unique(conn, "category", row["name"], exclude_id=category_id)
        _restore_row(session, "category", row)


def list_categories(conn: sqlite3.Connection, include_archived: bool = False) -> list[sqlite3.Row]:
    return _list(conn, "category", include_archived)


def get_category(conn: sqlite3.Connection, category_id: int) -> sqlite3.Row | None:
    return store.get(conn, "category", category_id)


# ------------------------------------------------------------------------------------------------ tags


def create_tag(session: WorkspaceSession, name: str, *, color: str | None = None) -> int:
    session.require_writable()
    conn = session.conn
    clean = clean_name(name)
    values = {"name": clean, "name_norm": name_key(clean), "color": _clean_color(color)}
    with _db_guard("tag"), tx(conn):
        _ensure_unique(conn, "tag", clean)
        return store.insert(session, "tag", values, kind="tag", operation="tag_created")


def update_tag(session: WorkspaceSession, tag_id: int, changes: Mapping[str, object]) -> bool:
    """Rename and/or recolor (``changes`` keys: ``name``, ``color``). True when something changed."""
    return _update_named(session, "tag", tag_id, changes, {"name", "color"})


def archive_tag(session: WorkspaceSession, tag_id: int) -> None:
    session.require_writable()
    with tx(session.conn):
        _flip_archive(session, "tag", store.require(session.conn, "tag", tag_id), True)


def restore_tag(session: WorkspaceSession, tag_id: int) -> None:
    session.require_writable()
    conn = session.conn
    with _db_guard("tag"), tx(conn):
        row = store.require(conn, "tag", tag_id)
        if row["archived_at"] is not None:
            _ensure_unique(conn, "tag", row["name"], exclude_id=tag_id)
        _flip_archive(session, "tag", row, False)


def list_tags(conn: sqlite3.Connection, include_archived: bool = False) -> list[sqlite3.Row]:
    return _list(conn, "tag", include_archived)


def get_tag(conn: sqlite3.Connection, tag_id: int) -> sqlite3.Row | None:
    return store.get(conn, "tag", tag_id)


# ------------------------------------------------------------------------------------------------ subjects


@dataclass(frozen=True)
class SubjectNode:
    """One subject in the tree. ``depth`` 1 = root level; ``path`` = names from the root to this subject."""

    id: int
    uid: str
    parent_id: int | None
    name: str
    sort_order: int
    archived: bool
    depth: int
    path: tuple[str, ...]
    children: tuple[SubjectNode, ...] = ()


def subject_path(conn: sqlite3.Connection, subject_id: int) -> tuple[str, ...]:
    """Names from the root subject down to *subject_id* (archived ancestors included, so old records render)."""
    names = tuple(r[0] for r in conn.execute(_ANCESTORS_SQL, (subject_id,)))
    if not names:
        raise ValidationError("entity_not_found", entity="subject", id=subject_id)
    return names


def subject_path_text(conn: sqlite3.Connection, subject_id: int) -> str:
    """``subject_path`` joined with ``PATH_SEPARATOR`` for display."""
    return PATH_SEPARATOR.join(subject_path(conn, subject_id))


def subject_depth(conn: sqlite3.Connection, subject_id: int) -> int:
    """1 for a root subject, 2 for its child, ..."""
    return len(subject_path(conn, subject_id))


def subject_tree(conn: sqlite3.Connection, include_archived: bool = False) -> list[SubjectNode]:
    """The whole subject forest: root nodes, each with its children (``sort_order``, ``name_norm``, id).

    Without ``include_archived`` an archived subject hides its whole subtree.
    """
    rows = conn.execute(
        "SELECT * FROM subject WHERE (? OR archived_at IS NULL) ORDER BY sort_order, name_norm, id",
        (int(include_archived),),
    ).fetchall()
    by_parent: dict[int | None, list[sqlite3.Row]] = {}
    for row in rows:
        by_parent.setdefault(row["parent_id"], []).append(row)

    def build(row: sqlite3.Row, path: tuple[str, ...]) -> SubjectNode:
        here = (*path, row["name"])
        kids = tuple(build(child, here) for child in by_parent.get(row["id"], ()))
        return SubjectNode(
            id=row["id"], uid=row["uid"], parent_id=row["parent_id"], name=row["name"],
            sort_order=row["sort_order"], archived=row["archived_at"] is not None, depth=len(here),
            path=here, children=kids,
        )

    return [build(root, ()) for root in by_parent.get(None, ())]


def list_subjects(conn: sqlite3.Connection, include_archived: bool = False) -> list[SubjectNode]:
    """Every subject in tree (depth-first) order, for indented lists and combo boxes."""
    flat: list[SubjectNode] = []

    def walk(nodes: Sequence[SubjectNode]) -> None:
        for node in nodes:
            flat.append(node)
            walk(node.children)

    walk(subject_tree(conn, include_archived))
    return flat


def get_subject(conn: sqlite3.Connection, subject_id: int) -> sqlite3.Row | None:
    return store.get(conn, "subject", subject_id)


def _subtree(conn: sqlite3.Connection, subject_id: int) -> list[tuple[int, int]]:
    """``(id, level)`` of the subject (level 1) and all its descendants, archived ones included."""
    return [(int(r[0]), int(r[1])) for r in conn.execute(_SUBTREE_SQL, (subject_id,))]


def create_subject(session: WorkspaceSession, name: str, *, parent_id: int | None = None) -> int:
    """Add a subject under *parent_id* (None = root) after its siblings. Returns its id."""
    session.require_writable()
    conn = session.conn
    clean = clean_name(name)
    values: dict[str, object] = {"name": clean, "name_norm": name_key(clean), "parent_id": parent_id}
    with _db_guard("subject"), tx(conn):
        if parent_id is not None:
            ensure_active(conn, "subject", parent_id)
            if subject_depth(conn, parent_id) + 1 > MAX_SUBJECT_DEPTH:
                raise ValidationError("subject_too_deep", limit=MAX_SUBJECT_DEPTH)
        _ensure_unique(conn, "subject", clean, parent_id=parent_id)
        values["sort_order"] = _next_order(conn, "subject", parent_id)
        return store.insert(session, "subject", values, kind="subject", operation="subject_created")


def update_subject(session: WorkspaceSession, subject_id: int, changes: Mapping[str, object]) -> bool:
    """Rename (``changes`` key: ``name``); unique among live siblings. True when something changed."""
    return _update_named(session, "subject", subject_id, changes, {"name"})


def reparent_subject(session: WorkspaceSession, subject_id: int, new_parent_id: int | None) -> bool:
    """Move a subject (with its subtree) under another subject, or to the root with None; last among its new siblings.

    Refuses: unknown/archived target (``entity_not_found`` / ``archived_ref``), the subject itself or one of its
    descendants as target (``cycle``), a result deeper than ``MAX_SUBJECT_DEPTH`` (``subject_too_deep``), a live
    sibling with the same name (``duplicate_name``). False when the parent does not change.
    """
    session.require_writable()
    conn = session.conn
    with _db_guard("subject"), tx(conn):
        row = store.require(conn, "subject", subject_id)
        if row["parent_id"] == new_parent_id:
            return False
        base = 0
        if new_parent_id is not None:
            ensure_active(conn, "subject", new_parent_id)
            if conn.execute(_IN_CHAIN_SQL, (new_parent_id, subject_id)).fetchone():
                raise ValidationError("cycle", entity="subject", id=subject_id)
            base = subject_depth(conn, new_parent_id)
        height = max(level for _, level in _subtree(conn, subject_id))
        if base + height > MAX_SUBJECT_DEPTH:
            raise ValidationError("subject_too_deep", limit=MAX_SUBJECT_DEPTH)
        if row["archived_at"] is None:
            _ensure_unique(conn, "subject", row["name"], exclude_id=subject_id, parent_id=new_parent_id)
        store.update(
            session, "subject", subject_id,
            {"parent_id": new_parent_id, "sort_order": _next_order(conn, "subject", new_parent_id)},
            kind="subject", operation="subject_reparented",
        )
    return True


def move_subject(session: WorkspaceSession, subject_id: int, direction: str) -> bool:
    """Move one step ``UP``/``DOWN`` among the active siblings. False at the boundary."""
    return _move(session, "subject", subject_id, direction)


def reorder_subjects(session: WorkspaceSession, parent_id: int | None, ordered_ids: Sequence[int]) -> None:
    """Set the order of ALL active children of *parent_id* (None = roots)."""
    _reorder(session, "subject", ordered_ids, parent_id)


def archive_subject(session: WorkspaceSession, subject_id: int) -> None:
    """Archive a subject and its whole active subtree (one transaction, one audit row each). Idempotent."""
    session.require_writable()
    conn = session.conn
    with tx(conn):
        row = store.require(conn, "subject", subject_id)
        for descendant_id, _level in _subtree(conn, subject_id):
            current = row if descendant_id == subject_id else store.require(conn, "subject", descendant_id)
            _flip_archive(session, "subject", current, True)


def restore_subject(session: WorkspaceSession, subject_id: int) -> None:
    """Restore ONE subject (its archived children stay archived), at its place among its siblings.

    Needs a live parent (``archived_ref``) and a free name among live siblings (``duplicate_name``).
    """
    session.require_writable()
    conn = session.conn
    with _db_guard("subject"), tx(conn):
        row = store.require(conn, "subject", subject_id)
        if row["archived_at"] is None:
            return
        if row["parent_id"] is not None:
            ensure_active(conn, "subject", row["parent_id"])
        _ensure_unique(conn, "subject", row["name"], exclude_id=subject_id, parent_id=row["parent_id"])
        _restore_row(session, "subject", row, parent_id=row["parent_id"])


# ------------------------------------------------------------------------------------------------ priorities


def create_priority(
    session: WorkspaceSession, name: str, *, color: str | None = None, rank: int | None = None
) -> int:
    """Add a priority level at *rank* (1 = most urgent; default: after the last). Others shift down. Returns its id."""
    session.require_writable()
    conn = session.conn
    clean = clean_name(name)
    color_value = _clean_color(color)
    with _db_guard("priority_level"), tx(conn):
        active = _active_ids(conn, "priority_level")
        position = len(active) + 1 if rank is None else rank
        if isinstance(position, bool) or not isinstance(position, int) or not 1 <= position <= len(active) + 1:
            raise ValidationError("invalid_value", field="rank")
        _ensure_unique(conn, "priority_level", clean)
        new_id = store.insert(
            session, "priority_level",
            {"name": clean, "name_norm": name_key(clean), "color": color_value, "rank": position},
            kind="priority_level", operation="priority_created",
        )
        active.insert(position - 1, new_id)
        _apply_order(session, "priority_level", active)
        return new_id


def update_priority(session: WorkspaceSession, priority_id: int, changes: Mapping[str, object]) -> bool:
    """Rename and/or recolor (``changes`` keys: ``name``, ``color``). True when something changed."""
    return _update_named(session, "priority_level", priority_id, changes, {"name", "color"})


def move_priority(session: WorkspaceSession, priority_id: int, direction: str) -> bool:
    """``UP`` = more urgent (rank - 1), ``DOWN`` = less urgent. False at the boundary."""
    return _move(session, "priority_level", priority_id, direction)


def reorder_priorities(session: WorkspaceSession, ordered_ids: Sequence[int]) -> None:
    """Set the order (most urgent first) of ALL active priorities; ranks become 1..n."""
    _reorder(session, "priority_level", ordered_ids)


def archive_priority(session: WorkspaceSession, priority_id: int) -> None:
    """Archive a priority; the remaining active ranks close the gap (still 1..n). Idempotent."""
    session.require_writable()
    conn = session.conn
    with tx(conn):
        row = store.require(conn, "priority_level", priority_id)
        if _flip_archive(session, "priority_level", row, True):
            _apply_order(session, "priority_level", _active_ids(conn, "priority_level"))


def restore_priority(session: WorkspaceSession, priority_id: int) -> None:
    """Restore a priority at the rank it had when archived (clamped to the end); later ranks shift down."""
    session.require_writable()
    conn = session.conn
    with _db_guard("priority_level"), tx(conn):
        row = store.require(conn, "priority_level", priority_id)
        if row["archived_at"] is None:
            return
        _ensure_unique(conn, "priority_level", row["name"], exclude_id=priority_id)
        active = _active_ids(conn, "priority_level")
        position = min(max(int(row["rank"]), 1), len(active) + 1)
        _flip_archive(session, "priority_level", row, False, {"rank": position})
        active.insert(position - 1, priority_id)
        _apply_order(session, "priority_level", active)


def list_priorities(conn: sqlite3.Connection, include_archived: bool = False) -> list[sqlite3.Row]:
    """Most urgent first (rank 1); archived last."""
    return _list(conn, "priority_level", include_archived)


def get_priority(conn: sqlite3.Connection, priority_id: int) -> sqlite3.Row | None:
    return store.get(conn, "priority_level", priority_id)


# ------------------------------------------------------------------------------------------------ status labels


def _state_label(semantic: str) -> str:
    return t(f"classification.state.{semantic}")


def _check_semantic(semantic: object) -> str:
    if semantic not in STATES:
        raise ValidationError("invalid_value", field="semantic")
    return str(semantic)


def default_status_label(conn: sqlite3.Connection, semantic: str) -> sqlite3.Row | None:
    """The active default label of an execution state (None only when the state has no active label at all)."""
    return conn.execute(
        "SELECT * FROM status_label WHERE semantic = ? AND is_default = 1 AND archived_at IS NULL", (semantic,)
    ).fetchone()


def _set_default(session: WorkspaceSession, label_id: int, semantic: str) -> None:
    """Make *label_id* the default of *semantic*: demote the current default first (partial unique index)."""
    current = default_status_label(session.conn, semantic)
    if current is not None:
        if current["id"] == label_id:
            return
        store.update(
            session, "status_label", current["id"], {"is_default": 0},
            kind="status_label", operation="status_label_default_changed",
        )
    store.update(
        session, "status_label", label_id, {"is_default": 1},
        kind="status_label", operation="status_label_default_changed",
    )


def create_status_label(
    session: WorkspaceSession, name: str, semantic: str, *, color: str | None = None, is_default: bool = False
) -> int:
    """Add a label for execution state *semantic*. It becomes the state's default when asked to, or when the state
    has no active label yet. Returns its id."""
    session.require_writable()
    conn = session.conn
    clean = clean_name(name)
    state = _check_semantic(semantic)
    color_value = _clean_color(color)
    with _db_guard("status_label"), tx(conn):
        _ensure_unique(conn, "status_label", clean)
        current = default_status_label(conn, state)
        make_default = bool(is_default) or current is None
        if make_default and current is not None:
            store.update(
                session, "status_label", current["id"], {"is_default": 0},
                kind="status_label", operation="status_label_default_changed",
            )
        return store.insert(
            session, "status_label",
            {
                "name": clean, "name_norm": name_key(clean), "semantic": state, "color": color_value,
                "sort_order": _next_order(conn, "status_label"), "is_default": int(make_default),
            },
            kind="status_label", operation="status_label_created",
        )


def update_status_label(session: WorkspaceSession, label_id: int, changes: Mapping[str, object]) -> bool:
    """Rename and/or recolor (``changes`` keys: ``name``, ``color``). The execution state a label maps to never
    changes (``semantic_locked``): records already carry it; create a new label instead."""
    session.require_writable()
    if "semantic" in changes:
        raise ValidationError("semantic_locked", field="semantic")
    return _update_named(session, "status_label", label_id, changes, {"name", "color"})


def set_default_status_label(session: WorkspaceSession, label_id: int) -> bool:
    """Make an active label the default of its state (the previous default is demoted). False if it already is."""
    session.require_writable()
    conn = session.conn
    with _db_guard("status_label"), tx(conn):
        row = ensure_active(conn, "status_label", label_id)
        if row["is_default"]:
            return False
        _set_default(session, label_id, row["semantic"])
    return True


def move_status_label(session: WorkspaceSession, label_id: int, direction: str) -> bool:
    """Move one step ``UP``/``DOWN`` among the active labels of the SAME state. False at the boundary."""
    return _move(session, "status_label", label_id, direction)


def reorder_status_labels(session: WorkspaceSession, ordered_ids: Sequence[int]) -> None:
    """Set the order of ALL active labels (``invalid_value`` unless exactly that set)."""
    _reorder(session, "status_label", ordered_ids)


def archive_status_label(session: WorkspaceSession, label_id: int) -> None:
    """Archive a label. If it was its state's default the next active label of that state is promoted; archiving
    the only active label of a state is refused (``state_needs_label``). Idempotent."""
    session.require_writable()
    conn = session.conn
    with _db_guard("status_label"), tx(conn):
        row = store.require(conn, "status_label", label_id)
        if row["archived_at"] is not None:
            return
        others = conn.execute(
            "SELECT id, is_default FROM status_label WHERE semantic = ? AND archived_at IS NULL AND id <> ?"
            " ORDER BY sort_order, name_norm, id",
            (row["semantic"], label_id),
        ).fetchall()
        if not others:
            raise ValidationError(
                "state_needs_label", state=row["semantic"], state_label=_state_label(row["semantic"])
            )
        _flip_archive(session, "status_label", row, True, {"is_default": 0})
        if not any(o["is_default"] for o in others):
            _set_default(session, others[0]["id"], row["semantic"])


def restore_status_label(session: WorkspaceSession, label_id: int) -> None:
    """Restore a label to its place (``duplicate_name`` if its name is taken). It becomes the default only if its
    state has none."""
    session.require_writable()
    conn = session.conn
    with _db_guard("status_label"), tx(conn):
        row = store.require(conn, "status_label", label_id)
        if row["archived_at"] is None:
            return
        _ensure_unique(conn, "status_label", row["name"], exclude_id=label_id)
        has_default = default_status_label(conn, row["semantic"]) is not None
        _restore_row(session, "status_label", row, {"is_default": 0 if has_default else 1})


def list_status_labels(
    conn: sqlite3.Connection, include_archived: bool = False, semantic: str | None = None
) -> list[sqlite3.Row]:
    """All labels (or those of one execution state), ordered; archived last."""
    if semantic is None:
        return _list(conn, "status_label", include_archived)
    return conn.execute(_LIST_STATUS_LABELS_OF_STATE_SQL, (semantic, int(include_archived))).fetchall()


def get_status_label(conn: sqlite3.Connection, label_id: int) -> sqlite3.Row | None:
    return store.get(conn, "status_label", label_id)
