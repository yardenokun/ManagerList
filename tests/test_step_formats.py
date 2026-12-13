"""Tests of manager_ist/step_formats.py (copying the files and folders attached to a step of a task type into the
formats library) and of the folders that a task gets from those steps (folders.plan_type_steps, look, create).
Everything happens in pytest's temporary folders, with fictional names."""

import ntpath
import os
import re
import stat
from pathlib import Path
from types import SimpleNamespace

import _winapi
import pytest

from manager_ist import folders, formats, logic, step_formats
from manager_ist.repo import UserError

TYPE = "ניהול פרויקט"
STEP = "הכנות"
TEMPLATE = "תבנית.docx"
EXAMPLES = "דוגמאות"


def hebrew(text: str) -> bool:
    return bool(re.search("[\u0590-\u05ff]", text))


def refused(call, *args) -> str:
    """The Hebrew message of the UserError that the call must raise."""
    with pytest.raises(UserError) as error:
        call(*args)
    assert hebrew(str(error.value)), error.value
    return str(error.value)


def snapshot(root: Path) -> dict[str, bytes | None]:
    """Everything under root with the bytes of every file: equal snapshots mean nothing was added, changed or removed."""
    return {p.relative_to(root).as_posix(): (None if p.is_dir() else p.read_bytes()) for p in sorted(root.rglob("*"))}


def listing(root: Path) -> list[str]:
    """Everything under root as sorted relative paths, a folder with a slash at its end."""
    return sorted(p.relative_to(root).as_posix() + ("/" if p.is_dir() else "") for p in root.rglob("*"))


def junction(link: Path, target: Path) -> None:
    _winapi.CreateJunction(str(target), str(link))


@pytest.fixture
def workspace(ws) -> str:
    return str(ws.folder)


@pytest.fixture
def source(tmp_path) -> Path:
    """The folder of the owner's PC that the formats are picked from: a template, a folder of examples (with a
    sub-folder, an empty one and junk) and a lone file."""
    root = tmp_path / "המחשב שלי"
    (root / EXAMPLES / "תת-תיקייה").mkdir(parents=True)
    (root / EXAMPLES / "ריקה").mkdir()
    (root / TEMPLATE).write_bytes(b"TEMPLATE")
    (root / "טבלה.xlsx").write_bytes(b"SHEET")
    (root / EXAMPLES / "א.docx").write_bytes(b"EX-A")
    (root / EXAMPLES / "תת-תיקייה" / "ב.xlsx").write_bytes(b"EX-B")
    for junk in (".hidden", "~$א.docx", "desktop.ini", "Thumbs.db"):
        (root / EXAMPLES / junk).write_bytes(b"junk")
    (root / EXAMPLES / ".git").mkdir()
    (root / EXAMPLES / ".git" / "config").write_bytes(b"junk")
    return root


def library_of(workspace: str) -> Path:
    return Path(workspace) / formats.LIBRARY_NAME


def attach(workspace: str, path: Path | str, type_name: str = TYPE, step: str = STEP) -> str:
    return step_formats.attach(workspace, type_name, step, str(path))


# ------------------------------------------------------------------------------------------ what a path holds


def test_files_of_a_file_is_its_name_and_size(source):
    assert step_formats.files_of(str(source / TEMPLATE)) == ([(TEMPLATE, 8)], "")


def test_files_of_a_folder_is_every_file_in_it_by_name_without_junk_and_with_names_relative_to_its_parent(source):
    files, reason = step_formats.files_of(str(source / EXAMPLES))
    assert reason == ""
    assert files == [(f"{EXAMPLES}\\א.docx", 4), (f"{EXAMPLES}\\תת-תיקייה\\ב.xlsx", 4)]  # the empty folder is no file


def test_a_file_that_is_chosen_by_itself_is_copied_whatever_its_name(tmp_path):
    (tmp_path / ".env.docx").write_bytes(b"x")
    assert step_formats.files_of(str(tmp_path / ".env.docx")) == ([(".env.docx", 1)], "")


@pytest.mark.parametrize(("name", "junk"), [
    (".hidden", True), ("~$a.docx", True), ("Desktop.INI", True), ("thumbs.db", True), ("a.docx", False),
    ("~a.docx", False), ("$a.docx", False), ("דוגמאות", False),
])  # fmt: skip
def test_what_is_junk(name, junk):
    assert step_formats.is_junk(name) is junk


def test_what_cannot_be_used_says_why(tmp_path):
    (tmp_path / "ריקה").mkdir()
    (tmp_path / "רק זבל").mkdir()
    (tmp_path / "רק זבל" / "desktop.ini").write_bytes(b"x")
    assert step_formats.files_of(str(tmp_path / "אין")) == ([], step_formats.NOT_FOUND)
    assert step_formats.files_of(str(tmp_path / "ריקה")) == ([], step_formats.NO_FILES)
    assert step_formats.files_of(str(tmp_path / "רק זבל")) == ([], step_formats.NO_FILES)
    assert step_formats.files_of(str(tmp_path / "ריקה" / "x" / "y")) == ([], step_formats.NOT_FOUND)  # a path under a folder
    (tmp_path / "קובץ").write_bytes(b"x")
    assert step_formats.files_of(str(tmp_path / "קובץ" / "x")) == ([], step_formats.NOT_FOUND)  # under a file


