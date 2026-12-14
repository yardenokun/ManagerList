"""A message draft as a file: written by hand, never sent.

The program sends nothing. It writes an .eml file whose header `X-Unsent: 1` makes Outlook open it as a draft that
the user can still edit (the To line is empty). The file is saved where the user chooses and the program never
opens it: the user opens it himself, and sending is his own click. So nothing here may reach a network or start a
program, and the module must not import the standard `email` package
(it loads `socket`, which the zip form of the program does not have), `smtplib`, `quopri` or `mimetypes`: the
message is written out line by line in plain ASCII (RFC 5322, 2045, 2047), every part in base64.

No Qt, no sqlite, no file: plain functions from data to text and bytes.
"""

from __future__ import annotations

import base64
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from manager_ist import APP_NAME, logic
from manager_ist.logic import TaskRow

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DUE_LABEL = 'מועד יעד (תג"ב)'
_WORD_BYTES = 36  # UTF-8 bytes in one encoded word: a word of 60 characters (RFC 2047 allows 75), so that a header line fits in 76
_LINE = 76  # the longest line of a base64 body
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # all but tab and line break
_ESCAPES = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"})
_TODAY_COLUMNS = ("משימה", "עדיפות", "אחראי", DUE_LABEL, "סטטוס")
_RULE = "-" * 40


@dataclass(frozen=True)
class Message:
    """What the draft says: the subject (one line), the plain text and the HTML (a whole document, right to left)."""

    subject: str
    text: str
    html: str


Attachment = tuple[str, bytes]  # (file name, content of an Excel workbook)


# ----- The words of the messages -----


def _clean(text) -> str:
    """User text for a message: line breaks as \\n and no control characters, which a mail program shows as boxes."""
    return _CONTROL.sub("", (text or "").replace("\r\n", "\n").replace("\r", "\n"))


def _html(text) -> str:
    return _clean(text).translate(_ESCAPES).replace("\n", "<br>")


def _one_line(text: str) -> str:
    return " ".join(_clean(text).split())


def _due_text(row: TaskRow, day: date) -> str:
    """The due date, and for a task that is still open how far it is from `day`: '31/12/2026 (באיחור של 3 ימים)'."""
    due = logic.parse_date(row.current_due)
    if due is None:
        return ""
    text = logic.fmt_date(due)
    if row.is_open:
        text += f" ({logic.deadline_text(logic.DEADLINE_OK, logic.days_left(due, day))})"
    return text


def _is_late(row: TaskRow, day: date) -> bool:
    left = logic.days_left(row.current_due, day)
    return row.is_open and left is not None and left < 0


def _fields(row: TaskRow, day: date) -> list[tuple[str, str]]:
    """(label, value) of what the task says about itself, in the order of the message; empty values are left out."""
    subject = " / ".join(name for name in (row.subject_name, row.subtopic_name) if name)
    pairs = [
        ("עדיפות", row.priority_name), ("סטטוס", row.status_name), ("אחראי", row.responsible_name),
        ("נותן המשימה", row.issuer_name), ("סוג משימה", row.type_name), ("נושא", subject),
        (DUE_LABEL, _due_text(row, day)),
    ]  # fmt: skip
    return [(label, _clean(value)) for label, value in pairs if value]


def _step_dates(step: dict) -> str:
    """'יעד: 01/01/2027, בוצע: 02/01/2027' for the dates a step has (the keys are absent in an older workspace)."""
    parts = [(label, logic.fmt_date(step.get(key))) for label, key in (("יעד", "due_date"), ("בוצע", "done_date"))]
    return ", ".join(f"{label}: {value}" for label, value in parts if value)


def _footer(day: date) -> tuple[str, str]:
    """The last lines of a message, as text and as HTML: where it comes from and how to import its attachment."""
    text = (
        f"ההודעה הוכנה ב{APP_NAME} ב־{logic.fmt_date(day)}. המשימות מצורפות גם כקובץ Excel בפורמט הייבוא: "
        f'ב{APP_NAME} בוחרים "הוספת משימה" ואז "העלאת רשימת משימות מקובץ Excel".'
    )
    return text, f'<p style="color:#666666;font-size:9pt">{_html(text)}</p>'


def _page(body: str) -> str:
    return (
        '<html dir="rtl" lang="he"><head><meta http-equiv="Content-Type" content="text/html; charset=utf-8"></head>'
        '<body dir="rtl" style="direction:rtl;text-align:right;font-family:Arial,sans-serif;font-size:11pt">'
        f"{body}</body></html>"
    )


