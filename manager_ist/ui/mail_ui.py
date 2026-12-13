"""Preparing a message in Outlook: "שליחת משימה ב־Outlook..." of the tasks page and the button of the "today" window.

The program sends nothing and talks to no mail program. It writes a draft file (`manager_ist/mailing.py`) with a
new name in the temporary folder and asks Windows to open it, which normally starts Outlook with the message as a
draft; the user reads it, changes it and sends it by himself. The Excel file that goes with it is built, and the
draft written, in a worker thread (`widgets.run_and_wait`); the database is read here, on the GUI thread.
"""

from __future__ import annotations

import os
import tempfile
from datetime import date, datetime

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

from manager_ist import excel, logic, mailing
from manager_ist.logic import TaskRow
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.context import AppContext
from manager_ist.ui.widgets import ltr


def write_draft(message: mailing.Message, rows: list[dict], file_name: str) -> str:
    """Write the draft of `message`, with the workbook of `rows` (the result of excel.export_rows) attached as
    `file_name`, to a NEW file in the temporary folder, and return its path. An existing file is never overwritten.
    Worker thread only: the workbook takes a moment to build."""
    data = mailing.build_eml(message, [(file_name, excel.tasks_workbook_bytes(rows))])
    folder = tempfile.gettempdir()
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    number = 0
    while True:
        number += 1
        path = os.path.join(folder, f"Manager-ist-{stamp}-{number}.eml")
        try:
            with open(path, "xb") as f:
                f.write(data)
        except FileExistsError:
            continue  # the name is taken: the next number
        except OSError as e:
            raise UserError(f"לא ניתן לכתוב את קובץ ההודעה בתיקייה הזמנית:\n{ltr(folder)}") from e
        return path


def open_file(path: str) -> bool:
    """Ask Windows to open the file with the program it has chosen for it. False when Windows could not."""
    return QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def _prepare(ctx: AppContext, parent, message: mailing.Message, rows: list[TaskRow], file_name: str) -> None:
    """Build the draft with the workbook of `rows` and open it. Every failure ends in a Hebrew message."""
    data = excel.export_rows(ctx.repo, rows)
    try:
        path = widgets.run_and_wait(parent, write_draft, message, data, f"{file_name}.xlsx")
    except Exception as e:  # the user always gets a message
        if isinstance(e, UserError):
            widgets.error(parent, str(e))
        else:
            widgets.error(parent, "הכנת ההודעה נכשלה. אפשר לראות את הפרטים הטכניים בלחיצה על הצגת פרטים", repr(e))
        return
    if not open_file(path):
        widgets.error(
            parent,
            "מערכת ההפעלה לא הצליחה לפתוח את ההודעה (ייתכן שאין תוכנת דואר שמוגדרת לפתוח קובצי הודעה).\n"
            f"ההודעה נשמרה בקובץ, ואפשר לפתוח אותו בעצמכם:\n{ltr(path)}",
        )


def send_tasks_dialog(ctx: AppContext, parent, rows: list[TaskRow]) -> None:
    """Prepare a message in Outlook with these tasks (archived ones too): their title, priority, status,
    responsible, issuer, type, subject, due date, description and steps, and an Excel file in the import format
    attached, named after the task (or "משימות" for several). Nothing is sent: Outlook opens a draft."""
    if not rows:
        return
    steps = {row.id: ctx.repo.get_task(row.id)["steps"] for row in rows}
    message = mailing.tasks_message(rows, steps, date.today())
    one = logic.safe_folder_name(rows[0].title, 60) if len(rows) == 1 else ""
    _prepare(ctx, parent, message, rows, one or "משימות")


def send_today_dialog(
    ctx: AppContext, parent, due: list[TaskRow], fillers: list[TaskRow], day: date
) -> None:
    """Prepare a message in Outlook with the tasks of the "today" window: a table of those due on `day` or overdue
    (`due`), then of the other important ones (`fillers`), and an Excel file in the import format with all of them."""
    rows = [*due, *fillers]
    if not rows:
        return
    _prepare(ctx, parent, mailing.today_message(due, fillers, day), rows, f"משימות להיום {day:%Y-%m-%d}")
