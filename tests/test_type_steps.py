"""Tests of the default steps of a task type as the type builder uses them (repo.py): the rows with their mode, folder
name and formats, saving them in place, which steps a new task gets, the rows of attached formats, and the link from a
step of a task to the default step it was made from. Temporary workspaces and fictional names only."""

import re
import sqlite3

import pytest

from manager_ist import db
from manager_ist.repo import UserError
from manager_ist.workspace import open_workspace


@pytest.fixture
def repo(ws):
    return ws.repo


@pytest.fixture
def kind(repo) -> int:
    """A task type of our own, with no steps (the repository is "clean" again: nothing was written yet)."""
    type_id = repo.add_item("task_type", "סוג לבדיקה")
    repo.dirty = False
    return type_id


def errors(call, *args, **kwargs) -> str:
    """The Hebrew message of the UserError that the call must raise."""
    with pytest.raises(UserError) as error:
        call(*args, **kwargs)
    assert re.search("[\u0590-\u05ff]", str(error.value)), f"not Hebrew: {error.value!r}"
    return str(error.value)


def shape(rows: list[dict]) -> list[tuple]:
    return [(r["title"], r["mode"], r["folder_name"], [f["rel_path"] for f in r["formats"]]) for r in rows]


def new_task(repo, steps, **fields) -> int:
    return repo.save_task({"title": "משימה", **fields}, [], steps)


# ------------------------------------------------------------------------------------------ reading the rows


def test_the_rows_of_the_default_steps_say_mode_folder_name_and_formats(repo):
    experiments = next(t["id"] for t in repo.list_items("task_type") if t["name"] == db.EXPERIMENT_TYPE)
    rows = repo.type_step_rows(experiments)
    assert [r["title"] for r in rows] == list(db.EXPERIMENT_STEPS) == repo.type_steps(experiments)
    assert all(r["mode"] == "auto" and r["folder_name"] == "" and r["formats"] == [] for r in rows)
    assert all(set(r) == {"id", "title", "mode", "folder_name", "formats"} for r in rows)
    assert repo.type_step_rows(repo.list_items("task_type")[0]["id"]) == []
    assert repo.type_step_rows(999) == []


def test_the_rows_of_one_type_never_show_the_formats_of_another(repo, kind):
    other = repo.add_item("task_type", "סוג אחר")
    (a,) = repo.set_type_step_rows(kind, [{"title": "א"}])
    (b,) = repo.set_type_step_rows(other, [{"title": "ב"}])
    repo.add_step_format(a, "סוג\\א\\a.docx")
    repo.add_step_format(b, "סוג\\ב\\b.docx")
    assert shape(repo.type_step_rows(kind)) == [("א", "auto", "", ["סוג\\א\\a.docx"])]
    assert shape(repo.type_step_rows(other)) == [("ב", "auto", "", ["סוג\\ב\\b.docx"])]


# ------------------------------------------------------------------------------------------ saving in place


def test_new_rows_get_ids_in_order_and_a_blank_title_drops_the_row(repo, kind):
    ids = repo.set_type_step_rows(kind, [
        {"title": "  ראשון  "}, {"title": "   "}, {"title": ""}, {"title": None},
        {"title": "שני", "mode": "suggested", "folder_name": "תיקיית שני"},
    ])  # fmt: skip
    assert len(ids) == 2 and len(set(ids)) == 2
    rows = repo.type_step_rows(kind)
    assert [r["id"] for r in rows] == ids
    assert shape(rows) == [("ראשון", "auto", "", []), ("שני", "suggested", "תיקיית שני", [])]
    assert repo.type_steps(kind) == ["ראשון", "שני"]


