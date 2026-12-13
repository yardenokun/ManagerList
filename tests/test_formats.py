"""The formats library: its starter content is created whole and once and never touched again, and the Word
files written with the standard library are valid, right to left and open in Word without "Compatibility Mode"."""

import errno
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest
from defusedxml import ElementTree

from manager_ist import catalog, formats, logic

ENGINEERING = catalog.CATALOGS[catalog.ENGINEERING]
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TYPE_DIR = logic.safe_folder_name(ENGINEERING.type_name)
STAGES = {e.code: e for e in ENGINEERING.entries}
WITH_ABBR = [o for e in ENGINEERING.entries for o in e.outputs if o.abbr]


def stage_folder(library, code):
    return library / TYPE_DIR / catalog.folder_name(STAGES[code])


def names(folder):
    return sorted(p.name for p in folder.iterdir())


def docx_part(path, part="word/document.xml"):
    with zipfile.ZipFile(path) as archive:
        return archive.read(part).decode("utf-8")


def paragraphs(path):
    """The text of every paragraph of a Word file made by write_docx."""
    root = ElementTree.fromstring(docx_part(path))
    return ["".join(t.text or "" for t in p.iter(f"{W}t")) for p in root.iter(f"{W}p")]


# ------------------------------------------------------------------------------------------------ the library


def test_the_library_is_a_folder_next_to_the_database_and_nothing_is_looked_up(tmp_path):
    assert formats.library_dir(tmp_path) == tmp_path / "פורמטים"
    assert formats.library_dir(str(tmp_path / "does" / "not" / "exist")).name == formats.LIBRARY_NAME
    assert not (tmp_path / "does").exists()


def test_the_starter_library_has_an_explanation_and_one_word_file_per_abbreviated_document(tmp_path):
    library = formats.ensure_library(tmp_path)
    assert library == formats.library_dir(tmp_path) and library.is_dir()
    assert WITH_ABBR and len(list(library.rglob("*.docx"))) == len(WITH_ABBR)
    assert {p.name for p in library.iterdir()} == {formats.README_NAME, TYPE_DIR}
    # the stages that have a document with an abbreviation, with their names
    assert names(stage_folder(library, "03")) == [
        "בקשת מידע מספקים (RFI).docx", "דוח הוכחת היתכנות (PoC).docx"]
    assert names(stage_folder(library, "04")) == [
        "חלוקה לחבילות עבודה (WBS).docx", "טבלת מעקב דרישות (RTM).docx", "תכולת עבודה (SOW).docx"]
    assert names(stage_folder(library, "09")) == [
        "דוח קבלה במפעל (FAT).docx", "דוח תוצאות (ATR).docx", "טבלת מעקב דרישות מעודכנת (RTM).docx",
        "נוהל בדיקות קבלה (ATP).docx", "סקר מוכנות לבדיקות (TRR).docx"]


def test_every_entry_of_the_catalog_gets_its_folder_so_the_owner_can_drop_files_in(tmp_path):
    library = formats.ensure_library(tmp_path)
    for entry in ENGINEERING.entries:
        folder = library / TYPE_DIR / catalog.folder_name(entry)
        assert folder.is_dir(), entry.code
        assert len(names(folder)) == sum(1 for o in entry.outputs if o.abbr), entry.code


def test_the_explanation_is_hebrew_utf8_with_a_bom_windows_line_ends_and_a_mark_on_every_line(tmp_path):
    raw = (formats.ensure_library(tmp_path) / formats.README_NAME).read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    assert text.endswith("\r\n") and "\n" not in text.replace("\r\n", "")
    lines = text[:-2].split("\r\n")
    assert all(line.startswith("\u200f") for line in lines)
    assert formats.EXAMPLES_NAME in text and formats.LIBRARY_NAME in text
    assert "תבניות כלליות" in text and "לא מוחקת ולא דורסת" in text  # placeholders; nothing deleted or overwritten
    assert "מעתיקה" in text  # the files of a stage are copied into every new project


def test_the_explanation_says_how_step_folders_are_named_and_what_is_not_copied(tmp_path):
    text = (formats.ensure_library(tmp_path) / formats.README_NAME).read_text(encoding="utf-8-sig")
    assert '"04_מפרט ותוכנית עבודה"' in text and '"ניהול פרויקט"' in text  # a stage of the guide: numbered
    assert 'בלי המספר שלו, למשל "הכנה"' in text  # a step typed by hand: its name without the number
    assert "שאין לו מדריך" in text  # also every step of a task type that has no guide
    assert "תיקיות משנה של תיקיית שלב" in text and "50MB" in text and "100 קבצים" in text


