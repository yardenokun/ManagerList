"""Task reads (``core/tasks.py``): ``TaskQuery`` filters, ordering, paging, the derived deadline status, Hebrew search,
the 2000-task list sanity check and read-only behaviour.

Mutations are in ``test_tasks.py`` / ``test_tasks_relations.py``.
"""

from __future__ import annotations

import time
from datetime import date
from types import SimpleNamespace

import pytest
from helpers_work import (
    TODAY,
    add_steps,
    assert_caches_fresh,
    category,
    count,
    db_fingerprint,
    fake_clock,
    file_sha256,
    person,
    project,
    refuses,
    status_label,
    subject,
    tag,
    task,
    work_type,
)

from researchmanager.core import classification as cls
from researchmanager.core import deadlines, steps, store, tasks, work_progress
from researchmanager.core import workspace as ws
from researchmanager.core.tasks import TaskQuery


def titles(conn, **filters) -> list[str]:
    return [r.title for r in tasks.list_tasks(conn, TaskQuery(today=TODAY, **filters))]


@pytest.fixture
def world(session):
    """A small, varied workspace. Titles are the handles used by the assertions."""
    w = SimpleNamespace(session=session, conn=session.conn)
    w.root = project(session, "שורש")
    w.child = project(session, "ילד", parent_id=w.root)
    w.leaf = project(session, "עלה", parent_id=w.child)
    w.other = project(session, "אחר")
    w.alice, w.bob = person(session, "אליס"), person(session, "בוב")
    w.red, w.blue = tag(session, "אדום"), tag(session, "כחול")
    w.urgent = cls.create_priority(session, "דחיפות עליונה", rank=1)
    w.normal = cls.create_priority(session, "דחיפות רגילה")
    w.cat_a, w.cat_b = category(session, "קטגוריה א"), category(session, "קטגוריה ב")
    w.sub_parent = subject(session, "נושא אב")
    w.sub_child = subject(session, "נושא בן", parent_id=w.sub_parent)
    w.sub_other = subject(session, "נושא זר")
    w.wtype = work_type(session, "ניסוי")
    w.label = status_label(session, "blocked", "ממתין לאישור")
    w.t = {}
    w.t["article"] = task(
        session, "כתיבת מאמר", project_id=w.root, owner_person_id=w.alice, collaborator_ids=[w.bob], tag_ids=[w.red],
        priority_id=w.urgent, category_id=w.cat_a, current_due="2026-06-10", state="in_progress",
        summary="טיוטה ראשונה", notes="לשלוח למנחה",
    )
    w.t["analysis"] = task(
        session, "ניתוח נתונים", project_id=w.child, owner_person_id=w.bob, tag_ids=[w.red, w.blue],
        priority_id=w.normal, current_due="2026-06-20", subject_id=w.sub_child, work_type_id=w.wtype,
    )
    w.t["review"] = task(session, "סקירת ספרות", project_id=w.leaf, current_due="2026-06-15", state="completed",
        actual_finish="2026-06-15")
    w.t["equipment"] = task(session, "הזמנת ציוד", state="waiting", category_id=w.cat_b, subject_id=w.sub_other)
    w.t["budget"] = task(
        session, "הכנת תקציב", project_id=w.other, current_due="2026-07-01", state="blocked", status_label_id=w.label
    )
    w.t["cancelled"] = task(session, "משימה שבוטלה", project_id=w.root, current_due="2026-05-01", state="cancelled")
    w.t["old"] = task(session, "משימה ארכיונית", project_id=w.root, current_due="2026-05-01")
    tasks.archive_task(session, w.t["old"])
    return w


def names(world, *keys) -> list[str]:
    return [tasks.get_task(world.conn, world.t[k]).title for k in keys]


# ------------------------------------------------------------------------------------------------ filters


