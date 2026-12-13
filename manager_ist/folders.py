"""Real folders for a task: the project folder, and inside it one numbered folder per step, each with an explanation
file and copies of the ready formats of the formats library. Also the reverse: reading the numbered folders of an
existing project folder and matching them to the steps of a task.

Qt-free and sqlite-free: every function that touches the disk (also plan(), which looks at the folders its steps are
linked to) runs in a worker thread. The program never deletes, renames or overwrites anything here: folders that exist
are reused, files are created with exclusive-create mode, and the one thing that is removed is the half-written copy
that this very call created and could not finish. Known and accepted: a hard kill in the middle of a copy can leave a
truncated file that later runs take for a file that is already there, and two steps may be planned the same path.

The folders of the steps of a task type (plan_type_steps) use the same look() and create(): they hold the files and
folders that were attached to the step in the formats library (step_formats.py), copied as they are, with what is in them.

Every Hebrew message made here shows each path, file name and system message as a left-to-right run (_ltr), so the
screens that show them must not wrap them again.
"""

from __future__ import annotations

import contextlib
import ntpath
import os
import re
import shutil
import stat
from collections.abc import Callable
from typing import NamedTuple

from manager_ist import APP_NAME, catalog, logic, step_formats

README_STAGE = "הסבר על השלב.txt"  # the explanation file of a step
README_FOLDER = "הסבר על התיקייה.txt"  # the explanation file of a cross-cutting folder
# A longer folder path is refused: Windows stops at 260 and the files inside need room. Lengths are counted in
# UTF-16 code units, as Windows does (see logic.path_length). A file is not made when its own full path is longer
# than step_formats.MAX_FILE_PATH (259: 260 is the limit with the final NUL).
MAX_PATH = 230

_MAX_FILES = 100  # formats copied into one folder
_MAX_BYTES = 50 * 1024 * 1024  # the largest format file that is copied
_RLM = "\u200f"  # makes a line right-to-left in Notepad, also a line that starts with an English abbreviation
_LRE = "\N{LEFT-TO-RIGHT EMBEDDING}"
_PDF = "\N{POP DIRECTIONAL FORMATTING}"
_BIDI_CONTROLS = dict.fromkeys([*range(0x202A, 0x202F), *range(0x2066, 0x206A)])  # embeddings, overrides, isolates
_LEADING_NUMBER = re.compile(r"[0-9]+[\s._-]+")
# 1-3 digits and a separator: a year (4 digits) is not a step, and neither is a date or a decimal ("12.03.2024",
# "05-01-25", "1.2"): the digits must not be followed by "." or "-" and another digit. The "_" after the number is
# never refused, so every "<number>_<title>" that step_folder_name makes is recognised again.
_NUMBERED_FOLDER = re.compile(r"([0-9]{1,3})(?![.-][0-9])[\s._-]+(.*\S)")
# What a file name ends with (".docx"; not "v1.2"). Only a guess, for a linked path that is not on the disk to ask.
_FILE_EXTENSION = re.compile(r"\.[0-9]*[A-Za-z][A-Za-z0-9]{0,4}$")


class Item(NamedTuple):
    kind: str  # "project" | "step" | "folder"
    index: int  # position in the steps list given to plan(); -1 for the project folder
    name: str  # the folder name (last part of the path), e.g. "04_מפרט ותוכנית עבודה"
    path: str  # the full path of the folder to make; a step linked to a folder of the project keeps that one
    readme: str  # the name of the explanation file; "" = none (project folder, step typed by hand)
    readme_text: str  # its full text; "" when there is no explanation file
    source: str  # the formats folder to copy files from; "" = none; it may not exist
    attached: tuple[str, ...] = ()  # a step of a task type with formats attached to it: then `source` is the
    # formats library, and these are the paths (relative to it) of the files and folders to copy, with all they hold


class Look(NamedTuple):
    state: str  # "new" | "exists" | "file" (a file is in the way) | "long" | "error"
    adds: tuple[str, ...]  # the files create() would add now, never one whose name is taken; () unless new/exists
    detail: str  # Hebrew text for "error", "file" and "long" (the folder path is over MAX_PATH, or the path of a
    # file to add is over 259 characters); else ""
    parents: int = 0  # only on the project folder and only when it is "new": how many of its parent folders are
    # missing too, which create() makes as well; 0 everywhere else


