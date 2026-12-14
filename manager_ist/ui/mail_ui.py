"""A draft message for Outlook: "שמירת טיוטה ל־Outlook..." of the tasks page and the button of the "today" window.

The program sends nothing, talks to no mail program and opens no file. It asks where to save a draft file
(`manager_ist/mailing.py`) and writes it there; the user opens it himself from its folder (a double click normally
starts Outlook with the message as a draft), reads it, changes it and sends it by himself. The Excel file that goes
with it is built, and the draft written, in a worker thread (`widgets.run_and_wait`); the database is read here, on
the GUI thread.
"""

from __future__ import annotations

import contextlib
import os
from datetime import date

from manager_ist import excel, logic, mailing
from manager_ist.logic import TaskRow
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.context import AppContext
from manager_ist.ui.widgets import ltr

DRAFT_FILTER = "טיוטת הודעה (*.eml)"


def write_draft(path: str, message: mailing.Message, rows: list[dict], file_name: str) -> None:
    """Write the draft of `message`, with the workbook of `rows` (the result of excel.export_rows) attached as
    `file_name`, to `path`: the file the user chose in the save dialog, which already asked about replacing it. It is
    written to `<path>.partial` and renamed over `path`, so a failure never leaves a half-written draft.
    Worker thread only: the workbook takes a moment to build."""
    data = mailing.build_eml(message, [(file_name, excel.tasks_workbook_bytes(rows))])
    partial = path + ".partial"
    try:
        with open(partial, "wb") as f:
            f.write(data)
        os.replace(partial, path)
    except OSError as e:
        raise UserError(
            f"לא ניתן לכתוב את קובץ ההודעה:\n{ltr(path)}\n\n"
            "יש לבדוק שהתיקייה קיימת, שיש בה הרשאת כתיבה ושהקובץ אינו פתוח בתוכנה אחרת."
        ) from e
    finally:
        with contextlib.suppress(OSError):
            os.remove(partial)  # only our own half-made file; nothing is left of it after a successful rename


def _prepare(ctx: AppContext, parent, message: mailing.Message, rows: list[TaskRow], file_name: str) -> None:
    """Ask where to save the draft, build it with the workbook of `rows` and write it there. The file is never
    opened: the user is told where it is and may open its folder. Every failure ends in a Hebrew message."""
    path = widgets.pick_save_file(parent, "שמירת טיוטת הודעה", DRAFT_FILTER, f"{file_name}.eml")
    if not path:
        return
    data = excel.export_rows(ctx.repo, rows)
    try:
        widgets.run_and_wait(parent, write_draft, path, message, data, f"{file_name}.xlsx")
    except Exception as e:  # the user always gets a message
        if isinstance(e, UserError):
            widgets.error(parent, str(e))
        else:
            widgets.error(parent, "הכנת ההודעה נכשלה. אפשר לראות את הפרטים הטכניים בלחיצה על הצגת פרטים", repr(e))
        return
    answer = widgets.choose(
        parent,
        f"הטיוטה נשמרה:\n{ltr(path)}\n\n"
        "התוכנה לא שלחה דבר ולא פתחה את הקובץ. כדי לשלוח: פתחו את הקובץ מהתיקייה (לחיצה כפולה), "
        "בדקו את ההודעה ב־Outlook ושלחו אותה משם.",
        ["פתיחת התיקייה", "סגירה"],
    )
    if answer == 0:
        widgets.open_folder_in_explorer(parent, path)


def send_tasks_dialog(ctx: AppContext, parent, rows: list[TaskRow]) -> None:
    """Save a draft message for Outlook with these tasks (archived ones too): their title, priority, status,
    responsible, issuer, type, subject, due date, description and steps, and an Excel file in the import format
    attached, named after the task (or "משימות" for several). Nothing is sent and nothing is opened."""
    if not rows:
        return
    steps = {row.id: ctx.repo.get_task(row.id)["steps"] for row in rows}
    message = mailing.tasks_message(rows, steps, ctx.today())
    one = logic.safe_folder_name(rows[0].title, 60) if len(rows) == 1 else ""
    _prepare(ctx, parent, message, rows, one or "משימות")


def send_today_dialog(
    ctx: AppContext, parent, due: list[TaskRow], fillers: list[TaskRow], day: date
) -> None:
    """Save a draft message for Outlook with the tasks of the "today" window: a table of those due on `day` or
    overdue (`due`), then of the other important ones (`fillers`), and an Excel file in the import format with all
    of them."""
    rows = [*due, *fillers]
    if not rows:
        return
    _prepare(ctx, parent, mailing.today_message(due, fillers, day), rows, f"משימות להיום {day:%Y-%m-%d}")
