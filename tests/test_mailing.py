"""The message drafts (manager_ist/mailing.py): the file structure, every encoding and the words of the messages.

The reader of the output (`read_eml`) is written here and is strict: it knows only what the module promises (CRLF,
ASCII, encoded words of at most 75 characters, base64 lines of at most 76). The stdlib `email` package is used as a
second, independent reader (it is not part of the program, only of these tests)."""

from __future__ import annotations

import ast
import base64
import email
import email.policy
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from manager_ist import excel, mailing
from manager_ist.logic import TaskRow

ROOT = Path(__file__).resolve().parent.parent
DAY = date(2026, 12, 13)
WORD = re.compile(r"=\?UTF-8\?B\?([A-Za-z0-9+/=]*)\?=")


# ------------------------------------------------------------------------------------------------ a strict reader


def unfold(block: str) -> dict[str, str]:
    """Header lines to {name: value}; a line that starts with a space continues the one before it."""
    lines: list[str] = []
    for text in block.split("\r\n"):
        if text.startswith(" "):
            lines[-1] += text
        else:
            lines.append(text)
    headers = {}
    for text in lines:
        name, _, value = text.partition(":")
        assert name not in headers, f"header {name} twice"
        headers[name] = value.strip()
    return headers


def decode_words(value: str) -> str:
    """The text of a header value made of encoded words: each at most 75 characters and a whole number of letters."""
    pieces = WORD.findall(value)
    assert pieces, value
    assert all(len(m.group(0)) <= 75 for m in WORD.finditer(value)), value
    assert WORD.sub("", value).replace('"', "").strip() == "", f"something besides encoded words: {value}"
    return "".join(base64.b64decode(p, validate=True).decode("utf-8") for p in pieces)  # strict: no cut letter


def boundary_of(content_type: str) -> str:
    match = re.search(r'boundary="([^"]+)"', content_type)
    assert match, content_type
    return match.group(1)


def read_part(raw: str) -> dict:
    """A part (or the whole file): its headers and either `parts` (multipart) or `data` (the decoded body)."""
    head, separator, body = raw.partition("\r\n\r\n")
    assert separator, "no empty line after the headers"
    headers = unfold(head)
    kind = headers["Content-Type"]
    if kind.startswith("multipart/"):
        marker = boundary_of(kind)
        pieces = re.split(rf"\r\n?--{re.escape(marker)}(?:--)?(?:\r\n|$)", "\r\n" + body)
        assert pieces[0].strip() == "" and pieces[-1] == "", "text outside the boundaries"
        return {"headers": headers, "boundary": marker, "parts": [read_part(piece) for piece in pieces[1:-1]]}
    assert headers["Content-Transfer-Encoding"] == "base64"
    lines = body.split("\r\n")
    assert all(0 < len(text) <= 76 for text in lines), "a base64 line is empty or longer than 76 characters"
    return {"headers": headers, "data": base64.b64decode("".join(lines), validate=True)}


def read_eml(eml: bytes) -> dict:
    """The whole file as a tree; fails on anything that is not plain ASCII with CRLF line ends."""
    text = eml.decode("ascii")  # a non-ASCII byte raises here
    assert "\n" not in text.replace("\r\n", "") and "\r" not in text.replace("\r\n", ""), "a bare CR or LF"
    assert text.endswith("\r\n")
    tree = read_part(text[: -len("\r\n")])
    return tree


def collect(tree: dict) -> list[dict]:
    """Every leaf part, in order."""
    return [leaf for part in tree["parts"] for leaf in (collect(part) if "parts" in part else [part])]


def attachments(tree: dict) -> list[tuple[str, str, bytes]]:
    """(name in Content-Type, filename in Content-Disposition, content) of each attachment."""
    found = []
    for part in tree["parts"]:
        if "data" in part:
            name = decode_words(re.search(r'name="(.*)"', part["headers"]["Content-Type"]).group(1))
            disposition = part["headers"]["Content-Disposition"]
            assert disposition.startswith("attachment;")
            found.append((name, decode_words(re.search(r'filename="(.*)"', disposition).group(1)), part["data"]))
    return found


def plain_and_html(tree: dict) -> tuple[str, str]:
    alternative = tree["parts"][0]
    assert alternative["headers"]["Content-Type"].startswith("multipart/alternative")
    plain, html = alternative["parts"]
    assert plain["headers"]["Content-Type"] == 'text/plain; charset="utf-8"'
    assert html["headers"]["Content-Type"] == 'text/html; charset="utf-8"'
    return plain["data"].decode("utf-8"), html["data"].decode("utf-8")


