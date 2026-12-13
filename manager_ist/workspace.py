"""The workspace folder: creating and opening it, its preferences file, backups, recent workspaces, path warnings.

Remembered (recent) workspace paths are inert strings. The functions below that load, add, remove or clear them
never stat, resolve, open or list a remembered path; the filesystem is touched only when the user explicitly picks
a workspace (check_workspace / open_workspace / create_workspace).
"""

from __future__ import annotations

import contextlib
import copy
import ctypes
import json
import os
import re
import shutil
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PureWindowsPath

from manager_ist import APP_NAME, db, logic
from manager_ist.repo import Repo, UserError

DB_NAME = "workspace.db"
PREFS_NAME = "workspace.json"
WORKBOOK_NAME = f"{APP_NAME}.xlsx"
BACKUP_DIR = "backups"
KEEP_BACKUPS = 10
MAX_RECENTS = 10
MAX_FOLDER_PATH = 200  # Windows stops at 260 characters in total; backups add a file name below the folder

DEFAULT_PREFS = {
    "task_columns": [],  # keys of the visible task-table columns; empty = the table's own default columns
    "group_by": "status",  # the dashboard's "התפלגות לפי" selection
    "workbook": {"signature": "", "refreshed_at": "", "stale": True},  # state of the workbook (WORKBOOK_NAME)
    "today_enabled": True,  # the "tasks for today" window opens with the workspace (see manager_ist/today.py)
    "today_last_shown": "",  # the day (ISO) it opened last: it opens once a day
    "me_id": None,  # the person "me" (a person id); the window shows only the tasks of that person; None = all
}
_BACKUP_NAME = re.compile(r"^workspace-\d{8}-\d{6}\.db$")
_INVALID_NAME_CHARS = set('<>:"/\\|?*') | {chr(c) for c in range(32)}
_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_CANNOT_OPEN = (
    "לא ניתן לפתוח את מסד הנתונים כרגע. ייתכן שהוא נעול על ידי תוכנה אחרת, שהכונן אינו זמין או שאין הרשאה"
)
_SYNC_FOLDER_PREFIXES = ("onedrive", "dropbox", "google drive", "googledrive", "icloud")
DRIVE_FIXED, DRIVE_REMOTE = 3, 4  # GetDriveTypeW results


def _atomic_write_json(path: Path, data: dict) -> None:
    """Write to `<file>.partial`, then rename over the target: a crash never leaves a half-written file."""
    partial = path.with_name(path.name + ".partial")
    try:
        partial.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(partial, path)
    except OSError:
        partial.unlink(missing_ok=True)
        raise