def test_the_default_list_is_every_live_task_in_creation_order(world):
    assert titles(world.conn) == names(world, "article", "analysis", "review", "equipment", "budget", "cancelled")
    assert titles(world.conn, include_archived=True)[-1] == "משימה ארכיונית"
    assert titles(world.conn, only_archived=True) == ["משימה ארכיונית"]
    assert tasks.count_tasks(world.conn) == 6
    assert tasks.count_tasks(world.conn, TaskQuery(include_archived=True)) == 7
    assert tasks.count_tasks(world.conn, TaskQuery(only_archived=True)) == 1


def test_project_filter_includes_sub_projects_unless_told_otherwise(world):
    assert titles(world.conn, project_id=world.root) == names(world, "article", "analysis", "review", "cancelled")
    assert titles(world.conn, project_id=world.root, include_descendants=False) == names(world, "article", "cancelled")
    assert titles(world.conn, project_id=world.child) == names(world, "analysis", "review")
    assert titles(world.conn, project_id=world.leaf) == names(world, "review")
    assert titles(world.conn, no_project=True) == names(world, "equipment")
    assert titles(world.conn, project_id=987654) == []
    assert titles(world.conn, project_id=world.root, no_project=True) == []  # AND across fields
    with refuses("invalid_value"):
        titles(world.conn, project_id="1")


def test_state_filter_is_an_or_within_and_refuses_unknown_states(world):
    assert titles(world.conn, states=("in_progress",)) == names(world, "article")
    assert titles(world.conn, states=("waiting", "blocked")) == names(world, "equipment", "budget")
    assert titles(world.conn, states=("completed", "cancelled"), project_id=world.root) == names(world, "review", "cancelled")
    with refuses("invalid_state"):
        titles(world.conn, states=("finished",))


def test_people_filters(world):
    assert titles(world.conn, owner_person_id=world.alice) == names(world, "article")
    assert titles(world.conn, owner_person_id=[world.alice, world.bob]) == names(world, "article", "analysis")
    assert titles(world.conn, collaborator_person_id=world.bob) == names(world, "article")
    assert titles(world.conn, collaborator_person_id=world.alice) == []  # the owner is not a collaborator
    assert titles(world.conn, owner_person_id=world.alice, collaborator_person_id=world.bob) == names(world, "article")
    assert titles(world.conn, owner_person_id=world.alice, states=("blocked",)) == []


def test_classification_filters_take_one_id_or_several(world):
    assert titles(world.conn, priority_id=world.urgent) == names(world, "article")
    assert titles(world.conn, priority_id=[world.urgent, world.normal]) == names(world, "article", "analysis")
    assert titles(world.conn, category_id=world.cat_a) == names(world, "article")
    assert titles(world.conn, category_id=(world.cat_a, world.cat_b)) == names(world, "article", "equipment")
    assert titles(world.conn, work_type_id=world.wtype) == names(world, "analysis")
    assert titles(world.conn, status_label_id=world.label) == names(world, "budget")
    assert titles(world.conn, status_label_id=[]) == titles(world.conn)  # an empty list filters nothing
    assert titles(world.conn, tag_id=world.red) == names(world, "article", "analysis")
    assert titles(world.conn, tag_id=world.blue) == names(world, "analysis")
    assert titles(world.conn, tag_id=[world.blue, world.red]) == names(world, "article", "analysis")  # once each
    with refuses("invalid_value"):
        titles(world.conn, tag_id="1")
    with refuses("invalid_value"):
        titles(world.conn, priority_id=[1.5])


def test_a_subject_filter_includes_the_sub_subjects(world):
    assert titles(world.conn, subject_id=world.sub_parent) == names(world, "analysis")  # via the child subject
    assert titles(world.conn, subject_id=world.sub_child) == names(world, "analysis")
    assert titles(world.conn, subject_id=[world.sub_parent, world.sub_other]) == names(world, "analysis", "equipment")


