"""Business rules of ResearchManager. Pure Python: no Qt, no sqlite, no file access.

Everything the dashboard shows (cards, donut, urgent list, tables) is computed here from one list of
`TaskRow` objects, so every screen agrees by construction. The repository (repo.py) builds the rows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

# --------------------------------------------------------------------------------------------------
# Statuses and deadlines
# --------------------------------------------------------------------------------------------------

# Every editable status has one of these kinds. The kind (not the name) drives all calculations.
STATUS_KINDS = ("not_started", "in_progress", "waiting", "blocked", "done", "cancelled")
KIND_LABELS = {
    "not_started": "טרם החל",
    "in_progress": "בתהליך",
    "waiting": "ממתין",
    "blocked": "מעוכב",
    "done": "הושלם",
    "cancelled": "בוטל",
}
CLOSED_KINDS = ("done", "cancelled")  # no deadline warnings, not "urgent"

# Deadline state is separate from the execution status: an in-progress task can be overdue.
DEADLINE_NONE, DEADLINE_OK, DEADLINE_SOON, DEADLINE_OVERDUE, DEADLINE_CLOSED = (
    "none",
    "ok",
    "soon",
    "overdue",
    "closed",
)
DEADLINE_LABELS = {
    DEADLINE_NONE: "ללא מועד יעד",  # grey
    DEADLINE_OK: "במסגרת הזמן",  # green
    DEADLINE_SOON: "מועד היעד קרוב",  # yellow
    DEADLINE_OVERDUE: "באיחור",  # red
}
DEFAULT_WARN_DAYS = 3

HEBREW_WEEKDAYS = ("שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון")  # indexed by date.weekday()


EARLIEST_DATE = date(100, 1, 2)  # the date field of the task dialog shows nothing earlier (0100-01-01 means "empty")
# 'YYYY-MM-DD', optionally followed by a valid time ('T' or space, hh:mm[:ss[.fraction]]); nothing else may follow
_ISO_DATE = r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?)?$"
_DAY_FIRST_DATE = r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})$"


def parse_date(value) -> date | None:
    """Accepts date/datetime, 'YYYY-MM-DD' or 'DD/MM/YYYY' (also '.' or '-' separators). None if empty/invalid."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for pattern, order in ((_ISO_DATE, "ymd"), (_DAY_FIRST_DATE, "dmy")):
        m = re.match(pattern, text)
        if m:
            a, b, c = (int(g) for g in m.groups())
            y, mo, d = (a, b, c) if order == "ymd" else (c, b, a)
            try:
                parsed = date(y, mo, d)
            except ValueError:
                return None
            return parsed if parsed >= EARLIEST_DATE else None
    return None


def iso(value) -> str | None:
    """'YYYY-MM-DD' for anything parse_date accepts, else None."""
    d = parse_date(value)
    return d.isoformat() if d else None


def fmt_date(value) -> str:
    """Display form dd/MM/yyyy ('' when empty)."""
    d = parse_date(value)
    return d.strftime("%d/%m/%Y") if d else ""


def weekday_name(d: date) -> str:
    return HEBREW_WEEKDAYS[d.weekday()]


def days_left(due, today: date) -> int | None:
    """Whole days from today to the due date (negative = overdue). None without a due date."""
    d = parse_date(due)
    return (d - today).days if d else None


def deadline_state(due, status_kind: str, today: date, warn_days: int = DEFAULT_WARN_DAYS) -> str:
    """none (grey) | ok (green) | soon (yellow, due within warn_days incl. today) | overdue (red) | closed.

    Completed and cancelled tasks are always 'closed': they never produce overdue or approaching warnings.
    """
    if status_kind in CLOSED_KINDS:
        return DEADLINE_CLOSED
    left = days_left(due, today)
    if left is None:
        return DEADLINE_NONE
    if left < 0:
        return DEADLINE_OVERDUE
    return DEADLINE_SOON if left <= warn_days else DEADLINE_OK


