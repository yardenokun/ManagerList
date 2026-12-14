"""Tests of manager_ist/db.py: schema, creating and opening a database, seeded defaults, header checks."""

import json
import socket
import sqlite3

import pytest

from manager_ist import db, logic

TRICKY = "תיקייה עם רווחים # % & ; = + ו-Latin"


@pytest.fixture
def conn(tmp_path):
    db.create_database(tmp_path / "workspace.db", "בדיקה")
    connection = db.connect(tmp_path / "workspace.db")
    yield connection
    connection.close()


def snapshot(folder):
    return sorted((p.name, p.stat().st_size) for p in folder.iterdir())


# ------------------------------------------------------------------------------------------ test fixtures


def test_network_is_blocked_during_tests():
    with pytest.raises(RuntimeError, match="network"):
        socket.socket()
    with pytest.raises(RuntimeError, match="network"):
        socket.create_connection(("192.0.2.1", 80), timeout=0.1)
    with pytest.raises(RuntimeError, match="network"):
        socket.getaddrinfo("example.invalid", 80)


def test_app_data_is_redirected_away_from_the_real_profile(app_data):
    from manager_ist.workspace import app_data_dir

    assert app_data_dir() == app_data / "Manager-ist"


# ------------------------------------------------------------------------------------------ creating


def test_new_database_has_our_identity(conn):
    assert conn.execute("PRAGMA application_id").fetchone()[0] == db.APPLICATION_ID == 0x52444D31
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION == 7


