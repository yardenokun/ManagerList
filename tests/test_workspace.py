"""Tests of manager_ist/workspace.py: creating/opening, checks, preferences, backups, recents, path warnings."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import threading
from datetime import date, datetime
from pathlib import Path

import pytest

from manager_ist import db, logic
from manager_ist import workspace as wsmod
from manager_ist.repo import UserError
from manager_ist.workspace import (
    add_recent,
    backup_now,
    check_workspace,
    clear_recents,
    create_workspace,
    list_backups,
    load_recents,
    open_workspace,
    path_warnings,
    remove_recent,
    safe_start_dir,
)

HEBREW = re.compile("[\u0590-\u05ff]")
TRICKY = "תיקייה עם רווחים # % & ; = + ו-Latin"
UNC, MISSING_DRIVE = "\\\\192.0.2.1\\share\\ws", "Z:\\missing\\ws"


def tree(root: Path):
    """Everything below root: relative path, size and modification time."""
    return sorted((str(p.relative_to(root)), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*"))


def raising(error: Exception):
    """A function that raises `error` whatever it is called with (for monkeypatching)."""

    def fail(*args, **kwargs):
        raise error

    return fail


def hebrew_message(error: pytest.ExceptionInfo) -> str:
    text = str(error.value)
    assert HEBREW.search(text), f"message is not Hebrew: {text!r}"
    return text


# ------------------------------------------------------------------------------------------ creating


def test_create_workspace_makes_the_folder_structure(tmp_path):
    ws = create_workspace(str(tmp_path), "המעבדה שלי")
    try:
        assert ws.folder == tmp_path / "המעבדה שלי"
        assert ws.db_path == ws.folder / "workspace.db"
        assert ws.workbook_path == ws.folder / "מנהל-יסט.xlsx"
        assert ws.backup_dir == ws.folder / "backups"
        assert sorted(p.name for p in ws.folder.iterdir()) == ["backups", "workspace.db", "workspace.json"]
        assert ws.name == "המעבדה שלי"
        assert ws.repo.get_setting("workspace_name") == "המעבדה שלי"  # also stored in the database
        assert json.loads((ws.folder / "workspace.json").read_text(encoding="utf-8")) == wsmod.DEFAULT_PREFS
        assert ws.prefs == wsmod.DEFAULT_PREFS
        assert not ws.workbook_path.exists()  # the workbook is made by the first explicit refresh
        assert ws.repo.list_items("project") == [] and ws.repo.all_tasks(date.today()) == []
    finally:
        ws.close()


def test_create_trims_the_name(tmp_path):
    ws = create_workspace(str(tmp_path), "   סביבה   ")
    try:
        assert ws.folder.name == "סביבה"
        assert ws.name == "סביבה"
    finally:
        ws.close()


def test_creating_or_opening_does_not_touch_recents(tmp_path):
    ws = create_workspace(str(tmp_path), "x")
    ws.close()
    open_workspace(str(ws.folder)).close()
    assert load_recents() == []  # the launcher adds recents explicitly, after the user's action succeeded


def test_create_and_reopen_with_spaces_hebrew_and_url_special_characters(tmp_path):
    parent = tmp_path / "הורה # % & ; = + ח"
    parent.mkdir()
    ws = create_workspace(str(parent), TRICKY)
    ws.repo.add_item("project", "פרויקט")
    ws.close()
    reopened = open_workspace(str(parent / TRICKY))
    try:
        assert [p["name"] for p in reopened.repo.list_items("project")] == ["פרויקט"]
        assert reopened.name == TRICKY
    finally:
        reopened.close()


@pytest.mark.parametrize("char", list('<>:"/\\|?*') + ["\x01", "\n", "\t", "\x1f"])
def test_create_refuses_windows_invalid_characters(tmp_path, char):
    with pytest.raises(UserError) as error:
        create_workspace(str(tmp_path), f"ab{char}cd")
    hebrew_message(error)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["", "   ", "\u00a0", "name.", "name..", "CON", "con", "NUL", "Aux", "PRN",
                                  "COM1", "com9", "LPT1", "lpt9", "CON.txt", "nul.db", "con .x", "  PRN  "])  # fmt: skip
def test_create_refuses_empty_trailing_dot_and_reserved_names(tmp_path, name):
    with pytest.raises(UserError) as error:
        create_workspace(str(tmp_path), name)
    hebrew_message(error)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["CONSOLE", "COM10", "NULL", "COM", "מעבדה.2026", "a b", "a-b_c", ".hidden"])
def test_create_accepts_names_that_only_look_reserved(tmp_path, name):
    create_workspace(str(tmp_path), name).close()
    assert (tmp_path / name / "workspace.db").is_file()


def test_create_refuses_a_missing_parent_folder_and_does_not_create_it(tmp_path):
    with pytest.raises(UserError) as error:
        create_workspace(str(tmp_path / "no" / "such"), "x")
    hebrew_message(error)
    assert list(tmp_path.iterdir()) == []


def test_create_refuses_a_parent_that_is_a_file(tmp_path):
    (tmp_path / "file").write_text("x", encoding="utf-8")
    with pytest.raises(UserError):
        create_workspace(str(tmp_path / "file"), "x")


def test_create_refuses_an_existing_non_empty_folder_and_leaves_it_untouched(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "my notes.txt").write_text("keep me", encoding="utf-8")
    before = tree(tmp_path)
    with pytest.raises(UserError) as error:
        create_workspace(str(tmp_path), "ws")
    hebrew_message(error)
    assert tree(tmp_path) == before


def test_create_refuses_an_existing_file_with_that_name(tmp_path):
    (tmp_path / "ws").write_text("a file", encoding="utf-8")
    with pytest.raises(UserError):
        create_workspace(str(tmp_path), "ws")
    assert (tmp_path / "ws").read_text(encoding="utf-8") == "a file"


def test_create_accepts_an_existing_empty_folder(tmp_path):
    (tmp_path / "ws").mkdir()
    create_workspace(str(tmp_path), "ws").close()
    assert (tmp_path / "ws" / "workspace.db").is_file()


def test_create_refuses_a_path_that_would_be_too_long(tmp_path):
    with pytest.raises(UserError) as error:
        create_workspace(str(tmp_path), "א" * 250)
    assert "ארוך" in hebrew_message(error)
    assert list(tmp_path.iterdir()) == []


def test_failed_creation_removes_the_folder_it_made(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "create_database", raising(OSError("disk full")))
    with pytest.raises(UserError) as error:
        create_workspace(str(tmp_path), "ws")
    hebrew_message(error)
    assert list(tmp_path.iterdir()) == []


def test_failed_creation_keeps_an_existing_empty_folder(tmp_path, monkeypatch):
    (tmp_path / "ws").mkdir()
    monkeypatch.setattr(db, "create_database", raising(sqlite3.OperationalError("x")))
    with pytest.raises(UserError):
        create_workspace(str(tmp_path), "ws")
    assert (tmp_path / "ws").is_dir()
    assert list((tmp_path / "ws").iterdir()) == []


def test_failed_creation_after_the_database_exists_leaves_an_existing_folder_empty_and_retryable(
    tmp_path, monkeypatch
):
    (tmp_path / "ws").mkdir()
    monkeypatch.setattr(db, "connect", raising(sqlite3.OperationalError("boom")))
    with pytest.raises(UserError):
        create_workspace(str(tmp_path), "ws")
    monkeypatch.undo()
    assert list((tmp_path / "ws").iterdir()) == []
    create_workspace(str(tmp_path), "ws").close()


@pytest.mark.parametrize("text", ["", "   ", ".", "relative\\folder", "C:folder", "\\folder"])
def test_blank_and_relative_paths_never_mean_the_current_directory(tmp_path, monkeypatch, text):
    workspace = create_workspace(str(tmp_path), "here")
    workspace.close()
    monkeypatch.chdir(workspace.folder)  # the current directory holds a good workspace.db
    with pytest.raises(UserError) as error:
        check_workspace(text)
    hebrew_message(error)
    with pytest.raises(UserError) as error:
        create_workspace(text, "x")
    hebrew_message(error)
    assert sorted(p.name for p in workspace.folder.iterdir()) == ["backups", "workspace.db", "workspace.json"]


# ------------------------------------------------------------------------------------------ checking


def make_workspace_folder(tmp_path, name="ws") -> Path:
    ws = create_workspace(str(tmp_path), name)
    ws.close()
    return ws.folder


def refuse(folder, fragment: str) -> str:
    """check_workspace must raise a Hebrew UserError containing `fragment` and must create or change nothing."""
    parent = Path(folder).parent
    before = tree(parent)
    with pytest.raises(UserError) as error:
        check_workspace(str(folder))
    message = hebrew_message(error)
    assert fragment in message
    assert tree(parent) == before, "check_workspace must never create or modify anything"
    return message


def test_check_accepts_a_good_workspace_and_changes_nothing(tmp_path):
    folder = make_workspace_folder(tmp_path)
    before = tree(tmp_path)
    check_workspace(str(folder))
    assert tree(tmp_path) == before


def test_check_works_in_a_worker_thread_and_while_the_workspace_is_open(ws):
    errors = []

    def run():
        try:
            check_workspace(str(ws.folder))
        except Exception as e:
            errors.append(e)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(20)
    assert errors == []


def test_check_refuses_a_missing_folder_and_does_not_create_it(tmp_path):
    refuse(tmp_path / "missing", "לא נמצאה")
    refuse(tmp_path / "missing" / "deeper", "לא נמצאה")


def test_check_refuses_a_path_that_is_a_file(tmp_path):
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    refuse(tmp_path / "f.txt", "לא נמצאה")


def test_check_refuses_a_folder_without_a_database(tmp_path):
    (tmp_path / "empty").mkdir()
    refuse(tmp_path / "empty", "אינה סביבת עבודה")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "report.docx").write_bytes(b"x")
    refuse(tmp_path / "docs", "אינה סביבת עבודה")


def test_check_refuses_when_workspace_db_is_a_folder(tmp_path):
    (tmp_path / "ws" / "workspace.db").mkdir(parents=True)
    refuse(tmp_path / "ws", "אינה סביבת עבודה")


@pytest.mark.parametrize(
    "content",
    [b"", b"plain text, not a database", b"PK\x03\x04" + b"\x00" * 200, b"SQLite format 3\x00 short"],
)
def test_check_refuses_a_file_that_is_not_sqlite(tmp_path, content):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "workspace.db").write_bytes(content)
    refuse(tmp_path / "ws", "SQLite")


def test_check_refuses_a_foreign_sqlite_database(tmp_path):
    (tmp_path / "ws").mkdir()
    other = sqlite3.connect(tmp_path / "ws" / "workspace.db")
    other.execute("CREATE TABLE notes (a)")
    other.commit()
    other.close()
    refuse(tmp_path / "ws", "תוכנה אחרת")
    # an unrelated application id is refused the same way
    other = sqlite3.connect(tmp_path / "ws" / "workspace.db")
    other.execute("PRAGMA application_id = 424242")
    other.execute("PRAGMA user_version = 1")
    other.commit()
    other.close()
    refuse(tmp_path / "ws", "תוכנה אחרת")


def test_check_refuses_a_database_of_a_newer_version(tmp_path):
    folder = make_workspace_folder(tmp_path)
    newer = sqlite3.connect(folder / "workspace.db")
    newer.execute(f"PRAGMA user_version = {db.USER_VERSION + 1}")
    newer.commit()
    newer.close()
    refuse(folder, "גרסה חדשה יותר")


def test_check_refuses_our_application_id_without_a_schema_version(tmp_path):
    folder = make_workspace_folder(tmp_path)
    broken = sqlite3.connect(folder / "workspace.db")
    broken.execute("PRAGMA user_version = 0")
    broken.commit()
    broken.close()
    refuse(folder, "תוכנה אחרת")


def test_check_refuses_a_corrupt_database(tmp_path):
    folder = make_workspace_folder(tmp_path)
    data = bytearray((folder / "workspace.db").read_bytes())
    data[4096:12288] = b"\xab" * 8192
    (folder / "workspace.db").write_bytes(bytes(data))
    refuse(folder, "פגום")


def test_check_refuses_a_truncated_database(tmp_path):
    folder = make_workspace_folder(tmp_path)
    data = (folder / "workspace.db").read_bytes()
    (folder / "workspace.db").write_bytes(data[: len(data) // 2])
    refuse(folder, "פגום")


def test_every_refusal_has_its_own_message(tmp_path):
    messages = set()
    (tmp_path / "empty").mkdir()
    messages.add(refuse(tmp_path / "missing", "לא נמצאה"))
    messages.add(refuse(tmp_path / "empty", "אינה סביבת עבודה"))
    (tmp_path / "text").mkdir()
    (tmp_path / "text" / "workspace.db").write_bytes(b"x" * 200)
    messages.add(refuse(tmp_path / "text", "SQLite"))
    (tmp_path / "foreign").mkdir()
    foreign = sqlite3.connect(tmp_path / "foreign" / "workspace.db")
    foreign.execute("CREATE TABLE t (a)")
    foreign.commit()
    foreign.close()
    messages.add(refuse(tmp_path / "foreign", "תוכנה אחרת"))
    assert len(messages) == 4


def test_a_database_that_cannot_be_read_right_now_is_not_called_damaged(tmp_path, monkeypatch):
    folder = make_workspace_folder(tmp_path)
    monkeypatch.setattr(db, "is_intact", raising(sqlite3.OperationalError("database is locked")))
    with pytest.raises(UserError) as error:
        check_workspace(str(folder))
    message = hebrew_message(error)
    assert "נעול" in message and "פגום" not in message and "גיבוי" not in message


def test_check_reports_permission_and_io_problems_in_hebrew(tmp_path, monkeypatch):
    folder = make_workspace_folder(tmp_path)
    with monkeypatch.context() as m:
        m.setattr(db, "read_header", raising(PermissionError("denied")))
        with pytest.raises(UserError) as error:
            check_workspace(str(folder))
        assert "הרשאה" in hebrew_message(error)
    with monkeypatch.context() as m:
        m.setattr(db, "read_header", raising(OSError("The network path was not found")))
        with pytest.raises(UserError) as error:
            check_workspace(str(folder))
        hebrew_message(error)
    with monkeypatch.context() as m:
        m.setattr(Path, "is_dir", raising(PermissionError("denied")))
        with pytest.raises(UserError) as error:
            check_workspace(str(folder))
        assert "הרשאה" in hebrew_message(error)


# ------------------------------------------------------------------------------------------ opening


def test_open_workspace_round_trip(tmp_path):
    ws = create_workspace(str(tmp_path), "ws")
    ws.repo.add_item("project", "פרויקט ראשון")
    ws.close()
    reopened = open_workspace(str(ws.folder))
    try:
        assert [p["name"] for p in reopened.repo.list_items("project")] == ["פרויקט ראשון"]
        assert reopened.name == "ws"
        assert reopened.repo.dirty is False
    finally:
        reopened.close()


def test_open_never_creates_or_replaces_a_database(tmp_path):
    (tmp_path / "empty").mkdir()
    before = tree(tmp_path)
    with pytest.raises(UserError):
        open_workspace(str(tmp_path / "empty"))
    with pytest.raises(UserError):
        open_workspace(str(tmp_path / "gone"))
    assert tree(tmp_path) == before


def test_open_refuses_what_check_refuses(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "workspace.db").write_bytes(b"not sqlite" * 30)
    with pytest.raises(UserError):
        open_workspace(str(tmp_path / "ws"))
    assert (tmp_path / "ws" / "workspace.db").read_bytes() == b"not sqlite" * 30  # not replaced


def test_open_reports_a_locked_database_in_hebrew(tmp_path, monkeypatch):
    folder = make_workspace_folder(tmp_path)
    monkeypatch.setattr(db, "connect", raising(sqlite3.OperationalError("database is locked")))
    with pytest.raises(UserError) as error:
        open_workspace(str(folder))
    hebrew_message(error)


def test_open_is_safe_for_a_second_open_of_the_same_workspace(ws):
    second = open_workspace(str(ws.folder))
    try:
        assert second.name == ws.name
    finally:
        second.close()


# ------------------------------------------------------------------------------------------ opening an older version


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def old_copies(folder: Path) -> list[Path]:
    return sorted((folder / "backups").glob("old-v*.db"))


def test_check_accepts_a_workspace_of_an_older_version_and_changes_nothing(version_1_folder):
    before = tree(version_1_folder)
    check_workspace(str(version_1_folder))
    assert tree(version_1_folder) == before


def test_opening_an_older_workspace_copies_it_first_and_then_upgrades_it(version_1_folder):
    prefs = {"task_columns": [], "group_by": "status", "workbook": {"signature": "s", "refreshed_at": "x", "stale": False}}
    (version_1_folder / "workspace.json").write_text(json.dumps(prefs), encoding="utf-8")
    ws = open_workspace(str(version_1_folder))
    try:
        (copy,) = old_copies(version_1_folder)  # the way back: still version 1, without the column
        assert ws.upgrade_copy == copy and re.fullmatch(r"old-v1-\d{8}-\d{6}\.db", copy.name)
        assert list_backups(ws) == []  # it is not one of the numbered backups, which rotate
        assert ws.conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
        old = sqlite3.connect(copy)
        try:
            assert old.execute("PRAGMA user_version").fetchone()[0] == 1
            assert "enterer_id" not in [r[1] for r in old.execute("PRAGMA table_info(task)")]
            assert old.execute("SELECT title FROM task").fetchall() == [("משימה מהגרסה הישנה",)]
        finally:
            old.close()
        (row,) = ws.repo.all_tasks(date(2026, 12, 10))  # the task is there and the new field works
        assert (row.title, row.issuer_name, row.enterer_id, row.enterer_name) == ("משימה מהגרסה הישנה", "דנה ישנה", None, "")
        person = ws.repo.add_person("מזינה")
        ws.repo.save_task({**ws.repo.get_task(row.id), "enterer_id": person}, [], [])
        assert ws.repo.all_tasks(date(2026, 12, 10))[0].enterer_name == "מזינה"
        saved = json.loads((version_1_folder / "workspace.json").read_text(encoding="utf-8"))
        assert saved["workbook"]["stale"] is True  # the Excel workbook has no column for it yet
    finally:
        ws.close()
    again = open_workspace(str(version_1_folder))  # now a current workspace: no upgrade, no second copy
    try:
        assert again.upgrade_copy is None and old_copies(version_1_folder) == [copy]
        assert len(list_backups(again)) == 1  # the ordinary backup of the closed session
    finally:
        again.close()


def test_opening_a_current_workspace_makes_no_copy_and_leaves_the_workbook_state(ws):
    ws.prefs["workbook"].update({"signature": "s", "refreshed_at": "x", "stale": False})
    ws.save_prefs()
    again = open_workspace(str(ws.folder))
    try:
        assert again.upgrade_copy is None and list(again.backup_dir.iterdir()) == []
        assert again.prefs["workbook"]["stale"] is False
    finally:
        again.close()


def test_an_older_workspace_with_the_leftovers_of_earlier_builds_upgrades_too(make_version_1, tmp_path):
    folder = make_version_1(tmp_path, legacy=True)
    ws = open_workspace(str(folder))
    try:
        assert ws.upgrade_copy is not None
        assert ws.conn.execute("SELECT name FROM branch").fetchall()[0][0] == "ענף ישן"  # untouched, still there
        assert [t.title for t in ws.repo.all_tasks(date(2026, 12, 10))] == ["משימה מהגרסה הישנה"]
    finally:
        ws.close()


def test_the_copy_name_is_never_reused_so_the_first_copy_survives(version_1_folder, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 9, 30, 0)

    monkeypatch.setattr(wsmod, "datetime", Frozen)
    taken = version_1_folder / "backups" / "old-v1-20261211-093000.db"
    taken.write_bytes(b"the copy of an earlier upgrade")  # the same second, the same name
    ws = open_workspace(str(version_1_folder))
    try:
        assert ws.upgrade_copy.name == "old-v1-20261211-093000-2.db"
        assert taken.read_bytes() == b"the copy of an earlier upgrade"
    finally:
        ws.close()


def test_the_copy_fits_the_longest_folder_the_program_accepts(make_version_1, tmp_path):
    name = "ישנה"
    parent = tmp_path / ("p" * (wsmod.MAX_FOLDER_PATH - len(str(tmp_path)) - 1 - 1 - len(name)))
    parent.mkdir()
    folder = make_version_1(parent, name)
    assert len(str(folder)) == wsmod.MAX_FOLDER_PATH
    ws = open_workspace(str(folder))  # a short copy name keeps every file below 260 characters
    try:
        assert ws.upgrade_copy is not None
        backup_now(ws)  # and the ordinary backup of the same folder still works, as before
    finally:
        ws.close()


def test_without_a_copy_an_older_workspace_is_not_upgraded_and_says_why(version_1_folder, monkeypatch):
    before = file_hash(version_1_folder / "workspace.db")
    monkeypatch.setattr(wsmod, "_copy_database", raising(UserError("לא ניתן ליצור גיבוי")))
    with pytest.raises(UserError) as error:
        open_workspace(str(version_1_folder))
    assert "לא נפתחה" in hebrew_message(error) and "גיבוי" in str(error.value)
    assert file_hash(version_1_folder / "workspace.db") == before  # untouched
    assert old_copies(version_1_folder) == []
    (version_1_folder / "workspace.db").unlink()  # and the connection was closed again (Windows: no lock)


def test_a_failed_upgrade_leaves_the_workspace_as_it_was_and_says_so_in_hebrew(version_1_folder, monkeypatch):
    before = file_hash(version_1_folder / "workspace.db")

    def fails(conn, before_upgrade):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "upgrade", fails)
    with pytest.raises(UserError) as error:
        open_workspace(str(version_1_folder))
    assert "לא ניתן לעדכן" in hebrew_message(error)
    assert file_hash(version_1_folder / "workspace.db") == before
    (version_1_folder / "workspace.db").unlink()  # the connection was closed again


def test_a_write_protected_older_workspace_is_refused_without_leaving_a_copy(version_1_folder):
    path = version_1_folder / "workspace.db"
    before = file_hash(path)
    os.chmod(path, stat.S_IREAD)
    try:
        for _ in range(2):  # every attempt, not only the first: nothing piles up in backups\
            with pytest.raises(UserError) as error:
                open_workspace(str(version_1_folder))
            assert "מוגן מפני כתיבה" in hebrew_message(error)
        assert old_copies(version_1_folder) == [] and file_hash(path) == before
    finally:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)


def test_a_locked_older_workspace_is_refused_without_leaving_a_copy(version_1_folder, monkeypatch):
    holder = sqlite3.connect(version_1_folder / "workspace.db")
    holder.execute("BEGIN IMMEDIATE")  # another program is writing
    real_open = db._open

    def impatient(path, mode):  # the real wait is five seconds
        conn = real_open(path, mode)
        conn.execute("PRAGMA busy_timeout = 0")
        return conn

    monkeypatch.setattr(db, "_open", impatient)
    try:
        with pytest.raises(UserError) as error:
            open_workspace(str(version_1_folder))
        hebrew_message(error)
        assert old_copies(version_1_folder) == []
    finally:
        holder.rollback()
        holder.close()


# ------------------------------------------------------------------------------------------ preferences


def test_prefs_are_saved_atomically_and_reloaded(ws):
    ws.prefs["task_columns"] = ["title", "due"]
    ws.prefs["group_by"] = "responsible"  # not the default, so a reload that ignored the file would show
    ws.save_prefs()
    assert not list(ws.folder.glob("*.partial"))
    ws.close()
    reopened = open_workspace(str(ws.folder))
    try:
        assert reopened.prefs["task_columns"] == ["title", "due"]
        assert reopened.prefs["group_by"] == "responsible"
    finally:
        reopened.close()


@pytest.mark.parametrize("damage", ["missing", "garbage", "empty", "list", "binary"])
def test_prefs_file_is_recreated_with_defaults_when_missing_or_corrupt(tmp_path, damage):
    folder = make_workspace_folder(tmp_path)
    prefs_file = folder / "workspace.json"
    if damage == "missing":
        prefs_file.unlink()
    else:
        prefs_file.write_bytes(
            {"garbage": b"{not json", "empty": b"", "list": b"[1, 2]", "binary": b"\xff\xfe\x00\x01"}[damage]
        )
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs == wsmod.DEFAULT_PREFS
        assert json.loads(prefs_file.read_text(encoding="utf-8")) == wsmod.DEFAULT_PREFS  # written again
    finally:
        ws.close()


def test_prefs_fill_in_missing_keys_and_ignore_values_of_the_wrong_type(tmp_path):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(
        json.dumps(
            {"task_columns": "not a list", "group_by": "project", "workbook": {"stale": False}, "extra": 1}
        ),
        encoding="utf-8",
    )
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs["task_columns"] == []
        assert ws.prefs["group_by"] == "project"
        assert ws.prefs["workbook"] == {"signature": "", "refreshed_at": "", "stale": False}
    finally:
        ws.close()


def test_the_window_of_today_is_on_for_everybody_by_default():
    assert wsmod.DEFAULT_PREFS["today_enabled"] is True
    assert wsmod.DEFAULT_PREFS["today_last_shown"] == ""
    assert wsmod.DEFAULT_PREFS["me_id"] is None


def test_the_preferences_of_the_window_of_today_are_kept_when_they_are_valid(tmp_path):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(
        json.dumps({"today_enabled": False, "today_last_shown": "2026-06-15", "me_id": 7}), encoding="utf-8"
    )
    ws = open_workspace(str(folder))
    try:
        assert (ws.prefs["today_enabled"], ws.prefs["today_last_shown"], ws.prefs["me_id"]) == (False, "2026-06-15", 7)
    finally:
        ws.close()


@pytest.mark.parametrize("wrong", [1, 0, None, "yes", [True], {"a": 1}, 1.5])
def test_a_switch_of_the_wrong_type_is_ignored(tmp_path, wrong):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(json.dumps({"today_enabled": wrong}), encoding="utf-8")
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs["today_enabled"] is True
    finally:
        ws.close()


@pytest.mark.parametrize("wrong", [20260615, None, True, ["2026-06-15"], {"day": 1}, 1.5])
def test_a_day_of_the_wrong_type_is_ignored(tmp_path, wrong):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(json.dumps({"today_last_shown": wrong}), encoding="utf-8")
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs["today_last_shown"] == ""
    finally:
        ws.close()


@pytest.mark.parametrize("wrong", ["7", None, True, False, 1.5, [7], {"id": 7}])
def test_a_person_of_the_wrong_type_is_ignored(tmp_path, wrong):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(json.dumps({"me_id": wrong}), encoding="utf-8")
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs["me_id"] is None
    finally:
        ws.close()


def test_the_dashboard_groups_by_status_by_default():
    assert wsmod.DEFAULT_PREFS["group_by"] == "status"
    assert "status" in logic.GROUPINGS


@pytest.mark.parametrize("old", ["department", "branch", "group", "no such grouping", ""])
def test_a_saved_grouping_that_no_longer_exists_falls_back_to_status(tmp_path, old):
    """Workspaces made before ענף, מחלקה and קבוצה were removed may still name them in workspace.json."""
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(
        json.dumps({"task_columns": ["title"], "group_by": old, "workbook": {"stale": False}}), encoding="utf-8"
    )
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs["group_by"] == "status"
        assert ws.prefs["task_columns"] == ["title"]  # the rest of the file is still honoured
        assert ws.prefs["workbook"]["stale"] is False
    finally:
        ws.close()


@pytest.mark.parametrize("wrong", [5, None, True, 1.5, ["status"], {"status": 1}])
def test_a_saved_grouping_of_the_wrong_type_is_ignored(tmp_path, wrong):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(json.dumps({"group_by": wrong}), encoding="utf-8")
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs["group_by"] == "status"
    finally:
        ws.close()


@pytest.mark.parametrize("grouping", list(logic.GROUPINGS))
def test_every_existing_grouping_is_kept_as_saved(tmp_path, grouping):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(json.dumps({"group_by": grouping}), encoding="utf-8")
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs["group_by"] == grouping
    finally:
        ws.close()


def test_unknown_stored_preference_keys_are_dropped_when_the_prefs_are_saved_again(tmp_path):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(
        json.dumps({"group_by": "department", "department_filter": 3, "branch_id": 1}), encoding="utf-8"
    )
    ws = open_workspace(str(folder))
    try:
        ws.save_prefs()
    finally:
        ws.close()
    assert json.loads((folder / "workspace.json").read_text(encoding="utf-8")) == wsmod.DEFAULT_PREFS


def test_nested_prefs_values_of_the_wrong_type_and_unknown_keys_are_ignored(tmp_path):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text(
        json.dumps(
            {
                "task_columns": ["title", ["x"], {"a": 1}, 5, None, "due"],
                "workbook": {"signature": 5, "refreshed_at": None, "stale": "no", "evil": 1},
            }
        ),
        encoding="utf-8",
    )
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs["task_columns"] == ["title", "due"]
        assert ws.prefs["workbook"] == wsmod.DEFAULT_PREFS["workbook"]
    finally:
        ws.close()


def test_absurdly_nested_json_counts_as_a_corrupt_file(tmp_path, app_data):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").write_text("[" * 100_000, encoding="utf-8")
    (wsmod.app_data_dir()).mkdir(parents=True)
    (wsmod.app_data_dir() / "app_settings.json").write_text("[" * 100_000, encoding="utf-8")
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs == wsmod.DEFAULT_PREFS
    finally:
        ws.close()
    assert load_recents() == []


def test_defaults_are_not_shared_between_workspaces(tmp_path):
    first = create_workspace(str(tmp_path), "a")
    first.prefs["task_columns"].append("title")
    first.prefs["workbook"]["stale"] = False
    second = create_workspace(str(tmp_path), "b")
    try:
        assert second.prefs == wsmod.DEFAULT_PREFS
        assert wsmod.DEFAULT_PREFS["task_columns"] == []
        assert wsmod.DEFAULT_PREFS["workbook"]["stale"] is True
    finally:
        first.close()
        second.close()


def test_mark_workbook_stale_persists_and_only_writes_when_needed(ws, monkeypatch):
    ws.prefs["workbook"] = {"signature": "abc", "refreshed_at": "2026-01-01T00:00:00", "stale": False}
    ws.save_prefs()
    ws.mark_workbook_stale()
    saved = json.loads((ws.folder / "workspace.json").read_text(encoding="utf-8"))
    assert saved["workbook"] == {"signature": "abc", "refreshed_at": "2026-01-01T00:00:00", "stale": True}
    writes = []
    monkeypatch.setattr(ws, "save_prefs", lambda: writes.append(1))
    ws.mark_workbook_stale()
    assert writes == []  # already stale: nothing to write


def test_save_prefs_failure_is_a_hebrew_user_error(ws):
    (ws.folder / "workspace.json").unlink()
    (ws.folder / "workspace.json").mkdir()  # a folder in the way: the final rename must fail
    with pytest.raises(UserError) as error:
        ws.save_prefs()
    hebrew_message(error)
    assert not list(ws.folder.glob("*.partial"))


def test_unwritable_prefs_do_not_prevent_opening(tmp_path, monkeypatch):
    folder = make_workspace_folder(tmp_path)
    (folder / "workspace.json").unlink()
    monkeypatch.setattr(wsmod, "_atomic_write_json", raising(PermissionError("read-only")))
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs == wsmod.DEFAULT_PREFS
    finally:
        ws.close()


# ------------------------------------------------------------------------------------------ backups


def test_backup_now_creates_a_complete_database_copy(ws, tmp_path):
    ws.repo.add_item("project", "פרויקט לגיבוי")
    path = backup_now(ws)
    assert path.parent == ws.backup_dir
    assert re.fullmatch(r"workspace-\d{8}-\d{6}\.db", path.name)
    assert not list(ws.backup_dir.glob("*.partial"))
    assert db.read_header(path) == (db.APPLICATION_ID, db.USER_VERSION)
    assert db.is_intact(path)
    copy = sqlite3.connect(path)
    assert [r[0] for r in copy.execute("SELECT name FROM project")] == ["פרויקט לגיבוי"]
    copy.close()
    restored = tmp_path / "restored"
    restored.mkdir()
    shutil.copy(path, restored / "workspace.db")
    check_workspace(str(restored))  # a backup is itself a valid workspace database


def test_backup_refuses_instead_of_hanging_while_a_write_is_open(ws):
    ws.conn.execute("INSERT INTO project (name, sort) VALUES ('x', 1)")  # a transaction nobody committed yet
    with pytest.raises(UserError) as error:
        backup_now(ws)
    hebrew_message(error)
    assert list_backups(ws) == []
    ws.conn.rollback()


def test_backups_keep_the_newest_ten_and_only_delete_our_files(ws):
    ours = [f"workspace-2020{m:02d}01-000000.db" for m in range(1, 13)]
    foreign = [
        "notes.txt",
        "workspace-old.db",
        "workspace-2020010-000000.db",
        "workspace-20200101-000000.db.partial",
        "x.db",
    ]
    for name in ours + foreign:
        (ws.backup_dir / name).write_bytes(b"x")
    newest = backup_now(ws)
    remaining = [p.name for p in list_backups(ws)]
    assert len(remaining) == 10
    assert remaining[0] == newest.name  # newest first
    assert remaining[1:] == sorted(ours, reverse=True)[:9]
    for name in foreign:
        assert (ws.backup_dir / name).read_bytes() == b"x"


def test_list_backups_is_newest_first_and_empty_without_a_folder(ws):
    assert list_backups(ws) == []
    for stamp in ("20240101-101010", "20260101-101010", "20250101-101010"):
        (ws.backup_dir / f"workspace-{stamp}.db").write_bytes(b"x")
    assert [p.name[10:18] for p in list_backups(ws)] == ["20260101", "20250101", "20240101"]
    shutil.rmtree(ws.backup_dir)
    assert list_backups(ws) == []
    ws.backup_dir.write_text("a file where the folder should be", encoding="utf-8")
    assert list_backups(ws) == []  # unreadable: nothing to list, no crash


def test_backup_recreates_a_missing_backup_folder(ws):
    shutil.rmtree(ws.backup_dir)
    assert backup_now(ws).is_file()


def test_backup_failure_is_a_hebrew_error_and_leaves_no_partial_file(ws):
    shutil.rmtree(ws.backup_dir)
    ws.backup_dir.write_text("a file where the folder should be", encoding="utf-8")
    with pytest.raises(UserError) as error:
        backup_now(ws)
    hebrew_message(error)


def test_failing_copy_removes_its_partial_file(ws, monkeypatch):
    class FailingConnection:
        in_transaction = False

        def __init__(self, conn):
            self.conn = conn

        def backup(self, target):
            raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as m:
        m.setattr(ws, "conn", FailingConnection(ws.conn))
        with pytest.raises(UserError):
            backup_now(ws)
    assert list(ws.backup_dir.iterdir()) == []


def test_close_backs_up_only_when_something_changed(tmp_path):
    ws = create_workspace(str(tmp_path), "ws")
    ws.close()
    assert list_backups(ws) == []  # nothing changed in this session

    ws = open_workspace(str(ws.folder))
    ws.close()
    assert list_backups(ws) == []

    ws = open_workspace(str(ws.folder))
    ws.repo.add_item("project", "חדש")
    ws.close()
    assert len(list_backups(ws)) == 1
    ws.close()  # closing twice is harmless and does not back up again
    assert len(list_backups(ws)) == 1


def test_rejected_and_read_only_calls_do_not_count_as_changes(tmp_path):
    ws = create_workspace(str(tmp_path), "ws")
    with pytest.raises(UserError):
        ws.repo.add_item("project", "   ")
    ws.repo.list_items("project")
    ws.repo.get_setting("warn_days")
    ws.close()
    assert list_backups(ws) == []


def test_close_backup_contains_the_changes_of_the_session(tmp_path):
    ws = create_workspace(str(tmp_path), "ws")
    ws.repo.set_warn_days(9)
    ws.close()
    (backup,) = list_backups(ws)
    copy = sqlite3.connect(backup)
    assert copy.execute("SELECT value FROM setting WHERE key = 'warn_days'").fetchone()[0] == "9"
    copy.close()


def test_close_closes_the_connection_even_when_the_backup_fails(tmp_path):
    ws = create_workspace(str(tmp_path), "ws")
    ws.repo.add_item("project", "x")
    shutil.rmtree(ws.backup_dir)
    ws.backup_dir.write_text("blocked", encoding="utf-8")
    with pytest.raises(UserError):
        ws.close()
    with pytest.raises(sqlite3.ProgrammingError):
        ws.conn.execute("SELECT 1")
    ws.backup_dir.unlink()  # let the temporary folder be cleaned up


# ------------------------------------------------------------------------------------------ recents


def test_no_recents_to_begin_with():
    assert load_recents() == []


def test_add_recent_newest_first_with_a_timestamp():
    add_recent("ראשונה", "C:\\Work\\one")
    add_recent("שנייה", "C:\\Work\\two")
    recents = load_recents()
    assert [r["name"] for r in recents] == ["שנייה", "ראשונה"]
    assert [r["path"] for r in recents] == ["C:\\Work\\two", "C:\\Work\\one"]
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", r["last_opened"]) for r in recents)
    assert set(recents[0]) == {"name", "path", "last_opened"}


def test_the_same_path_is_listed_once_and_moves_to_the_top():
    add_recent("a", "C:\\Work\\one")
    add_recent("b", "C:\\Work\\two")
    add_recent("a2", "c:/work/ONE/")  # same place, written differently
    recents = load_recents()
    assert [r["name"] for r in recents] == ["a2", "b"]


def test_at_most_ten_recents_are_kept():
    for i in range(14):
        add_recent(f"ws{i}", f"C:\\Work\\ws{i}")
    recents = load_recents()
    assert len(recents) == wsmod.MAX_RECENTS == 10
    assert [r["name"] for r in recents] == [f"ws{i}" for i in range(13, 3, -1)]


def test_remove_and_clear_recents():
    add_recent("a", "C:\\Work\\one")
    add_recent("b", UNC)
    remove_recent("c:\\work\\ONE")
    assert [r["path"] for r in load_recents()] == [UNC]
    remove_recent("C:\\not\\listed")  # harmless
    assert len(load_recents()) == 1
    clear_recents()
    assert load_recents() == []
    clear_recents()  # harmless twice


def test_recents_survive_a_missing_folder_nothing_is_pruned(tmp_path):
    gone = tmp_path / "deleted"
    add_recent("x", str(gone))
    assert [r["path"] for r in load_recents()] == [str(gone)]


def test_recents_tolerate_a_corrupt_or_unexpected_settings_file(app_data):
    settings = wsmod.app_data_dir() / "app_settings.json"
    settings.parent.mkdir(parents=True)
    for content in (
        "{broken",
        "",
        "[]",
        '{"recents": "text"}',
        '{"recents": [1, null, {"name": 3}, {"path": "p"}]}',
    ):
        settings.write_text(content, encoding="utf-8")
        assert load_recents() == []
    settings.write_text("{broken", encoding="utf-8")
    add_recent("fresh", "C:\\Work\\fresh")  # a broken file is simply replaced
    assert [r["name"] for r in load_recents()] == ["fresh"]


def test_recents_ignore_bad_entries_but_keep_good_ones(app_data):
    settings = wsmod.app_data_dir() / "app_settings.json"
    settings.parent.mkdir(parents=True)
    good = {"name": "טוב", "path": "C:\\a", "last_opened": "2026-01-01T00:00:00"}
    settings.write_text(
        json.dumps({"recents": [good, {"name": "no path"}, "junk", {"name": 5, "path": "x"}]}),
        encoding="utf-8",
    )
    assert load_recents() == [good]


def test_other_settings_in_the_file_are_preserved(app_data):
    settings = wsmod.app_data_dir() / "app_settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"window": {"width": 1200}, "recents": []}), encoding="utf-8")
    add_recent("a", "C:\\a")
    saved = json.loads(settings.read_text(encoding="utf-8"))
    assert saved["window"] == {"width": 1200}
    assert len(saved["recents"]) == 1
    assert not list(settings.parent.glob("*.partial"))


def test_unwritable_settings_location_does_not_break_anything(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so no folder can be created below it", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(blocker))
    add_recent("a", "C:\\a")  # must not raise
    remove_recent("C:\\a")
    clear_recents()
    assert load_recents() == []


def test_recents_live_in_the_app_data_folder_not_in_any_workspace(tmp_path, app_data):
    add_recent("a", str(tmp_path / "ws"))
    assert (app_data / "Manager-ist" / "app_settings.json").is_file()
    assert wsmod.app_data_dir() == app_data / "Manager-ist"


def record_filesystem_calls(monkeypatch) -> list:
    """Wrap every common way to ask the filesystem about a path; the wrappers record (function, first argument)."""
    calls = []

    def wrap(owner, label, name):
        original = getattr(owner, name)

        def recorder(*args, **kwargs):
            first = args[0] if args else None
            calls.append(
                (f"{label}.{name}", os.fspath(first) if isinstance(first, (str, os.PathLike)) else "")
            )
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, recorder)

    for name in ("stat", "lstat", "scandir", "listdir", "access"):
        wrap(os, "os", name)
    for name in ("exists", "isdir", "isfile", "islink", "realpath", "abspath", "samefile"):
        wrap(os.path, "os.path", name)
    for name in (
        "exists",
        "is_dir",
        "is_file",
        "resolve",
        "stat",
        "lstat",
        "iterdir",
        "absolute",
        "samefile",
    ):
        wrap(Path, "Path", name)
    return calls


def test_the_recorder_really_sees_filesystem_calls(tmp_path, monkeypatch):
    calls = record_filesystem_calls(monkeypatch)
    os.path.exists(str(tmp_path))
    tmp_path.is_dir()
    tmp_path.resolve()
    assert ("os.path.exists", str(tmp_path)) in calls
    assert ("Path.is_dir", str(tmp_path)) in calls
    assert ("Path.resolve", str(tmp_path)) in calls


def test_recents_never_touch_a_remembered_path(tmp_path, monkeypatch):
    real = tmp_path / "an existing workspace folder"
    real.mkdir()
    remembered = [UNC, MISSING_DRIVE, str(real)]
    calls = record_filesystem_calls(monkeypatch)

    add_recent("רשת", remembered[0])
    add_recent("כונן חסר", remembered[1])
    add_recent("אמיתית", remembered[2])
    loaded = load_recents()
    assert [r["path"] for r in loaded] == remembered[::-1]
    add_recent("רשת שוב", remembered[0].lower())  # re-adding goes through the same duplicate check
    load_recents()
    remove_recent(remembered[1])
    load_recents()
    clear_recents()
    load_recents()

    assert calls, "the recorder saw nothing at all (the app-data file is read and written)"
    seen = [(name, os.path.normcase(os.path.normpath(path))) for name, path in calls if path]
    for remembered_path in remembered:
        key = os.path.normcase(os.path.normpath(remembered_path))
        offenders = [(name, path) for name, path in seen if path == key or path.startswith(key + os.sep)]
        assert offenders == [], f"{remembered_path} was touched: {offenders}"


def test_loading_the_launcher_data_only_reads_its_own_file(tmp_path, monkeypatch):
    add_recent("x", str(tmp_path / "ws"))
    calls = record_filesystem_calls(monkeypatch)
    load_recents()
    app_data = os.path.normcase(str(wsmod.app_data_dir()))
    assert all(os.path.normcase(path).startswith(app_data) for _, path in calls if path), calls


# ------------------------------------------------------------------------------------------ path warnings


@pytest.fixture
def drive_types(monkeypatch):
    """Pretend drive letters have these types (default: fixed)."""
    types = {"Z:\\": wsmod.DRIVE_REMOTE, "F:\\": 2}
    monkeypatch.setattr(wsmod, "_drive_type", lambda root: types.get(root.upper(), wsmod.DRIVE_FIXED))
    return types


def test_a_plain_local_folder_has_no_warnings(drive_types):
    assert path_warnings("C:\\Research\\ws") == []
    assert path_warnings("D:/Data/my workspace") == []
    assert path_warnings("F:\\usb stick\\ws") == []  # removable media is not what we warn about
    assert path_warnings("") == []
    assert path_warnings("relative\\folder") == []


@pytest.mark.parametrize(
    "path", [UNC, "//192.0.2.1/share/ws", "\\\\server\\share", "\\\\fileserver\\data\\OneDrive\\x"]
)
def test_unc_paths_warn_about_the_network(drive_types, path):
    warnings = path_warnings(path)
    assert warnings
    assert all(HEBREW.search(w) for w in warnings)
    assert any("רשת" in w for w in warnings)


def test_mapped_network_drive_warns(drive_types):
    warnings = path_warnings(MISSING_DRIVE)
    assert len(warnings) == 1
    assert "כונן רשת" in warnings[0]


def test_only_the_drive_letter_is_asked_never_the_folder(monkeypatch):
    asked = []
    monkeypatch.setattr(wsmod, "_drive_type", lambda root: asked.append(root) or wsmod.DRIVE_FIXED)
    calls = record_filesystem_calls(monkeypatch)
    path_warnings(MISSING_DRIVE)
    path_warnings(UNC)
    path_warnings("C:\\a\\b")
    assert asked == ["Z:\\", "C:\\"]
    assert calls == []  # purely lexical: no stat/exists/scandir of any kind


@pytest.mark.parametrize(
    "path",
    [
        "C:\\Users\\me\\OneDrive\\Desktop\\ws",
        "C:\\Users\\me\\OneDrive - Contoso Ltd\\ws",
        "c:\\users\\me\\onedrive\\ws",
        "D:\\Dropbox\\ws",
        "D:\\Dropbox (Personal)\\ws",
        "C:\\Users\\me\\Google Drive\\ws",
        "G:\\GoogleDrive\\ws",
        "C:\\Users\\me\\iCloudDrive\\ws",
        "C:\\Users\\me\\iCloud Drive\\ws",
    ],
)
def test_cloud_sync_folders_warn(drive_types, path):
    warnings = path_warnings(path)
    assert len(warnings) == 1
    assert "סנכרון" in warnings[0]
    assert HEBREW.search(warnings[0])


def test_network_and_sync_warnings_add_up(drive_types):
    assert len(path_warnings("Z:\\OneDrive\\ws")) == 2
    assert len(path_warnings("\\\\srv\\share\\Dropbox\\ws")) == 2


def test_folder_names_that_merely_contain_a_service_name_do_not_warn(drive_types):
    assert path_warnings("C:\\Work\\My OneDrive notes\\ws") == []
    assert path_warnings("C:\\Work\\boxes\\ws") == []


def test_the_real_drive_type_query_works_on_this_machine():
    assert 0 <= wsmod._drive_type("C:\\") <= 6
    assert wsmod._drive_type("C:\\") == wsmod.DRIVE_FIXED


# ------------------------------------------------------------------------------------------ safe start folder


def test_safe_start_dir_keeps_a_local_fixed_drive_path(drive_types):
    assert safe_start_dir("C:\\Research\\Data") == "C:\\Research\\Data"
    assert safe_start_dir("D:\\") == "D:\\"


@pytest.mark.parametrize(
    "preferred",
    [
        None,
        "",
        UNC,
        "//server/share/x",
        MISSING_DRIVE,
        "F:\\usb",
        "relative\\folder",
        "C:folder",
        "\\no-drive",
    ],
)
def test_safe_start_dir_falls_back_to_the_user_profile(drive_types, preferred):
    assert safe_start_dir(preferred) == str(Path.home())


def test_safe_start_dir_never_touches_the_filesystem(drive_types, monkeypatch):
    calls = record_filesystem_calls(monkeypatch)
    safe_start_dir(MISSING_DRIVE)
    safe_start_dir(UNC)
    safe_start_dir("C:\\nowhere\\at all")
    safe_start_dir(None)
    assert calls == []
