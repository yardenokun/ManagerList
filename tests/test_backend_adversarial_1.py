"""Adversarial review (lens 1: spec and correctness) of db.py, repo.py, workspace.py and the logic they use.

Tests that FAIL against the current code each document one real defect (see the test docstrings). Tests that
pass are kept as regression guards for boundaries the engineer's own tests did not cover.
"""

import json
import os
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse

import pytest

from researchmanager import db, logic
from researchmanager import repo as repo_module
from researchmanager import workspace as workspace_module
from researchmanager.repo import UserError
from researchmanager.workspace import (
    DEFAULT_PREFS,
    add_recent,
    backup_now,
    check_workspace,
    create_workspace,
    list_backups,
    load_recents,
    open_workspace,
    remove_recent,
)


@pytest.fixture
def repo(ws):
    return ws.repo


def new_task(repo, title="משימה", participants=(), steps=(), **fields):
    return repo.save_task({"title": title, **fields}, list(participants), list(steps))


def status_id(repo, kind):
    return next(s["id"] for s in repo.list_items("status") if s["kind"] == kind)


def make_folder(tmp_path, name="ws") -> Path:
    workspace = create_workspace(str(tmp_path), name)
    workspace.close()
    return workspace.folder


# ======================================================================================================
# DEFECT: workspaces on a network share (UNC path) cannot be created or opened
# ======================================================================================================


def _loopback_unc(path: Path) -> str | None:
    """The same local folder through the administrative share \\\\localhost\\C$ (a real UNC path), if reachable."""
    drive, rest = os.path.splitdrive(str(path))
    if len(drive) != 2:
        return None
    unc = "\\\\localhost\\" + drive[0] + "$" + rest
    return unc if os.path.isdir(unc) else None


def test_unc_path_gives_sqlite_a_uri_without_a_host_authority(monkeypatch):
    """DEFECT: Path.as_uri() turns \\\\server\\share\\x into file://server/share/x. SQLite accepts only an empty
    authority or 'localhost' ('invalid uri authority: server'), so no workspace on a UNC share can ever be opened
    or created, although the launcher lets the user confirm the network-share warning and go on."""
    seen = []

    def spy(target, *args, **kwargs):
        seen.append(target)
        raise sqlite3.OperationalError("spy")

    monkeypatch.setattr(db.sqlite3, "connect", spy)
    with pytest.raises(sqlite3.OperationalError):
        db.connect(r"\\fileserver\lab\ws\workspace.db")
    assert urlparse(seen[0]).netloc == "", f"SQLite rejects a host in the URI authority: {seen[0]}"


def test_a_workspace_on_a_network_share_can_be_created_and_reopened(tmp_path):
    """DEFECT (same cause, real behaviour): creating fails with 'no permission or no free space', and a perfectly
    good workspace reached through a UNC path is reported as DAMAGED ('פגום', restore from backup)."""
    unc_parent = _loopback_unc(tmp_path)
    if unc_parent is None:
        pytest.skip("the administrative loopback share is not reachable on this machine")
    created = create_workspace(unc_parent, "רשת")
    created.close()
    reopened = open_workspace(unc_parent + "\\רשת")
    try:
        assert reopened.name == "רשת"
    finally:
        reopened.close()


def test_an_existing_workspace_reached_through_a_unc_path_opens(tmp_path):
    """DEFECT (same cause): a good workspace opened through \\\\host\\share is refused as 'damaged'."""
    make_folder(tmp_path, "מעבדה")
    unc_parent = _loopback_unc(tmp_path)
    if unc_parent is None:
        pytest.skip("the administrative loopback share is not reachable on this machine")
    check_workspace(unc_parent + "\\מעבדה")
    reopened = open_workspace(unc_parent + "\\מעבדה")
    try:
        assert reopened.name == "מעבדה"
    finally:
        reopened.close()


def test_mapped_drive_style_paths_keep_a_plain_drive_uri(monkeypatch):
    seen = []

    def spy(target, *args, **kwargs):
        seen.append(target)
        raise sqlite3.OperationalError("spy")

    monkeypatch.setattr(db.sqlite3, "connect", spy)
    with pytest.raises(sqlite3.OperationalError):
        db.connect("Z:\\מעבדה א\\100% #1\\workspace.db")
    uri = urlparse(seen[0])
    assert uri.netloc == "" and uri.query == "mode=rw"
    assert "%25" in uri.path and "%23" in uri.path and "%D7" in uri.path  # % # and Hebrew are percent-encoded