def _read_json_object(path: Path) -> dict | None:
    """The JSON object stored in the file; None when it is missing, unreadable or not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # RecursionError: absurdly nested brackets
        return None
    return data if isinstance(data, dict) else None


def _clean_prefs(loaded: dict | None) -> dict:
    """The defaults overlaid with what workspace.json holds. Unknown keys and values of the wrong type are ignored."""
    prefs = copy.deepcopy(DEFAULT_PREFS)
    loaded = loaded or {}
    columns, group_by, state = loaded.get("task_columns"), loaded.get("group_by"), loaded.get("workbook")
    if isinstance(columns, list):
        prefs["task_columns"] = [key for key in columns if isinstance(key, str)]
    if isinstance(group_by, str) and group_by in logic.GROUPINGS:  # a grouping that no longer exists (an older workspace) is dropped
        prefs["group_by"] = group_by
    if isinstance(state, dict):
        for key, default in DEFAULT_PREFS["workbook"].items():
            if isinstance(state.get(key), type(default)):
                prefs["workbook"][key] = state[key]
    for key in ("today_enabled", "today_last_shown"):
        if type(loaded.get(key)) is type(DEFAULT_PREFS[key]):
            prefs[key] = loaded[key]
    if type(loaded.get("me_id")) is int:
        prefs["me_id"] = loaded["me_id"]
    return prefs


class Workspace:
    """An open workspace: folder, database connection, repository and the preferences of workspace.json."""

    def __init__(self, folder: Path | str, conn: sqlite3.Connection):
        self.folder = Path(folder)
        self.db_path = self.folder / DB_NAME
        self.workbook_path = self.folder / WORKBOOK_NAME
        self.backup_dir = self.folder / BACKUP_DIR
        self.conn = conn
        self.repo = Repo(conn)
        self.upgrade_copy: Path | None = None  # set when opening upgraded an older database: the copy made first
        self.user_id: int | None = None  # the person who logged in with his code (org.py); None: no login
        loaded = _read_json_object(self.folder / PREFS_NAME)
        self.prefs = _clean_prefs(loaded)
        if loaded is None:  # missing or corrupt: write the defaults (a failure is harmless)
            with contextlib.suppress(UserError):
                self.save_prefs()

    @property
    def name(self) -> str:
        """The workspace's display name (stored in the database, so it travels with backups)."""
        return self.repo.workspace_name()

    def save_prefs(self) -> None:
        try:
            _atomic_write_json(self.folder / PREFS_NAME, self.prefs)
        except OSError as e:
            raise UserError("לא ניתן לשמור את העדפות סביבת העבודה") from e

    def mark_workbook_stale(self) -> None:
        """Remember that the Excel workbook no longer matches the database (it needs refreshing)."""
        if not self.prefs["workbook"].get("stale"):
            self.prefs["workbook"]["stale"] = True
            self.save_prefs()

    def close(self) -> None:
        """Back up the database if anything changed in this session, then close the connection.

        The connection is closed even when the backup fails (the failure is raised as a UserError afterwards).
        """
        try:
            if self.repo.dirty:
                backup_now(self)
                self.repo.dirty = False
        finally:
            self.conn.close()


# --------------------------------------------------------------------------------------------------
# Creating, checking and opening
# --------------------------------------------------------------------------------------------------


def _check_folder_name(name: str) -> str:
    """The trimmed name, or a UserError when Windows cannot use it as a folder name."""
    name = name.strip()
    if not name:
        raise UserError("יש להזין שם לסביבת העבודה")
    if _INVALID_NAME_CHARS & set(name):
        raise UserError('שם סביבת העבודה אינו יכול להכיל את התווים \\ / : * ? " < > |')
    if name.endswith("."):
        raise UserError("שם סביבת העבודה אינו יכול להסתיים בנקודה")
    if name.split(".")[0].rstrip().upper() in _RESERVED_NAMES:
        raise UserError("השם שנבחר שמור למערכת ההפעלה (כמו CON או NUL). נא לבחור שם אחר")
    return name


def _full_path(folder: str) -> Path:
    """The folder as a Path. Blank or relative text is refused: it would silently mean the current directory."""
    if not folder.strip():
        raise UserError("לא נבחרה תיקייה")
    path = Path(folder)
    if not path.is_absolute():
        raise UserError("הנתיב שנבחר אינו נתיב מלא. יש לבחור תיקייה מתוך הכונן, למשל C:\\Labs")
    return path


def _undo_creation(folder: Path, existed: bool) -> None:
    """Remove what a failed create_workspace made: the whole folder, or (if it was there before) its contents."""
    if not existed:
        shutil.rmtree(folder, ignore_errors=True)
        return
    with contextlib.suppress(OSError):
        for child in folder.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)


