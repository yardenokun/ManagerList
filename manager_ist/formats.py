r"""The formats library of a workspace: ready-made document formats, kept per task type and per step.

The library is the folder "פורמטים" next to workspace.db:
    <workspace>\פורמטים\<task type>\<step folder>\<files>
The step folder of a stage of the guide is numbered ("04_..."); that of a step typed by hand is the step's name
without its number. The owner adds formats by dropping files into the library; folders.py copies the files of a
step's library folder into the folder of that step in a new project (sub-folders, so "דוגמאות", are not copied).
The program only ever creates files here (exclusively): it never deletes, renames or overwrites anything in a
library that exists, and a library that already exists is left exactly as it is.

Worker threads: nothing here touches Qt objects or the sqlite connection.
"""

from __future__ import annotations

import html
import os
import re
import shutil
import zipfile
from pathlib import Path

from manager_ist import catalog, logic

LIBRARY_NAME = "פורמטים"
EXAMPLES_NAME = "דוגמאות"
README_NAME = "הסבר על הפורמטים.txt"

_RLM = "‏"  # makes a line right-to-left in Notepad, also a line that starts with an English abbreviation
_README = (
    "הסבר על ספריית הפורמטים",
    "",
    "ספריית הפורמטים היא אוסף של קבצי פורמט (תבנית) למסמכים, לפי סוג המשימה ולפי שלב בעבודה.",
    "",
    "המבנה:",
    f'    תיקיית "{LIBRARY_NAME}"',
    '        תיקייה אחת לכל סוג משימה, למשל "ניהול פרויקט"',
    '            תיקייה אחת לכל שלב, למשל "04_מפרט ותוכנית עבודה"',
    '                הקבצים של השלב, למשל "תכולת עבודה (SOW).docx"',
    "",
    "שמות תיקיות השלבים:",
    '    תיקיית שלב מהמדריך נקראת עם מספר השלב, למשל "04_מפרט ותוכנית עבודה",',
    '    והיא נמצאת בתוך תיקיית סוג המשימה של המדריך, למשל "ניהול פרויקט".',
    "    תיקיית שלב שהוקלד ידנית (שלב שאינו מהמדריך, וכל שלב בסוג משימה שאין לו מדריך)",
    '    נקראת כמו השלב בלי המספר שלו, למשל "הכנה",',
    "    והיא נמצאת בתוך תיקיית סוג המשימה של המשימה.",
    "",
    "מה התוכנה עושה עם הקבצים:",
    "    כשהתוכנה יוצרת את התיקיות של פרויקט חדש, היא מעתיקה לכל תיקיית שלב בפרויקט",
    "    את הקבצים שנמצאים כאן באותה תיקיית שלב.",
    "    התוכנה לא מעתיקה:",
    f'        תיקיות משנה של תיקיית שלב (לא רק את "{EXAMPLES_NAME}") ואת מה שיש בתוכן',
    "        קבצים גדולים מ-50MB",
    "        יותר מ-100 קבצים בתיקיית שלב אחת (מועתקים 100 הראשונים לפי השם)",
    f'    תיקייה בשם "{EXAMPLES_NAME}" בתוך תיקיית שלב נועדה לדוגמאות להבנה, ואפשר להעתיק ממנה קובץ ידנית.',
    "    כדי להוסיף פורמט או דוגמה, מניחים את הקובץ בתיקייה המתאימה (בסייר הקבצים).",
    "",
    "חשוב לדעת:",
    "    הקבצים שנוצרו כאן בהתחלה הם תבניות כלליות בלבד, שמציינות מקום.",
    "    יש להחליף אותם בפורמטים האמיתיים של הארגון.",
    "    התוכנה לא מוחקת ולא דורסת שום קובץ בספרייה הזו, וקבצים שמחקתם לא יחזרו.",
)

# ------------------------------------------------------------------------------------------------ the library


def library_dir(workspace_folder: str | Path) -> Path:
    """The formats library of a workspace folder. Nothing is looked up on disk."""
    return Path(workspace_folder) / LIBRARY_NAME


def ensure_library(workspace_folder: str | Path) -> Path:
    """Creates the library with its starter content, but only when nothing of that name exists at all: a library
    that exists (even an empty one, even one with files deleted from it, even a plain file) is never touched.
    Returns its path.

    The starter content is the explanation file and, for every catalog, one Word file per document that has an
    English abbreviation in the folder of its stage. They are general placeholders for the organisation's own
    formats. It is all built in a temporary folder next to the library and published with one rename, so a library
    is either complete or absent: a failure half way removes the temporary folder and the next call starts again.
    Any OSError (no permission, no space, the share is gone) is raised at once and never retried: the caller
    decides what to tell the user."""
    library = library_dir(workspace_folder)
    if os.path.lexists(library):
        return library
    # One plain mkdir of a unique name, not tempfile.mkdtemp: on Windows mkdtemp retries every PermissionError
    # (it takes it for a name clash) and so never returns in a folder that refuses sub-folders, and it makes the
    # folder owner-only, which would cut the library off from the permissions the workspace folder passes down.
    temp = Path(workspace_folder) / f"{LIBRARY_NAME}.tmp-{os.getpid()}-{os.urandom(4).hex()}"
    os.mkdir(temp)
    try:
        _fill(temp)
        os.rename(temp, library)
    except BaseException as error:
        shutil.rmtree(temp, ignore_errors=True)  # this call made everything in it
        if isinstance(error, FileExistsError) and os.path.lexists(library):
            return library  # another program published its library first: it is theirs, not touched
        raise
    return library


