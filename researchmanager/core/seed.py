"""Default configuration for a new workspace: Hebrew classification, status labels and the two built-in templates.

Configuration only, never records: no project, task, person, finding, approval or comment is ever created here.
What a new workspace starts with (the Hebrew names are DATA in ``core/seed_data.py`` and
``resources/templates/*.yaml``; the user may change every one of them):

* 13 categories, 4 priorities, 7 status labels (one default per execution state);
* the work type "ניהול ניסויים" (typed fields, an outcome field apart from the execution state) linked to the
  published workflow "ניהול ניסויים" (8 stages, ``experiments.yaml``);
* the work type "מחזור חיי פרויקט" linked to the published seven-stage lifecycle (``lifecycle7.yaml``).

How it writes
* Through the REAL services (``classification``, ``worktypes``, ``workflow_io`` + ``workflow_defs``), so the seeded
  rows obey exactly the rules a user's rows do. The workflows go through ``workflow_io.import_definition`` (the
  path of a user import: same validation, then ``publish_draft``), read with ``yaml.safe_load`` only
  (``workflow_io.load_yaml``). The services want a session; at creation/migration time only a connection exists, so
  ``SeedSession`` offers the four things they use (``conn``, ``read_only``, ``require_writable``, ``record``).
* The seed is ONE audit row (``defaults_seeded``: ``seed_version`` old -> new, None when the workspace was never
  seeded), not one per seeded row: a brand-new workspace's "recent activity" is not buried under hundreds of system
  entries. ``restore_builtin_templates`` runs with the user's own session, so what it adds is audited like any
  user action, including the one change the seed makes itself: the stamp that turns the row the service created
  into the built-in ``(kind, key)`` (operation ``builtin_marked``: ``uid`` and, where the table has it,
  ``is_builtin``), so replaying the audit trail gives the row as it is.
* Atomic: everything runs in the caller's transaction (``create_workspace`` / the migration finalizer), or in its
  own when there is none; a failure leaves nothing behind and ``create_workspace`` then leaves no database.

Identity of a built-in row (THE matching rule of "restore defaults")
* Every built-in row has a *template key* (``seed_data``: ``research_dev``, ``urgent``, ``completed``,
  ``experiments``, ``lifecycle7``...). The schema has no key column and no migration may change, so the key is
  stored in the row's ``uid``: ``builtin_uid(kind, key)`` = ``uuid5(namespace, "<kind>:<key>")`` as 32 hex digits
  (the usual uid shape). Two workspaces therefore agree on what "the built-in category research-and-development"
  is, and a row's key survives a rename, a recolour, an edit or an archive.
* ``kind`` is ``category`` | ``priority`` | ``status`` | ``work_type`` | ``workflow``. Work types and workflow
  definitions are also flagged ``is_builtin = 1`` (the "shipped example, still editable" flag of the schema).
* ``restore_builtin_templates`` adds a built-in item if, and only if, NO row (live or archived) has its uid. A row
  that exists - whatever the user did to it - is left exactly as it is. A missing item whose name is held by a live
  row of the user is not added (``name_taken``); a workflow whose work type is missing or lacks its fields is not
  added (``dependency_missing``). Both are reported, never forced. Matching is NEVER by Hebrew name.
* Restoring is per item: fields of an existing work type, stages of an existing workflow and so on are the user's
  now (the builder has its own version history); only whole missing built-ins come back.
* A built-in workflow depends on the BUILT-IN work type (found by its key, live, with its fields) and on nothing
  else: the template's required fields are checked after the import, and one that belongs to another type (the
  user's, which merely carries the shipped name) refuses the item as ``dependency_missing``.

Where a restored item goes (the user's list order is theirs)
* Categories, priorities and status labels come back at their place in the shipped order: right after the nearest
  preceding built-in that is live, else right before the nearest following one, else at the end. Priorities keep
  their meaning (rank 1 is the most urgent); nothing anchors a built-in -> the user's own rows are never pushed aside.

Names the user already holds
* A name a live row holds (compared the way a person reads it: niqqud, final letters, invisible characters such as
  the right-to-left mark of pasted Hebrew) is never added a second time: the item is reported as ``name_taken``.
  Work types are held to this stricter reading than ``worktypes`` applies itself.
* One exception, for a status label: every execution state must keep a usable label. When the shipped name of a
  state's label is held by a label of ANOTHER state and the state has no live label at all, the built-in label is
  created under a name that tells it apart ("הושלם (מצב ביצוע)"). A state that has a label of the user's is left alone.

Idempotence: ``apply_defaults`` is guarded by the ``seed.version`` workspace setting (calling it again changes
nothing, and a built-in the user deleted is not resurrected by a later migration), and its item-by-item rule means
that even without the guard a second run finds every row by uid and writes nothing.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from researchmanager import app_paths
from researchmanager.core import classification, seed_data, store, workflow_io, worktypes
from researchmanager.core import workflow_defs as wd
from researchmanager.core.audit import audit
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import RMError, ValidationError
from researchmanager.i18n import t

__all__ = [
    "SEED_VERSION",
    "SETTING_KEY",
    "TEMPLATE_STEMS",
    "KINDS",
    "SeedSession",
    "SeedItem",
    "RestoreReport",
    "apply_defaults",
    "restore_builtin_templates",
    "stored_seed_version",
    "builtin_uid",
    "builtin_row",
    "template_path",
    "load_template",
]

SEED_VERSION = 1
SETTING_KEY = "seed.version"
TEMPLATE_STEMS = tuple(spec.template for spec in seed_data.WORK_TYPES)

# A fixed namespace: the uids derived from it are the same in every workspace (an identity, not a secret).
_NAMESPACE = uuid.UUID("8c1d3a52-6f0e-4b7a-9d2c-4e5f6a7b8c90")

_SELECT_BY_UID = {
    "category": "SELECT * FROM category WHERE uid = ?",
    "priority": "SELECT * FROM priority_level WHERE uid = ?",
    "status": "SELECT * FROM status_label WHERE uid = ?",
    "work_type": "SELECT * FROM work_type WHERE uid = ?",
    "workflow": "SELECT * FROM workflow_definition WHERE uid = ?",
}
KINDS = tuple(_SELECT_BY_UID)
# The table behind each kind (fixed here, never input). A built-in row is stamped with its identity (and, for the
# kinds that have the flag, ``is_builtin``) right after the service created it: the services generate a random uid
# and know no ``is_builtin``. The stamp goes through ``store.update``, so with a real session it is audited too.
_TABLE = {
    "category": "category",
    "priority": "priority_level",
    "status": "status_label",
    "work_type": "work_type",
    "workflow": "workflow_definition",
}
_FLAGGED = frozenset({"work_type", "workflow"})
OP_MARKED = "builtin_marked"

# ---------------------------------------------------------------------------------------------- identity


def builtin_uid(kind: str, key: str) -> str:
    """The uid of the built-in row ``(kind, key)``: deterministic, 32 hex digits. Raises ``KeyError`` for a kind
    that does not exist."""
    if kind not in _SELECT_BY_UID:
        raise KeyError(kind)
    return uuid.uuid5(_NAMESPACE, f"{kind}:{key}").hex


def builtin_row(conn: sqlite3.Connection, kind: str, key: str) -> sqlite3.Row | None:
    """The row (live or archived, renamed or not) that is the built-in ``(kind, key)``, else None."""
    return conn.execute(_SELECT_BY_UID[kind], (builtin_uid(kind, key),)).fetchone()


# ---------------------------------------------------------------------------------------------- session


class SeedSession:
    """The part of ``WorkspaceSession`` the services use, for code that holds only a connection.

    ``conn``, ``read_only`` (always False), ``actor``, ``require_writable()`` and ``record()``. ``record`` only
    counts: the seed writes one audit row of its own (see the module docstring). Never closes the connection.
    """

    read_only = False

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.actor = t("seed.actor")
        self.operations = 0

    def require_writable(self) -> None:
        return None

    def record(
        self,
        entity_kind: str,
        entity_id: int | None,
        operation: str,
        changes: dict[str, tuple[object, object]] | None = None,
        reason: str | None = None,
    ) -> None:
        self.operations += 1


# ---------------------------------------------------------------------------------------------- report


@dataclass(frozen=True)
class SeedItem:
    """One built-in item. ``reason`` is None for an item that was added, else why it was not (``name_taken``,
    ``dependency_missing``). ``name`` is the Hebrew name as shipped (a workflow shares its work type's name)."""

    kind: str
    key: str
    name: str
    reason: str | None = None


@dataclass(frozen=True)
class RestoreReport:
    """What ``restore_builtin_templates`` did."""

    added: tuple[SeedItem, ...] = ()
    skipped: tuple[SeedItem, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.added)

    def lines(self) -> list[str]:
        """Hebrew lines for a message box (one per added/skipped item)."""
        if not self.added and not self.skipped:
            return [t("seed.restore.nothing")]
        lines = [t("seed.restore.added", kind=t(f"seed.kind.{i.kind}"), name=i.name) for i in self.added]
        lines += [
            t("seed.restore.skipped", reason=t(f"seed.skip.{i.reason}"), kind=t(f"seed.kind.{i.kind}"), name=i.name)
            for i in self.skipped
        ]
        return lines


def _report(items: list[SeedItem]) -> RestoreReport:
    return RestoreReport(
        added=tuple(i for i in items if i.reason is None), skipped=tuple(i for i in items if i.reason is not None)
    )


# ---------------------------------------------------------------------------------------------- templates


def template_path(stem: str) -> Path:
    """Where a bundled template lives (``resources/templates/<stem>.yaml``; in the EXE inside the bundle)."""
    return app_paths.templates_dir() / f"{stem}.yaml"


def load_template(stem: str) -> dict[str, object]:
    """The plain data of a bundled template, read with ``yaml.safe_load`` only (``workflow_io.read_template_file``:
    size, depth, tag, anchor and alias checks first). A missing or damaged file is a broken installation:
    ``RMError("seed_template")``. Parsing takes about 20 ms, so nothing is cached."""
    path = template_path(stem)
    try:
        return workflow_io.read_template_file(path)
    except (OSError, RMError) as exc:
        raise RMError("seed_template", detail=f"{path.name}: {exc}", name_ltr=path.name) from exc


# ---------------------------------------------------------------------------------------------- ensure


class _Skipped(Exception):
    """An item that cannot be added (``reason`` as in ``SeedItem``); the savepoint around it is rolled back."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _stamp(session: SeedSession, kind: str, key: str, row_id: int) -> None:
    """Give the row the service just created its identity (and the built-in flag), as one audited change.

    With a real session (``restore_builtin_templates``) the audit trail therefore agrees with the row: it says
    when the row became the built-in ``(kind, key)``. With a ``SeedSession`` nothing is written per row (the seed
    records one summary row), exactly as for every other row the seed creates.
    """
    values: dict[str, object] = {"uid": builtin_uid(kind, key)}
    if kind in _FLAGGED:
        values["is_builtin"] = 1
    table = _TABLE[kind]
    store.update(session, table, row_id, values, kind=table, operation=OP_MARKED, touch=False)


def _ensure(session: SeedSession, kind: str, key: str, name: str, create: Callable[[], int]) -> SeedItem | None:
    """Add the built-in ``(kind, key)`` unless a row with its uid exists. None = it exists (nothing is touched).

    ``create`` makes the row through a service and returns its id; the row is then stamped with its identity. The
    whole item is one savepoint, so a refusal (name held by a user's row, missing dependency) leaves nothing.
    """
    conn = session.conn
    if builtin_row(conn, kind, key) is not None:
        return None
    try:
        with tx(conn):
            row_id = create()
            _stamp(session, kind, key, row_id)
    except _Skipped as skip:
        return SeedItem(kind, key, name, skip.reason)
    except ValidationError as exc:
        if exc.code != "duplicate_name":
            raise
        return SeedItem(kind, key, name, "name_taken")
    except sqlite3.IntegrityError as exc:  # a guard of the schema the services did not foresee: never a raw error
        raise ValidationError("invalid_value", entity=kind, detail=str(exc)) from exc
    return SeedItem(kind, key, name)


# --- classification: the place of a built-in in the user's list


def _slot(kind: str, key: str, template: Sequence[str], active: Sequence[sqlite3.Row]) -> int:
    """Index in ``active`` (the live rows, in list order) where the missing built-in ``key`` belongs.

    Right after the nearest PRECEDING built-in of the template that is live, else right before the nearest
    FOLLOWING one, else at the end: when nothing anchors it, the user's own rows are never pushed aside (a user's
    own "urgent" must not end up below the shipped "low"). ``template`` is the shipped key order.
    """
    where = {row["uid"]: index for index, row in enumerate(active)}
    at = template.index(key)
    for other in reversed(template[:at]):
        index = where.get(builtin_uid(kind, other))
        if index is not None:
            return index + 1
    for other in template[at + 1 :]:
        index = where.get(builtin_uid(kind, other))
        if index is not None:
            return index
    return len(active)


def _create_ordered(
    session: SeedSession,
    kind: str,
    key: str,
    template: Sequence[str],
    active: Sequence[sqlite3.Row],
    create: Callable[[], int],
    reorder: Callable[[SeedSession, Sequence[int]], None],
) -> int:
    """Create a row (the service appends it) and, if it belongs earlier in the list, move it to its slot."""
    slot = _slot(kind, key, template, active)
    new_id = create()
    if slot < len(active):
        order = [int(row["id"]) for row in active]
        order.insert(slot, new_id)
        reorder(session, order)
    return new_id


def _create_category(session: SeedSession, key: str, name: str, color: str) -> int:
    conn = session.conn
    return _create_ordered(
        session, "category", key, [k for k, _n, _c in seed_data.CATEGORIES], classification.list_categories(conn),
        partial(classification.create_category, session, name, color=color), classification.reorder_categories,
    )  # fmt: skip


def _create_priority(session: SeedSession, key: str, name: str, color: str) -> int:
    """Rank 1 is the most urgent: the new level is inserted at its slot, the levels below it move down."""
    template = [k for k, _n, _c in seed_data.PRIORITIES]
    slot = _slot("priority", key, template, classification.list_priorities(session.conn))
    return classification.create_priority(session, name, color=color, rank=slot + 1)


def _status_name_is_held(conn: sqlite3.Connection, name: str) -> bool:
    """A live status label already carries this name, as a person reads it."""
    row = conn.execute(
        "SELECT 1 FROM status_label WHERE name_norm = ? AND archived_at IS NULL", (classification.name_key(name),)
    ).fetchone()
    return row is not None


_FALLBACK_TRIES = 50


def _status_name(conn: sqlite3.Connection, semantic: str, name: str) -> str:
    """The name the built-in label of ``semantic`` is created with.

    The shipped name, unless a live label of ANOTHER state holds it and this state has no live label at all: every
    execution state must keep a usable label, so then the label gets a name that tells it apart
    ("הושלם (מצב ביצוע)", numbered if even that is taken). A state that already has a label of the user's keeps the
    shipped name, and a taken name is simply reported (``name_taken``).
    """
    if not _status_name_is_held(conn, name):
        return name
    if conn.execute("SELECT 1 FROM status_label WHERE semantic = ? AND archived_at IS NULL", (semantic,)).fetchone():
        return name
    for number in range(1, _FALLBACK_TRIES + 1):
        candidate = t("seed.status_fallback", name=name) if number == 1 else t("seed.status_fallback_n", name=name, n=number)
        if not _status_name_is_held(conn, candidate):
            return candidate
    return name


def _ensure_status(session: SeedSession, key: str, name: str, color: str) -> SeedItem | None:
    """A status label (``key`` is its execution state). Becomes the state's default only if the state has none."""
    conn = session.conn
    if builtin_row(conn, "status", key) is not None:
        return None
    chosen = _status_name(conn, key, name)
    template = [k for k, _n, _c in seed_data.STATUS_LABELS]
    create = partial(
        _create_ordered, session, "status", key, template, classification.list_status_labels(conn),
        partial(classification.create_status_label, session, chosen, key, color=color),
        classification.reorder_status_labels,
    )  # fmt: skip
    return _ensure(session, "status", key, chosen, create)


def _ensure_classification(session: SeedSession) -> list[SeedItem]:
    """Categories, priorities (rank = list order) and status labels, each at its place in the user's list."""
    items = [
        _ensure(session, "category", key, name, partial(_create_category, session, key, name, color))
        for key, name, color in seed_data.CATEGORIES
    ]
    items += [
        _ensure(session, "priority", key, name, partial(_create_priority, session, key, name, color))
        for key, name, color in seed_data.PRIORITIES
    ]
    items += [_ensure_status(session, key, name, color) for key, name, color in seed_data.STATUS_LABELS]
    return [i for i in items if i is not None]


# --- work types and workflows


def _create_field(session: SeedSession, work_type_id: int, spec: seed_data.FieldSeed) -> None:
    field_id = worktypes.create_field(
        session, work_type_id, spec.label, spec.data_type,
        key=spec.key, help_text=spec.help, unit=spec.unit, rules=spec.rules,
    )  # fmt: skip
    for choice in spec.choices:
        worktypes.add_choice(session, field_id, choice.label, key=choice.key, color=choice.color)


def _refuse_if_name_is_held(conn: sqlite3.Connection, name: str) -> None:
    """``_Skipped("name_taken")`` when a live work type already reads like ``name``.

    ``worktypes`` compares names with ``store.norm``, which keeps invisible characters (the right-to-left mark of
    pasted Hebrew); every other classification, and workflows, fold them (``name_key``). The seed holds itself to
    the stricter reading, so a type that LOOKS the same is never added a second time.
    """
    wanted = classification.name_key(name)
    for (existing,) in conn.execute("SELECT name FROM work_type WHERE archived_at IS NULL"):
        if classification.name_key(existing) == wanted:
            raise _Skipped("name_taken")


def _create_work_type(session: SeedSession, spec: seed_data.WorkTypeSeed) -> int:
    """The work type with its typed fields. Its default category is the built-in one, if it is there and live."""
    conn = session.conn
    _refuse_if_name_is_held(conn, spec.name)
    category = builtin_row(conn, "category", spec.category_key) if spec.category_key else None
    category_id = category["id"] if category is not None and category["archived_at"] is None else None
    type_id = worktypes.create_work_type(
        session, spec.name,
        description=spec.description, applies_task=spec.applies_task, applies_project=spec.applies_project,
        applies_subproject=spec.applies_subproject, color=spec.color, icon=spec.icon,
        default_category_id=category_id,
    )  # fmt: skip
    for field_spec in spec.fields:
        _create_field(session, type_id, field_spec)
    return type_id


def _retarget(data: dict[str, object], shipped_name: str, current_name: str) -> None:
    """Point the template's required-field references at the work type's CURRENT name (the user may have renamed
    the built-in type; references are by name in the template format)."""
    if shipped_name == current_name:
        return
    for stage in data["stages"]:
        for ref in stage["required_fields"]:
            if ref["work_type"] == shipped_name:
                ref["work_type"] = current_name


_FOREIGN_REQUIRED_FIELD_SQL = (
    "SELECT 1 FROM stage_required_field r JOIN field_definition f ON f.id = r.field_id "
    "JOIN stage_def s ON s.id = r.stage_id JOIN workflow_version v ON v.id = s.version_id "
    "WHERE v.definition_id = ? AND f.work_type_id <> ? LIMIT 1"
)


def _import_workflow(session: SeedSession, spec: seed_data.WorkTypeSeed, type_row: sqlite3.Row) -> int:
    """Import the bundled template as a new definition and publish it as version 1 (the user-import path).

    The template names its work type, and the import resolves that name among the live types. The built-in
    workflow must depend on the built-in type and on nothing else, so the result is checked: a required field that
    belongs to any other type refuses the item (``dependency_missing``) instead of binding it to a type the user owns.
    """
    data = load_template(spec.template)
    _retarget(data, spec.name, type_row["name"])
    try:
        result = workflow_io.import_definition(session, data, on_duplicate="refuse")
        if result.missing_fields:  # a field the template requires is gone from the work type
            raise _Skipped("dependency_missing")
        if session.conn.execute(_FOREIGN_REQUIRED_FIELD_SQL, (result.definition_id, type_row["id"])).fetchone():
            raise _Skipped("dependency_missing")
        wd.publish_draft(session, result.definition_id, notes=t("seed.version_note"))
    except (workflow_io.WorkflowImportError, wd.DraftInvalidError) as exc:  # the shipped file is wrong
        raise RMError("seed_template", detail=str(exc), name_ltr=template_path(spec.template).name) from exc
    return result.definition_id


def _link_default_workflow(session: SeedSession, spec: seed_data.WorkTypeSeed) -> None:
    """Make the built-in workflow the type's default - only for a type that has none and is live."""
    conn = session.conn
    type_row = builtin_row(conn, "work_type", spec.key)
    definition = builtin_row(conn, "workflow", spec.key)
    if type_row is None or definition is None:
        return
    if type_row["archived_at"] is None and definition["archived_at"] is None and type_row["default_workflow_id"] is None:
        worktypes.set_default_workflow(session, type_row["id"], definition["id"])


def _ensure_work_type(session: SeedSession, spec: seed_data.WorkTypeSeed) -> list[SeedItem]:
    """The work type, then its workflow (which needs a live built-in type with its fields), then the default link."""
    conn = session.conn
    type_item = _ensure(session, "work_type", spec.key, spec.name, partial(_create_work_type, session, spec))
    type_row = builtin_row(conn, "work_type", spec.key)
    workflow_item = None
    if builtin_row(conn, "workflow", spec.key) is None:
        if type_row is None or type_row["archived_at"] is not None:
            workflow_item = SeedItem("workflow", spec.key, spec.name, "dependency_missing")
        else:
            workflow_item = _ensure(
                session, "workflow", spec.key, spec.name, partial(_import_workflow, session, spec, type_row)
            )
    items = [i for i in (type_item, workflow_item) if i is not None]
    if any(i.reason is None for i in items):
        _link_default_workflow(session, spec)
    return items


def _ensure_all(session: SeedSession) -> list[SeedItem]:
    items = _ensure_classification(session)
    for spec in seed_data.WORK_TYPES:
        items += _ensure_work_type(session, spec)
    return items


# ---------------------------------------------------------------------------------------------- guard


def stored_seed_version(conn: sqlite3.Connection) -> int:
    """The seed version recorded in the workspace (0 = never seeded)."""
    row = conn.execute("SELECT value_json FROM workspace_setting WHERE key = ?", (SETTING_KEY,)).fetchone()
    if row is None:
        return 0
    try:
        value = json.loads(row[0])
    except ValueError:
        return 0
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _store_seed_version(conn: sqlite3.Connection) -> None:
    """Record that this version of the seed was applied. Never lowers the number: a workspace marked by a newer
    version of the application keeps its mark."""
    version = max(stored_seed_version(conn), SEED_VERSION)
    conn.execute(
        "INSERT INTO workspace_setting(key, value_json) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
        (SETTING_KEY, json.dumps(version)),
    )


# ---------------------------------------------------------------------------------------------- public


def _forget_cached_columns() -> None:
    """Drop what ``store`` remembers about table columns.

    ``store`` caches each table's columns for the life of the process, not per connection or schema version. The
    seed runs right after the migration that may have added columns (``work_type.default_workflow_id`` arrives with
    the workflow schema), so a cache filled from an older-schema workspace of the same process (a read-only look
    at it, a test) would make the services refuse a column that exists and roll the whole upgrade back. The cache
    is only a memo: the next call re-reads the real columns.
    """
    cache = getattr(store, "_COLUMN_CACHE", None)
    if isinstance(cache, dict):
        cache.clear()


def apply_defaults(conn: sqlite3.Connection) -> None:
    """Give a workspace its default configuration, once.

    Called by ``create_workspace`` (before the atomic rename) and by the migration finalizer, inside the caller's
    transaction; with no open transaction it runs in its own. Idempotent: a workspace that already recorded
    ``seed.version`` is not touched. A row of the user is never changed: an item whose name a live row already
    holds is simply not added (a status label whose name another state holds still gets its state a label, under
    a name that tells it apart). A failure rolls everything back (``RMError("seed_template")`` when a bundled
    template is missing or damaged). One audit row records what happened, with the version it replaced.
    """
    previous = stored_seed_version(conn)
    if previous >= SEED_VERSION:
        return
    _forget_cached_columns()
    session = SeedSession(conn)
    with tx(conn):
        report = _report(_ensure_all(session))
        _store_seed_version(conn)
        if report.added:  # nothing added (every row already there, or the names are the user's): nothing to record
            audit(
                conn, actor=session.actor, entity_kind="workspace", entity_id=None, operation="defaults_seeded",
                changes={"seed_version": (previous if previous > 0 else None, SEED_VERSION)},
            )  # fmt: skip


def restore_builtin_templates(session: WorkspaceSession) -> RestoreReport:
    """Add the built-in items that are missing, touching nothing the user edited, renamed or archived.

    The matching rule is in the module docstring: by the stable key stored in the row's uid, never by name.
    Refuses a read-only session. Writes nothing (no audit row either) when nothing is missing.
    """
    session.require_writable()
    conn = session.conn
    _forget_cached_columns()
    with tx(conn):
        report = _report(_ensure_all(session))
        if report.added:
            _store_seed_version(conn)
            session.record("workspace", None, "defaults_restored", {"items": (None, len(report.added))})
    return report
