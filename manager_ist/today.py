"""The "tasks for today" list: which open tasks the window shows, and when it opens. Pure Python: no Qt, no sqlite.

The window lists every open task that is due today or earlier (its due date, or the due date of one of its open
steps) and, when those are fewer than MINIMUM, fills up to MINIMUM with the most urgent of the others. The order is
the one of `logic.urgent_tasks`, so the window and the dashboard always agree. It opens once a day, and the user can
switch it off; the switch, the day it last opened and the person "me" are kept in the workspace preferences
(workspace.json), under the keys below.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

from manager_ist import logic

MINIMUM = 5  # the window never shows fewer tasks than this, when the workspace has that many open tasks
PREF_ENABLED = "today_enabled"
PREF_LAST_SHOWN = "today_last_shown"
PREF_ME = "me_id"


def me_id(prefs: Mapping) -> int | None:
    """The person "me" of the workspace, or None. The one place to ask: the signed-in user will take over here."""
    return prefs.get(PREF_ME)


def should_show(last_shown_iso: str | None, today: date, enabled: bool) -> bool:
    """True when the window should open now: it is switched on and it has not opened yet on `today`."""
    return bool(enabled) and logic.iso(last_shown_iso) != today.isoformat()


def should_show_now(prefs: Mapping, today: date) -> bool:
    """`should_show` for the preferences of a workspace."""
    return should_show(prefs.get(PREF_LAST_SHOWN), today, prefs.get(PREF_ENABLED, True))


def is_due(row: logic.TaskRow, today: date) -> bool:
    """True when the due date of the task, or of one of its open steps, is today or earlier."""
    days = (logic.parse_date(row.current_due), logic.parse_date(row.next_step_due))
    return any(day is not None and day <= today for day in days)


def _takes_part(row: logic.TaskRow, person_id: int | None, participants: Mapping[int, Sequence[int]]) -> bool:
    """True for everybody when `person_id` is None, else when that person is the responsible or a participant."""
    return person_id is None or person_id == row.responsible_id or person_id in participants.get(row.id, ())


def today_tasks(
    rows: Sequence[logic.TaskRow],
    today: date,
    participants: Mapping[int, Sequence[int]],
    me_id: int | None = None,
    minimum: int = MINIMUM,
    rules: list[str] | None = None,
) -> tuple[list[logic.TaskRow], list[logic.TaskRow]]:
    """(due, fillers): the tasks to show, in the order to show them (all the due ones, then the fillers).

    `rows` are all the tasks as `Repo.all_tasks(today)` returns them (derived for `today`), `participants` is
    `Repo.task_participants()`, `rules` the urgency criteria (`Repo.urgency_rules()`; the default ones when None).
    Only open tasks that are not archived are considered, and with `me_id` only those where that person is the
    responsible or an additional participant. `due`: every task that `is_due`, however many. `fillers`: the next
    most urgent tasks, as many as it takes to reach `minimum` tasks in all (none when `due` has that many).
    """
    mine = [r for r in rows if r.is_open and not r.archived and _takes_part(r, me_id, participants)]
    ordered = logic.urgent_tasks(mine, logic.DEFAULT_URGENCY if rules is None else rules, limit=len(mine))
    due: list[logic.TaskRow] = []
    others: list[logic.TaskRow] = []
    for row in ordered:
        (due if is_due(row, today) else others).append(row)
    return due, others[: max(minimum - len(due), 0)]