def test_a_junction_is_not_followed_not_at_the_top_and_not_inside(tmp_path, source):
    junction(tmp_path / "קיצור", source)
    assert step_formats.files_of(str(tmp_path / "קיצור")) == ([], step_formats.NOT_PLAIN)
    junction(source / EXAMPLES / "קישור", tmp_path)
    assert step_formats.files_of(str(source / EXAMPLES)) == ([], step_formats.NOT_PLAIN)  # one junction refuses the folder


def test_a_symbolic_link_is_not_followed(tmp_path, source):
    try:
        os.symlink(source / TEMPLATE, tmp_path / "קישור.docx")
        os.symlink(source / EXAMPLES, tmp_path / "קישור", target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make symbolic links")
    assert step_formats.files_of(str(tmp_path / "קישור.docx")) == ([], step_formats.NOT_PLAIN)
    assert step_formats.files_of(str(tmp_path / "קישור")) == ([], step_formats.NOT_PLAIN)
    os.symlink(source / TEMPLATE, source / EXAMPLES / "קישור.docx")
    assert step_formats.files_of(str(source / EXAMPLES)) == ([], step_formats.NOT_PLAIN)


def test_an_item_that_is_neither_a_file_nor_a_folder_is_not_plain(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "lstat", lambda path: SimpleNamespace(st_mode=stat.S_IFCHR, st_size=0, st_reparse_tag=0))
    assert step_formats.files_of(str(tmp_path / "device")) == ([], step_formats.NOT_PLAIN)


def test_an_unreadable_folder_is_reported_not_raised(tmp_path, monkeypatch):
    (tmp_path / "תיקייה").mkdir()
    (tmp_path / "תיקייה" / "a.docx").write_bytes(b"x")

    def refuse(path):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(os, "scandir", refuse)
    assert step_formats.files_of(str(tmp_path / "תיקייה")) == ([], step_formats.UNREADABLE)


def test_the_limits_are_files_and_bytes_of_one_attached_item(tmp_path, monkeypatch):
    folder = tmp_path / "תיקייה"
    folder.mkdir()
    for number in range(3):
        (folder / f"{number}.txt").write_bytes(b"1234")
    monkeypatch.setattr(step_formats, "LIMIT_FILES", 3)
    monkeypatch.setattr(step_formats, "LIMIT_BYTES", 12)
    assert step_formats.files_of(str(folder))[1] == ""  # exactly at both limits
    (folder / "3.txt").write_bytes(b"1")
    assert step_formats.files_of(str(folder)) == ([], step_formats.TOO_MANY)
    (folder / "3.txt").unlink()
    (folder / "2.txt").write_bytes(b"12345")
    assert step_formats.files_of(str(folder)) == ([], step_formats.TOO_BIG)
    (folder / "big.bin").write_bytes(b"x" * 13)
    assert step_formats.files_of(str(folder / "big.bin")) == ([], step_formats.TOO_BIG)  # a lone file too


def test_the_limits_are_the_documented_ones():
    assert (step_formats.LIMIT_FILES, step_formats.LIMIT_BYTES) == (2000, 500 * 1024 * 1024)
    assert "2000" in step_formats.TOO_MANY and "500MB" in step_formats.TOO_BIG
    assert all(hebrew(text) for text in (step_formats.NOT_FOUND, step_formats.UNREADABLE, step_formats.NOT_PLAIN,
                                         step_formats.TOO_MANY, step_formats.TOO_BIG, step_formats.NO_FILES))  # fmt: skip


# ------------------------------------------------------------------------------------------ attach: copying


def test_a_file_is_copied_under_its_type_and_step_and_the_relative_path_is_returned(workspace, source):
    rel = attach(workspace, source / TEMPLATE)
    assert rel == f"{TYPE}\\{STEP}\\{TEMPLATE}"
    assert (library_of(workspace) / TYPE / STEP / TEMPLATE).read_bytes() == b"TEMPLATE"
    assert (source / TEMPLATE).read_bytes() == b"TEMPLATE"  # the original is as it was


def test_a_folder_is_copied_with_everything_in_it_but_junk_and_empty_folders(workspace, source):
    rel = attach(workspace, source / EXAMPLES)
    assert rel == f"{TYPE}\\{STEP}\\{EXAMPLES}"
    copy = library_of(workspace) / TYPE / STEP
    assert listing(copy) == [f"{EXAMPLES}/", f"{EXAMPLES}/א.docx", f"{EXAMPLES}/תת-תיקייה/", f"{EXAMPLES}/תת-תיקייה/ב.xlsx"]
    assert (copy / EXAMPLES / "תת-תיקייה" / "ב.xlsx").read_bytes() == b"EX-B"


def test_a_path_with_slashes_spaces_and_dots_is_taken_as_it_is_written(workspace, source):
    rel = attach(workspace, f"  {str(source).replace(chr(92), '/')}/./{EXAMPLES}/  ")
    assert rel == f"{TYPE}\\{STEP}\\{EXAMPLES}"


def test_the_library_is_made_with_its_starter_files_when_it_is_not_there_and_not_when_the_item_is_refused(workspace, source):
    assert not library_of(workspace).exists()
    refused(step_formats.attach, workspace, TYPE, STEP, str(source / "אין כזה"))
    assert not library_of(workspace).exists()  # nothing is made for an attach that fails
    attach(workspace, source / TEMPLATE)
    assert (library_of(workspace) / formats.README_NAME).is_file()  # the starter files are there as always


def test_an_existing_library_keeps_all_its_files_exactly(workspace, source):
    formats.ensure_library(workspace)
    own = library_of(workspace) / TYPE / STEP
    own.mkdir(parents=True)
    (own / TEMPLATE).write_bytes(b"MY OWN, NOT TO BE TOUCHED")
    (library_of(workspace) / "שלי.txt").write_bytes(b"mine")
    before = snapshot(library_of(workspace))
    attach(workspace, source / TEMPLATE)
    attach(workspace, source / EXAMPLES)
    after = snapshot(library_of(workspace))
    assert {key: value for key, value in after.items() if key in before} == before  # nothing changed or went
    assert set(after) - set(before) == {
        f"{TYPE}/{STEP}/{TEMPLATE[:-5]}-2.docx", f"{TYPE}/{STEP}/{EXAMPLES}", f"{TYPE}/{STEP}/{EXAMPLES}/א.docx",
        f"{TYPE}/{STEP}/{EXAMPLES}/תת-תיקייה", f"{TYPE}/{STEP}/{EXAMPLES}/תת-תיקייה/ב.xlsx",
    }  # fmt: skip


def test_a_name_that_is_taken_gets_two_then_three(workspace, source):
    rels = [attach(workspace, source / TEMPLATE) for _ in range(3)]
    assert [ntpath.basename(rel) for rel in rels] == [TEMPLATE, "תבנית-2.docx", "תבנית-3.docx"]
    assert len(set(rels)) == 3
    folders_ = [ntpath.basename(attach(workspace, source / EXAMPLES)) for _ in range(2)]
    assert folders_ == [EXAMPLES, f"{EXAMPLES}-2"]
    copy = library_of(workspace) / TYPE / STEP
    assert (copy / f"{EXAMPLES}-2" / "תת-תיקייה" / "ב.xlsx").read_bytes() == b"EX-B"  # the inside is not renamed


def test_a_taken_name_is_compared_the_way_windows_does_and_a_dot_in_a_folder_name_is_not_an_extension(workspace, tmp_path):
    (tmp_path / "v1.2").mkdir()
    (tmp_path / "v1.2" / "a.txt").write_bytes(b"x")
    assert attach(workspace, tmp_path / "v1.2").endswith("\\v1.2")
    assert attach(workspace, tmp_path / "v1.2").endswith("\\v1.2-2")  # not "v1-2.2"
    for folder, name in (("אחד", "report.docx"), ("שניים", "Report.DOCX")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).write_bytes(folder.encode())
    assert attach(workspace, tmp_path / "אחד" / "report.docx").endswith("\\report.docx")
    second = attach(workspace, tmp_path / "שניים" / "Report.DOCX")  # the same name for Windows
    assert second.endswith("\\Report-2.DOCX")
    assert (library_of(workspace) / ntpath.normpath(second)).read_bytes() == "שניים".encode()


def test_the_type_name_and_the_step_title_are_made_safe_for_windows(workspace, source):
    rel = attach(workspace, source / TEMPLATE, 'סוג: "מסוכן"/עם?', "שלב  <1>|")
    assert rel == f"{logic.safe_folder_name('סוג: מסוכן/עם?')}\\{logic.safe_folder_name('שלב <1>|')}\\{TEMPLATE}"
    assert "סוג מסוכן עם" in rel and "שלב 1" in rel and not re.search('[<>:"/|?*]', rel)
    assert (library_of(workspace) / ntpath.normpath(rel)).read_bytes() == b"TEMPLATE"
    assert attach(workspace, source / TEMPLATE, "   ", "CON").split("\\")[:2] == ["סוג משימה", "_CON"]
    assert attach(workspace, source / TEMPLATE, TYPE, " . ").split("\\")[1] == "שלב"


def test_the_formats_of_two_steps_and_two_types_stay_apart(workspace, source):
    rels = [attach(workspace, source / TEMPLATE, TYPE, "א"), attach(workspace, source / TEMPLATE, TYPE, "ב"),
            attach(workspace, source / TEMPLATE, "סוג אחר", "א")]  # fmt: skip
    assert rels == [f"{TYPE}\\א\\{TEMPLATE}", f"{TYPE}\\ב\\{TEMPLATE}", f"סוג אחר\\א\\{TEMPLATE}"]


def test_a_workspace_folder_with_a_long_hebrew_name_works(tmp_path):
    workspace = tmp_path / ("סביבה " * 6).strip()
    workspace.mkdir()
    (tmp_path / "מקור").mkdir()
    (tmp_path / "מקור" / TEMPLATE).write_bytes(b"x")
    assert attach(str(workspace), tmp_path / "מקור" / TEMPLATE).endswith(TEMPLATE)


# ------------------------------------------------------------------------------------------ attach: refusals


@pytest.mark.parametrize("path", ["", "   ", None, "תבנית.docx", "..\\x.docx", "\\x.docx", "C:x.docx"])
def test_a_path_that_is_not_the_full_path_of_a_file_or_folder_is_refused(workspace, path):
    assert refused(step_formats.attach, workspace, TYPE, STEP, path) == "הנתיב שנבחר אינו נתיב מלא של קובץ או של תיקייה"
    assert not library_of(workspace).exists()


@pytest.mark.parametrize("path", ["C:", "C:\\", "e:/", " D:\\ "])
def test_a_whole_drive_is_refused_and_says_so(workspace, path):
    assert "כונן שלם" in refused(step_formats.attach, workspace, TYPE, STEP, path)
    assert not library_of(workspace).exists()


def test_what_is_not_there_has_no_file_or_nothing_plain_is_refused_with_the_reason(workspace, tmp_path, source):
    (tmp_path / "ריקה").mkdir()
    for path, reason in ((tmp_path / "אין", step_formats.NOT_FOUND), (tmp_path / "ריקה", step_formats.NO_FILES),
                         (source / EXAMPLES / "ריקה", step_formats.NO_FILES)):  # fmt: skip
        assert refused(step_formats.attach, workspace, TYPE, STEP, str(path)) == f"לא ניתן לצרף את מה שנבחר: {reason}"
    assert not library_of(workspace).exists()


def test_a_folder_with_a_junction_inside_is_refused_whole_and_nothing_is_copied(workspace, tmp_path, source):
    junction(source / EXAMPLES / "קישור", tmp_path)
    assert step_formats.NOT_PLAIN in refused(step_formats.attach, workspace, TYPE, STEP, str(source / EXAMPLES))
    assert step_formats.NOT_PLAIN in refused(step_formats.attach, workspace, TYPE, STEP, str(source / EXAMPLES / "קישור"))
    assert not library_of(workspace).exists()


def test_over_the_limits_is_refused_and_exactly_at_them_is_not(workspace, source, monkeypatch):
    monkeypatch.setattr(step_formats, "LIMIT_FILES", 2)
    attach(workspace, source / EXAMPLES)  # two files
    monkeypatch.setattr(step_formats, "LIMIT_FILES", 1)
    assert step_formats.TOO_MANY in refused(step_formats.attach, workspace, TYPE, STEP, str(source / EXAMPLES))
    monkeypatch.setattr(step_formats, "LIMIT_BYTES", 7)
    assert step_formats.TOO_BIG in refused(step_formats.attach, workspace, TYPE, STEP, str(source / TEMPLATE))
    assert [p.name for p in (library_of(workspace) / TYPE / STEP).iterdir()] == [EXAMPLES]  # only the first attach


def test_the_library_itself_and_what_holds_it_or_lies_in_it_are_refused(workspace, source, tmp_path):
    formats.ensure_library(workspace)
    library = library_of(workspace)
    inside = library / TYPE / STEP
    inside.mkdir(parents=True)
    (inside / TEMPLATE).write_bytes(b"x")
    before = snapshot(library)
    for path in (library, inside, inside / TEMPLATE, library / formats.README_NAME, Path(workspace), tmp_path,
                 Path(str(library).upper()), Path(workspace) / ".." / Path(workspace).name / formats.LIBRARY_NAME):  # fmt: skip
        assert "תיקיית הפורמטים" in refused(step_formats.attach, workspace, TYPE, STEP, str(path)), path
    assert snapshot(library) == before


def test_a_junction_to_the_library_cannot_be_used_to_copy_it_into_itself(workspace, tmp_path):
    formats.ensure_library(workspace)
    junction(tmp_path / "דרך הקישור", library_of(workspace))
    (library_of(workspace) / "קובץ.txt").write_bytes(b"x")
    assert step_formats.NOT_PLAIN in refused(step_formats.attach, workspace, TYPE, STEP, str(tmp_path / "דרך הקישור"))
    through = tmp_path / "דרך הקישור" / "קובץ.txt"  # a plain file, reached through the link: the library by another way
    assert "תיקיית הפורמטים" in refused(step_formats.attach, workspace, TYPE, STEP, str(through))


def test_a_source_that_is_next_to_the_library_with_a_similar_name_is_not_taken_for_the_library(workspace, tmp_path):
    (Path(workspace) / "פורמטים-שלי").mkdir()
    (Path(workspace) / "פורמטים-שלי" / "a.docx").write_bytes(b"x")
    assert attach(workspace, Path(workspace) / "פורמטים-שלי").endswith("\\פורמטים-שלי")


def test_a_destination_path_that_is_too_long_is_refused_and_nothing_is_made(workspace, tmp_path):
    long_step = "ש" * 70
    deep = tmp_path / "מקור"
    deep.mkdir()
    name = "ק" * 150 + ".txt"
    (deep / name).write_bytes(b"x")
    message = refused(step_formats.attach, workspace, "ס" * 70, long_step, str(deep / name))
    assert "ארוך מדי" in message and str(step_formats.MAX_FILE_PATH) in message
    assert not library_of(workspace).exists()


def test_the_longest_path_that_fits_is_copied_and_one_character_more_is_not(workspace, tmp_path):
    (tmp_path / "מקור").mkdir()
    base = os.path.join(library_of(workspace), "סוג", "שלב") + "\\"
    fits = "ק" * (step_formats.MAX_FILE_PATH - len(base) - len(".txt")) + ".txt"
    (tmp_path / "מקור" / fits).write_bytes(b"x")
    (tmp_path / "מקור" / (fits[:-4] + "ק.txt")).write_bytes(b"x")
    assert logic.path_length(base + fits) == step_formats.MAX_FILE_PATH
    assert attach(workspace, tmp_path / "מקור" / fits, "סוג", "שלב") == f"סוג\\שלב\\{fits}"
    assert "ארוך מדי" in refused(step_formats.attach, workspace, "סוג", "שלב", str(tmp_path / "מקור" / (fits[:-4] + "ק.txt")))


def test_a_path_is_counted_in_utf16_units_like_windows_does(workspace, tmp_path):
    (tmp_path / "מקור").mkdir()
    base = os.path.join(library_of(workspace), "סוג", "שלב") + "\\"
    room = step_formats.MAX_FILE_PATH - len(base) - len(".txt")
    name = "\U0001F600" * (room // 2 + 1) + ".txt"  # fewer characters than the room, more UTF-16 units
    assert len(base + name) <= step_formats.MAX_FILE_PATH < logic.path_length(base + name)
    (tmp_path / "מקור" / name).write_bytes(b"x")
    assert "ארוך מדי" in refused(step_formats.attach, workspace, "סוג", "שלב", str(tmp_path / "מקור" / name))


def test_a_copy_that_fails_half_way_leaves_nothing_of_itself_and_no_row_is_needed(workspace, source, monkeypatch):
    attach(workspace, source / TEMPLATE)  # an earlier one stays
    copy = library_of(workspace) / TYPE / STEP
    before = snapshot(library_of(workspace))
    real, calls = step_formats.shutil.copyfileobj, []

    def failing(original, target):
        calls.append(1)
        if len(calls) == 2:  # the second file of the folder: half of it is written, then the disk is full
            target.write(b"half")
            raise OSError(28, "No space left on device")
        real(original, target)

    monkeypatch.setattr(step_formats.shutil, "copyfileobj", failing)
    with pytest.raises(UserError) as error:
        step_formats.attach(workspace, TYPE, STEP, str(source / EXAMPLES))
    assert hebrew(str(error.value)) and "לא צורף דבר" in str(error.value)
    assert isinstance(error.value.__cause__, OSError) and len(calls) == 2
    assert snapshot(library_of(workspace)) == before and copy.is_dir()  # the earlier copy and the starter files stay


def test_a_file_that_goes_away_while_copying_is_a_failure_too(workspace, source, monkeypatch):
    real = step_formats.files_of

    def gone(path):
        found = real(path)
        (source / EXAMPLES / "תת-תיקייה" / "ב.xlsx").unlink()  # deleted after it was listed
        return found

    monkeypatch.setattr(step_formats, "files_of", gone)
    assert "לא צורף דבר" in refused(step_formats.attach, workspace, TYPE, STEP, str(source / EXAMPLES))
    assert not any((library_of(workspace) / TYPE / STEP).rglob("*"))


def test_a_library_that_cannot_be_made_is_a_failure_with_a_message_not_a_crash(workspace, source, monkeypatch):
    def refuse(_workspace):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(formats, "ensure_library", refuse)
    with pytest.raises(UserError) as error:
        step_formats.attach(workspace, TYPE, STEP, str(source / TEMPLATE))
    assert isinstance(error.value.__cause__, PermissionError) and hebrew(str(error.value))


def test_the_full_path_of_a_format_is_inside_the_library_or_empty(workspace):
    library = str(library_of(workspace))
    assert step_formats.format_path(workspace, f"{TYPE}\\{STEP}\\{TEMPLATE}") == f"{library}\\{TYPE}\\{STEP}\\{TEMPLATE}"
    assert step_formats.format_path(workspace, f"{TYPE}/{STEP}") == f"{library}\\{TYPE}\\{STEP}"
    for bad in ("", "  ", "..\\x", "C:\\x", "\\x", "a\\..\\..\\b", "a:b"):
        assert step_formats.format_path(workspace, bad) == ""


# ------------------------------------------------------------------------------------------ with the repository


def test_the_formats_of_a_step_are_rows_and_deleting_the_step_or_the_type_leaves_the_files(ws, source):
    repo, workspace = ws.repo, str(ws.folder)
    kind = repo.add_item("task_type", TYPE + " שלי")
    a, b = repo.set_type_step_rows(kind, [{"title": "א", "mode": "suggested"}, {"title": "ב"}])
    for step, title, path in ((a, "א", source / TEMPLATE), (a, "א", source / EXAMPLES), (b, "ב", source / TEMPLATE)):
        repo.add_step_format(step, step_formats.attach(workspace, repo.list_items("task_type")[-1]["name"], title, str(path)))
    before = snapshot(library_of(workspace))
    repo.remove_step_format(repo.type_step_rows(kind)[0]["formats"][0]["id"])  # a row goes, not a file
    repo.set_type_step_rows(kind, [{"id": b, "title": "ב"}])  # a step goes with its rows, not its files
    with repo.conn:
        repo.conn.execute("DELETE FROM task_type WHERE id = ?", (kind,))  # a type goes with its steps, not their files
    assert repo.conn.execute("SELECT COUNT(*) FROM type_step_format").fetchone()[0] == 0
    assert snapshot(library_of(workspace)) == before


# ------------------------------------------------------------------------------------------ the folders of a task


def attached_library(workspace: str, source: Path) -> tuple[str, list[str]]:
    """The library with a template, a folder of examples and a lone file attached to one step; returns the library
    path and the relative paths."""
    rels = [attach(workspace, source / TEMPLATE), attach(workspace, source / EXAMPLES), attach(workspace, source / "טבלה.xlsx")]
    return str(library_of(workspace)), rels


def step_item(rels, folder="תיקיית הכנות"):
    return {"folder": folder, "formats": rels}


def test_the_plan_is_the_task_folder_then_one_item_per_step_and_the_disk_is_not_touched(tmp_path):
    task = str(tmp_path / "לא קיימת" / "משימה")
    items = folders.plan_type_steps(task, [step_item(["a\\b.docx"], "תיקיית א"), step_item([], "ב")], str(tmp_path / "ספרייה"))
    assert [(i.kind, i.index, i.name) for i in items] == [("project", -1, "משימה"), ("step", 0, "תיקיית א"), ("step", 1, "ב")]
    assert [i.path for i in items] == [task, task + "\\תיקיית א", task + "\\ב"]
    assert items[1].attached == ("a\\b.docx",) and items[2].attached == ()
    assert items[1].source == items[2].source == str(tmp_path / "ספרייה") and items[0].source == ""
    assert all(i.readme == "" and i.readme_text == "" for i in items)  # no explanation file for these
    assert not (tmp_path / "לא קיימת").exists()
    assert folders.plan_type_steps(task, [], "") == items[:1]


def test_the_folder_name_of_a_plan_is_made_safe_and_never_empty(tmp_path):
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item([], 'א/ב:ג?"'), step_item([], ""), step_item([], "ד" * 90),
                                                              step_item([], "CON"), {"formats": []}], "x")  # fmt: skip
    assert [i.name for i in items[1:]] == ["א ב ג", "שלב", "ד" * 60, "_CON", "שלב"]