def test_a_starter_file_is_a_form_and_the_note_of_the_guide_is_apart_from_the_purpose(tmp_path):
    library = formats.ensure_library(tmp_path)
    sow = paragraphs(stage_folder(library, "04") / "תכולת עבודה (SOW).docx")
    assert sow == [
        "תכולת עבודה (SOW)", "שם הפרויקט:", "תאריך:", "גרסה:", "אחראי:", "", "מטרת המסמך", "יש להשלים.", "",
        "הערה מהמדריך", "מה יימסר, מי יבצע ומתי", "", "תוכן", "", "", "אישורים",
        "שם ותפקיד: ______________    תאריך: __________"]
    # a document without a note has no heading for it
    updated = paragraphs(stage_folder(library, "09") / "טבלת מעקב דרישות מעודכנת (RTM).docx")
    assert updated == [
        "טבלת מעקב דרישות מעודכנת (RTM)", "שם הפרויקט:", "תאריך:", "גרסה:", "אחראי:", "", "מטרת המסמך",
        "יש להשלים.", "", "תוכן", "", "", "אישורים", "שם ותפקיד: ______________    תאריך: __________"]


def test_the_purpose_of_every_starter_file_is_left_to_fill_in_and_a_note_is_only_under_its_own_heading(tmp_path):
    library = formats.ensure_library(tmp_path)
    notes = 0
    for code, item in STAGES.items():
        for output in (o for o in item.outputs if o.abbr):
            title = f"{output.name} ({output.abbr})"
            found = paragraphs(stage_folder(library, code) / f"{logic.safe_folder_name(title)}.docx")
            assert found[found.index("מטרת המסמך") + 1] == "יש להשלים.", output
            if output.note:
                notes += 1
                assert found[found.index("הערה מהמדריך") + 1] == output.note, output
            else:
                assert "הערה מהמדריך" not in found, output
    assert notes >= 7  # the guide gives a note to some of the documents, e.g. "when it is needed"


def test_an_abbreviation_used_by_two_stages_gives_each_its_own_file(tmp_path):
    library = formats.ensure_library(tmp_path)
    assert (stage_folder(library, "04") / "טבלת מעקב דרישות (RTM).docx").is_file()
    assert (stage_folder(library, "09") / "טבלת מעקב דרישות מעודכנת (RTM).docx").is_file()


def test_every_name_the_library_creates_is_safe_for_windows(tmp_path):
    library = formats.ensure_library(tmp_path)
    for path in library.rglob("*"):
        assert not re.search(r'[<>:"/\\|?*\x00-\x1f]', path.name), path.name
        assert path.name == path.name.rstrip(" .") and path.name.split(".")[0].upper() not in ("CON", "NUL", "AUX")
        assert len(str(path)) < 200, path


def test_an_existing_library_is_never_touched(tmp_path):
    library = formats.ensure_library(tmp_path)
    again = formats.ensure_library(tmp_path)
    assert again == library
    # nothing came back after the owner deleted files and nothing was replaced
    gone = stage_folder(library, "04") / "תכולת עבודה (SOW).docx"
    kept = stage_folder(library, "04") / "טבלת מעקב דרישות (RTM).docx"
    gone.unlink()
    (library / formats.README_NAME).unlink()
    kept.write_bytes(b"the owner's own version")
    formats.ensure_library(tmp_path)
    assert not gone.exists() and not (library / formats.README_NAME).exists()
    assert kept.read_bytes() == b"the owner's own version"
    assert len(list(library.rglob("*.docx"))) == len(WITH_ABBR) - 1


def test_an_empty_library_folder_stays_empty(tmp_path):
    (tmp_path / formats.LIBRARY_NAME).mkdir()
    assert formats.ensure_library(tmp_path) == tmp_path / formats.LIBRARY_NAME
    assert list((tmp_path / formats.LIBRARY_NAME).iterdir()) == []


def test_a_file_named_like_the_library_is_not_replaced(tmp_path):
    (tmp_path / formats.LIBRARY_NAME).write_bytes(b"not a folder")
    formats.ensure_library(tmp_path)
    assert (tmp_path / formats.LIBRARY_NAME).read_bytes() == b"not a folder"


