"""Excel files: exporting tasks, refreshing the workspace workbook, the import template, and importing.

No Qt in this module. `write_tasks_workbook`, `tasks_workbook_bytes`, `refresh_workbook`, `write_tasks_template` and
`read_workbook` only touch files and may run in a worker thread; `export_rows`, `validate_rows` and `commit_import` use
the repository and belong on the GUI thread.

Import flow: read_workbook -> auto_map (the user may change the mapping) -> validate_rows (nothing is written) ->
the user approves the preview -> commit_import (one transaction; existing tasks are never changed).
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from manager_ist import APP_NAME, cycles, db, logic
from manager_ist.repo import LOOKUPS, Repo, UserError
from manager_ist.workspace import Workspace

if TYPE_CHECKING:
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill

# openpyxl takes a quarter of a second to import (more on a slow PC), so each function that needs it imports it when it
# first runs: the first workbook is written or read in a worker thread, and neither starting the program nor opening
# a workspace pays for it.

TASKS_SHEET, SUMMARY_SHEET = "משימות", "סיכום"
INSTRUCTIONS_SHEET = "הוראות"
DONE_MARK = "✓"  # a step line that starts with it is a completed step
DUE_WORD, DONE_WORD = "יעד", "בוצע"  # a step line may end with its dates: "(יעד 20/06/2026, בוצע 15/06/2026)"
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 500 * 1024 * 1024  # what the xlsx may expand to (a zip bomb stays small on disk)
MAX_ROWS = 50_000
MAX_CELL_CHARS = 32_767  # Excel's limit for one cell

# (key, Hebrew header) in column order. The keys also name the fields of an import.
TASK_COLUMNS = [
    ("id", "מספר משימה"), ("title", "שם המשימה"), ("description", "תיאור"), ("type", "סוג משימה"),
    ("subject", "נושא"), ("subtopic", "תת־נושא"), ("issuer", "נותן המשימה"),
    ("enterer", "מזין המשימה"), ("responsible", "אחראי משימה"), ("participants", "משתתפים נוספים"),
    ("start", "תאריך התחלה"), ("original_due", "מועד יעד מקורי"), ("current_due", logic.DUE_LABEL),
    ("completed", "תאריך השלמה"), ("priority", "עדיפות"), ("status", "סטטוס"), ("cycle", "כל כמה זמן"),
    ("progress", "התקדמות"), ("steps", "שלבי ביצוע"), ("deadline", "מצב מועד יעד"), ("folder", "תיקייה"), ("archived", "בארכיון"),
]  # fmt: skip
LABEL = dict(TASK_COLUMNS)
_NOT_IMPORTED = ("id", "progress", "deadline", "archived")  # numbers and values the application computes
IMPORT_FIELDS = [(key, header) for key, header in TASK_COLUMNS if key not in _NOT_IMPORTED]
# What files exported by earlier versions say: the old name of the current due date still finds its column. The
# columns that left the program (project, received date, notes) match no field, so their cells are ignored.
_OLD_HEADERS = {"מועד יעד נוכחי": "current_due"}

# import key -> task column of the dates
_DATE_COLUMNS = {
    "start": "start_date", "original_due": "original_due", "current_due": "current_due", "completed": "completed_date",
}  # fmt: skip
# import key -> (lookup table, task column). Status and priority must exist; the others are created.
_NAME_FIELDS = {
    "type": ("task_type", "type_id"), "subject": ("subject", "subject_id"),
    "issuer": ("person", "issuer_id"), "enterer": ("person", "enterer_id"),
    "responsible": ("person", "responsible_id"),
    "priority": ("priority", "priority_id"), "status": ("status", "status_id"),
}  # fmt: skip
_MUST_EXIST = ("priority", "status")

DEADLINE_STATE_LABELS = {**logic.DEADLINE_LABELS, logic.DEADLINE_CLOSED: "הושלמה או בוטלה"}
_DEADLINE_ORDER = (logic.DEADLINE_OVERDUE, logic.DEADLINE_SOON, logic.DEADLINE_OK, logic.DEADLINE_NONE,
                   logic.DEADLINE_CLOSED)  # fmt: skip
_DAY_TEXT = r"([0-9][0-9./-]*)"  # what is written after the word: a date (or something that was meant to be one)
_STEP_DATES = re.compile(rf"\s*\((?:{DUE_WORD} {_DAY_TEXT})?(?:,\s*)?(?:{DONE_WORD} {_DAY_TEXT})?\)$")
# a title that ends in "(בוצע חלקית)" or "(יעד 5 ימים)" is a title: only digits and date marks after the word are dates
_WIDTHS = {"id": 10, "title": 36, "description": 40, "steps": 40, "folder": 30, "subtopic": 20, "current_due": 20}
_WRAPPED = ("title", "description", "steps")
_DATE_FORMAT = "dd/mm/yyyy"
_UNWRITABLE = re.compile("[\ufffe\uffff\ud800-\udfff]")  # not characters: a file with one of them cannot be read back


class WorkbookLocked(UserError):
    """The file cannot be replaced right now (usually: it is open in Excel). Nothing was changed."""


class WorkbookModifiedExternally(UserError):
    """The workbook was changed outside the application since we last wrote it. Nothing was overwritten."""


# ----- Writing -----


@cache
def _header_fill() -> PatternFill:
    from openpyxl.styles import PatternFill

    return PatternFill("solid", fgColor="E6E8FB")


def _set_text(cell, value: str) -> None:
    """Store text that Excel can never take for a formula, even when it starts with = + - or @."""
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    cell.value = _UNWRITABLE.sub("", ILLEGAL_CHARACTERS_RE.sub("", value))[:MAX_CELL_CHARS]
    cell.data_type = "s"


def _step_line(title: str, done: bool, due: str | None, done_on: str | None) -> str:
    """A line of the steps cell: the title, with a tick before a done step and its dates after it."""
    dates = [f"{DUE_WORD} {logic.fmt_date(due)}"] if due else []
    if done and done_on:
        dates.append(f"{DONE_WORD} {logic.fmt_date(done_on)}")
    return (f"{DONE_MARK} " if done else "") + title + (f" ({', '.join(dates)})" if dates else "")


def export_rows(repo: Repo, rows: list[logic.TaskRow]) -> list[dict]:
    """The rows as plain dicts keyed by TASK_COLUMNS, ready for write_tasks_workbook (GUI thread)."""
    people = {p["id"]: p["name"] for p in repo.list_people(include_archived=True)}
    work = repo.task_work_steps()  # one query, not one per task (the participants came with the rows)
    out = []
    for r in rows:
        steps = [_step_line(*step) for step in work.get(r.id, [])]
        out.append({
            "id": r.id, "title": r.title, "description": r.description, "type": r.type_name,
            "subject": r.subject_name, "subtopic": r.subtopic_name, "issuer": r.issuer_name,
            "enterer": r.enterer_name, "responsible": r.responsible_name,
            "participants": "; ".join(people[i] for i in r.participant_ids),
            "start": logic.parse_date(r.start_date),
            "original_due": logic.parse_date(r.original_due), "current_due": logic.parse_date(r.current_due),
            "completed": logic.parse_date(r.completed_date), "priority": r.priority_name,
            "status": r.status_name, "cycle": r.recurrence_text, "progress": r.progress / 100, "steps": "\n".join(steps),
            "deadline": DEADLINE_STATE_LABELS[r.deadline], "folder": r.folder,
            "archived": "כן" if r.archived else "",
        })  # fmt: skip
    return out


def _put(cell, key: str, value) -> None:
    if value is None or value == "":
        return
    if key in _DATE_COLUMNS:
        cell.value = value
        cell.number_format = _DATE_FORMAT
    elif key == "progress":
        cell.value = value
        cell.number_format = "0%"
    elif key == "id":
        cell.value = value
    else:
        _set_text(cell, str(value))
        if key in _WRAPPED:
            from openpyxl.styles import Alignment

            cell.alignment = Alignment(wrap_text=True, vertical="top")


def _fill_table(ws, columns: list[tuple[str, str]], rows: list[dict], first_row: int = 1) -> None:
    """A right-to-left sheet: bold shaded frozen header (on row `first_row`; the rows above it are the caller's),
    autofilter, widths, then one line per row."""
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    ws.sheet_view.rightToLeft = True
    for col, (key, header) in enumerate(columns, start=1):
        cell = ws.cell(first_row, col, header)
        cell.font = Font(bold=True)
        cell.fill = _header_fill()
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(col)].width = _WIDTHS.get(key, 16)
    for line, row in enumerate(rows, start=first_row + 1):
        for col, (key, _header) in enumerate(columns, start=1):
            _put(ws.cell(line, col), key, row.get(key))
    ws.freeze_panes = f"A{first_row + 1}"
    ws.auto_filter.ref = f"A{first_row}:{get_column_letter(len(columns))}{first_row + len(rows)}"


def _fill_summary(ws, rows: list[dict]) -> None:
    """Counts of the active (not archived) tasks by status and by deadline state."""
    from openpyxl.styles import Font

    ws.sheet_view.rightToLeft = True
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 30, 16
    active = [r for r in rows if not r["archived"]]
    by_status = Counter(r["status"] for r in active)
    by_deadline = Counter(r["deadline"] for r in active)
    blocks = [
        (f"סיכום משימות (רוענן {datetime.now():%d/%m/%Y %H:%M})",
         [("משימות פעילות", len(active)), ("משימות בארכיון", len(rows) - len(active))]),
        ("לפי סטטוס", sorted(by_status.items(), key=lambda item: (-item[1], item[0]))),
        ("לפי מצב מועד יעד",
         [(DEADLINE_STATE_LABELS[s], by_deadline[DEADLINE_STATE_LABELS[s]]) for s in _DEADLINE_ORDER]),
    ]  # fmt: skip
    line = 1
    for title, entries in blocks:
        _set_text(ws.cell(line, 1), title)
        ws.cell(line, 1).font = Font(bold=True)
        ws.cell(line, 1).fill = ws.cell(line, 2).fill = _header_fill()
        for label, count in entries:
            line += 1
            _set_text(ws.cell(line, 1), label)
            ws.cell(line, 2, count)
        line += 2


def _save(wb: Workbook, path: Path | str) -> None:
    """Write `<file>.partial` and rename it over the target: a failure never leaves a half-written workbook."""
    target = Path(path)
    partial = target.with_name(target.name + ".partial")
    try:
        wb.save(partial)
        os.replace(partial, target)
    except PermissionError as e:
        raise WorkbookLocked("הקובץ פתוח ב־Excel או חסום לכתיבה. סגרו אותו ונסו שוב") from e
    except OSError as e:
        raise UserError("לא ניתן לכתוב את הקובץ. ודאו שהתיקייה קיימת ושיש מקום פנוי בדיסק") from e
    finally:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)


def _tasks_workbook(rows: list[dict]) -> Workbook:
    from openpyxl import Workbook

    wb = Workbook()
    wb.properties.creator = APP_NAME
    wb.active.title = TASKS_SHEET
    _fill_table(wb.active, TASK_COLUMNS, rows)
    _fill_summary(wb.create_sheet(SUMMARY_SHEET), rows)
    return wb


def write_tasks_workbook(path: Path | str, rows: list[dict]) -> None:
    """Write the sheets 'משימות' and 'סיכום'. Pure file work, safe in a worker thread.

    Raises WorkbookLocked when the target cannot be replaced (open in Excel); the old file is then untouched.
    """
    _save(_tasks_workbook(rows), path)


def tasks_workbook_bytes(rows: list[dict]) -> bytes:
    """The very workbook `write_tasks_workbook` writes, as the bytes of the file, for a message attachment (the
    receiver can import it). Writes no file; safe in a worker thread."""
    buffer = io.BytesIO()
    _tasks_workbook(rows).save(buffer)
    return buffer.getvalue()


def _signature(path: Path) -> str | None:
    """Size and modification time of the file (None when it does not exist): detects changes made elsewhere."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return f"{info.st_size}:{info.st_mtime_ns}"


def refresh_workbook(ws: Workspace, rows: list[dict], overwrite: bool = False) -> None:
    """Rewrite the workspace workbook from `rows` and record that it is up to date.

    Refuses with WorkbookModifiedExternally when the file exists but is not the one we wrote last (unless
    `overwrite`); with WorkbookLocked when it is open in Excel. Neither changes the file or the stale flag.
    """
    state = ws.prefs["workbook"]
    current = _signature(ws.workbook_path)
    if current is not None and current != state["signature"] and not overwrite:
        raise WorkbookModifiedExternally("החוברת שונתה מחוץ ליישום מאז הרענון האחרון")
    write_tasks_workbook(ws.workbook_path, rows)
    state["signature"] = _signature(ws.workbook_path)
    state["refreshed_at"] = datetime.now().replace(microsecond=0).isoformat()
    state["stale"] = False
    ws.save_prefs()


# ----- The templates -----


def _column_help() -> list[str]:
    """What the columns of the 'משימות' sheet take, one line per kind of field (not one per column)."""
    return [
        "שם המשימה: חובה. כל שאר העמודות אופציונליות.",
        "סוג משימה, נושא: שמות.",
        "תת־נושא: חייב להופיע יחד עם נושא (אלא אם יש בסביבת העבודה נושא אחד שכבר מכיל אותו).",
        "נותן המשימה, מזין המשימה, אחראי משימה: שם של אדם.",
        "משתתפים נוספים: שמות מופרדים בנקודה־פסיק (;).",
        f"תאריך התחלה, מועד יעד מקורי, {logic.DUE_LABEL}, תאריך השלמה: תאריך של Excel או 31/12/2026. "
        f"אם מועד היעד המקורי ריק יילקח {logic.DUE_LABEL}; אם תאריך ההשלמה ריק בסטטוס הושלם יירשם תאריך הייבוא.",
        "עדיפות, סטטוס: רק שמות מהרשימות שלמעלה.",
        "כל כמה זמן: רק למשימה בסטטוס מחזורי, ובה חובה: כל יום, כל שבוע, כל חודש, כל 3 ימים, כל 2 שבועות, "
        "כל 6 חודשים (מספר בין 1 ל־3650).",
        "שלבי ביצוע: שלב בכל שורה בתוך התא (Alt+Enter). שלב שהושלם מתחיל ב־✓ ורווח. בסוף השורה אפשר לכתוב "
        "תאריכים בסוגריים: (יעד 20/06/2026) או (יעד 20/06/2026, בוצע 15/06/2026); תאריך ביצוע רק לשלב שהושלם.",
        "תיאור: טקסט חופשי. תיקייה: נתיב מלא של תיקייה המשויכת למשימה.",
    ]


def _list_rules(statuses: list[str] | None, priorities: list[str] | None) -> list[str]:
    """The rules about the lists of the workspace. `statuses` and `priorities` default to those of a new workspace."""
    statuses = [*logic.KIND_LABELS.values(), db.RECURRING_STATUS] if statuses is None else statuses
    priorities = list(db.DEFAULT_PRIORITIES) if priorities is None else priorities
    priority_rule = (
        f"• עדיפות: {', '.join(priorities)}. תא ריק משמעותו ללא עדיפות. שם אחר יסמן את השורה כשגויה."
        if priorities else "• עדיפות: אין עדיפויות פעילות בסביבת העבודה, ולכן יש להשאיר את העמודה ריקה."
    )
    return [
        f"• סטטוס: {', '.join(statuses)}. תא ריק משמעותו הסטטוס הראשוני. שם אחר יסמן את השורה כשגויה.",
        priority_rule,
        "• הרשימות לפי סביבת העבודה שבה נוצרה התבנית; בסביבה אחרת יש להשתמש בשמות שהוגדרו בה.",
        "• אנשים, סוגי משימות, נושאים ותתי־נושאים שעוד לא קיימים ייווצרו לפי השמות שכתבתם.",
    ]


def _write_template(path: Path | str, lines: list[str]) -> None:
    """Write a workbook: the sheet 'הוראות' (one line per row; a line that ends with ':' is a heading), then the
    sheet 'משימות' with the headers of IMPORT_FIELDS only."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    wb = Workbook()
    wb.properties.creator = APP_NAME
    notes = wb.active
    notes.title = INSTRUCTIONS_SHEET
    notes.sheet_view.rightToLeft = True
    notes.column_dimensions["A"].width = 120
    for number, text in enumerate(lines, start=1):
        cell = notes.cell(number, 1)
        _set_text(cell, text)
        cell.font = Font(bold=text.endswith(":"), size=14 if number == 1 else 11)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    _fill_table(wb.create_sheet(TASKS_SHEET), IMPORT_FIELDS, [])
    _save(wb, path)


def write_tasks_template(
    path: Path | str, statuses: list[str] | None = None, priorities: list[str] | None = None
) -> None:
    """Write the documented template of a task list: sheets 'הוראות' and 'משימות' (headers only, one column per
    imported field in the order of IMPORT_FIELDS).

    `statuses` and `priorities` are the names to list as valid; they default to those of a new workspace.
    """
    lines = [
        f"תבנית לייבוא רשימת משימות ל{APP_NAME}",
        "",
        "איך ממלאים:",
        f'1. בגיליון "{TASKS_SHEET}" כתבו משימה אחת בכל שורה. אין לשנות את שורת הכותרות.',
        '2. שמרו את הקובץ. בתוכנה, בתוך סביבת עבודה פתוחה, בחרו בכפתור "הוספת משימה" או בתפריט "ייבוא" את '
        '"העלאת רשימת משימות מקובץ Excel". לפני שמשהו נשמר תוצג תצוגה מקדימה עם בדיקת תקינות, ויידרש אישור שלכם.',
        "",
        "כללים:",
        *_list_rules(statuses, priorities),
        "• שורה שיש בה שגיאה (למשל שם משימה חסר, תאריך שגוי, שם סטטוס או עדיפות שאינו ברשימה, או שם של פריט "
        "שנמצא בארכיון) תסומן בתצוגה המקדימה ולא תיובא. אפשר לתקן את הקובץ ולייבא שוב.",
        f"• משימה שכבר קיימת (אותו שם, אחראי ו{logic.DUE_LABEL}; גם משימה בארכיון) או שורה שחוזרת בקובץ עצמו "
        "תסומן ככפילות ותדולג, אלא אם תבחרו בתצוגה המקדימה לייבא גם כפילויות. הייבוא לעולם אינו משנה או מוחק "
        "משימות קיימות.",
        f'• קובץ שיוצא מגרסה קודמת של התוכנה נקלט גם הוא: הכותרת ״מועד יעד נוכחי״ מזוהה כ{logic.DUE_LABEL}, '
        "ועמודות שאינן בשימוש עוד (פרויקט, תאריך קבלה והערות) מתעלמים מהן.",
        "",
        f'עמודות הגיליון "{TASKS_SHEET}":',
        *_column_help(),
    ]
    _write_template(path, lines)


# ----- Reading -----


def _text(value) -> str:
    """A cell as plain text: dates as dd/mm/yyyy, whole numbers without '.0', nothing as ''."""
    if value is None:
        return ""
    if isinstance(value, date):
        return logic.fmt_date(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _read_sheet(sheet) -> tuple[list[str], list[list]]:
    sheet.reset_dimensions()  # some programs write a wrong size, and read-only mode would trust it
    headers: list[str] = []
    rows: list[list] = []
    for number, cells in enumerate(sheet.iter_rows(values_only=True), start=1):
        row = [None if isinstance(c, str) and not c.strip() else c for c in cells]
        while row and row[-1] is None:
            row.pop()
        if number == 1:
            headers = [_text(c) for c in row]
        elif row:
            if number > MAX_ROWS + 1:
                raise UserError(f"בקובץ יש יותר מ־{MAX_ROWS:,} שורות. יש לפצל אותו לכמה קבצים")
            rows.extend([] for _ in range(number - 2 - len(rows)))  # empty rows keep their place
            rows.append(row)
    return headers, rows


def read_workbook(path: Path | str) -> dict[str, tuple[list[str], list[list]]]:
    """Every sheet as (headers, rows). Row 1 holds the headers; `rows[i]` is row i + 2 of the sheet.

    Empty rows inside the data are `[]` (so the numbers of the other rows match Excel), trailing empty rows are
    dropped, whitespace-only cells are None. Refuses files over 50 MB or 50,000 rows and anything that is not a
    readable xlsx, always with a Hebrew UserError. Reads data only (no formulas are evaluated), without XML
    entity expansion (defusedxml). Safe in a worker thread.
    """
    from openpyxl import load_workbook

    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            raise UserError("הקובץ גדול מדי (מעל 50 מגה־בייט)")
        with zipfile.ZipFile(path) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_UNPACKED_BYTES:
                raise UserError("הקובץ גדול מדי: התוכן שלו תופס יותר מדי מקום אחרי הפתיחה")
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            return {sheet.title: _read_sheet(sheet) for sheet in book.worksheets}
        finally:
            book.close()
    except UserError:
        raise
    except FileNotFoundError as e:
        raise UserError("הקובץ לא נמצא") from e
    except PermissionError as e:
        raise UserError("אין הרשאה לקרוא את הקובץ, או שהוא נעול על ידי תוכנה אחרת") from e
    except Exception as e:  # any parser failure means "not a readable xlsx"
        raise UserError("לא ניתן לקרוא את הקובץ. ודאו שזה קובץ Excel בפורמט xlsx ושאינו פגום") from e


def _header_key(header: str) -> str:
    """Header text for matching: logic.norm, without dashes (תת־נושא = תת-נושא), quotation marks (תג"ב = תג״ב) and
    invisible direction marks."""
    return re.sub("[-–־\"״\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", logic.norm(header))


def auto_map(headers: list[str]) -> dict[str, int | None]:
    """Field key -> index of the column whose header is that field's Hebrew name (None when there is none).

    Matching is exact after logic.norm; when a header appears twice, the first column wins.
    """
    by_header = {_header_key(header): key for header, key in _OLD_HEADERS.items()}
    by_header |= {_header_key(header): key for key, header in IMPORT_FIELDS}
    mapping: dict[str, int | None] = dict.fromkeys((key for key, _ in IMPORT_FIELDS))
    for index, header in enumerate(headers):
        key = by_header.get(_header_key(header))
        if key and mapping[key] is None:
            mapping[key] = index
    return mapping


# ----- Checking rows before anything is written -----


@dataclass
class RowResult:
    """One checked row of the file."""

    row: int  # row number in the file (1 is the header row)
    values: dict  # cleaned fields by key: texts, names, ISO dates, participants [name], steps [{title, done}]
    status: str = "ok"  # ok | error | duplicate
    messages: list[str] = field(default_factory=list)  # Hebrew, one per problem
    creates: list[tuple[str, str]] = field(default_factory=list)  # (lookup table, name) importing would create


@dataclass
class ImportSummary:
    created_tasks: int = 0
    skipped_duplicates: int = 0
    skipped_errors: int = 0
    created_lookups: dict[str, list[str]] = field(default_factory=dict)  # lookup table -> names created


def _by_name(items: list[dict]) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for item in items:
        index.setdefault(logic.norm(item["name"]), item)
    return index


class _Lookups:
    """The existing lookup items by normalised name (archived ones too), and what an import creates in them."""

    def __init__(self, repo: Repo):
        self.repo = repo
        self.created: dict[str, list[str]] = {}
        self.items = {table: _by_name(repo.list_items(table, include_archived=True)) for table in LOOKUPS}
        self.items["person"] = _by_name(repo.list_people(include_archived=True))
        self.default = next((s for s in repo.list_items("status") if s["kind"] == "not_started"), None)
        self.default_status = self.default["id"] if self.default else None
        self.subject_names = {s["id"]: s["name"] for s in repo.list_items("subject", include_archived=True)}
        self.subtopics = {
            (logic.norm(self.subject_names[s["subject_id"]]), logic.norm(s["name"])): s
            for s in repo.list_subtopics(include_archived=True)
        }

    def find(self, table: str, name: str) -> dict | None:
        return self.items[table].get(logic.norm(name))

    def subtopic(self, subject: str, name: str) -> dict | None:
        return self.subtopics.get((logic.norm(subject), logic.norm(name)))

    def owners_of(self, subtopic: str) -> list[str]:
        """Names of the subjects that already have a subtopic with this name."""
        wanted = logic.norm(subtopic)
        return [self.subject_names[s["subject_id"]] for (_, name), s in self.subtopics.items() if name == wanted]

    def ensure(self, table: str, name: str) -> int:
        """The id of the item, created (inside the caller's transaction) when it does not exist yet."""
        item = self.find(table, name)
        if item is None:
            if table == "person":
                item_id = self.repo.add_person(name)
            else:
                item_id = self.repo.add_item(table, name)
            item = self.items[table][logic.norm(name)] = {"id": item_id, "name": name}
            self.created.setdefault(table, []).append(name)
        return item["id"]

    def ensure_subtopic(self, subject: str, name: str) -> int:
        item = self.subtopic(subject, name)
        if item is None:
            item_id = self.repo.add_subtopic(self.ensure("subject", subject), name)
            item = self.subtopics[(logic.norm(subject), logic.norm(name))] = {"id": item_id}
            self.created.setdefault("subtopic", []).append(f"{subject} / {name}")
        return item["id"]


def _split_names(text: str) -> list[str]:
    """Names separated by ; or line breaks, each once."""
    names: dict[str, str] = {}
    for part in re.split(r"[;\n]", text):
        name = " ".join(part.split())
        if name:
            names.setdefault(logic.norm(name), name)
    return list(names.values())


def _parse_steps(text: str, problems: list[str]) -> list[dict]:
    """The steps of the cell: a line each, a tick before a done step, dates at its end (see `_step_line`). A date
    that is not one, or a done date on a step that is not done, is a problem of the row."""
    steps = []
    for line in text.splitlines():
        line = line.strip()
        done = line.startswith(DONE_MARK)
        title = line[len(DONE_MARK) :].strip() if done else line
        written = _STEP_DATES.search(title)
        if written and (written[1] or written[2]):
            title = title[: written.start()].strip()
        else:
            written = None
        if not title:
            continue
        days = [None, None]
        for place, label in ((1, DUE_WORD), (2, DONE_WORD)):
            if written and written[place]:
                days[place - 1] = logic.iso(written[place].strip())
                if days[place - 1] is None:
                    problems.append(f'שלב "{title}": {label} {written[place].strip()} אינו תאריך תקין (למשל 31/12/2026)')
        if days[1] and not done:
            problems.append(f'שלב "{title}": תאריך ביצוע בלי ✓ בתחילת השורה')
        steps.append({"title": title, "done": done, "due_date": days[0], "done_date": days[1]})
    return steps


def _check_row(known: _Lookups, mapping: dict, cells: list, number: int) -> RowResult:
    """Clean one row and list every problem in it (and the lookup items it would create)."""

    def cell(key: str):
        index = mapping.get(key)
        return cells[index] if index is not None and index < len(cells) else None

    result = RowResult(number, {})
    values, problems = result.values, result.messages

    def use(key: str, table: str, name: str) -> None:
        item = known.find(table, name)
        if item is None and table in _MUST_EXIST:
            problems.append(f'{LABEL[key]}: "{name}" אינו קיים בסביבת העבודה (אפשר להוסיפו בהגדרות)')
        elif item is None:
            result.creates.append((table, name))
        elif item.get("archived"):
            problems.append(f'{LABEL[key]}: "{name}" נמצא בארכיון ולכן אי אפשר להשתמש בו')

    values["title"] = _text(cell("title"))
    if not values["title"]:
        problems.append("שם המשימה חסר")
    for key in ("description", "folder"):
        values[key] = _text(cell(key))
    for key in _DATE_COLUMNS:
        values[key] = logic.iso(cell(key))
        if _text(cell(key)) and values[key] is None:
            problems.append(f'{LABEL[key]}: "{_text(cell(key))}" אינו תאריך תקין (למשל 31/12/2026)')
    for key, (table, _column) in _NAME_FIELDS.items():
        name = " ".join(_text(cell(key)).split())
        values[key] = name
        if name:
            use(key, table, name)
    values["participants"] = _split_names(_text(cell("participants")))
    for name in values["participants"]:
        use("participants", "person", name)
    values["steps"] = _parse_steps(_text(cell("steps")), problems)
    _check_cycle(known, result, _text(cell("cycle")))
    _check_subtopic(known, result, " ".join(_text(cell("subtopic")).split()), use)
    if problems:
        result.status = "error"
    return result


def _check_cycle(known: _Lookups, result: RowResult, text: str) -> None:
    """"כל כמה זמן" belongs to a recurring status: it is needed there, and it is a mistake anywhere else (the cell
    is not dropped without a word)."""
    values, problems = result.values, result.messages
    status = known.find("status", values["status"]) if values["status"] else known.default
    recurring = bool(status and status["recurring"])
    values["cycle"] = " ".join(text.split())
    cycle = cycles.parse_text(text) if text else None
    values["recurrence_every"], values["recurrence_unit"] = cycle or (None, None)
    if text and cycle is None:
        problems.append(f'{LABEL["cycle"]}: "{values["cycle"]}" אינו תקין (למשל: כל שבוע, כל 2 חודשים)')
    elif recurring and cycle is None:
        problems.append(f'הסטטוס "{status["name"]}" הוא מחזורי, ולכן חובה למלא "{LABEL["cycle"]}"')
    elif cycle is not None and not recurring:
        problems.append(f'{LABEL["cycle"]}: אפשר למלא רק למשימה בסטטוס מחזורי')


def _check_subtopic(known: _Lookups, result: RowResult, name: str, use) -> None:
    """A subtopic belongs to a subject: take it from the row, or from the one subject that already has it."""
    values, problems = result.values, result.messages
    values["subtopic"] = name
    if not name:
        return
    if not values["subject"]:
        owners = known.owners_of(name)
        if len(owners) != 1:
            problems.append(
                f'{LABEL["subtopic"]}: "{name}" '
                + ("קיים בכמה נושאים, יש לציין את הנושא" if owners else "אינו קיים, ויש לציין לאיזה נושא הוא שייך")
            )
            return
        values["subject"] = owners[0]
        use("subject", "subject", owners[0])
    item = known.subtopic(values["subject"], name)
    if item is None:
        result.creates.append(("subtopic", f"{values['subject']} / {name}"))
    elif item["archived"]:
        problems.append(f'{LABEL["subtopic"]}: "{name}" נמצא בארכיון ולכן אי אפשר להשתמש בו')


def _duplicate_key(title: str, responsible: str, due: str | None) -> tuple:
    return logic.norm(title), logic.norm(responsible), due or ""


def validate_rows(repo: Repo, mapping: dict[str, int | None], rows: list[list]) -> list[RowResult]:
    """Check every row of a read sheet (`rows[i]` is file row i + 2) without writing anything.

    Rules: a title is required; dates must be real dates (Excel dates, 2026-12-31 or 31/12/2026); status and
    priority names must exist (an empty status means the first 'not started' status, an empty priority none);
    other names that do not exist are created at commit; archived items cannot be used. A row is a duplicate when
    a task of the workspace (archived ones too, so re-importing the workbook cannot bring them back), or an
    earlier valid row of the file, has the same title, responsible and current due date.
    Rows that are completely empty are skipped.
    """
    known = _Lookups(repo)
    # key -> 0 for a task of the workspace, -1 when that task is archived, else the number of the earlier row
    seen = {
        _duplicate_key(title, responsible, due): -1 if archived else 0
        for title, responsible, due, archived in repo.duplicate_keys()
    }
    used_columns = {i for i in mapping.values() if i is not None}
    results = []
    for index, cells in enumerate(rows):
        if not any(_text(cells[i]) for i in used_columns if i < len(cells)):
            continue
        result = _check_row(known, mapping, cells, index + 2)
        if result.status == "ok":
            v = result.values
            key = _duplicate_key(v["title"], v["responsible"], v["current_due"])
            if key in seen:
                result.status = "duplicate"
                where = {0: "כבר קיימת בסביבת העבודה", -1: "כבר קיימת בסביבת העבודה (בארכיון)"}.get(
                    seen[key], f"מופיעה כבר בשורה {seen[key]} של הקובץ"
                )
                result.messages.append(f"כפילות: משימה עם אותו שם, אחראי ו{logic.DUE_LABEL} {where}")
            else:
                seen[key] = result.row
        results.append(result)
    return results


def _to_import(results: list[RowResult], duplicates: str) -> list[RowResult]:
    return [r for r in results if r.status == "ok" or (r.status == "duplicate" and duplicates == "import")]


def planned_lookups(results: list[RowResult], duplicates: str = "skip") -> dict[str, list[str]]:
    """The lookup items (lookup table -> names, each once) that importing these results would create."""
    planned: dict[str, dict[str, str]] = {}
    for r in _to_import(results, duplicates):
        for table, name in r.creates:
            planned.setdefault(table, {}).setdefault(logic.norm(name), name)
    return {table: list(names.values()) for table, names in planned.items()}


# ----- Writing the approved rows -----


def _task_record(known: _Lookups, v: dict) -> tuple[dict, list[int], list[dict]]:
    """The arguments of Repo.save_task for one checked row (missing lookup items are created)."""
    data = {key: v[key] for key in ("title", "description", "folder")}
    for key, column in _DATE_COLUMNS.items():
        data[column] = v[key]
    for key, (table, column) in _NAME_FIELDS.items():
        if not v[key]:
            data[column] = None
        elif table in _MUST_EXIST:
            item = known.find(table, v[key])
            if item is None:
                raise UserError(f'{LABEL[key]}: "{v[key]}" אינו קיים בסביבת העבודה')
            data[column] = item["id"]
        else:
            data[column] = known.ensure(table, v[key])
    data["subtopic_id"] = known.ensure_subtopic(v["subject"], v["subtopic"]) if v["subtopic"] else None
    data["recurrence_every"], data["recurrence_unit"] = v["recurrence_every"], v["recurrence_unit"]
    if not v["status"]:
        data["status_id"] = known.default_status  # None: the repository picks the first active status
    return data, [known.ensure("person", name) for name in v["participants"]], v["steps"]


def commit_import(
    repo: Repo, results: list[RowResult], duplicates: str = "skip", enterer_id: int | None = None
) -> ImportSummary:
    """Create the tasks of the valid rows (and the duplicates when `duplicates` is 'import') in ONE transaction.

    Missing people, types, subjects and subtopics are created from their names. A row with no "מזין המשימה" gets
    `enterer_id` (the logged-in user: the tasks he imports must stay in his view). If anything fails nothing is
    written. Existing tasks are never updated or deleted; error rows are never imported.
    """
    if duplicates not in ("skip", "import"):
        raise ValueError(f"duplicates must be 'skip' or 'import', not {duplicates!r}")
    summary = ImportSummary(skipped_errors=sum(r.status == "error" for r in results))
    if duplicates == "skip":
        summary.skipped_duplicates = sum(r.status == "duplicate" for r in results)
    with repo.transaction():
        known = _Lookups(repo)
        for r in _to_import(results, duplicates):
            data, participants, steps = _task_record(known, r.values)
            if enterer_id is not None and data.get("enterer_id") is None:
                data["enterer_id"] = enterer_id
            repo.save_task(data, participants, steps)
            summary.created_tasks += 1
    summary.created_lookups = known.created
    return summary
