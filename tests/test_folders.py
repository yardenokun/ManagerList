"""Tests of manager_ist/folders.py: the numbering and the plan of the real folders of a task, their explanation files,
looking at the disk, making the folders (never replacing anything), and adopting the folders of an existing project.
Everything happens in pytest's temporary folders, with fictional names."""

import ntpath
import os
import re
import shutil
from pathlib import Path

import pytest

from manager_ist import APP_NAME, catalog, folders

GUIDE = catalog.ENGINEERING
TYPE_NAME = catalog.CATALOGS[GUIDE].type_name
RLM = "\u200f"
BOM = b"\xef\xbb\xbf"
LRE, PDF = "\N{LEFT-TO-RIGHT EMBEDDING}", "\N{POP DIRECTIONAL FORMATTING}"
OPEN, CLOSE = RLM + LRE, PDF + RLM  # what surrounds every path, name and system message (see ui.widgets.ltr)
EMOJI = "\U0001F600"  # one code point, two UTF-16 code units: Windows counts two


def ref(code: str) -> str:
    return f"{GUIDE}/{code}"


def step(title: str, **fields) -> dict:
    return {"title": title, "done": False, "documents": [], "kind": "step", "ref": "", **fields}


def guide_step(code: str, kind: str = "step") -> dict:
    return step(catalog.title(catalog.entry(ref(code))), ref=ref(code), kind=kind)


def listing(root: Path) -> list[str]:
    """Everything under root, as sorted relative paths; a folder ends with a slash."""
    return sorted(p.relative_to(root).as_posix() + ("/" if p.is_dir() else "") for p in root.rglob("*"))


def assert_isolated(text: str, *parts: str) -> None:
    """Every part is in the text, inside a left-to-right run (see OPEN, CLOSE) and nowhere outside it."""
    outside = re.sub(f"{OPEN}.*?{CLOSE}", "", text, flags=re.DOTALL)
    for part in parts:
        assert f"{OPEN}{part}{CLOSE}" in text, (part, text)
        assert part not in outside, (part, text)


def free_drive() -> str:
    """The root of a drive letter that is not in use, e.g. "Z:\\" (the list of drives is read without any I/O)."""
    in_use = {drive[0].upper() for drive in os.listdrives()}
    return next(f"{letter}:\\" for letter in "ZYXWVUTSRQPONMLKJIHGFED" if letter not in in_use)


def snapshot(root: Path) -> dict[str, bytes | None]:
    """Listing plus the bytes of every file: equal snapshots mean nothing was added, changed or removed."""
    return {p.relative_to(root).as_posix(): (None if p.is_dir() else p.read_bytes()) for p in sorted(root.rglob("*"))}


@pytest.fixture
def library(tmp_path) -> str:
    """A formats library: ready formats of the engineering type for two of its folders, with files to be ignored."""
    root = tmp_path / "ספריית פורמטים" / TYPE_NAME
    spec = root / "04_מפרט ותוכנית עבודה"
    minutes = root / "13_סיכומי דיונים"
    for folder in (spec, minutes, spec / "תת-תיקייה"):
        folder.mkdir(parents=True)
    (spec / "b.xlsx").write_bytes(b"BBB")
    (spec / "a_נוהל.docx").write_bytes(b"AAAA")
    (spec / "תת-תיקייה" / "deep.docx").write_bytes(b"deep")
    for junk in (".hidden", "~$a_נוהל.docx", "desktop.ini", "Thumbs.db"):
        (spec / junk).write_bytes(b"junk")
    (minutes / "סיכום.docx").write_bytes(b"minutes")
    return str(tmp_path / "ספריית פורמטים")


def sample_steps() -> list[dict]:
    return [guide_step("04"), step("קניות ציוד"), guide_step("13", "folder")]


@pytest.fixture
def made(tmp_path, library):
    """The items of a sample task in a project folder that does not exist yet, and that folder."""
    project = tmp_path / "פרויקט"
    return folders.plan(str(project), sample_steps(), TYPE_NAME, library), project


STEP_04 = "04_מפרט ותוכנית עבודה"
STEP_02 = "02_קניות ציוד"
FOLDER_13 = "13_סיכומי דיונים"
EVERYTHING = sorted([  # what the sample task makes inside its project folder
    f"{STEP_04}/", f"{STEP_02}/", f"{FOLDER_13}/",
    f"{STEP_04}/a_נוהל.docx", f"{STEP_04}/b.xlsx", f"{STEP_04}/{folders.README_STAGE}",
    f"{FOLDER_13}/סיכום.docx", f"{FOLDER_13}/{folders.README_FOLDER}",
])


# ------------------------------------------------------------------------------------------------ numbering


def test_guide_steps_keep_the_codes_of_their_entries():
    steps = [guide_step("04"), guide_step("13", "folder"), guide_step("05"), guide_step("00", "folder")]
    assert folders.number_steps(steps) == ["04", "13", "05", "00"]


def test_steps_typed_by_hand_take_the_free_numbers_and_never_collide_with_the_guide():
    steps = [step("א"), guide_step("02"), step("ב"), guide_step("03"), step("ג")]
    numbers = folders.number_steps(steps)
    assert numbers == ["01", "02", "04", "03", "05"]
    assert len(set(numbers)) == len(numbers)


def test_a_hand_step_starts_at_its_position_among_the_steps_and_not_at_one():
    steps = [guide_step("10"), guide_step("11"), step("ידני")]
    assert folders.number_steps(steps) == ["10", "11", "03"]


def test_a_hand_typed_folder_counts_the_steps_before_it_and_keeps_clear_of_the_numbers_in_use():
    assert folders.number_steps([step("א"), step("ב", kind="folder")]) == ["01", "02"]
    assert folders.number_steps([step("א", kind="folder")]) == ["01"]


def test_a_reference_that_points_to_nothing_is_a_step_typed_by_hand():
    assert folders.number_steps([step("א", ref=ref("99")), step("ב", ref="other/04")]) == ["01", "02"]


def test_numbers_have_two_digits_at_least_and_grow_past_ninety_nine():
    numbers = folders.number_steps([step(str(n)) for n in range(101)])
    assert numbers[0] == "01" and numbers[8] == "09" and numbers[99] == "100" and numbers[100] == "101"
    assert folders.number_steps([]) == []


def test_a_step_with_a_folder_keeps_the_number_of_that_folder_and_no_other_step_takes_it():
    steps = [step("א"), step("ב"), step("ג")]
    assert folders.number_steps(steps, ["", "C:\\p\\01_ב", ""]) == ["02", "01", "03"]
    assert folders.number_steps(steps, ["C:\\p\\1_א", "", ""]) == ["1", "02", "03"]  # as written; none else used up
    assert folders.number_steps(steps, ["", "", ""]) == folders.number_steps(steps) == ["01", "02", "03"]
    guided = [guide_step("05"), step("ב")]
    assert folders.number_steps(guided, ["", "C:\\p\\02_ב"]) == ["05", "02"]
    assert folders.number_steps([guide_step("05")], ["C:\\p\\07_רכש"]) == ["05"]  # a guide step keeps its code


def test_folders_linked_to_hand_typed_steps_use_up_no_number_so_a_new_step_follows_them():
    names = ["01_א", "02_ב", "03_ג"]
    steps = [step(name[3:], documents=[f"{PROJECT}\\{name}"]) for name in names] + [step("ד")]
    assert [i.name for i in folders.plan(PROJECT, steps, TYPE_NAME, "")[1:]] == [*names, "04_ד"]