def plural_days(n: int) -> str:
    """Hebrew day count: 'יום אחד', 'יומיים', '5 ימים'."""
    n = abs(n)
    return "יום אחד" if n == 1 else "יומיים" if n == 2 else f"{n} ימים"


def deadline_text(state: str, left: int | None, status_kind: str = "") -> str:
    """Text shown next to the colour: 'באיחור של 3 ימים', 'עוד יומיים', 'היום', 'הושלם', ..."""
    if state == DEADLINE_CLOSED:
        return KIND_LABELS.get(status_kind, "")
    if state == DEADLINE_NONE or left is None:
        return DEADLINE_LABELS[DEADLINE_NONE]
    if left < 0:
        return f"באיחור של {plural_days(left)}"
    if left == 0:
        return "היום"
    return f"עוד {plural_days(left)}"


def progress(steps_done: int, steps_total: int, status_kind: str) -> int:
    """Progress = completed steps / total steps x 100. Without steps: binary (done = 100, otherwise 0)."""
    if steps_total > 0:
        return int(100 * steps_done / steps_total + 0.5)
    return 100 if status_kind == "done" else 0


# --------------------------------------------------------------------------------------------------
# The task row every screen works with
# --------------------------------------------------------------------------------------------------


@dataclass
class TaskRow:
    id: int
    title: str
    description: str = ""
    notes: str = ""
    folder: str = ""
    type_id: int | None = None
    type_name: str = ""
    subject_id: int | None = None
    subject_name: str = ""
    subtopic_id: int | None = None
    subtopic_name: str = ""
    project_id: int | None = None
    project_name: str = ""
    issuer_id: int | None = None
    issuer_name: str = ""
    responsible_id: int | None = None
    responsible_name: str = ""
    branch_id: int | None = None
    branch_name: str = ""
    department_id: int | None = None
    department_name: str = ""
    group_id: int | None = None
    group_name: str = ""
    priority_id: int | None = None
    priority_name: str = ""
    priority_rank: int = 9999  # position in the priority list: lower = more important
    status_id: int = 0
    status_name: str = ""
    status_kind: str = "not_started"
    status_rank: int = 9999  # position in the status list
    received_date: str | None = None
    start_date: str | None = None
    original_due: str | None = None
    current_due: str | None = None
    completed_date: str | None = None
    created_at: str = ""
    archived: bool = False
    steps_done: int = 0
    steps_total: int = 0
    # derived by derive():
    progress: int = 0
    days_left: int | None = None
    deadline: str = DEADLINE_NONE

    def derive(self, today: date, warn_days: int = DEFAULT_WARN_DAYS) -> TaskRow:
        self.progress = progress(self.steps_done, self.steps_total, self.status_kind)
        self.days_left = None if self.status_kind in CLOSED_KINDS else days_left(self.current_due, today)
        self.deadline = deadline_state(self.current_due, self.status_kind, today, warn_days)
        return self

    @property
    def is_open(self) -> bool:
        return self.status_kind not in CLOSED_KINDS

    @property
    def deadline_label(self) -> str:
        return deadline_text(self.deadline, self.days_left, self.status_kind)


# --------------------------------------------------------------------------------------------------
# Filters (shared by the dashboard, the task table and the export)
# --------------------------------------------------------------------------------------------------

_NIQQUD = re.compile("[֑-ׇ]")
_FINALS = str.maketrans("ךםןףץ", "כמנפצ")


def norm(text: str) -> str:
    """Search normalisation: no niqqud, final letters folded, case-folded, single spaces."""
    text = _NIQQUD.sub("", text or "").translate(_FINALS).casefold()
    return " ".join(text.split())