def check_new_workspace(parent_dir: str, name: str) -> tuple[str, Path, bool]:
    """Validate the place of a new workspace without creating anything: (clean name, folder, folder exists).

    Raises a Hebrew UserError for an invalid Windows folder name, a missing or relative parent folder, a path that
    is too long and an existing non-empty folder. Safe to run in a worker thread (it only reads the file system).
    """
    name = _check_folder_name(name)
    parent = _full_path(parent_dir)
    folder = parent / name
    try:
        if not parent.is_dir():
            raise UserError("התיקייה שנבחרה אינה קיימת")
        if len(str(folder)) > MAX_FOLDER_PATH:
            raise UserError("הנתיב ארוך מדי. נא לבחור שם קצר יותר או תיקייה קרובה יותר לשורש הכונן")
        existed = folder.exists()
        if existed and (not folder.is_dir() or any(folder.iterdir())):
            raise UserError("כבר קיים בתיקייה פריט בשם זה שאינו תיקייה ריקה. נא לבחור שם אחר")
    except OSError as e:
        raise UserError("אין גישה לתיקייה שנבחרה") from e
    return name, folder, existed


def create_workspace(parent_dir: str, name: str, checked: tuple[str, Path, bool] | None = None) -> Workspace:
    """Create `<parent_dir>/<name>` with a new database and open it (see check_new_workspace for the refusals).

    `checked` is the result of check_new_workspace when the caller already ran it (in a worker thread).
    If the creation fails, everything this call made is removed again (an existing empty folder stays, empty).
    """
    name, folder, existed = checked or check_new_workspace(parent_dir, name)
    try:
        folder.mkdir(exist_ok=True)
        db.create_database(folder / DB_NAME, name)
        (folder / BACKUP_DIR).mkdir(exist_ok=True)
        conn = db.connect(folder / DB_NAME)
    except (OSError, sqlite3.Error) as e:
        _undo_creation(folder, existed)
        raise UserError("לא ניתן ליצור את סביבת העבודה במיקום שנבחר. ייתכן שאין הרשאה או מקום פנוי") from e
    return Workspace(folder, conn)


def check_workspace(folder: str) -> None:
    """Raise a Hebrew UserError unless `folder` holds a usable workspace. Creates and changes nothing.

    Checks: the folder is reachable, workspace.db exists, it is a SQLite file of ours (application id), not made
    by a newer version (user_version), and passes SQLite's quick_check. Safe to run in a worker thread.
    """
    folder_path = _full_path(folder)
    db_path = folder_path / DB_NAME
    try:
        if not folder_path.is_dir():
            raise UserError("התיקייה לא נמצאה. ייתכן שהכונן אינו מחובר או שהתיקייה הועברה")
        if not db_path.is_file():
            raise UserError(f"התיקייה שנבחרה אינה סביבת עבודה של {APP_NAME} (לא נמצא בה מסד נתונים)")
        header = db.read_header(db_path)
    except PermissionError as e:
        raise UserError("אין הרשאה לגשת לתיקייה או לקובץ מסד הנתונים") from e
    except OSError as e:
        raise UserError("לא ניתן לקרוא את התיקייה. ייתכן שהכונן אינו זמין") from e
    if header is None:
        raise UserError("קובץ מסד הנתונים אינו תקין (אינו מסד נתונים של SQLite)")
    application_id, user_version = header
    if application_id != db.APPLICATION_ID or user_version < 1:
        raise UserError(f"קובץ מסד הנתונים שייך לתוכנה אחרת ולא ל{APP_NAME}")
    if user_version > db.USER_VERSION:
        raise UserError("סביבת העבודה נוצרה בגרסה חדשה יותר של התוכנה. יש להשתמש בגרסה עדכנית")
    try:
        intact = db.is_intact(db_path)
    except sqlite3.Error as e:  # not evidence of damage: never tell the user to restore a backup for this
        raise UserError(_CANNOT_OPEN) from e
    if not intact:
        raise UserError(
            "מסד הנתונים פגום. ניתן לשחזר מגיבוי: במסך הפתיחה בוחרים ב״שחזור מגיבוי...״ "
            "ובאחד הקבצים שבתיקיית backups"
        )