@pytest.mark.parametrize("path", ["", "   ", "relative\\path", "\\no-drive", "C:", "C:\\"])
def test_the_task_folder_must_be_a_full_path(path):
    with pytest.raises(ValueError, match="נתיב תיקיית הפרויקט חייב להיות מלא"):
        folders.plan_type_steps(path, [], "x")


def test_which_steps_ask_for_a_folder_and_with_which_name():
    assert folders.type_step_folder({"title": "הכנות", "folder_name": "", "formats": []}) == ""
    assert folders.type_step_folder({"title": "הכנות", "folder_name": "תיקייה", "formats": []}) == "תיקייה"
    assert folders.type_step_folder({"title": "הכנות", "folder_name": "", "formats": [{"id": 1, "rel_path": "a\\b"}]}) == "הכנות"
    assert folders.type_step_folder({"title": "א/ב: ג", "folder_name": "", "formats": [{"id": 1, "rel_path": "a"}]}) == "א ב ג"
    assert folders.type_step_folder({"title": "ד" * 90, "folder_name": "", "formats": [{"id": 1, "rel_path": "a"}]}) == "ד" * 60
    assert folders.type_step_folder({"title": "///", "folder_name": "", "formats": [{"id": 1, "rel_path": "a"}]}) == "שלב"
    assert folders.type_step_folder({"title": "הכנות", "folder_name": "תיקייה", "formats": [{"id": 1, "rel_path": "a"}]}) == "תיקייה"