# ------------------------------------------------------------------------------------------------ folder names


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("04 מפרט ותוכנית עבודה", "04_מפרט ותוכנית עבודה"),
        ("4. מפרט", "04_מפרט"),
        ("04-מפרט", "04_מפרט"),
        ("04_מפרט", "04_מפרט"),
        ("  04   מפרט  ", "04_מפרט"),
        ("מפרט", "04_מפרט"),
        ("2024 סיכום", "04_סיכום"),
        ("04", "04_04"),
        ("", "04_שלב"),
        ("04 -", "04_שלב"),
        ("???", "04_שלב"),
        ("CON", "04__CON"),
    ],
)
def test_step_folder_name_removes_a_leading_number(title, name):
    assert folders.step_folder_name(step(title), "04") == name


def test_step_folder_name_is_a_safe_single_path_component():
    name = folders.step_folder_name(step('דוח: "א/ב\\ג"<>|*?'), "05")
    assert name == "05_דוח א ב ג"
    name = folders.step_folder_name(step("../../x"), "06")
    assert "/" not in name and "\\" not in name and ".." not in name.split("\\")
    assert len(folders.step_folder_name(step("א" * 200), "07")) == len("07_") + 60


# ------------------------------------------------------------------------------------------------ the plan


def test_plan_lists_the_project_folder_first_and_then_every_step_in_order(tmp_path, library):
    project = str(tmp_path / "פרויקט")
    items = folders.plan(project, sample_steps(), TYPE_NAME, library)
    assert [(i.kind, i.index, i.name) for i in items] == [
        ("project", -1, "פרויקט"), ("step", 0, STEP_04), ("step", 1, STEP_02), ("folder", 2, FOLDER_13),
    ]
    assert [i.path for i in items] == [project] + [os.path.join(project, n) for n in (STEP_04, STEP_02, FOLDER_13)]
    assert not (tmp_path / "פרויקט").exists()  # planning touches nothing


def test_plan_gives_explanations_only_to_steps_chosen_from_the_guide(tmp_path, library):
    items = folders.plan(str(tmp_path / "p"), sample_steps(), TYPE_NAME, library)
    project, spec, own, minutes = items
    assert (project.readme, project.readme_text, project.source) == ("", "", "")
    assert (spec.readme, spec.readme_text) == (folders.README_STAGE, folders.readme_text(ref("04")))
    assert (minutes.readme, minutes.readme_text) == (folders.README_FOLDER, folders.readme_text(ref("13")))
    assert (own.readme, own.readme_text) == ("", "")


def test_plan_takes_formats_from_the_canonical_folder_even_when_the_step_was_renamed(tmp_path, library):
    renamed = guide_step("04")
    renamed["title"] = "המפרט שלנו"
    items = folders.plan(str(tmp_path / "p"), [renamed, step("קניות ציוד")], TYPE_NAME, library)
    assert items[1].name == "04_המפרט שלנו"
    assert items[1].source == os.path.join(library, TYPE_NAME, STEP_04)
    assert items[2].source == os.path.join(library, TYPE_NAME, "קניות ציוד")  # a hand step: its title, no number


def test_a_guide_step_reads_the_formats_of_its_own_task_type_even_when_the_type_was_renamed(tmp_path, library):
    project = str(tmp_path / "p")
    for live_name in ("שם חדש לגמרי", ""):
        item = folders.plan(project, [guide_step("04")], live_name, library)[1]
        assert item.source == os.path.join(library, TYPE_NAME, STEP_04)
        assert folders.look([item])[0].adds == (folders.README_STAGE, "a_נוהל.docx", "b.xlsx")


def test_a_step_typed_by_hand_reads_the_folder_of_its_title_without_the_number(tmp_path, library):
    hand = Path(library) / TYPE_NAME / "קניות ציוד"
    hand.mkdir()
    (hand / "x.docx").write_bytes(b"x")
    project = str(tmp_path / "p")
    sources = set()
    for steps in ([step("קניות ציוד")], [step("04 קניות ציוד")], [guide_step("01"), step("2. קניות ציוד")]):
        item = folders.plan(project, steps, TYPE_NAME, library)[-1]
        sources.add(item.source)
        assert item.name.endswith("_קניות ציוד") and folders.look([item])[0].adds == ("x.docx",)
    assert sources == {str(hand)}  # renumbering and a new position change nothing
    other_type = folders.plan(project, [step("קניות ציוד")], "סוג אחר", library)[1]
    assert other_type.source == os.path.join(library, "סוג אחר", "קניות ציוד")


def test_a_step_with_no_title_to_look_up_has_no_formats_folder(tmp_path, library):
    project = str(tmp_path / "p")
    items = folders.plan(project, [step("04 -"), step("???"), step("")], TYPE_NAME, library)
    assert [i.source for i in items[1:]] == ["", "", ""]


def test_plan_without_a_library_or_a_task_type_has_no_sources(tmp_path):
    steps = [guide_step("04"), step("א")]
    project = str(tmp_path / "p")
    assert [i.source for i in folders.plan(project, steps, TYPE_NAME, "")] == ["", "", ""]
    # a guide step knows the task type of its own guide; a step typed by hand needs the live one
    assert [i.source for i in folders.plan(project, steps, "", "C:\\lib")] == [
        "", os.path.join("C:\\lib", TYPE_NAME, STEP_04), "",
    ]
    assert [i.source for i in folders.plan(project, steps, "???", "C:\\lib")][2] == ""


def test_plan_tolerates_a_step_with_an_unknown_reference_and_missing_fields(tmp_path):
    items = folders.plan(str(tmp_path / "p"), [{"title": "ללא שדות"}, step("ב", ref=ref("99"))], TYPE_NAME, "")
    assert [(i.kind, i.name, i.readme) for i in items[1:]] == [("step", "01_ללא שדות", ""), ("step", "02_ב", "")]


PROJECT = "C:\\Work\\Proj"  # a made-up path: nothing of it is on the disk, so plan() goes by the names alone


def test_a_step_linked_to_a_numbered_folder_of_the_project_keeps_that_folder_and_makes_no_second_one():
    steps = [
        step("בקשת מידע", documents=["C:\\Work\\Proj\\1_RFI"]),
        step("עיצוב חדש", documents=["c:/work/proj/2_Design/"]),  # other letter case, slashes and a trailing one
        {**guide_step("05"), "documents": ["D:\\x.docx", " C:\\Work\\Proj\\5_רכש "]},
        step("ללא קישור"),
        {**guide_step("13", "folder"), "documents": ["C:\\Work\\Proj\\13_דיונים"]},
    ]
    items = folders.plan(PROJECT, steps, TYPE_NAME, "")
    assert [(i.name, i.path) for i in items[1:]] == [
        ("1_RFI", "C:\\Work\\Proj\\1_RFI"),
        ("2_Design", "c:\\work\\proj\\2_Design"),
        ("5_רכש", "C:\\Work\\Proj\\5_רכש"),
        ("04_ללא קישור", "C:\\Work\\Proj\\04_ללא קישור"),
        ("13_דיונים", "C:\\Work\\Proj\\13_דיונים"),
    ]
    assert [(i.kind, i.index, i.readme) for i in items[1:]] == [
        ("step", 0, ""), ("step", 1, ""), ("step", 2, folders.README_STAGE), ("step", 3, ""),
        ("folder", 4, folders.README_FOLDER),
    ]
    assert items[3].readme_text == folders.readme_text(ref("05"))