def test_a_workspace_folder_that_is_missing_is_an_error_for_the_caller_to_report(tmp_path):
    with pytest.raises(OSError):
        formats.ensure_library(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()


def test_an_existing_library_is_returned_without_making_anything(tmp_path, monkeypatch):
    (tmp_path / formats.LIBRARY_NAME).mkdir()
    monkeypatch.setattr(formats.os, "mkdir", lambda *args, **kwargs: pytest.fail("a temporary folder"))
    assert formats.ensure_library(tmp_path) == tmp_path / formats.LIBRARY_NAME
    assert [p.name for p in tmp_path.iterdir()] == [formats.LIBRARY_NAME]


def test_a_workspace_folder_that_refuses_sub_folders_is_an_error_at_once_and_is_never_retried(tmp_path, monkeypatch):
    """tempfile.mkdtemp takes every PermissionError for a name that exists and tries another name for ever on
    Windows, which locked the window of the program. The count turns such a loop into a failing test, not a hang."""
    calls = []

    def refuse(path, *args, **kwargs):
        calls.append(str(path))
        if len(calls) > 20:
            raise RuntimeError("the folder was asked for again and again")
        raise PermissionError(errno.EACCES, "Access is denied", str(path))

    monkeypatch.setattr(os, "mkdir", refuse)
    with pytest.raises(PermissionError, match="Access is denied"):
        formats.ensure_library(tmp_path)
    assert len(calls) == 1
    monkeypatch.undo()
    assert list(tmp_path.iterdir()) == []


def test_the_library_is_built_in_a_unique_sibling_folder_made_with_a_plain_mkdir(tmp_path, monkeypatch):
    made, real_mkdir = [], os.mkdir

    def record(path, *args, **kwargs):
        made.append((Path(path), args, kwargs))
        real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(tempfile, "mkdtemp", lambda *args, **kwargs: pytest.fail("tempfile.mkdtemp"))
    monkeypatch.setattr(formats.os, "mkdir", record)
    library = formats.ensure_library(tmp_path)
    (temp, args, kwargs), = [call for call in made if call[0].parent == tmp_path]  # the others are inside it
    assert library.is_dir() and not temp.exists()  # published by the rename
    assert re.fullmatch(rf"{formats.LIBRARY_NAME}\.tmp-{os.getpid()}-[0-9a-f]{{8}}", temp.name)
    assert args == () and kwargs == {}  # no mode: mkdtemp's 0o700 cuts the folder off from the inherited permissions


def icacls_lists_inherited_entries(path: Path) -> bool:
    done = subprocess.run(["icacls", str(path)], capture_output=True, timeout=60)
    assert done.returncode == 0, done.stdout
    return b"(I)" in done.stdout  # the flag of an entry that comes down from the parent folder


@pytest.mark.skipif(sys.platform != "win32", reason="permissions of Windows")
def test_the_library_and_its_files_get_the_permissions_the_workspace_folder_hands_down(tmp_path):
    """A colleague who may read the workspace folder on a shared drive must be able to read the formats too: an
    owner-only (protected) folder is what tempfile.mkdtemp made, and the rename kept it."""
    workspace = tmp_path / "workspace"  # pytest's own folder is owner-only, so it gets a folder like a user's
    workspace.mkdir()
    if not icacls_lists_inherited_entries(workspace):
        pytest.skip("the folder made for the test has no inherited permissions to hand down")
    library = formats.ensure_library(workspace)
    starter = next(library.rglob("*.docx"))
    for path in (library, starter.parent, starter, library / formats.README_NAME):
        assert icacls_lists_inherited_entries(path), path


def test_a_failure_half_way_leaves_no_library_and_no_temporary_folder_and_the_next_call_makes_it_whole(
    tmp_path, monkeypatch
):
    real, files, seen = formats.write_docx, [], []

    def fail_on_the_fifth_file(path, title, lines):
        files.append(path)
        seen.append(formats.library_dir(tmp_path).exists())
        if len(files) == 5:
            raise OSError(errno.ENOSPC, "No space left on device")
        real(path, title, lines)

    monkeypatch.setattr(formats, "write_docx", fail_on_the_fifth_file)
    with pytest.raises(OSError, match="No space"):
        formats.ensure_library(tmp_path)
    assert len(files) == 5 and not any(seen)  # the library is built aside and not visible while it is built
    assert list(tmp_path.iterdir()) == []  # neither a half library nor the folder it was built in
    monkeypatch.undo()
    library = formats.ensure_library(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == [formats.LIBRARY_NAME]
    assert (library / formats.README_NAME).is_file() and len(list(library.rglob("*.docx"))) == len(WITH_ABBR)


def test_a_failure_while_publishing_leaves_no_temporary_folder(tmp_path, monkeypatch):
    def refuse(source, target):
        raise PermissionError(errno.EACCES, "Access is denied")

    monkeypatch.setattr(formats.os, "rename", refuse)
    with pytest.raises(PermissionError):
        formats.ensure_library(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_library_made_meanwhile_by_another_program_is_returned_as_it_is_and_no_temporary_folder_is_left(
    tmp_path, monkeypatch
):
    def lose_the_race(source, target):
        os.mkdir(target)  # the other program was faster
        (Path(target) / "theirs.txt").write_bytes(b"theirs")
        raise FileExistsError(errno.EEXIST, "Cannot create a file when that file already exists", str(target))

    monkeypatch.setattr(formats.os, "rename", lose_the_race)
    assert formats.ensure_library(tmp_path) == tmp_path / formats.LIBRARY_NAME
    assert [p.name for p in tmp_path.iterdir()] == [formats.LIBRARY_NAME]
    assert names(tmp_path / formats.LIBRARY_NAME) == ["theirs.txt"]
    assert (tmp_path / formats.LIBRARY_NAME / "theirs.txt").read_bytes() == b"theirs"


# ------------------------------------------------------------------------------------------------ Word files


def test_a_word_file_is_a_zip_of_well_formed_parts_that_the_content_types_declare(tmp_path):
    path = tmp_path / "טופס.docx"
    formats.write_docx(path, "כותרת", ["שורה"])
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == [
            "[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/_rels/document.xml.rels",
            "word/settings.xml"]  # the content types come first
        parts = {name: ElementTree.fromstring(archive.read(name)) for name in archive.namelist()}
    types = "{http://schemas.openxmlformats.org/package/2006/content-types}"
    overrides = {o.get("PartName"): o.get("ContentType") for o in parts["[Content_Types].xml"].iter(f"{types}Override")}
    defaults = {d.get("Extension") for d in parts["[Content_Types].xml"].iter(f"{types}Default")}
    assert overrides == {
        "/word/document.xml":
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
        "/word/settings.xml":
            "application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"}
    assert {"rels", "xml"} <= defaults
    rel = next(iter(parts["_rels/.rels"]))
    assert len(parts["_rels/.rels"]) == 1  # the settings are related to the document, not to the package
    assert rel.get("Target") == "word/document.xml" and rel.get("Type").endswith("/officeDocument")
    assert parts["word/document.xml"].tag == f"{W}document"


def test_the_settings_part_makes_word_open_the_file_in_its_current_mode_not_in_compatibility_mode(tmp_path):
    path = tmp_path / "a.docx"
    formats.write_docx(path, "כותרת", [])
    settings = ElementTree.fromstring(docx_part(path, "word/settings.xml"))
    assert settings.tag == f"{W}settings"
    (setting,) = list(settings.find(f"{W}compat"))
    assert setting.tag == f"{W}compatSetting"
    assert setting.get(f"{W}name") == "compatibilityMode" and setting.get(f"{W}val") == "15"
    assert setting.get(f"{W}uri") == "http://schemas.microsoft.com/office/word"
    rels = ElementTree.fromstring(docx_part(path, "word/_rels/document.xml.rels"))
    (rel,) = list(rels)
    assert rel.get("Target") == "settings.xml"
    assert rel.get("Type") == "http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings"


def test_the_title_is_a_large_bold_paragraph_and_every_line_is_a_paragraph(tmp_path):
    path = tmp_path / "a.docx"
    formats.write_docx(path, "כותרת (ABC)", ["אחת", "", "שלוש"])
    assert paragraphs(path) == ["כותרת (ABC)", "אחת", "", "שלוש"]
    first, *others = ElementTree.fromstring(docx_part(path)).iter(f"{W}p")
    title_run = first.find(f"{W}r/{W}rPr")
    assert title_run.find(f"{W}b") is not None and title_run.find(f"{W}bCs") is not None
    size = int(title_run.find(f"{W}sz").get(f"{W}val"))
    assert size == int(title_run.find(f"{W}szCs").get(f"{W}val")) > 24
    for paragraph in others:
        run = paragraph.find(f"{W}r/{W}rPr")
        if run is not None:
            assert run.find(f"{W}bCs") is None and int(run.find(f"{W}szCs").get(f"{W}val")) <= 24


def test_a_word_file_is_right_to_left_in_hebrew_with_a_complex_script_font(tmp_path):
    path = tmp_path / "a.docx"
    formats.write_docx(path, "כותרת", ["אחת", "", "שתיים"])
    root = ElementTree.fromstring(docx_part(path))
    paragraph_list = list(root.iter(f"{W}p"))
    assert len(paragraph_list) == 4
    for paragraph in paragraph_list:
        assert paragraph.find(f"{W}pPr/{W}bidi") is not None
        assert paragraph.find(f"{W}pPr/{W}jc") is None  # a bidi paragraph starts at the right by itself
    runs = list(root.iter(f"{W}r"))
    assert len(runs) == 3  # an empty line has no run
    for run in runs:
        props = run.find(f"{W}rPr")
        assert props.find(f"{W}rtl") is not None and props.find(f"{W}szCs") is not None
        assert props.find(f"{W}rFonts").get(f"{W}cs") == "Arial"
        assert props.find(f"{W}lang").get(f"{W}bidi") == "he-IL"
    assert root.find(f"{W}body/{W}sectPr/{W}bidi") is not None


def test_the_page_is_a4_with_two_centimetre_margins(tmp_path):
    path = tmp_path / "a.docx"
    formats.write_docx(path, "כותרת", [])
    section = ElementTree.fromstring(docx_part(path)).find(f"{W}body/{W}sectPr")
    page, margins = section.find(f"{W}pgSz"), section.find(f"{W}pgMar")
    assert (page.get(f"{W}w"), page.get(f"{W}h")) == ("11906", "16838")  # 21 x 29.7 cm in twentieths of a point
    for side in ("top", "right", "bottom", "left"):
        assert int(margins.get(f"{W}{side}")) == 1134  # 2 cm
    assert list(section)[-1].tag == f"{W}bidi"  # the order of the schema: page size, margins, ..., bidi


def test_text_is_escaped_and_hebrew_and_spaces_are_kept(tmp_path):
    path = tmp_path / "a.docx"
    title = 'דוח <b> & "חתימה" \'אישור\''
    formats.write_docx(path, title, ["  שורה עם רווחים  ", "5 < 6 && 7 > 3", "a\x00b\x0bc"])
    raw = docx_part(path)
    assert "&lt;b&gt;" in raw and "&amp;" in raw and "&quot;" in raw and "&#x27;" in raw
    assert "<b>" not in raw and "\x00" not in raw and 'xml:space="preserve"' in raw
    assert paragraphs(path) == [title, "  שורה עם רווחים  ", "5 < 6 && 7 > 3", "abc"]


def test_an_existing_file_is_never_overwritten(tmp_path):
    path = tmp_path / "a.docx"
    path.write_bytes(b"the owner's own file")
    with pytest.raises(FileExistsError):
        formats.write_docx(path, "כותרת", ["שורה"])
    assert path.read_bytes() == b"the owner's own file"
    formats.write_docx(tmp_path / "b.docx", "כותרת", [])
    with pytest.raises(FileExistsError):
        formats.write_docx(tmp_path / "b.docx", "כותרת אחרת", [])
    assert paragraphs(tmp_path / "b.docx") == ["כותרת"]


def test_a_file_in_a_missing_folder_is_an_error_not_a_new_folder(tmp_path):
    with pytest.raises(OSError):
        formats.write_docx(tmp_path / "none" / "a.docx", "כותרת", [])
    assert not (tmp_path / "none").exists()


# ------------------------------------------------------------------------------------------------ no network code

NETWORK_MODULES = ("PySide6.QtNetwork", "ssl", "http.client", "urllib.request", "socket")


def test_importing_the_module_loads_no_network_code():
    """The self-test of the packaged exe fails when ssl, http.client or urllib.request is loaded (an `import` of
    xml.sax.saxutils does that), and a fresh interpreter is the only place where this can be seen."""
    code = (
        "import json, sys, manager_ist.formats\n"
        f"banned = {NETWORK_MODULES!r}\n"
        "print(json.dumps([[m for m in banned if m in sys.modules],\n"
        "                  [m for m in sys.modules if m == 'urllib' or m.startswith('urllib.')]]))"
    )
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=root, timeout=60)
    assert done.returncode == 0, done.stderr
    network, urllib_modules = json.loads(done.stdout)
    assert network == []
    # pathlib itself loads the package and urllib.parse (string parsing); nothing of urllib that talks
    assert set(urllib_modules) <= {"urllib", "urllib.parse"}, urllib_modules