# ======================================================================================================
# DEFECT: a database that is merely locked is reported as damaged
# ======================================================================================================


def test_a_database_that_is_merely_locked_is_not_reported_as_damaged(tmp_path):
    """DEFECT: check_workspace maps every sqlite3.Error of the quick_check connection to 'the database is damaged,
    restore it from a backup'. A workspace held by another running instance (exclusive lock) gets that advice, and
    open_workspace's careful 'locked by another program' message can never be reached."""
    folder = make_folder(tmp_path)
    other = sqlite3.connect(folder / "workspace.db", isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(UserError) as error:
            check_workspace(str(folder))
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert "פגום" not in str(error.value)


# ======================================================================================================
# DEFECT: a failed creation leaves a half-made workspace in a pre-existing empty folder
# ======================================================================================================


def test_failed_creation_in_an_existing_empty_folder_leaves_it_empty(tmp_path, monkeypatch):
    """DEFECT: the cleanup only removes a folder that create_workspace itself made. When the failure happens after
    workspace.db was renamed into place (here: the first connect), an existing empty folder keeps workspace.db and
    backups/, the user was told 'cannot create', and a retry is refused as 'not an empty folder'."""
    (tmp_path / "ws").mkdir()

    def broken_connect(path):
        raise sqlite3.OperationalError("boom")

    monkeypatch.setattr(db, "connect", broken_connect)
    with pytest.raises(UserError):
        create_workspace(str(tmp_path), "ws")
    monkeypatch.undo()
    assert list((tmp_path / "ws").iterdir()) == []
    created = create_workspace(str(tmp_path), "ws")  # the retry must work
    created.close()


# ======================================================================================================
# DEFECT: retention can delete the backup that was just made
# ======================================================================================================


def test_the_backup_just_made_is_never_deleted_by_its_own_retention_pass(ws):
    """DEFECT: 'newest' is decided by file name only. With ten backups whose names lie in the future (the clock was
    wrong once, or DST moved back) the backup created now sorts last, is deleted immediately and backup_now returns
    the path of a file that does not exist - the session's changes are not protected."""
    ws.backup_dir.mkdir(exist_ok=True)
    for i in range(10):
        (ws.backup_dir / f"workspace-30000101-00000{i}.db").write_bytes(b"x")
    ws.repo.add_item("branch", "שינוי")
    made = backup_now(ws)
    assert made.exists()
    assert len(list_backups(ws)) == 10


# ======================================================================================================
# DEFECT: workspace.json values of the wrong type survive below the top level
# ======================================================================================================


def test_workbook_state_values_of_the_wrong_type_are_ignored(tmp_path):
    """DEFECT: only the three top-level keys are type-checked; the nested workbook state is merged blindly, so
    signature=5 / refreshed_at=None / stale='no' (any hand-edited or foreign file) reach excel.py and the UI."""
    folder = make_folder(tmp_path)
    (folder / "workspace.json").write_text(
        json.dumps({"workbook": {"signature": 5, "refreshed_at": None, "stale": "no"}}), encoding="utf-8"
    )
    ws = open_workspace(str(folder))
    try:
        assert ws.prefs["workbook"] == DEFAULT_PREFS["workbook"]
    finally:
        ws.close()


def test_task_columns_keep_only_text_keys(tmp_path):
    """DEFECT: task_columns=[['x'], {'a': 1}] is kept as is; the settings page builds set(task_columns) and dies
    with 'unhashable type' while the tasks page silently filters the same list."""
    folder = make_folder(tmp_path)
    (folder / "workspace.json").write_text(
        json.dumps({"task_columns": ["title", ["x"], {"a": 1}, 5, None]}), encoding="utf-8"
    )
    ws = open_workspace(str(folder))
    try:
        assert all(isinstance(key, str) for key in ws.prefs["task_columns"])
    finally:
        ws.close()


# ======================================================================================================
# DEFECT (logic.py): a date followed by garbage is accepted
# ======================================================================================================


@pytest.mark.parametrize("text", ["2026-05-01 xyz", "2026-05-01 בערך", "2026-05-01Tgarbage", "2026-05-01 25:99"])
def test_a_date_followed_by_garbage_is_not_a_date(repo, text):
    """DEFECT: parse_date's pattern '(?:[T ].*)?$' accepts ANYTHING after a space or 'T', so save_task (and the
    Excel import that relies on it) silently stores 2026-05-01 for cells such as '2026-05-01 בערך'."""
    assert logic.parse_date(text) is None
    with pytest.raises(UserError):
        new_task(repo, current_due=text)


@pytest.mark.parametrize("text", ["2026-05-01 12:30:00", "2026-05-01T12:30:00", "2026-05-01T12:30"])
def test_a_date_with_a_real_time_part_is_still_accepted(repo, text):
    tid = new_task(repo, current_due=text)
    assert repo.get_task(tid)["current_due"] == "2026-05-01"


# ======================================================================================================
# Passing guards: dates
# ======================================================================================================


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("2024-02-29", "2024-02-29"),  # leap day
        ("29/02/2024", "2024-02-29"),
        ("29.2.2000", "2000-02-29"),  # 2000 is a leap year
        ("30/04/2026", "2026-04-30"),
        ("31-12-2026", "2026-12-31"),
        ("01/02/2026", "2026-02-01"),  # dd/MM, never MM/dd
        ("2026-1-5", "2026-01-05"),
        ("  2026-05-01  ", "2026-05-01"),
    ],
)
def test_date_formats_and_month_ends_are_normalised(repo, given, stored):
    tid = new_task(repo, current_due=given, received_date=given)
    task = repo.get_task(tid)
    assert task["current_due"] == stored and task["received_date"] == stored