@dataclass
class Filters:
    """None = no restriction. Dates apply to the *current due date*; tasks without one never match a date filter."""

    branch_id: int | None = None
    department_id: int | None = None
    group_id: int | None = None
    responsible_id: int | None = None  # the primary responsible person only
    issuer_id: int | None = None
    type_id: int | None = None
    subject_id: int | None = None
    subtopic_id: int | None = None
    project_id: int | None = None
    status_id: int | None = None
    priority_id: int | None = None
    year: int | None = None
    month: int | None = None  # 1..12
    date_from: str | None = None  # ISO, inclusive
    date_to: str | None = None  # ISO, inclusive
    text: str = ""

    _ID_FIELDS = (
        "branch_id", "department_id", "group_id", "responsible_id", "issuer_id", "type_id",
        "subject_id", "subtopic_id", "project_id", "status_id", "priority_id",
    )  # fmt: skip

    def active_count(self) -> int:
        """How many filters are set (year+month count as one, the date range as one)."""
        n = sum(1 for f in self._ID_FIELDS if getattr(self, f) is not None)
        n += 1 if (self.year is not None or self.month is not None) else 0
        n += 1 if (self.date_from or self.date_to) else 0
        n += 1 if self.text.strip() else 0
        return n

    def is_empty(self) -> bool:
        return self.active_count() == 0

    def copy(self, **changes) -> Filters:
        return replace(self, **changes)


def apply_filters(rows: list[TaskRow], f: Filters, include_archived: bool = False) -> list[TaskRow]:
    """Rows matching every active filter. Archived rows are hidden unless include_archived."""
    words = norm(f.text).split()
    out = []
    for r in rows:
        if r.archived and not include_archived:
            continue
        if any(getattr(f, k) is not None and getattr(f, k) != getattr(r, k) for k in Filters._ID_FIELDS):
            continue
        if f.year is not None or f.month is not None or f.date_from or f.date_to:
            due = parse_date(r.current_due)
            if due is None:
                continue
            if f.year is not None and due.year != f.year:
                continue
            if f.month is not None and due.month != f.month:
                continue
            if f.date_from and due < parse_date(f.date_from):
                continue
            if f.date_to and due > parse_date(f.date_to):
                continue
        if words and not _text_matches(r, words):
            continue
        out.append(r)
    return out


def _text_matches(r: TaskRow, words: list[str]) -> bool:
    hay = norm(
        " ".join(
            (
                str(r.id), r.title, r.description, r.notes, r.type_name, r.subject_name, r.subtopic_name,
                r.project_name, r.issuer_name, r.responsible_name, r.branch_name, r.department_name,
                r.group_name, r.status_name, r.priority_name,
            )
        )  # fmt: skip
    )
    return all(w in hay for w in words)


# --------------------------------------------------------------------------------------------------
# Dashboard numbers
# --------------------------------------------------------------------------------------------------


@dataclass
class Summary:
    total: int = 0
    done: int = 0
    in_progress: int = 0  # kinds in_progress + waiting + blocked: started and not finished
    not_started: int = 0
    soon: int = 0  # open tasks whose deadline is near (yellow)
    overdue: int = 0  # open tasks past their deadline (red)
    cancelled: int = 0
    completion_rate: float | None = None  # % done among non-cancelled tasks; None when there are none


def summarize(rows: list[TaskRow]) -> Summary:
    s = Summary(total=len(rows))
    for r in rows:
        k = r.status_kind
        if k == "done":
            s.done += 1
        elif k == "cancelled":
            s.cancelled += 1
        elif k == "not_started":
            s.not_started += 1
        else:
            s.in_progress += 1
        if r.deadline == DEADLINE_SOON:
            s.soon += 1
        elif r.deadline == DEADLINE_OVERDUE:
            s.overdue += 1
    counted = s.total - s.cancelled
    s.completion_rate = 100.0 * s.done / counted if counted > 0 else None
    return s