def test_due_date_range_is_inclusive_and_accepts_date_objects(world):
    assert titles(world.conn, due_from="2026-06-15", due_to="2026-06-20") == names(world, "analysis", "review")
    assert titles(world.conn, due_from=date(2026, 6, 20)) == names(world, "analysis", "budget")
    assert titles(world.conn, due_to=date(2026, 6, 10)) == names(world, "article", "cancelled")
    assert titles(world.conn, due_from="2026-06-16", due_to="2026-06-19") == []
    assert "הזמנת ציוד" not in titles(world.conn, due_from="2000-01-01")  # a task without a due date never matches a range
    with refuses("bad_date"):
        titles(world.conn, due_from="15/06/2026")
    with refuses("bad_date"):
        titles(world.conn, due_to="2026-02-30")


def test_only_overdue_means_live_unfinished_work_past_its_due_date(world):
    assert titles(world.conn, only_overdue=True) == names(world, "article")  # not completed, cancelled or archived
    day_later = tasks.list_tasks(world.conn, TaskQuery(only_overdue=True, today="2026-06-21"))
    assert [r.title for r in day_later] == names(world, "article", "analysis")
    assert tasks.count_tasks(world.conn, TaskQuery(only_overdue=True, today=date(2026, 6, 21))) == 2
    assert tasks.count_tasks(world.conn, TaskQuery(only_overdue=True, today="2026-06-10")) == 0  # due today is not past


def test_filters_combine_with_and(world):
    got = titles(world.conn, project_id=world.root, tag_id=world.red, states=("not_started",))
    assert got == names(world, "analysis")
    assert titles(world.conn, project_id=world.root, tag_id=world.red, category_id=world.cat_a, states=("not_started",)) == []
    assert tasks.count_tasks(world.conn, TaskQuery(project_id=world.root, tag_id=world.red)) == 2


# ------------------------------------------------------------------------------------------------ ordering and paging


def test_ordering_keys_and_their_directions(world):
    def order(key, descending=False):
        return [r.title for r in tasks.list_tasks(world.conn, TaskQuery(order_by=key, descending=descending, today=TODAY))]

    # undated rows (the equipment task) stay LAST in both directions
    assert order("due")[-1] == "הזמנת ציוד" and order("due", True)[-1] == "הזמנת ציוד"
    assert order("due")[:2] == names(world, "cancelled", "article") and order("due", True)[0] == "הכנת תקציב"
    assert order("priority")[:2] == names(world, "article", "analysis")  # rank 1 (urgent) first
    assert order("priority", True)[:2] == names(world, "analysis", "article")
    assert set(order("priority")[2:]) == set(names(world, "review", "equipment", "budget", "cancelled"))  # unranked
    # the order of the states is the order of the lifecycle, not alphabetical
    assert order("state") == names(world, "analysis", "article", "equipment", "budget", "review", "cancelled")
    assert order("state", True) == names(world, "cancelled", "review", "budget", "equipment", "article", "analysis")
    assert order("title") == sorted(order("title"), key=store.norm)
    assert order("id", True) == list(reversed(order("id")))
    assert order("project")[-1] == "הזמנת ציוד" and order("project", True)[-1] == "הזמנת ציוד"  # no project: last
    rows = tasks.list_tasks(world.conn, TaskQuery(order_by="project", today=TODAY))
    assert [r.project_name for r in rows if r.project_name] == sorted(r.project_name for r in rows if r.project_name)
    rows = tasks.list_tasks(world.conn, TaskQuery(order_by="status", today=TODAY))
    assert [(r.status_label_name, r.id) for r in rows] == sorted((r.status_label_name, r.id) for r in rows)
    rows = tasks.list_tasks(world.conn, TaskQuery(order_by="progress", descending=True, today=TODAY))
    figures = [r.progress_pct for r in rows]
    present = [v for v in figures if v is not None]
    assert present == sorted(present, reverse=True) and figures[len(present):] == [None] * (len(figures) - len(present))
    assert rows[0].title == "סקירת ספרות" and rows[0].progress_pct == 100.0  # the completed one
    with refuses("invalid_value"):
        order("colour")