def draft(subject="שלום", text="גוף", html="<p>גוף</p>", files=()):
    return mailing.build_eml(mailing.Message(subject, text, html), files)


def row(task_id=1, title="כיול מד הספק", **fields) -> TaskRow:
    return TaskRow(id=task_id, title=title, status_kind=fields.pop("status_kind", "in_progress"), **fields)


# ------------------------------------------------------------------------------------------------ the file


def test_the_draft_is_an_unsent_message_with_an_empty_to_and_a_mixed_body():
    tree = read_eml(draft())
    headers = tree["headers"]
    assert headers["X-Unsent"] == "1" and headers["MIME-Version"] == "1.0"
    assert headers["To"] == "" and "From" not in headers  # Outlook fills the sender in; nobody is addressed
    assert headers["Content-Type"].startswith("multipart/mixed")
    assert list(headers)[0] == "X-Unsent"


def test_the_message_is_a_plain_and_an_html_alternative_then_the_attachments():
    files = [("א.xlsx", b"PK-one"), ("b.xlsx", b"PK-two")]
    tree = read_eml(draft("נושא", "טקסט פשוט\nשורה שנייה", "<p dir='rtl'>HTML</p>", files))
    assert [list(part) for part in tree["parts"]] == [["headers", "boundary", "parts"], ["headers", "data"], ["headers", "data"]]
    assert plain_and_html(tree) == ("טקסט פשוט\nשורה שנייה", "<p dir='rtl'>HTML</p>")
    assert [(name, filename, data) for name, filename, data in attachments(tree)] == [
        ("א.xlsx", "א.xlsx", b"PK-one"), ("b.xlsx", "b.xlsx", b"PK-two"),
    ]  # fmt: skip
    assert tree["parts"][1]["headers"]["Content-Type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;")


def test_no_attachment_means_no_attachment_part():
    tree = read_eml(draft())
    assert len(tree["parts"]) == 1 and attachments(tree) == []


def test_the_text_and_the_html_keep_every_letter_and_a_stray_surrogate_does_not_break_it():
    text = "אבג דהו ח‫טי‬ 😀 ñ \x00 end\ud800"
    tree = read_eml(draft(text=text, html=f"<p>{text}</p>"))
    plain, html = plain_and_html(tree)
    expected = text.encode("utf-8", "replace").decode("utf-8")
    assert plain == expected and html == f"<p>{expected}</p>"


def test_everything_is_ascii_with_crlf_and_short_lines():
    files = [("דוח רבעוני של המעבדה הראשית עם שם ארוך מאוד כדי לבדוק קיפול כותרות.xlsx", bytes(range(256)) * 400)]
    eml = draft("כותרת ארוכה " * 30, "טקסט " * 2000, "<p>" + "טקסט " * 2000 + "</p>", files)
    text = eml.decode("ascii")
    assert re.search(r"(?<!\r)\n", text) is None and "\r\r" not in text
    lines = text.split("\r\n")
    assert max(len(line) for line in lines) <= 80  # only the long name of the Excel type is above 78
    assert [line for line in lines if len(line) > 78] == [f"Content-Type: {mailing.XLSX_TYPE};"]
    body_lines = [line for line in lines if re.fullmatch(r"[A-Za-z0-9+/=]{20,}", line)]
    assert body_lines and max(len(line) for line in body_lines) == 76  # full lines of 76 characters, none longer
    read_eml(eml)


@pytest.mark.parametrize("size", [1, 2, 3, 56, 57, 58, 113, 114, 115, 100_000])
def test_an_attachment_comes_back_byte_for_byte(size):
    content = os.urandom(size)
    tree = read_eml(draft(files=[("x.xlsx", content)]))
    assert attachments(tree) == [("x.xlsx", "x.xlsx", content)]
    assert email.message_from_bytes(draft(files=[("x.xlsx", content)]), policy=email.policy.default)


def test_the_boundaries_differ_every_time_and_never_appear_in_the_content():
    first, second = draft(files=[("x.xlsx", b"x" * 500)]), draft(files=[("x.xlsx", b"x" * 500)])
    a, b = read_eml(first), read_eml(second)
    mine, others = {a["boundary"], a["parts"][0]["boundary"]}, {b["boundary"], b["parts"][0]["boundary"]}
    assert len(mine | others) == 4  # an outer and an inner one in each message, all different
    assert all(re.fullmatch(r"=_MI_[0-9a-f]{16}", m) for m in mine | others)
    text = first.decode("ascii")
    assert [text.count(f"--{m}") for m in mine] == [3, 3]  # two parts and the closing line of each
    assert [text.count(m) for m in others] == [0, 0]


