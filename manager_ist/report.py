"""The personal report: the open tasks one person has to do, in the order of his priorities, as an Excel file.

No Qt and no sqlite. `person_tasks`, `default_order` and `ordered` are plain rules over lists of `TaskRow`;
`write_person_report` only writes a file and may run in a worker thread (openpyxl is imported when it runs, like
in excel.py, whose styling it shares). The order a person gave his tasks by dragging is kept by the repository
(`person_task_order`).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from manager_ist import APP_NAME, excel, logic

REPORT_SHEET = "דוח משימות"
DUE_HEADER = 'מועד יעד (תג"ב)'
HEADER_ROW = 4  # rows 1 and 2 name the person and the day, row 3 stays empty
COLUMNS = [
    ("id", "מס'"), ("title", "משימה"), ("type", "סוג משימה"), ("priority", "עדיפות"), ("status", "סטטוס"),
    ("current_due", DUE_HEADER), ("issuer", "נותן המשימה"), ("responsible", "אחראי"), ("steps_done", "התקדמות"),
]  # fmt: skip


def person_tasks(
    rows: list[logic.TaskRow], participants: dict[int, list[int]], person_id: int
) -> list[logic.TaskRow]:
    """The tasks the person has to do: open (not done, not cancelled) and not archived, and he is the responsible
    person or one of the additional participants (`participants`: task id -> person ids, as
    `Repo.task_participants` gives them). A task he only gave or entered is not his work."""
    return [
        r
        for r in rows
        if r.is_open
        and not r.archived
        and (r.responsible_id == person_id or person_id in participants.get(r.id, ()))
    ]


def default_order(rows: list[logic.TaskRow]) -> list[logic.TaskRow]:
    """By the due date (a task without one comes last); tasks due on the same day by priority (the order of the
    priority list), then by the rank of the task giver (no rank last), then by task number."""

    def key(r: logic.TaskRow):
        due = logic.parse_date(r.current_due)
        return due is None, due or date.max, r.priority_rank, logic.issuer_rank_key(r), r.id

    return sorted(rows, key=key)


def ordered(rows: list[logic.TaskRow], saved_order: list[int]) -> list[logic.TaskRow]:
    """The rows in the order the person saved (`saved_order`: task ids), then the rows that are not in it in the
    default order. An id in `saved_order` that is not among `rows` (a task that was closed since) is ignored, so a
    saved order never brings a task back."""
    position = {task_id: place for place, task_id in enumerate(saved_order)}
    saved = sorted((r for r in rows if r.id in position), key=lambda r: position[r.id])
    return saved + default_order([r for r in rows if r.id not in position])


def report_rows(rows: list[logic.TaskRow]) -> list[dict]:
    """The lines of the report, one dict per task keyed by COLUMNS and numbered from 1 in the order given. The due
    date is a `date` (or None), the others are text; the report window shows them and the file holds them."""
    return [
        {
            "id": number, "title": r.title, "type": r.type_name, "priority": r.priority_name,
            "status": r.status_name, "current_due": logic.parse_date(r.current_due), "issuer": r.issuer_name,
            "responsible": r.responsible_name,
            "steps_done": f"{r.steps_done}/{r.steps_total}" if r.steps_total else "",
        }
        for number, r in enumerate(rows, start=1)
    ]  # fmt: skip


def write_person_report(path: Path | str, person_name: str, rows: list[logic.TaskRow], day: date) -> None:
    """Writes the report as the sheet 'דוח משימות': the name of the person and the day on top, then one line per
    task in the order given (see report_rows), with real dates. Safe in a worker thread.

    Raises excel.WorkbookLocked when the file cannot be replaced (open in Excel); the old file is then untouched.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.worksheet.properties import PageSetupProperties

    wb = Workbook()
    wb.properties.creator = APP_NAME
    ws = wb.active
    ws.title = REPORT_SHEET
    excel._fill_table(ws, COLUMNS, report_rows(rows), HEADER_ROW)
    excel._set_text(ws.cell(1, 1), f"דוח משימות: {person_name}")
    ws.cell(1, 1).font = Font(bold=True, size=14)
    excel._set_text(ws.cell(2, 1), f"תאריך: {logic.fmt_date(day)}")
    ws.page_setup.orientation = "landscape"  # printed on the width of one page, the header row on every page
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.print_title_rows = f"{HEADER_ROW}:{HEADER_ROW}"
    excel._save(wb, path)
