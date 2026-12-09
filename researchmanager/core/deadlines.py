"""Deadline engine: status rules (pure functions) and the ``deadline_policy`` store (thin DB layer).

Spec: docs/MASTER_PROMPT.md section 16, and section 9 ("overdue, delayed and at risk are separate derived
conditions"). Everything in the first half of this module is pure: no database, no clock. ``today`` is always
passed in, so every rule is reproducible and testable.

Status - exactly one per item, decided in THIS order (first match wins)
    1. archived, or state ``cancelled``           -> ``inactive``
    2. state ``completed``                        -> ``completed_on_time`` / ``completed_late``
       (actual finish compared with the CURRENT due date; late only when actual finish is strictly later)
    3. no current due date                        -> ``unscheduled``
    4. remaining days = current due - today:
         remaining >  approaching                 -> ``normal``
         1 .. approaching                         -> ``approaching``
         0                                        -> ``today``
         -1 .. -extended                          -> ``overdue``            (follow-up)
         remaining < -extended                    -> ``extended_delay``
    Thresholds are calendar days; defaults 3 and 3. ``approaching = 0`` makes the "approaching" band empty,
    ``extended = 0`` makes every past day an extended delay. Calendar days are the only unit: spec section 16 says
    "default calendar days", and working days need a working-week and holiday calendar (phase 5) plus a unit
    column in ``deadline_policy`` that the phase-2 schema does not have. Nothing here guesses a weekend.

    Completed without a recorded actual finish date: lateness cannot be established, so the item is
    ``completed_on_time`` (we never accuse without evidence), ``actual_lateness_days`` is ``None`` and
    ``actual_date_missing`` is True so the UI can ask for the date. Completed without a current due date has
    nothing to be late against and is also ``completed_on_time``. The row's ``completed_at`` timestamp is NOT used
    as a stand-in: it only says when the completion was RECORDED (an upper bound for the real finish), so an item
    finished on time but ticked off late would be wrongly called late. The task service should default
    ``actual_finish`` to ``local_day_of(completed_at)`` when it completes a task, and let the user correct it.

Independent flags (never statuses, never mutually exclusive with a status)
    * ``at_risk``          live work whose forecast finish is later than the current due date.
    * ``delayed``          the approved current due date is LATER than the baseline due date
                           (``approved_deviation_days > 0``). It is about the plan being pushed back, so it
                           depends on neither today (that is ``overdue``) nor the forecast (that is ``at_risk``).
    * ``schedule_changed`` a baseline exists and the current due date differs from it, in either direction
                           (including a removed deadline). A missing baseline is never a "change".
    * ``blocked``          live work whose execution state is ``blocked`` (distinct from any date status).
    * ``alerts_suppressed`` ordinary deadline alerts must not be generated: the item is archived, cancelled or
                           completed, or its effective policy says ``suppress_alerts``. The status and all
                           numbers are still computed, so history and reports are unaffected.
    "Live" means not archived and not cancelled/completed. ``schedule_changed`` and ``delayed`` are historical
    facts derived from baseline vs current only and are kept for finished items too.

Numbers (``None`` when an operand is missing, always signed): ``remaining_days = current - today``,
``approved_deviation_days = current - baseline``, ``forecast_deviation_days = forecast - current``,
``actual_lateness_days = actual finish - current`` (completed items only; <= 0 means on time or early).

Policy precedence (most specific first): task > work type > project chain (the item's project, then its
parent, nearest first) > workspace > built-in defaults. A stored row overrides all three values at once; there
is no per-field inheritance. ``resolve_policy`` also reports WHERE the effective policy came from.

The DB layer reads with a plain connection (works on read-only sessions) and writes only through a writable
session, audited, with every predictable failure converted to a ``ValidationError``. Policy rows carry no
foreign key (a scope id may name a task, project or work type), so a service that hard-deletes one of those
must call ``clear_policy`` in the same transaction; ``find_orphan_policies`` / ``purge_orphan_policies`` are the
safety net. Evaluation is safe either way: ids are AUTOINCREMENT and never reused, so an orphan row can never
be inherited by a newer item.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from enum import StrEnum

from researchmanager.core import store
from researchmanager.core.constants import STATES
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

DEFAULT_APPROACHING_DAYS = 3
DEFAULT_EXTENDED_DAYS = 3
MIN_THRESHOLD_DAYS = 0
MAX_THRESHOLD_DAYS = 365

DateLike = date | str | None
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


# --------------------------------------------------------------------------- vocabulary


class DeadlineStatus(StrEnum):
    """The one date-derived status of an item. Values are stable keys (``deadline.status.<value>``)."""

    INACTIVE = "inactive"
    COMPLETED_ON_TIME = "completed_on_time"
    COMPLETED_LATE = "completed_late"
    UNSCHEDULED = "unscheduled"
    NORMAL = "normal"
    APPROACHING = "approaching"
    TODAY = "today"
    OVERDUE = "overdue"
    EXTENDED_DELAY = "extended_delay"


class SuppressionReason(StrEnum):
    """Why ordinary alerts are suppressed (``deadline.suppress.<value>``); archived wins over the rest."""

    ARCHIVED = "archived"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    POLICY = "policy"


class PolicySource(StrEnum):
    """Where an effective policy comes from (``deadline.source.<value>``); the first four are DB scopes."""

    TASK = "task"
    WORK_TYPE = "work_type"
    PROJECT = "project"
    WORKSPACE = "workspace"
    BUILTIN = "builtin"


FLAGS = ("at_risk", "delayed", "schedule_changed", "blocked")  # stable display order of the boolean flags
POLICY_SCOPES = ("workspace", "project", "work_type", "task")
_ENDED_STATES = ("completed", "cancelled")  # states that end an item's live life


# --------------------------------------------------------------------------- dates


def parse_iso_date(value: object, *, field: str) -> date | None:
    """Return a ``date`` from a ``date`` or a strict ISO ``YYYY-MM-DD`` string; ``None``/``""`` mean absent.

    Anything else (datetimes, other formats, impossible dates, numbers) raises ``ValidationError("bad_date")``.
    A ``datetime`` is refused on purpose: the caller must decide which calendar day it means.
    """
    if value is None or (isinstance(value, str) and value == ""):
        return None
    if isinstance(value, datetime):
        raise ValidationError("bad_date", field=field, detail="datetime given; a calendar date is required")
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _ISO_DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValidationError("bad_date", field=field, detail=f"expected YYYY-MM-DD, got {value!r}")


def local_day_of(timestamp: object, tz: tzinfo | None = None, *, field: str = "completed_at") -> date | None:
    """Calendar day of a stored timestamp (``store.now()`` format, UTC) as seen in ``tz``; ``None``/``""`` -> None.

    ``tz`` defaults to this machine's local zone (a timestamp near midnight UTC can fall on the previous or
    the next local day, and deadlines are local calendar days). Only a string with an explicit offset (``Z`` or
    ``+hh:mm``) is accepted: a naive timestamp or a bare date would force a guess about its zone. Anything else
    raises ``ValidationError("bad_date")`` naming ``field``. This is the supported way to turn ``task.completed_at``
    into a default ``actual_finish``; the engine itself never reads timestamps (see the module docstring).
    """
    if timestamp is None or (isinstance(timestamp, str) and timestamp == ""):
        return None
    if isinstance(timestamp, str):
        try:
            moment = datetime.fromisoformat(timestamp)
            if moment.tzinfo is not None and moment.utcoffset() is not None:
                return moment.astimezone(tz).date()
        except (ValueError, OverflowError):
            pass
    raise ValidationError("bad_date", field=field, detail=f"expected an ISO timestamp with an offset, got {timestamp!r}")


def _days(later: date | None, earlier: date | None) -> int | None:
    """Signed calendar days ``later - earlier``; ``None`` when either side is missing."""
    if later is None or earlier is None:
        return None
    return (later - earlier).days


# --------------------------------------------------------------------------- policy values


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class Policy:
    """Effective thresholds for one item (calendar days). Non-negative integers; ``suppress_alerts`` is a bool.

    The 0..365 range is enforced where policies are WRITTEN (``checked_policy`` / ``set_policy``); the table itself
    only requires ``>= 0``. A ``Policy`` therefore accepts any non-negative integer, so a row edited outside the
    application still loads and evaluates; an editor should check ``in_writable_range`` and tell the user that
    such a value will have to be corrected before it can be saved.
    """

    approaching_days: int = DEFAULT_APPROACHING_DAYS
    extended_days: int = DEFAULT_EXTENDED_DAYS
    suppress_alerts: bool = False

    def __post_init__(self) -> None:
        if not _is_int(self.approaching_days) or self.approaching_days < MIN_THRESHOLD_DAYS:
            raise _bad_days("bad_approaching_days", self.approaching_days)
        if not _is_int(self.extended_days) or self.extended_days < MIN_THRESHOLD_DAYS:
            raise _bad_days("bad_extended_days", self.extended_days)
        if not isinstance(self.suppress_alerts, bool):
            raise ValidationError("invalid_value", field="suppress_alerts", detail="bool required")

    @property
    def in_writable_range(self) -> bool:
        """Both thresholds are within ``MIN_THRESHOLD_DAYS..MAX_THRESHOLD_DAYS``, i.e. ``set_policy`` accepts them."""
        return all(MIN_THRESHOLD_DAYS <= v <= MAX_THRESHOLD_DAYS for v in (self.approaching_days, self.extended_days))


DEFAULT_POLICY = Policy()


def _bad_days(code: str, value: object) -> ValidationError:
    return ValidationError(
        code,
        minimum=MIN_THRESHOLD_DAYS,
        maximum=MAX_THRESHOLD_DAYS,
        detail=f"expected an integer {MIN_THRESHOLD_DAYS}..{MAX_THRESHOLD_DAYS}, got {value!r}",
    )


def checked_policy(approaching_days: object, extended_days: object, suppress_alerts: object = False) -> Policy:
    """Build a ``Policy`` from user input, enforcing the writable range 0..365 and strict types."""
    if not _is_int(approaching_days) or not MIN_THRESHOLD_DAYS <= approaching_days <= MAX_THRESHOLD_DAYS:
        raise _bad_days("bad_approaching_days", approaching_days)
    if not _is_int(extended_days) or not MIN_THRESHOLD_DAYS <= extended_days <= MAX_THRESHOLD_DAYS:
        raise _bad_days("bad_extended_days", extended_days)
    if not (isinstance(suppress_alerts, bool) or (_is_int(suppress_alerts) and suppress_alerts in (0, 1))):
        raise ValidationError("invalid_value", field="suppress_alerts", detail=f"got {suppress_alerts!r}")
    return Policy(approaching_days, extended_days, bool(suppress_alerts))


@dataclass(frozen=True)
class PolicyRecord:
    """A stored policy row: which scope/item it belongs to and the thresholds it sets."""

    scope: str
    scope_id: int | None
    policy: Policy
    row_id: int | None = None


@dataclass(frozen=True)
class ResolvedPolicy:
    """The effective policy plus where it came from (``source_id`` is the task/type/project id, if any)."""

    policy: Policy
    source: PolicySource
    source_id: int | None = None


def _resolved(source: PolicySource, record: PolicyRecord) -> ResolvedPolicy:
    if record.scope != source.value:  # a wiring mistake in the caller, not user input
        raise ValueError(f"policy record for scope {record.scope!r} passed as {source.value!r}")
    return ResolvedPolicy(record.policy, source, record.scope_id)


def resolve_policy(
    *,
    task: PolicyRecord | None = None,
    work_type: PolicyRecord | None = None,
    project_chain: Iterable[PolicyRecord | None] = (),
    workspace: PolicyRecord | None = None,
) -> ResolvedPolicy:
    """Pick the effective policy: task > work type > project chain (nearest first) > workspace > built-in.

    ``project_chain`` lists, nearest ancestor first, the stored policy (or ``None``) of the item's project and
    each of its parents; it is consumed lazily and only until the first stored policy.
    """
    if task is not None:
        return _resolved(PolicySource.TASK, task)
    if work_type is not None:
        return _resolved(PolicySource.WORK_TYPE, work_type)
    for record in project_chain:
        if record is not None:
            return _resolved(PolicySource.PROJECT, record)
    if workspace is not None:
        return _resolved(PolicySource.WORKSPACE, workspace)
    return ResolvedPolicy(DEFAULT_POLICY, PolicySource.BUILTIN, None)


# --------------------------------------------------------------------------- status engine


@dataclass(frozen=True)
class DeadlineInput:
    """The facts the engine needs (all dates ISO strings or ``date`` objects; validated on evaluation)."""

    state: str = "not_started"
    archived: bool = False
    baseline_due: DateLike = None
    current_due: DateLike = None
    forecast_finish: DateLike = None
    actual_finish: DateLike = None

    @classmethod
    def from_row(cls, row: Mapping[str, object] | sqlite3.Row) -> DeadlineInput:
        """Build from a ``task`` or ``project`` row (``archived_at`` NOT NULL means archived).

        ``completed_at`` is deliberately not read: it records when completion was entered, not when the work
        finished, so it is no evidence of lateness (see the module docstring and ``local_day_of``).
        """
        return cls(
            state=row["state"],
            archived=row["archived_at"] is not None,
            baseline_due=row["baseline_due"],
            current_due=row["current_due"],
            forecast_finish=row["forecast_finish"],
            actual_finish=row["actual_finish"],
        )


@dataclass(frozen=True)
class DeadlineResult:
    """Outcome of ``deadline_status``: one status, signed day counts, independent flags, the policy used."""

    status: DeadlineStatus
    remaining_days: int | None
    approved_deviation_days: int | None
    forecast_deviation_days: int | None
    actual_lateness_days: int | None
    at_risk: bool
    schedule_changed: bool
    delayed: bool
    blocked: bool
    alerts_suppressed: bool
    suppression_reason: SuppressionReason | None
    actual_date_missing: bool
    policy: Policy

    @property
    def is_overdue(self) -> bool:
        """The due date has passed and the work is not finished (follow-up or extended delay)."""
        return self.status in (DeadlineStatus.OVERDUE, DeadlineStatus.EXTENDED_DELAY)

    @property
    def flags(self) -> tuple[str, ...]:
        """Names of the boolean flags that are set, in ``FLAGS`` order (``alerts_suppressed`` is separate)."""
        return tuple(name for name in FLAGS if getattr(self, name))


def _open_status(remaining: int, policy: Policy) -> DeadlineStatus:
    """Status of live, scheduled work from the remaining calendar days and the thresholds."""
    if remaining > policy.approaching_days:
        return DeadlineStatus.NORMAL
    if remaining >= 1:
        return DeadlineStatus.APPROACHING
    if remaining == 0:
        return DeadlineStatus.TODAY
    if remaining >= -policy.extended_days:
        return DeadlineStatus.OVERDUE
    return DeadlineStatus.EXTENDED_DELAY


def _status(
    state: str, archived: bool, current: date | None, actual: date | None, remaining: int | None, policy: Policy
) -> DeadlineStatus:
    """The ordered rule list; see the module docstring."""
    if archived or state == "cancelled":
        return DeadlineStatus.INACTIVE
    if state == "completed":
        late = current is not None and actual is not None and actual > current
        return DeadlineStatus.COMPLETED_LATE if late else DeadlineStatus.COMPLETED_ON_TIME
    if remaining is None:  # no current due date
        return DeadlineStatus.UNSCHEDULED
    return _open_status(remaining, policy)


def _suppression(state: str, archived: bool, policy: Policy) -> SuppressionReason | None:
    if archived:
        return SuppressionReason.ARCHIVED
    if state == "cancelled":
        return SuppressionReason.CANCELLED
    if state == "completed":
        return SuppressionReason.COMPLETED
    return SuppressionReason.POLICY if policy.suppress_alerts else None


def _check_state(state: object) -> str:
    if state not in STATES:
        raise ValidationError("invalid_value", field="state", detail=f"unknown execution state {state!r}")
    return str(state)


def _check_policy(policy: object) -> Policy:
    """The engine takes a ``Policy``. ``effective_policy`` returns a ``ResolvedPolicy``: pass its ``.policy``."""
    if not isinstance(policy, Policy):
        hint = " (use ResolvedPolicy.policy)" if isinstance(policy, ResolvedPolicy) else ""
        raise ValidationError(
            "invalid_value", field="policy", detail=f"expected Policy, got {type(policy).__name__}{hint}"
        )
    return policy


def deadline_status(inp: DeadlineInput, today: DateLike, policy: Policy = DEFAULT_POLICY) -> DeadlineResult:
    """Evaluate one item against ``today`` (injected; the clock is never read here) and ``policy``.

    Raises ``ValidationError("bad_date")`` for a missing/invalid ``today`` or any invalid date, and
    ``ValidationError("invalid_value")`` for an unknown execution state or a ``policy`` that is not a ``Policy``
    (for every state, so a wiring slip such as passing a ``ResolvedPolicy`` cannot hide behind a finished item).
    All inputs are validated even when the status would not need them.
    """
    policy = _check_policy(policy)
    day = parse_iso_date(today, field="today")
    if day is None:
        raise ValidationError("bad_date", field="today", detail="today is required")
    state = _check_state(inp.state)
    baseline = parse_iso_date(inp.baseline_due, field="baseline_due")
    current = parse_iso_date(inp.current_due, field="current_due")
    forecast = parse_iso_date(inp.forecast_finish, field="forecast_finish")
    actual = parse_iso_date(inp.actual_finish, field="actual_finish")
    archived = bool(inp.archived)
    completed = state == "completed"
    live = not archived and state not in _ENDED_STATES

    remaining = _days(current, day)
    approved = _days(current, baseline)
    forecast_dev = _days(forecast, current)
    reason = _suppression(state, archived, policy)
    return DeadlineResult(
        status=_status(state, archived, current, actual, remaining, policy),
        remaining_days=remaining,
        approved_deviation_days=approved,
        forecast_deviation_days=forecast_dev,
        actual_lateness_days=_days(actual, current) if completed else None,
        at_risk=live and forecast_dev is not None and forecast_dev > 0,
        schedule_changed=baseline is not None and current != baseline,
        delayed=approved is not None and approved > 0,
        blocked=live and state == "blocked",
        alerts_suppressed=reason is not None,
        suppression_reason=reason,
        actual_date_missing=completed and actual is None,
        policy=policy,
    )


# --------------------------------------------------------------------------- labels (Hebrew catalog)


def status_label(status: DeadlineStatus) -> str:
    return t(f"deadline.status.{DeadlineStatus(status).value}")


def status_help(status: DeadlineStatus) -> str:
    return t(f"deadline.status.{DeadlineStatus(status).value}.help")


def flag_label(flag: str) -> str:
    """Label of a boolean flag: one of ``FLAGS`` or ``alerts_suppressed``."""
    return t(f"deadline.flag.{flag}")


def flag_help(flag: str) -> str:
    return t(f"deadline.flag.{flag}.help")


def suppression_label(reason: SuppressionReason) -> str:
    return t(f"deadline.suppress.{SuppressionReason(reason).value}")


def source_label(source: PolicySource) -> str:
    return t(f"deadline.source.{PolicySource(source).value}")


def policy_source_line(resolved: ResolvedPolicy) -> str:
    """One Hebrew line telling the user where the thresholds of an item come from."""
    return t("deadline.policy.source_line", source=source_label(resolved.source))


# --------------------------------------------------------------------------- policy store (DB)

_KIND = "deadline_policy"
_TARGET_TABLE = {"project": "project", "work_type": "work_type", "task": "task"}
_POLICY_BY_TARGET = (
    "SELECT id, scope, scope_id, approaching_days, extended_days, suppress_alerts "
    "FROM deadline_policy WHERE scope = ? AND scope_id IS ?"
)
_POLICY_ALL = (
    "SELECT id, scope, scope_id, approaching_days, extended_days, suppress_alerts FROM deadline_policy ORDER BY id"
)
_POLICY_ORPHANS = (  # item policies whose task / project / work type row no longer exists
    "SELECT p.id, p.scope, p.scope_id, p.approaching_days, p.extended_days, p.suppress_alerts "
    "FROM deadline_policy AS p WHERE "
    "(p.scope = 'task' AND NOT EXISTS (SELECT 1 FROM task AS x WHERE x.id = p.scope_id)) OR "
    "(p.scope = 'project' AND NOT EXISTS (SELECT 1 FROM project AS x WHERE x.id = p.scope_id)) OR "
    "(p.scope = 'work_type' AND NOT EXISTS (SELECT 1 FROM work_type AS x WHERE x.id = p.scope_id)) "
    "ORDER BY p.id"
)
_SQLITE_MIN_INT = -(2**63)  # SQLite INTEGER is a signed 64-bit value: a wider Python int cannot even be bound
_SQLITE_MAX_INT = 2**63 - 1
_POLICY_COLUMNS = ("scope", "scope_id", "approaching_days", "extended_days", "suppress_alerts")


def _record_from_row(row: sqlite3.Row) -> PolicyRecord:
    policy = Policy(row["approaching_days"], row["extended_days"], bool(row["suppress_alerts"]))
    return PolicyRecord(row["scope"], row["scope_id"], policy, row["id"])


def _check_target(scope: object, scope_id: object) -> None:
    """Scope must be known; ``workspace`` takes no item, every other scope needs an integer item id."""
    if scope not in POLICY_SCOPES:
        raise ValidationError("bad_policy_scope", detail=f"unknown scope {scope!r}")
    if scope == "workspace":
        if scope_id is not None:
            raise ValidationError("bad_policy_target", detail="workspace policy takes no scope_id")
    elif not _is_int(scope_id):
        raise ValidationError("bad_policy_target", detail=f"scope {scope!r} needs an integer scope_id")


def _can_exist(row_id: int) -> bool:
    """Whether ``row_id`` fits a SQLite INTEGER. A wider id names nothing and binding it would raise OverflowError."""
    return _SQLITE_MIN_INT <= row_id <= _SQLITE_MAX_INT


def _require(conn: sqlite3.Connection, table: str, row_id: int) -> sqlite3.Row:
    """``store.require`` that also answers ``entity_not_found`` for an id no row could ever have."""
    if not _can_exist(row_id):
        raise ValidationError("entity_not_found", entity=table, id=row_id)
    return store.require(conn, table, row_id)


def _require_live_target(conn: sqlite3.Connection, scope: str, scope_id: int | None) -> None:
    """The item a new policy attaches to must exist and not be archived."""
    if scope == "workspace" or scope_id is None:
        return
    table = _TARGET_TABLE[scope]
    row = _require(conn, table, scope_id)
    if row["archived_at"] is not None:
        raise ValidationError("archived_ref", entity=table, id=scope_id)


def _find_row(conn: sqlite3.Connection, scope: str, scope_id: int | None) -> sqlite3.Row | None:
    """The stored row of an already checked scope/item; ``None`` for an id that cannot exist."""
    if scope_id is not None and not _can_exist(scope_id):
        return None
    return conn.execute(_POLICY_BY_TARGET, (scope, scope_id)).fetchone()


def get_policy(conn: sqlite3.Connection, scope: str, scope_id: int | None = None) -> PolicyRecord | None:
    """The stored policy of one scope/item, or ``None``. Pure read (works on read-only sessions).

    An id that cannot exist (outside SQLite's 64-bit range) simply has no policy, like any other missing id.
    """
    _check_target(scope, scope_id)
    row = _find_row(conn, scope, scope_id)
    return None if row is None else _record_from_row(row)


def list_policies(conn: sqlite3.Connection) -> list[PolicyRecord]:
    """Every stored policy, oldest first. Pure read."""
    return [_record_from_row(r) for r in conn.execute(_POLICY_ALL)]


def set_policy(
    session: WorkspaceSession,
    scope: str,
    scope_id: int | None,
    approaching_days: int,
    extended_days: int,
    suppress_alerts: bool = False,
    *,
    reason: str | None = None,
) -> int:
    """Create or replace the policy of one scope/item (upsert, audited). Returns the policy row id.

    A policy always sets all three values. Refuses read-only sessions, thresholds outside 0..365, unknown
    scopes, a ``scope_id`` that does not fit the scope, missing items and archived items. Writing the values
    that are already stored changes nothing and writes no audit row.
    """
    session.require_writable()
    _check_target(scope, scope_id)
    policy = checked_policy(approaching_days, extended_days, suppress_alerts)
    conn = session.conn
    _require_live_target(conn, scope, scope_id)
    values = {
        "approaching_days": policy.approaching_days,
        "extended_days": policy.extended_days,
        "suppress_alerts": int(policy.suppress_alerts),
    }
    with tx(conn):
        row = conn.execute(
            "SELECT id FROM deadline_policy WHERE scope = ? AND scope_id IS ?", (scope, scope_id)
        ).fetchone()
        if row is None:
            return store.insert(
                session,
                "deadline_policy",
                {"scope": scope, "scope_id": scope_id, **values},
                kind=_KIND,
                reason=reason,
                operation="deadline_policy_created",
            )
        store.update(
            session, "deadline_policy", row["id"], values, kind=_KIND, reason=reason,
            operation="deadline_policy_updated",
        )
        return int(row["id"])


def clear_policy(
    session: WorkspaceSession, scope: str, scope_id: int | None = None, *, reason: str | None = None
) -> bool:
    """Remove the policy of one scope/item so the item inherits again. Returns False if there was none.

    The target item is deliberately not required to exist or be live, so policies left behind by a deleted
    task/project/type can still be cleaned up (and services that hard-delete an item call this first).
    """
    session.require_writable()
    _check_target(scope, scope_id)
    with tx(session.conn):
        row = _find_row(session.conn, scope, scope_id)
        if row is None:
            return False
        _delete_row(session, row, reason)
    return True


def _delete_row(session: WorkspaceSession, row: sqlite3.Row, reason: str | None) -> None:
    """Delete one stored policy row and audit the removal (caller owns the transaction)."""
    session.conn.execute("DELETE FROM deadline_policy WHERE id = ?", (row["id"],))
    session.record(_KIND, row["id"], "deadline_policy_cleared", {n: (row[n], None) for n in _POLICY_COLUMNS}, reason)


def find_orphan_policies(conn: sqlite3.Connection) -> list[PolicyRecord]:
    """Item policies whose task, project or work type was deleted, oldest first. Pure read.

    ``deadline_policy`` has no foreign key (one column names rows of three tables), so a hard delete that
    forgot ``clear_policy`` leaves such a row behind. It is never inherited (ids are not reused), only clutter.
    """
    return [_record_from_row(r) for r in conn.execute(_POLICY_ORPHANS)]


def purge_orphan_policies(session: WorkspaceSession, *, reason: str | None = None) -> int:
    """Remove every orphaned item policy (see ``find_orphan_policies``), audited per row. Returns how many.

    All or nothing: a failure while auditing rolls every removal back. Policies of archived items are kept.
    """
    session.require_writable()
    with tx(session.conn):
        orphans = session.conn.execute(_POLICY_ORPHANS).fetchall()
        for row in orphans:
            _delete_row(session, row, reason)
    return len(orphans)


def iter_project_chain(start_id: int | None, parent_of: Callable[[int], int | None]) -> Iterator[int]:
    """Yield ``start_id`` and its ancestors, nearest first. Cycle-safe: a corrupted parent loop ends the walk."""
    seen: set[int] = set()
    current = start_id
    while current is not None and current not in seen:
        seen.add(current)
        yield current
        current = parent_of(current)


def _db_parent_of(conn: sqlite3.Connection) -> Callable[[int], int | None]:
    def parent_of(project_id: int) -> int | None:
        row = conn.execute("SELECT parent_id FROM project WHERE id = ?", (project_id,)).fetchone()
        return None if row is None else row["parent_id"]

    return parent_of


def _check_ids(task_id: object, project_id: object, work_type_id: object) -> None:
    """Every id is ``None`` or an integer (a ``"1"`` or ``True`` is a caller bug, not a missing item)."""
    for name, value in (("task_id", task_id), ("project_id", project_id), ("work_type_id", work_type_id)):
        if value is not None and not _is_int(value):
            raise ValidationError("invalid_value", field=name, detail=f"integer id required, got {value!r}")


def _complete_targets(
    task_facts: tuple[int | None, int | None] | None,
    project_id: int | None,
    work_type_id: int | None,
    work_type_of_project: Callable[[int], int | None],
) -> tuple[int | None, int | None]:
    """The (project, work type) an item is resolved with; the ONE rule shared by the DB path and ``PolicyBook``.

    Explicit ids win. A task fills what is missing from its own ``(project_id, work_type_id)`` row (a task
    without a type has none: it does not borrow its project's). Without a task, a project fills a missing type
    from its own row (``work_type_of_project``).
    """
    if task_facts is not None:
        project_id = task_facts[0] if project_id is None else project_id
        work_type_id = task_facts[1] if work_type_id is None else work_type_id
    elif project_id is not None and work_type_id is None:
        work_type_id = work_type_of_project(project_id)
    return project_id, work_type_id


def _targets(
    conn: sqlite3.Connection, task_id: int | None, project_id: int | None, work_type_id: int | None
) -> tuple[int | None, int | None]:
    """Complete project/type from the rows (see ``_complete_targets``); every id that is used must exist."""
    _check_ids(task_id, project_id, work_type_id)
    task = _require(conn, "task", task_id) if task_id is not None else None
    project_id, work_type_id = _complete_targets(
        None if task is None else (task["project_id"], task["work_type_id"]),
        project_id,
        work_type_id,
        lambda pid: _require(conn, "project", pid)["work_type_id"],
    )
    if project_id is not None:
        _require(conn, "project", project_id)
    if work_type_id is not None:
        _require(conn, "work_type", work_type_id)
    return project_id, work_type_id


def effective_policy(
    conn: sqlite3.Connection,
    task_id: int | None = None,
    project_id: int | None = None,
    work_type_id: int | None = None,
) -> ResolvedPolicy:
    """Effective thresholds for a task, a project, or just a work type, plus their source. Pure read.

    With ``task_id`` the task's own project and work type are used unless ``project_id`` / ``work_type_id`` are
    given (explicit values win, e.g. to preview a change). With only ``project_id`` the project's own work type
    is used. Precedence: task > work type > project chain (the project, then its parents, nearest first) >
    workspace > built-in. Unknown ids raise ``ValidationError("entity_not_found")``. A corrupted parent loop
    cannot hang the walk.
    """
    project_id, work_type_id = _targets(conn, task_id, project_id, work_type_id)
    chain = (get_policy(conn, "project", pid) for pid in iter_project_chain(project_id, _db_parent_of(conn)))
    return resolve_policy(
        task=None if task_id is None else get_policy(conn, "task", task_id),
        work_type=None if work_type_id is None else get_policy(conn, "work_type", work_type_id),
        project_chain=chain,
        workspace=get_policy(conn, "workspace"),
    )


class PolicyBook:
    """An in-memory snapshot of every stored policy and the item hierarchy, for resolving many items.

    ``effective_policy`` queries per call; dashboards and notification sweeps that evaluate thousands of rows
    load one book instead (``PolicyBook.load``) and call ``resolve``. It takes the same arguments as
    ``effective_policy`` and completes them with the same rule (``_complete_targets``): explicit ids win, a
    task supplies its own project and work type, a lone project supplies its work type. So for any call that
    ``effective_policy`` answers, the book gives the identical ``ResolvedPolicy``.

    Two deliberate differences, both because the book never touches the database: an id passed explicitly is
    taken as given (an unknown one simply has no stored policy, it is not looked up), and an id the book must
    look up itself but does not contain (a task or project created after ``load``, or one that never existed)
    raises ``ValidationError("entity_not_found")`` instead of silently resolving without it. Reload after changes.
    """

    def __init__(
        self,
        records: Iterable[PolicyRecord],
        project_parents: Mapping[int, int | None],
        project_types: Mapping[int, int | None],
        task_links: Mapping[int, tuple[int | None, int | None]],
    ) -> None:
        """``project_types``: project id -> work type id; ``task_links``: task id -> (project id, work type id)."""
        self._records = {(r.scope, r.scope_id): r for r in records}
        self._parents = dict(project_parents)
        self._project_types = dict(project_types)
        self._tasks = dict(task_links)

    @classmethod
    def load(cls, conn: sqlite3.Connection) -> PolicyBook:
        """Snapshot every policy, project (parent, work type) and task (project, work type). Pure read."""
        projects = conn.execute("SELECT id, parent_id, work_type_id FROM project").fetchall()
        tasks = conn.execute("SELECT id, project_id, work_type_id FROM task").fetchall()
        return cls(
            list_policies(conn),
            {int(r["id"]): r["parent_id"] for r in projects},
            {int(r["id"]): r["work_type_id"] for r in projects},
            {int(r["id"]): (r["project_id"], r["work_type_id"]) for r in tasks},
        )

    def _work_type_of_project(self, project_id: int) -> int | None:
        try:
            return self._project_types[project_id]
        except KeyError:
            raise ValidationError("entity_not_found", entity="project", id=project_id) from None

    def _task_facts(
        self, task_id: int | None, project_id: int | None, work_type_id: int | None
    ) -> tuple[int | None, int | None] | None:
        """The task's own (project, type), or ``None`` without a task; unknown tasks fail unless fully explicit."""
        if task_id is None:
            return None
        facts = self._tasks.get(task_id)
        if facts is None:
            if project_id is None or work_type_id is None:
                raise ValidationError("entity_not_found", entity="task", id=task_id)
            return (project_id, work_type_id)  # everything explicit: the task row would add nothing
        return facts

    def resolve(
        self, *, task_id: int | None = None, project_id: int | None = None, work_type_id: int | None = None
    ) -> ResolvedPolicy:
        """Effective policy; same arguments, completion rule and precedence as ``effective_policy``."""
        _check_ids(task_id, project_id, work_type_id)
        project_id, work_type_id = _complete_targets(
            self._task_facts(task_id, project_id, work_type_id), project_id, work_type_id, self._work_type_of_project
        )
        records = self._records
        chain = (records.get(("project", pid)) for pid in iter_project_chain(project_id, self._parents.get))
        return resolve_policy(
            task=records.get(("task", task_id)) if task_id is not None else None,
            work_type=records.get(("work_type", work_type_id)) if work_type_id is not None else None,
            project_chain=chain,
            workspace=records.get(("workspace", None)),
        )