@pytest.mark.parametrize(
    "bad",
    ["29/02/2100", "29/02/2025", "2025-02-29", "31/04/2026", "2026-06-31", "01/13/2026", "0/1/2026", "00/00/0000"],
)
def test_impossible_dates_are_refused_and_nothing_is_stored(repo, bad):
    with pytest.raises(UserError) as error:
        new_task(repo, current_due=bad)
    assert "התאריך אינו תקין" in str(error.value)
    assert repo.all_tasks(date(2026, 1, 1)) == []


def test_days_left_across_a_leap_day(repo):
    new_task(repo, current_due="2024-03-01")
    new_task(repo, current_due="2025-03-01")
    leap, normal = repo.all_tasks(date(2024, 2, 28)), repo.all_tasks(date(2025, 2, 28))
    assert leap[0].days_left == 2 and normal[1].days_left == 1


# ======================================================================================================
# Passing guards: atomicity (a failure in the middle of a compound write leaves no trace)
# ======================================================================================================

BAD_TEXT = "x\ud800"  # a lone surrogate cannot be encoded by SQLite: the failure happens after earlier rows were written


def test_a_failure_while_inserting_the_steps_leaves_no_task_behind(repo):
    notified = []
    repo.on_change = lambda: notified.append(1)
    person = repo.add_person("דנה")
    notified.clear()
    with pytest.raises(UnicodeEncodeError):
        new_task(repo, participants=[person], steps=[{"title": "ok"}, {"title": BAD_TEXT}], current_due="2026-05-01")
    assert repo.all_tasks(date(2026, 1, 1)) == []
    assert repo.conn.execute("SELECT COUNT(*) FROM task_person").fetchone()[0] == 0
    assert repo.conn.execute("SELECT COUNT(*) FROM task_step").fetchone()[0] == 0
    assert notified == [] and not repo.conn.in_transaction
    assert repo.add_item("branch", "אחרי הכשל") > 0  # the connection is still usable


def test_a_failure_while_replacing_steps_keeps_the_old_task_exactly(repo):
    a, b = repo.add_person("א"), repo.add_person("ב")
    tid = new_task(repo, "מקורית", participants=[a], steps=[{"title": "s1", "done": True}], current_due="2026-05-01")
    before = repo.get_task(tid)
    with pytest.raises(UnicodeEncodeError):
        repo.save_task(
            {"id": tid, "title": "חדשה", "current_due": "2026-09-09"}, [b], [{"title": "n1"}, {"title": BAD_TEXT}]
        )
    assert repo.get_task(tid) == before