def test_ordering_by_created_and_updated_follows_the_edits(session, monkeypatch):
    clock = fake_clock(monkeypatch)
    first, second, third = task(session, "ראשונה"), task(session, "שנייה"), task(session, "שלישית")
    clock.set("2026-07-01T00:00:00")
    tasks.update_task(session, first, {"notes": "נגעתי"})
    ids = [first, second, third]
    by_created = [r.id for r in tasks.list_tasks(session.conn, TaskQuery(order_by="created", today=TODAY))]
    by_updated = [r.id for r in tasks.list_tasks(session.conn, TaskQuery(order_by="updated", today=TODAY))]
    assert by_created == ids
    assert by_updated == [second, third, first]
    assert [r.id for r in tasks.list_tasks(session.conn, TaskQuery(order_by="updated", descending=True))][0] == first


def test_titles_sort_by_the_search_key_not_by_niqqud_or_final_letters(session):
    for title in ("שָׁלוֹם", "שלומית", "אֶתְרוֹג", "בדיקה"):
        task(session, title)
    ordered = [r.title for r in tasks.list_tasks(session.conn, TaskQuery(order_by="title"))]
    assert ordered == ["אֶתְרוֹג", "בדיקה", "שָׁלוֹם", "שלומית"]


def test_ties_break_by_id_in_the_direction_asked(session):
    ids = [task(session, f"זהה {n}", current_due="2026-06-20") for n in range(5)]
    assert [r.id for r in tasks.list_tasks(session.conn, TaskQuery(order_by="due"))] == ids
    assert [r.id for r in tasks.list_tasks(session.conn, TaskQuery(order_by="due", descending=True))] == ids[::-1]


def test_paging_covers_everything_exactly_once(session):
    ids = [task(session, f"עמוד {n}") for n in range(23)]
    seen: list[int] = []
    for offset in range(0, 30, 10):
        page = tasks.list_tasks(session.conn, TaskQuery(limit=10, offset=offset))
        assert len(page) == min(10, max(0, 23 - offset))
        seen.extend(r.id for r in page)
    assert seen == ids
    assert tasks.count_tasks(session.conn, TaskQuery(limit=10, offset=20)) == 23  # the total behind the pages
    assert tasks.list_tasks(session.conn, TaskQuery(limit=0)) == []
    assert tasks.list_tasks(session.conn, TaskQuery(limit=5, offset=100)) == []
    with refuses("invalid_value"):
        tasks.list_tasks(session.conn, TaskQuery(limit=-1))
    with refuses("invalid_value"):
        tasks.list_tasks(session.conn, TaskQuery(limit=5, offset=-1))
    with refuses("invalid_value"):
        tasks.list_tasks(session.conn, TaskQuery(limit=True))
    with refuses("invalid_value"):
        tasks.list_tasks(session.conn, TaskQuery(offset=3))  # an offset needs a limit


# ------------------------------------------------------------------------------------------------ what a row shows


def test_a_row_shows_names_people_tags_steps_and_progress(world):
    article = world.t["article"]
    done = add_steps(world.session, article, 3, done=1)
    steps.set_step_state(world.session, done[1], "na")
    removed = steps.add_step(world.session, article, "יוסר")
    steps.remove_step(world.session, removed)
    row = tasks.get_task(world.conn, article, today=TODAY)
    assert (row.project_name, row.project_path, row.owner_name, row.collaborator_names) == (
        "שורש", ("שורש",), "אליס", ("בוב",))
    assert (row.priority_name, row.priority_rank, row.category_name, row.tag_names) == ("דחיפות עליונה", 1, "קטגוריה א", ("אדום",))
    assert (row.steps_total, row.steps_done) == (2, 1)  # "not applicable" and removed steps are not counted
    assert (row.progress_pct, row.progress_num, row.progress_den, row.progress_basis_txt) == (50.0, 1.0, 2.0, "equal_steps")
    assert row.archived is False and row.completed_at is None and row.uid
    leaf = tasks.get_task(world.conn, world.t["review"], today=TODAY)
    assert leaf.project_path == ("שורש", "ילד", "עלה")
    assert tasks.get_task(world.conn, world.t["budget"]).status_label_name == "ממתין לאישור"
    assert tasks.get_task(world.conn, world.t["analysis"]).work_type_name == "ניסוי"
    assert tasks.get_task(world.conn, world.t["analysis"]).subject_name == "נושא בן"
    assert tasks.get_task(world.conn, world.t["analysis"]).tag_names == ("אדום", "כחול")  # by name