def test_the_standard_library_reads_the_draft_the_same_way():
    """An independent reader: subject, bodies, attachment and its Hebrew file name."""
    name = "משימות להיום 2026-12-13.xlsx"
    eml = draft("משימות להיום - 13/12/2026", "טקסט", "<p>טקסט</p>", [(name, b"PK\x03\x04data")])
    msg = email.message_from_bytes(eml, policy=email.policy.default)
    assert msg["Subject"] == "משימות להיום - 13/12/2026" and msg["X-Unsent"] == "1" and str(msg["To"]) == ""
    assert msg.get_body(("plain",)).get_content().strip() == "טקסט"
    assert msg.get_body(("html",)).get_content().strip() == "<p>טקסט</p>"
    (attachment,) = list(msg.iter_attachments())
    assert attachment.get_filename() == name and attachment.get_content() == b"PK\x03\x04data"
    assert attachment.get_content_type() == mailing.XLSX_TYPE


# ------------------------------------------------------------------------------------------------ subject and names


def test_a_hebrew_subject_is_one_or_more_encoded_words_and_comes_back():
    subject = "משימה: כיול מד הספק של המעבדה הראשית ובדיקת התאמה לתקן החדש של המכון הלאומי לאיכות מדידות"
    headers = read_eml(draft(subject))["headers"]
    assert len(WORD.findall(headers["Subject"])) > 2  # long: several words
    assert decode_words(headers["Subject"]) == subject


@pytest.mark.parametrize("length", [1, 17, 18, 19, 35, 36, 37, 38, 72, 73, 74, 200])
@pytest.mark.parametrize("letter", ["א", "e", "😀", "é"], ids=["hebrew", "ascii", "emoji", "latin1"])
def test_no_encoded_word_cuts_a_letter_or_passes_75_characters(letter, length):
    subject = letter * length
    raw = draft(subject).decode("ascii")
    start = raw.index("Subject:")
    block = raw[start : raw.index("\r\nTo:")]
    assert all(len(line) <= 76 for line in block.split("\r\n"))  # RFC 2047: a header line with encoded words
    assert decode_words(block.partition(":")[2]) == subject


@pytest.mark.parametrize("unit", ["aא", "ab😀", "אבג😀é", "😀a"])
def test_letters_of_different_widths_are_never_cut_between_words(unit):
    for repeats in range(1, 40):
        subject = unit * repeats
        value = read_eml(draft(subject))["headers"]["Subject"]
        assert decode_words(value) == subject  # a word that ended inside a letter would not decode


def test_a_subject_cannot_add_headers_or_lines():
    hostile = "שלום\r\nBcc: someone@example.com\r\n\r\nגוף מזויף\x00\x1b"
    eml = draft(hostile)
    tree = read_eml(eml)
    assert set(tree["headers"]) == {"X-Unsent", "MIME-Version", "Subject", "To", "Content-Type"}
    assert decode_words(tree["headers"]["Subject"]) == "שלום Bcc: someone@example.com גוף מזויף"
    assert b"\r\nBcc:" not in eml


def test_a_hebrew_file_name_is_encoded_in_both_places_and_a_long_one_in_several_words():
    short, long = "דוח.xlsx", ("דוח רבעוני של מדור התכנון והבקרה " * 4).strip() + ".xlsx"
    tree = read_eml(draft(files=[(short, b"1"), (long, b"2")]))
    assert [(a, b) for a, b, _ in attachments(tree)] == [(short, short), (long, long)]
    raw = draft(files=[(long, b"2")]).decode("ascii")
    assert len(WORD.findall(raw[raw.index('name="') :].split("\r\n\r\n")[0])) > 4
    assert all(len(line) <= 80 for line in raw.split("\r\n"))


def test_a_file_name_cannot_break_out_of_its_header():
    tree = read_eml(draft(files=[('ש"ל\r\nX-Evil: 1\\.xlsx', b"1")]))
    assert attachments(tree) == [('ש"ל X-Evil: 1\\.xlsx', 'ש"ל X-Evil: 1\\.xlsx', b"1")]
    assert "X-Evil" not in tree["parts"][1]["headers"]