def test_a_renamed_step_and_a_step_inserted_before_linked_ones_keep_their_folders():
    renamed = step("בקשה למידע, שם חדש", documents=["C:\\Work\\Proj\\03_RFI"])
    steps = [step("חדש"), renamed, step("Design", documents=["C:\\Work\\Proj\\02_Design"])]
    items = folders.plan(PROJECT, steps, TYPE_NAME, "")
    assert [i.name for i in items[1:]] == ["01_חדש", "03_RFI", "02_Design"]  # 02_בקשה.. and 03_Design are not made


@pytest.mark.parametrize(
    "document",
    [
        "C:\\Work\\Proj\\notes", "C:\\Work\\Proj\\2024-01-15 report", "C:\\Work\\Proj\\20260101_x",
        "C:\\Work\\Proj\\1000_x", "C:\\Work\\Proj\\03_RFI.docx", "C:\\Work\\Proj\\4_x.xlsx", "C:\\Work\\Proj\\sub\\5_x", "C:\\Work\\Other\\5_x", "C:\\Work\\Proj\\5_x\\inner",
        "C:\\Work\\Proj", "C:\\Work\\5_x", "D:\\Work\\Proj\\5_x", "5_x", "", "   ",
    ],
)
def test_a_document_that_is_not_a_numbered_folder_directly_in_the_project_is_not_a_link(document):
    items = folders.plan(PROJECT, [step("א", documents=[document])], TYPE_NAME, "")
    assert items[1].name == "01_א" and items[1].path == "C:\\Work\\Proj\\01_א"


def test_a_dotted_number_in_a_folder_name_is_not_taken_for_a_file_extension():
    items = folders.plan(PROJECT, [step("א", documents=["C:\\Work\\Proj\\5_v1.2"])], TYPE_NAME, "")
    assert items[1].name == "5_v1.2" and items[1].path == "C:\\Work\\Proj\\5_v1.2"


def test_a_hand_typed_step_never_gets_the_number_of_a_folder_another_step_is_linked_to(library):
    steps = [step("yyy"), step("zzz", documents=["C:/Proj/Alpha/01_zzz"])]
    items = folders.plan("C:/Proj/Alpha", steps, TYPE_NAME, library)
    assert [(i.name, i.path) for i in items[1:]] == [
        ("02_yyy", "C:\\Proj\\Alpha\\02_yyy"), ("01_zzz", "C:\\Proj\\Alpha\\01_zzz"),
    ]


def test_a_numbered_folder_is_told_from_a_file_by_the_disk_and_not_by_its_name(tmp_path):
    project = tmp_path / "פרויקט"
    like_files = ["03_Proj.Alpha", "05_Plan.v2", "07_draft.docx"]  # real folders whose names end like a file
    for name in like_files:
        (project / name).mkdir(parents=True)
    (project / "04_RFI").write_bytes(b"a file with no extension")
    (project / "06_notes.docx").write_bytes(b"a file")
    documents = [str(project / name) for name in (*like_files, "04_RFI", "06_notes.docx", "08_new.docx")]
    steps = [step(f"ש{n}", documents=[document]) for n, document in enumerate(documents)]  # the last is not there
    items = folders.plan(str(project), steps, TYPE_NAME, "")
    assert [i.path for i in items[1:4]] == [str(project / name) for name in like_files]  # kept: no second folder
    assert [i.name for i in items[4:]] == ["04_ש3", "06_ש4", "08_ש5"]  # a file, a file, a name that is not there


def test_the_folder_of_a_step_whose_name_has_a_dot_is_reused_and_no_second_folder_is_made(tmp_path, library):
    project = tmp_path / "פרויקט"
    (project / "03_Proj.Alpha").mkdir(parents=True)
    steps = [step("א", documents=[str(project / "03_Proj.Alpha")])]
    items = folders.plan(str(project), steps, TYPE_NAME, library)
    assert [look.state for look in folders.look(items)] == ["exists", "exists"]
    assert all(o.ready and o.error == "" for o in folders.create(items, {-1, 0}))
    assert os.listdir(project) == ["03_Proj.Alpha"]


def test_a_date_or_a_decimal_is_not_a_link_even_when_it_is_a_real_folder(tmp_path):
    project = tmp_path / "פרויקט"
    names = ["12.03.2024 ישיבה", "05-01-25 סיכום", "1.2 כללי", "03.2024"]
    for name in names:
        (project / name).mkdir(parents=True)
    steps = [step("א", documents=[str(project / name)]) for name in names]
    assert [i.name for i in folders.plan(str(project), steps, TYPE_NAME, "")[1:]] == [
        "01_א", "02_א", "03_א", "04_א"]


def test_a_number_with_a_separator_is_a_link_whatever_the_separator_and_even_when_the_name_starts_with_digits(tmp_path):
    names = ["05_רכש", "07.תכן", "08-בדיקות", "5 - רכש ישן", "12 סיכום", "05_2024 דוח"]
    for name in names:
        (tmp_path / name).mkdir()
    steps = [step(f"ש{n}", documents=[str(tmp_path / name)]) for n, name in enumerate(names)]
    assert [i.name for i in folders.plan(str(tmp_path), steps, TYPE_NAME, "")[1:]] == names  # no second folder


def test_the_first_matching_document_is_the_link_and_a_step_without_documents_is_still_planned():
    steps = [step("א", documents=["C:\\Work\\Proj\\x.docx", "C:\\Work\\Proj\\7_ב", "C:\\Work\\Proj\\8_ג"]), {"title": "ב"}]
    assert [i.name for i in folders.plan(PROJECT, steps, TYPE_NAME, "")[1:]] == ["7_ב", "02_ב"]


@pytest.mark.parametrize("catalog_key", [GUIDE, ""])
def test_adopting_the_folders_of_a_project_and_making_folders_makes_no_second_set(tmp_path, library, catalog_key):
    project = tmp_path / "פרויקט קיים"
    names = ["1_RFI", "2_Design", "5_רכש"]
    for name in names:
        (project / name).mkdir(parents=True)
    links = folders.adopt(folders.scan(str(project)), [], catalog_key)
    steps = [step(link.title, ref=link.ref, documents=[link.found.path]) for link in links]
    items = folders.plan(str(project), steps, TYPE_NAME, library)
    assert [i.path for i in items[1:]] == [str(project / name) for name in names]
    assert [look.state for look in folders.look(items)] == ["exists"] * 4
    outcomes = folders.create(items, {i.index for i in items})
    assert all(o.ready and o.error == "" for o in outcomes)
    assert sorted(os.listdir(project)) == sorted(names)
    assert [look.adds for look in folders.look(items)] == [()] * 4  # a second look finds nothing left to add
    if catalog_key:  # the explanation of the guide step is added inside the folder the user already had
        assert (project / "5_רכש" / folders.README_STAGE).is_file()


def test_plan_normalises_the_project_path(tmp_path):
    messy = str(tmp_path).replace("\\", "/") + "/אב/../פרויקט//"
    item = folders.plan(messy, [], "", "")[0]
    assert item.path == str(tmp_path / "פרויקט") and item.name == "פרויקט"
    assert folders.plan("\\\\srv\\share\\פרויקט", [], "", "")[0].path == "\\\\srv\\share\\פרויקט"


@pytest.mark.parametrize("path", ["", "   ", "פרויקט", "rel\\proj", "\\proj", "/proj", "C:proj", "C:\\", "\\\\srv\\share", "C:\\a\\.."])
def test_plan_refuses_a_project_path_that_is_blank_or_not_a_full_path(path):
    with pytest.raises(ValueError, match="נתיב"):
        folders.plan(path, [], "", "")