def test_the_deadline_status_is_derived_for_the_injected_day(world):
    def status(key, today=TODAY):
        return tasks.get_task(world.conn, world.t[key], today=today).deadline

    assert status("article").status.value == "extended_delay" and status("article").remaining_days == -5
    assert status("article", "2026-06-12").status.value == "overdue"  # within the 3-day follow-up window
    assert status("analysis").status.value == "normal" and status("analysis").remaining_days == 5
    assert status("analysis", "2026-06-18").status.value == "approaching"
    assert status("review").status.value == "completed_on_time"  # finished on the due day
    assert status("equipment").status.value == "unscheduled"
    assert status("cancelled").status.value == "inactive"
    assert status("old").status.value == "inactive"
    assert tasks.get_task(world.conn, world.t["article"], today=date(2026, 6, 10)).deadline.status.value == "today"
    assert tasks.get_task(world.conn, world.t["article"]).deadline  # the default day is the local calendar day
    with refuses("bad_date"):
        tasks.get_task(world.conn, world.t["article"], today="soon")
    with refuses("entity_not_found"):
        tasks.get_task(world.conn, 987654)
    with refuses("invalid_value"):
        tasks.get_task(world.conn, "1")


def test_a_deadline_policy_changes_the_listed_status(world):
    deadlines.set_policy(world.session, "task", world.t["analysis"], approaching_days=10, extended_days=3)
    assert tasks.get_task(world.conn, world.t["analysis"], today=TODAY).deadline.status.value == "approaching"
    assert tasks.get_task(world.conn, world.t["article"], today=TODAY).deadline.status.value == "extended_delay"  # unaffected


def test_contradictions_are_reported_not_hidden(session):
    task_id = task(session)
    add_steps(session, task_id, 2)
    tasks.set_state(session, task_id, "completed")
    row = tasks.get_task(session.conn, task_id, today=TODAY)
    assert row.issues and all(isinstance(code, str) for code in row.issues)
    assert tasks.get_task(session.conn, task(session), today=TODAY).issues == ()


def test_the_recurrence_rule_is_decoded_for_the_row(session):
    task_id = task(session, recurrence={"frequency": "daily", "interval": 2})
    assert tasks.get_task(session.conn, task_id).recurrence == {"frequency": "daily", "interval": 2}
    assert tasks.get_task(session.conn, task(session)).recurrence is None


# ------------------------------------------------------------------------------------------------ search


def search(conn, text, **kw) -> list[str]:
    return [r.title for r in tasks.list_tasks(conn, TaskQuery(text=text, today=TODAY, **kw))]


def test_search_finds_words_in_title_summary_description_and_notes(world):
    assert search(world.conn, "מאמר") == ["כתיבת מאמר"]
    assert search(world.conn, "טיוטה") == ["כתיבת מאמר"]  # summary
    assert search(world.conn, "מנחה") == ["כתיבת מאמר"]  # notes
    world.session.conn.execute("UPDATE task SET description = 'תיאור ארוך על הציוד' WHERE id = ?", (world.t["analysis"],))
    assert search(world.conn, "ציוד") == ["ניתוח נתונים", "הזמנת ציוד"]  # description and title
    assert search(world.conn, "   ") == titles(world.conn)  # blank text filters nothing
    assert search(world.conn, "") == titles(world.conn)
    assert search(world.conn, None) == titles(world.conn)


def test_every_word_must_match_but_in_any_field(world):
    assert search(world.conn, "מאמר טיוטה מנחה") == ["כתיבת מאמר"]  # title + summary + notes
    assert search(world.conn, "מאמר ציוד") == []
    assert search(world.conn, "כתיבת  מאמר") == ["כתיבת מאמר"]  # extra spaces
    assert search(world.conn, "מא") == ["כתיבת מאמר"]  # a word is a fragment, found anywhere
    assert search(world.conn, "מאמר", project_id=world.other) == []


