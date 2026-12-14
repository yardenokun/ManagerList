"""Plain text for handing a task to whoever will do it: ready to copy and paste into chat, a mail program or
anywhere else, instead of a message the program drafts, writes to a file or sends by itself.

No Qt, no sqlite, no file, no network: plain functions from data to text. The program never knows, and never
asks, where the text is pasted afterwards.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date

from manager_ist import logic
from manager_ist.logic import TaskRow

DUE_LABEL = 'תג"ב'
_RULE = "-" * 20
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # control characters a text box would show as boxes


def _clean(text) -> str:
    """User text for the message: line breaks as \\n, no control characters, no leading or trailing blank lines."""
    return _CONTROL.sub("", (text or "").replace("\r\n", "\n").replace("\r", "\n")).strip()


def _step_lines(steps: list[dict]) -> list[str]:
    """'1. ...', '2. ...' for the real steps of a task (a folder of a catalog is not a step and is left out, as
    `Repo.get_task` marks it); [] when there is none, so the heading is never shown empty."""
    titles = [_clean(s["title"]) for s in steps if s.get("kind", "step") == "step"]
    if not titles:
        return []
    return ["השלבים אותם צריך לבצע הם:", *(f"{i}. {title}" for i, title in enumerate(titles, 1))]


def _task_lines(row: TaskRow, steps: list[dict]) -> list[str]:
    """The lines about one task: its title, its steps, who gave it and its due date. A fact the task does not have
    (no steps, no issuer, no due date) is left out rather than shown empty."""
    lines = [f'המשימה "{_clean(row.title)}" ניתנה לך']
    step_lines = _step_lines(steps)
    if step_lines:
        lines += ["", *step_lines]
    facts = []
    if row.issuer_name:
        facts.append(f"המשימה ניתנה על ידי: {_clean(row.issuer_name)}")
    due = logic.fmt_date(row.current_due)
    if due:
        facts.append(f"{DUE_LABEL}: {due}")
    if facts:
        lines += ["", *facts]
    return lines


def tasks_text(rows: Sequence[TaskRow], steps_by_task: dict[int, list[dict]]) -> str:
    """The text of "הכנת הודעה להעתקה..." for one task or several: one greeting, then each task's title, steps,
    issuer and due date (several tasks are separated by a rule line), then one closing. `steps_by_task` maps a
    task id to the step dicts of `Repo.get_task`."""
    blocks = ["\n".join(_task_lines(row, steps_by_task.get(row.id, []))) for row in rows]
    body = f"\n\n{_RULE}\n\n".join(blocks)
    return f"שלום,\n\n{body}\n\nבהצלחה :)"


def today_text(
    due: Sequence[TaskRow], fillers: Sequence[TaskRow], steps_by_task: dict[int, list[dict]], day: date
) -> str:
    """The text of the "today" window's "הכנת הודעה להעתקה": the tasks due today or overdue, then the other
    important ones that complete the list, each as in `tasks_text`. A window with nothing to show gives one
    Hebrew line instead."""
    sections = [
        (heading, rows) for heading, rows in
        (("משימות שמועד היעד שלהן היום או שעבר", due), ("משימות חשובות נוספות", fillers)) if rows
    ]  # fmt: skip
    if not sections:
        return "אין משימות להיום."
    parts = ["שלום,", "", f"משימות להיום - {logic.fmt_date(day)}"]
    for heading, rows in sections:
        blocks = ["\n".join(_task_lines(row, steps_by_task.get(row.id, []))) for row in rows]
        parts += ["", f"{heading}:", "", f"\n\n{_RULE}\n\n".join(blocks)]
    parts += ["", "בהצלחה :)"]
    return "\n".join(parts)