# ------------------------------------------------------------------------------------------------ the words: a task


def full_row() -> TaskRow:
    return row(
        3, "כיול מד הספק <b>& \"בדיקה\"", description="שורה ראשונה\nשורה <שנייה> & עוד", priority_name="גבוה",
        status_name="בתהליך", responsible_name="דנה אלון", issuer_name="יואב ברק", type_name="בחינה",
        subject_name="אופטיקה", subtopic_name="יישור קרן", current_due="2026-12-10",
    )  # fmt: skip


STEPS = [
    {"title": "הכנה", "done": True, "due_date": "2026-12-01", "done_date": "2026-12-02", "kind": "step"},
    {"title": "13 בקרת פרויקט", "done": False, "kind": "folder"},  # a folder of a catalog is not a step
    {"title": "ביצוע <נקי>", "done": False, "due_date": "2026-12-20", "kind": "step"},
    {"title": "סיום", "done": False},  # no kind and no dates: an older workspace
]


def test_one_task_message_has_every_field_the_owner_asked_for():
    message = mailing.tasks_message([full_row()], {3: STEPS}, DAY)
    assert message.subject == 'משימה: כיול מד הספק <b>& "בדיקה"'
    lines = message.text.splitlines()
    assert lines[0] == 'משימה: כיול מד הספק <b>& "בדיקה"'
    for field in (
        "עדיפות: גבוה", "סטטוס: בתהליך", "אחראי: דנה אלון", "נותן המשימה: יואב ברק", "סוג משימה: בחינה",
        "נושא: אופטיקה / יישור קרן", 'מועד יעד (תג"ב): 10/12/2026 (באיחור של 3 ימים)',
    ):  # fmt: skip
        assert field in lines
    assert "תיאור:\nשורה ראשונה\nשורה <שנייה> & עוד" in message.text
    steps = message.text.split("שלבים:\n")[1].split("\n\n")[0].splitlines()
    assert steps == ["[x] הכנה (יעד: 01/12/2026, בוצע: 02/12/2026)", "[ ] ביצוע <נקי> (יעד: 20/12/2026)", "[ ] סיום"]
    assert "13 בקרת פרויקט" not in message.text and "13 בקרת פרויקט" not in message.html


def test_the_html_is_right_to_left_escaped_and_ticks_the_done_steps():
    html = mailing.tasks_message([full_row()], {3: STEPS}, DAY).html
    assert html.startswith('<html dir="rtl" lang="he">') and '<body dir="rtl"' in html
    assert "כיול מד הספק &lt;b&gt;&amp; &quot;בדיקה&quot;" in html and "<b>&amp;" not in html
    assert "שורה ראשונה<br>שורה &lt;שנייה&gt; &amp; עוד" in html and "&lt;נקי&gt;" in html
    assert "&#10003; הכנה" in html and "&#9744; ביצוע" in html and "&#9744; סיום" in html
    assert "(יעד: 01/12/2026, בוצע: 02/12/2026)" in html