def _fill(folder: Path) -> None:
    """The starter content of a new library, made inside the empty `folder`."""
    text = "".join(f"{_RLM}{line}\r\n" for line in _README)
    with open(folder / README_NAME, "x", encoding="utf-8-sig", newline="") as file:
        file.write(text)
    for found in catalog.CATALOGS.values():
        for item in found.entries:
            stage = folder / logic.safe_folder_name(found.type_name) / catalog.folder_name(item)
            stage.mkdir(parents=True, exist_ok=True)
            for output in item.outputs:
                if output.abbr:
                    title = f"{output.name} ({output.abbr})"
                    write_docx(stage / f"{logic.safe_folder_name(title)}.docx", title, _starter_lines(output))


def _starter_lines(output: catalog.Output) -> list[str]:
    """The form of a starter file. The purpose is always left to fill in: the note of the guide (which may say
    when the document is needed rather than what it is for) is shown apart, under its own heading."""
    note = ["הערה מהמדריך", output.note, ""] if output.note else []
    return [
        "שם הפרויקט:", "תאריך:", "גרסה:", "אחראי:", "",
        "מטרת המסמך", "יש להשלים.", "",
        *note,
        "תוכן", "", "",
        "אישורים", "שם ותפקיד: ______________    תאריך: __________",
    ]  # fmt: skip


# ------------------------------------------------------------------------------------------------ Word files

_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_CONTENT_TYPES = (
    f'{_XML}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/settings.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
    "</Types>"
)
_ROOT_RELS = (
    f'{_XML}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    f'<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="word/document.xml"/></Relationships>'
)
_DOCUMENT_RELS = (
    f'{_XML}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    f'<Relationship Id="rId1" Type="{_REL}/settings" Target="settings.xml"/></Relationships>'
)
# Without a settings part Word opens the file in "Compatibility Mode" (Word 2007 layout); 15 is Word 2013 and later
_SETTINGS = (
    f'{_XML}<w:settings xmlns:w="{_NS}"><w:compat>'
    '<w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" w:val="15"/>'
    "</w:compat></w:settings>"
)
# A4 (11906 x 16838 twentieths of a point), 2 cm margins (1134), right-to-left section
_SECTION = (
    '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
    '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="709" w:footer="709" w:gutter="0"/>'
    "<w:bidi/></w:sectPr>"
)
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")  # characters XML cannot hold
_TITLE_SIZE, _TEXT_SIZE = 36, 24  # half points


def write_docx(path: str | Path, title: str, lines: list[str]) -> None:
    """Writes a small Word document, right to left, with the standard library only: a large bold title and one
    paragraph per line ("" is an empty paragraph). The file is created exclusively: an existing file raises
    FileExistsError and is not changed."""
    body = _paragraph(title, _TITLE_SIZE, bold=True) + "".join(_paragraph(line, _TEXT_SIZE) for line in lines)
    document = f'{_XML}<w:document xmlns:w="{_NS}"><w:body>{body}{_SECTION}</w:body></w:document>'
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES)
        archive.writestr("_rels/.rels", _ROOT_RELS)
        archive.writestr("word/document.xml", document)
        archive.writestr("word/_rels/document.xml.rels", _DOCUMENT_RELS)
        archive.writestr("word/settings.xml", _SETTINGS)


def _paragraph(text: str, size: int, bold: bool = False) -> str:
    """One right-to-left paragraph (not aligned by hand: a bidi paragraph starts at the right). Hebrew is complex
    script, so its size and weight are the "cs" ones; the plain ones are set too for the Latin letters."""
    look = (
        '<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/>'
        + ("<w:b/><w:bCs/>" if bold else "")
        + f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/><w:rtl/><w:lang w:bidi="he-IL"/>'
    )
    text = html.escape(_NOT_XML.sub("", text), quote=True)  # & < > " ' as references, which XML allows
    run = f'<w:r><w:rPr>{look}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>' if text else ""
    return f'<w:p><w:pPr><w:bidi/><w:spacing w:after="120"/><w:rPr>{look}</w:rPr></w:pPr>{run}</w:p>'