def test_a_failure_while_replacing_default_steps_keeps_the_old_list(repo):
    type_id = next(t["id"] for t in repo.list_items("task_type") if t["name"] == "ניהול ניסויים")
    before = repo.type_steps(type_id)
    with pytest.raises(UnicodeEncodeError):
        repo.set_type_steps(type_id, ["חדש", BAD_TEXT])
    assert repo.type_steps(type_id) == before and not repo.dirty


def test_a_failure_inside_transaction_rolls_back_every_earlier_call(repo):
    notified = []
    repo.on_change = lambda: notified.append(1)
    with pytest.raises(UnicodeEncodeError), repo.transaction():
        repo.add_item("branch", "ענף")
        subject = repo.add_item("subject", "נושא")
        repo.add_subtopic(subject, "תת")
        new_task(repo, "משימה", steps=[{"title": BAD_TEXT}])
    assert repo.list_items("branch", include_archived=True) == []
    assert repo.list_items("subject", include_archived=True) == []
    assert repo.list_subtopics(include_archived=True) == []
    assert repo.all_tasks(date(2026, 1, 1)) == [] and notified == [] and not repo.dirty


def test_a_caught_user_error_inside_a_transaction_keeps_the_rest(repo):
    """The Excel import skips a bad row and goes on: one refused call must not poison the transaction."""
    with repo.transaction():
        repo.add_item("branch", "א")
        with pytest.raises(UserError):
            repo.add_item("branch", "א")
        repo.add_item("branch", "ב")
    assert [b["name"] for b in repo.list_items("branch")] == ["א", "ב"]


# ======================================================================================================
# Passing guards: lookups, people, ordering
# ======================================================================================================


def test_blank_and_whitespace_names_are_refused_everywhere(repo):
    for blank in ("", "   ", "\t\n", "\u00a0", "\u3000", None):
        for table in repo_module.LOOKUPS:
            kwargs = {"kind": "done"} if table == "status" else {}
            with pytest.raises(UserError):
                repo.add_item(table, blank, **kwargs)
        with pytest.raises(UserError):
            repo.add_person(blank)
    assert repo.list_people(include_archived=True) == []


def test_names_are_trimmed_before_the_duplicate_check(repo):
    repo.add_item("branch", "ענף א")
    for variant in ("  ענף א", "ענף א\t", "\u00a0ענף א\u00a0"):
        with pytest.raises(UserError) as error:
            repo.add_item("branch", variant)
        assert str(error.value) == "שם זה כבר קיים"


def test_renaming_to_the_same_name_in_another_case_is_allowed(repo):
    item = repo.add_item("department", "Lab")
    repo.update_item("department", item, name="LAB")
    assert repo.list_items("department")[0]["name"] == "LAB"
    other = repo.add_item("department", "Other")
    with pytest.raises(UserError):
        repo.update_item("department", other, name="lab")
    assert repo.list_items("department")[1]["name"] == "Other"


def test_people_sort_hebrew_final_letters_niqqud_and_ties(repo):
    for name in ("דנה", "דן", "דֵּנִי", "דני", "אבי", "בני"):
        try:
            repo.add_person(name)
        except UserError:
            pass
    names = [p["name"] for p in repo.list_people()]
    assert names[:2] == ["אבי", "בני"]
    assert names.index("דן") < names.index("דנה") < names.index("דני")


def test_move_item_matches_a_plain_list_model(repo):
    """Random adds, archives and moves against a model: the order of the others never changes and the stored
    sort values are always exactly 1..n after a move."""
    rng = random.Random(7)
    model = [row["id"] for row in repo.list_items("priority")]  # the four default priorities
    archived: dict[int, bool] = {item: False for item in model}
    for step in range(120):
        action = rng.choice(("add", "add", "move", "move", "move", "archive"))
        if action == "add" or not model:
            item = repo.add_item("priority", f"p{step}")
            model.append(item)
            archived[item] = False
        elif action == "archive":
            item = rng.choice(model)
            archived[item] = not archived[item]
            repo.set_archived("priority", item, archived[item])
        else:
            item, delta = rng.choice(model), rng.choice((-1, 1))
            peers = [i for i in model if archived[i] == archived[item]]
            target = peers.index(item) + delta
            repo.move_item("priority", item, delta)
            moved = 0 <= target < len(peers)
            if moved:
                a, b = model.index(item), model.index(peers[target])
                model[a], model[b] = model[b], model[a]
        listed = repo.list_items("priority", include_archived=True)
        assert [row["id"] for row in listed] == model
        if action == "move" and moved:
            assert [row["sort"] for row in listed] == list(range(1, len(model) + 1))