def test_the_html_is_a_well_formed_page_with_no_stray_tag_of_the_users():
    from html.parser import HTMLParser

    opened: list[str] = []

    class Tags(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag not in ("br", "hr", "meta"):
                opened.append(tag)

        def handle_endtag(self, tag):
            assert opened and opened.pop() == tag, tag

    hostile = row(1, "<script>alert(1)</script>", description="</div></body><img src=x>", responsible_name="<b>")
    Tags().feed(mailing.tasks_message([hostile, full_row()], {}, DAY).html)
    assert opened == []  # every tag was closed, and the users' angle brackets never became tags


def test_several_tasks_make_one_message_with_a_count_and_every_task():
    rows = [row(1, "ראשונה"), row(2, "שנייה"), row(3, "שלישית")]
    message = mailing.tasks_message(rows, {}, DAY)
    assert message.subject == "3 משימות"
    for title in ("ראשונה", "שנייה", "שלישית"):
        assert f"משימה: {title}" in message.text and f"משימה: {title}" in message.html
    assert mailing.tasks_message(rows[:2], {}, DAY).subject == "2 משימות"


def test_empty_fields_are_left_out_and_a_closed_task_has_no_overdue_note():
    done = row(1, "הושלמה", status_kind="done", status_name="הושלם", current_due="2026-12-01")
    message = mailing.tasks_message([done], {}, DAY)
    assert 'מועד יעד (תג"ב): 01/12/2026' in message.text and "באיחור" not in message.text
    assert "עדיפות" not in message.text and "אחראי" not in message.text and "תיאור" not in message.text
    assert "שלבים" not in message.text and "שלבים" not in message.html
    assert 'מועד יעד' not in mailing.tasks_message([row(1, "בלי מועד")], {}, DAY).text


def test_the_due_date_is_described_against_the_given_day():
    cases = {"2026-12-13": "היום", "2026-12-14": "עוד יום אחד", "2026-12-15": "עוד יומיים", "2026-12-12": "באיחור של יום אחד"}
    for due, words in cases.items():
        assert f"({words})" in mailing.tasks_message([row(1, "א", current_due=due)], {}, DAY).text


def test_control_characters_and_line_breaks_of_the_users_do_not_reach_the_message():
    r = row(1, "כותרת\x07\x00", description="א\r\nב\rג\x0b", responsible_name="דנה\x1f")
    message = mailing.tasks_message([r], {1: [{"title": "שלב\x00\x01", "done": True}]}, DAY)
    assert not re.search("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\r]", message.text + message.html + message.subject)
    assert "א\nב\nג" in message.text and message.subject == "משימה: כותרת"


def test_the_message_says_how_to_import_the_attached_workbook_in_the_words_of_the_menu():
    from manager_ist.ui import excel_ui

    for message in (mailing.tasks_message([row()], {}, DAY), mailing.today_message([row()], [], DAY)):
        assert excel_ui.IMPORT_TASKS_TEXT.rstrip("…") in message.text and "13/12/2026" in message.text


# ------------------------------------------------------------------------------------------------ the words: today


def test_the_today_message_has_its_subject_and_the_two_tables():
    due = [row(1, "באיחור", priority_name="מיידי", responsible_name="דנה", current_due="2026-12-10", status_name="בתהליך"),
           row(2, "היום", current_due="2026-12-13")]  # fmt: skip
    fillers = [row(3, "חשובה", priority_name="גבוה", current_due="2026-12-30")]
    message = mailing.today_message(due, fillers, DAY)
    assert message.subject == "משימות להיום - 13/12/2026"
    text = message.text
    assert text.index("משימות שמועד היעד שלהן היום או שעבר (2):") < text.index("1. באיחור") < text.index("2. היום")
    assert text.index("2. היום") < text.index("משימות חשובות נוספות (1):") < text.index("1. חשובה")
    assert 'עדיפות: מיידי | אחראי: דנה | מועד יעד (תג"ב): 10/12/2026 (באיחור של 3 ימים) | סטטוס: בתהליך' in text
    html = message.html
    assert html.count("<table") == 2 and html.count("<th ") == 10 and html.count("<tr>") == 5  # 2 + 1 lines, 2 headers
    assert html.index("משימות שמועד היעד שלהן היום או שעבר") < html.index("באיחור</td>") < html.index("משימות חשובות נוספות")
    assert html.startswith('<html dir="rtl"') and 'table dir="rtl"' in html


def test_only_an_overdue_due_date_is_marked_in_red():
    html = mailing.today_message([row(1, "ישנה", current_due="2026-12-01"), row(2, "היום", current_due="2026-12-13")], [], DAY).html
    assert html.count("#b00020") == 1
    assert html.index("ישנה") < html.index("#b00020") < html.index(">היום</td>")  # the red cell is the first row's


def test_the_today_message_leaves_out_an_empty_table_and_says_when_there_is_nothing():
    only_due = mailing.today_message([row(1, "א")], [], DAY)
    assert "משימות חשובות נוספות" not in only_due.text and "משימות חשובות נוספות" not in only_due.html
    only_fillers = mailing.today_message([], [row(1, "א")], DAY)
    assert "משימות שמועד היעד שלהן" not in only_fillers.text and "משימות חשובות נוספות (1):" in only_fillers.text
    nothing = mailing.today_message([], [], DAY)
    assert "אין משימות להיום." in nothing.text and "אין משימות להיום." in nothing.html and "<table" not in nothing.html


def test_the_today_message_escapes_what_the_users_wrote():
    html = mailing.today_message([row(1, "<img src=x onerror=1>", responsible_name="&<>")], [], DAY).html
    assert "&lt;img src=x onerror=1&gt;" in html and "&amp;&lt;&gt;" in html and "<img" not in html


# ------------------------------------------------------------------------------------------------ the workbook


def test_the_attached_workbook_is_the_import_format_and_the_receiver_can_import_it(tmp_path, ws):
    from manager_ist.workspace import create_workspace

    repo = ws.repo
    status = next(s["id"] for s in repo.list_items("status") if s["kind"] == "in_progress")
    priority = repo.list_items("priority")[0]["id"]
    repo.save_task(
        {"title": "יישור קרן", "description": "תיאור", "status_id": status, "priority_id": priority,
         "responsible_id": repo.add_person("דנה אלון"), "current_due": "2026-12-20"},
        [], [{"title": "הכנה", "done": True}, {"title": "ביצוע", "done": False}],
    )  # fmt: skip
    rows = repo.all_tasks(DAY)
    steps = {r.id: repo.get_task(r.id)["steps"] for r in rows}
    message = mailing.tasks_message(rows, steps, DAY)
    eml = mailing.build_eml(message, [("משימות.xlsx", excel.tasks_workbook_bytes(excel.export_rows(repo, rows)))])
    ((name, _, workbook),) = attachments(read_eml(eml))
    assert name == "משימות.xlsx" and workbook[:2] == b"PK"
    sent = tmp_path / "received.xlsx"
    sent.write_bytes(workbook)
    # the receiver's own copy of the program: another workspace with the same list of priorities and statuses
    other = create_workspace(str(tmp_path), "של המקבל")
    try:
        sheets = excel.read_workbook(sent)
        headers, data = sheets[excel.TASKS_SHEET]
        results = excel.validate_rows(other.repo, excel.auto_map(headers), data)
        assert [r.status for r in results] == ["ok"]
        summary = excel.commit_import(other.repo, results)
        assert summary.created_tasks == 1
        (imported,) = other.repo.all_tasks(DAY)
        assert (imported.title, imported.responsible_name, imported.current_due) == ("יישור קרן", "דנה אלון", "2026-12-20")
        assert [(s["title"], s["done"]) for s in other.repo.get_task(imported.id)["steps"]] == [("הכנה", True), ("ביצוע", False)]
    finally:
        other.close()


def test_the_workbook_in_memory_is_the_workbook_of_the_file(tmp_path, ws):
    ws.repo.save_task({"title": "משימה אחת"}, [], [])
    data = excel.export_rows(ws.repo, ws.repo.all_tasks(DAY))
    tmp_path = tmp_path / "out"
    tmp_path.mkdir()
    excel.write_tasks_workbook(tmp_path / "a.xlsx", data)
    (tmp_path / "b.xlsx").write_bytes(excel.tasks_workbook_bytes(data))
    first, second = excel.read_workbook(tmp_path / "a.xlsx"), excel.read_workbook(tmp_path / "b.xlsx")
    assert first.keys() == second.keys() == {excel.TASKS_SHEET, excel.SUMMARY_SHEET}
    assert first[excel.TASKS_SHEET] == second[excel.TASKS_SHEET]
    assert [p.name for p in tmp_path.iterdir()] == ["a.xlsx", "b.xlsx"]  # no partial file of the in-memory one


# ------------------------------------------------------------------------------------------------ nothing that reaches a network

FORBIDDEN = {"email", "smtplib", "socket", "_socket", "ssl", "subprocess", "urllib.request", "http", "http.client",
             "quopri", "mimetypes", "ctypes", "select", "selectors", "webbrowser"}  # fmt: skip


@pytest.mark.parametrize("module", ["manager_ist.mailing", "manager_ist.workspace"])
def test_importing_the_module_loads_no_network_or_process_code(module):
    code = f"import sys, {module}\nprint(sorted(m for m in {sorted(FORBIDDEN - {'ctypes'})!r} if m in sys.modules))"
    env = {**os.environ, "PYTHONPATH": str(ROOT), "QT_QPA_PLATFORM": "offscreen"}
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr[-800:]
    assert run.stdout.strip() == "[]"


@pytest.mark.parametrize("path", ["manager_ist/mailing.py", "manager_ist/ui/mail_ui.py"])
def test_the_source_imports_nothing_that_could_reach_a_network_or_start_a_program(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {f"{node.module}.{a.name}" for a in node.names} | {node.module}
    assert {name for name in imported if name.split(".")[0] in FORBIDDEN or name in FORBIDDEN} == set()
    source = (ROOT / path).read_text(encoding="utf-8")
    for word in ("mailto:", "Dispatch", "win32com", "os.system", "Popen", "startfile"):
        assert word not in source