def test_new_database_has_exactly_the_expected_tables(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert names == {
        "setting", "subject", "task_type", "priority", "status", "project",
        "subtopic", "person", "task_type_step", "task", "task_person", "task_step", "step_document",
        "org_unit", "person_task_order", "type_step_format", "task_update",
    }  # fmt: skip


def test_people_and_tasks_have_no_branch_department_or_group(conn):
    """The fixed organisational fields (ענף, מחלקה, קבוצה) are gone from the schema, not just hidden. What the owner
    asked for later is different: a tree of units (org_unit) and, for a user, a unit, a role and a code."""
    person = [r["name"] for r in conn.execute("PRAGMA table_info(person)")]
    assert person == ["id", "name", "archived", "issuer_rank", "unit_id", "role", "code_hash"]
    task = {r["name"] for r in conn.execute("PRAGMA table_info(task)")}
    assert task == {
        "id", "title", "description", "notes", "folder", "type_id", "subject_id", "subtopic_id", "project_id",
        "issuer_id", "enterer_id", "responsible_id", "priority_id", "status_id", "received_date", "start_date",
        "original_due", "current_due", "completed_date", "created_at", "updated_at", "archived_at",
        "recurrence_every", "recurrence_unit",
    }  # fmt: skip


def test_all_tables_are_strict(conn):
    strict = {r["name"]: r["strict"] for r in conn.execute("PRAGMA table_list") if r["schema"] == "main"}
    for name in ("task", "person", "status", "setting", "task_step", "step_document"):
        assert strict[name] == 1


def test_every_connection_has_the_required_pragmas(conn):
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_default_configuration_is_seeded(conn):
    statuses = [(r["name"], r["kind"], r["sort"]) for r in conn.execute("SELECT * FROM status ORDER BY sort")]
    assert statuses == [
        ("טרם החל", "not_started", 1), ("ממתין לאישור", "waiting", 2), ("בתהליך", "in_progress", 3),
        ("מעוכב", "blocked", 4), ("הושלם", "done", 5), ("בוטל", "cancelled", 6), ("מחזורי", "in_progress", 7),
    ]  # fmt: skip
    priorities = [r["name"] for r in conn.execute("SELECT name FROM priority ORDER BY sort")]
    assert priorities == ["מיידי", "גבוה", "בינוני", "נמוך", "ללא דחיפות"]
    types = [(r["name"], r["catalog"]) for r in conn.execute("SELECT name, catalog FROM task_type ORDER BY sort")]
    assert types == [
        ("משימה כללית", ""), ("ניהול פרויקט", "engineering_project"), ("ניהול ניסויים", ""), ("בחינה", ""),
        ("ביקורת", ""), ("רכש", ""), ("מכרז", ""), ("אחזקה", ""), ("מנהלה", ""), ("משימה אישית", ""),
        ("תיעוד ודוחות", ""), ("קביעת פגישה", ""),
    ]  # fmt: skip
    steps = [
        r["title"]
        for r in conn.execute(
            "SELECT s.title FROM task_type_step s JOIN task_type t ON t.id = s.type_id "
            "WHERE t.name = 'ניהול ניסויים' ORDER BY s.position"
        )
    ]
    assert steps == [
        "הגדרת מטרת הניסוי",
        "תכנון הניסוי",
        "הכנות",
        "ביצוע הניסוי",
        "ניתוח תוצאות",
        "סיכום ותיעוד",
    ]
    assert conn.execute("SELECT COUNT(*) FROM task_type_step").fetchone()[0] == 6  # no other type has steps
    settings = {r["key"]: r["value"] for r in conn.execute("SELECT * FROM setting")}
    assert settings == {
        "workspace_name": "בדיקה",
        "warn_days": "3",
        "urgency_rules": json.dumps(logic.DEFAULT_URGENCY),
        "urgent_limit": "8",
    }


def test_status_kinds_match_the_logic_module(conn):
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM status")]
    assert set(kinds) == set(logic.STATUS_KINDS)


@pytest.mark.parametrize(
    "table",
    [
        "subject",
        "project",
        "subtopic",
        "person",
        "task",
        "task_person",
        "task_step",
        "step_document",
    ],
)
def test_no_organisational_data_is_hard_coded(conn, table):
    assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_create_in_a_folder_with_spaces_hebrew_and_url_special_characters(tmp_path):
    folder = tmp_path / TRICKY
    folder.mkdir()
    db.create_database(folder / "workspace.db", "x")
    assert [p.name for p in folder.iterdir()] == ["workspace.db"]  # no .creating leftover
    connection = db.connect(folder / "workspace.db")
    connection.execute("INSERT INTO project (name, sort) VALUES ('פרויקט', 1)")
    connection.commit()
    connection.close()
    assert db.is_intact(folder / "workspace.db")


def test_create_refuses_an_existing_target_and_leaves_it_alone(tmp_path):
    target = tmp_path / "workspace.db"
    target.write_bytes(b"precious")
    with pytest.raises(FileExistsError):
        db.create_database(target, "x")
    assert target.read_bytes() == b"precious"
    assert [p.name for p in tmp_path.iterdir()] == ["workspace.db"]


def test_create_leaves_nothing_behind_when_it_fails(tmp_path, monkeypatch):
    def broken_seed(conn, name):
        raise sqlite3.OperationalError("simulated failure")

    monkeypatch.setattr(db, "_seed", broken_seed)
    with pytest.raises(sqlite3.OperationalError):
        db.create_database(tmp_path / "workspace.db", "x")
    assert list(tmp_path.iterdir()) == []


def test_create_replaces_a_leftover_from_an_interrupted_creation(tmp_path):
    (tmp_path / "workspace.db.creating").write_bytes(b"half written garbage")
    db.create_database(tmp_path / "workspace.db", "x")
    assert db.is_intact(tmp_path / "workspace.db")
    assert [p.name for p in tmp_path.iterdir()] == ["workspace.db"]


def test_rename_into_place_never_replaces_a_file_that_appeared_meanwhile(tmp_path, monkeypatch):
    target = tmp_path / "workspace.db"
    real_seed = db._seed

    def seed_then_someone_creates_the_target(conn, name):
        real_seed(conn, name)
        target.write_bytes(b"someone else's database")

    monkeypatch.setattr(db, "_seed", seed_then_someone_creates_the_target)
    with pytest.raises(FileExistsError):
        db.create_database(target, "x")
    assert target.read_bytes() == b"someone else's database"
    assert [p.name for p in tmp_path.iterdir()] == ["workspace.db"]


# ------------------------------------------------------------------------------------------ opening


def test_uri_of_a_network_path_has_an_empty_authority_and_keeps_the_server_in_the_path():
    """SQLite rejects file://server/share/x ("invalid uri authority"): a network path needs four slashes."""
    assert (
        db._uri("\\\\server\\share\\ws\\workspace.db", "rw")
        == "file:////server/share/ws/workspace.db?mode=rw"
    )
    assert db._uri("C:\\a b\\workspace.db", "rwc") == "file:///C:/a%20b/workspace.db?mode=rwc"


def test_connect_never_creates_a_database(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        db.connect(tmp_path / "missing.db")
    assert list(tmp_path.iterdir()) == []


def test_connect_into_a_missing_folder_creates_nothing(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        db.connect(tmp_path / "no" / "such" / "workspace.db")
    assert list(tmp_path.iterdir()) == []


def test_connect_returns_rows_with_column_names(conn):
    row = conn.execute("SELECT id, name FROM status WHERE kind = 'done'").fetchone()
    assert row["name"] == "הושלם"
    assert dict(row) == {"id": row["id"], "name": "הושלם"}


# ------------------------------------------------------------------------------------------ constraints


def insert_task(conn, **values):
    values = {
        "title": "x",
        "status_id": 1,
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        **values,
    }
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    conn.execute(f"INSERT INTO task ({columns}) VALUES ({marks})", list(values.values()))


@pytest.mark.parametrize(
    "column", ["received_date", "start_date", "original_due", "current_due", "completed_date"]
)
@pytest.mark.parametrize(
    "bad", ["31/12/2026", "2026-02-30", "2026-13-01", "garbage", "2026-12-10T10:00:00", "2026-1-5", ""]
)
def test_dates_must_be_valid_iso(conn, column, bad):
    with pytest.raises(sqlite3.IntegrityError):
        insert_task(conn, **{column: bad})


@pytest.mark.parametrize(
    "column", ["received_date", "start_date", "original_due", "current_due", "completed_date"]
)
def test_valid_iso_dates_and_null_are_accepted(conn, column):
    insert_task(conn, **{column: "2028-02-29"})
    insert_task(conn, **{column: None})


def test_names_cannot_be_blank_or_duplicated(conn):
    conn.execute("INSERT INTO subject (name, sort) VALUES ('נושא', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO subject (name, sort) VALUES ('   ', 2)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO subject (name, sort) VALUES ('נושא', 3)")
    conn.execute("INSERT INTO project (name, sort) VALUES ('נושא', 1)")  # other tables have their own names


def test_names_are_unique_ignoring_latin_case(conn):
    conn.execute("INSERT INTO project (name, sort) VALUES ('Alpha', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO project (name, sort) VALUES ('ALPHA', 2)")


def test_task_title_cannot_be_blank(conn):
    with pytest.raises(sqlite3.IntegrityError):
        insert_task(conn, title="  ")


def test_status_kind_and_archived_flag_are_constrained(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO status (name, sort, kind) VALUES ('x', 9, 'finished')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO subject (name, sort, archived) VALUES ('x', 1, 2)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO task_step (task_id, position, title, done) VALUES (1, 1, 'x', 2)")


def test_foreign_keys_are_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        insert_task(conn, status_id=999)
    with pytest.raises(sqlite3.IntegrityError):
        insert_task(conn, responsible_id=999)
    conn.execute("INSERT INTO project (name, sort) VALUES ('פרויקט', 1)")
    insert_task(conn, project_id=1)
    with pytest.raises(sqlite3.IntegrityError):  # lookups are archived, never deleted
        conn.execute("DELETE FROM project WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError):  # a status in use cannot be deleted either
        conn.execute("DELETE FROM status WHERE id = 1")


def test_subtopic_names_are_unique_per_subject_only(conn):
    conn.execute("INSERT INTO subject (name, sort) VALUES ('א', 1), ('ב', 2)")
    conn.execute("INSERT INTO subtopic (subject_id, name, sort) VALUES (1, 'x', 1)")
    conn.execute("INSERT INTO subtopic (subject_id, name, sort) VALUES (2, 'x', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO subtopic (subject_id, name, sort) VALUES (1, 'x', 2)")


def test_steps_and_participants_follow_their_task_and_strict_types_hold(conn):
    insert_task(conn)
    conn.execute("INSERT INTO task_step (task_id, position, title) VALUES (1, 1, 'שלב')")
    conn.execute("INSERT INTO person (name) VALUES ('דנה')")
    conn.execute("INSERT INTO task_person (task_id, person_id) VALUES (1, 1)")
    conn.execute("DELETE FROM task WHERE id = 1")
    assert conn.execute("SELECT COUNT(*) FROM task_step").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM task_person").fetchone()[0] == 0
    with pytest.raises(sqlite3.IntegrityError):  # STRICT: text does not fit an INTEGER column
        conn.execute("INSERT INTO subject (name, sort) VALUES ('x', 'not a number')")


# ------------------------------------------------------------------------------------------ header and integrity


def test_read_header_of_our_database(tmp_path):
    db.create_database(tmp_path / "workspace.db", "x")
    assert db.read_header(tmp_path / "workspace.db") == (db.APPLICATION_ID, db.USER_VERSION)


def test_read_header_of_other_sqlite_files(tmp_path):
    other = sqlite3.connect(tmp_path / "other.db")
    other.execute("CREATE TABLE t (a)")
    other.execute("PRAGMA application_id = 12345")
    other.execute("PRAGMA user_version = 7")
    other.commit()
    other.close()
    assert db.read_header(tmp_path / "other.db") == (12345, 7)


@pytest.mark.parametrize(
    "content", [b"", b"short", b"not a sqlite file " * 20, b"SQLite format 3\x00" + b"\x00" * 10]
)
def test_read_header_rejects_non_sqlite_content(tmp_path, content):
    (tmp_path / "f.db").write_bytes(content)
    assert db.read_header(tmp_path / "f.db") is None


def test_read_header_does_not_modify_or_create_anything(tmp_path):
    db.create_database(tmp_path / "workspace.db", "x")
    before = snapshot(tmp_path)
    db.read_header(tmp_path / "workspace.db")
    assert snapshot(tmp_path) == before


def test_is_intact(tmp_path):
    db.create_database(tmp_path / "workspace.db", "x")
    assert db.is_intact(tmp_path / "workspace.db")


def test_is_intact_detects_garbage_and_damage(tmp_path):
    (tmp_path / "garbage.db").write_bytes(b"this is definitely not a database" * 100)
    assert not db.is_intact(tmp_path / "garbage.db")
    db.create_database(tmp_path / "workspace.db", "x")
    data = bytearray((tmp_path / "workspace.db").read_bytes())
    assert len(data) > 8192
    data[4096:8192] = b"\xff" * 4096  # destroy a page in the middle of the file
    (tmp_path / "workspace.db").write_bytes(bytes(data))
    assert not db.is_intact(tmp_path / "workspace.db")


def test_is_intact_does_not_create_a_missing_file_and_does_not_call_it_damaged(tmp_path):
    # a missing file is not evidence of damage: it is reported as an error, not as False
    with pytest.raises(sqlite3.OperationalError):
        db.is_intact(tmp_path / "missing.db")
    assert list(tmp_path.iterdir()) == []


def test_is_intact_can_look_at_a_file_read_only_and_leaves_nothing_beside_it(tmp_path):
    db.create_database(tmp_path / "workspace.db", "x")
    before = snapshot(tmp_path)
    assert db.is_intact(tmp_path / "workspace.db", readonly=True)
    assert snapshot(tmp_path) == before
    data = bytearray((tmp_path / "workspace.db").read_bytes())
    data[4096:8192] = b"\xff" * 4096
    (tmp_path / "workspace.db").write_bytes(bytes(data))
    assert not db.is_intact(tmp_path / "workspace.db", readonly=True)
    with pytest.raises(sqlite3.OperationalError):  # a missing file is an error, never created
        db.is_intact(tmp_path / "missing.db", readonly=True)
    assert [p.name for p in tmp_path.iterdir()] == ["workspace.db"]


def test_connect_readonly_reads_but_cannot_write(tmp_path):
    db.create_database(tmp_path / "workspace.db", "x")
    before = snapshot(tmp_path)
    conn = db.connect_readonly(tmp_path / "workspace.db")
    try:
        assert conn.execute("SELECT value FROM setting WHERE key = 'workspace_name'").fetchone()["value"] == "x"
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("UPDATE setting SET value = 'y'")
    finally:
        conn.close()
    assert snapshot(tmp_path) == before


# ------------------------------------------------------------------------------------------ upgrading


def schema_of(conn):
    """What an upgrade must reproduce: the task columns (with their foreign keys) and every index, with its columns."""
    columns = {r["name"]: (r["type"], r["notnull"]) for r in conn.execute("PRAGMA table_info(task)")}
    keys = {(r["from"], r["table"]) for r in conn.execute("PRAGMA foreign_key_list(task)")}
    indexes = {
        r["name"]: [c["name"] for c in conn.execute(f"PRAGMA index_info({r['name']})")]
        for r in conn.execute("PRAGMA index_list(task)")
    }
    return columns, keys, indexes


def documents_shape(conn):
    """The step_document table as an upgrade must reproduce it: its text (so CHECK and STRICT too), the foreign
    keys, and every index with its text."""
    def text(name):
        return " ".join(conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).fetchone()[0].split())

    keys = {(r["from"], r["table"], r["on_delete"]) for r in conn.execute("PRAGMA foreign_key_list(step_document)")}
    indexes = {r["name"]: text(r["name"]) for r in conn.execute("PRAGMA index_list(step_document)")}
    strict = {r["name"]: r["strict"] for r in conn.execute("PRAGMA table_list")}["step_document"]
    return text("step_document"), strict, keys, indexes


def catalog_shape(conn):
    """The columns of the task types and of the steps as an upgrade must reproduce them (the rule that a folder is
    never done is tested by what it refuses)."""
    return {
        table: [(r["name"], r["type"], r["notnull"], r["dflt_value"]) for r in conn.execute(f"PRAGMA table_info({table})")]
        for table in ("task_type", "task_step")
    }


@pytest.fixture
def make_version_2(make_version_1, tmp_path):
    """The path of a version-2 database as the previous program wrote it: the frozen version 1 plus the version-2
    steps (so it stays version 2 whatever the newest schema becomes)."""
    path = make_version_1(tmp_path) / "workspace.db"
    conn = sqlite3.connect(path)
    for statement in db._UPGRADES[2]:
        conn.execute(statement)
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def make_version_3(make_version_2):
    """The path of a version-3 database: the version-2 one plus the version-3 steps."""
    conn = sqlite3.connect(make_version_2)
    for statement in db._UPGRADES[3]:
        conn.execute(statement)
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()
    return make_version_2


def add_task(conn):
    return conn.execute(
        "INSERT INTO task (title, status_id, created_at, updated_at) VALUES ('מ', (SELECT MIN(id) FROM status), 'x', 'x')"
    ).lastrowid


def test_upgrading_a_version_1_database_gives_the_schema_of_a_new_one(version_1_folder, tmp_path):
    db.create_database(tmp_path / "new.db", "חדשה")
    new = db.connect(tmp_path / "new.db")
    old = db.connect(version_1_folder / "workspace.db")
    try:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 1
        assert "enterer_id" not in schema_of(old)[0]
        assert db.upgrade(old) is True
        assert old.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
        assert schema_of(old) == schema_of(new)  # the same columns, keys and indexes (and what the indexes cover)
        assert documents_shape(old) == documents_shape(new)  # the chain 1 -> 2 -> 3 -> 4 is complete, rules and all
        assert "step_document_step" in documents_shape(old)[3]  # and the index is really there
        assert catalog_shape(old) == catalog_shape(new)
        assert old.execute("PRAGMA foreign_key_check").fetchall() == []
        assert old.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        old.close()
        new.close()


def test_an_upgrade_keeps_every_row_and_leaves_the_new_field_empty(make_version_1, tmp_path):
    folder = make_version_1(tmp_path, legacy=True)  # also with the leftovers of the removed organisation fields
    conn = db.connect(folder / "workspace.db")
    try:
        (before,) = [dict(r) for r in conn.execute("SELECT * FROM task")]
        db.upgrade(conn)
        (row,) = conn.execute("SELECT * FROM task").fetchall()
        assert {key: row[key] for key in before} == before  # every old value is as it was
        assert row["title"] == "משימה מהגרסה הישנה" and row["enterer_id"] is None and "branch_id" in row.keys()
        assert conn.execute("SELECT name FROM branch").fetchall()[0][0] == "ענף ישן"
        with pytest.raises(sqlite3.IntegrityError):  # the new column is a real foreign key
            conn.execute("UPDATE task SET enterer_id = 999")
    finally:
        conn.close()


def test_upgrading_version_2_adds_the_step_documents_and_keeps_every_step(make_version_2, tmp_path):
    db.create_database(tmp_path / "new.db", "חדשה")
    new, old = db.connect(tmp_path / "new.db"), db.connect(make_version_2)
    try:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 2
        task = old.execute("INSERT INTO task (title, status_id, created_at, updated_at) VALUES ('מ', (SELECT MIN(id) FROM status), 'x', 'x')").lastrowid
        old.execute("INSERT INTO task_step (task_id, position, title, done) VALUES (?, 1, 'שלב', 1)", (task,))
        old.commit()
        assert db.upgrade(old) is True
        assert tuple(old.execute("SELECT position, title, done FROM task_step").fetchone()) == (1, "שלב", 1)
        assert old.execute("SELECT COUNT(*) FROM step_document").fetchone()[0] == 0
        assert documents_shape(old) == documents_shape(new)
        assert old.execute("PRAGMA foreign_key_check").fetchall() == []
        assert old.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
    finally:
        old.close()
        new.close()


def test_upgrading_version_3_adds_the_catalog_type_and_every_old_step_stays_a_step(make_version_3, tmp_path):
    db.create_database(tmp_path / "new.db", "חדשה")
    new, old = db.connect(tmp_path / "new.db"), db.connect(make_version_3)
    try:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 3
        old.execute("INSERT INTO task_type (name, sort) VALUES ('רכש', 7)")
        old.execute("INSERT INTO task_step (task_id, position, title, done) VALUES (?, 1, 'שלב', 1)", (add_task(old),))
        old.commit()
        assert db.upgrade(old) is True
        assert tuple(old.execute("SELECT title, done, kind, ref FROM task_step").fetchone()) == ("שלב", 1, "step", "")
        types = [tuple(r) for r in old.execute("SELECT name, catalog, sort FROM task_type ORDER BY sort")]
        assert types[:2] == [("רכש", "", 7), ("ניהול פרויקט", "engineering_project", 8)]  # added at the end
        assert [t[0] for t in types[2:]] == [n for n in db.DEFAULT_TASK_TYPES if n not in ("רכש", "ניהול פרויקט")]
        assert catalog_shape(old) == catalog_shape(new)
        assert old.execute("PRAGMA foreign_key_check").fetchall() == []
        assert old.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        old.close()
        new.close()


def test_a_type_that_already_has_the_name_offers_the_catalog_and_is_not_repeated(make_version_3):
    conn = db.connect(make_version_3)
    try:
        conn.execute("INSERT INTO task_type (name, sort, archived) VALUES ('ניהול פרויקט', 3, 1)")
        conn.commit()
        db.upgrade(conn)
        types = [tuple(r) for r in conn.execute("SELECT name, catalog, sort, archived FROM task_type")]
        assert types[0] == ("ניהול פרויקט", "engineering_project", 3, 1)  # kept as the owner left it, archived too
        assert [t[0] for t in types].count("ניהול פרויקט") == 1
    finally:
        conn.close()


VERSION_4_TYPES = (  # the list the program made when it was at version 4 (before the owner's list of 12)
    ("משימה כללית", ""), ("מחקר ופיתוח", ""), ("ניהול ניסויים", ""), ("פיתוח הנדסי", ""), ("מחקר חישובי", ""),
    ("רכש", ""), ("תחזוקה", ""), ("מנהלה", ""), ("תיעוד ודוחות", ""), ("משימה אישית", ""),
    ("פרויקט הנדסי", "engineering_project"),
)  # fmt: skip


@pytest.fixture
def make_version_4(make_version_3):
    """The path of a version-4 database as the program wrote it at version 4: the version-3 one, the version-4
    columns and that program's list of task types (so it stays version 4 whatever the types become)."""
    conn = sqlite3.connect(make_version_3)
    for statement in db._UPGRADES[4][:3]:  # the three ALTER TABLE statements; the type statements follow them
        conn.execute(statement)
    conn.executemany(
        "INSERT INTO task_type (name, sort, catalog) VALUES (?, ?, ?)",
        [(name, i, key) for i, (name, key) in enumerate(VERSION_4_TYPES, 1)],
    )
    conn.execute("PRAGMA user_version = 4")
    conn.commit()
    conn.close()
    return make_version_3


def test_upgrading_version_4_adds_the_owners_types_at_the_end_and_changes_nothing_old(make_version_4):
    conn = db.connect(make_version_4)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        conn.execute("UPDATE task_type SET archived = 1 WHERE name = 'רכש'")  # the owner's own choice
        conn.execute("UPDATE task_type SET name = 'אחזקה שוטפת' WHERE name = 'תחזוקה'")  # and a rename
        task = add_task(conn)
        conn.execute("UPDATE task SET type_id = (SELECT id FROM task_type WHERE name = 'אחזקה שוטפת') WHERE id = ?", (task,))
        conn.commit()
        assert db.upgrade(conn) is True
        types = [tuple(r) for r in conn.execute("SELECT name, catalog, sort, archived FROM task_type ORDER BY sort")]
        old = [(n, c, i, int(n == "רכש")) for i, (n, c) in enumerate(VERSION_4_TYPES, 1)]
        old[6] = ("אחזקה שוטפת", "", 7, 0)
        assert types[:11] == old  # nothing old was renamed back, removed, moved or un-archived
        assert [t[0] for t in types[11:]] == ["ניהול פרויקט", "בחינה", "ביקורת", "מכרז", "אחזקה", "קביעת פגישה"]
        assert [t[1] for t in types[11:]] == ["engineering_project", "", "", "", "", ""]
        assert types[10][1] == "engineering_project"  # the old engineering type keeps its guide too
        assert [t[2] for t in types] == list(range(1, len(types) + 1)) and not any(t[3] for t in types[11:])
        assert conn.execute("SELECT name FROM task_type WHERE id = (SELECT type_id FROM task WHERE id = ?)", (task,)).fetchone()[0] == "אחזקה שוטפת"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
        assert db.upgrade(conn) is False  # nothing more to do the second time
        assert conn.execute("SELECT COUNT(*) FROM task_type").fetchone()[0] == len(types)
    finally:
        conn.close()


def test_every_default_type_is_in_a_workspace_upgraded_from_version_4_and_in_a_new_one(make_version_4, conn):
    old = db.connect(make_version_4)
    try:
        db.upgrade(old)
        upgraded = {r[0] for r in old.execute("SELECT name FROM task_type")}
    finally:
        old.close()
    assert set(db.DEFAULT_TASK_TYPES) <= upgraded
    assert [r[0] for r in conn.execute("SELECT name FROM task_type ORDER BY sort")] == list(db.DEFAULT_TASK_TYPES)


@pytest.fixture
def make_version_5(make_version_4):
    """The path of a version-5 database: the version-4 one plus what version 5 added (the owner's 12 task types)."""
    conn = sqlite3.connect(make_version_4)
    for statement in db._UPGRADES[5]:
        conn.execute(*statement)
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    conn.close()
    return make_version_4


def table_shapes(conn):
    """Every table as an upgrade must reproduce it: columns (with types, NOT NULL, defaults), keys and indexes. The
    order of the columns is not compared: a column that was added in the middle of the new schema (the enterer of a
    task) is added at the end of an upgraded one."""
    tables = [r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {
        table: (
            sorted((r["name"], r["type"], r["notnull"], r["dflt_value"]) for r in conn.execute(f"PRAGMA table_info({table})")),
            {(r["from"], r["table"], r["on_delete"]) for r in conn.execute(f"PRAGMA foreign_key_list({table})")},
            {r["name"] for r in conn.execute(f"PRAGMA index_list({table})")},
        )
        for table in tables
    }


def test_upgrading_version_5_gives_the_schema_of_a_new_one_and_keeps_every_row(make_version_5, tmp_path):
    db.create_database(tmp_path / "new.db", "חדשה")
    new, old = db.connect(tmp_path / "new.db"), db.connect(make_version_5)
    try:
        person = old.execute("INSERT INTO person (name) VALUES ('דנה')").lastrowid
        task = add_task(old)
        step = old.execute("INSERT INTO task_step (task_id, position, title, done) VALUES (?, 1, 'שלב', 1)", (task,)).lastrowid
        old.execute("INSERT INTO task_type_step (type_id, position, title) VALUES (1, 1, 'שלב ברירת מחדל')")
        old.commit()
        assert old.execute("PRAGMA user_version").fetchone()[0] == 5
        assert db.upgrade(old) is True
        assert old.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
        assert table_shapes(old) == table_shapes(new)  # the same columns, keys and indexes
        row = old.execute("SELECT * FROM person WHERE id = ?", (person,)).fetchone()
        assert (row["name"], row["issuer_rank"], row["unit_id"], row["role"], row["code_hash"]) == ("דנה", None, None, None, "")
        row = old.execute("SELECT * FROM task WHERE id = ?", (task,)).fetchone()
        assert (row["recurrence_every"], row["recurrence_unit"]) == (None, None)
        row = old.execute("SELECT * FROM task_step WHERE id = ?", (step,)).fetchone()
        assert (row["title"], row["done"], row["due_date"], row["done_date"], row["type_step_id"]) == ("שלב", 1, None, None, None)
        row = old.execute("SELECT * FROM task_type_step").fetchone()
        assert (row["title"], row["mode"], row["folder_name"]) == ("שלב ברירת מחדל", "auto", "")
        recurring = old.execute("SELECT name, kind, sort FROM status WHERE recurring = 1").fetchall()
        assert [tuple(r) for r in recurring] == [("מחזורי", "in_progress", 7)]  # the one recurring status of a new workspace
        assert old.execute("PRAGMA foreign_key_check").fetchall() == []
        assert old.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.upgrade(old) is False
    finally:
        old.close()
        new.close()


def test_upgrading_gives_the_rank_to_urgency_rules_that_are_still_the_old_defaults_and_leaves_changed_ones(
    make_version_5, tmp_path
):
    import json
    import shutil

    from manager_ist import logic

    old_defaults = ["overdue", "priority", "overdue_days", "days_left"]
    changed = ["priority", "overdue"]
    results = {}
    for name, stored in (("defaults", old_defaults), ("changed", changed), ("none", None)):
        copy = tmp_path / f"{name}.db"
        shutil.copy(make_version_5, copy)
        conn = db.connect(copy)
        try:
            conn.execute("DELETE FROM setting WHERE key = 'urgency_rules'")
            if stored is not None:
                conn.execute("INSERT INTO setting (key, value) VALUES ('urgency_rules', ?)", (json.dumps(stored),))
            conn.commit()
            db.upgrade(conn)
            row = conn.execute("SELECT value FROM setting WHERE key = 'urgency_rules'").fetchone()
            results[name] = json.loads(row[0]) if row else None
        finally:
            conn.close()
    assert results == {"defaults": logic.DEFAULT_URGENCY, "changed": changed, "none": None}
    assert "issuer_rank" in logic.DEFAULT_URGENCY and "issuer_rank" not in old_defaults


def test_upgrading_does_not_add_a_recurring_status_when_the_name_is_taken(make_version_5):
    old = db.connect(make_version_5)
    try:
        old.execute("INSERT INTO status (name, sort, kind) VALUES ('מחזורי', 9, 'blocked')")
        old.commit()
        db.upgrade(old)
        rows = old.execute("SELECT kind, recurring FROM status WHERE name = 'מחזורי'").fetchall()
        assert [tuple(r) for r in rows] == [("blocked", 0)]  # the owner's own status is left as it was
    finally:
        old.close()


@pytest.mark.parametrize("made", ["new", "upgraded"])
def test_the_version_6_columns_refuse_what_they_must(made, conn, make_version_5):
    target = conn if made == "new" else db.connect(make_version_5)
    try:
        db.upgrade(target)
        task = add_task(target)
        step = target.execute("INSERT INTO task_step (task_id, position, title) VALUES (?, 1, 'שלב')", (task,)).lastrowid
        unit = target.execute("INSERT INTO org_unit (name, sort) VALUES ('ענף', 1)").lastrowid
        person = target.execute("INSERT INTO person (name) VALUES ('אדם')").lastrowid
        target.execute("UPDATE task SET recurrence_every = 2, recurrence_unit = 'month' WHERE id = ?", (task,))  # fine
        target.execute("UPDATE task_step SET due_date = '2026-07-01' WHERE id = ?", (step,))  # fine
        target.execute("UPDATE person SET unit_id = ?, role = 'team_head', code_hash = 'x', issuer_rank = 1 WHERE id = ?", (unit, person))
        for statement, values in (
            ("UPDATE task SET recurrence_every = 0 WHERE id = ?", (task,)),  # a cycle is at least one unit
            ("UPDATE task SET recurrence_unit = 'year' WHERE id = ?", (task,)),
            ("UPDATE task SET recurrence_unit = NULL WHERE id = ?", (task,)),  # both or neither
            ("UPDATE task_step SET due_date = 'מחר' WHERE id = ?", (step,)),
            ("UPDATE task_step SET done_date = '2026-07-01' WHERE id = ?", (step,)),  # only a done step has a day
            ("UPDATE person SET role = 'king' WHERE id = ?", (person,)),
            ("UPDATE person SET issuer_rank = 0 WHERE id = ?", (person,)),
            ("UPDATE person SET unit_id = 999 WHERE id = ?", (person,)),  # no such unit
            ("INSERT INTO person (name, role) VALUES ('בלי יחידה', 'member')", ()),  # a role needs a unit
            ("INSERT INTO person (name, code_hash) VALUES ('בלי תפקיד', 'x')", ()),  # a code needs a role
            ("INSERT INTO org_unit (parent_id, name, sort) VALUES (?, 'ענף', 2)", (unit,)),  # unique among siblings: fine below
            ("INSERT INTO org_unit (name, sort) VALUES ('  ', 3)", ()),
            ("INSERT INTO task_type_step (type_id, position, title, mode) VALUES (1, 1, 'ש', 'maybe')", ()),
            ("INSERT INTO type_step_format (type_step_id, position, rel_path) VALUES (999, 1, 'a.docx')", ()),
        ):
            if statement.startswith("INSERT INTO org_unit (parent_id"):
                target.execute(statement, values)  # the same name under another parent is allowed
                with pytest.raises(sqlite3.IntegrityError):
                    target.execute(statement, values)  # but not twice under the same one
                continue
            with pytest.raises(sqlite3.IntegrityError):
                target.execute(statement, values)
        target.execute("UPDATE task_step SET done = 1, done_date = '2026-07-02' WHERE id = ?", (step,))  # a done step has a day
        with pytest.raises(sqlite3.IntegrityError):  # a unit with people or units under it is not deleted by a stray DELETE
            target.execute("DELETE FROM org_unit WHERE id = ?", (unit,))
    finally:
        if target is not conn:
            target.close()


@pytest.mark.parametrize("made", ["new", "upgraded"])
def test_a_step_made_from_a_default_step_keeps_a_link_that_is_cut_when_that_step_goes(made, conn, make_version_5):
    target = conn if made == "new" else db.connect(make_version_5)
    try:
        db.upgrade(target)
        task = add_task(target)
        default = target.execute("INSERT INTO task_type_step (type_id, position, title) VALUES (1, 1, 'ש')").lastrowid
        step = target.execute(
            "INSERT INTO task_step (task_id, position, title, type_step_id) VALUES (?, 1, 'שלב', ?)", (task, default)
        ).lastrowid
        with pytest.raises(sqlite3.IntegrityError):  # no such default step
            target.execute("INSERT INTO task_step (task_id, position, title, type_step_id) VALUES (?, 2, 'ת', 999)", (task,))
        target.execute("DELETE FROM task_type_step WHERE id = ?", (default,))
        row = target.execute("SELECT title, type_step_id FROM task_step WHERE id = ?", (step,)).fetchone()
        assert tuple(row) == ("שלב", None)  # the step stays, only its link goes
        assert target.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        if target is not conn:
            target.close()


def test_a_task_a_person_or_a_step_takes_its_order_and_formats_with_it(conn):
    task = add_task(conn)
    person = conn.execute("INSERT INTO person (name) VALUES ('אדם')").lastrowid
    conn.execute("INSERT INTO person_task_order (person_id, task_id, position) VALUES (?, ?, 1)", (person, task))
    with pytest.raises(sqlite3.IntegrityError):  # one place per task in a person's order
        conn.execute("INSERT INTO person_task_order (person_id, task_id, position) VALUES (?, ?, 2)", (person, task))
    step = conn.execute("INSERT INTO task_type_step (type_id, position, title) VALUES (1, 1, 'ש')").lastrowid
    conn.execute("INSERT INTO type_step_format (type_step_id, position, rel_path) VALUES (?, 1, 'סוג\\שלב\\a.docx')", (step,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO type_step_format (type_step_id, position, rel_path) VALUES (?, 2, 'סוג\\שלב\\a.docx')", (step,))
    conn.execute("DELETE FROM task WHERE id = ?", (task,))
    conn.execute("DELETE FROM task_type_step WHERE id = ?", (step,))
    assert conn.execute("SELECT COUNT(*) FROM person_task_order").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM type_step_format").fetchone()[0] == 0


@pytest.fixture
def make_version_6(make_version_5):
    """The path of a version-6 database: the version-5 one plus what version 6 added (so it stays version 6)."""
    conn = sqlite3.connect(make_version_5)
    for statement in db._UPGRADES[6]:
        conn.execute(*statement) if isinstance(statement, tuple) else conn.execute(statement)
    conn.execute("PRAGMA user_version = 6")
    conn.commit()
    conn.close()
    return make_version_5


def test_upgrading_version_6_adds_the_updates_and_keeps_every_row(make_version_6, tmp_path):
    db.create_database(tmp_path / "new.db", "חדשה")
    new, old = db.connect(tmp_path / "new.db"), db.connect(make_version_6)
    try:
        task = add_task(old)
        step = old.execute("INSERT INTO task_step (task_id, position, title, done) VALUES (?, 1, 'שלב', 1)", (task,)).lastrowid
        old.commit()
        assert old.execute("PRAGMA user_version").fetchone()[0] == 6
        assert "task_update" not in table_shapes(old)
        assert db.upgrade(old) is True
        assert old.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
        assert table_shapes(old) == table_shapes(new)  # the same columns, keys, delete rules and indexes
        assert table_shapes(old)["task_update"][2] == {"task_update_task", "task_update_step"}
        assert old.execute("SELECT COUNT(*) FROM task_update").fetchone()[0] == 0
        assert tuple(old.execute("SELECT task_id, title, done FROM task_step WHERE id = ?", (step,)).fetchone()) == (task, "שלב", 1)
        assert old.execute("PRAGMA foreign_key_check").fetchall() == []
        assert old.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.upgrade(old) is False
    finally:
        old.close()
        new.close()


@pytest.mark.parametrize("made", ["new", "upgraded"])
def test_an_update_refuses_what_it_must_and_follows_its_task_and_step(made, conn, make_version_6):
    target = conn if made == "new" else db.connect(make_version_6)
    try:
        db.upgrade(target)
        assert target.execute("PRAGMA foreign_keys").fetchone()[0] == 1  # without it nothing below would be enforced
        task, other = add_task(target), add_task(target)
        step = target.execute("INSERT INTO task_step (task_id, position, title) VALUES (?, 1, 'שלב')", (task,)).lastrowid
        insert = "INSERT INTO task_update (task_id, step_id, day, text, created_at) VALUES (?, ?, ?, ?, 'x')"
        target.execute(insert, (task, None, "2026-12-14", "על המשימה"))  # fine
        target.execute(insert, (task, step, "2027-01-01", "על השלב"))  # fine, a day to come too
        for values in (
            (999, None, "2026-12-14", "x"),  # no such task
            (None, None, "2026-12-14", "x"),  # an update of nothing
            (task, 999, "2026-12-14", "x"),  # no such step
            (task, None, "מחר", "x"),  # not a date
            (task, None, "2026-02-30", "x"),
            (task, None, None, "x"),  # a day is required
            (task, None, "2026-12-14", "  "),  # a text is required
            (task, None, "2026-12-14", None),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                target.execute(insert, values)
        with pytest.raises(sqlite3.IntegrityError):  # STRICT: a blob is not a text
            target.execute(insert, (task, None, "2026-12-14", b"\x00"))
        target.execute("DELETE FROM task_step WHERE id = ?", (step,))  # the update of a step stays, without the link
        assert [tuple(r) for r in target.execute("SELECT step_id, text FROM task_update ORDER BY id")] == [
            (None, "על המשימה"), (None, "על השלב")
        ]
        target.execute(insert, (other, None, "2026-12-14", "של האחרת"))
        target.execute("DELETE FROM task WHERE id = ?", (task,))  # the updates of a task go with it
        assert [r[0] for r in target.execute("SELECT text FROM task_update")] == ["של האחרת"]
        assert target.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        if target is not conn:
            target.close()


@pytest.mark.parametrize("made", ["new", "upgraded"])
def test_a_folder_is_never_done_and_a_step_has_a_known_kind(made, conn, make_version_3):
    target = conn if made == "new" else db.connect(make_version_3)
    try:
        db.upgrade(target)
        task = add_task(target)
        target.execute(
            "INSERT INTO task_step (task_id, position, title, kind, ref) VALUES (?, 1, 'תיקייה', 'folder', 'a/13')",
            (task,),
        )
        target.execute("INSERT INTO task_step (task_id, position, title, done) VALUES (?, 2, 'שלב', 1)", (task,))
        for statement in (
            "INSERT INTO task_step (task_id, position, title, done, kind) VALUES (?, 3, 'ת', 1, 'folder')",
            "INSERT INTO task_step (task_id, position, title, kind) VALUES (?, 3, 'ת', 'other')",
            "INSERT INTO task_step (task_id, position, title, kind) VALUES (?, 3, 'ת', NULL)",
            "INSERT INTO task_step (task_id, position, title, ref) VALUES (?, 3, 'ת', NULL)",
            "UPDATE task_step SET done = 1 WHERE task_id = ? AND kind = 'folder'",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                target.execute(statement, (task,))
        assert target.execute("SELECT COUNT(*) FROM task_step").fetchone()[0] == 2
    finally:
        if target is not conn:
            target.close()


def test_a_failure_in_the_last_step_of_a_chain_changes_nothing(version_1_folder, monkeypatch):
    conn = db.connect(version_1_folder / "workspace.db")
    try:
        last = db.USER_VERSION
        monkeypatch.setitem(db._UPGRADES, last, (*db._UPGRADES[last], "THIS IS NOT SQL"))  # the earlier steps ran
        with pytest.raises(sqlite3.Error):
            db.upgrade(conn)
        assert conn.in_transaction is False and conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert "enterer_id" not in schema_of(conn)[0]  # version 2 was rolled back too
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'step_document'").fetchall()
    finally:
        conn.close()


def test_an_upgraded_database_enforces_the_same_rules_as_a_new_one(make_version_2):
    conn = db.connect(make_version_2)
    try:
        db.upgrade(conn)
        task = conn.execute("INSERT INTO task (title, status_id, created_at, updated_at) VALUES ('מ', (SELECT MIN(id) FROM status), 'x', 'x')").lastrowid
        step = conn.execute("INSERT INTO task_step (task_id, position, title) VALUES (?, 1, 'שלב')", (task,)).lastrowid
        for statement, values in (
            ("INSERT INTO step_document (step_id, position, path) VALUES (?, 1, '  ')", (step,)),  # CHECK
            ("INSERT INTO step_document (step_id, position, path) VALUES (?, 1, X'4142')", (step,)),  # STRICT: a blob is not text
            ("INSERT INTO step_document (step_id, position, path) VALUES (999, 1, 'C:/a')", ()),  # no such step
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(statement, values)
    finally:
        conn.close()


def test_a_step_document_needs_a_step_and_a_location_and_goes_with_its_step(conn):
    task = conn.execute("INSERT INTO task (title, status_id, created_at, updated_at) VALUES ('מ', (SELECT MIN(id) FROM status), 'x', 'x')").lastrowid
    step = conn.execute("INSERT INTO task_step (task_id, position, title) VALUES (?, 1, 'שלב')", (task,)).lastrowid
    with pytest.raises(sqlite3.IntegrityError):  # no such step
        conn.execute("INSERT INTO step_document (step_id, position, path) VALUES (999, 1, 'C:/a')")
    with pytest.raises(sqlite3.IntegrityError):  # a blank location
        conn.execute("INSERT INTO step_document (step_id, position, path) VALUES (?, 1, '  ')", (step,))
    with pytest.raises(sqlite3.IntegrityError):  # no location, no step
        conn.execute("INSERT INTO step_document (step_id, position, path) VALUES (?, 1, NULL)", (step,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO step_document (step_id, position, path) VALUES (NULL, 1, 'C:/a')")
    conn.execute("INSERT INTO step_document (step_id, position, path) VALUES (?, 1, 'C:/a')", (step,))
    conn.execute("DELETE FROM task WHERE id = ?", (task,))  # the task, its steps and their documents go together
    assert conn.execute("SELECT COUNT(*) FROM step_document").fetchone()[0] == 0


def test_upgrading_a_current_database_does_nothing_and_does_not_call_before(conn):
    called = []
    assert db.upgrade(conn, called.append) is False
    assert called == [] and conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
    assert conn.in_transaction is False


def test_before_runs_once_under_the_write_lock_and_sees_the_old_version(version_1_folder):
    path = version_1_folder / "workspace.db"
    conn = db.connect(path)
    seen = []

    def before(version):
        seen.append(version)
        other = sqlite3.connect(path, timeout=0)  # somebody else must not be able to write meanwhile
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
        finally:
            other.close()
        assert "enterer_id" not in schema_of(conn)[0]  # nothing has changed yet

    try:
        assert db.upgrade(conn, before) is True
        assert seen == [1]
    finally:
        conn.close()


def test_the_second_of_two_openers_finds_the_work_done_and_does_nothing(version_1_folder):
    """The version is read inside the write lock: the loser of a race is not told that the upgrade failed."""
    first, second = db.connect(version_1_folder / "workspace.db"), db.connect(version_1_folder / "workspace.db")
    called = []
    try:
        assert db.upgrade(first) is True
        assert db.upgrade(second, called.append) is False  # no "duplicate column name", no second copy
        assert called == [] and second.in_transaction is False
    finally:
        first.close()
        second.close()


def test_a_failing_before_changes_nothing(version_1_folder):
    conn = db.connect(version_1_folder / "workspace.db")

    def before(version):
        raise RuntimeError("no backup")

    try:
        with pytest.raises(RuntimeError):
            db.upgrade(conn, before)
        assert conn.in_transaction is False and conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert "enterer_id" not in schema_of(conn)[0]
    finally:
        conn.close()


def test_a_failing_upgrade_changes_nothing(version_1_folder, monkeypatch):
    conn = db.connect(version_1_folder / "workspace.db")
    try:
        steps = (*db._UPGRADES[2], "THIS IS NOT SQL")  # the column is added, then the last step fails
        monkeypatch.setitem(db._UPGRADES, 2, steps)
        with pytest.raises(sqlite3.Error):
            db.upgrade(conn)
        assert conn.in_transaction is False
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert "enterer_id" not in schema_of(conn)[0]  # rolled back, column and index
        assert "task_enterer" not in schema_of(conn)[2]
    finally:
        conn.close()