def test_saving_in_place_keeps_the_ids_and_the_formats_of_the_steps_that_stay(repo, kind):
    a, b, c = repo.set_type_step_rows(kind, [{"title": "א"}, {"title": "ב"}, {"title": "ג"}])
    repo.add_step_format(a, "סוג\\א\\1.docx")
    repo.add_step_format(a, "סוג\\א\\2.docx")
    repo.add_step_format(c, "סוג\\ג\\3.docx")
    again = repo.set_type_step_rows(kind, [
        {"id": c, "title": "ג אחרי שינוי שם", "mode": "suggested"},
        {"id": a, "title": "א", "folder_name": "תיקיית א"},
        {"title": "חדש"},
    ])  # fmt: skip
    assert again[:2] == [c, a] and again[2] not in (a, b, c)  # moved and renamed: still the same steps
    assert shape(repo.type_step_rows(kind)) == [
        ("ג אחרי שינוי שם", "suggested", "", ["סוג\\ג\\3.docx"]),
        ("א", "auto", "תיקיית א", ["סוג\\א\\1.docx", "סוג\\א\\2.docx"]),
        ("חדש", "auto", "", []),
    ]
    assert repo.conn.execute("SELECT COUNT(*) FROM task_type_step WHERE id = ?", (b,)).fetchone()[0] == 0


def test_a_key_that_is_left_out_keeps_the_value_of_a_kept_step(repo, kind):
    (a,) = repo.set_type_step_rows(kind, [{"title": "א", "mode": "suggested", "folder_name": "תיקייה"}])
    repo.set_type_step_rows(kind, [{"id": a, "title": "א חדש"}])
    assert shape(repo.type_step_rows(kind)) == [("א חדש", "suggested", "תיקייה", [])]
    repo.set_type_step_rows(kind, [{"id": a, "title": "א חדש", "folder_name": ""}])  # but "" clears it
    assert repo.type_step_rows(kind)[0]["folder_name"] == ""


def test_a_removed_step_takes_its_format_rows_but_nothing_else(repo, kind):
    a, b = repo.set_type_step_rows(kind, [{"title": "א"}, {"title": "ב"}])
    repo.add_step_format(a, "סוג\\א\\1.docx")
    repo.add_step_format(b, "סוג\\ב\\2.docx")
    repo.set_type_step_rows(kind, [{"id": b, "title": "ב"}])
    assert repo.conn.execute("SELECT rel_path FROM type_step_format").fetchall()[0][0] == "סוג\\ב\\2.docx"
    assert repo.conn.execute("SELECT COUNT(*) FROM type_step_format").fetchone()[0] == 1
    repo.set_type_step_rows(kind, [])
    assert repo.type_step_rows(kind) == [] and repo.conn.execute("SELECT COUNT(*) FROM type_step_format").fetchone()[0] == 0


def test_the_ids_of_other_steps_are_refused_and_nothing_is_written(repo, kind):
    other = repo.add_item("task_type", "סוג אחר")
    (mine,) = repo.set_type_step_rows(kind, [{"title": "שלי"}])
    (theirs,) = repo.set_type_step_rows(other, [{"title": "שלהם"}])
    before = shape(repo.type_step_rows(kind))
    repo.dirty = False
    for rows in ([{"id": theirs, "title": "גנוב"}], [{"id": 9999, "title": "אין"}],
                 [{"id": mine, "title": "פעם"}, {"id": mine, "title": "ועוד פעם"}]):  # fmt: skip
        assert errors(repo.set_type_step_rows, kind, rows) == "השלב לא נמצא"
    assert shape(repo.type_step_rows(kind)) == before and shape(repo.type_step_rows(other)) == [("שלהם", "auto", "", [])]
    assert not repo.dirty
    assert errors(repo.set_type_step_rows, 999, [{"title": "x"}]) == "הפריט לא נמצא"


def test_a_row_that_fails_leaves_the_whole_list_as_it_was(repo, kind):
    a, b = repo.set_type_step_rows(kind, [{"title": "א"}, {"title": "ב"}])
    repo.add_step_format(a, "סוג\\א\\1.docx")
    before = shape(repo.type_step_rows(kind))
    repo.dirty = False
    for bad in ({"title": "ג", "mode": "maybe"}, {"title": "ג", "folder_name": "a/b"}):
        errors(repo.set_type_step_rows, kind, [{"id": a, "title": "שונה"}, {"title": "חדש"}, bad])
        assert shape(repo.type_step_rows(kind)) == before and not repo.dirty
    with pytest.raises(UnicodeEncodeError):  # SQLite refuses the last row after the others were written
        repo.set_type_step_rows(kind, [{"id": b, "title": "שונה"}, {"id": a, "title": "x"}, {"title": "x\ud800"}])
    assert shape(repo.type_step_rows(kind)) == before and not repo.dirty
    assert [r["id"] for r in repo.type_step_rows(kind)] == [a, b]