class Outcome(NamedTuple):
    index: int  # Item.index
    path: str
    ready: bool  # the folder is there after the call: made now, or it already was a folder
    refused: tuple[str, ...]  # "name (reason)" of the formats not copied (over the limits; for a task type: also an
    # attached item that is missing or not a plain file or folder); not an error
    error: str  # "" or a Hebrew message with the system's text (the first problem and how many more); the
    # folder is then not there (ready is False) or some of its files are missing


class Found(NamedTuple):
    name: str  # the folder name, e.g. "05_רכש"
    path: str
    number: str  # the digits as written, e.g. "05"
    rest: str  # the name after the number and its separator, e.g. "רכש"


class Link(NamedTuple):
    found: Found
    index: int  # the step (in the steps given to adopt) the folder belongs to; -1 = a new step is needed
    ref: str  # the catalog reference of a new step, "" when none; of the step itself when index >= 0
    title: str  # the title of a new step; the title of the step itself when index >= 0


# --------------------------------------------------------------------------------------------------
# Names and the plan (the only disk access is a stat of each folder a step is linked to)
# --------------------------------------------------------------------------------------------------


def _ltr(text: object) -> str:
    """Text as a left-to-right run, so that a path, a file name or a system message keeps its order inside a Hebrew
    sentence (display only). The same as `ui.widgets.ltr` (an embedding padded with right-to-left marks, never the
    isolate characters: see there), which this Qt-free module cannot import."""
    return f"{_RLM}{_LRE}{str(text).translate(_BIDI_CONTROLS)}{_PDF}{_RLM}"


def _bare(title: str) -> str:
    """A step title without its leading number ("04 מפרט" -> "מפרט")."""
    return _LEADING_NUMBER.sub("", title.strip(), count=1).strip()


def _folder_number(path: str) -> str:
    """The digits a numbered folder starts with, as written ("5" for "5_רכש"); "" for no path or another name."""
    match = _NUMBERED_FOLDER.fullmatch(ntpath.basename(path))
    return match[1] if match else ""


def number_steps(steps: list[dict], linked: list[str] | None = None) -> list[str]:
    """The number prefix of every step, in the order of `steps`. A step chosen from a guide keeps the code of its
    entry. A step typed by hand gets the smallest number that is not used in the task and is at least its 1-based
    position among the steps of kind "step" (a hand-typed folder counts all the steps before it).

    `linked` (default: none) holds, for each step, the folder it is already linked to or "" (what plan() found). The
    number of such a folder is in use, so no other hand-typed step gets it; a hand-typed step with a folder takes
    that folder's number itself, as written, and uses up no other number."""
    entries = [catalog.entry(step.get("ref", "")) for step in steps]
    kept = [_folder_number(path) for path in linked or [""] * len(steps)]
    used = {int(e.code) for e in entries if e is not None and e.code.isdigit()} | {int(n) for n in kept if n}
    numbers, position = [], 0
    for step, found, keep in zip(steps, entries, kept, strict=True):
        if step.get("kind", "step") == "step":
            position += 1
        if found is not None or keep:
            numbers.append(found.code if found is not None else keep)
            continue
        number = max(position, 1)
        while number in used:
            number += 1
        used.add(number)
        numbers.append(f"{number:02d}")
    return numbers


def step_folder_name(step: dict, number: str) -> str:
    """"<number>_<title>": the title without its own leading number, safe as a Windows name, at most 60 letters."""
    return f"{number}_{logic.safe_folder_name(_bare(step.get('title', '')), 60) or 'שלב'}"


def _output_line(output: catalog.Output) -> str:
    line = f"• {output.name}" + (f" ({output.abbr})" if output.abbr else "")
    return line + (f" – {output.note}" if output.note else "")


