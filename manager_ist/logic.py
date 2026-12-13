"""Business rules of מנהל-יסט. Pure Python: no Qt, no sqlite, no file access.

Everything the dashboard shows (cards, donut, urgent list, tables) is computed here from one list of
`TaskRow` objects, so every screen agrees by construction. The repository (repo.py) builds the rows.
"""

from __future__ import annotations

import hashlib
import hmac
import ntpath
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime

from manager_ist import cycles

# --------------------------------------------------------------------------------------------------
# Statuses and deadlines
# --------------------------------------------------------------------------------------------------

# Every editable status has one of these kinds. The kind (not the name) drives all calculations.
STATUS_KINDS = ("not_started", "waiting", "in_progress", "blocked", "done", "cancelled")
KIND_LABELS = {
    "not_started": "טרם החל",
    "waiting": "ממתין לאישור",
    "in_progress": "בתהליך",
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
DUE_LABEL = 'מועד יעד (תג"ב)'  # the name of the current due date everywhere it is shown (the owner's wording)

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


# slots: 35 attributes are more than CPython shares keys for, so without slots every row carries a 1.6 KB dict
@dataclass(slots=True)
class TaskRow:
    id: int
    title: str
    description: str = ""
    folder: str = ""
    type_id: int | None = None
    type_name: str = ""
    subject_id: int | None = None
    subject_name: str = ""
    subtopic_id: int | None = None
    subtopic_name: str = ""
    issuer_id: int | None = None
    issuer_name: str = ""
    issuer_rank: int | None = None  # the rank of the task giver (1 = the most senior); None = he has none
    enterer_id: int | None = None
    enterer_name: str = ""
    responsible_id: int | None = None
    responsible_name: str = ""
    priority_id: int | None = None
    priority_name: str = ""
    priority_rank: int = 9999  # position in the priority list: lower = more important
    status_id: int = 0
    status_name: str = ""
    status_kind: str = "not_started"
    status_rank: int = 9999  # position in the status list
    start_date: str | None = None
    original_due: str | None = None
    current_due: str | None = None
    completed_date: str | None = None
    created_at: str = ""
    archived: bool = False
    steps_done: int = 0
    steps_total: int = 0
    next_step_due: str | None = None  # the earliest due date among the steps that are not done yet
    recurring: bool = False  # the status of the task is a recurring one
    recurrence_every: int | None = None  # the cycle of a recurring task (None for any other task)
    recurrence_unit: str | None = None  # 'day' | 'week' | 'month'
    participant_ids: tuple[int, ...] = ()  # the additional participants (Repo.all_tasks fills it, not the main query)
    # derived by derive():
    progress: int = 0
    days_left: int | None = None
    deadline: str = DEADLINE_NONE

    def derive(self, today: date, warn_days: int = DEFAULT_WARN_DAYS) -> TaskRow:
        closed = self.status_kind in CLOSED_KINDS
        due = None if closed else parse_date(self.current_due)  # parsed once; a closed task never needs it
        self.progress = progress(self.steps_done, self.steps_total, self.status_kind)
        self.days_left = None if closed else days_left(due, today)
        self.deadline = deadline_state(due, self.status_kind, today, warn_days)
        return self

    @property
    def is_open(self) -> bool:
        return self.status_kind not in CLOSED_KINDS

    @property
    def recurrence_text(self) -> str:
        """'כל 2 חודשים' for a recurring task with a cycle, else ''."""
        return cycles.recurrence_text(self.recurrence_every, self.recurrence_unit)

    @property
    def deadline_label(self) -> str:
        return deadline_text(self.deadline, self.days_left, self.status_kind)


# --------------------------------------------------------------------------------------------------
# Filters (shared by the dashboard, the task table and the export)
# --------------------------------------------------------------------------------------------------

_NIQQUD = re.compile("[֑-ׇ]")
_FINALS = (("ך", "כ"), ("ם", "מ"), ("ן", "נ"), ("ף", "פ"), ("ץ", "צ"))  # final letter -> regular letter


# What Windows forbids, and the bidi marks, embeddings and isolates (those that ui.widgets.ltr adds to a shown text).
_FORBIDDEN_IN_NAMES = re.compile("[<>:\"/\\\\|?*\x00-\x1f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


PASSWORD_ROUNDS = 200_000
MIN_PASSWORD_LENGTH = 4


def hash_password(password: str, rounds: int = PASSWORD_ROUNDS) -> str:
    """'rounds$salt$hash' (PBKDF2-HMAC-SHA256, a random salt each time): what is stored instead of the password."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), rounds)
    return f"{rounds}${salt}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    """True when `password` is the one `stored` (made by hash_password) was made from; False for anything else,
    including a stored value that is damaged."""
    try:
        rounds, salt, expected = stored.split("$")
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(digest, bytes.fromhex(expected))
    except ValueError:
        return False


def safe_folder_name(title: str, limit: int = 80) -> str:
    """A Windows folder name made from a task title: forbidden characters become spaces, no trailing dots or
    spaces, no reserved device names, at most `limit` characters. Empty when nothing usable is left."""
    name = " ".join(_FORBIDDEN_IN_NAMES.sub(" ", title or "").split())[:limit].rstrip(" .")
    return f"_{name}" if name.split(".")[0].upper() in _RESERVED_NAMES else name


def path_length(path: str) -> int:
    """The length of `path` the way Windows counts it, in UTF-16 code units: a character outside the basic plane
    (an emoji) is two, which len() does not say. A lone surrogate (Windows allows one in a name) counts as one."""
    return len(path.encode("utf-16-le", "surrogatepass")) // 2


def relative_path(path: str | None) -> str:
    """`path` as a clean relative Windows path ("a\\b\\c.docx"): slashes turned into backslashes, "." parts dropped.
    "" when it is not one: empty, with a drive or a root, with a ".." part, or with a part Windows cannot name (a
    ":" would be a drive or a data stream). Nothing is looked up on disk."""
    text = (path or "").strip().replace("/", "\\")
    text = ntpath.normpath(text) if text else ""
    parts = text.split("\\")
    if text in ("", ".") or ntpath.splitdrive(text)[0] or "" in parts or ".." in parts:
        return ""
    return "" if any(_FORBIDDEN_IN_NAMES.search(part) for part in parts) else text


def clean_paths(paths: Iterable[str] | None) -> list[str]:
    """Locations of documents and folders as they are kept: stripped, blanks dropped, a location that is listed
    twice (ignoring letter case and the direction of slashes, as Windows does) kept once, in its first place.
    Nothing is looked up on disk."""
    seen: set[str] = set()
    cleaned = []
    for path in paths or ():
        path = path.strip()
        key = ntpath.normcase(path)
        if path and key not in seen:
            seen.add(key)
            cleaned.append(path)
    return cleaned


def norm(text: str) -> str:
    """Search normalisation: no niqqud, final letters folded, case-folded, single spaces."""
    text = _NIQQUD.sub("", text or "")
    for final, regular in _FINALS:  # CPython 3.12: five replace() calls are about 5x faster than one translate()
        text = text.replace(final, regular)
    return " ".join(text.casefold().split())


@dataclass
class Filters:
    """None = no restriction. Dates apply to the *current due date*; tasks without one never match a date filter."""

    responsible_id: int | None = None  # the primary responsible person only
    involved_id: int | None = None  # the responsible person OR one of the additional participants
    issuer_id: int | None = None
    enterer_id: int | None = None
    type_id: int | None = None
    subject_id: int | None = None
    subtopic_id: int | None = None
    status_id: int | None = None
    priority_id: int | None = None
    year: int | None = None
    month: int | None = None  # 1..12
    date_from: str | None = None  # ISO, inclusive
    date_to: str | None = None  # ISO, inclusive
    title: str = ""  # part of the task name
    text: str = ""  # words that may be anywhere in the task (the search box in the header)

    _ID_FIELDS = (
        "responsible_id", "issuer_id", "enterer_id", "type_id", "subject_id", "subtopic_id", "status_id",
        "priority_id",
    )  # fmt: skip  (each equals the same-named column of the task; `involved_id` is checked by itself)

    def active_count(self) -> int:
        """How many filters are set (year+month count as one, the date range as one)."""
        n = sum(1 for f in (*self._ID_FIELDS, "involved_id") if getattr(self, f) is not None)
        n += 1 if (self.year is not None or self.month is not None) else 0
        n += 1 if (self.date_from or self.date_to) else 0
        n += 1 if self.title.strip() else 0
        n += 1 if self.text.strip() else 0
        return n

    def copy(self, **changes) -> Filters:
        return replace(self, **changes)


def apply_filters(rows: list[TaskRow], f: Filters, include_archived: bool = False) -> list[TaskRow]:
    """Rows matching every active filter. Archived rows are hidden unless include_archived."""
    words = norm(f.text).split()
    title_words = norm(f.title).split()
    out = []
    for r in rows:
        if r.archived and not include_archived:
            continue
        if any(getattr(f, k) is not None and getattr(f, k) != getattr(r, k) for k in Filters._ID_FIELDS):
            continue
        if f.involved_id is not None and f.involved_id not in (r.responsible_id, *r.participant_ids):
            continue
        if title_words and not all(w in norm(r.title) for w in title_words):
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
                str(r.id), r.title, r.description, r.type_name, r.subject_name, r.subtopic_name,
                r.issuer_name, r.enterer_name, r.responsible_name, r.status_name, r.priority_name,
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
    soon: int = 0  # open tasks whose deadline is near (orange)
    overdue: int = 0  # open tasks past their deadline (red)
    cancelled: int = 0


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
    return s


# group key -> (Hebrew label, id attribute, name attribute) of TaskRow
GROUPINGS = {
    "responsible": ("אחראי משימה", "responsible_id", "responsible_name"),
    "issuer": ("נותן המשימה", "issuer_id", "issuer_name"),
    "enterer": ("מזין המשימה", "enterer_id", "enterer_name"),
    "type": ("סוג משימה", "type_id", "type_name"),
    "subject": ("נושא", "subject_id", "subject_name"),
    "subtopic": ("תת־נושא", "subtopic_id", "subtopic_name"),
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
    "issuer_rank": "דרגת נותן המשימה (הבכיר ביותר קודם)",
    "overdue_days": "מספר ימי איחור (הרב ביותר קודם)",
    "days_left": "ימים שנותרו (הנמוך ביותר קודם)",
    "created": "תאריך יצירה (הישן ביותר קודם)",
    "status": "סטטוס (לפי סדר הסטטוסים)",
}
# What a NEW workspace starts with. A workspace made earlier keeps the rules its user stored (the settings page
# offers the rank as one more rule to switch on); only rules that were still the old defaults get the rank, once,
# by the upgrade to version 6 (db._UPGRADES).
DEFAULT_URGENCY = ["overdue", "priority", "issuer_rank", "overdue_days", "days_left"]
DEFAULT_URGENT_LIMIT = 8
_NO_DEADLINE = 10**6
_NO_RANK = 10**6  # the sort value of a task giver who has no rank: after every ranked one


def issuer_rank_key(r: TaskRow) -> int:
    """The rank of the task's giver as a sort key: 1 (most senior) first, equal ranks tie, no rank last."""
    return _NO_RANK if r.issuer_rank is None else r.issuer_rank


def _urgency_key(r: TaskRow, criterion: str):
    if criterion == "overdue":
        return 0 if r.deadline == DEADLINE_OVERDUE else 1
    if criterion == "priority":
        return r.priority_rank
    if criterion == "issuer_rank":
        return issuer_rank_key(r)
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