def open_workspace(folder: str) -> Workspace:
    """Check the folder, then open its existing database. Never creates or replaces the workspace database.

    A database of an older version is copied and then upgraded in place; `upgrade_copy` of the result names the copy.
    """
    check_workspace(folder)
    try:
        conn = db.connect(Path(folder) / DB_NAME)
    except sqlite3.Error as e:
        raise UserError(_CANNOT_OPEN) from e
    ws = Workspace(folder, conn)
    try:
        _upgrade(ws)
    except BaseException:
        conn.close()
        raise
    return ws


def _upgrade(ws: Workspace) -> None:
    """Bring an older database up to date. Its copy is made under the write lock, before anything changes."""

    def make_copy(version: int) -> None:
        # Short, because every file in backups\ must fit the 260 characters of a Windows path (MAX_FOLDER_PATH).
        # Not a numbered backup of the rotation: it is the way back to the old program, nothing deletes it, and a
        # name that exists is never reused.
        stamp, n = f"{datetime.now():%Y%m%d-%H%M%S}", 1
        copy = ws.backup_dir / f"old-v{version}-{stamp}.db"
        while copy.exists():
            n += 1
            copy = ws.backup_dir / f"old-v{version}-{stamp}-{n}.db"
        source = db.connect(ws.db_path)  # a second connection: this one holds the lock and is in a transaction
        try:
            _copy_database(source, copy, ws.backup_dir)
        except UserError as e:
            raise UserError(f"{e}. סביבת העבודה לא נפתחה, כי לפני עדכון הגרסה נדרש גיבוי") from e
        finally:
            source.close()
        ws.upgrade_copy = copy
        with contextlib.suppress(UserError):
            ws.mark_workbook_stale()  # the workbook has no column for what the upgrade adds

    try:
        db.upgrade(ws.conn, make_copy)
    except sqlite3.Error as e:  # nothing was changed
        raise UserError(
            "לא ניתן לעדכן את סביבת העבודה לגרסה הנוכחית. ייתכן שהקובץ נעול על ידי תוכנה אחרת או מוגן מפני כתיבה"
        ) from e


# --------------------------------------------------------------------------------------------------
# Backups
# --------------------------------------------------------------------------------------------------


def list_backups(ws: Workspace) -> list[Path]:
    """Our backup files, newest first. Other files in the folder are ignored."""
    try:
        names = [p for p in ws.backup_dir.iterdir() if _BACKUP_NAME.match(p.name)]
    except OSError:  # no backup folder yet, or it cannot be read
        return []
    return sorted(names, key=lambda p: p.name, reverse=True)


def _copy_database(source: sqlite3.Connection, target: Path, folder: Path) -> None:
    """Copy the database of `source` into `target` (SQLite backup API, through `<target>.partial`, then renamed)."""
    partial = target.with_name(target.name + ".partial")
    try:
        folder.mkdir(exist_ok=True)
        copy_conn = sqlite3.connect(partial)
        try:
            source.backup(copy_conn)
        finally:
            copy_conn.close()
        os.replace(partial, target)
    except (OSError, sqlite3.Error) as e:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
        raise UserError("לא ניתן ליצור גיבוי של מסד הנתונים. ייתכן שאין מקום פנוי בדיסק") from e


def backup_now(ws: Workspace) -> Path:
    """Copy the database into backups/workspace-YYYYMMDD-HHMMSS.db and keep the newest 10."""
    if ws.conn.in_transaction:  # the backup API would wait for ever for an open write transaction
        raise UserError("לא ניתן ליצור גיבוי בזמן שמתבצעת שמירה של נתונים. נא לנסות שוב בעוד רגע")
    target = ws.backup_dir / f"workspace-{datetime.now():%Y%m%d-%H%M%S}.db"
    _copy_database(ws.conn, target, ws.backup_dir)
    older = [p for p in list_backups(ws) if p.name != target.name]  # the new backup is never deleted
    for old in older[KEEP_BACKUPS - 1 :]:
        with contextlib.suppress(OSError):
            old.unlink()
    return target