def test_subtopics_are_moved_inside_their_own_subject_only(repo):
    s1, s2 = repo.add_item("subject", "א"), repo.add_item("subject", "ב")
    a = [repo.add_subtopic(s1, f"a{i}") for i in range(3)]
    b = [repo.add_subtopic(s2, f"b{i}") for i in range(3)]
    repo.move_subtopic(a[2], -1)
    repo.move_subtopic(b[0], -1)  # already first: no-op
    assert [s["id"] for s in repo.list_subtopics(s1)] == [a[0], a[2], a[1]]
    assert [s["id"] for s in repo.list_subtopics(s2)] == b


def test_find_task_ids_ignores_niqqud_final_letters_case_and_date_format(repo):
    person = repo.add_person("דנה")
    tid = new_task(repo, "בדיקת שָׁלוֹם  ALPHA", responsible_id=person, current_due="2026-03-05")
    assert repo.find_task_ids("בדיקת שלום alpha", person, "05/03/2026") == [tid]
    assert repo.find_task_ids("בדיקת שלום alpha", person, date(2026, 3, 5)) == [tid]
    assert repo.find_task_ids("בדיקת שלום alpha", None, "2026-03-05") == []
    assert repo.find_task_ids("בדיקת שלום alpha", person, None) == []
    assert repo.find_task_ids("בדיקת שלום alpha", person, "2026-03-06") == []


def test_very_long_titles_and_notes_round_trip(repo):
    title = ("כותרת ארוכה מאוד " * 8000).strip()
    notes = "הערה\n" * 50_000
    tid = new_task(repo, title, notes=notes, description="\n")
    task = repo.get_task(tid)
    assert task["title"] == title and task["notes"] == notes and task["description"] == "\n"
    assert repo.all_tasks(date(2026, 1, 1))[0].title == title


def test_original_due_survives_a_long_edit_history(repo):
    tid = new_task(repo, current_due="2026-03-01")
    for due in ("2026-03-15", None, "2026-04-01", "", "2026-05-01"):
        task = repo.get_task(tid)
        task["current_due"], task["original_due"] = due, None
        repo.save_task(task, [], [])
    assert repo.get_task(tid)["original_due"] == "2026-03-01"
    assert repo.get_task(tid)["current_due"] == "2026-05-01"


# ======================================================================================================
# Passing guard: all_tasks against an independent oracle at scale, around a leap day
# ======================================================================================================


def test_all_tasks_agree_with_the_logic_functions_for_random_data(repo):
    rng = random.Random(11)
    today = date(2024, 2, 27)
    statuses = repo.list_items("status")
    priorities = [None, *[p["id"] for p in repo.list_items("priority")]]
    people = [repo.add_person(f"אדם {i}") for i in range(6)]
    expected = {}
    with repo.transaction():
        for i in range(400):
            status = rng.choice(statuses)
            due = None if rng.random() < 0.2 else today + timedelta(days=rng.randint(-40, 40))
            steps = [{"title": f"s{j}", "done": rng.random() < 0.5} for j in range(rng.choice((0, 0, 3, 5)))]
            tid = new_task(
                repo,
                f"משימה {i}",
                steps=steps,
                status_id=status["id"],
                current_due=due.isoformat() if due else None,
                priority_id=rng.choice(priorities),
                responsible_id=rng.choice([None, *people]),
            )
            expected[tid] = (status, due, steps)
    rows = repo.all_tasks(today)
    assert [r.id for r in rows] == sorted(expected)
    for row in rows:
        status, due, steps = expected[row.id]
        done = sum(1 for s in steps if s["done"])
        assert (row.steps_done, row.steps_total) == (done, len(steps))
        assert row.progress == logic.progress(done, len(steps), status["kind"])
        assert row.status_kind == status["kind"] and row.status_rank == status["sort"]
        assert row.deadline == logic.deadline_state(due, status["kind"], today, 3)
        closed = status["kind"] in logic.CLOSED_KINDS
        assert row.days_left == (None if closed or due is None else (due - today).days)
        assert row.responsible_name == (
            repo.conn.execute("SELECT name FROM person WHERE id = ?", (row.responsible_id,)).fetchone()[0]
            if row.responsible_id
            else ""
        )
    assert repo.all_tasks(today, warn_days=0) != rows or all(r.deadline != "soon" or r.days_left == 0 for r in rows)


