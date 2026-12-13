r"""Formats and examples attached to the steps of a task type: files and folders chosen on the owner's PC, copied into
the formats library of the workspace so that they travel with it:
    <workspace>\פורמטים\<task type>\<step title>\<the file, or the folder with everything in it>
What is stored for each one (`type_step_format.rel_path`) is its path relative to the library.

Rules. The copy is made with exclusive-create mode, so nothing that exists is overwritten: a name that is taken gets
"-2", "-3", ... The only thing ever removed is the half-made copy that the same call created and could not finish; the
program never deletes or renames a user's file or folder, and removing a format from a step only removes its row.
Only plain files and folders are copied: a link (symlink or junction) or any other kind of item is refused, and so is
an item inside the library itself or one that contains it. One attached item may hold at most LIMIT_FILES files and
LIMIT_BYTES bytes. A folder is copied with its sub-folders but without junk (see `is_junk`); a folder with no file in it
is refused, because only files are made (their folders are made as needed).

Qt-free, and it never touches the sqlite connection (it only takes `UserError` from repo.py). Everything here reads or
writes the disk, so it runs in a worker thread.
"""

from __future__ import annotations

import contextlib
import ntpath
import os
import shutil
import stat

from manager_ist import formats, logic
from manager_ist.repo import UserError

LIMIT_FILES = 2000
LIMIT_BYTES = 500 * 1024 * 1024
MAX_FILE_PATH = 259  # no file is made when its own full path is longer (Windows stops at 260, with the final NUL)

_JUNK = ("desktop.ini", "thumbs.db")
# Why an item cannot be used: short Hebrew phrases that read after "(" in a list and after a colon in a sentence.
NOT_FOUND = "לא נמצא"
UNREADABLE = "לא ניתן לקרוא אותו"
NOT_PLAIN = "קישור, או משהו שאינו קובץ או תיקייה רגילים"
TOO_MANY = f"יותר מ־{LIMIT_FILES} קבצים"
TOO_BIG = f"גדול מ־{LIMIT_BYTES // 2**20}MB"
NO_FILES = "אין בו קבצים"


def is_junk(name: str) -> bool:
    """A name that is never copied out of a folder: a hidden file (it starts with a dot), a temporary file of Office
    (it starts with "~$"), desktop.ini and Thumbs.db. A file the user chose by itself is copied whatever its name."""
    lower = name.lower()
    return lower.startswith((".", "~$")) or lower in _JUNK


def _walk(folder: str, prefix: str, found: list[tuple[str, int]]) -> str:
    """Adds the files under `folder` to `found` as ("prefix\\...", size), folder by folder in name order, and returns
    why it cannot be used, or "" when it can. Stops at the first reason."""
    with os.scandir(folder) as scan:
        entries = sorted(scan, key=lambda entry: entry.name.lower())
    for entry in entries:
        if is_junk(entry.name):
            continue
        if entry.is_symlink() or entry.is_junction():
            return NOT_PLAIN
        name = f"{prefix}\\{entry.name}"
        if entry.is_dir(follow_symlinks=False):
            if reason := _walk(entry.path, name, found):
                return reason
        elif entry.is_file(follow_symlinks=False):
            found.append((name, entry.stat(follow_symlinks=False).st_size))
            if len(found) > LIMIT_FILES:
                return TOO_MANY
        else:
            return NOT_PLAIN
    return ""


def files_of(path: str) -> tuple[list[tuple[str, int]], str]:
    """What the file or folder `path` holds, and whether it can be used: (files, "") or ([], why not). Each file is
    (name, size); the name is relative to the folder that holds `path`: "תבנית.docx" for a file, "דוגמאות\\a.docx"
    for a file inside the folder "דוגמאות". Reads the disk (one stat per file), so call it in a worker thread."""
    try:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode) or os.path.isjunction(path):
            return [], NOT_PLAIN
        if stat.S_ISREG(info.st_mode):
            return ([(ntpath.basename(path), info.st_size)], "") if info.st_size <= LIMIT_BYTES else ([], TOO_BIG)
        if not stat.S_ISDIR(info.st_mode):
            return [], NOT_PLAIN
        found: list[tuple[str, int]] = []
        if reason := _walk(path, ntpath.basename(path), found):
            return [], reason
    except (FileNotFoundError, NotADirectoryError):
        return [], NOT_FOUND
    except OSError:
        return [], UNREADABLE
    if not found:
        return [], NO_FILES
    return (found, "") if sum(size for _name, size in found) <= LIMIT_BYTES else ([], TOO_BIG)


# --------------------------------------------------------------------------------------------------
# Copying into the library
# --------------------------------------------------------------------------------------------------


