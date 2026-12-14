"""The updates of a task (schema 7, `Repo.add_update` and the three after it) and the steps that keep their identity
when a task is saved (`Repo.save_task`), which is what keeps an update with its step."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from manager_ist import db, workspace
from manager_ist import repo as repo_module
from manager_ist.repo import UPDATE_LIMIT, UserError
from manager_ist.workspace import check_new_workspace, open_restored, open_workspace, read_backup, restore_backup


@pytest.fixture
def repo(ws):
    return ws.repo


def new_task(repo, title="משימה", steps=(), **fields):
    return repo.save_task({"title": title, **fields}, [], list(steps))


def step_ids(repo, task_id):
    """The ids of the steps of the task, in display order."""
    return [s["id"] for s in repo.get_task(task_id)["steps"]]


def resave(repo, task_id, steps):
    """What the task dialog does: save the task as it was read, with these steps."""
    task = repo.get_task(task_id)
    repo.save_task(task, task["participants"], steps)


def errors(call, *args, **kwargs) -> str:
    """The Hebrew message of the UserError that the call must raise."""
    with pytest.raises(UserError) as error:
        call(*args, **kwargs)
    assert re.search("[\u0590-\u05ff]", str(error.value)), f"not Hebrew: {error.value!r}"
    return str(error.value)


def texts(repo, task_id):
    return [u["text"] for u in repo.task_updates(task_id)]


def updated_at(repo, task_id):
    return repo.get_task(task_id)["updated_at"]


# ------------------------------------------------------------------------------------------ the schema


def test_a_new_workspace_is_version_7_and_has_the_table_of_updates(ws):
    assert ws.conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION == 7
    assert [r[1] for r in ws.conn.execute("PRAGMA table_info(task_update)")] == [
        "id", "task_id", "step_id", "former_step", "day", "text", "created_at",
    ]  # fmt: skip
    assert ws.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1  # cascade and set null depend on it


# ------------------------------------------------------------------------------------------ adding and listing


def test_an_update_of_the_task_and_an_update_of_a_step_are_listed_with_what_they_belong_to(repo, monkeypatch):
    task = new_task(repo, steps=[{"title": "תכנון"}, {"title": "ביצוע"}])
    plan, run = step_ids(repo, task)
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-12-14T09:30:00")
    whole = repo.add_update(task, "  המשימה התחילה  ", "2026-12-10")
    on_step = repo.add_update(task, "הוזמן ציוד", "2026-12-11", step_id=run)
    assert repo.task_updates(task) == [
        {"id": on_step, "task_id": task, "step_id": run, "step": "ביצוע", "step_removed": False,
         "day": "2026-12-11", "text": "הוזמן ציוד", "created_at": "2026-12-14T09:30:00"},
        {"id": whole, "task_id": task, "step_id": None, "step": None, "step_removed": False,
         "day": "2026-12-10", "text": "המשימה התחילה", "created_at": "2026-12-14T09:30:00"},
    ]  # fmt: skip
    assert plan not in {u["step_id"] for u in repo.task_updates(task)}


def test_the_updates_are_listed_newest_day_first_and_the_newest_entered_first_within_a_day(repo):
    task = new_task(repo)
    for day, text in (("2026-12-05", "ב"), ("2026-12-09", "ג"), ("2026-12-05", "א"), ("2026-12-09", "ד"),
                      ("2026-11-30", "ה"), ("2026-12-09", "ו")):  # fmt: skip
        repo.add_update(task, text, day)
    assert texts(repo, task) == ["ו", "ד", "ג", "א", "ב", "ה"]
    repo.add_update(task, "מאוחר, על יום ישן", "2026-12-05")  # entered last, about an old day: still among its day
    assert texts(repo, task) == ["ו", "ד", "ג", "מאוחר, על יום ישן", "א", "ב", "ה"]


def test_the_updates_of_one_task_are_not_the_updates_of_another(repo):
    first, second = new_task(repo, "א"), new_task(repo, "ב")
    repo.add_update(first, "של א")
    repo.add_update(second, "של ב")
    assert texts(repo, first) == ["של א"] and texts(repo, second) == ["של ב"]
    assert repo.task_updates(999) == []  # a task that does not exist has none


def test_the_day_is_today_when_it_is_left_out(repo, monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return date(2026, 6, 15)

    monkeypatch.setattr(repo_module, "date", Today)
    task = new_task(repo)
    repo.add_update(task, "בלי תאריך")
    repo.add_update(task, "בלי תאריך, במפורש", None)
    assert [u["day"] for u in repo.task_updates(task)] == ["2026-06-15", "2026-06-15"]


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("2026-12-10", "2026-12-10"),
        (date(2026, 12, 10), "2026-12-10"),
        ("10/12/2026", "2026-12-10"),  # the forms the rest of the program accepts
        ("  2026-12-10 ", "2026-12-10"),
        ("2099-01-01", "2099-01-01"),  # a day that has not come yet is fine
    ],
)
def test_the_day_is_stored_as_an_iso_date(repo, given, stored):
    task = new_task(repo)
    repo.add_update(task, "עדכון", given)
    assert repo.task_updates(task)[0]["day"] == stored


@pytest.mark.parametrize("day", ["", "מחר", "2026-02-30", "31/02/2026", "2026-13-01", "0099-12-31", 5])
def test_a_day_that_is_not_a_date_is_refused_and_nothing_is_written(repo, day):
    task = new_task(repo)
    before = updated_at(repo, task)
    assert errors(repo.add_update, task, "עדכון", day) == "התאריך אינו תקין"
    assert repo.task_updates(task) == [] and updated_at(repo, task) == before


@pytest.mark.parametrize(
    "text",
    [
        "", "   ", "\n\t ", None,
        "\x00", "\x07\x1b",  # control characters
        "\u200b", "\ufeff", "\u200f\u200e\u202e",  # zero-width and direction marks (the format characters)
        "\u2028\u2029\u00a0\u3000",  # separators
        " \u200b\x00\u00a0\u200f ",  # all of them together, with ordinary spaces around
    ],
)  # fmt: skip
def test_an_update_that_shows_nothing_is_refused(repo, text):
    task = new_task(repo)
    assert errors(repo.add_update, task, text) == "יש לכתוב את העדכון"
    assert repo.task_updates(task) == []


def test_a_text_with_a_visible_character_is_kept_as_it_is_with_its_invisible_marks(repo):
    task = new_task(repo)
    marked = "\u200fעדכון: 5 ימים\u200e\u200b"  # a direction mark before, and two marks after, the visible text
    repo.add_update(task, f"  {marked}  ")
    repo.add_update(task, "\u200b.")  # a single visible character is enough
    assert texts(repo, task) == ["\u200b.", marked]


def test_an_update_may_be_long_but_not_longer_than_the_limit(repo):
    task = new_task(repo)
    assert UPDATE_LIMIT == 5000
    repo.add_update(task, "א" * 5000)
    repo.add_update(task, f"  {'ב' * 5000}\n  ")  # the spaces around the text do not count
    assert [len(t) for t in texts(repo, task)] == [5000, 5000]
    assert errors(repo.add_update, task, "ג" * 5001) == "העדכון ארוך מדי (עד 5,000 תווים)"
    assert len(repo.task_updates(task)) == 2


def test_the_lines_inside_an_update_are_kept(repo):
    task = new_task(repo)
    repo.add_update(task, "שורה ראשונה\n\nשורה שלישית, ו-Latin 'quote' \"x\" ; DROP TABLE task;")
    assert texts(repo, task) == ["שורה ראשונה\n\nשורה שלישית, ו-Latin 'quote' \"x\" ; DROP TABLE task;"]
    assert repo.conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 1


def test_an_update_needs_a_task_that_exists(repo):
    assert errors(repo.add_update, 999, "עדכון") == "המשימה לא נמצאה"
    assert repo.conn.execute("SELECT COUNT(*) FROM task_update").fetchone()[0] == 0


def test_an_update_of_a_step_needs_a_step_of_that_task_and_not_a_folder(repo):
    task = new_task(repo, "א", steps=[{"title": "שלב"}, {"title": "תיקייה", "kind": "folder", "ref": "x/1"}])
    other = new_task(repo, "ב", steps=[{"title": "שלב של אחרת"}])
    step, folder = step_ids(repo, task)
    (foreign,) = step_ids(repo, other)
    repo.add_update(task, "על השלב", step_id=step)
    for wrong in (foreign, folder, 999, 0, -1):
        assert errors(repo.add_update, task, "לא יתקבל", step_id=wrong) == "השלב אינו שייך למשימה הזו"
    assert texts(repo, task) == ["על השלב"] and texts(repo, other) == []


def test_adding_an_update_marks_the_task_as_changed_and_notifies_no_page(repo, monkeypatch):
    calls = []
    repo.on_change = lambda: calls.append(1)
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-01-01T08:00:00")
    task, other = new_task(repo, "א"), new_task(repo, "ב")
    calls.clear()
    monkeypatch.setattr(repo_module, "_now", lambda: "2031-02-03T04:05:06")
    repo.add_update(task, "עדכון")
    assert updated_at(repo, task) == "2031-02-03T04:05:06" and updated_at(repo, other) == "2026-01-01T08:00:00"
    assert calls == []  # no page and no part of the workbook shows an update: nothing is refreshed or marked stale
    assert repo.dirty  # but the workspace is changed: the backup at close still happens


def test_changing_and_deleting_an_update_notify_no_page_but_keep_the_workspace_dirty(repo):
    task = new_task(repo, steps=[{"title": "שלב"}])
    (step,) = step_ids(repo, task)
    update = repo.add_update(task, "עדכון")
    calls = []
    repo.on_change = lambda: calls.append(1)
    repo.dirty = False
    repo.change_update(update, "עדכון אחר", "2026-12-02", step)
    assert calls == [] and repo.dirty
    repo.dirty = False
    repo.delete_update(update)
    assert calls == [] and repo.dirty


def test_a_refused_update_notifies_nobody(repo):
    task = new_task(repo)
    update = repo.add_update(task, "עדכון")
    calls = []
    repo.on_change = lambda: calls.append(1)
    errors(repo.add_update, task, "")
    errors(repo.add_update, task, "x", step_id=999)
    errors(repo.change_update, update, "", "2026-12-02", None)
    errors(repo.change_update, 999, "x", "2026-12-02", None)
    errors(repo.delete_update, 999)
    assert calls == []


# ------------------------------------------------------------------------------------------ changing and deleting


def test_changing_an_update_changes_its_text_its_day_and_its_step_and_keeps_the_rest(repo, monkeypatch):
    task = new_task(repo, steps=[{"title": "א"}, {"title": "ב"}])
    first, second = step_ids(repo, task)
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-12-01T10:00:00")
    update = repo.add_update(task, "ישן", "2026-12-01", step_id=first)
    neighbour = repo.add_update(task, "שכן", "2026-12-02")
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-12-14T11:00:00")
    repo.change_update(update, "  חדש  ", "03/12/2026", second)
    changed = next(u for u in repo.task_updates(task) if u["id"] == update)
    assert (changed["text"], changed["day"], changed["step_id"], changed["step"]) == ("חדש", "2026-12-03", second, "ב")
    assert changed["created_at"] == "2026-12-01T10:00:00"  # when it was entered does not move
    assert updated_at(repo, task) == "2026-12-14T11:00:00"
    assert [u["id"] for u in repo.task_updates(task)] == [update, neighbour]  # its new day is the later one
    repo.change_update(update, "חדש", date(2026, 12, 3), None)  # now about the task as a whole
    (again, _) = repo.task_updates(task)
    assert (again["id"], again["step_id"], again["step"], again["step_removed"]) == (update, None, None, False)


def test_a_change_that_is_refused_changes_nothing(repo):
    task = new_task(repo, "א", steps=[{"title": "שלב"}])
    other = new_task(repo, "ב", steps=[{"title": "שלב של אחרת"}])
    (foreign,) = step_ids(repo, other)
    update = repo.add_update(task, "כמו שהיה", "2026-12-01")
    before = repo.task_updates(task)
    assert errors(repo.change_update, update, " ", "2026-12-02", None) == "יש לכתוב את העדכון"
    assert errors(repo.change_update, update, "\u200b\u200f", "2026-12-02", None) == "יש לכתוב את העדכון"
    assert errors(repo.change_update, update, "x" * 5001, "2026-12-02", None) == "העדכון ארוך מדי (עד 5,000 תווים)"
    assert errors(repo.change_update, update, "x", "לא תאריך", None) == "התאריך אינו תקין"
    assert errors(repo.change_update, update, "x", None, None) == "התאריך אינו תקין"  # only an addition has a default day
    assert errors(repo.change_update, update, "x", "2026-12-02", foreign) == "השלב אינו שייך למשימה הזו"
    assert errors(repo.change_update, 999, "x", "2026-12-02", None) == "העדכון לא נמצא"
    assert repo.task_updates(task) == before


def test_an_update_cannot_be_moved_to_a_folder(repo):
    task = new_task(repo, steps=[{"title": "תיקייה", "kind": "folder", "ref": "x/1"}])
    update = repo.add_update(task, "עדכון")
    (folder,) = step_ids(repo, task)
    assert errors(repo.change_update, update, "עדכון", "2026-12-02", folder) == "השלב אינו שייך למשימה הזו"


def test_changing_an_update_of_a_removed_step_keeps_its_title_unless_a_step_takes_it(repo):
    task = new_task(repo, steps=[{"title": "יוסר"}, {"title": "נשאר"}])
    goes, stays = step_ids(repo, task)
    update = repo.add_update(task, "ישן", "2026-12-01", step_id=goes)
    resave(repo, task, repo.get_task(task)["steps"][1:])
    (listed,) = repo.task_updates(task)
    assert (listed["step_id"], listed["step"], listed["step_removed"]) == (None, "יוסר", True)
    repo.change_update(update, "טקסט חדש", "2026-12-05", None)  # a new text and day: still of the removed step
    (listed,) = repo.task_updates(task)
    assert (listed["text"], listed["day"], listed["step_id"], listed["step"], listed["step_removed"]) == (
        "טקסט חדש", "2026-12-05", None, "יוסר", True
    )
    repo.change_update(update, "טקסט חדש", "2026-12-05", stays)  # a real step moves it and clears the old title
    (listed,) = repo.task_updates(task)
    assert (listed["step_id"], listed["step"], listed["step_removed"]) == (stays, "נשאר", False)
    assert repo.conn.execute("SELECT former_step FROM task_update").fetchone()[0] == ""
    repo.change_update(update, "טקסט חדש", "2026-12-05", None)  # and the whole task is now where it is
    (listed,) = repo.task_updates(task)
    assert (listed["step_id"], listed["step"], listed["step_removed"]) == (None, None, False)


def test_deleting_an_update_deletes_only_it_marks_the_task_and_leaves_the_step(repo, monkeypatch):
    task, other = new_task(repo, "א", steps=[{"title": "שלב"}]), new_task(repo, "ב")
    (step,) = step_ids(repo, task)
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-12-01T10:00:00")
    keep = repo.add_update(task, "נשאר", step_id=step)
    doomed = repo.add_update(task, "יימחק", step_id=step)
    stamp = updated_at(repo, other)
    monkeypatch.setattr(repo_module, "_now", lambda: "2026-12-14T11:00:00")
    repo.delete_update(doomed)
    assert [u["id"] for u in repo.task_updates(task)] == [keep]
    assert step_ids(repo, task) == [step]
    assert updated_at(repo, task) == "2026-12-14T11:00:00" and updated_at(repo, other) == stamp
    assert errors(repo.delete_update, doomed) == "העדכון לא נמצא"
    assert errors(repo.delete_update, 999) == "העדכון לא נמצא"
    assert updated_at(repo, task) == "2026-12-14T11:00:00"


def test_deleting_a_task_deletes_its_updates_and_only_its_own(repo):
    first = new_task(repo, "א", steps=[{"title": "שלב"}])
    second = new_task(repo, "ב", steps=[{"title": "שלב"}])
    repo.add_update(first, "של א")
    repo.add_update(first, "של א, על שלב", step_id=step_ids(repo, first)[0])
    repo.add_update(second, "של ב")
    assert repo.delete_tasks([first]) == 1
    assert repo.conn.execute("SELECT COUNT(*) FROM task_update WHERE task_id = ?", (first,)).fetchone()[0] == 0
    assert texts(repo, second) == ["של ב"]
    assert repo.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_archiving_a_task_keeps_its_updates(repo):
    task = new_task(repo)
    repo.add_update(task, "עדכון")
    repo.set_task_archived(task, True)
    assert texts(repo, task) == ["עדכון"]


# ------------------------------------------------------------------------------------------ steps keep their identity


def test_saving_a_task_as_it_was_read_keeps_the_ids_of_its_steps_and_their_updates(repo):
    task = new_task(repo, steps=[{"title": "א", "documents": ["C:/1"]}, {"title": "ב", "done": True}])
    first, second = step_ids(repo, task)
    repo.add_update(task, "על א", step_id=first)
    repo.add_update(task, "על ב", step_id=second)
    for _ in range(3):  # and again, as often as the dialog is opened and saved
        resave(repo, task, repo.get_task(task)["steps"])
    assert step_ids(repo, task) == [first, second]
    assert [(u["step_id"], u["step"], u["step_removed"]) for u in repo.task_updates(task)] == [
        (second, "ב", False), (first, "א", False),
    ]  # the update that was entered last comes first
    assert [(s["title"], s["done"], s["documents"]) for s in repo.get_task(task)["steps"]] == [
        ("א", False, ["C:/1"]), ("ב", True, []),
    ]


def test_a_reordered_step_keeps_its_id_and_its_updates(repo):
    task = new_task(repo, steps=[{"title": "א"}, {"title": "ב"}, {"title": "ג"}])
    first, second, third = step_ids(repo, task)
    repo.add_update(task, "על ג", step_id=third)
    steps = repo.get_task(task)["steps"]
    resave(repo, task, [steps[2], steps[0], steps[1]])
    assert step_ids(repo, task) == [third, first, second]
    assert [s["title"] for s in repo.get_task(task)["steps"]] == ["ג", "א", "ב"]
    assert [(u["step_id"], u["step"]) for u in repo.task_updates(task)] == [(third, "ג")]


def test_a_renamed_step_keeps_its_updates_which_follow_the_new_title(repo):
    task = new_task(repo, steps=[{"title": "שם ישן"}])
    (step,) = step_ids(repo, task)
    repo.add_update(task, "עדכון", step_id=step)
    steps = repo.get_task(task)["steps"]
    steps[0]["title"] = "  שם חדש "
    resave(repo, task, steps)
    assert step_ids(repo, task) == [step]
    (update,) = repo.task_updates(task)
    assert (update["step_id"], update["step"], update["step_removed"]) == (step, "שם חדש", False)


def test_an_added_step_is_new_and_the_others_keep_their_ids(repo):
    task = new_task(repo, steps=[{"title": "א"}, {"title": "ג"}])
    first, third = step_ids(repo, task)
    steps = repo.get_task(task)["steps"]
    resave(repo, task, [steps[0], {"title": "ב"}, steps[1]])
    ids = step_ids(repo, task)
    assert ids[0] == first and ids[2] == third and ids[1] not in (first, third)
    assert [s["title"] for s in repo.get_task(task)["steps"]] == ["א", "ב", "ג"]


def test_a_removed_step_goes_but_its_updates_stay_with_its_title(repo):
    task = new_task(repo, steps=[{"title": "נשאר"}, {"title": "יוסר", "documents": ["C:/gone"]}])
    stays, goes = step_ids(repo, task)
    repo.add_update(task, "על מי שנשאר", "2026-12-02", step_id=stays)
    repo.add_update(task, "על מי שיוסר", "2026-12-03", step_id=goes)
    repo.add_update(task, "על מי שיוסר, שוב", "2026-12-04", step_id=goes)
    repo.add_update(task, "על המשימה", "2026-12-05")
    resave(repo, task, repo.get_task(task)["steps"][:1])
    assert step_ids(repo, task) == [stays]
    assert repo.conn.execute("SELECT COUNT(*) FROM step_document").fetchone()[0] == 0  # the documents went with it
    assert [(u["text"], u["step_id"], u["step"], u["step_removed"]) for u in repo.task_updates(task)] == [
        ("על המשימה", None, None, False),
        ("על מי שיוסר, שוב", None, "יוסר", True),
        ("על מי שיוסר", None, "יוסר", True),
        ("על מי שנשאר", stays, "נשאר", False),
    ]
    assert repo.conn.execute("SELECT COUNT(*) FROM task_update").fetchone()[0] == 4  # none was lost
    assert repo.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_updates_of_a_removed_step_keep_the_title_it_had_when_it_was_last_saved(repo):
    task = new_task(repo, steps=[{"title": "שם ראשון"}])
    (step,) = step_ids(repo, task)
    repo.add_update(task, "עדכון", step_id=step)
    steps = repo.get_task(task)["steps"]
    steps[0]["title"] = "שם שני"
    resave(repo, task, steps)  # renamed: the update follows
    resave(repo, task, [])  # removed: it keeps the last name
    assert [(u["step"], u["step_removed"]) for u in repo.task_updates(task)] == [("שם שני", True)]


def test_a_step_with_the_same_title_added_again_is_a_new_step_and_does_not_take_the_old_updates(repo):
    task = new_task(repo, steps=[{"title": "שלב"}])
    (old,) = step_ids(repo, task)
    repo.add_update(task, "של הישן", step_id=old)
    resave(repo, task, [])
    resave(repo, task, [{"title": "שלב"}])  # the dialog gave no id: it is another step
    (new,) = step_ids(repo, task)
    assert new == old  # SQLite hands the freed id out again (no AUTOINCREMENT): the old update must not follow it
    assert [(u["step_id"], u["step"], u["step_removed"]) for u in repo.task_updates(task)] == [(None, "שלב", True)]
    repo.add_update(task, "של החדש", step_id=new)
    assert [(u["text"], u["step_id"], u["step_removed"]) for u in repo.task_updates(task)] == [
        ("של החדש", new, False), ("של הישן", None, True),
    ]


def test_a_blank_titled_step_with_an_id_is_dropped_like_any_blank_step(repo):
    task = new_task(repo, steps=[{"title": "א"}, {"title": "ב"}])
    first, second = step_ids(repo, task)
    repo.add_update(task, "על ב", step_id=second)
    steps = repo.get_task(task)["steps"]
    steps[1]["title"] = "   "
    resave(repo, task, steps)
    assert step_ids(repo, task) == [first]
    assert [(u["step_id"], u["step"], u["step_removed"]) for u in repo.task_updates(task)] == [(None, "ב", True)]


def test_a_step_that_becomes_a_folder_loses_its_updates_to_its_title_but_stays_a_row(repo):
    task = new_task(repo, steps=[{"title": "שלב"}, {"title": "אחר"}])
    step, other = step_ids(repo, task)
    repo.add_update(task, "עדכון", step_id=step)
    repo.add_update(task, "של האחר", step_id=other)
    steps = repo.get_task(task)["steps"]
    steps[0]["kind"], steps[0]["done"] = "folder", True  # a folder is never done
    resave(repo, task, steps)
    assert step_ids(repo, task) == [step, other]
    assert repo.get_task(task)["steps"][0]["kind"] == "folder"
    assert [(u["text"], u["step_id"], u["step"], u["step_removed"]) for u in repo.task_updates(task)] == [
        ("של האחר", other, "אחר", False), ("עדכון", None, "שלב", True),
    ]
    assert errors(repo.add_update, task, "x", step_id=step) == "השלב אינו שייך למשימה הזו"
    steps[0]["kind"], steps[0]["done"] = "step", False  # and back to a step: the old updates do not come back
    resave(repo, task, steps)
    repo.add_update(task, "שוב על השלב", step_id=step)
    assert [u["step"] for u in repo.task_updates(task)] == ["שלב", "אחר", "שלב"]


def test_saving_steps_without_ids_replaces_them_and_every_old_step_hands_over_its_updates(repo):
    task = new_task(repo, steps=[{"title": "א"}, {"title": "ב"}])
    first, second = step_ids(repo, task)
    repo.add_update(task, "על א", step_id=first)
    repo.add_update(task, "על ב", step_id=second)
    repo.save_task({"id": task, "title": "משימה"}, [], [{"title": "ג"}])
    assert len(step_ids(repo, task)) == 1
    assert sorted((u["step"], u["step_removed"]) for u in repo.task_updates(task)) == [("א", True), ("ב", True)]
    repo.save_task({"id": task, "title": "משימה"}, [], [])
    assert len(repo.task_updates(task)) == 2 and repo.get_task(task)["steps"] == []


def test_a_new_task_ignores_the_ids_of_its_steps(repo):
    other = new_task(repo, "אחרת", steps=[{"title": "של האחרת"}, {"title": "עוד אחד"}])
    taken, also = step_ids(repo, other)
    repo.add_update(other, "של האחרת", step_id=taken)
    task = repo.save_task({"title": "חדשה"}, [], [{"id": taken, "title": "בחדשה"}, {"id": 999, "title": "עוד"}])
    new_ids = step_ids(repo, task)
    assert len(new_ids) == 2 and taken not in new_ids and also not in new_ids
    assert [s["title"] for s in repo.get_task(task)["steps"]] == ["בחדשה", "עוד"]
    assert step_ids(repo, other) == [taken, also]  # the other task is untouched
    assert [s["title"] for s in repo.get_task(other)["steps"]] == ["של האחרת", "עוד אחד"]
    assert [(u["step_id"], u["step"]) for u in repo.task_updates(other)] == [(taken, "של האחרת")]


def test_the_id_of_a_step_of_another_task_is_not_taken_over_when_a_task_is_saved(repo):
    mine = new_task(repo, "שלי", steps=[{"title": "שלב שלי"}])
    theirs = new_task(repo, "שלהם", steps=[{"title": "שלב שלהם", "documents": ["C:/theirs"]}])
    (my_step,), (their_step,) = step_ids(repo, mine), step_ids(repo, theirs)
    repo.add_update(theirs, "עדכון שלהם", step_id=their_step)
    resave(repo, mine, [{"id": their_step, "title": "גנוב", "documents": ["C:/mine"]}])
    assert [s["title"] for s in repo.get_task(mine)["steps"]] == ["גנוב"]
    assert step_ids(repo, mine) not in ([my_step], [their_step])  # a new step, and the old one is gone
    assert [(s["id"], s["title"], s["documents"]) for s in repo.get_task(theirs)["steps"]] == [
        (their_step, "שלב שלהם", ["C:/theirs"])
    ]
    assert [(u["step_id"], u["step"]) for u in repo.task_updates(theirs)] == [(their_step, "שלב שלהם")]


def test_an_id_that_the_list_repeats_is_kept_by_the_first_step_only(repo):
    task = new_task(repo, steps=[{"title": "א"}])
    (step,) = step_ids(repo, task)
    repo.add_update(task, "עדכון", step_id=step)
    resave(repo, task, [{"id": step, "title": "ראשון"}, {"id": step, "title": "שני"}])
    ids = step_ids(repo, task)
    assert ids[0] == step and ids[1] != step and len(ids) == 2
    assert [s["title"] for s in repo.get_task(task)["steps"]] == ["ראשון", "שני"]
    assert [(u["step_id"], u["step"]) for u in repo.task_updates(task)] == [(step, "ראשון")]


@pytest.mark.parametrize("bad", [None, 0, -1, 999, "1", 1.0, True, [1], {"id": 1}])
def test_an_id_that_is_not_a_step_of_the_task_makes_a_new_step(repo, bad):
    task = new_task(repo, steps=[{"title": "א"}])
    (step,) = step_ids(repo, task)
    repo.add_update(task, "עדכון", step_id=step)
    resave(repo, task, [{"id": bad, "title": "ב"}])
    assert len(step_ids(repo, task)) == 1  # a new step: the update of the old one is not handed to it
    assert [(u["step_id"], u["step"], u["step_removed"]) for u in repo.task_updates(task)] == [(None, "א", True)]


def test_a_step_that_is_kept_is_changed_in_place_with_everything_it_has(repo):
    default = repo.conn.execute("SELECT id FROM task_type_step LIMIT 1").fetchone()[0]
    task = new_task(repo, steps=[{"title": "א", "documents": ["C:/1", "C:/2"], "due_date": "2026-12-20", "ref": "x/1"}])
    (step,) = step_ids(repo, task)
    resave(repo, task, [{
        "id": step, "title": " א2 ", "done": True, "documents": ["C:/3"], "kind": "step", "ref": "x/2",
        "type_step_id": default, "due_date": "2026-12-21", "done_date": "2026-12-22",
    }])  # fmt: skip
    (saved,) = repo.get_task(task)["steps"]
    assert saved == {"id": step, "title": "א2", "done": True, "documents": ["C:/3"], "kind": "step", "ref": "x/2",
                     "type_step_id": default, "due_date": "2026-12-21", "done_date": "2026-12-22"}  # fmt: skip
    resave(repo, task, [{"id": step, "title": "א2", "type_step_id": 999}])  # nothing left out stays, a missing default goes
    (saved,) = repo.get_task(task)["steps"]
    assert (saved["done"], saved["documents"], saved["ref"], saved["type_step_id"], saved["due_date"],
            saved["done_date"]) == (False, [], "", None, None, None)  # fmt: skip
    assert repo.conn.execute("SELECT COUNT(*) FROM step_document").fetchone()[0] == 0


def test_a_step_that_is_kept_still_has_its_dates_checked_before_anything_is_written(repo):
    task = new_task(repo, steps=[{"title": "א"}, {"title": "ב"}])
    first, _ = step_ids(repo, task)
    repo.add_update(task, "עדכון", step_id=first)
    steps = repo.get_task(task)["steps"]
    steps[1]["due_date"] = "לא תאריך"
    assert "התאריך אינו תקין" in errors(repo.save_task, repo.get_task(task), [], steps[1:])  # the first would go
    assert [(u["step_id"], u["step"]) for u in repo.task_updates(task)] == [(first, "א")]
    assert len(step_ids(repo, task)) == 2


def test_a_save_that_fails_halfway_keeps_the_steps_and_their_updates(repo, monkeypatch):
    task = new_task(repo, steps=[{"title": "א"}, {"title": "ב"}])
    first, second = step_ids(repo, task)
    on_first = repo.add_update(task, "על א", step_id=first)  # "א" is the step that the failed save removes
    repo.add_update(task, "על ב", step_id=second)
    steps = repo.get_task(task)["steps"]

    def broken(paths):
        raise RuntimeError("the write fails")

    monkeypatch.setattr(repo_module.logic, "clean_paths", broken)
    with pytest.raises(RuntimeError):
        repo.save_task(repo.get_task(task), [], steps[1:])  # the first step goes, then the write fails
    assert step_ids(repo, task) == [first, second]
    assert [(u["step_id"], u["step"], u["step_removed"]) for u in repo.task_updates(task)] == [
        (second, "ב", False), (first, "א", False),
    ]
    row = repo.conn.execute("SELECT step_id, former_step FROM task_update WHERE id = ?", (on_first,)).fetchone()
    assert tuple(row) == (first, "")  # the link was not cut and no title was copied: the whole save was undone


def test_saving_one_task_leaves_the_steps_and_updates_of_the_others(repo):
    first = new_task(repo, "א", steps=[{"title": "שלב א"}])
    second = new_task(repo, "ב", steps=[{"title": "שלב ב"}])
    (kept,) = step_ids(repo, second)
    repo.add_update(second, "עדכון של ב", step_id=kept)
    resave(repo, first, [])
    resave(repo, first, [{"title": "אחר"}])
    assert step_ids(repo, second) == [kept]
    assert [(u["step_id"], u["step"]) for u in repo.task_updates(second)] == [(kept, "שלב ב")]


def test_the_steps_that_the_task_list_counts_are_the_same_after_saving_in_place(repo):
    task = new_task(repo, steps=[{"title": "א", "done": True}, {"title": "ב"}, {"title": "ג", "kind": "folder", "ref": "x/1"}])
    steps = repo.get_task(task)["steps"]
    resave(repo, task, steps)
    row = repo.all_tasks(date(2026, 6, 15))[0]
    assert (row.steps_done, row.steps_total) == (1, 2)  # the folder is not a step of the work
    assert repo.task_work_steps()[task] == [("א", True, None, None), ("ב", False, None, None)]


# ------------------------------------------------------------------------------------------ opening an older workspace


def version_6_folder(make_version_1, parent: Path) -> Path:
    """The folder of a workspace as version 6 of the program wrote it: the frozen version 1 and the steps of each
    later version (never the current schema), with one task of two steps, one of them done."""
    folder = make_version_1(parent, "מעבדה בגרסה 6")
    conn = sqlite3.connect(folder / "workspace.db")
    try:
        for target in range(2, 7):
            for statement in db._UPGRADES[target]:
                conn.execute(*statement) if isinstance(statement, tuple) else conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {target}")
        conn.execute("INSERT INTO task_step (task_id, position, title, done) VALUES (1, 1, 'שלב ראשון', 1)")
        conn.execute("INSERT INTO task_step (task_id, position, title) VALUES (1, 2, 'שלב שני')")
        conn.commit()
    finally:
        conn.close()
    return folder


def user_version(path: Path) -> int:
    return db.read_header(path)[1]


def tables(path: Path) -> set[str]:
    conn = db.connect_readonly(path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


def test_a_version_6_workspace_is_copied_then_upgraded_and_keeps_its_data_and_takes_updates(make_version_1, tmp_path):
    folder = version_6_folder(make_version_1, tmp_path)
    assert user_version(folder / "workspace.db") == 6 and "task_update" not in tables(folder / "workspace.db")
    ws = open_workspace(str(folder))
    try:
        (copy,) = sorted((folder / "backups").glob("old-v*.db"))
        assert ws.upgrade_copy == copy and re.fullmatch(r"old-v6-\d{8}-\d{6}\.db", copy.name)
        assert user_version(copy) == 6 and "task_update" not in tables(copy)  # the way back is still version 6
        assert ws.conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION == 7
        assert user_version(folder / "workspace.db") == 7 and "task_update" in tables(folder / "workspace.db")
        (task,) = ws.repo.all_tasks(date(2026, 12, 14))
        assert task.title == "משימה מהגרסה הישנה" and (task.steps_done, task.steps_total) == (1, 2)
        steps = ws.repo.get_task(task.id)["steps"]
        assert [(s["title"], s["done"]) for s in steps] == [("שלב ראשון", True), ("שלב שני", False)]
        assert ws.repo.task_updates(task.id) == []
        update = ws.repo.add_update(task.id, "עדכון ראשון", "2026-12-14", step_id=steps[1]["id"])
        resave(ws.repo, task.id, ws.repo.get_task(task.id)["steps"])  # saved from the dialog
        assert [(u["id"], u["step"]) for u in ws.repo.task_updates(task.id)] == [(update, "שלב שני")]
        assert ws.conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert ws.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        ws.close()
    again = open_workspace(str(folder))  # now current: no second copy
    try:
        assert again.upgrade_copy is None and len(list((folder / "backups").glob("old-v*.db"))) == 1
        assert [u["text"] for u in again.repo.task_updates(1)] == ["עדכון ראשון"]
    finally:
        again.close()


# ------------------------------------------------------------------------------------------ backups


def test_a_backup_of_version_6_and_one_of_version_7_are_both_read(make_version_1, tmp_path):
    folder = version_6_folder(make_version_1, tmp_path)
    v6 = folder / "backups" / "old-v6.db"
    (folder / "workspace.db").replace(v6)
    info = read_backup(v6)
    assert (info.version, info.tasks, info.archived, info.formats) == (6, 1, 0, 0)
    assert user_version(v6) == 6  # reading it did not upgrade it
    ws = workspace.create_workspace(str(tmp_path), "חדשה")
    try:
        ws.repo.add_update(new_task(ws.repo), "עדכון")
        backup = workspace.backup_now(ws)
    finally:
        ws.close()
    assert (read_backup(backup).version, read_backup(backup).tasks) == (7, 1)


def test_a_backup_of_version_6_is_restored_as_a_version_7_workspace_with_its_data(make_version_1, tmp_path):
    folder = version_6_folder(make_version_1, tmp_path / "מקור")
    v6 = folder / "backups" / "old-v6.db"
    (folder / "workspace.db").replace(v6)
    checked = check_new_workspace(str(tmp_path), "משוחזרת")
    restore_backup(v6, checked)
    restored = open_restored(checked)
    try:
        assert restored.conn.execute("PRAGMA user_version").fetchone()[0] == 7
        (task,) = restored.repo.all_tasks(date(2026, 12, 14))
        assert (task.steps_done, task.steps_total) == (1, 2) and restored.repo.task_updates(task.id) == []
        restored.repo.add_update(task.id, "עדכון אחרי השחזור")
        assert restored.upgrade_copy.name.startswith("old-v6-")
    finally:
        restored.close()
    assert user_version(v6) == 6  # the backup file itself is as it was


def test_the_updates_of_a_workspace_and_of_its_steps_come_back_with_a_restore(ws, tmp_path):
    task = new_task(ws.repo, steps=[{"title": "א"}, {"title": "ב"}])
    first, second = step_ids(ws.repo, task)
    ws.repo.add_update(task, "על המשימה", "2026-12-01")
    ws.repo.add_update(task, "על א", "2026-12-02", step_id=first)
    ws.repo.add_update(task, "על ב", "2026-12-02", step_id=second)
    resave(ws.repo, task, ws.repo.get_task(task)["steps"][:1])  # "ב" is removed: its update keeps the title
    expected = ws.repo.task_updates(task)
    backup = workspace.backup_now(ws)
    checked = check_new_workspace(str(tmp_path), "משוחזרת")
    restore_backup(backup, checked)
    restored = open_restored(checked)
    try:
        assert restored.upgrade_copy is None  # a current backup needs no upgrade
        assert restored.repo.task_updates(task) == expected
        assert [(u["text"], u["step"], u["step_removed"]) for u in expected] == [
            ("על ב", "ב", True), ("על א", "א", False), ("על המשימה", None, False),
        ]
        assert step_ids(restored.repo, task) == [first]
    finally:
        restored.close()