# ------------------------------------------------------------------------------------------------ explanation text


def test_every_line_of_every_explanation_starts_with_a_right_to_left_mark():
    for e in catalog.CATALOGS[GUIDE].entries:
        text = folders.readme_text(ref(e.code))
        assert text and all(line.startswith(RLM) for line in text.split("\n")), e.code
        assert APP_NAME in text and e.english not in text and "\r" not in text


def test_a_stage_explanation_has_its_sections_in_order():
    lines = folders.readme_text(ref("04")).split("\n")
    heads = [RLM + h for h in ("הסבר על השלב: 04 מפרט ותוכנית עבודה", "מה עושים בשלב", "מסמכים ותוצרים", "מתי עוברים לשלב הבא")]
    positions = [lines.index(h) for h in heads]
    assert positions == sorted(positions) and positions[0] == 0
    entry = catalog.entry(ref("04"))
    assert lines[lines.index(heads[1]) + 1] == RLM + entry.does
    assert lines[lines.index(heads[3]) + 1] == RLM + entry.advance
    assert lines[-1] == RLM + f"הקובץ נוצר על ידי {APP_NAME} ואפשר לערוך אותו."
    assert "הערות מהמדריך" not in "\n".join(lines)  # stage 04 has no notes


def test_outputs_are_bullets_with_their_abbreviation_and_note():
    lines = folders.readme_text(ref("04")).split("\n")
    assert RLM + "• מפרט מערכת" in lines
    assert RLM + "• תכולת עבודה (SOW) – מה יימסר, מי יבצע ומתי" in lines
    assert RLM + "• טבלת מעקב דרישות מעודכנת (RTM)" in folders.readme_text(ref("09")).split("\n")


@pytest.mark.parametrize("code", ["03", "05", "06", "07", "13"])
def test_the_notes_of_the_guide_are_added_to_the_entries_they_belong_to(code):
    lines = folders.readme_text(ref(code)).split("\n")
    assert RLM + "הערות מהמדריך" in lines
    for note in catalog.notes(ref(code)):
        assert RLM + f"• {note.title} – {note.text}" in lines
    assert not any("?:" in line for line in lines)  # a title that ends with a question mark gets no colon


def test_a_cross_cutting_folder_has_its_own_headings_and_no_outputs():
    text = folders.readme_text(ref("13"))
    lines = text.split("\n")
    assert lines[0] == RLM + "הסבר על התיקייה: 13 סיכומי דיונים"
    assert RLM + "מה שומרים בתיקייה" in lines and RLM + "מתי נדרשת פעולה" in lines
    assert "מסמכים ותוצרים" not in text and "השלב" not in text.split("הערות מהמדריך")[0]


def test_a_reference_outside_the_catalog_has_no_explanation():
    assert [folders.readme_text(r) for r in ("", "04", ref("99"), "other/04", GUIDE)] == [""] * 5


# ------------------------------------------------------------------------------------------------ look


def test_look_tells_new_from_existing_and_what_would_be_added(made):
    items, project = made
    assert [(s.state, s.adds, s.detail) for s in folders.look(items)] == [
        ("new", (), ""),
        ("new", (folders.README_STAGE, "a_נוהל.docx", "b.xlsx"), ""),
        ("new", (), ""),
        ("new", (folders.README_FOLDER, "סיכום.docx"), ""),
    ]
    assert not project.exists()  # looking creates nothing


def test_look_never_lists_what_is_already_there(made):
    items, project = made
    step_04 = project / STEP_04
    step_04.mkdir(parents=True)
    (step_04 / folders.README_STAGE).write_text("שלי", encoding="utf-8")
    (step_04 / "b.xlsx").write_bytes(b"mine")
    looks = folders.look(items)
    assert [s.state for s in looks] == ["exists", "exists", "new", "new"]
    assert looks[1].adds == ("a_נוהל.docx",)
    assert looks[0].adds == ()


def test_look_reports_a_file_in_the_way_a_path_that_is_too_long_and_a_folder_that_cannot_be_inspected(made, monkeypatch):
    items, project = made
    project.mkdir()
    (project / STEP_02).write_text("קובץ", encoding="utf-8")
    long_items = folders.plan("C:\\" + "ד" * (folders.MAX_PATH - 3), [step("א")], "", "")
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if str(path).endswith(FOLDER_13):
            raise PermissionError(5, "Access is denied")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    looks = folders.look(items)
    assert [s.state for s in looks] == ["exists", "new", "file", "error"]
    assert str(project / STEP_02) in looks[2].detail and "Access is denied" in looks[3].detail
    assert looks[2].adds == looks[3].adds == ()
    long_look = folders.look(long_items)[1]
    assert long_look.state == "long" and str(folders.MAX_PATH) in long_look.detail and long_look.adds == ()
    assert_isolated(looks[2].detail, str(project / STEP_02))
    assert_isolated(looks[3].detail, str(project / FOLDER_13), str(PermissionError(5, "Access is denied")))
    assert_isolated(long_look.detail, long_items[1].path)


def test_a_folder_on_a_drive_that_is_not_there_is_an_error_and_not_a_new_folder(library):
    drive = free_drive()
    items = folders.plan(f"{drive}פרויקט", [step("א")], TYPE_NAME, library)
    looks = folders.look(items)
    assert [(s.state, s.adds, s.parents) for s in looks] == [("error", (), 0)] * 2
    assert looks[0].detail == f"הכונן או השיתוף אינם זמינים: {OPEN}{drive}{CLOSE}"
    outcomes = folders.create(items, {-1, 0})
    assert [(o.index, o.ready) for o in outcomes] == [(-1, False)]  # and the step is not even tried


def test_a_share_that_does_not_answer_is_an_error_too(monkeypatch):
    root = "\\\\no-such-server\\share\\"
    path = root + "proj"
    real_stat, real_isdir = os.stat, os.path.isdir

    def stat(target, *args, **kwargs):
        if str(target) == path:
            raise FileNotFoundError(2, "The network path was not found")
        return real_stat(target, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os.path, "isdir", lambda target: str(target) != root and real_isdir(target))
    (seen,) = folders.look([folders.Item("project", -1, "proj", path, "", "", "")])
    assert (seen.state, seen.detail) == ("error", f"הכונן או השיתוף אינם זמינים: {OPEN}{root}{CLOSE}")


def test_a_new_folder_on_a_drive_that_is_there_is_still_new(tmp_path):
    root = ntpath.splitdrive(str(tmp_path))[0] + "\\"
    (seen,) = folders.look([folders.Item("project", -1, "x", f"{root}no-such-folder-zzz", "", "", "")])
    assert (seen.state, seen.detail, seen.parents) == ("new", "", 0)


def test_a_new_project_folder_says_how_many_of_its_parent_folders_are_missing_too(tmp_path, library):
    assert folders.Look._fields == ("state", "adds", "detail", "parents")
    for missing in range(4):
        parts = ("א", "ב", "ג")[:missing] + ("פרויקט",)
        items = folders.plan(str(tmp_path.joinpath(*parts)), sample_steps(), TYPE_NAME, library)
        looks = folders.look(items)
        assert looks[0].state == "new" and looks[0].parents == missing, parts
        assert [s.parents for s in looks[1:]] == [0, 0, 0]  # only the project folder has parents to make
    assert not (tmp_path / "א").exists()  # looking makes nothing