# ------------------------------------------------------------------------------------------ the mode and the folder name


def test_the_mode_is_automatic_or_suggested(repo, kind):
    assert errors(repo.set_type_step_rows, kind, [{"title": "א", "mode": "manual"}]) == "אופן הוספת השלב אינו תקין"
    assert errors(repo.set_type_step_rows, kind, [{"title": "א", "mode": None}]) == "אופן הוספת השלב אינו תקין"
    repo.set_type_step_rows(kind, [{"title": "א", "mode": "suggested"}, {"title": "ב", "mode": "auto"}])
    assert [r["mode"] for r in repo.type_step_rows(kind)] == ["suggested", "auto"]


@pytest.mark.parametrize("name", [
    "תיקיית דוגמאות", "דוגמאות 2", "v1.2", "Examples", "x" * 60, "שם עם   רווחים כפולים", "שם־עם־מקף", "COM10",
])  # fmt: skip
def test_a_folder_name_that_windows_can_use_is_kept(repo, kind, name):
    (step,) = repo.set_type_step_rows(kind, [{"title": "א", "folder_name": f"  {name}  "}])
    assert repo.type_step_rows(kind)[0]["folder_name"] == " ".join(name.split()) and step


@pytest.mark.parametrize("name", [
    "a/b", "a\\b", "x:y", "מה?", "כוכב*", 'ציטוט"', "<תג>", "a|b", "CON", "nul", "Aux.txt", "lpt1", "בסוף נקודה.",
    "\u200fעם סימן כיוון", "תו\x01בקרה", "x" * 61, "\u202aהפוך\u202c",
])  # fmt: skip
def test_a_folder_name_that_windows_cannot_use_is_refused(repo, kind, name):
    message = errors(repo.set_type_step_rows, kind, [{"title": "א", "folder_name": name}])
    assert message.startswith("שם התיקייה")
    assert repo.type_step_rows(kind) == [] and not repo.dirty


def test_a_blank_folder_name_means_no_folder(repo, kind):
    for blank in ("", "   ", None):
        repo.set_type_step_rows(kind, [{"title": "א", "folder_name": blank}])
        assert repo.type_step_rows(kind)[0]["folder_name"] == ""


# ------------------------------------------------------------------------------------------ the old list of titles


def test_the_old_list_of_titles_keeps_what_hangs_on_a_step_whose_title_stays(repo, kind):
    a, b, c = repo.set_type_step_rows(kind, [
        {"title": "א", "mode": "suggested"}, {"title": "ב", "folder_name": "תיקיית ב"}, {"title": "א"},
    ])  # fmt: skip
    repo.add_step_format(b, "סוג\\ב\\1.docx")
    repo.set_type_steps(kind, ["ב", "חדש", " א ", "א", "", "א"])  # moved, one new, a title three times
    rows = repo.type_step_rows(kind)
    assert shape(rows)[0] == ("ב", "auto", "תיקיית ב", ["סוג\\ב\\1.docx"])
    assert [r["id"] for r in rows if r["title"] == "א"][:2] == [a, c]  # the first two of the same title are the old rows
    assert [r["title"] for r in rows] == ["ב", "חדש", "א", "א", "א"]
    assert rows[0]["id"] == b and rows[2]["mode"] == "suggested"
    repo.set_type_steps(kind, [])
    assert repo.type_step_rows(kind) == []


# ------------------------------------------------------------------------------------------ which steps a new task gets