# --------------------------------------------------------------------------------------------------
# Restoring a backup into a NEW workspace folder. The backup file and the workspace it came from are never touched.
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BackupInfo:
    """What a backup file holds, as read by read_backup."""

    path: Path
    name: str  # the workspace name stored in it
    tasks: int  # all its tasks, archived ones too
    archived: int  # how many of them are archived
    version: int  # its schema version; below db.USER_VERSION it is upgraded when the restored workspace opens
    modified: datetime | None  # when the file was last written (None when the file system gives no usable date)
    formats: int = 0  # how many format files and folders the steps of its task types name (the files are not in it)


def _file_date(timestamp: float) -> datetime | None:
    try:
        return datetime.fromtimestamp(timestamp)
    except (OverflowError, OSError, ValueError):  # a date before 1970 or far in the future: the file itself is fine
        return None


def read_backup(path: Path | str) -> BackupInfo:
    """Look into a backup file, read-only, and say what it holds. Writes nothing and leaves no file beside it.

    Raises a Hebrew UserError for a file that is missing, unreadable, not a SQLite database, a database of another
    program, one made by a newer version of this program, or damaged (SQLite's quick_check). A file that fails
    for another reason (locked by another program, no permission) is not called damaged. Safe in a worker thread.
    """
    path = Path(path)
    try:
        if not path.is_file():
            raise UserError("הקובץ לא נמצא")
        stat = path.stat()
        header = db.read_header(path)
    except PermissionError as e:
        raise UserError("אין הרשאה לקרוא את הקובץ") from e
    except OSError as e:
        raise UserError("לא ניתן לקרוא את הקובץ. ייתכן שהכונן אינו זמין") from e
    if header is None:
        raise UserError("הקובץ אינו גיבוי תקין (אינו מסד נתונים של SQLite או שהוא פגום)")
    application_id, version = header
    if application_id != db.APPLICATION_ID or version < 1:
        raise UserError(f"הקובץ שייך לתוכנה אחרת ולא ל{APP_NAME}")
    if version > db.USER_VERSION:
        raise UserError("הגיבוי נוצר בגרסה חדשה יותר של התוכנה. יש להשתמש בגרסה עדכנית כדי לשחזר ממנו")
    try:
        if not db.is_intact(path, readonly=True):
            raise UserError("קובץ הגיבוי פגום ואי אפשר לשחזר ממנו. נסו גיבוי אחר מתיקיית backups")
        conn = db.connect_readonly(path)
        try:
            row = conn.execute("SELECT value FROM setting WHERE key = 'workspace_name'").fetchone()
            tasks, archived = conn.execute("SELECT COUNT(*), COUNT(archived_at) FROM task").fetchone()
            pages = conn.execute("PRAGMA page_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
            formats = conn.execute("SELECT COUNT(*) FROM type_step_format").fetchone()[0] if version >= 6 else 0
        finally:
            conn.close()
    except sqlite3.OperationalError as e:
        if "no such" in str(e):  # a database of ours by its header, with tables or columns missing
            raise UserError("הקובץ אינו גיבוי תקין של התוכנה (חסרים בו נתונים)") from e
        raise UserError("לא ניתן לקרוא את קובץ הגיבוי. ייתכן שהוא נעול על ידי תוכנה אחרת או שהכונן אינו זמין") from e
    except sqlite3.Error as e:  # not evidence of damage: the file may be locked, or the drive gone
        raise UserError("לא ניתן לקרוא את קובץ הגיבוי. ייתכן שהוא נעול על ידי תוכנה אחרת או שהכונן אינו זמין") from e
    if pages != stat.st_size:  # a copy cut off inside its last page passes quick_check but holds damaged data
        raise UserError("קובץ הגיבוי קטוע (העתקה שלא הסתיימה?) ואי אפשר לשחזר ממנו. נסו גיבוי אחר מתיקיית backups")
    return BackupInfo(
        path, row["value"] if row else "", tasks, archived, version, _file_date(stat.st_mtime), formats
    )


def restore_backup(backup: Path | str, checked: tuple[str, Path, bool]) -> None:
    """Put a COPY of `backup` into the new workspace folder `checked` (the result of check_new_workspace) as
    workspace.db, named after the folder, and make its backups folder. Open the result with open_restored.

    The backup is read through a read-only connection (SQLite's backup API), so it is not changed in any way. The
    copy is built in `workspace.db.creating`, checked like read_backup checks a file and compared with the backup
    (version, tasks, archived tasks), and only then renamed into place; the rename fails rather than replace a
    file. If anything fails, what this call made is removed again and nothing else: the half-built copy, a
    backups folder it made, and the folder if it was new. Safe in a worker thread.
    """
    name, folder, existed = checked
    info = read_backup(backup)  # what the user was shown may be old: look again before anything is made
    building = folder / (DB_NAME + ".creating")
    made_backups = not (folder / BACKUP_DIR).exists()
    try:
        folder.mkdir(exist_ok=True)
        (folder / BACKUP_DIR).mkdir(exist_ok=True)
        source = db.connect_readonly(backup)
        try:
            copy_conn = sqlite3.connect(building)
            try:
                source.backup(copy_conn)
                if name != info.name:  # the new workspace is called what the user chose
                    copy_conn.execute(
                        "INSERT INTO setting (key, value) VALUES ('workspace_name', ?) "
                        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                        (name,),
                    )
                    copy_conn.commit()
            finally:
                copy_conn.close()
        finally:
            source.close()
        copied = read_backup(building)
        if (copied.version, copied.tasks, copied.archived) != (info.version, info.tasks, info.archived):
            raise UserError("העותק שנוצר אינו זהה לגיבוי, ולכן לא נוצרה סביבת עבודה. נסו שוב או בחרו גיבוי אחר")
        os.rename(building, folder / DB_NAME)
    except (OSError, sqlite3.Error) as e:
        _undo_restore(folder, existed, made_backups)
        raise UserError("לא ניתן ליצור את סביבת העבודה במיקום שנבחר. ייתכן שאין הרשאה או מקום פנוי") from e
    except BaseException:
        _undo_restore(folder, existed, made_backups)
        raise


def _undo_restore(folder: Path, existed: bool, made_backups: bool) -> None:
    """Remove what a failed restore_backup made, and only that: a file or folder that is not ours stays."""
    with contextlib.suppress(OSError):
        (folder / (DB_NAME + ".creating")).unlink(missing_ok=True)
    for made, path in ((made_backups, folder / BACKUP_DIR), (not existed, folder)):
        if made:
            with contextlib.suppress(OSError):
                path.rmdir()  # only when empty


def open_restored(checked: tuple[str, Path, bool]) -> Workspace:
    """Open the workspace that restore_backup made in `checked` (like open_workspace: an older database is copied
    and upgraded first). If that fails, what the restore made is removed again. GUI thread."""
    try:
        return open_workspace(str(checked[1]))
    except BaseException:
        _undo_creation(checked[1], checked[2])
        raise


# --------------------------------------------------------------------------------------------------
# App-level settings in %LOCALAPPDATA%\Manager-ist\app_settings.json: the recent workspaces (inert strings) and
# the colour theme
# --------------------------------------------------------------------------------------------------


def app_data_dir() -> Path:
    """Folder for application-level data (not part of any workspace). Tests redirect it with LOCALAPPDATA."""
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Manager-ist"


def _app_settings_path() -> Path:
    return app_data_dir() / "app_settings.json"


def _same_path(a: str, b: str) -> bool:
    """Lexical comparison only: normalises the text, never asks the filesystem."""
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def load_recents() -> list[dict]:
    """Remembered workspaces, newest first: [{"name", "path", "last_opened"}]. Pure text, nothing is checked."""
    stored = (_read_json_object(_app_settings_path()) or {}).get("recents")
    if not isinstance(stored, list):
        return []
    recents = [
        {"name": r["name"], "path": r["path"], "last_opened": str(r.get("last_opened", ""))}
        for r in stored
        if isinstance(r, dict) and isinstance(r.get("name"), str) and isinstance(r.get("path"), str)
    ]
    return recents[:MAX_RECENTS]


def _store_setting(key: str, value) -> None:
    """Remembering a setting is a convenience: if the file cannot be written, carry on without it."""
    path = _app_settings_path()
    settings = _read_json_object(path) or {}
    settings[key] = value
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(path, settings)


def _store_recents(recents: list[dict]) -> None:
    _store_setting("recents", recents[:MAX_RECENTS])


def add_recent(name: str, path: str) -> None:
    """Put a workspace at the top of the recent list (at most 10; the same path is never listed twice)."""
    entry = {"name": name, "path": path, "last_opened": datetime.now().replace(microsecond=0).isoformat()}
    _store_recents([entry, *(r for r in load_recents() if not _same_path(r["path"], path))])


def remove_recent(path: str) -> None:
    _store_recents([r for r in load_recents() if not _same_path(r["path"], path)])


def clear_recents() -> None:
    _store_recents([])


def load_theme() -> str:
    """The remembered colour theme, 'light' or 'dark' (light when nothing valid is stored)."""
    stored = (_read_json_object(_app_settings_path()) or {}).get("theme")
    return stored if stored in ("light", "dark") else "light"


def save_theme(name: str) -> None:
    _store_setting("theme", name)


# --------------------------------------------------------------------------------------------------
# Path warnings and safe dialog start folders (lexical: the folder itself is never accessed)
# --------------------------------------------------------------------------------------------------


def _drive_type(root: str) -> int:
    """Windows drive type of a root such as 'C:\\'. Asks Windows about the drive letter, not the folder."""
    if sys.platform != "win32":
        return DRIVE_FIXED
    return int(ctypes.windll.kernel32.GetDriveTypeW(root))


def path_warnings(path: str) -> list[str]:
    """Hebrew warnings for a path that is a poor home for a live database (empty list = no concern).

    Looks at the text of the path (plus the type of its drive letter): a network share, a mapped network drive,
    or a folder synchronised to the cloud (OneDrive, Dropbox, Google Drive, iCloud).
    """
    p = PureWindowsPath(path)
    warnings = []
    if p.drive.startswith("\\\\"):
        warnings.append(
            "הנתיב נמצא בשיתוף רשת. מסד נתונים בכונן רשת עלול להיפגם ולהיות איטי. מומלץ לעבוד בכונן מקומי"
        )
    elif len(p.drive) == 2 and p.drive[1] == ":" and _drive_type(p.drive + "\\") == DRIVE_REMOTE:
        warnings.append(
            "הנתיב נמצא בכונן רשת. מסד נתונים בכונן רשת עלול להיפגם ולהיות איטי. מומלץ לעבוד בכונן מקומי"
        )
    folders = p.parts[1:] if p.anchor else p.parts  # the anchor is the drive or share, not a folder name
    if any(part.lower().startswith(_SYNC_FOLDER_PREFIXES) for part in folders):
        warnings.append(
            "התיקייה נמצאת בתוך תיקיית סנכרון בענן (כמו OneDrive או Dropbox). "
            "סנכרון בזמן העבודה עלול לפגוע במסד הנתונים. מומלץ לעבוד בתיקייה מקומית רגילה"
        )
    return warnings


def safe_start_dir(preferred: str | None) -> str:
    """A folder to open file dialogs in: `preferred` when it is on a local fixed drive, otherwise the user profile.

    Decided from the text and the drive letter only, so a dead network drive can never freeze a dialog.
    """
    if preferred:
        p = PureWindowsPath(preferred)
        if p.is_absolute() and len(p.drive) == 2 and _drive_type(p.drive + "\\") == DRIVE_FIXED:
            return preferred
    return str(Path.home())