def test_look_and_create_make_the_folder_with_every_attached_file_and_folder(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    task = tmp_path / "משימה"
    items = folders.plan_type_steps(str(task), [step_item(rels)], library)
    looks = folders.look(items)
    assert [look.state for look in looks] == ["new", "new"]
    assert looks[1].adds == (TEMPLATE, f"{EXAMPLES}\\א.docx", f"{EXAMPLES}\\תת-תיקייה\\ב.xlsx", "טבלה.xlsx")
    assert not task.exists()  # looking makes nothing
    outcomes = folders.create(items, {-1, 0})
    assert [(o.index, o.ready, o.refused, o.error) for o in outcomes] == [(-1, True, (), ""), (0, True, (), "")]
    folder = task / "תיקיית הכנות"
    assert listing(folder) == sorted([TEMPLATE, "טבלה.xlsx", f"{EXAMPLES}/", f"{EXAMPLES}/א.docx", f"{EXAMPLES}/תת-תיקייה/",
                                      f"{EXAMPLES}/תת-תיקייה/ב.xlsx"])  # fmt: skip
    assert (folder / EXAMPLES / "תת-תיקייה" / "ב.xlsx").read_bytes() == b"EX-B" and (folder / TEMPLATE).read_bytes() == b"TEMPLATE"
    assert outcomes[1].path == str(folder)


def test_the_library_is_left_as_it_is_by_a_task_folder(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    before = snapshot(library_of(workspace))
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels)], library)
    folders.look(items)
    folders.create(items, {-1, 0})
    assert snapshot(library_of(workspace)) == before