# ======================================================================================================
# Passing guards: workspace creation names, recents, backups, restore
# ======================================================================================================


@pytest.mark.parametrize(
    "name",
    ["con", "CON.txt", "Com9", "lpt1 ", " nul", "aux .log", "Prn", "COM1.tar.gz", "a.", "...", "x|y", "a\x07b", "q?"],
)
def test_more_unusable_folder_names_are_refused(tmp_path, name):
    with pytest.raises(UserError):
        create_workspace(str(tmp_path), name)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["COM10", "LPT0", "console", "nul2", "a b", "ענף (א) - 2026", "x.y.z", "שָׁלוֹם"])
def test_names_that_only_resemble_unusable_ones_are_accepted(tmp_path, name):
    created = create_workspace(str(tmp_path), name)
    created.close()
    assert (tmp_path / name.strip() / "workspace.db").is_file()


def test_path_length_boundary_is_exact(tmp_path):
    room = 200 - len(str(tmp_path / "x")) + 1
    fits, too_long = "ב" * room, "ב" * (room + 1)
    assert len(str(tmp_path / fits)) == 200 and len(str(tmp_path / too_long)) == 201
    create_workspace(str(tmp_path), fits).close()
    with pytest.raises(UserError):
        create_workspace(str(tmp_path), too_long)
    assert [p.name for p in tmp_path.iterdir()] == [fits]


def test_recents_spellings_of_one_path_collapse_and_keep_the_latest_text(app_data):
    add_recent("ישן", "C:\\Labs\\Ws\\")
    add_recent("אחר", "D:\\Other")
    add_recent("חדש", "c:/LABS/ws")
    recents = load_recents()
    assert [r["path"] for r in recents] == ["c:/LABS/ws", "D:\\Other"]
    assert recents[0]["name"] == "חדש"
    remove_recent("C:\\labs\\.\\ws")
    assert [r["path"] for r in load_recents()] == ["D:\\Other"]


def test_recents_are_stored_as_readable_hebrew(app_data):
    add_recent("מעבדה", "C:\\מחקר")
    text = (workspace_module.app_data_dir() / "app_settings.json").read_text(encoding="utf-8")
    assert "מעבדה" in text and "C:\\\\מחקר" in text


def test_a_backup_is_a_complete_workspace_that_can_be_opened_after_a_restore(ws, tmp_path):
    person = ws.repo.add_person("דנה")
    tid = new_task(ws.repo, "חשובה", participants=[person], steps=[{"title": "ש", "done": True}])
    made = backup_now(ws)
    restored = tmp_path / "restored"
    restored.mkdir()
    (restored / "workspace.db").write_bytes(made.read_bytes())
    check_workspace(str(restored))
    reopened = open_workspace(str(restored))
    try:
        assert reopened.name == ws.name
        assert reopened.repo.get_task(tid)["steps"][0]["done"] is True
        assert reopened.repo.list_people()[0]["name"] == "דנה"
    finally:
        reopened.close()


def test_a_new_workspace_writes_readable_default_preferences(tmp_path):
    folder = make_folder(tmp_path)
    raw = (folder / "workspace.json").read_text(encoding="utf-8")
    assert json.loads(raw) == DEFAULT_PREFS
    assert not (folder / "workspace.json.partial").exists()
    assert (folder / "backups").is_dir() and not (folder / "ResearchManager.xlsx").exists()


def test_check_workspace_leaves_no_side_files_next_to_a_good_database(tmp_path):
    folder = make_folder(tmp_path)
    before = sorted(p.name for p in folder.iterdir())
    check_workspace(str(folder))
    assert sorted(p.name for p in folder.iterdir()) == before


def test_closing_after_a_rolled_back_session_makes_no_backup(ws):
    with pytest.raises(UserError):
        ws.repo.add_item("branch", "")
    ws.repo.add_item("branch", "א")
    with pytest.raises(UserError):
        ws.repo.add_item("branch", "א")
    ws.repo.dirty = False
    ws.close()
    assert list_backups(ws) == []