def readme_text(ref: str) -> str:
    """The Hebrew text of the explanation file of the catalog entry `ref` points to; "" when there is none. Every
    line starts with a right-to-left mark."""
    item = catalog.entry(ref)
    if item is None:
        return ""
    stage = not item.folder
    lines = [f"{'הסבר על השלב' if stage else 'הסבר על התיקייה'}: {catalog.title(item)}", ""]
    lines += ["מה עושים בשלב" if stage else "מה שומרים בתיקייה", item.does, ""]
    if item.outputs:
        lines += ["מסמכים ותוצרים", *map(_output_line, item.outputs), ""]
    lines += ["מתי עוברים לשלב הבא" if stage else "מתי נדרשת פעולה", item.advance, ""]
    if notes := catalog.notes(ref):
        lines += ["הערות מהמדריך", *(f"• {note.title} – {note.text}" for note in notes), ""]
    lines.append(f"הקובץ נוצר על ידי {APP_NAME} ואפשר לערוך אותו.")
    return "\n".join(_RLM + line for line in lines)


def _is_folder(path: str) -> bool:
    """Whether the document `path` is a folder: what the disk says when something of that name is there (so
    "03_Proj.Alpha" is a folder and a file "03_RFI" is not), else, for a name that is not there or that cannot be
    asked about, whether it ends like a file ("03_RFI.docx" does not)."""
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except OSError:
        return not _FILE_EXTENSION.search(ntpath.basename(path))


def _linked_folder(project: str, step: dict) -> str:
    """The folder of the project the step is already linked to: its first document that is a numbered folder
    ("5_רכש") directly inside the project folder `project`, as a normalised path; "" when it has none. One stat per
    candidate, so this belongs in a worker thread."""
    for document in step.get("documents") or ():
        path = ntpath.normpath(document.strip())
        parent, name = ntpath.split(path)
        if (_NUMBERED_FOLDER.fullmatch(name) and ntpath.normcase(parent) == ntpath.normcase(project)
                and _is_folder(path)):
            return path
    return ""


def _formats_folder(library: str, type_name: str, folder: str) -> str:
    """"<library>\\<type name>\\<folder>" with the type name made safe; "" when a part is missing."""
    type_folder = logic.safe_folder_name(type_name)
    return ntpath.join(library, type_folder, folder) if library.strip() and type_folder and folder else ""


def _project_path(project_folder: str) -> str:
    """The normalised full path of the project folder; a Hebrew ValueError when it is blank or not a full path."""
    path = ntpath.normpath(project_folder.strip()) if project_folder.strip() else ""
    drive, rest = ntpath.splitdrive(path)
    if not (drive and rest[:1] == "\\" and ntpath.basename(path)):
        example = _ltr(r"C:\פרויקטים\שם הפרויקט")
        raise ValueError(f"נתיב תיקיית הפרויקט חייב להיות מלא, למשל {example}")
    return path


def plan(project_folder: str, steps: list[dict], type_name: str, library: str) -> list[Item]:
    """The project folder (index -1), then one item per step in the order of `steps`.

    A step that is linked to a numbered folder directly inside the project folder (one of its "documents") keeps that
    folder, with its name and its path, however the step was renamed or renumbered since: it is never given a second
    folder. Any other step gets "<number>_<title>".

    A step chosen from a guide gets its explanation file and takes formats from the canonical folder of its entry in
    the library, under the task type of ITS OWN guide (a renamed task type loses nothing), even when it was renamed.
    A step typed by hand takes formats from "<library>\\<type_name>\\<its title without the leading number>", so
    renumbering never changes the folder it reads; `type_name` is the live name of the task type. A step with a true
    "own_folder" (one made from a default step of its task type that has a folder name or formats: plan_type_steps
    makes its folder) gets no item here, so that its formats are not copied twice; it still takes its number. Raises
    ValueError (Hebrew) when `project_folder` is blank or not a full path. The only disk access is the stat of each
    linked folder, which tells a folder from a file: call it in a worker thread, with look() and create()."""
    path = _project_path(project_folder)
    items = [Item("project", -1, ntpath.basename(path), path, "", "", "")]
    linked_folders = [_linked_folder(path, step) for step in steps]
    numbers = number_steps(steps, linked_folders)
    for index, (step, number, linked) in enumerate(zip(steps, numbers, linked_folders, strict=True)):
        if step.get("own_folder"):
            continue
        ref = step.get("ref", "")
        found = catalog.entry(ref)
        folder = step.get("kind", "step") == "folder"
        name = ntpath.basename(linked) if linked else step_folder_name(step, number)
        if found:
            own_type = catalog.CATALOGS[ref.partition("/")[0]].type_name
            source = _formats_folder(library, own_type, catalog.folder_name(found))
        else:
            source = _formats_folder(library, type_name, logic.safe_folder_name(_bare(step.get("title", ""))))
        readme = (README_FOLDER if folder else README_STAGE) if found else ""
        items.append(Item(
            "folder" if folder else "step", index, name, linked or ntpath.join(path, name),
            readme, readme_text(ref), source,
        ))
    return items


