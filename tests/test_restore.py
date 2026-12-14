"""Restoring a workspace from a backup (workspace.read_backup, restore_backup, open_restored, db.connect_readonly).

A backup is only ever read: every test that restores checks the hash of the file before and after, and that no
other file appeared beside it. The backups of the older schema versions are built from the frozen version-1 schema
and the upgrade steps of `db.py` (as tests/test_db.py does), never from the current schema."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
from datetime import datetime
from pathlib import Path

import pytest

from manager_ist import db, workspace
from manager_ist.repo import UserError
from manager_ist.workspace import check_new_workspace, create_workspace, open_restored, read_backup, restore_backup

TASKS = ["משימה ראשונה", "שנייה", "שלישית בארכיון"]


# ------------------------------------------------------------------------------------------------ helpers


def snapshot(folder: Path) -> dict[str, tuple[str, int]]:
    """Every file below `folder` with its hash and modification time: what must not change."""
    return {
        str(path.relative_to(folder)): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def dump(path: Path) -> list[str]:
    """The whole content of a database file as SQL text (read-only)."""
    conn = db.connect_readonly(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def version_of(path: Path) -> int:
    return db.read_header(path)[1]


def old_backup(make_version_1, parent: Path, version: int, name: str = "ישנה") -> Path:
    """A backup file of the given schema version: the frozen version 1, then the steps of each later version."""
    path = make_version_1(parent, name) / "backups" / f"old-v{version}.db"
    shutil.move(path.parent.parent / "workspace.db", path)
    conn = sqlite3.connect(path)
    for target in range(2, version + 1):
        for statement in db._UPGRADES[target]:
            conn.execute(*statement) if isinstance(statement, tuple) else conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {target}")
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def source(ws):
    """A workspace with three tasks (one archived), and a backup of it; the workspace stays open."""
    for title in TASKS:
        ws.repo.save_task({"title": title}, [], [{"title": "שלב", "done": True}])
    ws.repo.set_task_archived(ws.repo.all_tasks(datetime.now().date())[-1].id, True)
    ws.repo.set_setting("warn_days", "9")
    return ws, workspace.backup_now(ws)


def restore(backup: Path, parent: Path, name: str) -> tuple[workspace.Workspace, Path]:
    """The two steps the launcher runs (the first in a worker thread), returning the opened workspace."""
    checked = check_new_workspace(str(parent), name)
    restore_backup(backup, checked)
    return open_restored(checked), checked[1]


# ------------------------------------------------------------------------------------------------ looking into a backup


def test_a_backup_says_its_name_its_tasks_its_version_and_the_date_of_the_file(source):
    ws, backup = source
    info = read_backup(backup)
    assert (info.name, info.tasks, info.archived, info.version) == (ws.name, 3, 1, db.USER_VERSION)
    assert info.path == backup and info.modified == datetime.fromtimestamp(backup.stat().st_mtime)
    assert read_backup(str(backup)) == info  # a text path works too


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6, 7])
def test_a_backup_of_every_older_version_is_read_and_its_version_is_reported(make_version_1, tmp_path, version):
    backup = old_backup(make_version_1, tmp_path, version, "מעבדה ישנה")
    before = snapshot(backup.parent)
    info = read_backup(backup)
    assert (info.name, info.tasks, info.archived, info.version) == ("מעבדה ישנה", 1, 0, version)
    assert snapshot(backup.parent) == before


def test_reading_a_backup_changes_nothing_and_leaves_no_side_file(source):
    _, backup = source
    before = snapshot(backup.parent)
    listing = sorted(p.name for p in backup.parent.iterdir())
    for _ in range(3):
        read_backup(backup)
    assert snapshot(backup.parent) == before and sorted(p.name for p in backup.parent.iterdir()) == listing
    assert not [p for p in backup.parent.iterdir() if p.suffix in (".db-journal", ".db-wal", ".db-shm") or "journal" in p.name]


def test_a_write_protected_backup_can_be_read(source):
    _, backup = source
    backup.chmod(stat.S_IREAD)
    try:
        assert read_backup(backup).tasks == 3
    finally:
        backup.chmod(stat.S_IWRITE | stat.S_IREAD)


def test_the_connection_for_reading_cannot_write(source):
    _, backup = source
    conn = db.connect_readonly(backup)
    try:
        assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 3
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("UPDATE task SET title = 'x'")
    finally:
        conn.close()


def test_the_connection_for_reading_never_creates_a_database(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        db.connect_readonly(tmp_path / "אין.db").execute("SELECT 1 FROM sqlite_master")
    assert list(tmp_path.iterdir()) == []


def test_a_backup_in_a_hostile_looking_path_is_read(source, tmp_path):
    ws, backup = source
    folder = tmp_path / "גיבויים # % & ; = + 'x'"
    folder.mkdir()
    target = folder / "workspace-20261201-101500.db"
    shutil.copy(backup, target)
    assert read_backup(target).tasks == 3


# ------------------------------------------------------------------------------------------------ refusals


def write(path: Path, content: bytes) -> Path:
    path.write_bytes(content)
    return path


def foreign_database(path: Path, application_id: int, version: int) -> Path:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE x (a)")
    conn.execute(f"PRAGMA application_id = {application_id}")
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
    conn.close()
    return path


def refused(path: Path, words: str, watch: Path | None = None) -> None:
    folder = watch or path.parent
    before = snapshot(folder)
    with pytest.raises(UserError) as caught:
        read_backup(path)
    assert words in str(caught.value), str(caught.value)
    assert snapshot(folder) == before  # nothing changed, nothing created


def test_a_missing_file_a_folder_and_an_empty_file_are_refused(tmp_path):
    refused(tmp_path / "אין.db", "לא נמצא")
    refused(tmp_path, "לא נמצא", watch=tmp_path)
    refused(write(tmp_path / "ריק.db", b""), "אינו גיבוי תקין")


def test_a_file_that_is_not_a_database_is_refused(tmp_path):
    refused(write(tmp_path / "טקסט.db", "שלום, זה לא גיבוי".encode()), "אינו גיבוי תקין")
    refused(write(tmp_path / "בינארי.db", os.urandom(5000)), "אינו גיבוי תקין")
    refused(write(tmp_path / "xlsx.db", b"PK\x03\x04" + os.urandom(500)), "אינו גיבוי תקין")


def test_a_database_of_another_program_is_refused(tmp_path):
    refused(foreign_database(tmp_path / "אחר.db", 0, 0), "שייך לתוכנה אחרת")
    refused(foreign_database(tmp_path / "אחר2.db", 0x12345678, 3), "שייך לתוכנה אחרת")
    refused(foreign_database(tmp_path / "גרסה0.db", db.APPLICATION_ID, 0), "שייך לתוכנה אחרת")


def test_a_backup_of_a_newer_version_is_refused_and_says_so(tmp_path):
    refused(foreign_database(tmp_path / "חדש.db", db.APPLICATION_ID, db.USER_VERSION + 1), "גרסה חדשה יותר")


def test_a_file_with_our_header_but_none_of_our_tables_is_not_a_backup_and_not_a_locked_file(tmp_path):
    refused(foreign_database(tmp_path / "ריק.db", db.APPLICATION_ID, db.USER_VERSION), "אינו גיבוי תקין")


def test_a_backup_counts_the_formats_that_its_steps_name_because_their_files_are_not_in_it(source):
    ws, first = source
    assert read_backup(first).formats == 0
    type_id = ws.repo.list_items("task_type")[0]["id"]
    ws.repo.set_type_step_rows(type_id, [{"title": "שלב"}])
    step_id = ws.repo.type_step_rows(type_id)[0]["id"]
    ws.repo.add_step_format(step_id, "סוג\\שלב\\טופס.docx")
    ws.repo.add_step_format(step_id, "סוג\\שלב\\דוגמה.docx")
    assert read_backup(workspace.backup_now(ws)).formats == 2


def test_a_damaged_backup_is_called_damaged(source, tmp_path):
    _, backup = source
    damaged = tmp_path / "פגום.db"
    data = bytearray(backup.read_bytes())
    data[4096:12288] = b"\xab" * 8192
    damaged.write_bytes(bytes(data))
    refused(damaged, "פגום")
    truncated = tmp_path / "קטוע.db"
    truncated.write_bytes(backup.read_bytes()[: len(data) // 2])
    refused(truncated, "פגום")


@pytest.mark.parametrize("cut", [1, 16, 200])
def test_a_backup_cut_off_inside_its_last_page_is_refused_and_cannot_be_restored(source, tmp_path, cut):
    _, backup = source
    cutoff = tmp_path / "קטוע-מעט.db"
    cutoff.write_bytes(backup.read_bytes()[:-cut])  # an interrupted copy: SQLite zero-fills the missing tail
    refused(cutoff, "קטוע")
    with pytest.raises(UserError, match="קטוע"):  # the restore looks again and never builds a workspace from it
        restore_backup(cutoff, check_new_workspace(str(tmp_path), "משוחזר"))
    assert not (tmp_path / "משוחזר").exists()


@pytest.mark.parametrize("timestamp", [1e12, -1e12, float("inf")])
def test_a_file_date_that_cannot_be_shown_does_not_stop_the_restore(timestamp):
    assert workspace._file_date(timestamp) is None
    assert workspace._file_date(1_700_000_000) == datetime.fromtimestamp(1_700_000_000)


def test_a_file_that_cannot_be_read_for_another_reason_is_not_called_damaged(source, monkeypatch):
    _, backup = source

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "is_intact", locked)
    with pytest.raises(UserError) as caught:
        read_backup(backup)
    assert "נעול" in str(caught.value) and "פגום" not in str(caught.value)


def test_an_unreadable_file_is_refused_in_hebrew(source, monkeypatch):
    _, backup = source

    def denied(_path):
        raise PermissionError("denied")

    monkeypatch.setattr(db, "read_header", denied)
    with pytest.raises(UserError, match="אין הרשאה"):
        read_backup(backup)


def test_every_refusal_has_a_message_of_its_own(tmp_path):
    messages = set()
    for name, content in (("a", b""), ("b", b"x" * 200)):
        with pytest.raises(UserError) as caught:
            read_backup(write(tmp_path / name, content))
        messages.add(str(caught.value))
    for path in (tmp_path / "missing", foreign_database(tmp_path / "f", 1, 1), foreign_database(tmp_path / "n", db.APPLICATION_ID, 99)):
        with pytest.raises(UserError) as caught:
            read_backup(path)
        messages.add(str(caught.value))
    assert len(messages) == 4  # the empty file and the garbage file share the "not a backup" message


# ------------------------------------------------------------------------------------------------ restoring


def test_the_backup_comes_back_as_a_new_workspace_in_a_new_folder(source, tmp_path):
    ws, backup = source
    before = snapshot(backup.parent.parent)
    restored, folder = restore(backup, tmp_path, "שוחזרה")
    try:
        assert folder == tmp_path / "שוחזרה" and restored.folder == folder and restored.name == "שוחזרה"
        assert sorted(p.name for p in folder.iterdir()) == ["backups", "workspace.db", "workspace.json"]
        assert not (folder / "workspace.db.creating").exists() and list((folder / "backups").iterdir()) == []
        assert [t.title for t in restored.repo.all_tasks(datetime.now().date())] == [t.title for t in ws.repo.all_tasks(datetime.now().date())]
        assert restored.repo.get_setting("warn_days") == "9"  # settings travel with the backup
        assert restored.conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
        assert restored.upgrade_copy is None  # a current backup needs no upgrade
    finally:
        restored.close()
    assert snapshot(backup.parent.parent) == before  # the workspace it came from, backups and all, is untouched


def test_the_restored_database_is_the_backup_but_for_the_name(source, tmp_path):
    ws, backup = source
    restored, folder = restore(backup, tmp_path, "בשם אחר")
    restored.close()
    original, copy = dump(backup), dump(folder / "workspace.db")
    renamed = [line for line in original if "workspace_name" in line]
    assert len(renamed) == 1 and renamed != [line for line in copy if "workspace_name" in line]
    assert [line for line in copy if "workspace_name" not in line] == [line for line in original if "workspace_name" not in line]
    assert any("בשם אחר" in line for line in copy)


def test_with_the_same_name_the_copy_is_identical_to_the_backup(source, tmp_path):
    ws, backup = source
    (tmp_path / "אחר").mkdir()
    restored, folder = restore(backup, tmp_path / "אחר", ws.name)  # the same name, in another parent folder
    restored.close()
    assert dump(folder / "workspace.db") == dump(backup)


def test_the_backup_is_not_touched_by_restoring_it(source, tmp_path):
    _, backup = source
    before = snapshot(backup.parent)
    restored, _ = restore(backup, tmp_path, "לא נוגע")
    restored.repo.save_task({"title": "משימה חדשה בעותק"}, [], [])  # working in the copy
    restored.close()  # which also makes its own backup, in ITS backups folder
    assert snapshot(backup.parent) == before
    assert sorted(p.name for p in backup.parent.iterdir()) == [backup.name]


def test_a_new_workspace_can_be_made_in_an_existing_empty_folder_and_a_filled_one_is_refused(source, tmp_path):
    _, backup = source
    (tmp_path / "ריקה").mkdir()
    restored, folder = restore(backup, tmp_path, "ריקה")
    restored.close()
    assert (folder / "workspace.db").is_file()
    (tmp_path / "תפוסה").mkdir()
    (tmp_path / "תפוסה" / "קובץ.txt").write_text("x", encoding="utf-8")
    with pytest.raises(UserError, match="כבר קיים"):
        check_new_workspace(str(tmp_path), "תפוסה")
    with pytest.raises(UserError):
        check_new_workspace(str(tmp_path), "א:ב")


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6])
def test_an_older_backup_is_upgraded_when_the_restored_workspace_opens_and_the_old_state_is_kept(
    make_version_1, tmp_path, version
):
    backup = old_backup(make_version_1, tmp_path / "מקור", version, "מעבדה ישנה")
    before = snapshot(backup.parent)
    restored, folder = restore(backup, tmp_path, f"משוחזרת {version}")
    try:
        assert restored.conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
        copy = restored.upgrade_copy
        assert copy.parent == folder / "backups" and copy.name.startswith(f"old-v{version}-") and copy.is_file()
        assert version_of(copy) == version and read_backup(copy).tasks == 1  # the way back to the old program
        assert [t.title for t in restored.repo.all_tasks(datetime.now().date())] == ["משימה מהגרסה הישנה"]
        assert restored.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        restored.close()
    assert snapshot(backup.parent) == before and version_of(backup) == version  # the old file is still version `version`


def test_the_current_version_backup_of_the_demo_workspace_restores_whole(demo_ws, tmp_path):
    backup = workspace.backup_now(demo_ws)
    restored, folder = restore(backup, tmp_path, "הדגמה משוחזרת")
    try:
        today = datetime.now().date()
        assert len(restored.repo.all_tasks(today)) == len(demo_ws.repo.all_tasks(today)) > 20
        assert restored.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        restored.close()


def test_the_live_database_of_an_open_workspace_can_be_restored_from_and_is_not_changed(source, tmp_path):
    ws, _ = source
    live = ws.folder / "workspace.db"
    before = hashlib.sha256(live.read_bytes()).hexdigest()
    restored, _ = restore(live, tmp_path, "מהחי")
    restored.close()
    assert hashlib.sha256(live.read_bytes()).hexdigest() == before
    assert ws.repo.all_tasks(datetime.now().date())  # and the open workspace still works


def test_hebrew_spaces_and_url_characters_in_both_paths(source, tmp_path):
    _, backup = source
    odd = tmp_path / "מקור # % & ; = + 1"
    odd.mkdir()
    copy = odd / "workspace-20261201-101500.db"
    shutil.copy(backup, copy)
    restored, folder = restore(copy, odd, "יעד # % & ; = + 2")
    restored.close()
    assert folder == odd / "יעד # % & ; = + 2" and (folder / "workspace.db").is_file()


def test_restoring_the_same_backup_twice_makes_two_independent_workspaces(source, tmp_path):
    _, backup = source
    first, _ = restore(backup, tmp_path, "ראשונה")
    second, _ = restore(backup, tmp_path, "שנייה")
    try:
        first.repo.save_task({"title": "רק בראשונה"}, [], [])
        today = datetime.now().date()
        assert (len(first.repo.all_tasks(today)), len(second.repo.all_tasks(today))) == (4, 3)
        assert second.name == "שנייה" and first.name == "ראשונה"
    finally:
        first.close()
        second.close()


# ------------------------------------------------------------------------------------------------ failures


def test_a_refused_backup_makes_no_folder(tmp_path):
    bad = write(tmp_path / "bad.db", b"not a database")
    checked = check_new_workspace(str(tmp_path), "לא תיווצר")
    with pytest.raises(UserError):
        restore_backup(bad, checked)
    assert not (tmp_path / "לא תיווצר").exists()


def test_a_backup_that_went_bad_after_it_was_shown_creates_nothing(source, tmp_path):
    _, backup = source
    copy = tmp_path / "נבדק.db"
    shutil.copy(backup, copy)
    assert read_backup(copy).tasks == 3  # what the dialog showed
    data = bytearray(copy.read_bytes())
    data[4096:8192] = b"\xcd" * 4096
    copy.write_bytes(bytes(data))  # ... and then the file is damaged
    checked = check_new_workspace(str(tmp_path), "אחרי הנזק")
    with pytest.raises(UserError, match="פגום"):
        restore_backup(copy, checked)
    assert not (tmp_path / "אחרי הנזק").exists()


def failing_second_look(monkeypatch, error: Exception) -> None:
    """The first read_backup (the source) is real; the second (the check of the copy) fails."""
    real, calls = workspace.read_backup, []

    def read(path):
        calls.append(path)
        if len(calls) == 2:
            raise error
        return real(path)

    monkeypatch.setattr(workspace, "read_backup", read)


@pytest.mark.parametrize("existing", [False, True], ids=["new-folder", "empty-existing-folder"])
def test_a_failure_removes_what_the_restore_made_and_leaves_the_backup_alone(source, tmp_path, monkeypatch, existing):
    _, backup = source
    before = snapshot(backup.parent)
    target = tmp_path / "תיכשל"
    if existing:
        target.mkdir()
    checked = check_new_workspace(str(tmp_path), "תיכשל")
    failing_second_look(monkeypatch, UserError("העותק פגום"))
    with pytest.raises(UserError, match="העותק פגום"):
        restore_backup(backup, checked)
    assert target.is_dir() == existing and (list(target.iterdir()) == [] if existing else True)
    assert snapshot(backup.parent) == before


def test_a_copy_that_differs_from_the_backup_is_refused(source, tmp_path, monkeypatch):
    _, backup = source
    real = workspace.read_backup
    calls = []

    def read(path):
        info = real(path)
        calls.append(path)
        return info if len(calls) == 1 else workspace.BackupInfo(info.path, info.name, info.tasks - 1, info.archived, info.version, info.modified)

    monkeypatch.setattr(workspace, "read_backup", read)
    checked = check_new_workspace(str(tmp_path), "שונה")
    with pytest.raises(UserError, match="אינו זהה"):
        restore_backup(backup, checked)
    assert not (tmp_path / "שונה").exists()


def test_a_rename_that_fails_removes_the_half_built_copy(source, tmp_path, monkeypatch):
    _, backup = source

    def refuse(*_args):
        raise PermissionError("denied")

    monkeypatch.setattr(workspace.os, "rename", refuse)
    checked = check_new_workspace(str(tmp_path), "ללא הרשאה")
    with pytest.raises(UserError, match="לא ניתן ליצור"):
        restore_backup(backup, checked)
    assert not (tmp_path / "ללא הרשאה").exists()


def test_the_restore_never_replaces_a_database_that_appeared_meanwhile_and_removes_only_its_own_files(
    source, tmp_path, monkeypatch
):
    _, backup = source
    checked = check_new_workspace(str(tmp_path), "מירוץ")
    real = workspace.read_backup
    calls = []

    def read(path):
        calls.append(path)
        if len(calls) == 2:  # between the two looks: somebody else makes a workspace.db in the new folder
            (tmp_path / "מירוץ" / "workspace.db").write_bytes(b"somebody else's file")
        return real(path)

    monkeypatch.setattr(workspace, "read_backup", read)
    with pytest.raises(UserError):
        restore_backup(backup, checked)
    assert (tmp_path / "מירוץ" / "workspace.db").read_bytes() == b"somebody else's file"  # not replaced, not deleted
    assert sorted(p.name for p in (tmp_path / "מירוץ").iterdir()) == ["workspace.db"]  # only our own files are gone


def test_a_failure_while_opening_the_restored_workspace_removes_the_new_folder(source, tmp_path, monkeypatch):
    _, backup = source
    checked = check_new_workspace(str(tmp_path), "לא תיפתח")
    restore_backup(backup, checked)
    assert (tmp_path / "לא תיפתח" / "workspace.db").is_file()

    def refuse(_folder):
        raise UserError("לא ניתן לעדכן")

    monkeypatch.setattr(workspace, "open_workspace", refuse)
    before = snapshot(backup.parent)
    with pytest.raises(UserError, match="לא ניתן לעדכן"):
        open_restored(checked)
    assert not (tmp_path / "לא תיפתח").exists() and snapshot(backup.parent) == before


def test_nothing_is_left_beside_the_new_workspace_after_a_successful_restore(source, tmp_path):
    _, backup = source
    restored, folder = restore(backup, tmp_path, "נקי")
    restored.close()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name == "נקי") == ["נקי"]
    assert not any(p.name.endswith((".creating", ".partial", "-journal")) for p in folder.rglob("*"))


# ------------------------------------------------------------------------------------------------ the message of a damaged workspace


def test_a_damaged_workspace_tells_the_user_to_restore_from_the_start_window(tmp_path, monkeypatch):
    created = create_workspace(str(tmp_path), "לפגום")
    created.close()
    monkeypatch.setattr(db, "is_intact", lambda path: False)
    with pytest.raises(UserError) as caught:
        workspace.check_workspace(str(tmp_path / "לפגום"))
    assert "פגום" in str(caught.value) and "שחזור מגיבוי" in str(caught.value) and "backups" in str(caught.value)