def test_a_project_folder_that_exists_or_cannot_be_made_has_no_parents_to_count(tmp_path, library):
    (tmp_path / "פרויקט").mkdir()
    (tmp_path / "קובץ").write_bytes(b"a file")
    for path, state in ((tmp_path / "פרויקט", "exists"), (tmp_path / "קובץ", "file")):
        look = folders.look(folders.plan(str(path), [], TYPE_NAME, library))[0]
        assert (look.state, look.parents) == (state, 0)


def test_the_length_of_a_folder_path_is_counted_in_utf16_units_like_windows_does(tmp_path):
    base = str(tmp_path) + "\\"
    room = folders.MAX_PATH - len(base)
    exact = base + EMOJI * (room // 2) + "x" * (room % 2)  # exactly MAX_PATH units, fewer characters
    over = exact + "x"
    assert len(over) < folders.MAX_PATH  # by characters it would still fit
    items = [folders.Item("project", -1, "x", path, "", "", "") for path in (exact, over)]
    first, second = folders.look(items)
    assert first.state == "new"
    assert second.state == "long" and f"({folders.MAX_PATH + 1} תווים" in second.detail  # the units, not the characters


def test_the_length_of_a_file_path_is_counted_in_utf16_units_and_the_longest_name_is_the_one_that_is_checked(tmp_path):
    folder = tmp_path / ("ד" * (210 - len(str(tmp_path)) - 1))
    formats = tmp_path / "formats"
    formats.mkdir()
    short, astral = "s" * 40 + ".txt", EMOJI * 25 + ".txt"  # 44 characters; 29 characters but 54 units
    for name in (short, astral):
        (formats / name).write_bytes(b"data")
    item = folders.Item("step", 0, folder.name, str(folder), "", "", str(formats))
    assert len(str(folder)) == 210 and len(os.path.join(folder, astral)) == 210 + 1 + 29 <= 259  # fits by characters
    (seen,) = folders.look([item])
    assert (seen.state, seen.adds) == ("long", ()) and "265 תווים" in seen.detail
    assert_isolated(seen.detail, astral, os.path.join(folder, astral))
    folder.mkdir()
    (outcome,) = folders.create([item], {0})
    assert outcome.ready and "265 תווים" in outcome.error and "ועוד" not in outcome.error
    assert listing(folder) == [short]  # the file that fits is made, the one that does not is reported


def test_look_without_a_formats_folder_lists_only_the_explanation(tmp_path):
    items = folders.plan(str(tmp_path / "פרויקט"), [guide_step("04")], TYPE_NAME, str(tmp_path / "אין-ספרייה"))
    assert folders.look(items)[1].adds == (folders.README_STAGE,)


def test_look_skips_junk_hidden_files_and_sub_folders_of_the_formats_folder(made):
    items, _ = made
    assert folders.look(items)[1].adds == (folders.README_STAGE, "a_נוהל.docx", "b.xlsx")


def test_look_does_not_add_a_name_that_is_taken_by_a_folder(made):
    items, project = made
    spec = project / STEP_04
    (spec / "a_נוהל.docx").mkdir(parents=True)
    (spec / folders.README_STAGE).mkdir()
    assert folders.look(items)[1].adds == ("b.xlsx",)


def test_a_formats_file_with_the_name_of_the_explanation_is_listed_once_and_never_written_over_it(made):
    items, project = made
    (Path(items[1].source) / folders.README_STAGE).write_bytes(b"library words")
    assert folders.look(items)[1].adds == (folders.README_STAGE, "a_נוהל.docx", "b.xlsx")
    outcome = folders.create(items, {-1, 0})[1]
    assert outcome.ready and outcome.error == "" and outcome.refused == ()
    raw = (project / STEP_04 / folders.README_STAGE).read_bytes()
    assert raw[len(BOM):].decode("utf-8") == folders.readme_text(ref("04")).replace("\n", "\r\n")  # the program's own
    assert listing(project / STEP_04) == sorted([folders.README_STAGE, "a_נוהל.docx", "b.xlsx"])
    (project / STEP_04 / folders.README_STAGE).write_bytes(b"my own words")  # an explanation of the user's own
    assert folders.look(items)[1].adds == ()
    folders.create(items, {0})
    assert (project / STEP_04 / folders.README_STAGE).read_bytes() == b"my own words"


def test_the_name_of_the_explanation_is_compared_the_way_windows_does_and_takes_no_place_in_the_limit(
    tmp_path, monkeypatch
):
    formats = tmp_path / "formats"
    formats.mkdir()
    (formats / "readme.TXT").write_bytes(b"library words")
    (formats / "other.txt").write_bytes(b"other")
    (tmp_path / "p").mkdir()
    item = folders.Item("step", 0, "01_x", str(tmp_path / "p" / "01_x"), "README.txt", "program words", str(formats))
    monkeypatch.setattr(folders, "_MAX_FILES", 1)
    assert folders.look([item])[0].adds == ("README.txt", "other.txt")
    outcome = folders.create([item], {0})[0]
    assert outcome.ready and outcome.error == "" and outcome.refused == ()
    assert listing(tmp_path / "p" / "01_x") == ["README.txt", "other.txt"]
    assert (tmp_path / "p" / "01_x" / "README.txt").read_text(encoding="utf-8-sig") == "program words"


def long_step(tmp_path, *file_lengths: int):
    """The items of a step whose folder path is exactly MAX_PATH long, with ready formats whose names have the
    given lengths. Only the project folder is made: nothing here needs the long path to exist."""
    base = str(tmp_path) + "\\"
    project = base + "ד" * (folders.MAX_PATH - len("\\01_ש") - len(base))
    formats = tmp_path / "lib" / TYPE_NAME / "ש"
    formats.mkdir(parents=True)
    names = ["ק" * (length - len(".txt")) + ".txt" for length in file_lengths]
    for name in names:
        (formats / name).write_bytes(b"data")
    items = folders.plan(project, [step("ש")], TYPE_NAME, str(tmp_path / "lib"))
    assert len(items[1].path) == folders.MAX_PATH
    return items, names


def test_a_file_whose_own_path_is_259_characters_long_is_still_made(tmp_path):
    items, (name,) = long_step(tmp_path, 28)
    assert len(os.path.join(items[1].path, name)) == 259
    assert folders.look([items[1]])[0] == ("new", (name,), "", 0)
    os.makedirs(items[0].path)
    assert [o.error for o in folders.create(items, {-1, 0})] == ["", ""]
    assert (Path(items[1].path) / name).read_bytes() == b"data"


def test_a_file_whose_own_path_is_over_259_characters_makes_the_look_long_and_is_reported_by_create(tmp_path):
    items, (fits, too_long) = long_step(tmp_path, 20, 29)
    path = os.path.join(items[1].path, too_long)
    seen = folders.look([items[1]])[0]
    assert (seen.state, seen.adds) == ("long", ())
    assert too_long in seen.detail and f"{len(path)} תווים" in seen.detail and "259" in seen.detail
    assert_isolated(seen.detail, too_long, path)
    os.makedirs(items[0].path)
    outcome = folders.create(items, {0})[0]
    assert outcome.ready and not os.path.lexists(path)  # the folder is made, the file that does not fit is not
    assert too_long in outcome.error and "259" in outcome.error and "ארוך מדי" in outcome.error
    assert_isolated(outcome.error, too_long, path)
    assert "ועוד" not in outcome.error and listing(Path(items[1].path)) == [fits]
    assert folders.look([items[1]])[0].state == "long"  # still so: the file is not there


# ------------------------------------------------------------------------------------------------ create


def test_create_makes_every_folder_with_its_explanation_and_formats(made, library):
    items, project = made
    outcomes = folders.create(items, {i.index for i in items})
    assert listing(project) == EVERYTHING
    assert [(o.index, o.path, o.ready, o.refused, o.error) for o in outcomes] == [
        (i.index, i.path, True, (), "") for i in items
    ]
    assert folders.Outcome._fields == ("index", "path", "ready", "refused", "error")
    spec = project / STEP_04
    assert (spec / "b.xlsx").read_bytes() == b"BBB" and (spec / "a_נוהל.docx").read_bytes() == b"AAAA"
    raw = (spec / folders.README_STAGE).read_bytes()
    assert raw.startswith(BOM) and b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    assert raw[len(BOM):].decode("utf-8") == folders.readme_text(ref("04")).replace("\n", "\r\n")


def test_a_second_run_changes_nothing_and_is_not_an_error(made):
    items, project = made
    folders.create(items, {i.index for i in items})
    before = snapshot(project)
    again = folders.create(items, {i.index for i in items})
    assert snapshot(project) == before
    assert all(o.ready and o.refused == () and o.error == "" for o in again)
    assert [s.adds for s in folders.look(items)] == [()] * 4


def test_an_existing_explanation_and_an_existing_format_are_left_untouched(made):
    items, project = made
    spec = project / STEP_04
    spec.mkdir(parents=True)
    (spec / folders.README_STAGE).write_bytes(b"my own words")
    (spec / "b.xlsx").write_bytes(b"my own sheet")
    outcomes = folders.create(items, {0})
    assert (spec / folders.README_STAGE).read_bytes() == b"my own words"
    assert (spec / "b.xlsx").read_bytes() == b"my own sheet"
    assert (spec / "a_נוהל.docx").read_bytes() == b"AAAA"
    assert outcomes[0].ready and outcomes[0].refused == () and outcomes[0].error == ""


def test_a_file_in_the_place_of_a_step_folder_fails_that_step_only(made):
    items, project = made
    project.mkdir()
    (project / STEP_04).write_bytes(b"not a folder")
    outcomes = folders.create(items, {i.index for i in items})
    assert [o.index for o in outcomes] == [-1, 0, 1, 2]
    assert outcomes[1].error and str(project / STEP_04) in outcomes[1].error and not outcomes[1].ready
    assert [(o.ready, o.error) for o in outcomes if o.index != 0] == [(True, "")] * 3
    assert (project / STEP_04).read_bytes() == b"not a folder"
    assert (project / FOLDER_13 / "סיכום.docx").read_bytes() == b"minutes"
    assert (project / STEP_02).is_dir()


def test_steps_never_make_a_missing_project_folder(tmp_path, library):
    items = folders.plan(str(tmp_path / "חסרה" / "פרויקט"), sample_steps(), TYPE_NAME, library)
    outcomes = folders.create(items, {0, 1, 2})
    assert len(outcomes) == 3 and all(o.error and not o.ready for o in outcomes)
    assert all("תיקיית הפרויקט לא קיימת" in o.error for o in outcomes)
    isolated_tail = f"[^{LRE}]*: {OPEN}.+{CLOSE}"  # the system message comes last, inside the one run
    assert all(re.fullmatch(isolated_tail, o.error, flags=re.DOTALL) for o in outcomes)
    assert not (tmp_path / "חסרה").exists()


def test_the_project_folder_makes_its_missing_parents_when_chosen(tmp_path, library):
    items = folders.plan(str(tmp_path / "חסרה" / "עמוק" / "פרויקט"), sample_steps(), TYPE_NAME, library)
    outcomes = folders.create(items, {-1, 0, 1, 2})
    assert [o.error for o in outcomes] == [""] * 4 and all(o.ready for o in outcomes)
    assert (tmp_path / "חסרה" / "עמוק" / "פרויקט" / STEP_04 / "b.xlsx").is_file()


def test_when_the_project_folder_cannot_be_made_that_is_the_only_failure_listed_and_no_step_is_tried(made, tmp_path):
    items, project = made
    project.write_bytes(b"a file")
    before = snapshot(tmp_path)
    outcomes = folders.create(items, {i.index for i in items})
    assert [(o.index, o.path, o.ready) for o in outcomes] == [(-1, str(project), False)]
    assert_isolated(outcomes[0].error, str(project))
    assert snapshot(tmp_path) == before


def test_a_project_folder_that_fails_while_it_is_made_ends_the_run_with_its_own_outcome(made, tmp_path, monkeypatch):
    items, project = made
    denied = PermissionError(5, "Access is denied")

    def makedirs(path, *args, **kwargs):
        raise denied

    monkeypatch.setattr(os, "makedirs", makedirs)
    outcomes = folders.create(items, {i.index for i in items})
    assert [(o.index, o.ready) for o in outcomes] == [(-1, False)]
    assert outcomes[0].error == f"לא ניתן ליצור את התיקייה: {OPEN}{denied}{CLOSE}"
    monkeypatch.undo()
    assert not project.exists()


def test_the_steps_are_tried_when_the_project_folder_is_not_among_the_chosen_even_if_it_is_missing(made):
    items, project = made
    outcomes = folders.create(items, {0, 1})
    assert [(o.index, o.ready) for o in outcomes] == [(0, False), (1, False)]
    assert not project.exists()


def test_the_left_to_right_run_is_an_embedding_padded_with_marks_that_the_text_cannot_leave():
    """Not the isolate characters (Segoe UI has no glyph for them: a font search of 0.5 s at the first window), and
    a control inside the text cannot leave the run open or close it early."""
    assert folders._ltr(r"C:\x") == f"{RLM}{LRE}C:\\x{PDF}{RLM}" and folders._ltr(5) == f"{OPEN}5{CLOSE}"
    hostile = f"a{LRE}b\N{RIGHT-TO-LEFT OVERRIDE}c{PDF}d\N{LEFT-TO-RIGHT ISOLATE}e\N{POP DIRECTIONAL ISOLATE}f"
    assert folders._ltr(hostile) == f"{OPEN}abcdef{CLOSE}"
    assert not set(folders._ltr("תיקייה")) & set("\u2066\u2067\u2068\u2069\u2060")


def test_the_system_message_of_a_folder_that_cannot_be_made_is_isolated_left_to_right(made, monkeypatch):
    items, project = made
    project.mkdir()
    full = OSError(28, "No space left on device")

    def mkdir(path, *args, **kwargs):
        raise full

    monkeypatch.setattr(os, "mkdir", mkdir)
    (outcome,) = folders.create(items, {0})
    assert (outcome.ready, outcome.error) == (False, f"לא ניתן ליצור את התיקייה: {OPEN}{full}{CLOSE}")


def test_a_path_that_is_too_long_is_refused_and_nothing_is_made(tmp_path):
    items = folders.plan(str(tmp_path / ("א" * folders.MAX_PATH)), [step("ב")], "", "")
    before = snapshot(tmp_path)
    outcomes = folders.create(items, {-1, 0})
    assert [(o.index, o.ready) for o in outcomes] == [(-1, False)]
    assert str(folders.MAX_PATH) in outcomes[0].error
    assert snapshot(tmp_path) == before


def test_only_the_chosen_items_are_made(made):
    items, project = made
    project.mkdir()
    outcomes = folders.create(items, {1})
    assert [o.index for o in outcomes] == [1]
    assert listing(project) == [f"{STEP_02}/"]
    assert folders.create(items, set()) == []
    assert folders.create(items, {7}) == []


def test_a_failed_copy_removes_the_half_written_file_and_reports_the_error(made, monkeypatch):
    items, project = made

    def copyfileobj(src, dst, *args):
        dst.write(b"half")
        raise OSError("אין מקום בדיסק")

    monkeypatch.setattr(shutil, "copyfileobj", copyfileobj)
    outcome = folders.create(items, {-1, 0})[1]
    spec = project / STEP_04
    assert listing(spec) == [folders.README_STAGE]  # the explanation is there, no half-written format
    assert outcome.ready
    assert "אין מקום בדיסק" in outcome.error and "a_נוהל.docx" in outcome.error
    assert outcome.error.endswith(" (ועוד תקלה אחת)") and "1 תקלות" not in outcome.error  # one more, not "1 problems"
    assert_isolated(outcome.error, "a_נוהל.docx", "אין מקום בדיסק")


def test_a_file_that_is_already_there_is_not_removed_when_a_copy_fails(made, monkeypatch):
    items, project = made
    spec = project / STEP_04
    spec.mkdir(parents=True)
    (spec / "a_נוהל.docx").write_bytes(b"mine")
    monkeypatch.setattr(shutil, "copyfileobj", lambda *a: (_ for _ in ()).throw(OSError("תקלה")))
    outcomes = folders.create(items, {0})
    assert (spec / "a_נוהל.docx").read_bytes() == b"mine" and not (spec / "b.xlsx").exists()
    assert outcomes[0].ready and "b.xlsx" in outcomes[0].error and "a_נוהל.docx" not in outcomes[0].error
    assert "ועוד" not in outcomes[0].error  # exactly one problem: nothing is said about more


def test_a_folder_in_the_place_of_a_file_is_left_alone_like_a_file_and_is_not_an_error(made):
    items, project = made
    spec = project / STEP_04
    (spec / "a_נוהל.docx").mkdir(parents=True)  # Windows says "access denied" when a file is made over a folder
    (spec / folders.README_STAGE).mkdir()
    (spec / "a_נוהל.docx" / "inside.txt").write_bytes(b"mine")
    before = snapshot(spec / "a_נוהל.docx")
    assert folders.look(items)[1].adds == ("b.xlsx",)
    outcomes = folders.create(items, {0, 2})
    assert [(o.ready, o.refused, o.error) for o in outcomes] == [(True, (), "")] * 2
    assert (spec / "b.xlsx").read_bytes() == b"BBB"
    assert (spec / "a_נוהל.docx").is_dir() and (spec / folders.README_STAGE).is_dir()
    assert snapshot(spec / "a_נוהל.docx") == before and listing(spec / folders.README_STAGE) == []
    assert folders.look(items)[1].adds == ()


def test_a_real_permission_error_is_reported_and_is_not_taken_for_a_name_that_is_there(made, monkeypatch):
    items, project = made
    real_open = open

    def open_denied(path, mode="r", *args, **kwargs):
        if "x" in mode:
            raise PermissionError(13, "Access is denied")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(folders, "open", open_denied, raising=False)
    outcome = folders.create(items, {-1, 0})[1]
    assert outcome.ready and "Access is denied" in outcome.error and outcome.error.endswith(" (ועוד 2 תקלות)")
    assert_isolated(outcome.error, folders.README_STAGE, str(PermissionError(13, "Access is denied")))
    assert listing(project / STEP_04) == []


def test_an_unreadable_formats_folder_is_reported_but_the_folder_and_explanation_are_made(made, monkeypatch):
    items, project = made
    real_scandir = os.scandir

    def scandir(path):
        if str(path) == items[1].source:
            raise PermissionError(5, "Access is denied")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    outcome = folders.create(items, {-1, 0})[1]
    assert outcome.ready and "Access is denied" in outcome.error and "תיקיית הפורמטים" in outcome.error
    assert_isolated(outcome.error, items[1].source, str(PermissionError(5, "Access is denied")))
    assert listing(project) == [f"{STEP_04}/", f"{STEP_04}/{folders.README_STAGE}"]


def test_a_missing_formats_folder_is_not_an_error(tmp_path):
    items = folders.plan(str(tmp_path / "פרויקט"), [guide_step("04")], TYPE_NAME, str(tmp_path / "אין"))
    outcomes = folders.create(items, {-1, 0})
    assert [(o.ready, o.error) for o in outcomes] == [(True, "")] * 2
    assert listing(tmp_path / "פרויקט") == [f"{STEP_04}/", f"{STEP_04}/{folders.README_STAGE}"]


def test_the_formats_limits_refuse_big_files_and_too_many_files(made, monkeypatch):
    items, project = made
    monkeypatch.setattr(folders, "_MAX_FILES", 2)
    monkeypatch.setattr(folders, "_MAX_BYTES", 3)
    spec_lib = Path(items[1].source)
    (spec_lib / "c.txt").write_bytes(b"c")
    (spec_lib / "d.txt").write_bytes(b"d")
    # sorted: a_נוהל.docx (4 bytes, too big), b.xlsx (3 bytes), c.txt, d.txt: only the first two are considered
    assert folders.look(items)[1].adds == (folders.README_STAGE, "b.xlsx")
    outcome = folders.create(items, {-1, 0})[1]
    assert outcome.ready and outcome.error == ""  # a refused file is not an error: the task dialog stays closed
    assert len(outcome.refused) == 3
    names = ("a_נוהל.docx", "c.txt", "d.txt")
    assert [r.split(CLOSE)[0] for r in outcome.refused] == [f"{OPEN}{name}" for name in names]
    assert [r.split(CLOSE)[1] for r in outcome.refused] == [" (גדול מ-0MB)"] + [" (יותר מ-2 קבצים בתיקיית הפורמטים)"] * 2
    assert listing(project / STEP_04) == sorted([folders.README_STAGE, "b.xlsx"])


def test_hebrew_names_survive_the_trip_through_the_disk(made):
    items, project = made
    folders.create(items, {i.index for i in items})
    assert sorted(os.listdir(project)) == sorted([STEP_04, STEP_02, FOLDER_13])
    assert sorted(os.listdir(project / STEP_04)) == sorted([folders.README_STAGE, "a_נוהל.docx", "b.xlsx"])


# ------------------------------------------------------------------------------------------------ scan and adopt


def test_scan_finds_the_numbered_sub_folders_sorted_and_ignores_the_rest(tmp_path):
    for name in ("05_רכש", "5 - רכש ישן", "07.תכן", "08-בדיקות", "12 סיכום", "100_אחרון", "02_ב", "02_א", "2_ג",
                 "רכש", "123", "05_", "_05", "05x", "x_05",
                 "2024-01-15 report", "20260101_x", "2024 סיכום", "1000_x", "٣_ערבית"):  # years, dates, 4+ digits
        (tmp_path / name).mkdir()
    (tmp_path / "03_קובץ.txt").write_text("לא תיקייה", encoding="utf-8")
    found = folders.scan(str(tmp_path))
    assert [f.name for f in found] == [
        "02_א", "02_ב", "2_ג", "05_רכש", "5 - רכש ישן", "07.תכן", "08-בדיקות", "12 סיכום", "100_אחרון",
    ]
    assert found[0] == folders.Found("02_א", str(tmp_path / "02_א"), "02", "א")
    assert [(f.number, f.rest) for f in found[3:6]] == [("05", "רכש"), ("5", "רכש ישן"), ("07", "תכן")]


@pytest.mark.parametrize(
    "name", ["12.03.2024 ישיבה", "05-01-25 סיכום", "1.2 כללי", "03.2024", "05.01.2025 דוח", "3-4 חדרים", "10.30 ישיבה"]
)
def test_a_date_or_a_decimal_is_not_a_step_folder(tmp_path, name):
    (tmp_path / name).mkdir()
    assert folders.scan(str(tmp_path)) == []
    assert folders.adopt(folders.scan(str(tmp_path)), [], GUIDE) == []


def test_a_number_followed_by_a_separator_and_a_name_is_a_step_folder_even_when_the_name_starts_with_digits(tmp_path):
    for name in ("05_2024 דוח", "07.תכן", "08-בדיקות", "5 - רכש ישן", "12 סיכום", "03.2024", "1.2 כללי"):
        (tmp_path / name).mkdir()
    assert [(f.number, f.rest) for f in folders.scan(str(tmp_path))] == [
        ("05", "2024 דוח"), ("5", "רכש ישן"), ("07", "תכן"), ("08", "בדיקות"), ("12", "סיכום")]


@pytest.mark.parametrize("title", ["2024", "1.2 כללי", "3-2-1 x", "05 2024 דוח", "12.03.2024 ישיבה", "א", "א" * 80])
def test_every_folder_name_the_program_makes_is_found_again_by_scan_and_by_a_link(tmp_path, title):
    name = folders.step_folder_name(step(title), "04")
    (tmp_path / name).mkdir()
    assert [f.name for f in folders.scan(str(tmp_path))] == [name]
    item = folders.plan(str(tmp_path), [step("שלב", documents=[str(tmp_path / name)])], TYPE_NAME, "")[1]
    assert item.path == str(tmp_path / name)  # linked, so no second folder is planned


def test_a_date_folder_does_not_take_the_guide_stage_away_from_the_real_stage_folder(tmp_path):
    for name in ("05.01.2025 דוח", "05_רכש", "5-2 סעיף"):  # "." sorts before "_": the date came first and took stage 05
        (tmp_path / name).mkdir()
    links = folders.adopt(folders.scan(str(tmp_path)), [], GUIDE)
    assert [(link.found.name, link.index, link.ref, link.title) for link in links] == [
        ("05_רכש", -1, ref("05"), "05 רכש והתקשרויות")]


def test_scan_returns_at_most_two_hundred_folders_in_number_order(tmp_path):
    for n in range(210):
        (tmp_path / f"{n}_x").mkdir()
    found = folders.scan(str(tmp_path))
    assert len(found) == 200 and found[0].number == "0" and found[-1].number == "199"


def test_scan_raises_the_os_error_of_a_folder_that_cannot_be_read(tmp_path):
    with pytest.raises(FileNotFoundError):
        folders.scan(str(tmp_path / "אין"))
    (tmp_path / "קובץ").write_bytes(b"x")
    with pytest.raises(OSError, match="קובץ"):
        folders.scan(str(tmp_path / "קובץ"))


def numbered(name: str) -> folders.Found:
    number, rest = name.split("_", 1)
    return folders.Found(name, f"C:\\p\\{name}", number, rest)


def test_a_folder_belongs_to_the_step_that_has_its_catalog_reference():
    steps = [step("קניות"), step("המפרט שלנו", ref=ref("04"))]
    links = folders.adopt([numbered("04_שם אחר לגמרי")], steps, GUIDE)
    assert links == [folders.Link(numbered("04_שם אחר לגמרי"), 1, ref("04"), "המפרט שלנו")]


def test_without_a_reference_a_folder_belongs_to_the_step_with_the_same_title():
    steps = [step("05 רכש"), step("רכש חומרים"), step("מקום אחר")]
    links = folders.adopt([numbered("09_רכש"), numbered("11_מקום  אחר")], steps, "")
    assert [(link.index, link.ref, link.title) for link in links] == [(0, "", "05 רכש"), (2, "", "מקום אחר")]
    assert folders.adopt([numbered("1_שלום")], [step("שָׁלוֹם")], "")[0].index == 0  # niqqud and final letters are ignored


def test_the_reference_wins_over_the_title():
    steps = [step("רכש"), step("05 רכש והתקשרויות", ref=ref("05"))]
    assert folders.adopt([numbered("05_רכש")], steps, GUIDE)[0].index == 1


def test_a_folder_with_no_step_becomes_a_guide_step_when_the_catalog_has_its_number():
    links = folders.adopt([numbered("05_ספקים"), numbered("13_דיונים")], [], GUIDE)
    assert [(link.index, link.ref, link.title) for link in links] == [
        (-1, ref("05"), "05 רכש והתקשרויות"), (-1, ref("13"), "13 סיכומי דיונים"),
    ]


def test_a_folder_with_no_step_and_no_guide_entry_becomes_a_step_with_its_own_name():
    links = folders.adopt([numbered("77_מיוחד"), numbered("05_רכש")], [], "")
    assert [(link.index, link.ref, link.title) for link in links] == [(-1, "", "מיוחד"), (-1, "", "רכש")]
    assert [(link.index, link.ref, link.title) for link in folders.adopt([numbered("77_מיוחד")], [], GUIDE)] == [(-1, "", "מיוחד")]
    assert [(link.index, link.ref) for link in folders.adopt([numbered("05_רכש")], [], "no_such_catalog")] == [(-1, "")]


def test_a_step_takes_one_folder_and_a_guide_entry_is_used_once():
    steps = [step("רכש", ref=ref("05"))]
    first, second = folders.adopt([numbered("05_רכש"), numbered("05_רכש ישן")], steps, GUIDE)
    assert (first.index, second.index, second.ref, second.title) == (0, -1, "", "רכש ישן")
    first, second = folders.adopt([numbered("05_א"), numbered("05_ב")], [], GUIDE)
    assert (first.index, first.ref, second.index, second.ref, second.title) == (-1, ref("05"), -1, "", "ב")
    a, b = folders.adopt([numbered("01_רכש"), numbered("02_רכש")], [step("רכש")], "")
    assert (a.index, b.index, b.title) == (0, -1, "רכש")


def test_adopt_keeps_the_order_and_does_not_change_its_arguments():
    steps = [step("רכש")]
    given = [numbered("02_ב"), numbered("01_א")]
    links = folders.adopt(given, steps, GUIDE)
    assert [link.found for link in links] == given and steps == [step("רכש")]
    assert folders.adopt([], steps, GUIDE) == []


def test_a_folder_number_is_matched_by_its_value_and_not_by_the_digits_as_written():
    steps = [step("המפרט שלנו", ref=ref("05"))]
    for name in ("5_שם", "05_שם", "005_שם"):
        assert folders.adopt([numbered(name)], steps, GUIDE) == [folders.Link(numbered(name), 0, ref("05"), "המפרט שלנו")]
    links = folders.adopt([numbered("5_ספקים"), numbered("013_דיונים"), numbered("013_עוד")], [], GUIDE)
    assert [(link.index, link.ref, link.title) for link in links] == [
        (-1, ref("05"), "05 רכש והתקשרויות"), (-1, ref("13"), "13 סיכומי דיונים"), (-1, "", "עוד"),
    ]
    assert folders.adopt([numbered("0_שם")], [], GUIDE)[0].ref == ref("00")  # "0" is the guide's "00" (it has one)