def type_step_folder(step: dict) -> str:
    """The folder name that a step of a task type (a row of `repo.type_step_rows`) offers to make in the folder of a
    task: its own folder name, else its title made safe; "" when the step has neither a folder name nor formats, so
    that no folder is asked about."""
    if not (step.get("folder_name") or step.get("formats")):
        return ""
    return step.get("folder_name") or logic.safe_folder_name(step.get("title", ""), 60) or "שלב"


def plan_type_steps(task_folder: str, steps: list[dict], library: str) -> list[Item]:
    """The folder of the task (index -1), then one item per step in the order of `steps`, for the steps of a task
    type that got a folder: {"folder": the folder name the user chose, "formats": [the `rel_path` of every format
    attached to the step]}. The folder is made inside the folder of the task, with the name made safe for Windows
    (at most 60 letters), and holds the attached files and folders copied from `library` as they are (`Item.attached`):
    look() and create() do the rest, like for every other plan. No explanation file is made. Raises ValueError
    (Hebrew) when `task_folder` is blank or not a full path. The disk is not touched."""
    path = _project_path(task_folder)
    items = [Item("project", -1, ntpath.basename(path), path, "", "", "")]
    for index, step in enumerate(steps):
        name = logic.safe_folder_name(step.get("folder", ""), 60) or "שלב"
        attached = tuple(step.get("formats", ()))
        items.append(Item("step", index, name, ntpath.join(path, name), "", "", library, attached))
    return items


# --------------------------------------------------------------------------------------------------
# Looking and making (worker thread)
# --------------------------------------------------------------------------------------------------


def _state(path: str) -> tuple[str, str]:
    """The `Look.state` of the folder `path` and its Hebrew `detail`."""
    if (length := logic.path_length(path)) > MAX_PATH:
        return "long", f"נתיב התיקייה ארוך מדי ({length} תווים, לכל היותר {MAX_PATH}): {_ltr(path)}"
    try:
        mode = os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        root = ntpath.splitdrive(path)[0] + "\\"
        if not os.path.isdir(root):  # no such drive or share: the folder is not "new", it cannot be made at all
            return "error", f"הכונן או השיתוף אינם זמינים: {_ltr(root)}"
        return "new", ""
    except OSError as exc:
        return "error", f"לא ניתן לבדוק את התיקייה {_ltr(path)}: {_ltr(exc)}"
    if stat.S_ISDIR(mode):
        return "exists", ""
    return "file", f"קיים קובץ בשם הזה במקום התיקייה, ולכן היא לא תיווצר: {_ltr(path)}"


def _missing_parents(path: str) -> int:
    """How many folders above `path` do not exist: the walk up ends at the first one that does."""
    count, parent = 0, ntpath.dirname(path)
    while parent != ntpath.dirname(parent) and not os.path.isdir(parent):  # a root is its own parent
        count, parent = count + 1, ntpath.dirname(parent)
    return count


def _is_format(entry: os.DirEntry) -> bool:
    return entry.is_file(follow_symlinks=False) and not step_formats.is_junk(entry.name)


def _long_file(folder: str, name: str) -> str:
    """Hebrew text when the file `name` in `folder` would have a path over step_formats.MAX_FILE_PATH characters;
    else ""."""
    path = ntpath.join(folder, name)
    if (length := logic.path_length(path)) <= step_formats.MAX_FILE_PATH:
        return ""
    return (
        f"הנתיב של הקובץ {_ltr(name)} ארוך מדי ({length} תווים, לכל היותר {step_formats.MAX_FILE_PATH}): {_ltr(path)}"
    )


