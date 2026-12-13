"""Adversarial tests, lens 2 (safety, robustness, simplicity) for db.py, repo.py and workspace.py.

Written by an independent reviewer. Tests that fail on the current code document a defect; the others pin
behaviour that was checked and must keep holding. Everything runs on temporary folders only.
"""

import ast
import contextlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from datetime import date
from pathlib import Path

import pytest

from manager_ist import db
from manager_ist import workspace as wsmod
from manager_ist.repo import UserError
from manager_ist.workspace import (
    add_recent,
    backup_now,
    check_workspace,
    clear_recents,
    create_workspace,
    load_recents,
    open_workspace,
    path_warnings,
    remove_recent,
    safe_start_dir,
)

ROOT = Path(__file__).resolve().parent.parent
HEBREW = re.compile("[\u0590-\u05ff]")
SPECIAL = "אבג # % & ; = + דגל"


def tree(root: Path):
    """Everything below root: relative path, size and modification time."""
    return sorted((str(p.relative_to(root)), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*"))


@pytest.fixture
def closed(tmp_path):
    """A valid workspace folder that is not open (so its files can be damaged)."""
    ws = create_workspace(str(tmp_path), "סביבה סגורה")
    ws.repo.add_item("subject", "נושא")
    ws.close()
    return tmp_path / "סביבה סגורה"


# ------------------------------------------------------------------------------------------ locked database


def _hold_exclusive_lock(db_path: Path) -> sqlite3.Connection:
    other = sqlite3.connect(db_path, isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    return other


@pytest.mark.parametrize("action", [check_workspace, open_workspace], ids=["check", "open"])
def test_a_database_locked_by_another_program_is_not_reported_as_corrupt(closed, action):
    """A locked file must never be reported as 'corrupt, restore from a backup': the user could lose data."""
    other = _hold_exclusive_lock(closed / "workspace.db")
    try:
        try:
            result = action(str(closed))
        except UserError as e:
            assert "פגום" not in str(e), str(e)
            assert "גיבוי" not in str(e), str(e)
        else:
            if result is not None:
                result.close()
    finally:
        other.execute("ROLLBACK")
        other.close()


def test_check_works_while_another_program_is_only_writing(closed):
    other = sqlite3.connect(closed / "workspace.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # a writer that has not started to commit yet: readers still get in
    try:
        check_workspace(str(closed))
    finally:
        other.execute("ROLLBACK")
        other.close()


def test_a_write_blocked_by_another_connection_fails_cleanly(ws):
    changes = []
    ws.repo.on_change = lambda: changes.append(1)
    other = sqlite3.connect(ws.db_path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(UserError) as caught:
            ws.repo.add_item("subject", "נחסם")
        assert HEBREW.search(str(caught.value))
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert not ws.conn.in_transaction
    assert ws.repo.dirty is False and changes == []
    ws.repo.add_item("subject", "אחרי השחרור")
    assert [i["name"] for i in ws.repo.list_items("subject")] == ["אחרי השחרור"]
    assert changes == [1]


# ------------------------------------------------------------------------------------------ network paths


def _admin_share_of(path: Path) -> str | None:
    """The same folder as a UNC path through this machine's administrative share, if Windows allows it."""
    drive, rest = os.path.splitdrive(str(path))
    unc = "\\\\localhost\\" + drive[0] + "$" + rest
    return unc if os.path.isdir(unc) else None


def test_a_workspace_reachable_through_a_unc_path_can_be_opened(closed):
    """Network paths are only warned about (the user may confirm), so a confirmed UNC path must really open."""
    unc = _admin_share_of(closed)
    if unc is None:
        pytest.skip("this machine does not allow the administrative share \\\\localhost\\C$")
    try:
        opened = open_workspace(unc)
    except UserError as e:  # refusing network paths with an honest message would be acceptable too
        assert "פגום" not in str(e) and "נעול" not in str(e), str(e)
    else:
        try:
            assert opened.name == "סביבה סגורה"
        finally:
            opened.close()


def test_sqlite_is_not_given_a_uri_with_a_server_authority():
    """`file://server/share/x.db` is rejected by SQLite itself ('invalid uri authority')."""
    with pytest.raises(sqlite3.Error) as caught:
        db.connect(r"\\127.0.0.1\no_such_share_for_this_test\a.db")
    assert "authority" not in str(caught.value)


# ------------------------------------------------------------------------------------------ blank paths


def test_a_blank_folder_is_not_the_current_directory(closed, monkeypatch):
    monkeypatch.chdir(closed)  # holds a perfectly good workspace.db
    with pytest.raises(UserError):
        check_workspace("")


def test_creating_with_a_blank_parent_does_not_write_into_the_current_directory(tmp_path, monkeypatch):
    here = tmp_path / "cwd"
    here.mkdir()
    monkeypatch.chdir(here)
    with contextlib.suppress(UserError):
        created = create_workspace("", "יצירה בטעות")
        created.close()
    assert list(here.iterdir()) == []


# ------------------------------------------------------------------------------------------ corrupt files


def test_a_directory_named_workspace_db_is_refused_and_left_alone(tmp_path):
    folder = tmp_path / "תיקייה"
    (folder / "workspace.db").mkdir(parents=True)
    before = tree(tmp_path)
    with pytest.raises(UserError):
        open_workspace(str(folder))
    assert tree(tmp_path) == before


def test_a_file_in_place_of_the_folder_is_refused(tmp_path):
    not_a_folder = tmp_path / "קובץ"
    not_a_folder.write_text("x", encoding="utf-8")
    with pytest.raises(UserError):
        open_workspace(str(not_a_folder))


@pytest.mark.parametrize("damage", ["half", "zero_page", "garbage_page", "foreign_ids", "empty"])
def test_damaged_databases_are_refused_in_hebrew_and_never_modified(closed, damage):
    path = closed / "workspace.db"
    data = bytearray(path.read_bytes())
    if damage == "half":
        data = data[: len(data) // 2]
    elif damage == "zero_page":
        data[4096:8192] = bytes(4096)
    elif damage == "garbage_page":
        data[8192:8392] = b"\xff" * 200
    elif damage == "foreign_ids":
        data[68:72] = bytes(4)  # application_id 0: some other program's database
    else:
        data = bytearray()
    path.write_bytes(bytes(data))
    before = tree(closed)
    with pytest.raises(UserError) as caught:
        open_workspace(str(closed))
    assert HEBREW.search(str(caught.value))
    assert tree(closed) == before  # nothing created, nothing repaired, nothing replaced


def test_opening_an_empty_folder_never_creates_a_database(tmp_path):
    folder = tmp_path / "ריקה"
    folder.mkdir()
    with pytest.raises(UserError):
        open_workspace(str(folder))
    assert list(folder.iterdir()) == []


def test_a_read_only_database_opens_but_cannot_be_changed_silently(closed):
    path = closed / "workspace.db"
    original = path.read_bytes()
    backups_before = sorted(q.name for q in (closed / "backups").iterdir())
    os.chmod(path, stat.S_IREAD)
    try:
        opened = open_workspace(str(closed))
        try:
            with pytest.raises(UserError):
                opened.repo.add_item("subject", "לא ייכתב")
            assert opened.repo.dirty is False
        finally:
            opened.close()  # not dirty: no backup attempt, no exception
    finally:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    assert path.read_bytes() == original
    assert sorted(q.name for q in (closed / "backups").iterdir()) == backups_before


# ------------------------------------------------------------------------------------------ workspace.json


def test_wrong_typed_values_inside_the_workbook_state_are_ignored(closed):
    """DESIGN: workspace.json is not authoritative; wrong values must fall back to the defaults."""
    (closed / "workspace.json").write_text(
        json.dumps({"workbook": {"signature": 5, "refreshed_at": 12, "stale": "no", "evil": 1}}),
        encoding="utf-8",
    )
    opened = open_workspace(str(closed))
    try:
        assert opened.prefs["workbook"] == wsmod.DEFAULT_PREFS["workbook"]
    finally:
        opened.close()


def test_absurdly_nested_json_in_workspace_json_counts_as_corrupt(closed):
    (closed / "workspace.json").write_text("[" * 100_000, encoding="utf-8")
    opened = open_workspace(str(closed))  # must not die with RecursionError
    try:
        assert opened.prefs == wsmod.DEFAULT_PREFS
    finally:
        opened.close()


def test_absurdly_nested_json_in_app_settings_does_not_break_the_launcher(app_data):
    settings = wsmod.app_data_dir() / "app_settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("[" * 100_000, encoding="utf-8")
    assert load_recents() == []


# ------------------------------------------------------------------------------------------ paths


def test_special_characters_in_the_parent_folder_and_every_spelling_of_the_path(tmp_path):
    parent = tmp_path / SPECIAL
    parent.mkdir()
    ws = create_workspace(str(parent), SPECIAL + " %41%2F")
    folder = ws.folder
    ws.repo.add_item("subject", "x")
    assert backup_now(ws).is_file()
    ws.close()
    for spelling in (str(folder), folder.as_posix(), str(folder) + "\\", str(folder).upper()):
        check_workspace(spelling)
        opened = open_workspace(spelling)
        try:
            assert opened.name == SPECIAL + " %41%2F"
        finally:
            opened.close()


# ------------------------------------------------------------------------------------------ SQL safety

HOSTILE_TABLES = [
    "subject; DROP TABLE task; --",
    "sqlite_master",
    "task",
    "person",
    "subtopic",
    "task_step",
    "SUBJECT",
    "subject ",
    "project",  # the project list was removed (P1): the table is still in the database, but no lookup
    "project\x00",
    "branch",  # the organisational lists were removed: they are not lookup tables any more
    "department",
    "grp",
    "' OR '1'='1",
    "",
]


def test_hostile_table_and_field_names_never_reach_sql(ws):
    repo = ws.repo
    item = repo.add_item("subject", "נקי")
    statements = []
    ws.conn.set_trace_callback(statements.append)
    for table in HOSTILE_TABLES:
        for call in (
            lambda t=table: repo.list_items(t),
            lambda t=table: repo.add_item(t, "x"),
            lambda t=table: repo.update_item(t, item, name="y"),
            lambda t=table: repo.set_archived(t, item, True),
            lambda t=table: repo.move_item(t, item, 1),
        ):
            with pytest.raises(ValueError):
                call()
        if table not in ("person", "subtopic"):  # usage_count and usage_counts know these two on purpose
            with pytest.raises(ValueError):
                repo.usage_count(table, item)
            with pytest.raises(ValueError):
                repo.usage_counts(table)
    for field in ("name; DROP TABLE task", "archived", "id", "sort", "kind", "folder", "' OR 1=1 --"):
        with pytest.raises(ValueError):
            repo.update_item("subject", item, **{field: "x"})
        with pytest.raises(ValueError):
            repo.add_item("subject", "z", **{field: "x"})
        with pytest.raises(TypeError):  # a person has only a name: any other field is refused by the signature
            repo.update_person(item, **{field: "x"})
    assert statements == []  # all of it was refused before any SQL was built
    assert [i["name"] for i in repo.list_items("subject")] == ["נקי"]


def test_hostile_values_are_stored_as_plain_text(ws):
    repo = ws.repo
    evil = "x'); DROP TABLE task; --"
    person = repo.add_person(evil + "2")
    subject = repo.add_item("subject", evil + "3")
    repo.add_subtopic(subject, evil + "4")
    repo.add_item("task_type", evil + "5")
    repo.set_setting("workspace_name", evil)
    task = repo.save_task(
        {"title": evil, "description": evil, "folder": evil, "responsible_id": person},
        [],
        [{"title": evil, "done": False}],
    )
    got = repo.get_task(task)
    assert got["title"] == evil and got["description"] == evil and got["steps"][0]["title"] == evil
    assert repo.list_people()[0]["name"] == evil + "2"
    assert repo.list_items("subject")[0]["name"] == evil + "3"
    assert evil + "5" in [t["name"] for t in repo.list_items("task_type")]
    assert got["folder"] == evil
    assert repo.workspace_name() == evil
    tables = {r[0] for r in ws.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"task", "person", "setting"} <= tables


# ------------------------------------------------------------------------------------------ repo edge cases


def test_moving_by_two_places_keeps_the_other_items_in_order(ws):
    ids = [ws.repo.add_item("subject", name) for name in "abcd"]
    try:
        ws.repo.move_item("subject", ids[0], 2)
    except ValueError:
        return  # refusing anything but -1/+1 is fine too
    assert [i["name"] for i in ws.repo.list_items("subject")] == ["b", "c", "a", "d"]


def test_a_subtopic_cannot_smuggle_in_an_archived_subject(ws):
    """DESIGN: archived items can stay on an existing task but cannot be newly chosen."""
    repo = ws.repo
    subject = repo.add_item("subject", "נושא מאורכב")
    subtopic = repo.add_subtopic(subject, "תת־נושא")
    repo.set_archived("subject", subject, True)
    with pytest.raises(UserError):
        repo.save_task({"title": "x", "subtopic_id": subtopic}, [], [])


@pytest.mark.parametrize("value", ["2026-01-01 garbage", "2026-01-01Tgarbage"])
def test_dates_with_trailing_garbage_are_refused(ws, value):
    with pytest.raises(UserError):
        ws.repo.save_task({"title": "x", "current_due": value}, [], [])


# ------------------------------------------------------------------------------------------ threads and imports


def test_backend_modules_import_no_qt_and_no_network_library():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "import manager_ist.db, manager_ist.repo, manager_ist.workspace, manager_ist.logic;"
        "banned = ('PySide6', 'shiboken6', 'socket', 'ssl', 'http.client', 'urllib.request', 'ftplib', "
        "'smtplib', 'xmlrpc.client');"
        "print(sorted(m for m in banned if m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(ROOT)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def test_a_connection_cannot_be_used_from_another_thread(ws):
    caught = []

    def use():
        try:
            ws.repo.list_items("subject")
        except BaseException as e:
            caught.append(e)

    thread = threading.Thread(target=use)
    thread.start()
    thread.join(30)
    assert len(caught) == 1 and isinstance(caught[0], sqlite3.ProgrammingError)


def test_check_workspace_is_safe_in_worker_threads_while_the_gui_thread_writes(ws):
    errors = []

    def worker():
        try:
            for _ in range(10):
                check_workspace(str(ws.folder))
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for i in range(60):
        ws.repo.add_item("subject", f"נושא {i}")
    for thread in threads:
        thread.join(120)
    assert errors == []
    assert len(ws.repo.list_items("subject")) == 60


# ------------------------------------------------------------------------------------------ remembered paths

_WATCHED = {
    "open", "os.listdir", "os.scandir", "os.mkdir", "os.rename", "os.remove", "os.rmdir", "os.chmod",
    "os.truncate", "os.chdir", "os.utime", "os.system", "os.startfile", "shutil.rmtree", "shutil.copyfile",
    "sqlite3.connect", "subprocess.Popen", "glob.glob",
}  # fmt: skip
_watch = {"on": False, "events": []}


def _audit(event: str, args: tuple) -> None:
    if _watch["on"] and (event in _WATCHED or event.startswith("ctypes.")):
        _watch["events"].append((event, repr(args)))


sys.addaudithook(_audit)  # hooks cannot be removed: the switch above turns this one on and off


def test_remembered_paths_are_never_opened_listed_or_asked_about(tmp_path):
    real = tmp_path / "remembered-by-the-launcher"
    real.mkdir()
    remembered = ["\\\\192.0.2.1\\share\\ws-unc", "Z:\\missing-drive\\ws", str(real)]
    markers = ["192.0.2.1", "ws-unc", "missing-drive", "remembered-by-the-launcher"]
    _watch.update(on=True, events=[])
    try:
        for i, path in enumerate(remembered):
            add_recent(f"שם {i}", path)
        assert [r["path"] for r in load_recents()] == remembered[::-1]
        add_recent("שוב", remembered[1].lower())
        remove_recent(remembered[0])
        for path in remembered:  # the explicit-click helpers only look at the text (and the drive letter)
            safe_start_dir(path)
            path_warnings(path)
        clear_recents()
        load_recents()
    finally:
        _watch["on"] = False
    events = _watch["events"]
    assert any(e == "open" for e, _ in events), "positive control: the settings file itself is opened"
    leaked = [(e, a) for e, a in events if any(m in a for m in markers)]
    assert leaked == []
    asked_the_os = [(e, a) for e, a in events if e.startswith("ctypes.") and "Z:" in a]
    assert all("missing-drive" not in a for _, a in asked_the_os)  # only the drive root is ever passed


_NO_FILESYSTEM_ACCESS = {
    "exists", "is_dir", "is_file", "is_symlink", "is_mount", "resolve", "stat", "lstat", "iterdir", "scandir",
    "listdir", "isdir", "isfile", "islink", "ismount", "lexists", "realpath", "abspath", "samefile", "access",
    "glob", "rglob", "walk", "absolute", "owner", "group", "open", "readlink", "touch", "mkdir", "unlink",
}  # fmt: skip


@pytest.mark.parametrize(
    "function",
    [
        "load_recents",
        "add_recent",
        "remove_recent",
        "clear_recents",
        "_same_path",
        "path_warnings",
        "safe_start_dir",
    ],
)
def test_functions_that_see_remembered_paths_contain_no_filesystem_call(function):
    tree_ = ast.parse((ROOT / "manager_ist" / "workspace.py").read_text(encoding="utf-8"))
    node = next(n for n in tree_.body if isinstance(n, ast.FunctionDef) and n.name == function)
    used = {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
    used |= {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    assert used & _NO_FILESYSTEM_ACCESS == set()


# ------------------------------------------------------------------------------------------ scale


def test_five_thousand_tasks_with_steps_load_in_well_under_a_second(ws):
    conn = ws.conn
    status_ids = [r[0] for r in conn.execute("SELECT id FROM status ORDER BY sort")]
    people = [ws.repo.add_person(f"אדם {i}") for i in range(50)]
    stamp = "2026-01-01T00:00:00"
    with conn:
        conn.executemany(
            "INSERT INTO task (title, status_id, responsible_id, current_due, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    f"משימה {i}",
                    status_ids[i % 6],
                    people[i % 50],
                    f"2026-{i % 12 + 1:02d}-{i % 27 + 1:02d}",
                    stamp,
                    stamp,
                )
                for i in range(5000)
            ],
        )
        conn.execute(
            "INSERT INTO task_step (task_id, position, title, done) SELECT id, 1, 'a', id % 2 FROM task"
        )
        conn.execute("INSERT INTO task_step (task_id, position, title, done) SELECT id, 2, 'b', 0 FROM task")
    started = time.perf_counter()
    rows = ws.repo.all_tasks(date(2026, 6, 1))
    elapsed = time.perf_counter() - started
    assert len(rows) == 5000 and elapsed < 1.0, f"{elapsed:.2f} s"
    assert all(isinstance(r.responsible_name, str) and r.steps_total == 2 for r in rows)