def test_hebrew_search_ignores_niqqud_final_letters_case_and_bidi_marks(session):
    task(session, "שָׁלוֹם עוֹלָם", summary="אֶנְשֵׁי מַחְקָר")
    task(session, "בדיקת מים", notes="תוֹצָאוֹת ‏מדידה‎")
    task(session, "Gel Electrophoresis", description="Run on the BENCH")
    assert search(session.conn, "שלום") == ["שָׁלוֹם עוֹלָם"]
    assert search(session.conn, "שָׁלוֹם") == ["שָׁלוֹם עוֹלָם"]  # niqqud in the query too
    assert search(session.conn, "עולם") == ["שָׁלוֹם עוֹלָם"]
    assert search(session.conn, "אנשי מחקר") == ["שָׁלוֹם עוֹלָם"]  # niqqud in the summary
    assert search(session.conn, "אנשי") == ["שָׁלוֹם עוֹלָם"]
    assert search(session.conn, "מימ") == ["בדיקת מים"]  # a final letter typed as a regular one
    assert search(session.conn, "מים") == ["בדיקת מים"]
    assert search(session.conn, "תוצאות") == ["בדיקת מים"]
    assert search(session.conn, "מדידה") == ["בדיקת מים"]  # the stored text carries no bidi marks
    assert search(session.conn, "\u200fמדידה\u200e") == ["בדיקת מים"]  # nor does the query need to
    assert search(session.conn, "ש\u200fלום") == ["שָׁלוֹם עוֹלָם"]
    assert search(session.conn, "\u200f \u200e") == titles(session.conn)  # only marks: no words
    assert search(session.conn, "gel") == ["Gel Electrophoresis"]
    assert search(session.conn, "BENCH") == ["Gel Electrophoresis"]
    assert search(session.conn, "bench run") == ["Gel Electrophoresis"]


def test_like_wildcards_in_the_search_text_are_literal(session):
    task(session, "הצלחה של 100% בניסוי")
    task(session, "קובץ_נתונים")
    task(session, "קובץ נתונים")
    task(session, "נתיב C:\\data")
    assert search(session.conn, "100%") == ["הצלחה של 100% בניסוי"]
    assert search(session.conn, "%") == ["הצלחה של 100% בניסוי"]
    assert search(session.conn, "קובץ_נתונים") == ["קובץ_נתונים"]
    assert search(session.conn, "_") == ["קובץ_נתונים"]
    assert search(session.conn, "c:\\data") == ["נתיב C:\\data"]
    assert search(session.conn, "\\") == ["נתיב C:\\data"]
    assert search(session.conn, "' OR 1=1 --") == []
    assert search(session.conn, "\"; DROP TABLE task; --") == []
    assert count(session.conn, "task") == 4


def test_the_search_text_is_normalised_like_the_stored_title(session):
    stored = task(session, "  ‏מדידה  ‎ של    ‏רעש  ")
    assert tasks.get_task(session.conn, stored).title == "מדידה של רעש"
    assert search(session.conn, "של רעש") == ["מדידה של רעש"]
    assert session.conn.execute("SELECT title_norm FROM task WHERE id = ?", (stored,)).fetchone()[0] == store.norm("מדידה של רעש")


def test_search_works_with_every_other_filter_and_with_paging(session):
    pid = project(session)
    for n in range(15):
        task(session, f"דגימה {n}", project_id=pid if n % 3 == 0 else None)
    assert tasks.count_tasks(session.conn, TaskQuery(text="דגימה")) == 15
    assert tasks.count_tasks(session.conn, TaskQuery(text="דגימה", project_id=pid)) == 5
    page = tasks.list_tasks(session.conn, TaskQuery(text="דגימה", limit=4, offset=4))
    assert [r.title for r in page] == ["דגימה 4", "דגימה 5", "דגימה 6", "דגימה 7"]