def _attached(item: Item) -> tuple[list[tuple[str, str]], list[str]]:
    """The files of the formats attached to a step of a task type (`Item.attached`), as (name in the folder, path of
    the file in the library): an attached file keeps its name, an attached folder its name and everything inside
    it. What is refused is told with the reason, and the rest is still copied: an attached item that is not there any
    more (deleted from the library by hand), is not a plain file or folder, is over the limits of step_formats, or whose
    path is not a clean relative one."""
    copies, refused = [], []
    for attached in item.attached:
        relative = logic.relative_path(attached) if item.source.strip() else ""
        path = ntpath.join(item.source, relative)
        files, reason = step_formats.files_of(path) if relative else ([], "הנתיב אינו תקין")
        if reason:
            refused.append(f"{_ltr(ntpath.basename(attached))} ({reason})")
        copies += [(name, ntpath.join(ntpath.dirname(path), name)) for name, _size in files]
    return copies, refused


def _formats(item: Item) -> tuple[list[tuple[str, str]], list[str]]:
    """(name in the folder, path of the file to copy) of the files to copy from the formats folder of `item`, and the
    files refused with the reason. A file with the name of the explanation file is left out: the program makes that
    one. Nothing when the folder is not there; any other OSError is raised."""
    if item.attached:
        return _attached(item)
    if not item.source:
        return [], []
    readme = ntpath.normcase(item.readme)
    try:
        with os.scandir(item.source) as entries:
            files = sorted(
                (entry.name, entry.stat().st_size)
                for entry in entries
                if _is_format(entry) and ntpath.normcase(entry.name) != readme
            )
    except (FileNotFoundError, NotADirectoryError):
        return [], []
    copies, refused = [], []
    for position, (name, size) in enumerate(files):
        if position >= _MAX_FILES:
            refused.append(f"{_ltr(name)} (יותר מ-{_MAX_FILES} קבצים בתיקיית הפורמטים)")
        elif size > _MAX_BYTES:
            refused.append(f"{_ltr(name)} (גדול מ-{_MAX_BYTES // 2**20}MB)")
        else:
            copies.append((name, ntpath.join(item.source, name)))
    return copies, refused


def look(items: list[Item]) -> list[Look]:
    """What the disk says about every item (read-only): the state of its folder and the files create() would add.
    A formats folder that cannot be read adds nothing here; create() reports it. A project folder that is "new" also
    says how many of its parent folders are missing (create() makes those too)."""
    looks = []
    for item in items:
        state, detail = _state(item.path)
        adds: tuple[str, ...] = ()
        if state in ("new", "exists"):
            try:
                names = [name for name, _source in _formats(item)[0]]
            except OSError:
                names = []
            wanted = ([item.readme] if item.readme else []) + names
            adds = tuple(name for name in wanted if not os.path.lexists(ntpath.join(item.path, name)))
            too_long = _long_file(item.path, max(adds, key=logic.path_length)) if adds else ""
            if too_long:
                state, detail, adds = "long", too_long, ()
        parents = _missing_parents(item.path) if item.kind == "project" and state == "new" else 0
        looks.append(Look(state, adds, detail, parents))
    return looks


def _make_file(path: str, write: Callable, **options) -> None:
    """Creates `path` (exclusive: never replaces anything) and lets write(file) fill it. Nothing happens when the
    name is already taken, by a file or by a folder. A file whose filling failed is removed again: it is half
    written and ours."""
    try:
        file = open(path, **options)
    except OSError:
        if os.path.lexists(path):  # taken; a folder of that name is reported by Windows as "access denied"
            return
        raise
    try:
        with file:
            write(file)
    except BaseException:
        with contextlib.suppress(OSError):  # the error that matters is the one being raised
            os.remove(path)
        raise


def _write_text(path: str, text: str) -> None:
    _make_file(path, lambda file: file.write(text), mode="x", encoding="utf-8-sig", newline="\r\n")


def _copy(source: str, path: str) -> None:
    with open(source, "rb") as src:
        _make_file(path, lambda file: shutil.copyfileobj(src, file), mode="xb")


def _make_folder(item: Item) -> None:
    """Makes the folder unless it is there. A step folder never makes its parent."""
    if item.kind == "project":
        os.makedirs(item.path, exist_ok=True)
        return
    try:
        os.mkdir(item.path)
    except FileExistsError:
        if not os.path.isdir(item.path):
            raise