# group key -> (Hebrew label, id attribute, name attribute) of TaskRow
GROUPINGS = {
    "branch": ("ענף", "branch_id", "branch_name"),
    "department": ("מחלקה", "department_id", "department_name"),
    "group": ("קבוצה", "group_id", "group_name"),
    "responsible": ("אחראי משימה", "responsible_id", "responsible_name"),
    "issuer": ("נותן המשימה", "issuer_id", "issuer_name"),
    "type": ("סוג משימה", "type_id", "type_name"),
    "subject": ("נושא", "subject_id", "subject_name"),
    "subtopic": ("תת־נושא", "subtopic_id", "subtopic_name"),
    "project": ("פרויקט", "project_id", "project_name"),
    "status": ("סטטוס", "status_id", "status_name"),
    "priority": ("עדיפות", "priority_id", "priority_name"),
}
UNASSIGNED_LABEL = "לא מוגדר"
OTHERS_LABEL = "אחרים"


@dataclass
class Slice:
    key: int | str | None  # id of the category, None = unassigned, "others" = merged tail
    label: str
    count: int
    percent: float  # 0..100 of all rows


def distribution(rows: list[TaskRow], group_by: str, max_slices: int = 10) -> list[Slice]:
    """Task counts per category. Each task is counted exactly once (people: the primary responsible only).

    Largest first (ties by label); beyond max_slices the smallest categories are merged into 'אחרים'.
    """
    _label, id_attr, name_attr = GROUPINGS[group_by]
    counts: dict = {}
    names: dict = {}
    for r in rows:
        key = getattr(r, id_attr)
        counts[key] = counts.get(key, 0) + 1
        names[key] = getattr(r, name_attr) if key is not None else UNASSIGNED_LABEL
    total = len(rows) or 1
    items = sorted(counts, key=lambda k: (-counts[k], names[k]))
    slices = [Slice(k, names[k], counts[k], 100.0 * counts[k] / total) for k in items]
    if len(slices) > max_slices:
        head, tail = slices[: max_slices - 1], slices[max_slices - 1 :]
        n = sum(s.count for s in tail)
        slices = [*head, Slice("others", OTHERS_LABEL, n, 100.0 * n / total)]
    return slices


# --------------------------------------------------------------------------------------------------
# Urgent tasks: a transparent, ordered list of sort criteria (no scoring)
# --------------------------------------------------------------------------------------------------

URGENCY_CRITERIA = {
    "overdue": "משימות באיחור קודם",
    "priority": "עדיפות (החשובה ביותר קודם)",
    "overdue_days": "מספר ימי איחור (הרב ביותר קודם)",
    "days_left": "ימים שנותרו (הנמוך ביותר קודם)",
    "created": "תאריך יצירה (הישן ביותר קודם)",
    "status": "סטטוס (לפי סדר הסטטוסים)",
}
DEFAULT_URGENCY = ["overdue", "priority", "overdue_days", "days_left"]
DEFAULT_URGENT_LIMIT = 8
_NO_DEADLINE = 10**6


def _urgency_key(r: TaskRow, criterion: str):
    if criterion == "overdue":
        return 0 if r.deadline == DEADLINE_OVERDUE else 1
    if criterion == "priority":
        return r.priority_rank
    if criterion == "overdue_days":
        return min(r.days_left or 0, 0)  # more overdue = more negative = first; not overdue = 0
    if criterion == "days_left":
        return r.days_left if r.days_left is not None else _NO_DEADLINE
    if criterion == "created":
        return r.created_at
    if criterion == "status":
        return r.status_rank
    return 0


def urgent_tasks(rows: list[TaskRow], rules: list[str], limit: int = DEFAULT_URGENT_LIMIT) -> list[TaskRow]:
    """Unfinished tasks ordered by the user's criteria in the given order; ties are broken by task number."""
    open_rows = [r for r in rows if r.is_open]
    open_rows.sort(key=lambda r: ([_urgency_key(r, c) for c in rules], r.id))
    return open_rows[:limit]


def month_range(year: int, month: int) -> tuple[str, str]:
    """First and last ISO day of a month (convenience for the UI)."""
    first = date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    return first.isoformat(), (nxt - timedelta(days=1)).isoformat()
