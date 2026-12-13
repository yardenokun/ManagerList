"""Recurring tasks: when the next cycle falls and how a cycle is worded. Pure Python: no Qt, no sqlite.

A recurring task has a cycle ("every N days, weeks or months"). The program never advances a cycle by itself:
the user presses "למחזור הבא" (Repo.advance_cycle), which moves the due date by one cycle with `next_due`.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta

UNITS = ("day", "week", "month")  # as stored in task.recurrence_unit
UNIT_LABELS = {"day": "ימים", "week": "שבועות", "month": "חודשים"}  # what the user picks, after a number
MAX_EVERY = 3650  # the database accepts 1..MAX_EVERY
_SINGULAR = {"day": "יום", "week": "שבוע", "month": "חודש"}


def recurrence_text(every: int | None, unit: str | None) -> str:
    """'כל יום', 'כל 3 ימים', 'כל שבוע', 'כל 2 חודשים'; '' when there is no cycle."""
    if not every or unit not in UNITS:
        return ""
    return f"כל {_SINGULAR[unit]}" if every == 1 else f"כל {every} {UNIT_LABELS[unit]}"


def next_due(day: date, every: int, unit: str, series_day: int | None = None) -> date:
    """The date one cycle after `day`: `every` days, weeks or months later.

    A month keeps the day of the month and is cut back to the end of a shorter month (31 Jan + 1 month = 28 Feb,
    29 in a leap year). `series_day` is the day of the month the series is meant to fall on (`series_day_of`):
    from the cut-back 28 Feb it brings the next month back to 31 Mar; without it the series would slide to the
    28th for good. Raises ValueError for an unknown unit, and ValueError or OverflowError past the last date
    Python has.
    """
    if unit == "day":
        return day + timedelta(days=every)
    if unit == "week":
        return day + timedelta(weeks=every)
    if unit != "month":
        raise ValueError(f"unknown unit: {unit}")
    year, month = divmod(day.year * 12 + day.month - 1 + every, 12)
    month += 1
    return date(year, month, min(series_day or day.day, calendar.monthrange(year, month)[1]))


def series_day_of(first: date | None, current: date) -> int:
    """The day of the month a monthly series falls on, for `next_due`.

    The day of its first date (`original_due`), as long as `current` is that day or the end of a shorter month: the
    28 Feb that follows 31 Jan still belongs to the 31st. Any other `current` was moved by the user to another day,
    and the series follows it.
    """
    last_day = calendar.monthrange(current.year, current.month)[1]
    if first is not None and current.day == min(first.day, last_day):
        return first.day
    return current.day