def test_a_second_run_changes_nothing_and_is_not_an_error(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels)], library)
    folders.create(items, {-1, 0})
    before = snapshot(tmp_path / "משימה")
    again = folders.create(items, {-1, 0})
    assert snapshot(tmp_path / "משימה") == before
    assert all(o.ready and o.refused == () and o.error == "" for o in again)
    assert [look.adds for look in folders.look(items)] == [(), ()] and folders.look(items)[1].state == "exists"


def test_what_exists_in_the_folder_is_never_replaced_and_only_what_is_missing_is_added(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    folder = tmp_path / "משימה" / "תיקיית הכנות"
    (folder / EXAMPLES / "תת-תיקייה").mkdir(parents=True)
    (folder / TEMPLATE).write_bytes(b"MY OWN TEMPLATE")
    (folder / EXAMPLES / "א.docx").write_bytes(b"MY OWN EXAMPLE")
    (folder / "טבלה.xlsx").mkdir()  # a folder where a file would go: left alone, not an error
    (folder / "שלי.txt").write_bytes(b"mine")
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels)], library)
    assert folders.look(items)[1].adds == (f"{EXAMPLES}\\תת-תיקייה\\ב.xlsx",)
    before = snapshot(folder)
    (outcome,) = folders.create(items, {0})
    assert outcome.ready and outcome.error == ""
    after = snapshot(folder)
    assert {key: value for key, value in after.items() if key in before} == before
    assert set(after) - set(before) == {f"{EXAMPLES}/תת-תיקייה/ב.xlsx"}