# ------------------------------------------------------------------------------------------------ scale and read-only


def test_listing_2000_tasks_stays_fast_and_the_caches_stay_exact(session):
    pids = [project(session) for _ in range(6)]
    conn = session.conn
    rows = [
        (
            f"uid-{n:05d}", pids[n % 6] if n % 7 else None, f"משימה {n} של בדיקת ביצועים", f"משימה {n} של בדיקת ביצועים",
            ("not_started", "in_progress", "completed", "waiting")[n % 4], f"2026-{1 + n % 12:02d}-{1 + n % 28:02d}",
            "2026-01-01T00:00:00.000000Z", "2026-01-01T00:00:00.000000Z",
        )
        for n in range(2000)
    ]
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany(
        "INSERT INTO task (uid, project_id, title, title_norm, state, current_due, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.execute("COMMIT")
    report = work_progress.recompute_all(session)
    assert report.tasks_checked == 2000 and report.tasks_repaired == 2000  # the raw rows had no cache yet
    assert_caches_fresh(conn)
    assert count(conn, "task") == 2000

    started = time.perf_counter()
    everything = tasks.list_tasks(conn, TaskQuery(today=TODAY))
    full = time.perf_counter() - started
    assert len(everything) == 2000 and len({r.id for r in everything}) == 2000
    started = time.perf_counter()
    page = tasks.list_tasks(conn, TaskQuery(today=TODAY, order_by="due", limit=50, offset=500))
    paged = time.perf_counter() - started
    started = time.perf_counter()
    found = tasks.list_tasks(conn, TaskQuery(today=TODAY, text="משימה 17 של", states=("not_started", "in_progress")))
    searched = time.perf_counter() - started
    overdue = tasks.count_tasks(conn, TaskQuery(only_overdue=True, today=TODAY))
    assert len(page) == 50 and found and 0 < overdue < 2000
    # generous bounds: the point is "no accidental N+1 over 2000 rows", not a micro-benchmark
    assert full < 10, f"listing 2000 tasks took {full:.2f}s"
    assert paged < 3, f"one page took {paged:.2f}s"
    assert searched < 5, f"a search took {searched:.2f}s"
    latest = sorted(everything, key=lambda r: (r.current_due, r.id), reverse=True)[:3]
    assert [r.id for r in tasks.list_tasks(conn, TaskQuery(order_by="due", descending=True, limit=3))] == [
        r.id for r in latest
    ]


def test_every_read_leaves_the_file_untouched_in_a_read_only_session(make_workspace):
    path = make_workspace()
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    pid = project(writer)
    one = task(writer, "משימה לקריאה", project_id=pid, owner_person_id=person(writer), tag_ids=[tag(writer)])
    add_steps(writer, one, 2, done=1)
    tasks.add_comment(writer, one, "הערה")
    tasks.add_dependency(writer, one, task(writer, "אחרת"))
    writer.close()
    before = file_sha256(path)
    reader = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        fingerprint = db_fingerprint(reader.conn)
        assert [r.title for r in tasks.list_tasks(reader.conn, TaskQuery(text="לקריאה", today=TODAY))] == ["משימה לקריאה"]
        assert tasks.count_tasks(reader.conn) == 2
        row = tasks.get_task(reader.conn, one, today=TODAY)
        assert (row.steps_total, row.steps_done, row.progress_pct) == (2, 1, 50.0)
        assert tasks.list_members(reader.conn, one) and tasks.get_tags(reader.conn, one)
        assert len(tasks.list_comments(reader.conn, one)) == 1 and len(tasks.list_dependencies(reader.conn, one)) == 1
        assert steps.list_steps(reader.conn, one)
        assert work_progress.check_caches(reader.conn) == []
        assert db_fingerprint(reader.conn) == fingerprint
    finally:
        reader.close()
    assert file_sha256(path) == before
    assert not [p for p in path.parent.iterdir() if p.name.startswith(path.name) and p != path]  # no -journal/-wal/-shm