# ----- A task (or several) sent to someone -----


def _task_text(row: TaskRow, steps: list[dict], day: date) -> str:
    lines = [f"משימה: {_clean(row.title)}", *(f"{label}: {value}" for label, value in _fields(row, day))]
    if row.description.strip():
        lines += ["תיאור:", _clean(row.description).strip()]
    if steps:
        lines.append("שלבים:")
        for step in steps:
            dates = _step_dates(step)
            lines.append(f"[{'x' if step.get('done') else ' '}] {_clean(step['title'])}" + (f" ({dates})" if dates else ""))
    return "\n".join(lines)


def _task_html(row: TaskRow, steps: list[dict], day: date) -> str:
    cells = "".join(
        f'<tr><td style="font-weight:bold;padding:2px 0 2px 12px;white-space:nowrap">{_html(label)}:</td>'
        f'<td style="padding:2px 0">{_html(value)}</td></tr>'
        for label, value in _fields(row, day)
    )
    parts = [
        f'<h2 style="margin:18px 0 6px 0">משימה: {_html(row.title)}</h2>',
        f'<table dir="rtl" cellspacing="0" cellpadding="0">{cells}</table>',
    ]
    if row.description.strip():
        parts.append(f"<p><b>תיאור:</b><br>{_html(row.description.strip())}</p>")
    if steps:
        parts.append("<p><b>שלבים:</b></p>")
        for step in steps:
            dates = _step_dates(step)
            note = f' <span style="color:#666666">({_html(dates)})</span>' if dates else ""
            parts.append(f'<div style="margin:0 0 2px 0">{"&#10003;" if step.get("done") else "&#9744;"} {_html(step["title"])}{note}</div>')
    return "".join(parts)


def tasks_message(rows: Sequence[TaskRow], steps_by_task: dict[int, list[dict]], day: date) -> Message:
    """The message of "שליחת משימה" for one task or several: per task its title, priority, status, responsible,
    issuer, type, subject, due date (תג"ב, with how far it is from `day`), description and steps, the done ones
    ticked and with their dates when they have some. `steps_by_task` maps a task id to the step dicts of
    `Repo.get_task` (a folder of a catalog is not a step and is left out; the date keys may be absent)."""
    steps = {row.id: [s for s in steps_by_task.get(row.id, []) if s.get("kind", "step") == "step"] for row in rows}
    subject = f"משימה: {rows[0].title}" if len(rows) == 1 else f"{len(rows)} משימות"
    footer_text, footer_html = _footer(day)
    text = f"\n\n{_RULE}\n\n".join(_task_text(row, steps[row.id], day) for row in rows)
    html = "<hr>".join(_task_html(row, steps[row.id], day) for row in rows)
    return Message(_one_line(subject), f"{text}\n\n{_RULE}\n{footer_text}\n", _page(html + "<hr>" + footer_html))


# ----- The tasks of today -----


def _today_text(heading: str, rows: Sequence[TaskRow], day: date) -> str:
    lines = [f"{heading} ({len(rows)}):"]
    for number, row in enumerate(rows, 1):
        values = zip(_TODAY_COLUMNS[1:], _today_values(row, day)[1:], strict=True)
        lines += [f"{number}. {_clean(row.title)}", "   " + " | ".join(f"{label}: {value}" for label, value in values if value)]
    return "\n".join(lines)


def _today_values(row: TaskRow, day: date) -> list[str]:
    return [_clean(value) for value in (row.title, row.priority_name, row.responsible_name, _due_text(row, day), row.status_name)]


def _today_html(heading: str, rows: Sequence[TaskRow], day: date) -> str:
    border = "border:1px solid #bbbbbb;"
    head = "".join(
        f'<th align="right" style="{border}background:#e6e8fb;padding:5px">{_html(column)}</th>' for column in _TODAY_COLUMNS
    )
    body = []
    for row in rows:
        cells = []
        for column, value in zip(_TODAY_COLUMNS, _today_values(row, day), strict=True):
            late = ' color:#b00020;font-weight:bold;' if column == DUE_LABEL and _is_late(row, day) else ""
            cells.append(f'<td style="{border}padding:5px;{late}">{_html(value)}</td>')
        body.append(f"<tr>{''.join(cells)}</tr>")
    return (
        f"<h3>{_html(heading)} ({len(rows)})</h3>"
        f'<table dir="rtl" cellspacing="0" cellpadding="0" style="border-collapse:collapse;{border}">'
        f"<tr>{head}</tr>{''.join(body)}</table>"
    )