def test_a_file_where_a_folder_of_the_attached_item_should_be_is_reported_and_the_rest_is_copied(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    folder = tmp_path / "משימה" / "תיקיית הכנות"
    folder.mkdir(parents=True)
    (folder / EXAMPLES).write_bytes(b"a file named like the folder")
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels)], library)
    (outcome,) = folders.create(items, {0})
    assert outcome.ready and outcome.error.startswith("הקובץ") and "ועוד תקלה אחת" in outcome.error
    assert (folder / EXAMPLES).read_bytes() == b"a file named like the folder"
    assert (folder / TEMPLATE).read_bytes() == b"TEMPLATE" and (folder / "טבלה.xlsx").is_file()


def test_a_missing_attached_item_is_told_and_the_others_are_still_copied(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    (library_of(workspace) / TYPE / STEP / TEMPLATE).unlink()  # deleted by hand from the library
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels)], library)
    assert TEMPLATE not in folders.look(items)[1].adds
    outcomes = folders.create(items, {-1, 0})
    assert outcomes[1].ready and outcomes[1].error == ""
    assert outcomes[1].refused == (f"{folders._ltr(TEMPLATE)} ({step_formats.NOT_FOUND})",)
    assert listing(tmp_path / "משימה" / "תיקיית הכנות") == sorted(
        ["טבלה.xlsx", f"{EXAMPLES}/", f"{EXAMPLES}/א.docx", f"{EXAMPLES}/תת-תיקייה/", f"{EXAMPLES}/תת-תיקייה/ב.xlsx"]
    )