def format_path(workspace_folder: str, rel_path: str) -> str:
    r"""The full path of an attached format (`type_step_format.rel_path`) in the library of the workspace; "" when
    `rel_path` is not a clean relative path, so that a row of the database never leads out of the library. Nothing is
    looked up on disk (it is the path to open the file or folder with, an explicit action of the user)."""
    relative = logic.relative_path(rel_path)
    return ntpath.join(str(formats.library_dir(workspace_folder)), relative) if relative else ""


def _overlaps(source: str, library: str) -> bool:
    """Whether the two paths are the same, or one is inside the other (links resolved, case ignored)."""
    a, b = (ntpath.normcase(os.path.realpath(path)).rstrip("\\") + "\\" for path in (source, library))
    return a.startswith(b) or b.startswith(a)


def _free_name(folder: str, name: str, is_folder: bool) -> str:
    """`name`, or the first of "stem-2.ext", "stem-3.ext", ... that is not taken in `folder`."""
    stem, extension = (name, "") if is_folder else ntpath.splitext(name)
    candidate, number = name, 1
    while os.path.lexists(ntpath.join(folder, candidate)):
        number += 1
        candidate = f"{stem}-{number}{extension}"
    return candidate


def _make_folders(folder: str, root: str, made: list[str]) -> None:
    """Makes `folder` and the missing folders between it and `root` (which exists), noting each in `made`."""
    if folder != root and folder not in made:
        _make_folders(ntpath.dirname(folder), root, made)
        os.mkdir(folder)
        made.append(folder)


def attach(workspace_folder: str, type_name: str, step_title: str, source: str) -> str:
    r"""Copies the file or folder `source` into `<workspace>\פורמטים\<type name>\<step title>\` (the library is made
    first when it is not there) and returns what to store for it: its path relative to the library, e.g.
    `ניהול פרויקט\הכנות\דוגמאות`. Raises a Hebrew UserError, and then nothing is left of the copy, when `source`
    is not the full path of a file or folder, is not there, is a link or not a plain file or folder, has no file in
    it, has more files or bytes than the limits, is the library or holds it or lies inside it, or when a path in the
    library would be longer than MAX_FILE_PATH or the copy fails (the OSError is the `__cause__`)."""
    source = ntpath.normpath(source.strip()) if source and source.strip() else ""
    base = ntpath.basename(source)
    drive, rest = ntpath.splitdrive(source)
    if drive and rest in ("", "\\", "/"):
        raise UserError("אי אפשר לצרף כונן שלם. יש לבחור קובץ או תיקייה שנמצאים בו")
    if not (drive and ntpath.isabs(source) and base):
        raise UserError("הנתיב שנבחר אינו נתיב מלא של קובץ או של תיקייה")
    files, reason = files_of(source)
    if reason:
        raise UserError(f"לא ניתן לצרף את מה שנבחר: {reason}")
    library = str(formats.library_dir(workspace_folder))
    if _overlaps(source, library):
        raise UserError("אי אפשר לצרף את תיקיית הפורמטים של סביבת העבודה, תיקייה שמכילה אותה או משהו שנמצא בתוכה")
    inside = ntpath.join(logic.safe_folder_name(type_name) or "סוג משימה", logic.safe_folder_name(step_title) or "שלב")
    folder = ntpath.join(library, inside)
    name = _free_name(folder, base, is_folder=os.path.isdir(source))
    targets = [ntpath.join(folder, name + file[len(base) :]) for file, _size in files]
    if any(logic.path_length(target) > MAX_FILE_PATH for target in targets):
        raise UserError(
            f"הנתיב של אחד הקבצים בתיקיית הפורמטים ארוך מדי (יותר מ־{MAX_FILE_PATH} תווים). "
            "יש לקצר את שם הקובץ או התיקייה, את שם השלב או את שם סוג המשימה"
        )
    made_files: list[str] = []
    made_folders: list[str] = []
    try:
        formats.ensure_library(workspace_folder)
        os.makedirs(folder, exist_ok=True)
        for (file, _size), target in zip(files, targets, strict=True):
            _make_folders(ntpath.dirname(target), folder, made_folders)
            with open(ntpath.join(ntpath.dirname(source), file), "rb") as original, open(target, "xb") as copy:
                made_files.append(target)  # from here on the file is ours, also when it is only half written
                shutil.copyfileobj(original, copy)
    except BaseException as error:
        for path in reversed(made_files):
            with contextlib.suppress(OSError):
                os.remove(path)
        for path in reversed(made_folders):
            with contextlib.suppress(OSError):
                os.rmdir(path)
        if isinstance(error, OSError):
            raise UserError(
                "ההעתקה לתיקיית הפורמטים נכשלה (אין הרשאה, אין מקום בדיסק או שהקובץ בשימוש). לא צורף דבר"
            ) from error
        raise
    return ntpath.join(inside, name)