def _make(item: Item) -> Outcome:
    state, detail = _state(item.path)
    if state in ("file", "long"):
        return Outcome(item.index, item.path, False, (), detail)
    try:
        _make_folder(item)
    except OSError as exc:
        no_project = isinstance(exc, FileNotFoundError) and item.kind != "project"
        text = "תיקיית הפרויקט לא קיימת, ולכן התיקייה לא נוצרה" if no_project else "לא ניתן ליצור את התיקייה"
        return Outcome(item.index, item.path, False, (), f"{text}: {_ltr(exc)}")
    errors: list[str] = []
    try:
        copies, refused = _formats(item)
    except OSError as exc:
        copies, refused = [], []
        errors.append(f"לא ניתן לקרוא את תיקיית הפורמטים {_ltr(item.source)}: {_ltr(exc)}")
    files = ([(item.readme, "")] if item.readme else []) + copies
    for name, source in files:
        if too_long := _long_file(item.path, name):
            errors.append(too_long)
            continue
        path = ntpath.join(item.path, name)
        try:
            if source:
                if "\\" in name:  # a file inside an attached folder
                    os.makedirs(ntpath.dirname(path), exist_ok=True)
                _copy(source, path)
            else:
                _write_text(path, item.readme_text)
        except OSError as exc:
            errors.append(f"הקובץ {_ltr(name)} לא נוצר: {_ltr(exc)}")
    error = errors[0] if errors else ""
    if len(errors) > 1:
        error += " (ועוד תקלה אחת)" if len(errors) == 2 else f" (ועוד {len(errors) - 1} תקלות)"
    return Outcome(item.index, item.path, True, tuple(refused), error)


def create(items: list[Item], chosen: set[int]) -> list[Outcome]:
    """Makes the folders of the items whose index is in `chosen`, in order, each with its explanation file and its
    formats. Existing folders and files are left alone, and so is a folder in the place of a file, so a second run
    adds nothing. An OSError never escapes: it becomes the Hebrew `error` of that item's Outcome, and the other
    items are still tried, except when the project folder (index -1) fails: nothing can be made inside it, so
    the result then ends with its failed Outcome and no step is tried or listed. A file that would have too long a
    path is not made and is reported."""
    outcomes = []
    for item in items:
        if item.index in chosen:
            outcomes.append(_make(item))
            if item.index == -1 and not outcomes[-1].ready:
                break
    return outcomes


# --------------------------------------------------------------------------------------------------
# Adopting an existing project folder
# --------------------------------------------------------------------------------------------------


def scan(folder: str) -> list[Found]:
    """The sub-folders of `folder` whose names start with a number of one to three digits and a separator
    ("05_רכש", "5 - רכש"; not a year, a date or a decimal such as "12.03.2024" or "1.2 כללי"), by number and then
    by name, at most 200. Files are ignored. An OSError (a folder that cannot be read) is raised."""
    with os.scandir(folder) as entries:
        matches = [(entry, _NUMBERED_FOLDER.fullmatch(entry.name)) for entry in entries if entry.is_dir()]
    found = [Found(entry.name, entry.path, match[1], match[2]) for entry, match in matches if match]
    return sorted(found, key=lambda f: (int(f.number), f.name))[:200]


def adopt(found: list[Found], steps: list[dict], catalog_key: str) -> list[Link]:
    """Matches the folders to the steps of a task. A folder belongs to the step whose reference is the catalog
    key and the folder's number, else to the step with the same title (leading number ignored); a step takes at
    most one folder. A folder with no step gets a new step: from the guide when `catalog_key` has an entry with
    its number that no step has, else a step typed by hand with the folder's own name. No disk access."""
    used: set[int] = set()
    refs = {step.get("ref", "") for step in steps}
    titles = [logic.norm(_bare(step.get("title", ""))) for step in steps]
    links = []
    for one in found:
        ref = f"{catalog_key}/{int(one.number):02d}" if catalog_key else ""  # "5" and "005" are the stage "05"
        index = next((i for i, step in enumerate(steps) if ref and step.get("ref") == ref and i not in used), -1)
        if index < 0:
            index = next((i for i, title in enumerate(titles) if title == logic.norm(one.rest) and i not in used), -1)
        if index >= 0:
            used.add(index)
            links.append(Link(one, index, steps[index].get("ref", ""), steps[index].get("title", "")))
            continue
        guide = catalog.entry(ref)
        if guide is not None and ref not in refs:
            refs.add(ref)
            links.append(Link(one, -1, catalog.reference(catalog_key, guide), catalog.title(guide)))
        else:
            links.append(Link(one, -1, "", one.rest))
    return links