def today_message(due: Sequence[TaskRow], fillers: Sequence[TaskRow], day: date) -> Message:
    """The message of the "today" window: a table of the tasks that are due today or overdue (`due`), then a
    table of the other important ones that complete the list (`fillers`). A table without tasks is left out."""
    heading = f"משימות להיום - {logic.fmt_date(day)}"
    sections = [
        (title, rows)
        for title, rows in (("משימות שמועד היעד שלהן היום או שעבר", due), ("משימות חשובות נוספות", fillers))
        if rows
    ]
    footer_text, footer_html = _footer(day)
    text = "\n\n".join(_today_text(title, rows, day) for title, rows in sections) or "אין משימות להיום."
    html = "".join(_today_html(title, rows, day) for title, rows in sections) or "<p>אין משימות להיום.</p>"
    return Message(
        heading,
        f"{heading}\n\n{text}\n\n{_RULE}\n{footer_text}\n",
        _page(f"<h2>{_html(heading)}</h2>{html}<hr>{footer_html}"),
    )


# ----- The file -----


def _encoded_words(text: str) -> list[str]:
    """`text` as RFC 2047 words (`=?UTF-8?B?...?=`), each of at most 60 characters and none cutting a character."""
    chunks, chunk = [], b""
    for char in text:
        data = char.encode("utf-8", "replace")
        if len(chunk) + len(data) > _WORD_BYTES:
            chunks.append(chunk)
            chunk = b""
        chunk += data
    if chunk:
        chunks.append(chunk)
    return [f"=?UTF-8?B?{base64.b64encode(c).decode('ascii')}?=" for c in chunks]


def _name_lines(key: str, name: str) -> list[str]:
    """The lines of the header parameter `key` holding a file name: ` key="word` and one word on each line after it."""
    words = _encoded_words(_one_line(name) or "-")
    lines = [f' {key}="{words[0]}', *(f" {word}" for word in words[1:])]
    lines[-1] += '"'
    return lines


def _base64_lines(data: bytes) -> list[str]:
    encoded = base64.b64encode(data).decode("ascii")
    return [encoded[i : i + _LINE] for i in range(0, len(encoded), _LINE)]


def _boundary() -> str:
    return "=_MI_" + os.urandom(8).hex()


def _text_part(content_type: str, body: str) -> list[str]:
    return [
        f'Content-Type: {content_type}; charset="utf-8"',
        "Content-Transfer-Encoding: base64",
        "",
        *_base64_lines(body.encode("utf-8", "replace")),
    ]


def build_eml(message: Message, attachments: Sequence[Attachment] = ()) -> bytes:
    """The bytes of the draft: `X-Unsent: 1`, an empty To, the subject, then multipart/mixed holding a
    multipart/alternative (plain text and HTML, both UTF-8) and the attachments (Excel workbooks, their names
    in encoded words). CRLF line ends, ASCII only, every body in base64 with lines of at most 76 characters,
    and fresh random boundaries each time."""
    outer, inner = _boundary(), _boundary()
    subject = _encoded_words(_one_line(message.subject) or "-")
    lines = [
        "X-Unsent: 1",
        "MIME-Version: 1.0",
        f"Subject: {subject[0]}",
        *(f" {word}" for word in subject[1:]),
        "To:",
        f'Content-Type: multipart/mixed; boundary="{outer}"',
        "",
        f"--{outer}",
        f'Content-Type: multipart/alternative; boundary="{inner}"',
        "",
        f"--{inner}",
        *_text_part("text/plain", message.text),
        f"--{inner}",
        *_text_part("text/html", message.html),
        f"--{inner}--",
    ]
    for name, data in attachments:
        lines += [
            f"--{outer}",
            f"Content-Type: {XLSX_TYPE};",
            *_name_lines("name", name),
            "Content-Transfer-Encoding: base64",
            "Content-Disposition: attachment;",
            *_name_lines("filename", name),
            "",
            *_base64_lines(data),
        ]
    lines += [f"--{outer}--", ""]
    return "\r\n".join(lines).encode("ascii")