def test_a_new_task_gets_the_automatic_steps_and_is_offered_the_suggested_ones(repo, kind):
    repo.set_type_step_rows(kind, [
        {"title": "אוטומטי 1"}, {"title": "מוצע 1", "mode": "suggested"}, {"title": "אוטומטי 2", "mode": "auto"},
        {"title": "מוצע 2", "mode": "suggested", "folder_name": "תיקייה"},
    ])  # fmt: skip
    auto, suggested = repo.steps_for_new_task(kind)
    assert [r["title"] for r in auto] == ["אוטומטי 1", "אוטומטי 2"]
    assert [r["title"] for r in suggested] == ["מוצע 1", "מוצע 2"]
    assert suggested[1]["folder_name"] == "תיקייה" and suggested[1]["formats"] == []
    assert repo.steps_for_new_task(999) == ([], [])


def test_the_default_steps_of_the_experiment_type_are_all_automatic(repo):
    experiments = next(t["id"] for t in repo.list_items("task_type") if t["name"] == db.EXPERIMENT_TYPE)
    auto, suggested = repo.steps_for_new_task(experiments)
    assert [r["title"] for r in auto] == list(db.EXPERIMENT_STEPS) and suggested == []


# ------------------------------------------------------------------------------------------ the rows of the formats


def test_a_format_is_added_at_the_end_and_removed_by_its_id(repo, kind):
    (step,) = repo.set_type_step_rows(kind, [{"title": "א"}])
    first = repo.add_step_format(step, "סוג\\א\\תבנית.docx")
    second = repo.add_step_format(step, "סוג/א/דוגמאות")  # slashes are turned into backslashes
    third = repo.add_step_format(step, " סוג\\א\\v1.2.xlsx ")
    assert len({first, second, third}) == 3
    assert repo.type_step_rows(kind)[0]["formats"] == [
        {"id": first, "rel_path": "סוג\\א\\תבנית.docx"},
        {"id": second, "rel_path": "סוג\\א\\דוגמאות"},
        {"id": third, "rel_path": "סוג\\א\\v1.2.xlsx"},
    ]
    repo.remove_step_format(second)
    assert [f["id"] for f in repo.type_step_rows(kind)[0]["formats"]] == [first, third]
    fourth = repo.add_step_format(step, "סוג\\א\\עוד.docx")
    assert [f["id"] for f in repo.type_step_rows(kind)[0]["formats"]] == [first, third, fourth]  # still in order
    assert errors(repo.remove_step_format, second) == "הפורמט לא נמצא"


def test_a_format_the_step_has_already_is_refused_but_another_step_may_have_it(repo, kind):
    a, b = repo.set_type_step_rows(kind, [{"title": "א"}, {"title": "ב"}])
    repo.add_step_format(a, "משותף\\a.docx")
    repo.dirty = False
    assert errors(repo.add_step_format, a, "משותף\\a.docx") == "הפורמט כבר מצורף לשלב"
    repo.add_step_format(b, "משותף\\a.docx")
    assert len(repo.type_step_rows(kind)[1]["formats"]) == 1


@pytest.mark.parametrize("path", [
    "", "   ", None, "C:\\x\\a.docx", "\\\\server\\share\\a.docx", "\\a.docx", "..\\a.docx", "a\\..\\..\\b", "a\\b:stream",
    "a\\?.docx", "C:a.docx", ".",
])  # fmt: skip
def test_a_path_that_is_not_a_clean_relative_one_is_refused(repo, kind, path):
    (step,) = repo.set_type_step_rows(kind, [{"title": "א"}])
    assert errors(repo.add_step_format, step, path) == "נתיב הפורמט אינו תקין"
    assert repo.type_step_rows(kind)[0]["formats"] == []


def test_a_format_needs_a_step(repo, kind):
    assert errors(repo.add_step_format, 999, "a\\b.docx") == "השלב לא נמצא"