def test_a_library_that_is_not_there_or_not_readable_makes_the_folder_and_tells_what_is_missing(workspace, source, tmp_path, monkeypatch):
    _library, rels = attached_library(workspace, source)
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels)], str(tmp_path / "אין ספרייה"))
    assert folders.look(items)[1].adds == ()
    outcomes = folders.create(items, {-1, 0})
    assert outcomes[1].ready and outcomes[1].error == "" and len(outcomes[1].refused) == 3
    assert all(step_formats.NOT_FOUND in text for text in outcomes[1].refused)
    assert listing(tmp_path / "משימה") == ["תיקיית הכנות/"]

    def refuse(path):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(os, "scandir", refuse)  # the library is there, but cannot be read (no permission, server down)
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels)], str(library_of(workspace)))
    (outcome,) = folders.create(items, {0})
    assert outcome.ready and outcome.error == "" and all(step_formats.UNREADABLE in text for text in outcome.refused)


def test_an_attached_path_that_tries_to_leave_the_library_is_refused(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    (tmp_path / "סוד.txt").write_bytes(b"outside")
    (Path(workspace) / "סוד של סביבה.txt").write_bytes(b"in the workspace folder")
    hostile = ["..\\סוד של סביבה.txt", f"{TYPE}\\..\\..\\סוד של סביבה.txt", str(tmp_path / "סוד.txt"), "C:סוד.txt", "\\סוד.txt",
               f"{TYPE}\\{STEP}\\{TEMPLATE}:stream", "", "   "]  # fmt: skip
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item([*hostile, rels[0]])], library)
    assert folders.look(items)[1].adds == (TEMPLATE,)
    (outcome,) = folders.create(items, {-1, 0})[1:]
    assert len(outcome.refused) == len(hostile) and all("הנתיב אינו תקין" in text for text in outcome.refused)
    assert listing(tmp_path / "משימה" / "תיקיית הכנות") == [TEMPLATE]


def test_a_blank_library_is_not_taken_for_the_current_folder(workspace, source, tmp_path, monkeypatch):
    _library, rels = attached_library(workspace, source)
    monkeypatch.chdir(library_of(workspace))  # where a relative path would find the formats
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item([f"{TYPE}\\{STEP}\\{TEMPLATE}"])], "")
    assert folders.look(items)[1].adds == ()
    assert folders.create(items, {-1, 0})[1].refused == (f"{folders._ltr(TEMPLATE)} (הנתיב אינו תקין)",)


def test_a_junction_put_into_the_library_later_is_not_followed(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    junction(library_of(workspace) / TYPE / STEP / EXAMPLES / "קישור", tmp_path)
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels)], library)
    assert EXAMPLES + "\\א.docx" not in folders.look(items)[1].adds
    (outcome,) = folders.create(items, {-1, 0})[1:]
    assert outcome.refused == (f"{folders._ltr(EXAMPLES)} ({step_formats.NOT_PLAIN})",)
    assert not (tmp_path / "משימה" / "תיקיית הכנות" / EXAMPLES).exists()
    assert (tmp_path / "משימה" / "תיקיית הכנות" / TEMPLATE).is_file()


def test_a_task_folder_that_exists_is_used_and_a_new_one_is_made_with_its_parents(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    (tmp_path / "קיימת").mkdir()
    items = folders.plan_type_steps(str(tmp_path / "קיימת"), [step_item(rels)], library)
    assert [look.state for look in folders.look(items)] == ["exists", "new"]
    items = folders.plan_type_steps(str(tmp_path / "א" / "ב" / "משימה"), [step_item(rels)], library)
    assert folders.look(items)[0].parents == 2 and not (tmp_path / "א").exists()
    folders.create(items, {-1, 0})
    assert (tmp_path / "א" / "ב" / "משימה" / "תיקיית הכנות" / TEMPLATE).is_file()


def test_a_step_folder_that_is_a_file_or_is_unusable_is_reported_and_the_other_steps_are_made(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    (tmp_path / "משימה").mkdir()
    (tmp_path / "משימה" / "תפוס").write_bytes(b"a file")
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels, "תפוס"), step_item(rels, "פנוי")], library)
    assert [look.state for look in folders.look(items)] == ["exists", "file", "new"]
    outcomes = folders.create(items, {-1, 0, 1})
    assert [(o.index, o.ready) for o in outcomes] == [(-1, True), (0, False), (1, True)] and outcomes[1].error
    assert (tmp_path / "משימה" / "פנוי" / TEMPLATE).is_file() and (tmp_path / "משימה" / "תפוס").read_bytes() == b"a file"