def test_the_rows_of_the_formats_are_stored_in_the_database(ws, kind):
    (step,) = ws.repo.set_type_step_rows(kind, [{"title": "א", "mode": "suggested", "folder_name": "ת"}])
    ws.repo.add_step_format(step, "סוג\\א\\1.docx")
    ws.close()
    again = open_workspace(str(ws.folder))
    try:
        assert shape(again.repo.type_step_rows(kind)) == [("א", "suggested", "ת", ["סוג\\א\\1.docx"])]
    finally:
        again.close()


# ------------------------------------------------------------------------------------------ the link from a task step


def test_a_step_of_a_task_remembers_the_default_step_it_was_made_from(repo, kind):
    a, b = repo.set_type_step_rows(kind, [{"title": "א", "mode": "suggested"}, {"title": "ב"}])
    task = new_task(repo, [{"title": "א", "type_step_id": a}, {"title": "הוקלד"}, {"title": "ב", "type_step_id": b}],
                    type_id=kind)  # fmt: skip
    assert [s["type_step_id"] for s in repo.get_task(task)["steps"]] == [a, None, b]
    repo.save_task({"id": task, "title": "משימה"}, [], repo.get_task(task)["steps"])  # saved again as it was read
    assert [s["type_step_id"] for s in repo.get_task(task)["steps"]] == [a, None, b]


def test_a_link_to_a_default_step_that_does_not_exist_is_dropped_and_the_step_is_still_saved(repo, kind):
    task = new_task(repo, [{"title": "שלב", "type_step_id": 12345}, {"title": "עוד", "type_step_id": None}])
    assert [(s["title"], s["type_step_id"]) for s in repo.get_task(task)["steps"]] == [("שלב", None), ("עוד", None)]


def test_deleting_a_default_step_only_cuts_the_link_of_the_task_steps_made_from_it(repo, kind):
    a, b = repo.set_type_step_rows(kind, [{"title": "א"}, {"title": "ב"}])
    task = new_task(repo, [{"title": "א", "type_step_id": a, "done": True, "documents": ["C:\\x"]},
                           {"title": "ב", "type_step_id": b}])  # fmt: skip
    repo.set_type_step_rows(kind, [{"id": b, "title": "ב"}])
    steps = repo.get_task(task)["steps"]
    assert [(s["title"], s["done"], s["documents"], s["type_step_id"]) for s in steps] == [
        ("א", True, ["C:\\x"], None), ("ב", False, [], b),
    ]
    assert repo.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_new_default_step_never_takes_over_the_link_of_a_deleted_one(repo, kind):
    (old,) = repo.set_type_step_rows(kind, [{"title": "ישן"}])
    task = new_task(repo, [{"title": "ישן", "type_step_id": old}])
    repo.set_type_step_rows(kind, [])
    (new,) = repo.set_type_step_rows(kind, [{"title": "חדש", "folder_name": "תיקייה"}])
    assert new == old  # SQLite hands the same id out again ...
    assert repo.get_task(task)["steps"][0]["type_step_id"] is None  # ... but the task step was cut loose before


def test_deleting_a_whole_task_type_cuts_the_links_and_takes_the_default_steps(repo, kind):
    (a,) = repo.set_type_step_rows(kind, [{"title": "א"}])
    repo.add_step_format(a, "סוג\\א\\1.docx")
    other = repo.add_item("task_type", "סוג אחר")
    task = new_task(repo, [{"title": "א", "type_step_id": a}], type_id=other)  # made from a step of another type
    with repo.conn:
        repo.conn.execute("DELETE FROM task_type WHERE id = ?", (kind,))
    assert repo.get_task(task)["steps"][0]["type_step_id"] is None
    assert repo.conn.execute("SELECT COUNT(*) FROM task_type_step").fetchone()[0] == 6  # the experiments' own
    assert repo.conn.execute("SELECT COUNT(*) FROM type_step_format").fetchone()[0] == 0
    assert repo.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_database_refuses_a_link_to_a_step_that_is_not_there(repo):
    task = new_task(repo, [{"title": "שלב"}])
    with pytest.raises(sqlite3.IntegrityError), repo.conn:  # (the connection rolls the failed change back)
        repo.conn.execute("UPDATE task_step SET type_step_id = 999 WHERE task_id = ?", (task,))