def test_two_steps_with_the_same_folder_name_share_the_folder_and_nothing_is_written_twice(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels[:1], "משותפת"), step_item(rels[2:], "משותפת")], library)
    outcomes = folders.create(items, {-1, 0, 1})
    assert all(o.ready and o.error == "" for o in outcomes)
    assert listing(tmp_path / "משימה" / "משותפת") == sorted([TEMPLATE, "טבלה.xlsx"])


def test_only_the_chosen_steps_get_a_folder(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels, "א"), step_item(rels, "ב")], library)
    outcomes = folders.create(items, {-1, 1})
    assert [o.index for o in outcomes] == [-1, 1]
    assert listing(tmp_path / "משימה") == sorted([
        "ב/", f"ב/{TEMPLATE}", "ב/טבלה.xlsx", f"ב/{EXAMPLES}/", f"ב/{EXAMPLES}/א.docx", f"ב/{EXAMPLES}/תת-תיקייה/",
        f"ב/{EXAMPLES}/תת-תיקייה/ב.xlsx",
    ])  # fmt: skip


def test_a_step_with_a_folder_name_and_no_formats_makes_an_empty_folder(tmp_path):
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item([], "ריקה")], str(tmp_path))
    assert folders.look(items)[1].adds == ()
    assert [o.ready for o in folders.create(items, {-1, 0})] == [True, True]
    assert listing(tmp_path / "משימה") == ["ריקה/"]


def test_a_file_whose_path_is_too_long_is_reported_by_look_and_by_create_and_the_others_are_made(workspace, tmp_path):
    long_name = "ק" * 40 + ".txt"
    (tmp_path / "מקור" / EXAMPLES).mkdir(parents=True)
    (tmp_path / "מקור" / EXAMPLES / long_name).write_bytes(b"deep")
    (tmp_path / "מקור" / "טבלה.xlsx").write_bytes(b"SHEET")
    rels = [attach(workspace, tmp_path / "מקור" / EXAMPLES), attach(workspace, tmp_path / "מקור" / "טבלה.xlsx")]
    base = str(tmp_path / "משימה") + "\\"
    folder = "ת" * (folders.MAX_PATH - len(base))  # the step folder is as long as a folder may be
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels, folder)], str(library_of(workspace)))
    items[1] = items[1]._replace(name=folder, path=base + folder)  # (a name over 60 letters is cut by the plan)
    assert logic.path_length(items[1].path) == folders.MAX_PATH
    seen = folders.look(items)[1]
    assert seen.state == "long" and seen.adds == () and "ארוך מדי" in seen.detail
    (tmp_path / "משימה").mkdir()
    outcome = folders.create(items, {0})[0]
    assert outcome.ready and "ארוך מדי" in outcome.error and "ועוד" not in outcome.error
    assert listing(Path(items[1].path)) == ["טבלה.xlsx"]  # the one that fits is made; its folder-mate is not, nor its folder


def test_every_message_shows_names_as_left_to_right_runs(workspace, source, tmp_path):
    library, rels = attached_library(workspace, source)
    (library_of(workspace) / TYPE / STEP / TEMPLATE).unlink()
    items = folders.plan_type_steps(str(tmp_path / "משימה"), [step_item(rels)], library)
    (refused_text,) = folders.create(items, {-1, 0})[1].refused
    assert refused_text.startswith(folders._ltr(TEMPLATE))


def test_hebrew_and_unusual_names_make_the_whole_way(workspace, tmp_path):
    odd = tmp_path / "מקור"
    (odd / "תיקיית דוגמאות ✓" / "תת - תיקייה").mkdir(parents=True)
    (odd / "תיקיית דוגמאות ✓" / "תת - תיקייה" / "קובץ (1) – עותק.docx").write_bytes(b"x")
    long_name = "שם ארוך מאוד " + "א" * 40 + ".txt"
    (odd / long_name).write_bytes(b"y")
    rels = [attach(workspace, odd / "תיקיית דוגמאות ✓", "סוג · מיוחד", "שלב ראשון - הכנות"),
            attach(workspace, odd / long_name, "סוג · מיוחד", "שלב ראשון - הכנות")]  # fmt: skip
    items = folders.plan_type_steps(str(tmp_path / "משימה ✓"), [step_item(rels, "תיקייה ✓")], str(library_of(workspace)))
    outcomes = folders.create(items, {-1, 0})
    assert all(o.ready and o.error == "" and o.refused == () for o in outcomes)
    assert (tmp_path / "משימה ✓" / "תיקייה ✓" / "תיקיית דוגמאות ✓" / "תת - תיקייה" / "קובץ (1) – עותק.docx").read_bytes() == b"x"


def test_a_step_with_its_own_folder_gets_no_numbered_folder_but_keeps_its_number(tmp_path):
    """The numbered folders of the checkbox leave out a step that asks for its folder itself, so that the formats of
    that step are not copied twice; the numbers of the others are what they would be."""
    steps = [{"title": "א"}, {"title": "ב", "own_folder": True}, {"title": "ג"}, {"title": "ד", "own_folder": False}]
    items = folders.plan(str(tmp_path / "משימה"), steps, "סוג", "")
    assert [(item.kind, item.index, item.name) for item in items] == [
        ("project", -1, "משימה"), ("step", 0, "01_א"), ("step", 2, "03_ג"), ("step", 3, "04_ד"),
    ]
